# Data Models

This document describes the data models used in the OpenStack Emulator.

## Overview

All models are implemented as Python dataclasses in `emulator/core/models.py`. Each model includes a `to_dict()` method that converts to the OpenStack API response format.

## Identity Models (Keystone)

The Keystone identity model organizes resources as follows:
- **Domains** are containers for users, groups, and projects
- **Users and Groups** belong to a domain (not to projects)
- **Projects** belong to a domain and contain resources
- **Role Assignments** grant users/groups access to projects or domains

```
Domain
  ├── Users      (domain_id references domain)
  ├── Groups     (domain_id references domain)
  └── Projects   (domain_id references domain)

RoleAssignment: user/group + role → project/domain scope
```

### Domain

Represents an identity domain that contains users, groups, and projects.

```python
@dataclass
class Domain:
    id: str  # UUID
    name: str  # Unique name
    description: str = ""
    enabled: bool = True
    tags: list[str] = []
```

### Project

Represents a project (tenant) that owns resources.

```python
@dataclass
class Project:
    id: str  # UUID
    name: str  # Unique within domain
    description: str = ""
    domain_id: str = "default"
    parent_id: str | None = None  # For hierarchical projects
    enabled: bool = True
    is_domain: bool = False
    tags: list[str] = []
```

### User

Represents an authenticated user. Users belong to a domain and gain access to projects through role assignments.

```python
@dataclass
class User:
    id: str  # UUID
    name: str  # Unique within domain
    description: str = ""
    domain_id: str = "default"  # User belongs to this domain
    default_project_id: str | None = None  # Default project for scoping
    enabled: bool = True
    password_hash: str = ""  # SHA-256 hash
    email: str = ""
    created_at: datetime
    updated_at: datetime
    # One {"idp_id", "protocol_id", "unique_id", "display_name"} row per
    # federated identity, like Keystone's federated_user table
    federated: list[dict[str, str]] = []
```

Note: `default_project_id` is a convenience for token scoping, not ownership. Users access projects via role assignments.

`federated` is set on users pre-provisioned with Keystone's `federated` attribute
and on shadow users created at an `ephemeral` federated login, whose ID is
`sha256(domain_id + "user" + unique_id)`. See [federation.md](../federation.md#federated-users).

### Role & RoleAssignment

Roles define what actions a user can perform. Role assignments grant roles to users/groups on specific projects or domains.

```python
@dataclass
class Role:
    id: str
    name: str  # admin, member, reader, etc.
    description: str = ""
    domain_id: str | None = None  # Global or domain-scoped


@dataclass
class RoleAssignment:
    role_id: str  # The role being assigned
    user_id: str | None = None  # User receiving the role (or group_id)
    group_id: str | None = None  # Group receiving the role (or user_id)
    project_id: str | None = None  # Project scope (or domain_id)
    domain_id: str | None = None  # Domain scope (or project_id)
    inherited: bool = False  # Inherit to child projects
```

A role assignment connects:
- **Who**: a user OR a group
- **What**: a role (admin, member, reader)
- **Where**: a project OR a domain scope

```python
@dataclass
class ImpliedRole:
    prior_role_id: str  # Holding this role...
    implied_role_id: str  # ...also grants this one
```

Bootstrap data chains `admin` → `manager` → `member` → `reader`. Tokens and
`role_assignments?effective` include implied roles; plain grant listings do not.

### Token

```python
@dataclass
class Token:
    id: str  # Token value
    user_id: str
    user_name: str
    project_id: str
    project_name: str
    domain_id: str = "default"
    domain_name: str = "Default"
    roles: list[dict[str, str]]  # [{"id": "...", "name": "admin"}]
    issued_at: datetime
    expires_at: datetime | None
    catalog: list[dict[str, Any]]  # Service catalog
```

## Compute Models (Nova)

### Server

Represents a virtual machine instance.

```python
@dataclass
class Server:
    id: str  # UUID
    name: str
    status: ServerStatus  # ACTIVE, BUILD, SHUTOFF, etc.
    task_state: TaskState | None
    power_state: PowerState  # RUNNING, SHUTDOWN, etc.
    tenant_id: str  # Owning project
    user_id: str  # Creating user
    flavor_id: str  # Reference to Flavor
    image_id: str  # Reference to Image
    host: str = "compute-host-1"
    availability_zone: str = "nova"
    key_name: str | None = None
    created: datetime
    updated: datetime
    launched_at: datetime | None
    terminated_at: datetime | None
    metadata: dict[str, str]
    addresses: dict[str, list[dict]]  # Network -> IPs
    security_groups: list[dict[str, str]]
    admin_pass: str | None
    access_ipv4: str = ""
    access_ipv6: str = ""
    config_drive: str = ""
    progress: int = 0
    fault: dict[str, Any] | None  # shown only while the server is in error
    # A start, stop or reboot in progress (see --server-action-seconds)
    task_phases: list[TaskState]  # the task states it steps through
    task_started_at: datetime | None
    task_finishes_at: datetime | None
    task_result: ServerStatus | None  # the status it settles into
```

`status` holds the settled state, which Nova calls `vm_state`; the API reports
`vm_state` under Nova's names (`stopped` for `SHUTOFF`, `rescued`, `resized`,
and so on) and derives the shown status from it and `task_state`, so an active
server mid-reboot reads `REBOOT` or `HARD_REBOOT`.

**Status Values:**
- `BUILD` - Server is being created
- `ACTIVE` - Server is running
- `SHUTOFF` - Server is stopped
- `PAUSED` - Server is paused
- `SUSPENDED` - Server is suspended
- `SHELVED` - Server is shelved (offline)
- `ERROR` - Server is in error state
- `DELETED` - Server has been deleted

### Flavor

Represents a VM size/configuration template.

```python
@dataclass
class Flavor:
    id: str
    name: str  # m1.tiny, m1.small, etc.
    vcpus: int = 1
    ram: int = 512  # MB
    disk: int = 10  # GB
    ephemeral: int = 0  # GB
    swap: int = 0  # MB
    rxtx_factor: float = 1.0
    is_public: bool = True
    disabled: bool = False
    description: str = ""
    extra_specs: dict[str, str]
```

### ServerGroup

For affinity/anti-affinity scheduling.

```python
@dataclass
class ServerGroup:
    id: str
    name: str
    policies: list[str]  # affinity, anti-affinity, soft-*
    members: list[str]  # Server IDs
    project_id: str
    user_id: str
    metadata: dict[str, str]
    created_at: datetime
```

### Keypair

```python
@dataclass
class Keypair:
    name: str  # Unique per user
    public_key: str
    fingerprint: str
    user_id: str
    type: str = "ssh"
    created_at: datetime
```

## Block Storage Models (Cinder)

### Volume

```python
@dataclass
class Volume:
    id: str
    name: str
    description: str = ""
    status: VolumeStatus  # available, in-use, creating, etc.
    size: int = 1  # GB
    volume_type: str = "lvmdriver-1"
    availability_zone: str = "nova"
    bootable: bool = False
    encrypted: bool = False
    multiattach: bool = False
    source_volid: str | None = None
    snapshot_id: str | None = None
    image_id: str | None = None
    project_id: str
    user_id: str
    host: str | None
    attachments: list[VolumeAttachment]
    metadata: dict[str, str]
    created_at: datetime
    updated_at: datetime
```

**Status Values:**
- `creating` - Volume is being created
- `available` - Volume is ready for use
- `attaching` - Volume is being attached
- `in-use` - Volume is attached to instance
- `detaching` - Volume is being detached
- `deleting` - Volume is being deleted
- `error` - Volume is in error state

### Snapshot

```python
@dataclass
class Snapshot:
    id: str
    name: str
    description: str = ""
    status: SnapshotStatus
    volume_id: str
    size: int = 0  # GB (inherited from volume)
    project_id: str
    user_id: str
    metadata: dict[str, str]
    created_at: datetime
    updated_at: datetime
    progress: str = "0%"
```

## Image Models (Glance)

### GlanceImage

```python
@dataclass
class GlanceImage:
    id: str
    name: str
    status: ImageStatus  # queued, saving, active, etc.
    visibility: ImageVisibility  # public, private, shared, community
    protected: bool = False
    owner: str = ""  # project_id
    min_disk: int = 0  # GB
    min_ram: int = 0  # MB
    size: int | None = None  # bytes
    virtual_size: int | None = None
    checksum: str | None = None
    os_hash_algo: str | None = None
    os_hash_value: str | None = None
    os_hidden: bool = False
    container_format: ContainerFormat | None  # bare, ovf, ova, etc.
    disk_format: DiskFormat | None  # qcow2, raw, vmdk, etc.
    created_at: datetime
    updated_at: datetime
    tags: list[str]
    properties: dict[str, Any]  # Custom metadata
    # OS info
    architecture: str | None
    os_distro: str | None
    os_version: str | None
```

### ImageMember

For image sharing between projects.

```python
@dataclass
class ImageMember:
    image_id: str
    member_id: str  # project_id
    status: str = "pending"  # pending, accepted, rejected
    created_at: datetime
    updated_at: datetime
```

## Network Models (Neutron)

### Network

```python
@dataclass
class Network:
    id: str
    name: str
    description: str = ""
    status: NetworkStatus  # ACTIVE, DOWN, BUILD, ERROR
    admin_state_up: bool = True
    shared: bool = False  # Visible to all projects
    external: bool = False  # router:external
    project_id: str
    mtu: int = 1500
    port_security_enabled: bool = True
    provider_network_type: str | None  # flat, vlan, vxlan
    provider_physical_network: str | None
    provider_segmentation_id: int | None
    availability_zones: list[str]
    dns_domain: str = ""
    subnets: list[str]  # Subnet IDs
    created_at: datetime
    updated_at: datetime
    tags: list[str]
```

### Subnet

```python
@dataclass
class Subnet:
    id: str
    name: str
    description: str = ""
    network_id: str
    ip_version: int = 4  # 4 or 6
    cidr: str  # e.g., "10.0.0.0/24"
    gateway_ip: str | None
    allocation_pools: list[AllocationPool]
    dns_nameservers: list[str]
    host_routes: list[dict[str, str]]
    enable_dhcp: bool = True
    project_id: str
    ipv6_ra_mode: str | None
    ipv6_address_mode: str | None
    subnetpool_id: str | None
    created_at: datetime
    updated_at: datetime
    tags: list[str]
```

### Port

```python
@dataclass
class Port:
    id: str
    name: str
    description: str = ""
    network_id: str
    status: PortStatus  # ACTIVE, DOWN, BUILD, ERROR
    admin_state_up: bool = True
    mac_address: str  # fa:16:3e:xx:xx:xx
    fixed_ips: list[FixedIP]  # [{subnet_id, ip_address}]
    device_id: str = ""  # Server ID if attached
    device_owner: str = ""  # compute:nova, network:router_interface
    project_id: str
    security_groups: list[str]  # Security group IDs
    port_security_enabled: bool = True
    allowed_address_pairs: list[dict[str, str]]
    binding_host_id: str = ""
    binding_vnic_type: str = "normal"
    created_at: datetime
    updated_at: datetime
    tags: list[str]
```

### Router

```python
@dataclass
class Router:
    id: str
    name: str
    description: str = ""
    status: RouterStatus  # ACTIVE, ALLOCATING, ERROR
    admin_state_up: bool = True
    project_id: str
    external_gateway_info: ExternalGatewayInfo | None
    routes: list[dict[str, str]]  # Static routes
    ha: bool = False
    distributed: bool = False
    created_at: datetime
    updated_at: datetime
    tags: list[str]
```

### SecurityGroup & SecurityGroupRule

```python
@dataclass
class SecurityGroup:
    id: str
    name: str
    description: str = ""
    project_id: str
    security_group_rules: list[SecurityGroupRule]
    stateful: bool = True
    created_at: datetime
    updated_at: datetime
    tags: list[str]


@dataclass
class SecurityGroupRule:
    id: str
    security_group_id: str
    direction: str = "ingress"  # ingress or egress
    ethertype: str = "IPv4"  # IPv4 or IPv6
    protocol: str | None  # tcp, udp, icmp, etc.
    port_range_min: int | None
    port_range_max: int | None
    remote_ip_prefix: str | None  # CIDR
    remote_group_id: str | None
    description: str = ""
    project_id: str
    created_at: datetime
    updated_at: datetime
```

### FloatingIP

```python
@dataclass
class FloatingIP:
    id: str
    description: str = ""
    status: FloatingIPStatus  # ACTIVE, DOWN, ERROR
    floating_network_id: str  # External network
    floating_ip_address: str  # Public IP
    fixed_ip_address: str | None  # Internal IP
    port_id: str | None  # Associated port
    router_id: str | None  # Associated router
    project_id: str
    dns_domain: str = ""
    dns_name: str = ""
    created_at: datetime
    updated_at: datetime
    tags: list[str]
```

### RbacPolicy

Shares a Neutron object (usually a network) with another project. See
[Tenant Isolation → Network Sharing](./tenant-isolation.md#network-sharing) for
the rules the emulator enforces around shared networks.

```python
@dataclass
class RbacPolicy:
    id: str
    object_type: str = "network"  # network, qos_policy, security_group, …
    object_id: str = ""
    target_project: str = ""  # '*' for all projects, or a project_id
    project_id: str = ""  # owner of the shared object
    action: str = "access_as_shared"  # or access_as_external
    created_at: datetime
    updated_at: datetime
```

`to_dict()` emits both `target_tenant`/`tenant_id` and
`target_project`/`project_id`, since the Neutron API still uses the legacy keys.

## Load Balancer Models (Octavia)

### LoadBalancer

```python
@dataclass
class LoadBalancer:
    id: str
    name: str
    description: str = ""
    admin_state_up: bool = True
    vip_subnet_id: str | None
    vip_network_id: str | None
    vip_port_id: str | None
    vip_address: str = ""
    flavor_id: str | None
    availability_zone: str | None
    provider: str = "amphora"
    project_id: str
    provisioning_status: LoadBalancerProvisioningStatus
    operating_status: LoadBalancerOperatingStatus
    listeners: list[Listener]
    pools: list[Pool]
    created_at: datetime
    updated_at: datetime
    tags: list[str]
```

### Listener

```python
@dataclass
class Listener:
    id: str
    name: str
    description: str = ""
    protocol: ListenerProtocol  # HTTP, HTTPS, TCP, UDP
    protocol_port: int = 80
    connection_limit: int = -1  # -1 = unlimited
    default_pool_id: str | None
    admin_state_up: bool = True
    loadbalancer_id: str
    project_id: str
    provisioning_status: LoadBalancerProvisioningStatus
    operating_status: LoadBalancerOperatingStatus
    default_tls_container_ref: str | None
    l7policies: list[L7Policy]
    created_at: datetime
    updated_at: datetime
    tags: list[str]
```

### Pool & PoolMember

```python
@dataclass
class Pool:
    id: str
    name: str
    description: str = ""
    protocol: PoolProtocol  # HTTP, HTTPS, TCP, etc.
    lb_algorithm: PoolLBAlgorithm  # ROUND_ROBIN, LEAST_CONNECTIONS, etc.
    admin_state_up: bool = True
    loadbalancer_id: str | None
    listener_id: str | None
    healthmonitor_id: str | None
    project_id: str
    provisioning_status: LoadBalancerProvisioningStatus
    operating_status: LoadBalancerOperatingStatus
    members: list[PoolMember]
    session_persistence: dict[str, Any] | None
    created_at: datetime
    updated_at: datetime


@dataclass
class PoolMember:
    id: str
    name: str = ""
    address: str = ""  # Backend server IP
    protocol_port: int = 80
    weight: int = 1
    subnet_id: str | None
    admin_state_up: bool = True
    pool_id: str
    project_id: str
    provisioning_status: LoadBalancerProvisioningStatus
    operating_status: LoadBalancerOperatingStatus
    backup: bool = False
    created_at: datetime
    updated_at: datetime
```

### HealthMonitor

```python
@dataclass
class HealthMonitor:
    id: str
    name: str = ""
    type: HealthMonitorType  # HTTP, HTTPS, TCP, PING
    delay: int = 5  # Seconds between checks
    timeout: int = 5  # Seconds to wait for response
    max_retries: int = 3
    max_retries_down: int = 3
    http_method: str = "GET"
    url_path: str = "/"
    expected_codes: str = "200"
    admin_state_up: bool = True
    pool_id: str
    project_id: str
    provisioning_status: LoadBalancerProvisioningStatus
    operating_status: LoadBalancerOperatingStatus
    created_at: datetime
    updated_at: datetime
```

## Capacity Models (Placement)

### ResourceProvider

A resource provider, typically a hypervisor. Inventories, usages and
allocation candidates are computed from these totals, the reserved amounts and
the allocation ratios.

```python
@dataclass
class ResourceProvider:
    uuid: str
    name: str = ""
    generation: int = 0
    parent_provider_uuid: str | None = None
    root_provider_uuid: str | None = None
    total_vcpus: int = 32
    total_memory_mb: int = 65536
    total_disk_gb: int = 1000
    reserved_vcpus: int = 0
    reserved_memory_mb: int = 512
    reserved_disk_gb: int = 0
    allocation_ratio_vcpu: float = 16.0
    allocation_ratio_memory: float = 1.5
    allocation_ratio_disk: float = 1.0
```

CloudKitty has no models of its own — ratings are derived on request from the
servers and volumes already in the database.

## Object Storage Models (Swift)

Swift's hierarchy is account → container → object. The account name is the
`AUTH_<project id>` segment of the storage URL published in the service catalog.

```python
@dataclass
class SwiftAccount:
    name: str = ""
    project_id: str = ""
    metadata: dict[str, str]  # X-Account-Meta-*, prefix stripped and lowercased
    sysmeta: dict[str, str]  # quota-bytes / quota-count live here
    created_at: datetime


@dataclass
class SwiftContainer:
    name: str = ""
    account: str = ""
    metadata: dict[str, str]  # X-Container-Meta-*, prefix stripped
    read_acl: str = ""
    write_acl: str = ""
    created_at: datetime


@dataclass
class SwiftObject:
    name: str = ""
    container: str = ""
    account: str = ""
    content_type: str = "application/octet-stream"
    size: int = 0
    etag: str = ""
    content_b64: str = ""  # base64 so content survives JSON persistence
    metadata: dict[str, str]
    last_modified: datetime
```

`SwiftAccount.quota(name)` returns the limit or `-1` for Swift's "no limit",
reading `sysmeta` first and falling back to `metadata` the way Swift translates
the legacy `X-Account-Meta-Quota-Bytes` header.

## Federation Models (Keystone)

These back the `/v3/OS-FEDERATION` endpoints. A federated login resolves an OIDC
token to a Keystone identity through an identity provider, a protocol and the
mapping rules the protocol names — see [Federation](../federation.md).

```python
@dataclass
class IdentityProvider:
    id: str
    description: str = ""
    enabled: bool = True
    remote_ids: list[str]  # issuer identifiers accepted for this IdP
    domain_id: str = "default"


@dataclass
class FederationProtocol:
    id: str  # e.g. "openid"
    mapping_id: str
    identity_provider_id: str


@dataclass
class FederationMapping:
    id: str
    rules: list[dict[str, Any]]  # Keystone mapping rule documents


@dataclass
class ServiceProvider:
    id: str
    auth_url: str = ""
    sp_url: str = ""
    description: str = ""
    enabled: bool = True
    relay_state_prefix: str = "ss:mem:"
```

## OpenID Provider Models (OIDC)

The embedded provider on port 5556 issues the tokens the federation path
consumes, so federation can be exercised without an external IdP.

```python
@dataclass
class OidcClient:
    client_id: str = ""
    client_secret: str = ""
    redirect_uris: list[str]  # empty means any
    grant_types: list[str]  # password, client_credentials, authorization_code, refresh_token


@dataclass
class OidcUser:
    username: str = ""
    password: str = ""
    subject: str  # UUID, the `sub` claim
    email: str = ""
    name: str = ""
    groups: list[str]
    claims: dict[str, str]  # extra claims, e.g. eduperson_entitlement


@dataclass
class OidcAuthorizationCode:
    code: str
    client_id: str = ""
    username: str = ""
    redirect_uri: str = ""
    scope: str = "openid profile"
    expires_at: datetime | None = None
```

## Quota Models

```python
@dataclass
class NovaQuota:
    project_id: str
    instances: int = 10
    cores: int = 20
    ram: int = 51200  # MB
    metadata_items: int = 128
    injected_files: int = 5
    key_pairs: int = 100
    server_groups: int = 10
    server_group_members: int = 10


@dataclass
class NeutronQuota:
    project_id: str
    network: int = 100
    subnet: int = 100
    port: int = 500
    router: int = 10
    floatingip: int = 50
    security_group: int = 10
    security_group_rule: int = 100


@dataclass
class CinderQuota:
    project_id: str
    volumes: int = 10
    snapshots: int = 10
    gigabytes: int = 1000  # GB
    per_volume_gigabytes: int = -1  # -1 = unlimited
    backups: int = 10
    backup_gigabytes: int = 1000
```

## Related Documentation

- [Tenant Isolation](./tenant-isolation.md) - How resources are isolated
- [Architecture Overview](./README.md) - System architecture

## DNS Models (Designate)

| Model | Key fields | Notes |
|-------|------------|-------|
| `DnsZone` | `name` (FQDN with trailing dot), `email`, `ttl`, `serial`, `type` (`PRIMARY`/`SECONDARY`), `project_id` | Name unique across projects; serial bumps on every change in the zone |
| `DnsRecordSet` | `zone_id`, `name`, `type`, `records`, `ttl`, `managed` | `managed` marks the SOA and apex NS Designate creates; they cannot be changed or deleted |
| `DnsZoneShare` | `zone_id`, `project_id` (owner), `target_project_id` | The target sees the zone and owns the recordsets it creates there |

`FloatingIP.dns_recordset_id` links a floating IP to the A record Neutron's
`dns-integration` published for it. It is internal and not in API responses.
