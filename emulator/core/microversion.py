"""The API microversion a request asks for.

Clients name it in ``OpenStack-API-Version: <service> <X.Y>`` (several services
may be listed, comma-separated) or, for Nova, in the older
``X-OpenStack-Nova-API-Version: <X.Y>``. ``latest`` means the newest the
service supports. A request naming none gets the service's minimum, as in
OpenStack, so a response changes shape only when the client asked for it.
"""

from fastapi import Request

Version = tuple[int, int]

NOVA_MIN: Version = (2, 1)
NOVA_MAX: Version = (2, 87)


def _parse(value: str, maximum: Version) -> Version | None:
    value = value.strip().lower()
    if value == "latest":
        return maximum
    major, _, minor = value.partition(".")
    if not (major.isdigit() and minor.isdigit()):
        return None
    return min((int(major), int(minor)), maximum)


def requested(
    request: Request | None,
    service: str = "compute",
    minimum: Version = NOVA_MIN,
    maximum: Version = NOVA_MAX,
    legacy_header: str | None = "X-OpenStack-Nova-API-Version",
) -> Version:
    """The microversion ``request`` asks of ``service``, within its range."""
    if request is None:
        return minimum
    header = request.headers.get("OpenStack-API-Version", "")
    for part in header.split(","):
        name, _, value = part.strip().partition(" ")
        if name.lower() == service:
            parsed = _parse(value, maximum)
            if parsed is not None:
                return max(parsed, minimum)
    if legacy_header and request.headers.get(legacy_header):
        parsed = _parse(request.headers[legacy_header], maximum)
        if parsed is not None:
            return max(parsed, minimum)
    return minimum
