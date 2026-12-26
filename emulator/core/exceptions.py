"""Common exception handlers for OpenStack emulator services."""

import logging
import traceback

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

# fastapi.HTTPException subclasses this one, so handling the Starlette class
# covers both application-raised errors and the router's own 404/405.
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


class PortInUseError(Exception):
    """A port is already bound to a device and cannot be attached."""

    def __init__(self, port_id: str) -> None:
        self.port_id = port_id
        super().__init__(f"Port {port_id} is still in use.")


class SecurityGroupInUseError(Exception):
    """A security group is still bound to a port and cannot be deleted.

    Neutron's ``delete_security_group`` checks the port bindings first and
    raises ``SecurityGroupInUse`` (409) for any caller, admin included.
    """

    def __init__(self, security_group_id: str) -> None:
        self.security_group_id = security_group_id
        super().__init__(f"Security Group {security_group_id} in use.")


class SecurityGroupCannotRemoveDefaultError(Exception):
    """A non-admin caller tried to delete its project's default security group.

    Neutron raises ``SecurityGroupCannotRemoveDefault`` (409) only when
    ``not context.is_admin``; an admin may delete it, which is how a project's
    resources are cleaned up before the project goes away.
    """

    def __init__(self) -> None:
        super().__init__("Insufficient rights for removing default security group.")


class PortNotFoundError(Exception):
    """A server was booted against a port or network that does not exist."""

    def __init__(self, resource_id: str) -> None:
        self.resource_id = resource_id
        super().__init__(f"Port or network {resource_id} could not be found.")


class InvalidFixedIPError(Exception):
    """A fixed IP does not belong to any subnet of the target network."""

    def __init__(self, ip: str, network_id: str) -> None:
        self.ip = ip
        self.network_id = network_id
        super().__init__(f"Fixed IP {ip} is not a valid ip address for network {network_id}.")


class FixedIPAlreadyInUseError(Exception):
    """A fixed IP is already allocated to another port on the network."""

    def __init__(self, ip: str, network_id: str, subnet_id: str = "") -> None:
        self.ip = ip
        self.network_id = network_id
        # Neutron reports the conflict against the *subnet*, not the network.
        # Clients quote the message back to operators, so keep the wording.
        self.subnet_id = subnet_id
        super().__init__(f"Fixed IP {ip} is already in use.")


class IpAddressGenerationFailureError(Exception):
    """A network's subnets have no free address left to allocate.

    Neutron's ``IpAddressGenerationFailure`` subclasses ``Conflict``, so the API
    answers 409. Distinct from "network not found" on purpose: clients act on the
    difference — Waldur catches the exhaustion errors specifically to tell the
    operator the external pool is full rather than reporting a broken
    configuration.

    Note this is *not* the same as a network with no subnets at all. Neutron
    treats that as "not an error" (``Subnet.network_has_no_subnet``) and hands
    back a port with no fixed IPs; only a subnet that exists and cannot spare an
    address is a conflict.
    """

    def __init__(self, network_id: str) -> None:
        self.network_id = network_id
        super().__init__(f"No more IP addresses available on network {network_id}.")


class InvalidSubnetIpVersionError(Exception):
    """An IPv6 attribute was set on a subnet that is not IPv6.

    Neutron validates this in ``_validate_subnet``: ``ipv6_ra_mode`` and
    ``ipv6_address_mode`` are only meaningful for ``ip_version`` 6 and it
    answers 400 when either is supplied for an IPv4 subnet.
    """

    def __init__(self, attribute: str) -> None:
        self.attribute = attribute
        super().__init__(f"{attribute} is not valid when ip_version is 4")


class InvalidIpv6ModeError(Exception):
    """An ipv6_ra_mode/ipv6_address_mode value is not one Neutron accepts.

    Unlike the checks in ``_validate_subnet``, this one is an API-layer
    attribute validator (``type:values``), so Neutron wraps the validator's
    own message in "Invalid input for ... Reason: ...". The permitted modes
    never appear in it: ``validate_values`` renders ``valid_values_display``,
    which defaults to the literal string, so upstream really does say only
    "is not in valid_values".
    """

    def __init__(self, attribute: str, value: str) -> None:
        self.attribute = attribute
        self.value = value
        super().__init__(f"Invalid input for {attribute}. Reason: {value} is not in valid_values.")


class Ipv6PrefixLengthError(Exception):
    """A SLAAC or stateless subnet was created with a prefix that is not /64.

    Neutron's ``_validate_subnet`` refuses this outright: stateless address
    autoconfiguration derives a 64-bit interface identifier, so the prefix has
    to leave exactly 64 bits for it.
    """

    def __init__(self, cidr: str) -> None:
        self.cidr = cidr
        super().__init__(
            f"Invalid CIDR {cidr} for IPv6 address mode. "
            "OpenStack uses the EUI-64 address format, which requires the prefix to be /64"
        )


class ImmutableIpv6ModeError(Exception):
    """An attempt to change an address mode after the subnet was created.

    Both modes are ``allow_put: False`` in Neutron's subnet API definition, so
    a PUT naming either one is refused rather than silently ignored.
    """

    def __init__(self, attribute: str) -> None:
        self.attribute = attribute
        super().__init__(f"Cannot update read-only attribute {attribute}")


class AutoAddressSubnetError(Exception):
    """A fixed address was requested on a SLAAC/stateless subnet.

    Neutron's IPAM refuses to honour a caller-chosen address on a subnet whose
    addresses are derived from the prefix — the port gets its address from the
    prefix and its MAC, and nothing else is allocatable there.
    """

    def __init__(self, ip: str, subnet_id: str) -> None:
        self.ip = ip
        self.subnet_id = subnet_id
        super().__init__(
            f"IPv6 address {ip} cannot be directly assigned to a port on subnet "
            f"{subnet_id} as the subnet is configured for automatic addresses"
        )


class InvalidAllowedAddressPairError(Exception):
    """An allowed address pair Neutron will not accept.

    Neutron refuses a multicast address, and any prefix that collapses onto the
    multicast range — which is why ``::/0`` is refused while ``0.0.0.0/0``, the
    IPv4 default route, is exempted outright.

    These are API-layer attribute validators, so the validator's own message is
    wrapped in "Invalid input for ... Reason: ...". The wrapper ends with a full
    stop of its own, so a reason that already carries one yields two — as it
    does upstream.
    """

    def __init__(self, ip: str, reason: str) -> None:
        self.ip = ip
        self.reason = reason
        super().__init__(f"Invalid input for allowed_address_pairs. Reason: {reason}.")


class ScopeUnauthorizedError(Exception):
    """A token was requested for a scope the user holds no role on.

    Keystone refuses to mint such a token: ``TokenModel.mint`` runs
    ``_validate_project_scope``, which raises ``Unauthorized`` when a
    project-scoped token would carry no roles. Raised from the storage layer so
    the API layer can answer 401 with the same wording.
    """

    def __init__(self, user_id: str, project_id: str) -> None:
        self.user_id = user_id
        self.project_id = project_id
        super().__init__(f"User {user_id} has no access to project {project_id}")


class InstanceInvalidStateError(Exception):
    """A server action was asked of a server in a state that refuses it.

    Worded as Nova's ``InstanceInvalidState`` conflict, which clients match on:
    Waldur, for one, treats "while it is in vm_state stopped" on a stop as
    already done.
    """

    def __init__(self, action: str, server_id: str, attr: str, state: str | None) -> None:
        self.action = action
        self.server_id = server_id
        self.attr = attr
        self.state = state
        super().__init__(f"Cannot '{action}' instance {server_id} while it is in {attr} {state}")


class NeutronAPIError(StarletteHTTPException):
    """An error that must be rendered in Neutron's own envelope.

    Neutron does not use the ``{"error": ...}`` body the other services here
    share. It answers::

        {"NeutronError": {"type": "...", "message": "...", "detail": ""}}

    and the ``type`` is load-bearing, not decoration. python-neutronclient's
    ``exception_handler_v20`` looks up ``NeutronError.type`` and raises the
    matching ``<Type>Client`` class; with no ``NeutronError`` key it falls back
    to ``HTTP_EXCEPTION_MAP[status]`` — the generic *parent* class for that
    status.

    So emitting the shared envelope silently changes which exception a client
    sees: a caller that catches ``IpAddressAlreadyAllocatedClient`` never
    matches the ``Conflict`` produced by a typeless 409, and its whole recovery
    branch is skipped. Code under test then takes a different path here than it
    does against a real cloud, which is exactly the failure this class exists to
    prevent.
    """

    def __init__(
        self,
        status_code: int,
        neutron_type: str,
        message: str,
        detail: str = "",
    ) -> None:
        super().__init__(status_code=status_code, detail=message)
        self.neutron_type = neutron_type
        self.neutron_detail = detail


class DesignateError(Exception):
    """A Designate API error, raised by the database and rendered by the router.

    Designate answers with a flat body, not the shared ``{"error": ...}``
    envelope::

        {"code": 409, "type": "duplicate_zone", "message": "Duplicate Zone"}

    The ``type`` is what designate's own client and openstacksdk users match on
    (``duplicate_zone``, ``duplicate_recordset``, ``invalid_zone_name``), so it is
    kept here instead of being folded into the message.
    """

    def __init__(self, status_code: int, designate_type: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.designate_type = designate_type
        self.message = message


class DesignateAPIError(StarletteHTTPException):
    """An error rendered in Designate's own flat envelope."""

    def __init__(self, status_code: int, designate_type: str, message: str) -> None:
        super().__init__(status_code=status_code, detail=message)
        self.designate_type = designate_type


def add_openstack_exception_handlers(app: FastAPI) -> None:
    """Add OpenStack-style exception handlers to a FastAPI app.

    This function adds handlers for both HTTPException and generic Exception
    to format error responses in the OpenStack error format that clients expect.

    Args:
        app: The FastAPI application instance to add handlers to
    """

    # Registered ahead of the generic handler below. Starlette resolves a
    # handler by walking the exception's MRO, so the most specific registration
    # wins and NeutronAPIError keeps its own envelope while every other
    # HTTPException still gets the shared one.
    @app.exception_handler(NeutronAPIError)
    async def neutron_exception_handler(request: Request, exc: NeutronAPIError) -> JSONResponse:
        """Render a Neutron error the way Neutron does."""
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "NeutronError": {
                    "type": exc.neutron_type,
                    "message": exc.detail,
                    "detail": exc.neutron_detail,
                }
            },
        )

    @app.exception_handler(DesignateAPIError)
    async def designate_exception_handler(request: Request, exc: DesignateAPIError) -> JSONResponse:
        """Render a Designate error the way Designate does."""
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "code": exc.status_code,
                "type": exc.designate_type,
                "message": exc.detail,
            },
        )

    # Registered against the Starlette base class, not fastapi.HTTPException:
    # the router raises the Starlette one for an unmatched route, so handling
    # only the FastAPI subclass let those 404s fall through to Starlette's
    # default handler and return {"detail": "Not Found"} instead of the
    # OpenStack error body. Clients then saw two different shapes for 404
    # depending on whether the route existed.
    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """Handle HTTP exceptions in OpenStack error format."""
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "message": exc.detail,
                    "code": exc.status_code,
                }
            },
        )

    @app.exception_handler(Exception)
    async def openstack_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """Handle exceptions in OpenStack error format."""
        logger.error(f"Internal Server Error: {exc}")
        logger.error(traceback.format_exc())
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "message": str(exc),
                    "code": 500,
                }
            },
        )
