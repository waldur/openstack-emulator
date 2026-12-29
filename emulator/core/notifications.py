"""OpenStack notifications: the messages services put on the message bus.

Real services announce what they did (``compute.instance.create.end``,
``volume.delete.end``, ...) through oslo.messaging. The emulator does the same
when it is given a broker URL, in the same ``messagingv2`` wire format, so a
consumer cannot tell the two apart.

The database reports each change to a :class:`NotificationBus`. The bus keeps a
log of recent notifications, applies the active notification scenarios (loss,
delay, duplication, corruption) and hands the result to a background thread that
owns the broker connection. Without a broker the log still fills, so a test can
read over HTTP what would have been sent.
"""

import copy
import fnmatch
import heapq
import json
import logging
import os
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from kombu import Connection, Exchange, Producer, Queue

from emulator.core.scenario_manager import scenario_manager
from emulator.core.scenarios import FailureType

logger = logging.getLogger(__name__)

# The exchange each service publishes to: its oslo.messaging control_exchange.
# Cinder keeps the library's default, which is "openstack".
SERVICE_EXCHANGES = {"nova": "nova", "neutron": "neutron", "cinder": "openstack"}
SERVICE_PUBLISHERS = {
    "nova": "compute.compute-host-1",
    "neutron": "network.controller-1",
    "cinder": "volume.cinder-host@lvmdriver-1",
}
PRIORITY = "info"

LOG_SIZE = 1000
# A broker that never comes back must not eat the memory of a long-lived demo.
MAX_PENDING = 10000
RETRY_SECONDS = 1.0
TRANSPORT_OPTIONS = {
    # Wait for the broker to take each message, so one sent into a closing
    # connection is sent again.
    "confirm_publish": True,
    # The delivery thread does its own retrying, and reports why it has to.
    "max_retries": 1,
    "interval_start": 0,
    "interval_step": 0,
    "interval_max": 0,
}
MALFORMED_BODY = '{"oslo.version": "2.0", "oslo.message": "{\\"event_type\\": '


def service_for_event(event_type: str) -> str:
    """The service that sends an event of this type."""
    kind = event_type.split(".", 1)[0]
    if kind in ("compute", "scheduler", "keypair", "servergroup"):
        return "nova"
    if kind in ("volume", "snapshot", "backup", "volume_type"):
        return "cinder"
    return "neutron"


@dataclass
class NotificationConfig:
    """Where notifications go. No ``url`` means none are sent."""

    url: str = ""
    topics: list[str] = field(default_factory=lambda: ["notifications"])
    # Services answer the API call first and finish the work afterwards. The
    # emulator finishes at once, so without a delay a client would hear about
    # its own server before the response that names it.
    delay_seconds: float = 1.0
    # RabbitMQ 4.3 and later refuse the non-durable queues that were
    # oslo.messaging's long-standing default.
    durable: bool = True

    @classmethod
    def from_env(cls) -> "NotificationConfig":
        topics = os.environ.get("EMULATOR_NOTIFICATION_TOPICS", "")
        return cls(
            url=os.environ.get("EMULATOR_NOTIFICATION_URL", ""),
            topics=parse_topics(topics) or ["notifications"],
            delay_seconds=float(os.environ.get("EMULATOR_NOTIFICATION_DELAY_SECONDS", "1")),
            durable=os.environ.get("EMULATOR_NOTIFICATION_DURABLE", "true").lower()
            in ("1", "true", "yes"),
        )


def parse_topics(value: str) -> list[str]:
    return [topic.strip() for topic in value.split(",") if topic.strip()]


@dataclass
class NotificationRecord:
    """A notification in the log, with what became of it."""

    sequence: int
    service: str
    event_type: str
    message: dict[str, Any]
    # queued, published, lost or no_broker
    status: str = "queued"
    copies: int = 1
    scenarios: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "service": self.service,
            "event_type": self.event_type,
            "exchange": SERVICE_EXCHANGES[self.service],
            "status": self.status,
            "copies": self.copies,
            "scenarios": self.scenarios,
            "message": self.message,
        }


@dataclass(order=True)
class _Delivery:
    due: float
    order: int
    record: NotificationRecord = field(compare=False)
    body: str = field(compare=False)


def build_envelope(message: dict[str, Any]) -> str:
    """Wrap a message as oslo.messaging's ``messagingv2`` driver does."""
    return json.dumps({"oslo.version": "2.0", "oslo.message": json.dumps(message)})


class NotificationBus:
    """Logs notifications and delivers them to the broker in the background."""

    def __init__(self, config: NotificationConfig | None = None) -> None:
        self.config = config or NotificationConfig.from_env()
        self._condition = threading.Condition()
        self._local = threading.local()
        self._log: deque[NotificationRecord] = deque(maxlen=LOG_SIZE)
        self._pending: list[_Delivery] = []
        self._sequence = 0
        self._deliveries = 0
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._sending = False
        self._connected = False
        self._last_error = ""

    @property
    def broker(self) -> str:
        """The broker's address, with the password masked."""
        return str(Connection(self.config.url).as_uri()) if self.config.url else ""

    @contextmanager
    def suppressed(self) -> Iterator[None]:
        """Report nothing from this thread, as while a preset is loaded.

        A preset describes a cloud that already exists, so its objects were
        created before anyone listened.
        """
        depth = getattr(self._local, "suppressed", 0)
        self._local.suppressed = depth + 1
        try:
            yield
        finally:
            self._local.suppressed = depth

    def emit(
        self,
        event_type: str,
        payload: dict[str, Any],
        service: str | None = None,
    ) -> NotificationRecord | None:
        """Report an event. Never blocks on the broker and never raises for it."""
        if getattr(self._local, "suppressed", 0):
            return None
        service = service or service_for_event(event_type)
        message = {
            "message_id": str(uuid4()),
            "publisher_id": SERVICE_PUBLISHERS[service],
            "event_type": event_type,
            "priority": PRIORITY.upper(),
            # The caller's objects live on and change; the message must not.
            "payload": copy.deepcopy(payload),
            "timestamp": str(datetime.now(timezone.utc).replace(tzinfo=None)),
        }
        with self._condition:
            self._sequence += 1
            record = NotificationRecord(self._sequence, service, event_type, message)
            self._log.append(record)
            delays, malformed = self._apply_scenarios(record)
            if not delays:
                record.status = "lost"
            elif not self.config.url:
                record.status = "no_broker"
            else:
                body = MALFORMED_BODY if malformed else build_envelope(message)
                self._queue(record, body, delays)
            return record

    def _apply_scenarios(self, record: NotificationRecord) -> tuple[list[float], bool]:
        """The delay of each copy to send (none when it is lost), and whether to corrupt it."""
        delays = [self.config.delay_seconds]
        malformed = False
        for effect in scenario_manager.notification_effects(record.service, record.event_type):
            record.scenarios.append(effect.scenario_id)
            if effect.failure_type == FailureType.NOTIFICATION_LOST:
                delays = []
            elif effect.failure_type == FailureType.NOTIFICATION_DELAYED:
                delays = [delay + effect.delay_ms / 1000 for delay in delays]
            elif effect.failure_type == FailureType.NOTIFICATION_DUPLICATED:
                delays = delays * 2
            elif effect.failure_type == FailureType.NOTIFICATION_MALFORMED:
                malformed = True
        record.copies = len(delays)
        return delays, malformed

    def _queue(self, record: NotificationRecord, body: str, delays: list[float]) -> None:
        if len(self._pending) + len(delays) > MAX_PENDING:
            record.status = "lost"
            self._last_error = f"More than {MAX_PENDING} notifications are waiting for the broker"
            return
        now = time.monotonic()
        for delay in delays:
            self._deliveries += 1
            heapq.heappush(self._pending, _Delivery(now + delay, self._deliveries, record, body))
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="notifications", daemon=True)
            self._thread.start()
        self._condition.notify()

    def _run(self) -> None:
        """Deliver in order of due time, holding everything while the broker is away.

        oslo.messaging retries a notification until the broker takes it, so an
        outage delays notifications rather than losing them.
        """
        connection: Connection | None = None
        producer: Producer | None = None
        while True:
            with self._condition:
                while not self._stopping and not self._due():
                    self._condition.wait(self._wait_seconds())
                if self._stopping:
                    break
                delivery = heapq.heappop(self._pending)
                self._sending = True
            try:
                if connection is None or producer is None:
                    connection = Connection(
                        self.config.url, connect_timeout=5, transport_options=TRANSPORT_OPTIONS
                    )
                    producer = Producer(connection.default_channel)
                self._publish(producer, delivery)
            except Exception as exc:
                # Whatever went wrong, start over with a fresh connection: a
                # channel error closes the channel but leaves the socket.
                if str(exc) != self._last_error:
                    logger.warning("Notification broker unavailable, will retry: %s", exc)
                self._close(connection)
                connection = producer = None
                with self._condition:
                    self._connected = False
                    self._last_error = str(exc) or type(exc).__name__
                    heapq.heappush(self._pending, delivery)
                    self._sending = False
                    if not self._stopping:
                        self._condition.wait_for(lambda: self._stopping, RETRY_SECONDS)
                continue
            with self._condition:
                self._connected = True
                self._last_error = ""
                self._sending = False
                delivery.record.status = "published"
                self._condition.notify_all()
        self._close(connection)

    def _due(self) -> bool:
        return bool(self._pending) and self._pending[0].due <= time.monotonic()

    def _wait_seconds(self) -> float | None:
        return max(0.0, self._pending[0].due - time.monotonic()) if self._pending else None

    def _publish(self, producer: Producer, delivery: _Delivery) -> None:
        exchange = Exchange(
            SERVICE_EXCHANGES[delivery.record.service],
            type="topic",
            durable=self.config.durable,
        )
        for topic in self.config.topics:
            routing_key = f"{topic}.{PRIORITY}"
            # The sender declares the queue, so messages wait for a consumer
            # that has not connected yet.
            queue = Queue(
                routing_key, exchange, routing_key=routing_key, durable=self.config.durable
            )
            queue(producer.channel).declare()
            producer.publish(
                delivery.body,
                exchange=exchange,
                routing_key=routing_key,
                content_type="application/json",
                content_encoding="utf-8",
                delivery_mode=2 if self.config.durable else 1,
            )

    @staticmethod
    def _close(connection: Connection | None) -> None:
        if connection is not None:
            try:
                connection.release()
            except Exception as exc:
                logger.debug("Closing the notification broker connection failed: %s", exc)

    def records(
        self, after: int = 0, event_type: str | None = None, limit: int | None = None
    ) -> list[NotificationRecord]:
        """Recent notifications, oldest first. ``event_type`` may use ``*``."""
        with self._condition:
            found = [
                record
                for record in self._log
                if record.sequence > after
                and (event_type is None or fnmatch.fnmatchcase(record.event_type, event_type))
            ]
        return found[-limit:] if limit else found

    def status(self) -> dict[str, Any]:
        """The delivery state."""
        with self._condition:
            return {
                "enabled": bool(self.config.url),
                "broker": self.broker,
                "connected": self._connected,
                "topics": self.config.topics,
                "delay_seconds": self.config.delay_seconds,
                "durable": self.config.durable,
                "pending": len(self._pending) + self._sending,
                "last_sequence": self._sequence,
                "last_error": self._last_error,
            }

    def clear(self) -> None:
        """Forget the log. Notifications still waiting for the broker are kept."""
        with self._condition:
            self._log.clear()

    def flush(self, timeout: float = 10.0) -> bool:
        """Wait until everything queued has been published."""
        with self._condition:
            return self._condition.wait_for(
                lambda: not self._pending and not self._sending, timeout
            )

    def stop(self) -> None:
        """End the delivery thread. What is still queued is dropped."""
        with self._condition:
            self._stopping = True
            self._condition.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=10)
