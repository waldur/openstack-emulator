# Usage Guide

This guide covers how to run and use the OpenStack Emulator.

## Running the Emulator

### Using the CLI

Run all services at once:

```bash
openstack-emulator
```

Run a specific service:

```bash
openstack-emulator --service=keystone   # Port 5000
openstack-emulator --service=nova       # Port 8774
openstack-emulator --service=cinder     # Port 8776
openstack-emulator --service=glance     # Port 9292
openstack-emulator --service=neutron    # Port 9696
openstack-emulator --service=octavia    # Port 9876
openstack-emulator --service=placement  # Port 8778
openstack-emulator --service=swift      # Port 8080
openstack-emulator --service=oidc       # Port 5556 (OpenID Provider)
openstack-emulator --service=cloudkitty # Port 8889 (Rating)
openstack-emulator --service=status     # Port 10000 (Web UI)
openstack-emulator --service=scenarios  # Port 8999
```

### Using uvicorn Directly

There are no per-service app modules to point uvicorn at; the apps are built by
`create_all_service_apps()` and keyed by service name. Use a factory:

```bash
uvicorn --factory --host 0.0.0.0 --port 5000 \
  'emulator.api.unified_app:create_all_service_apps()["keystone"]'
```

In practice `openstack-emulator --service=<name>` is the supported way to run a
single service, since it also applies `--port-offset`, presets and persistence.

### Command-line options

| Flag | Default | Purpose |
|---|---|---|
| `--host` | `0.0.0.0` | Address to bind |
| `--port` | — | Port override, single-service mode only (ignored with `--service=all`) |
| `--service` | `all` | Which service to run (see the list above) |
| `--port-offset` | `0` | Shift every default port, e.g. `1000` puts Keystone on 6000 |
| `--preset` | — | Load a built-in preset by name |
| `--preset-file` | — | Load a preset from a YAML file |
| `--list-presets` | — | Print the built-in presets and exit |
| `--log-level` | `info` | One of `debug`, `info`, `warning`, `error` |
| `--persist-db` | — | JSON file to restore from at startup and save to |
| `--auto-save` | off | Write the database on every change instead of on demand |
| `--notification-url` | — | Send OpenStack notifications to this AMQP broker; see [Notifications](./notifications.md) |
| `--notification-topics` | `notifications` | Notification topics, comma-separated |
| `--server-action-seconds` | `0` | How long a server start, stop or reboot takes (also `EMULATOR_SERVER_ACTION_SECONDS`); see below |

### Server actions

Server actions are accepted or refused as Nova's compute API does: each one
checks the server's `vm_state` and `task_state`, and a refusal is a 409 worded
as Nova's, e.g. `Cannot 'reboot' instance <id> while it is in vm_state
stopped`. A soft reboot needs an active server; a hard reboot also works on a
stopped, paused, suspended or errored one, and can take over a soft reboot.

With `--server-action-seconds 0` (the default) start, stop and reboot finish
at once. A positive value makes them take that long and step through Nova's
task states, so a client polling the server sees what it would see on a real
cloud: `powering-off` while a stop runs, and `rebooting_hard`,
`reboot_pending_hard`, `reboot_started_hard` during a hard reboot. As in Nova,
only an active server shows its reboot in `status` (`REBOOT`,
`HARD_REBOOT`); a server that is stopped, paused, suspended or in error keeps
that status until the reboot finishes. Any other action on the server is
refused while the task runs.

### Persistence

Without `--persist-db` the database lives only in memory and a restart returns
the emulator to its seeded defaults. With it, the whole database is written to
one JSON file and restored at startup:

```bash
openstack-emulator --persist-db=data/emulator_db.json --auto-save
```

Serialization is derived from the model dataclasses, so every collection is
covered — see [Development → Persistence](./development.md#persistence) for how
it works and what happens to records that fail to load.

## Service Ports

| Service | Port | Description |
|---------|------|-------------|
| Keystone | 5000 | Identity service |
| Nova | 8774 | Compute service |
| Cinder | 8776 | Block Storage service |
| Glance | 9292 | Image service |
| Neutron | 9696 | Networking service |
| Octavia | 9876 | Load Balancer service |
| Placement | 8778 | Resource Provider service |
| Swift | 8080 | Object Storage service |
| OIDC | 5556 | Embedded OpenID Provider |
| CloudKitty | 8889 | Rating service |
| Status UI | 10000 | Web dashboard |
| Scenarios | 8999 | Failure injection API |

Every port above shifts by `--port-offset N`, so `--port-offset 1000` puts
Keystone on 6000, Nova on 9774, and so on. The service catalog Keystone hands
out and the Status UI health checks both follow the offset.

## API Documentation (Swagger UI)

Each service provides interactive API documentation:

- Keystone: http://localhost:5000/docs
- Nova: http://localhost:8774/docs
- Cinder: http://localhost:8776/docs
- Glance: http://localhost:9292/docs
- Neutron: http://localhost:9696/docs
- Octavia: http://localhost:9876/docs
- Placement: http://localhost:8778/docs
- Swift: http://localhost:8080/docs
- OIDC: http://localhost:5556/docs
- CloudKitty: http://localhost:8889/docs
- Scenarios: http://localhost:8999/docs

## Status Web UI

The Status Web UI provides a dashboard to monitor and manage the emulator.

**URL**: http://localhost:10000/

### Features

- Service health status
- Resource counts and details by category:
  - **Compute**: Servers, Flavors, Keypairs
  - **Storage**: Images, Volumes, Snapshots
  - **Network**: Networks, Subnets, Ports, Routers, Floating IPs, Security Groups
  - **Identity**: Projects, Users

### Authentication

- Click **Login** to authenticate
- Default credentials: `admin` / `s4l4dus`
- Once authenticated, you can create and delete resources from the UI

### JSON API

```
GET  /api/status        - Get all status information
POST /api/login         - Login with credentials
POST /api/logout        - Logout
GET  /api/session       - Get current session info
```

## Using with OpenStack CLI

### Environment Setup

```bash
export OS_AUTH_URL=http://localhost:5000/v3
export OS_PROJECT_NAME=admin
export OS_USERNAME=admin
export OS_PASSWORD=s4l4dus
export OS_USER_DOMAIN_NAME=Default
export OS_PROJECT_DOMAIN_NAME=Default
export OS_IDENTITY_API_VERSION=3
export OS_COMPUTE_API_VERSION=2.1
export OS_VOLUME_API_VERSION=3
```

### Common Commands

```bash
# Identity
openstack token issue
openstack project list
openstack user list

# Compute
openstack flavor list
openstack image list
openstack server create --flavor m1.tiny --image cirros test-server
openstack server list
openstack server show test-server
openstack server stop test-server
openstack server start test-server
openstack server delete test-server

# Storage
openstack volume create --size 10 my-volume
openstack volume list
openstack volume show my-volume
openstack volume snapshot create --volume my-volume my-snapshot
openstack volume delete my-volume

# Networking
openstack network list
openstack network create my-network
openstack subnet create --network my-network --subnet-range 10.0.0.0/24 my-subnet
openstack router create my-router
openstack router set --external-gateway external my-router
openstack router add subnet my-router my-subnet
openstack floating ip create external
openstack security group list
openstack security group rule create --protocol tcp --dst-port 22 default
```

## Using with Python SDK

```python
from openstack import connection

conn = connection.Connection(
    auth_url="http://localhost:5000/v3",
    project_name="admin",
    username="admin",
    password="s4l4dus",
    user_domain_name="Default",
    project_domain_name="Default",
)

# List flavors
for flavor in conn.compute.flavors():
    print(flavor.name)

# List images
for image in conn.compute.images():
    print(image.name)

# Create a server
server = conn.compute.create_server(
    name="test-server",
    flavor_id="1",
    image_id=list(conn.compute.images())[0].id,
)

# Wait for server to be active
server = conn.compute.wait_for_server(server)
print(f"Server {server.name} is {server.status}")

# Delete server
conn.compute.delete_server(server)
```

## Health Checks

Each service provides a health endpoint:

```bash
curl http://localhost:5000/health   # Keystone
curl http://localhost:8774/health   # Nova
curl http://localhost:8776/health   # Cinder
curl http://localhost:9292/health   # Glance
curl http://localhost:9696/health   # Neutron
curl http://localhost:9876/health   # Octavia
curl http://localhost:8778/health   # Placement
curl http://localhost:8080/health   # Swift
curl http://localhost:5556/health   # OIDC
curl http://localhost:8889/health   # CloudKitty
curl http://localhost:10000/health  # Status UI
curl http://localhost:8999/health   # Scenarios
```

Returns: `{"status": "healthy", "service": "<service-name>"}`

## Default Resources

The emulator initializes with default resources:

### Flavors
- m1.tiny (1 vCPU, 512MB RAM, 1GB disk)
- m1.small (1 vCPU, 2GB RAM, 20GB disk)
- m1.medium (2 vCPU, 4GB RAM, 40GB disk)
- m1.large (4 vCPU, 8GB RAM, 80GB disk)
- m1.xlarge (8 vCPU, 16GB RAM, 160GB disk)

### Images
- cirros-0.6.2-x86_64
- ubuntu-22.04-server
- debian-12-genericcloud

### Networks
- external (external network for floating IPs)
- private (default private network)
- private-subnet (default subnet: 192.168.1.0/24)

### Identity
- Domain: Default
- Project: admin
- User: admin (password: s4l4dus)
- Roles: admin, member, reader

## Seeding sample resources with presets

The emulator ships nine built-in presets that add projects, networks, servers, volumes, and so on at startup. Bundled with the installed package at `emulator/presets/*.yaml`:

| Preset | Use case |
|---|---|
| `empty` | Only the default domain/project/user/flavors — no extra resources |
| `development` | Small dev env with a project, network, sample servers, a keypair |
| `production` | Multiple projects, networks, servers, a load balancer |
| `enterprise` | Multi-department layout with a DMZ and shared services |
| `microservices` | Service-mesh + API gateway + observability stack |
| `multi-tier` | Strict network segmentation across availability zones |
| `stress-test` | 100+ servers / 50+ volumes for scale tests |
| `waldur-site-agent` | Waldur-shaped tenant plus federated identity — see [federation.md](./federation.md) |
| `advanced-networking` | RBAC-shared networks and groups, a provider VLAN, IPv6-only and dual-stack networks, a router on a port with static routes — see [below](#networking) |

Load one on startup:

```bash
openstack-emulator --preset development
openstack-emulator --list-presets        # list the built-ins
```

Load a custom preset from disk (mirror the schema of any built-in file):

```bash
openstack-emulator --preset-file ./my-preset.yaml
```

### The keystone section

```yaml
keystone:
  domains: [managed, keycloak-users]
  roles: [operator]                   # extra roles; the bootstrap ones always exist
  projects:
    - name: demo-tenant
      domain: managed
      users:                          # users created with a role on this project
        - name: alice
          roles: [member]
  users:                              # standalone users
    - name: carol
      id: 6f1c2d3e4b5a49c88d7e6f5a4b3c2d1e   # fixed ID, e.g. a Keycloak identity
      domain: keycloak-users                 # driver's UUID without dashes
      federated:
        - idp_id: keycloak
          protocols: [{protocol_id: openid, unique_id: carol%40example.org}]
      roles:
        - {project: demo-tenant, role: member}
  groups:
    - name: hpc-users
      domain: managed
      users: [alice]
      role_assignments: [{project: demo-tenant, role: reader}]
```

Standalone users are how a preset stands in for a domain-specific identity
backend with fixed user IDs, or for users pre-provisioned for federated login;
see [federation.md](./federation.md#federated-users).

### Reproducing a cloud with fixed IDs

A client that stores backend IDs, such as a Waldur demo preset, can only run
against the emulator if every object is served under the ID it holds: a client
that cannot find an object by its ID treats it as gone. Every object a preset
creates takes an optional `id` (any string, not only a UUID): projects, users,
images, networks, subnets, security groups, routers, ports, floating IPs,
flavors, servers, volumes and volume types. References accept a name or an ID.

```yaml
keystone:
  projects:
    - name: web-production
      id: tenant-web-001
      users: [{name: web-user, id: user-web-001, password: demo, roles: [member]}]
      quotas: {instances: 10, cores: 8, ram: 16384, gigabytes: 100, floatingip: 5}
glance:
  images: [{name: Ubuntu 22.04, id: image-ubuntu-2204}]
neutron:
  networks:
    - {name: public, id: net-external-001, external: true, shared: true,
       subnets: [{name: public-subnet, cidr: 198.51.100.0/24, enable_dhcp: false}]}
    - {name: web-net, id: net-web-001, project: web-production,
       subnets: [{name: web-subnet, id: subnet-web-001, cidr: 192.168.10.0/24}]}
  security_groups:
    - {name: default, id: sg-web-default, project: web-production}
  ports:                                  # created unbound; servers bind them
    - name: web-01-port
      id: port-web-001
      network: web-net
      project: web-production
      fixed_ips: [{subnet: web-subnet, ip_address: 192.168.10.11}]
      security_groups: [default]
  floating_ips:
    - {id: fip-001, project: web-production, floating_network: public,
       address: 198.51.100.21, port: web-01-port}
nova:
  flavors:
    - {name: m1.small, id: flavor-small-001, vcpus: 1, ram: 2048, disk: 20}
  servers:
    - name: web-01
      id: instance-web-001
      project: web-production
      flavor: m1.small
      ports: [web-01-port]
      boot_volume: web-01-system          # no image: boots from this volume
cinder:
  volume_types: [{name: ssd, id: volume-type-ssd}]
  volumes:
    - {name: web-01-system, id: vol-web-sys-001, project: web-production,
       size: 20, volume_type: ssd, image: Ubuntu 22.04}
    - {name: web-01-data, id: vol-web-data-001, project: web-production,
       size: 50, attach_to: web-01, device: /dev/vdb}
```

What the fields do:

- **`quotas`** on a project sets its limits by their OpenStack names, across
  Nova (`instances`, `cores`, `ram`, `key_pairs`, `server_groups`, …), Cinder
  (`volumes`, `gigabytes`, `snapshots`, `per_volume_gigabytes`, `backups`, …,
  and per volume type: `gigabytes_ssd`, `volumes_ssd`, `snapshots_ssd`) and
  Neutron (`network`, `subnet`, `port`, `router`, `floatingip`,
  `security_group`, `security_group_rule`, …). An unknown key fails the row.
  Quotas are set after the volume types exist, and again on every reload.
- **`ports`** are created before servers with the fixed IPs and security
  groups given. A server lists them under `ports` and binds them, as
  `--nic port-id=` does. When the server names no security groups of its own,
  it reports its ports' groups.
- **`boot_volume`** attaches a volume to the server as `/dev/vda` and marks it
  bootable; such a server needs no `image`, and Nova reports its image as `""`.
  `image` on a volume records the image it was made from and also makes it
  bootable.
- **`floating_ips`** take a fixed `address` and a `port` to associate with.
  They are created after the servers, so `server:` (the server's first port)
  works as well.
- **`flavors`** and **`volume_types`** replace an emulator default of the same
  name when no server or volume uses it yet. The emulator starts with `m1.tiny`
  to `m1.xlarge` under IDs `1` to `5`, and with an `ssd` volume type; a preset
  can give those names its own IDs and sizes without two objects sharing a
  name.
- **Security group names** are looked up within the project, so every project
  can have its own `default`.

### Networking

The Neutron sections cover what a cloud with tenants' own networking has. The
built-in `advanced-networking` preset uses all of it.

```yaml
neutron:
  networks:
    - name: shared-services
      project: net-team
      mtu: 9000
      provider_network_type: vlan        # also provider_physical_network,
      provider_segmentation_id: 120      # port_security_enabled, description
      subnets:
        - {name: shared-v4, cidr: 10.50.0.0/24,
           host_routes: [{destination: 10.99.0.0/16, nexthop: 10.50.0.254}]}
    - name: v6-only                      # an IPv6-only network
      project: app-a
      subnets:
        - {name: v6-slaac, cidr: "2001:db8:10::/64", ip_version: 6,
           ipv6_ra_mode: slaac, ipv6_address_mode: slaac}
  security_groups:
    - name: web
      project: app-a
      rules:
        - {id: rule-web-from-lb, protocol: tcp, port_range_min: 8080,
           port_range_max: 8080, remote_group: lb}     # declared below
        - {ethertype: IPv6, protocol: tcp, port_range_min: 443,
           port_range_max: 443, remote_ip_prefix: "::/0"}
    - name: lb
      project: app-a
      rules: [{remote_group: lb}]                     # its own members
  ports:
    - name: web-v6
      network: v6-only
      project: app-a
      mac_address: "fa:16:3e:00:60:01"
      fixed_ips: [{subnet: v6-slaac, ip_address: "2001:db8:10:0:f816:3eff:fe00:6001"}]
    - name: lb-1
      network: app-a-net
      project: app-a
      allowed_address_pairs: [{ip_address: 192.168.50.100}]
  rbac_policies:
    - {object: shared-services, target_project: app-a}          # access_as_shared
    - {object: public, action: access_as_external, target_project: app-a}
    - {object_type: security_group, object: monitoring, project: net-team,
       target_project: "*"}
  routers:
    - name: router-a
      project: app-a
      external_network: public
      interfaces: [{subnet: v6-slaac}, {port: router-a-net}]
      routes: [{destination: 10.99.0.0/16, nexthop: 192.168.50.254}]
```

- **RBAC policies** share a network (`access_as_shared`, or
  `access_as_external` for router gateways and floating IPs) or a security
  group with one project, or with every project (`target_project: "*"`). They
  are created after networks and groups and before routers, so a router's
  gateway may be a network external to its project through RBAC alone. A
  network declared `external: true` is external to every project, as
  `router:external` is in Neutron.
- **Security group rules** may name a remote group declared later in the
  preset, or their own group. A rule that repeats one of the default egress
  rules Neutron gives a new group is not added twice; with an `id` it takes that
  rule over, so a mirrored group keeps all its rule IDs.
- **IPv6.** On `slaac` and `dhcpv6-stateless` subnets an address is the
  prefix plus the port's MAC, and Neutron refuses a chosen one. To reproduce a
  port, give its `mac_address`; an `ip_address` it lists must be the one that
  MAC yields, or the row fails. `dhcpv6-stateful` subnets take addresses as
  given. An IPv6-only external network is refused, as in Neutron.
- **Router interfaces** sit on a subnet (taking its gateway address) or on a
  declared port. `routes` are static routes whose next hop is on one of them.

### Loading a preset into a running emulator

The status UI service (port 10000) loads a preset sent in the request, so a
client can seed an emulator that is already running with a cloud it describes
itself:

```bash
TOKEN=$(openstack token issue -f value -c id)   # an admin token
curl -X POST http://localhost:10000/api/resource-presets/load/inline \
  -H "X-Auth-Token: $TOKEN" -H "Content-Type: application/json" \
  -d '{"reset": true, "config": {"name": "mirror", "nova": {"servers": []}}}'
```

- `config` is the preset, in the same shape as a preset file, as JSON.
- `reset: true` first returns the emulator to a fresh start: every object is
  removed, and the defaults (admin project and user, standard flavors, volume
  types, external network) come back. Deployment settings such as
  `--port-offset` stay. Every token is revoked, the caller's included, so
  clients authenticate again. With `--persist-db`, the empty state is saved.
- It needs an admin token: a Keystone token in `X-Auth-Token`, or the status
  UI's session cookie.
- A row that fails makes the response a 400 that lists the errors and what was
  created, since the cloud then does not match the preset.

`GET /api/resource-presets` and `POST /api/resource-presets/{name}` list and
load the built-in presets the same way.

A load fails a row, naming it, when its ID is taken by another object, when
an object of the same name already exists under another ID, or when a
reference does not resolve. Reloading a preset over its own objects changes
nothing. Persisted state (`--persist-db`) keeps the IDs.

In Kubernetes the same flags are surfaced as the `preset.name` and `customPreset.{enabled,yaml}` chart values — see [Kubernetes Deployment](./kubernetes.md).

## Related Documentation

- [API Examples](./api-examples.md) - Detailed curl examples
- [Federated identity (OIDC)](./federation.md) - Keystone federation and the embedded OpenID Provider
- [Notifications](./notifications.md) - Messages to a broker, for CI and demos
- [Scenario Injection](./scenarios.md) - Failure testing guide
- [Kubernetes Deployment](./kubernetes.md) - Helm chart install and operator guide
