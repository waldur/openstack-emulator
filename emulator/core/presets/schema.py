"""Pydantic models for preset validation."""

from pydantic import BaseModel, Field


class SecurityGroupRuleConfig(BaseModel):
    """Configuration for a security group rule."""

    #: Fixed ID; a random one when unset. A rule repeating one of the default
    #: egress rules Neutron gives a new group takes that rule over.
    id: str | None = None
    description: str = ""
    direction: str = "ingress"
    protocol: str | None = None
    port_range_min: int | None = None
    port_range_max: int | None = None
    remote_ip_prefix: str | None = None
    #: Group (name in the same project, or ID) the rule admits; may be one
    #: declared later in the preset, or the rule's own group.
    remote_group: str | None = None
    ethertype: str = "IPv4"


class SecurityGroupConfig(BaseModel):
    """Configuration for a security group."""

    name: str
    #: Fixed ID; a random one when unset.
    id: str | None = None
    description: str = ""
    project: str | None = None
    rules: list[SecurityGroupRuleConfig] = Field(default_factory=list)


class SubnetConfig(BaseModel):
    """Configuration for a subnet."""

    name: str
    #: Fixed ID; a random one when unset.
    id: str | None = None
    cidr: str
    gateway: str | None = None
    enable_dhcp: bool = True
    dns_nameservers: list[str] = Field(default_factory=list)
    allocation_pools: list[dict[str, str]] = Field(default_factory=list)
    ip_version: int = 4
    #: ``slaac``, ``dhcpv6-stateful`` or ``dhcpv6-stateless``. On ``slaac`` and
    #: ``dhcpv6-stateless`` subnets a port's address comes from the prefix and
    #: its MAC, so a preset port gives ``mac_address`` to reproduce one.
    ipv6_ra_mode: str | None = None
    ipv6_address_mode: str | None = None
    description: str = ""
    #: Static routes handed out by DHCP: ``[{destination, nexthop}]``.
    host_routes: list[dict[str, str]] = Field(default_factory=list)


class NetworkConfig(BaseModel):
    """Configuration for a network."""

    name: str
    #: Fixed ID; a random one when unset.
    id: str | None = None
    project: str | None = None
    external: bool = False
    shared: bool = False
    subnets: list[SubnetConfig] = Field(default_factory=list)
    description: str = ""
    mtu: int = 1500
    port_security_enabled: bool = True
    #: Provider attributes: ``vxlan``, ``vlan``, ``flat``, ``geneve``...
    provider_network_type: str | None = None
    provider_physical_network: str | None = None
    provider_segmentation_id: int | None = None


class RouterInterfaceConfig(BaseModel):
    """A router interface: on a subnet (taking its gateway address), or on a port."""

    subnet: str | None = None
    port: str | None = None


class RouterConfig(BaseModel):
    """Configuration for a router."""

    name: str
    #: Fixed ID; a random one when unset.
    id: str | None = None
    project: str | None = None
    external_network: str | None = None
    interfaces: list[RouterInterfaceConfig] = Field(default_factory=list)
    description: str = ""
    #: Static routes: ``[{destination, nexthop}]``; the next hop must be on a
    #: subnet the router has an interface on.
    routes: list[dict[str, str]] = Field(default_factory=list)


class FloatingIPConfig(BaseModel):
    """Configuration for a floating IP."""

    project: str | None = None
    floating_network: str
    server: str | None = None
    fixed_ip: str | None = None
    #: Fixed ID; a random one when unset.
    id: str | None = None
    #: Floating address to take; allocated from the network's pool when unset.
    address: str | None = None
    #: Port (name or ID) to associate the floating IP with.
    port: str | None = None


class FixedIPConfig(BaseModel):
    """A fixed IP of a port."""

    #: Subnet (name or ID) the address belongs to.
    subnet: str
    #: Address to take; allocated from the subnet when unset.
    ip_address: str | None = None


class PortConfig(BaseModel):
    """Configuration for a Neutron port, created unbound."""

    name: str
    #: Fixed ID; a random one when unset.
    id: str | None = None
    network: str
    project: str | None = None
    description: str = ""
    mac_address: str | None = None
    fixed_ips: list[FixedIPConfig] = Field(default_factory=list)
    #: Security groups (names in the port's project, or IDs).
    security_groups: list[str] = Field(default_factory=list)
    port_security_enabled: bool = True
    #: ``[{ip_address, mac_address?}]``, e.g. a VIP shared by two servers.
    allowed_address_pairs: list[dict[str, str]] = Field(default_factory=list)


class RbacPolicyConfig(BaseModel):
    """A Neutron RBAC policy sharing a network or security group with projects."""

    #: Fixed ID; a random one when unset.
    id: str | None = None
    #: ``network`` or ``security_group``.
    object_type: str = "network"
    #: The shared object: a name (in the owner's project for a security group) or an ID.
    object: str
    #: ``access_as_shared``, or ``access_as_external`` for a network that
    #: projects may use for router gateways and floating IPs.
    action: str = "access_as_shared"
    #: Project (name or ID) the object is shared with, or ``*`` for all.
    target_project: str = "*"
    #: Owner; defaults to the object's project.
    project: str | None = None


class FlavorConfig(BaseModel):
    """Configuration for a Nova flavor.

    A flavor named like an existing one that no server uses replaces it, so a
    preset can give the standard flavor names its own IDs and sizes.
    """

    name: str
    #: Fixed ID; a random one when unset.
    id: str | None = None
    vcpus: int
    #: RAM in MiB.
    ram: int
    #: Root disk in GiB.
    disk: int = 0
    ephemeral: int = 0
    swap: int = 0
    is_public: bool = True


class ServerConfig(BaseModel):
    """Configuration for a server."""

    name: str
    project: str | None = None
    flavor: str = "m1.small"
    #: Image to boot from. Leave unset for a server that boots from a volume.
    image: str | None = None
    network: str | None = None
    networks: list[str] = Field(default_factory=list)
    security_groups: list[str] = Field(default_factory=list)
    key_name: str | None = None
    availability_zone: str | None = None
    metadata: dict[str, str] = Field(default_factory=dict)
    user_data: str | None = None
    #: Fixed ID; a random one when unset.
    id: str | None = None
    #: Existing ports (name or ID) to bind, as ``--nic port-id=...`` does.
    ports: list[str] = Field(default_factory=list)
    #: Volume (name or ID) the server boots from; attached as ``/dev/vda``.
    boot_volume: str | None = None


class VolumeAttachmentConfig(BaseModel):
    """Configuration for volume attachment."""

    server: str
    device: str | None = None


class VolumeConfig(BaseModel):
    """Configuration for a volume."""

    name: str
    project: str | None = None
    size: int = 10
    volume_type: str | None = None
    description: str = ""
    bootable: bool = False
    attach_to: str | None = None
    device: str | None = None
    #: Fixed ID; a random one when unset.
    id: str | None = None
    #: Image (name or ID) the volume was created from; makes it bootable.
    image: str | None = None


class SnapshotConfig(BaseModel):
    """Configuration for a volume snapshot."""

    name: str
    volume: str
    project: str | None = None
    description: str = ""


class PoolMemberConfig(BaseModel):
    """Configuration for a load balancer pool member."""

    server: str | None = None
    address: str | None = None
    port: int
    weight: int = 1


class PoolConfig(BaseModel):
    """Configuration for a load balancer pool."""

    name: str
    protocol: str = "HTTP"
    lb_algorithm: str = "ROUND_ROBIN"
    members: list[PoolMemberConfig] = Field(default_factory=list)


class ListenerConfig(BaseModel):
    """Configuration for a load balancer listener."""

    name: str
    protocol: str = "HTTP"
    port: int
    pool: PoolConfig | None = None


class LoadBalancerConfig(BaseModel):
    """Configuration for a load balancer."""

    name: str
    project: str | None = None
    vip_subnet: str
    vip_address: str | None = None
    listeners: list[ListenerConfig] = Field(default_factory=list)


class KeypairConfig(BaseModel):
    """Configuration for a keypair."""

    name: str
    user: str | None = None
    public_key: str | None = None


class ImageConfig(BaseModel):
    """Configuration for a Glance image."""

    name: str
    #: Fixed ID; a random one when unset.
    id: str | None = None
    visibility: str = "public"
    container_format: str = "bare"
    disk_format: str = "qcow2"
    min_disk: int = 0
    min_ram: int = 0
    size: int = 0
    os_distro: str | None = None
    os_version: str | None = None
    architecture: str = "x86_64"


class UserConfig(BaseModel):
    """Configuration for a user."""

    name: str
    #: Fixed ID; a random one when unset.
    id: str | None = None
    password: str = "password"
    email: str | None = None
    roles: list[str] = Field(default_factory=list)


class ProjectConfig(BaseModel):
    """Configuration for a project/tenant."""

    name: str
    #: Fixed ID; a random one when unset.
    id: str | None = None
    description: str = ""
    domain: str = "default"
    tags: list[str] = Field(default_factory=list)
    users: list[UserConfig] = Field(default_factory=list)
    #: Quota limits by their OpenStack names, across Nova (``instances``,
    #: ``cores``, ``ram``), Cinder (``volumes``, ``gigabytes``, ``snapshots``)
    #: and Neutron (``network``, ``subnet``, ``port``, ``router``,
    #: ``floatingip``, ``security_group``, ``security_group_rule``).
    quotas: dict[str, int] = Field(default_factory=dict)


class GroupConfig(BaseModel):
    """Configuration for a Keystone group."""

    name: str
    domain: str = "default"
    description: str = ""
    users: list[str] = Field(default_factory=list)
    #: Roles the group holds, as ``{"project": ..., "role": ...}`` pairs.
    role_assignments: list[dict[str, str]] = Field(default_factory=list)


class FederatedProtocolConfig(BaseModel):
    """One protocol of a user's federated identity."""

    protocol_id: str
    unique_id: str


class FederatedIdentityConfig(BaseModel):
    """A user's identity at one identity provider, as Keystone's ``federated``
    user attribute holds it."""

    idp_id: str
    protocols: list[FederatedProtocolConfig] = Field(min_length=1)


class UserRoleConfig(BaseModel):
    """A project role held by a standalone user."""

    project: str
    role: str


class KeystoneUserConfig(BaseModel):
    """A user declared on its own rather than under a project.

    Can stand in for a domain-specific identity backend whose Keystone user IDs
    are fixed (``id``), or for a user pre-provisioned for federated login
    (``federated``).
    """

    name: str
    #: Fixed Keystone user ID; a random one when unset.
    id: str | None = None
    #: Domain name (or ID) the user lives in.
    domain: str = "default"
    password: str = ""
    email: str = ""
    enabled: bool = True
    federated: list[FederatedIdentityConfig] = Field(default_factory=list)
    roles: list[UserRoleConfig] = Field(default_factory=list)


class KeystoneConfig(BaseModel):
    """Configuration for Keystone resources."""

    domains: list[str] = Field(default_factory=list)
    roles: list[str] = Field(default_factory=list)
    groups: list[GroupConfig] = Field(default_factory=list)
    projects: list[ProjectConfig] = Field(default_factory=list)
    users: list[KeystoneUserConfig] = Field(default_factory=list)


class VolumeTypeConfig(BaseModel):
    """Configuration for a Cinder volume type."""

    name: str
    #: Fixed ID; a random one when unset.
    id: str | None = None
    description: str = ""
    is_public: bool = True
    extra_specs: dict[str, str] = Field(default_factory=dict)


class SwiftContainerConfig(BaseModel):
    """Configuration for a Swift container."""

    name: str
    project: str | None = None


class SwiftAccountConfig(BaseModel):
    """Configuration for a Swift account and its quotas."""

    project: str
    quota_bytes: int | None = None
    quota_count: int | None = None
    metadata: dict[str, str] = Field(default_factory=dict)


class SwiftConfig(BaseModel):
    """Configuration for Swift resources."""

    accounts: list[SwiftAccountConfig] = Field(default_factory=list)
    containers: list[SwiftContainerConfig] = Field(default_factory=list)


class OidcClientConfig(BaseModel):
    """Configuration for an OpenID Provider relying party."""

    client_id: str
    client_secret: str = ""
    redirect_uris: list[str] = Field(default_factory=list)


class OidcUserConfig(BaseModel):
    """Configuration for an OpenID Provider end user."""

    username: str
    password: str = "password"
    email: str = ""
    name: str = ""
    groups: list[str] = Field(default_factory=list)
    claims: dict[str, str] = Field(default_factory=dict)


class IdentityProviderConfig(BaseModel):
    """Configuration for a Keystone identity provider."""

    id: str
    description: str = ""
    domain: str = "default"
    enabled: bool = True
    #: Issuer URLs whose tokens this provider trusts. Needed only when the
    #: bearer tokens come from an external provider rather than the embedded one.
    remote_ids: list[str] = Field(default_factory=list)


class MappingConfig(BaseModel):
    """Configuration for a Keystone attribute mapping."""

    id: str
    rules: list[dict] = Field(default_factory=list)


class ProtocolConfig(BaseModel):
    """Configuration for a federation protocol on an identity provider."""

    id: str
    identity_provider: str
    mapping: str


class FederationConfig(BaseModel):
    """Configuration for Keystone federation and the embedded provider."""

    identity_providers: list[IdentityProviderConfig] = Field(default_factory=list)
    mappings: list[MappingConfig] = Field(default_factory=list)
    protocols: list[ProtocolConfig] = Field(default_factory=list)
    oidc_clients: list[OidcClientConfig] = Field(default_factory=list)
    oidc_users: list[OidcUserConfig] = Field(default_factory=list)


class GlanceConfig(BaseModel):
    """Configuration for Glance resources."""

    images: list[ImageConfig] = Field(default_factory=list)


class NeutronConfig(BaseModel):
    """Configuration for Neutron resources."""

    networks: list[NetworkConfig] = Field(default_factory=list)
    routers: list[RouterConfig] = Field(default_factory=list)
    security_groups: list[SecurityGroupConfig] = Field(default_factory=list)
    floating_ips: list[FloatingIPConfig] = Field(default_factory=list)
    ports: list[PortConfig] = Field(default_factory=list)
    rbac_policies: list[RbacPolicyConfig] = Field(default_factory=list)


class NovaConfig(BaseModel):
    """Configuration for Nova resources."""

    keypairs: list[KeypairConfig] = Field(default_factory=list)
    flavors: list[FlavorConfig] = Field(default_factory=list)
    servers: list[ServerConfig] = Field(default_factory=list)


class CinderConfig(BaseModel):
    """Configuration for Cinder resources."""

    volume_types: list[VolumeTypeConfig] = Field(default_factory=list)
    volumes: list[VolumeConfig] = Field(default_factory=list)
    snapshots: list[SnapshotConfig] = Field(default_factory=list)


class OctaviaConfig(BaseModel):
    """Configuration for Octavia resources."""

    load_balancers: list[LoadBalancerConfig] = Field(default_factory=list)


class PresetConfig(BaseModel):
    """Root configuration for a preset."""

    name: str
    description: str = ""
    # If true, reset database before loading preset
    reset_first: bool = True
    # Service configurations
    keystone: KeystoneConfig = Field(default_factory=KeystoneConfig)
    glance: GlanceConfig = Field(default_factory=GlanceConfig)
    neutron: NeutronConfig = Field(default_factory=NeutronConfig)
    nova: NovaConfig = Field(default_factory=NovaConfig)
    cinder: CinderConfig = Field(default_factory=CinderConfig)
    octavia: OctaviaConfig = Field(default_factory=OctaviaConfig)
    swift: SwiftConfig = Field(default_factory=SwiftConfig)
    federation: FederationConfig = Field(default_factory=FederationConfig)
