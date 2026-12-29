"""Notifications: what is announced, when, in which shape, and how it is delivered."""

import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from kombu import Connection

from emulator.api.unified_app import create_all_service_apps
from emulator.core.database import Database, db
from emulator.core.models import ServerStatus
from emulator.core.notifications import NotificationBus, NotificationConfig
from emulator.core.presets import PresetLoader
from emulator.core.scenario_manager import scenario_manager
from emulator.core.scenarios import (
    FailureConfig,
    FailureType,
    LoadProfile,
    Scenario,
    ScenarioCategory,
)

RECORDED = json.loads(
    (Path(__file__).parent / "data" / "notifications-2024.1.json").read_text(encoding="utf-8")
)
PROJECT = "0123456789abcdef0123456789abcdef"

# A real broker to test against as well, e.g. amqp://guest:guest@localhost:5672//
BROKERS = ["memory://"] + (
    [os.environ["EMULATOR_TEST_AMQP_URL"]] if os.environ.get("EMULATOR_TEST_AMQP_URL") else []
)


@pytest.fixture(autouse=True)
def _no_active_scenarios() -> Iterator[None]:
    scenario_manager.reset()
    yield
    scenario_manager.reset()


@pytest.fixture
def cloud() -> Database:
    return Database()


@pytest.fixture
def clients() -> dict[str, TestClient]:
    db.reset()
    return {name: TestClient(app) for name, app in create_all_service_apps().items()}


def events(database: Database, after: int = 0) -> list[str]:
    return [record.event_type for record in database.notifications.records(after=after)]


def last_payload(database: Database, event_type: str) -> dict[str, Any]:
    payload: dict[str, Any] = database.notifications.records(event_type=event_type)[-1].message[
        "payload"
    ]
    return payload


def make_network(database: Database) -> str:
    network = database.create_network(name="net", project_id=PROJECT)
    database.create_subnet(network_id=network.id, cidr="10.9.0.0/24", project_id=PROJECT)
    return network.id


def make_volume(database: Database, name: str = "data", project_id: str = PROJECT) -> str:
    return database.create_volume(name=name, size=1, project_id=project_id, user_id="user").id


def make_server(database: Database, **kwargs: Any) -> str:
    flavor = database.list_flavors()[0]
    return database.create_server(
        name="vm", flavor_id=flavor.id, image_id="", tenant_id=PROJECT, **kwargs
    ).id


def full_lifecycle(database: Database) -> None:
    """Make every kind of change that has a recorded counterpart."""
    network_id = make_network(database)
    volume_id = make_volume(database)
    port = database.create_port(network_id=network_id, project_id=PROJECT)
    assert port is not None
    server_id = make_server(database, networks=[{"uuid": network_id}])
    attachment = database.attach_volume(volume_id, server_id)
    assert attachment is not None
    database.detach_volume(volume_id, attachment.id)
    database.delete_volume(volume_id)
    for action in ("stop", "start", "reboot", "suspend", "resume", "pause", "unpause"):
        assert database.server_action(server_id, action)
    assert database.server_action(server_id, "shelve")
    assert database.server_action(server_id, "unshelve")
    assert database.server_resize(server_id, database.list_flavors()[1].id)
    assert database.server_action(server_id, "confirmResize")
    database.delete_server(server_id)
    database.delete_port(port.id)
    subnet_id = database.list_subnets(network_id=network_id)[0].id
    database.delete_subnet(subnet_id)
    database.delete_network(network_id)


# Announced by a real cloud in this lifecycle, but about steps the emulator
# does not have: the stages of a resize, offloading a shelved server, a rebuild.
NOT_EMULATED = {
    "compute.instance.rebuild.end",
    "compute.instance.resize.end",
    "compute.instance.resize.prep.end",
    "compute.instance.shelve_offload.end",
}


def test_every_recorded_event_is_announced(cloud: Database) -> None:
    full_lifecycle(cloud)

    assert set(RECORDED["notifications"]) - set(events(cloud)) == NOT_EMULATED


@pytest.mark.parametrize("event_type", sorted(set(RECORDED["notifications"]) - NOT_EMULATED))
def test_payload_has_the_shape_a_real_cloud_sends(cloud: Database, event_type: str) -> None:
    full_lifecycle(cloud)
    recorded = RECORDED["notifications"][event_type]["payload"]
    payload = last_payload(cloud, event_type)
    kind = event_type.split(".", 1)[0]
    assert payload.keys() == recorded.keys()
    if kind in ("network", "subnet", "port"):
        payload, recorded = payload[kind], recorded[kind]
        # Internal bookkeeping that Neutron leaks into some notifications, and
        # attributes the emulator's API does not have either.
        recorded = {key: value for key, value in recorded.items() if key in payload}
        assert {"id", "name", "tenant_id", "project_id"} <= recorded.keys()
        if kind == "port":
            assert {"network_id", "device_id", "device_owner", "fixed_ips"} <= recorded.keys()
    for key, value in recorded.items():
        if value not in (None, "") and payload[key] not in (None, ""):
            assert type(payload[key]) is type(value), key
    for key in ("state", "tenant_id"):
        assert (key in payload) == (key in recorded)
    if kind == "compute":
        assert payload["state"] == recorded["state"]
    if kind == "volume":
        assert payload["status"] == recorded["status"]


def test_boot_from_volume_follows_the_order_of_a_real_cloud(cloud: Database) -> None:
    network_id = make_network(cloud)
    after = cloud.notifications.status()["last_sequence"]
    volume_id = make_volume(cloud, "boot")

    server_id = make_server(cloud, networks=[{"uuid": network_id}], volumes=[(volume_id, True)])
    cloud.delete_server(server_id)

    # Nova attaches volumes and ports in parallel, so their mutual order varies.
    recorded = RECORDED["boot_from_volume_order"]
    seen = events(cloud, after)
    parallel = {"volume.attach.end", "port.create.end", "port.update.end"}
    assert [e for e in seen if e not in parallel] == [e for e in recorded if e not in parallel]
    assert sorted(seen) == sorted(recorded)
    assert seen.index("compute.instance.create.end") > max(seen.index(e) for e in parallel)
    assert last_payload(cloud, "volume.delete.end")["volume_id"] == volume_id


def test_deleting_a_server_keeps_and_releases_what_it_does_not_own(cloud: Database) -> None:
    network_id = make_network(cloud)
    port = cloud.create_port(network_id=network_id, project_id=PROJECT)
    assert port is not None
    volume_id = make_volume(cloud)
    server_id = make_server(cloud, networks=[{"port": port.id}], volumes=[(volume_id, False)])
    after = cloud.notifications.status()["last_sequence"]

    cloud.delete_server(server_id)

    assert events(cloud, after) == [
        "port.update.end",
        "volume.detach.end",
        "compute.instance.shutdown.end",
        "compute.instance.delete.end",
    ]
    assert last_payload(cloud, "port.update.end")["port"]["device_id"] == ""
    volume = cloud.get_volume(volume_id)
    assert volume is not None and volume.status.value == "available"


def test_ports_neutron_makes_for_a_router_are_not_announced(cloud: Database) -> None:
    network_id = make_network(cloud)
    subnet_id = cloud.list_subnets(network_id=network_id)[0].id
    router = cloud.create_router(name="router", project_id=PROJECT)
    after = cloud.notifications.status()["last_sequence"]

    cloud.add_router_interface(router.id, subnet_id=subnet_id)
    cloud.remove_router_interface(router.id, subnet_id=subnet_id)

    assert events(cloud, after) == []


def test_attaching_a_volume_is_announced_by_cinder_then_nova(
    clients: dict[str, TestClient],
) -> None:
    token = db.create_token()
    headers = {"X-Auth-Token": token.id}
    server_id = make_server(db)
    volume_id = make_volume(db, project_id=token.project_id)
    after = db.notifications.status()["last_sequence"]
    url = f"/v2.1/servers/{server_id}/os-volume_attachments"

    body = {"volumeAttachment": {"volumeId": volume_id}}
    assert clients["nova"].post(url, json=body, headers=headers).status_code == 200
    assert clients["nova"].delete(f"{url}/{volume_id}", headers=headers).status_code == 202

    assert events(db, after) == [
        "volume.attach.end",
        "compute.instance.volume.attach",
        "volume.detach.end",
        "compute.instance.volume.detach",
    ]
    assert last_payload(db, "compute.instance.volume.detach")["volume_id"] == volume_id


def test_metadata_set_on_its_own_is_not_announced(clients: dict[str, TestClient]) -> None:
    volume_id = make_volume(db)
    headers = {"X-Auth-Token": db.create_token().id}
    after = db.notifications.status()["last_sequence"]
    url = f"/v3/{PROJECT}/volumes/{volume_id}"

    metadata = {"metadata": {"key": "value"}}
    assert clients["cinder"].put(f"{url}/metadata", json=metadata, headers=headers).is_success
    assert events(db, after) == []

    assert clients["cinder"].put(url, json={"volume": metadata}, headers=headers).is_success
    assert events(db, after) == ["volume.update.end"]


def test_a_transferred_volume_is_announced_from_its_new_project(cloud: Database) -> None:
    volume_id = make_volume(cloud)
    after = cloud.notifications.status()["last_sequence"]

    transfer = cloud.create_volume_transfer("give", volume_id, PROJECT)
    cloud.accept_volume_transfer(transfer.id, transfer.auth_key, "other")

    assert events(cloud, after) == ["volume.transfer.create.end", "volume.transfer.accept.end"]
    assert last_payload(cloud, "volume.transfer.create.end")["tenant_id"] == PROJECT
    assert last_payload(cloud, "volume.transfer.accept.end")["tenant_id"] == "other"


def test_retyping_a_volume_is_announced_without_a_phase(cloud: Database) -> None:
    volume_id = make_volume(cloud)
    volume_type = cloud.create_volume_type(name="fast")

    cloud.retype_volume(volume_id, "fast")

    assert events(cloud)[-1] == "volume.retype"
    assert last_payload(cloud, "volume.retype")["volume_type"] == volume_type.id


def test_reverting_the_resize_of_a_stopped_server_stops_it_again(cloud: Database) -> None:
    server_id = make_server(cloud)
    server = cloud.get_server(server_id)
    assert server is not None
    server.status = ServerStatus.SHUTOFF
    assert cloud.server_resize(server_id, cloud.list_flavors()[1].id)
    after = cloud.notifications.status()["last_sequence"]

    assert cloud.server_action(server_id, "revertResize")

    assert events(cloud, after) == [
        "compute.instance.power_off.end",
        "compute.instance.resize.revert.end",
    ]


def test_a_refused_change_is_not_announced(cloud: Database) -> None:
    volume_id = make_volume(cloud)
    cloud.attach_volume(volume_id, "server")
    after = cloud.notifications.status()["last_sequence"]

    assert not cloud.delete_volume(volume_id)
    assert not cloud.delete_volume("missing")
    assert not cloud.delete_server("missing")

    assert events(cloud, after) == []


def test_loading_a_preset_announces_nothing(cloud: Database) -> None:
    assert PresetLoader(cloud).load_preset_by_name("development").success

    assert events(cloud) == []

    make_volume(cloud)
    assert events(cloud) == ["volume.create.end"]


def test_a_timed_action_is_announced_when_it_finishes(cloud: Database) -> None:
    server_id = make_server(cloud)
    cloud.server_action_seconds = 0.3

    cloud.server_action(server_id, "stop")
    assert "compute.instance.power_off.end" not in events(cloud)

    deadline = time.monotonic() + 5
    while "compute.instance.power_off.end" not in events(cloud) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert last_payload(cloud, "compute.instance.power_off.end")["state"] == "stopped"


@pytest.mark.parametrize("interruption", ["delete", "reset"])
def test_an_interrupted_action_is_never_announced(cloud: Database, interruption: str) -> None:
    server_id = make_server(cloud)
    cloud.server_action_seconds = 0.2
    cloud.server_action(server_id, "stop")

    if interruption == "delete":
        cloud.delete_server(server_id)
    else:
        cloud.reset_server_state(server_id, "error")
    time.sleep(0.5)

    assert "compute.instance.power_off.end" not in events(cloud)


def test_the_message_does_not_follow_later_changes(cloud: Database) -> None:
    server_id = make_server(cloud, metadata={"a": "1"})
    server = cloud.get_server(server_id)
    assert server is not None
    server.metadata["a"] = "2"

    assert last_payload(cloud, "compute.instance.create.end")["metadata"] == {"a": "1"}


# Delivery


@pytest.fixture(params=BROKERS)
def bus(request: pytest.FixtureRequest) -> Iterator[NotificationBus]:
    # A topic of its own keeps tests apart on a shared broker.
    config = NotificationConfig(url=request.param, topics=[f"t{uuid4().hex}"], delay_seconds=0)
    notification_bus = NotificationBus(config)
    yield notification_bus
    notification_bus.stop()
    with Connection(request.param) as connection:
        connection.default_channel.queue_delete(f"{config.topics[0]}.info")


def receive(bus: NotificationBus, topic: str | None = None) -> list[Any]:
    """Everything in the queue, read as a consumer of a real cloud would."""
    assert bus.flush()
    messages = []
    with Connection(bus.config.url) as connection:
        channel = connection.default_channel
        queue = f"{topic or bus.config.topics[0]}.info"
        # Passive: the queue has to be there already
        channel.queue_declare(queue=queue, passive=True)
        while (message := channel.basic_get(queue, no_ack=True)) is not None:
            messages.append(channel.message_to_python(message))
    return messages


def add_scenario(failure_type: FailureType, **kwargs: Any) -> Scenario:
    scenario = scenario_manager.register_scenario(
        Scenario(
            id="test-notifications",
            name="test",
            description="",
            category=ScenarioCategory.MESSAGE_QUEUE,
            failure_type=failure_type,
            **kwargs,
        )
    )
    scenario_manager.enable_scenario(scenario.id)
    return scenario


@pytest.fixture(autouse=True)
def _drop_test_scenario() -> Iterator[None]:
    yield
    scenario_manager.unregister_scenario("test-notifications")


def test_messages_arrive_in_the_messagingv2_format_and_in_order(bus: NotificationBus) -> None:
    for number in range(20):
        bus.emit("volume.create.end", {"volume_id": str(number)})

    messages = receive(bus)

    assert [
        json.loads(message.decode()["oslo.message"])["payload"]["volume_id"] for message in messages
    ] == [str(number) for number in range(20)]
    first = messages[0]
    assert first.content_type == "application/json"
    assert first.delivery_info["routing_key"] == f"{bus.config.topics[0]}.info"
    assert first.decode()["oslo.version"] == "2.0"
    message = json.loads(first.decode()["oslo.message"])
    assert message["event_type"] == "volume.create.end"
    assert message["priority"] == "INFO"
    assert message["publisher_id"].startswith("volume.")
    assert {record.status for record in bus.records()} == {"published"}


def test_every_topic_gets_a_copy(bus: NotificationBus) -> None:
    second = f"t{uuid4().hex}"
    bus.config.topics.append(second)
    bus.emit("port.create.end", {})

    assert len(receive(bus)) == 1
    assert len(receive(bus, second)) == 1
    with Connection(bus.config.url) as connection:
        connection.default_channel.queue_delete(f"{second}.info")


@pytest.mark.parametrize(
    ("scenario_id", "copies"),
    [("notifications_lost", 0), ("notifications_duplicated", 2), (None, 1)],
)
def test_loss_and_duplication(bus: NotificationBus, scenario_id: str | None, copies: int) -> None:
    bus.emit("volume.create.end", {"volume_id": "before"})
    if scenario_id:
        scenario_manager.enable_scenario(scenario_id)
    record = bus.emit("volume.create.end", {"volume_id": "during"})

    assert record is not None and record.copies == copies
    assert record.scenarios == ([scenario_id] if scenario_id else [])
    assert (record.status == "lost") == (copies == 0)
    assert len(receive(bus)) == 1 + copies


def test_a_malformed_message_is_not_json(bus: NotificationBus) -> None:
    scenario_manager.enable_scenario("notifications_malformed")
    bus.emit("volume.create.end", {})

    (message,) = receive(bus)
    with pytest.raises(ValueError):
        json.loads(message.body)


def test_a_delay_limited_to_one_event_reorders(bus: NotificationBus) -> None:
    add_scenario(
        FailureType.NOTIFICATION_DELAYED,
        failure_config=FailureConfig(affected_resources=["compute.instance.create.*"]),
        load_profile=LoadProfile(min_delay_ms=300, max_delay_ms=300),
    )
    bus.emit("compute.instance.create.end", {})
    bus.emit("compute.instance.delete.end", {})

    assert [json.loads(m.decode()["oslo.message"])["event_type"] for m in receive(bus)] == [
        "compute.instance.delete.end",
        "compute.instance.create.end",
    ]


def test_an_outage_delays_notifications_without_losing_them(
    bus: NotificationBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    url, bus.config.url = bus.config.url, "amqp://127.0.0.1:1//"
    monkeypatch.setattr("emulator.core.notifications.RETRY_SECONDS", 0.05)
    for number in range(3):
        bus.emit("volume.create.end", {"volume_id": str(number)})
    assert not bus.flush(timeout=0.5)
    status = bus.status()
    assert (status["connected"], status["pending"]) == (False, 3)
    assert status["last_error"]

    bus.config.url = url

    assert [
        json.loads(m.decode()["oslo.message"])["payload"]["volume_id"] for m in receive(bus)
    ] == ["0", "1", "2"]
    assert bus.status()["connected"]


def test_too_long_an_outage_drops_new_notifications(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("emulator.core.notifications.MAX_PENDING", 1)
    bus = NotificationBus(NotificationConfig(url="memory://", delay_seconds=60))
    first, second = bus.emit("volume.create.end", {}), bus.emit("volume.create.end", {})
    bus.stop()

    assert first is not None and first.status == "queued"
    assert second is not None and second.status == "lost"


def test_configuration_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    assert NotificationConfig.from_env() == NotificationConfig()

    monkeypatch.setenv("EMULATOR_NOTIFICATION_URL", "amqp://u:p@broker//")
    monkeypatch.setenv("EMULATOR_NOTIFICATION_TOPICS", "waldur, notifications,")
    monkeypatch.setenv("EMULATOR_NOTIFICATION_DELAY_SECONDS", "0.5")
    monkeypatch.setenv("EMULATOR_NOTIFICATION_DURABLE", "false")

    assert NotificationConfig.from_env() == NotificationConfig(
        url="amqp://u:p@broker//",
        topics=["waldur", "notifications"],
        delay_seconds=0.5,
        durable=False,
    )


# HTTP


def test_notification_scenarios_leave_the_api_alone(clients: dict[str, TestClient]) -> None:
    for scenario_id in ("notifications_lost", "notifications_delayed", "notifications_malformed"):
        scenario_manager.enable_scenario(scenario_id)

    response = clients["neutron"].get("/")

    assert "X-Scenario-Injection" not in response.headers
    assert response.status_code == 200


def test_the_log_can_be_followed_over_http(clients: dict[str, TestClient]) -> None:
    api = clients["scenarios"]
    make_volume(db)
    (first,) = api.get("/notifications").json()["notifications"]
    assert first["event_type"] == "volume.create.end"
    assert first["status"] == "no_broker"
    assert first["exchange"] == "openstack"

    volume_id = make_volume(db)
    db.delete_volume(volume_id)
    newer = api.get("/notifications", params={"after": first["sequence"]}).json()["notifications"]
    assert [n["event_type"] for n in newer] == ["volume.create.end", "volume.delete.end"]
    deletions = api.get("/notifications", params={"event_type": "*.delete.end"}).json()
    assert len(deletions["notifications"]) == 1

    api.delete("/notifications")
    assert api.get("/notifications").json() == {"notifications": []}


def test_the_status_hides_the_password(
    clients: dict[str, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(db.notifications.config, "url", "amqp://user:s3cret@broker:5672//")

    response = clients["scenarios"].get("/notifications/status")

    assert "s3cret" not in response.text
    assert "s3cret" not in clients["status"].get("/api/notifications").text
    assert response.json()["enabled"] is True
    assert "broker" in response.json()["broker"]


def test_a_false_deletion_can_be_sent(clients: dict[str, TestClient]) -> None:
    server_id = make_server(db)

    response = clients["scenarios"].post(
        "/notifications",
        json={"eventType": "compute.instance.delete.end", "resourceId": server_id},
    )

    assert response.status_code == 201
    payload = response.json()["notification"]["message"]["payload"]
    assert (payload["instance_id"], payload["state"]) == (server_id, "deleted")
    server = db.get_server(server_id)
    assert server is not None and server.vm_state == "active"


def test_any_payload_can_be_sent(clients: dict[str, TestClient]) -> None:
    response = clients["scenarios"].post(
        "/notifications", json={"eventType": "port.create.end", "payload": {"ports": [{}, {}]}}
    )

    notification = response.json()["notification"]
    assert notification["service"] == "neutron"
    assert notification["message"]["payload"] == {"ports": [{}, {}]}


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"eventType": "volume.delete.end"}, 400),
        ({"eventType": "volume.delete.end", "resourceId": "x", "payload": {}}, 400),
        ({"eventType": "volume.delete.end", "resourceId": "x"}, 404),
        ({"eventType": "port.delete.end", "resourceId": "x"}, 404),
        ({"eventType": "router.delete.end", "resourceId": "x"}, 400),
        ({"eventType": "volume.delete.end", "payload": {}, "service": "glance"}, 400),
    ],
)
def test_requests_that_make_no_sense_are_refused(
    clients: dict[str, TestClient], body: dict[str, Any], status: int
) -> None:
    assert clients["scenarios"].post("/notifications", json=body).status_code == status


def test_the_status_ui_shows_and_causes_notifications(clients: dict[str, TestClient]) -> None:
    ui = clients["status"]
    assert "NOTIFICATIONS" in ui.get("/").text
    assert ui.get("/notifications").status_code == 200
    login = {"username": "admin", "password": "s4l4dus", "project_name": "admin"}
    assert ui.post("/api/login", json=login).status_code == 200
    network_id = make_network(db)
    flavor_id = db.list_flavors()[0].id
    after = db.notifications.status()["last_sequence"]

    server = {"name": "vm", "flavor_id": flavor_id, "network_id": network_id}
    server_id = ui.post("/api/servers", json=server).json()["server"]["id"]
    for action in ("stop", "start", "reboot"):
        ui.post(f"/api/servers/{server_id}/action", json={"action": action})
    ui.delete(f"/api/servers/{server_id}")

    assert events(db, after) == [
        "port.create.end",
        "port.update.end",
        "compute.instance.create.end",
        "compute.instance.power_off.end",
        "compute.instance.power_on.end",
        "compute.instance.reboot.end",
        "port.delete.end",
        "compute.instance.shutdown.end",
        "compute.instance.delete.end",
    ]
    shown = ui.get("/api/notifications").json()
    assert shown["notifications"][-1]["event_type"] == "compute.instance.delete.end"
    missing = {**server, "network_id": "missing"}
    assert ui.post("/api/servers", json=missing).status_code == 400
