"""Designate DNS API (v2) routes for OpenStack emulator.

Zones and recordsets, scoped to the token's project. Designate creates and
changes asynchronously; the emulator applies every change at once, so a zone or
recordset is ``ACTIVE`` as soon as it is created, while the response code (202)
is the one Designate sends.
"""

from typing import Any

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from emulator.core.database import db
from emulator.core.exceptions import DesignateAPIError, DesignateError
from emulator.core.models import DnsZone
from emulator.core.simple_auth import validate_token_simple

router = APIRouter(tags=["designate"])


class _Scope:
    """The projects a request may see: one project, or every project."""

    def __init__(self, project_id: str, all_projects: bool) -> None:
        self.project_id = project_id
        self.all_projects = all_projects


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes")


def _scope(
    auth_token: str | None,
    all_projects: str | None,
    sudo_project_id: str | None,
) -> _Scope:
    """Resolve the request's project as Designate does.

    A token sees its own project. An admin may widen that to every project with
    ``X-Auth-All-Projects: true`` or act as another project with
    ``X-Auth-Sudo-Project-Id``; for anyone else either header is a 403. With no
    token the emulator acts as the admin project, as the other services do.
    """
    if not auth_token:
        project_id, is_admin = "admin", True
    else:
        token = validate_token_simple(auth_token, "Designate")
        project_id, is_admin = token.project_id, token.is_admin
    wants_all = _truthy(all_projects)
    if (wants_all or sudo_project_id) and not is_admin:
        raise DesignateAPIError(403, "forbidden", "You are not authorized to perform this action")
    if sudo_project_id:
        return _Scope(sudo_project_id, False)
    return _Scope(project_id, wants_all)


def _zone_dict(zone: DnsZone) -> dict[str, Any]:
    return zone.to_dict(shared=db.dns_zone_is_shared(zone.id))


def _error(exc: DesignateError) -> DesignateAPIError:
    return DesignateAPIError(exc.status_code, exc.designate_type, exc.message)


def _not_found(what: str) -> DesignateAPIError:
    kind = {
        "Zone": "zone_not_found",
        "RecordSet": "recordset_not_found",
        "SharedZone": "shared_zone_not_found",
    }[what]
    return DesignateAPIError(404, kind, f"Could not find {what}")


def _page(request: Request, items: list[dict[str, Any]], key: str) -> dict[str, Any]:
    """A Designate collection: the items, a self link and the total count.

    ``limit``/``marker`` page as Designate does, with a ``next`` link while
    items remain; openstacksdk follows it.
    """
    total = len(items)
    marker = request.query_params.get("marker")
    if marker:
        ids = [item["id"] for item in items]
        if marker not in ids:
            raise DesignateAPIError(400, "invalid_marker", "Marker not found")
        items = items[ids.index(marker) + 1 :]
    links: dict[str, str] = {"self": str(request.url)}
    limit_param = request.query_params.get("limit")
    if limit_param:
        try:
            limit = int(limit_param)
        except ValueError as exc:
            raise DesignateAPIError(400, "invalid_limit", "limit must be an integer") from exc
        if limit < 1:
            raise DesignateAPIError(400, "invalid_limit", "limit must be greater than 0")
        if len(items) > limit:
            items = items[:limit]
            params = dict(request.query_params)
            params["marker"] = items[-1]["id"]
            links["next"] = str(request.url.replace_query_params(**params))
    return {key: items, "links": links, "metadata": {"total_count": total}}


# Request models


class ZoneCreateRequest(BaseModel):
    """Body of ``POST /v2/zones``."""

    model_config = ConfigDict(extra="ignore")

    name: str
    email: str | None = None
    ttl: int | None = None
    description: str | None = None
    type: str = "PRIMARY"
    masters: list[str] | None = None
    attributes: dict[str, str] | None = None


class ZoneUpdateRequest(BaseModel):
    """Body of ``PATCH /v2/zones/{zone_id}``. The name cannot change."""

    model_config = ConfigDict(extra="forbid")

    email: str | None = None
    ttl: int | None = None
    description: str | None = None


class RecordSetCreateRequest(BaseModel):
    """Body of ``POST /v2/zones/{zone_id}/recordsets``."""

    model_config = ConfigDict(extra="ignore")

    name: str
    type: str
    records: list[str]
    ttl: int | None = None
    description: str | None = None


class RecordSetUpdateRequest(BaseModel):
    """Body of ``PUT /v2/zones/{zone_id}/recordsets/{recordset_id}``."""

    model_config = ConfigDict(extra="forbid")

    records: list[str] | None = None
    ttl: int | None = None
    description: str | None = None


# Versions


@router.get("/")
async def get_versions() -> dict[str, Any]:
    """List API versions."""
    return {
        "versions": [
            {"id": "v2.1", "status": "CURRENT", "links": [{"rel": "self", "href": "/v2/"}]},
            {"id": "v2.0", "status": "SUPPORTED", "links": [{"rel": "self", "href": "/v2/"}]},
        ]
    }


@router.get("/v2")
@router.get("/v2/")
async def get_v2() -> dict[str, Any]:
    """Describe the v2 API."""
    return {
        "version": {"id": "v2.1", "status": "CURRENT", "links": [{"rel": "self", "href": "/v2/"}]}
    }


# Zones


@router.get("/v2/zones")
async def list_zones(
    request: Request,
    name: str | None = Query(default=None),
    status: str | None = Query(default=None),
    type: str | None = Query(default=None),
    email: str | None = Query(default=None),
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
    x_auth_all_projects: str | None = Header(None, alias="X-Auth-All-Projects"),
    x_auth_sudo_project_id: str | None = Header(None, alias="X-Auth-Sudo-Project-Id"),
) -> dict[str, Any]:
    """List the zones of the request's project."""
    scope = _scope(x_auth_token, x_auth_all_projects, x_auth_sudo_project_id)
    zones = db.list_dns_zones(
        project_id=scope.project_id,
        all_projects=scope.all_projects,
        name=name,
        status=status,
        zone_type=type,
        email=email,
    )
    return _page(request, [_zone_dict(z) for z in zones], "zones")


@router.post("/v2/zones", response_model=None)
async def create_zone(
    body: ZoneCreateRequest,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
    x_auth_all_projects: str | None = Header(None, alias="X-Auth-All-Projects"),
    x_auth_sudo_project_id: str | None = Header(None, alias="X-Auth-Sudo-Project-Id"),
) -> JSONResponse:
    """Create a zone. Designate answers 202 Accepted."""
    scope = _scope(x_auth_token, x_auth_all_projects, x_auth_sudo_project_id)
    try:
        zone = db.create_dns_zone(
            name=body.name,
            project_id=scope.project_id,
            email=body.email,
            ttl=body.ttl,
            description=body.description,
            zone_type=body.type,
            masters=body.masters,
            attributes=body.attributes,
        )
    except DesignateError as exc:
        raise _error(exc) from exc
    return JSONResponse(status_code=202, content=_zone_dict(zone))


@router.get("/v2/zones/{zone_id}")
async def get_zone(
    zone_id: str,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
    x_auth_all_projects: str | None = Header(None, alias="X-Auth-All-Projects"),
    x_auth_sudo_project_id: str | None = Header(None, alias="X-Auth-Sudo-Project-Id"),
) -> dict[str, Any]:
    """Show a zone."""
    scope = _scope(x_auth_token, x_auth_all_projects, x_auth_sudo_project_id)
    zone = db.get_dns_zone(zone_id, project_id=scope.project_id, all_projects=scope.all_projects)
    if zone is None:
        raise _not_found("Zone")
    return _zone_dict(zone)


@router.patch("/v2/zones/{zone_id}", response_model=None)
async def update_zone(
    zone_id: str,
    body: ZoneUpdateRequest,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
    x_auth_all_projects: str | None = Header(None, alias="X-Auth-All-Projects"),
    x_auth_sudo_project_id: str | None = Header(None, alias="X-Auth-Sudo-Project-Id"),
) -> JSONResponse:
    """Update a zone's email, TTL or description. Designate answers 202."""
    scope = _scope(x_auth_token, x_auth_all_projects, x_auth_sudo_project_id)
    try:
        zone = db.update_dns_zone(
            zone_id,
            project_id=scope.project_id,
            all_projects=scope.all_projects,
            email=body.email,
            ttl=body.ttl,
            description=body.description,
        )
    except DesignateError as exc:
        raise _error(exc) from exc
    if zone is None:
        raise _not_found("Zone")
    return JSONResponse(status_code=202, content=_zone_dict(zone))


@router.delete("/v2/zones/{zone_id}", response_model=None)
async def delete_zone(
    zone_id: str,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
    x_auth_all_projects: str | None = Header(None, alias="X-Auth-All-Projects"),
    x_auth_sudo_project_id: str | None = Header(None, alias="X-Auth-Sudo-Project-Id"),
    x_designate_delete_shares: str | None = Header(None, alias="X-Designate-Delete-Shares"),
) -> JSONResponse:
    """Delete a zone and its recordsets. Designate answers 202 with the zone.

    A shared zone is deleted only with ``X-Designate-Delete-Shares: true``,
    which deletes its shares along with it.
    """
    scope = _scope(x_auth_token, x_auth_all_projects, x_auth_sudo_project_id)
    try:
        zone = db.delete_dns_zone(
            zone_id,
            project_id=scope.project_id,
            all_projects=scope.all_projects,
            delete_shares=_truthy(x_designate_delete_shares),
        )
    except DesignateError as exc:
        raise _error(exc) from exc
    if zone is None:
        raise _not_found("Zone")
    return JSONResponse(status_code=202, content=_zone_dict(zone))


# Recordsets


@router.get("/v2/zones/{zone_id}/recordsets")
async def list_zone_recordsets(
    zone_id: str,
    request: Request,
    name: str | None = Query(default=None),
    type: str | None = Query(default=None),
    data: str | None = Query(default=None),
    status: str | None = Query(default=None),
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
    x_auth_all_projects: str | None = Header(None, alias="X-Auth-All-Projects"),
    x_auth_sudo_project_id: str | None = Header(None, alias="X-Auth-Sudo-Project-Id"),
) -> dict[str, Any]:
    """List the recordsets of a zone, SOA and NS included."""
    scope = _scope(x_auth_token, x_auth_all_projects, x_auth_sudo_project_id)
    rsets = db.list_dns_recordsets(
        zone_id=zone_id,
        project_id=scope.project_id,
        all_projects=scope.all_projects,
        name=name,
        rs_type=type,
        data=data,
        status=status,
    )
    if rsets is None:
        raise _not_found("Zone")
    return _page(request, [rs.to_dict() for rs in rsets], "recordsets")


@router.get("/v2/recordsets")
async def list_recordsets(
    request: Request,
    name: str | None = Query(default=None),
    type: str | None = Query(default=None),
    data: str | None = Query(default=None),
    status: str | None = Query(default=None),
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
    x_auth_all_projects: str | None = Header(None, alias="X-Auth-All-Projects"),
    x_auth_sudo_project_id: str | None = Header(None, alias="X-Auth-Sudo-Project-Id"),
) -> dict[str, Any]:
    """List the recordsets of every zone the request's project can see."""
    scope = _scope(x_auth_token, x_auth_all_projects, x_auth_sudo_project_id)
    rsets = db.list_dns_recordsets(
        project_id=scope.project_id,
        all_projects=scope.all_projects,
        name=name,
        rs_type=type,
        data=data,
        status=status,
    )
    return _page(request, [rs.to_dict() for rs in rsets or []], "recordsets")


@router.post("/v2/zones/{zone_id}/recordsets", response_model=None)
async def create_recordset(
    zone_id: str,
    body: RecordSetCreateRequest,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
    x_auth_all_projects: str | None = Header(None, alias="X-Auth-All-Projects"),
    x_auth_sudo_project_id: str | None = Header(None, alias="X-Auth-Sudo-Project-Id"),
) -> JSONResponse:
    """Create a recordset. Designate answers 202 Accepted."""
    scope = _scope(x_auth_token, x_auth_all_projects, x_auth_sudo_project_id)
    try:
        rs = db.create_dns_recordset(
            zone_id=zone_id,
            name=body.name,
            rs_type=body.type,
            records=body.records,
            project_id=scope.project_id,
            all_projects=scope.all_projects,
            ttl=body.ttl,
            description=body.description,
        )
    except DesignateError as exc:
        raise _error(exc) from exc
    if rs is None:
        raise _not_found("Zone")
    return JSONResponse(status_code=202, content=rs.to_dict())


@router.get("/v2/zones/{zone_id}/recordsets/{recordset_id}")
async def get_recordset(
    zone_id: str,
    recordset_id: str,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
    x_auth_all_projects: str | None = Header(None, alias="X-Auth-All-Projects"),
    x_auth_sudo_project_id: str | None = Header(None, alias="X-Auth-Sudo-Project-Id"),
) -> dict[str, Any]:
    """Show a recordset."""
    scope = _scope(x_auth_token, x_auth_all_projects, x_auth_sudo_project_id)
    rs = db.get_dns_recordset(
        zone_id, recordset_id, project_id=scope.project_id, all_projects=scope.all_projects
    )
    if rs is None:
        raise _not_found("RecordSet")
    return rs.to_dict()


@router.put("/v2/zones/{zone_id}/recordsets/{recordset_id}", response_model=None)
async def update_recordset(
    zone_id: str,
    recordset_id: str,
    request: Request,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
    x_auth_all_projects: str | None = Header(None, alias="X-Auth-All-Projects"),
    x_auth_sudo_project_id: str | None = Header(None, alias="X-Auth-Sudo-Project-Id"),
) -> JSONResponse:
    """Update a recordset's records, TTL or description. Designate answers 202.

    ``"ttl": null`` clears the TTL so the zone's applies again, which is why the
    raw body is read: the model cannot tell a null from a missing key.
    """
    scope = _scope(x_auth_token, x_auth_all_projects, x_auth_sudo_project_id)
    raw = await request.json()
    try:
        body = RecordSetUpdateRequest.model_validate(raw)
    except ValueError as exc:
        raise DesignateAPIError(
            400, "invalid_object", f"Provided object does not match schema: {exc}"
        ) from exc
    try:
        rs = db.update_dns_recordset(
            zone_id,
            recordset_id,
            project_id=scope.project_id,
            all_projects=scope.all_projects,
            records=body.records,
            ttl=body.ttl,
            description=body.description,
            clear_ttl="ttl" in raw and raw["ttl"] is None,
        )
    except DesignateError as exc:
        raise _error(exc) from exc
    if rs is None:
        raise _not_found("RecordSet")
    return JSONResponse(status_code=202, content=rs.to_dict())


@router.delete("/v2/zones/{zone_id}/recordsets/{recordset_id}", response_model=None)
async def delete_recordset(
    zone_id: str,
    recordset_id: str,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
    x_auth_all_projects: str | None = Header(None, alias="X-Auth-All-Projects"),
    x_auth_sudo_project_id: str | None = Header(None, alias="X-Auth-Sudo-Project-Id"),
) -> JSONResponse:
    """Delete a recordset. Designate answers 202 with the recordset."""
    scope = _scope(x_auth_token, x_auth_all_projects, x_auth_sudo_project_id)
    try:
        rs = db.delete_dns_recordset(
            zone_id, recordset_id, project_id=scope.project_id, all_projects=scope.all_projects
        )
    except DesignateError as exc:
        raise _error(exc) from exc
    if rs is None:
        raise _not_found("RecordSet")
    return JSONResponse(status_code=202, content=rs.to_dict())


# Zone shares


class ZoneShareCreateRequest(BaseModel):
    """Body of ``POST /v2/zones/{zone_id}/shares``."""

    model_config = ConfigDict(extra="forbid")

    target_project_id: str


@router.get("/v2/zones/{zone_id}/shares")
async def list_zone_shares(
    zone_id: str,
    request: Request,
    target_project_id: str | None = Query(default=None),
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
    x_auth_all_projects: str | None = Header(None, alias="X-Auth-All-Projects"),
    x_auth_sudo_project_id: str | None = Header(None, alias="X-Auth-Sudo-Project-Id"),
) -> dict[str, Any]:
    """List the shares of a zone."""
    scope = _scope(x_auth_token, x_auth_all_projects, x_auth_sudo_project_id)
    shares = db.list_dns_zone_shares(
        zone_id,
        project_id=scope.project_id,
        all_projects=scope.all_projects,
        target_project_id=target_project_id,
    )
    if shares is None:
        raise _not_found("Zone")
    return _page(request, [share.to_dict() for share in shares], "shared_zones")


@router.post("/v2/zones/{zone_id}/shares", response_model=None)
async def create_zone_share(
    zone_id: str,
    body: ZoneShareCreateRequest,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
    x_auth_all_projects: str | None = Header(None, alias="X-Auth-All-Projects"),
    x_auth_sudo_project_id: str | None = Header(None, alias="X-Auth-Sudo-Project-Id"),
) -> JSONResponse:
    """Share a zone with another project. Designate answers 201."""
    scope = _scope(x_auth_token, x_auth_all_projects, x_auth_sudo_project_id)
    try:
        share = db.create_dns_zone_share(
            zone_id,
            body.target_project_id,
            project_id=scope.project_id,
            all_projects=scope.all_projects,
        )
    except DesignateError as exc:
        raise _error(exc) from exc
    if share is None:
        raise _not_found("Zone")
    return JSONResponse(status_code=201, content=share.to_dict())


@router.get("/v2/zones/{zone_id}/shares/{share_id}")
async def get_zone_share(
    zone_id: str,
    share_id: str,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
    x_auth_all_projects: str | None = Header(None, alias="X-Auth-All-Projects"),
    x_auth_sudo_project_id: str | None = Header(None, alias="X-Auth-Sudo-Project-Id"),
) -> dict[str, Any]:
    """Show a zone share."""
    scope = _scope(x_auth_token, x_auth_all_projects, x_auth_sudo_project_id)
    share = db.get_dns_zone_share(
        zone_id, share_id, project_id=scope.project_id, all_projects=scope.all_projects
    )
    if share is None:
        raise _not_found("SharedZone")
    return share.to_dict()


@router.delete("/v2/zones/{zone_id}/shares/{share_id}", status_code=204, response_model=None)
async def delete_zone_share(
    zone_id: str,
    share_id: str,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
    x_auth_all_projects: str | None = Header(None, alias="X-Auth-All-Projects"),
    x_auth_sudo_project_id: str | None = Header(None, alias="X-Auth-Sudo-Project-Id"),
) -> None:
    """Stop sharing a zone."""
    scope = _scope(x_auth_token, x_auth_all_projects, x_auth_sudo_project_id)
    try:
        deleted = db.delete_dns_zone_share(
            zone_id, share_id, project_id=scope.project_id, all_projects=scope.all_projects
        )
    except DesignateError as exc:
        raise _error(exc) from exc
    if not deleted:
        raise _not_found("SharedZone")
