"""Placement API endpoints for OpenStack emulator.

Implements the subset of the OpenStack Placement API (microversion 1.0) that
Waldur and other clients use for scheduling and quota inspection: resource
providers, their inventories, usages, traits and allocations. Allocations are
derived from the servers (their flavors), so they always match Nova.
"""

from typing import Any

from fastapi import APIRouter, Body, Header, HTTPException, Query

from emulator.core.database import db
from emulator.core.simple_auth import validate_token_simple

router = APIRouter()


def _require_token(auth_token: str | None) -> None:
    """Validate caller's token; raises 401 on failure."""
    validate_token_simple(auth_token, "Placement")


@router.get("/")
async def get_versions() -> dict[str, Any]:
    """Return the Placement API version document."""
    return {
        "versions": [
            {
                "id": "v1.0",
                "status": "CURRENT",
                "min_version": "1.0",
                "max_version": "1.39",
                "links": [{"rel": "self", "href": "/"}],
            }
        ]
    }


def _parse_resources(resources: str) -> dict[str, int]:
    """Parse a Placement ``resources`` query (``VCPU:2,MEMORY_MB:2048``)."""
    parsed: dict[str, int] = {}
    for item in resources.split(","):
        item = item.strip()
        if not item:
            continue
        resource_class, sep, amount = item.partition(":")
        if not sep:
            raise HTTPException(
                status_code=400,
                detail=f"Malformed resources query member: {item!r}",
            )
        try:
            parsed[resource_class.strip()] = int(amount)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=f"Non-integer amount in resources query member: {item!r}",
            )
    return parsed


@router.get("/allocation_candidates")
async def get_allocation_candidates(
    resources: str = Query(...),
    required: str | None = Query(None),
    limit: int | None = Query(None),
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
) -> dict[str, Any]:
    """Pre-flight scheduler check: which providers can satisfy `resources`.

    `resources` is comma-joined ``CLASS:amount`` (e.g. ``VCPU:2,MEMORY_MB:2048``);
    `required` is an optional comma-joined trait list. Returns the Placement
    allocation-candidates document. ``allocation_requests`` is empty when the
    cloud cannot currently place the request.
    """
    _require_token(x_auth_token)
    parsed = _parse_resources(resources)
    required_traits = [t for t in required.split(",") if t] if required else None
    return db.get_allocation_candidates(parsed, required=required_traits, limit=limit)


@router.get("/resource_providers")
async def list_resource_providers(
    name: str | None = Query(None),
    uuid: str | None = Query(None),
    in_tree: str | None = Query(None),
    member_of: str | None = Query(None),
    resources: str | None = Query(None),
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
) -> dict[str, Any]:
    """List resource providers."""
    _require_token(x_auth_token)
    providers = db.list_resource_providers(name=name, uuid=uuid)
    return {"resource_providers": [p.to_dict() for p in providers]}


@router.get("/resource_providers/{provider_uuid}")
async def get_resource_provider(
    provider_uuid: str,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
) -> dict[str, Any]:
    """Get a single resource provider."""
    _require_token(x_auth_token)
    provider = db.get_resource_provider(provider_uuid)
    if provider is None:
        raise HTTPException(status_code=404, detail="No resource provider found")
    return provider.to_dict()


@router.get("/resource_providers/{provider_uuid}/inventories")
async def get_provider_inventories(
    provider_uuid: str,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
) -> dict[str, Any]:
    """Get inventories (capacity per resource class) for a resource provider."""
    _require_token(x_auth_token)
    inventories = db.get_resource_provider_inventories(provider_uuid)
    if inventories is None:
        raise HTTPException(status_code=404, detail="No resource provider found")
    return inventories


@router.get("/resource_providers/{provider_uuid}/usages")
async def get_provider_usages(
    provider_uuid: str,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
) -> dict[str, Any]:
    """Get current usage (per resource class) for a resource provider."""
    _require_token(x_auth_token)
    usages = db.get_resource_provider_usages(provider_uuid)
    if usages is None:
        raise HTTPException(status_code=404, detail="No resource provider found")
    return usages


@router.get("/resource_providers/{provider_uuid}/aggregates")
async def get_provider_aggregates(
    provider_uuid: str,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
) -> dict[str, Any]:
    """Get aggregates associated with a resource provider (always empty in emulator)."""
    _require_token(x_auth_token)
    provider = db.get_resource_provider(provider_uuid)
    if provider is None:
        raise HTTPException(status_code=404, detail="No resource provider found")
    return {
        "aggregates": [],
        "resource_provider_generation": provider.generation,
    }


@router.get("/resource_providers/{provider_uuid}/traits")
async def get_provider_traits(
    provider_uuid: str,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
) -> dict[str, Any]:
    """Get the traits of a resource provider."""
    _require_token(x_auth_token)
    provider = db.get_resource_provider(provider_uuid)
    if provider is None:
        raise HTTPException(status_code=404, detail="No resource provider found")
    return {
        "traits": list(provider.traits),
        "resource_provider_generation": provider.generation,
    }


@router.put("/resource_providers/{provider_uuid}/traits")
async def set_provider_traits(
    provider_uuid: str,
    body: dict[str, Any] = Body(...),
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
) -> dict[str, Any]:
    """Replace a resource provider's traits; the generation must be current."""
    _require_token(x_auth_token)
    traits = body.get("traits")
    generation = body.get("resource_provider_generation")
    if (
        not isinstance(traits, list)
        or not all(isinstance(t, str) and t for t in traits)
        or not isinstance(generation, int)
    ):
        raise HTTPException(
            status_code=400,
            detail="'traits' (a list of names) and 'resource_provider_generation' are required",
        )
    try:
        provider = db.set_resource_provider_traits(provider_uuid, traits, generation)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if provider is None:
        raise HTTPException(status_code=404, detail="No resource provider found")
    return {"traits": list(provider.traits), "resource_provider_generation": provider.generation}


@router.get("/resource_providers/{provider_uuid}/allocations")
async def get_provider_allocations(
    provider_uuid: str,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
) -> dict[str, Any]:
    """Get the allocations against a resource provider, by consumer."""
    _require_token(x_auth_token)
    allocations = db.get_provider_allocations(provider_uuid)
    if allocations is None:
        raise HTTPException(status_code=404, detail="No resource provider found")
    return allocations


@router.get("/allocations/{consumer_uuid}")
async def get_consumer_allocations(
    consumer_uuid: str,
    x_auth_token: str | None = Header(None, alias="X-Auth-Token"),
) -> dict[str, Any]:
    """Get a consumer's (a server's) allocations, by resource provider.

    Placement answers 200 with empty allocations for a consumer it doesn't know.
    """
    _require_token(x_auth_token)
    return db.get_consumer_allocations(consumer_uuid)
