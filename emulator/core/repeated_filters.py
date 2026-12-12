"""Neutron's repeated list filters: ``?port_id=a&port_id=b`` matches either.

neutronclient sends a list filter as the same parameter repeated, and Neutron
ORs the values. A route declaring the parameter as ``str`` would keep only the
last one, so a client asking for the floating IPs of two ports would get one
port's, and conclude the other's are gone.

Rather than widen every route and database filter, this middleware takes the
repeated filters out of the query, lets the route answer without them, and
keeps the listed items whose field holds any of the values. A filter given once
reaches the route untouched.
"""

import json
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any
from urllib.parse import parse_qsl, urlencode

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

# Filters on a single-valued field. List-valued ones (fixed_ips, tags) and
# paging or field selection keep their own meaning.
NEUTRON_ID_FILTERS = frozenset(
    {
        "id",
        "name",
        "network_id",
        "subnet_id",
        "device_id",
        "device_owner",
        "port_id",
        "router_id",
        "floating_network_id",
        "security_group_id",
        "remote_group_id",
        "object_id",
        "object_type",
        "target_tenant",
        "tenant_id",
        "project_id",
        "status",
    }
)

# A tenant filter matches either spelling of the owner field.
_OWNER_FIELDS = ("tenant_id", "project_id")


def _matches(item: dict[str, Any], key: str, values: set[str]) -> bool:
    fields = _OWNER_FIELDS if key in _OWNER_FIELDS else (key,)
    return any(str(item.get(field)) in values for field in fields if field in item)


class RepeatedFilterMiddleware:
    def __init__(self, app: ASGIApp, keys: frozenset[str] = NEUTRON_ID_FILTERS) -> None:
        self.app = app
        self.keys = keys

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "GET":
            await self.app(scope, receive, send)
            return
        pairs = parse_qsl(scope.get("query_string", b"").decode(), keep_blank_values=True)
        counts: dict[str, int] = {}
        for key, _ in pairs:
            counts[key] = counts.get(key, 0) + 1
        repeated = {k for k, n in counts.items() if n > 1 and k in self.keys}
        if not repeated:
            await self.app(scope, receive, send)
            return

        wanted = {k: {v for key, v in pairs if key == k} for k in repeated}
        inner = dict(scope)
        inner["query_string"] = urlencode([(k, v) for k, v in pairs if k not in repeated]).encode()

        start: Message = {}
        body = bytearray()

        async def capture(message: Message) -> None:
            nonlocal start
            if message["type"] == "http.response.start":
                start = message
            elif message["type"] == "http.response.body":
                body.extend(message.get("body", b""))
                if not message.get("more_body", False):
                    await self._send_filtered(send, start, bytes(body), wanted)

        await self.app(inner, receive, capture)

    @staticmethod
    async def _send_filtered(
        send: Send, start: Message, body: bytes, wanted: dict[str, set[str]]
    ) -> None:
        headers = list(start.get("headers", []))
        is_json = any(
            name.lower() == b"content-type" and b"json" in value for name, value in headers
        )
        if start.get("status") == 200 and is_json:
            try:
                data = json.loads(body)
            except ValueError:
                data = None
            if isinstance(data, dict):
                fields = {
                    f for k in wanted for f in (_OWNER_FIELDS if k in _OWNER_FIELDS else (k,))
                }
                for key, value in data.items():
                    # The resource list, not the "<resources>_links" paging list.
                    if (
                        isinstance(value, list)
                        and all(isinstance(i, dict) for i in value)
                        and any(fields & i.keys() for i in value)
                    ):
                        data[key] = [
                            item
                            for item in value
                            if all(_matches(item, k, vals) for k, vals in wanted.items())
                        ]
                body = json.dumps(data).encode()
                headers = [(n, v) for n, v in headers if n.lower() != b"content-length"]
                headers.append((b"content-length", str(len(body)).encode()))
        await send({**start, "headers": headers})
        await send({"type": "http.response.body", "body": body, "more_body": False})
