# API Examples

This document provides curl examples for interacting with the OpenStack Emulator APIs.

## Authentication

### Get a Token

```bash
TOKEN=$(curl -s -X POST http://localhost:5000/v3/auth/tokens \
  -H "Content-Type: application/json" \
  -d '{
    "auth": {
      "identity": {
        "methods": ["password"],
        "password": {
          "user": {
            "name": "admin",
            "domain": {"name": "Default"},
            "password": "s4l4dus"
          }
        }
      },
      "scope": {
        "project": {
          "name": "admin",
          "domain": {"name": "Default"}
        }
      }
    }
  }' -i | grep X-Subject-Token | cut -d' ' -f2 | tr -d '\r')

echo $TOKEN
```

### Get Project ID

```bash
PROJECT_ID=$(curl -s http://localhost:5000/v3/auth/tokens \
  -H "X-Auth-Token: $TOKEN" \
  -H "X-Subject-Token: $TOKEN" | jq -r '.token.project.id')

echo $PROJECT_ID
```

## Keystone (Identity)

### Domains

```bash
# List domains
curl -s http://localhost:5000/v3/domains \
  -H "X-Auth-Token: $TOKEN" | jq

# Create domain
curl -s -X POST http://localhost:5000/v3/domains \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"domain": {"name": "my-domain", "description": "My Domain"}}' | jq

# Get domain
curl -s http://localhost:5000/v3/domains/{domain_id} \
  -H "X-Auth-Token: $TOKEN" | jq

# Delete domain
curl -s -X DELETE http://localhost:5000/v3/domains/{domain_id} \
  -H "X-Auth-Token: $TOKEN"
```

### Projects

```bash
# List projects
curl -s http://localhost:5000/v3/projects \
  -H "X-Auth-Token: $TOKEN" | jq

# Create project
curl -s -X POST http://localhost:5000/v3/projects \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"project": {"name": "my-project", "description": "My Project"}}' | jq

# Update project
curl -s -X PATCH http://localhost:5000/v3/projects/{project_id} \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"project": {"description": "Updated description"}}' | jq

# Delete project
curl -s -X DELETE http://localhost:5000/v3/projects/{project_id} \
  -H "X-Auth-Token: $TOKEN"
```

### Users

```bash
# List users
curl -s http://localhost:5000/v3/users \
  -H "X-Auth-Token: $TOKEN" | jq

# Create user
curl -s -X POST http://localhost:5000/v3/users \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"user": {"name": "newuser", "password": "secret123", "email": "user@example.com"}}' | jq

# Update user password
curl -s -X POST http://localhost:5000/v3/users/{user_id}/password \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"user": {"password": "newpassword", "original_password": "oldpassword"}}'

# Delete user
curl -s -X DELETE http://localhost:5000/v3/users/{user_id} \
  -H "X-Auth-Token: $TOKEN"
```

### Roles

```bash
# List roles
curl -s http://localhost:5000/v3/roles \
  -H "X-Auth-Token: $TOKEN" | jq

# Assign role to user on project
curl -s -X PUT "http://localhost:5000/v3/projects/{project_id}/users/{user_id}/roles/{role_id}" \
  -H "X-Auth-Token: $TOKEN"

# Check role assignment
curl -s -X HEAD "http://localhost:5000/v3/projects/{project_id}/users/{user_id}/roles/{role_id}" \
  -H "X-Auth-Token: $TOKEN"

# Revoke role
curl -s -X DELETE "http://localhost:5000/v3/projects/{project_id}/users/{user_id}/roles/{role_id}" \
  -H "X-Auth-Token: $TOKEN"

# List role assignments
curl -s "http://localhost:5000/v3/role_assignments" \
  -H "X-Auth-Token: $TOKEN" | jq

# ...on one project, with user, group, role, project and domain names
curl -s "http://localhost:5000/v3/role_assignments?scope.project.id={project_id}&include_names=true" \
  -H "X-Auth-Token: $TOKEN" | jq

# ...effective: group grants expanded to members, implied roles added
curl -s "http://localhost:5000/v3/role_assignments?user.id={user_id}&effective" \
  -H "X-Auth-Token: $TOKEN" | jq

# Projects and domains the token's user can scope to
curl -s "http://localhost:5000/v3/auth/projects" -H "X-Auth-Token: $TOKEN" | jq
curl -s "http://localhost:5000/v3/auth/domains" -H "X-Auth-Token: $TOKEN" | jq
```

### Implied roles

```bash
# All inference rules (bootstrap: admin -> manager -> member -> reader)
curl -s "http://localhost:5000/v3/role_inferences" -H "X-Auth-Token: $TOKEN" | jq

# Make one role imply another; check, show, list and remove
curl -s -X PUT "http://localhost:5000/v3/roles/{prior_role_id}/implies/{implied_role_id}" \
  -H "X-Auth-Token: $TOKEN" | jq
curl -s -I "http://localhost:5000/v3/roles/{prior_role_id}/implies/{implied_role_id}" \
  -H "X-Auth-Token: $TOKEN"                # 204 when the rule exists
curl -s "http://localhost:5000/v3/roles/{prior_role_id}/implies" -H "X-Auth-Token: $TOKEN" | jq
curl -s -X DELETE "http://localhost:5000/v3/roles/{prior_role_id}/implies/{implied_role_id}" \
  -H "X-Auth-Token: $TOKEN"
```

### Federated users

```bash
# Find the user holding a federated identity
curl -s "http://localhost:5000/v3/users?idp_id=keycloak&protocol_id=openid&unique_id=alice%2540example.org" \
  -H "X-Auth-Token: $TOKEN" | jq
```

The stored unique ID is itself URL-quoted (`alice%40example.org`), so in a query
string its `%` is encoded once more. See [federation.md](./federation.md#federated-users).

### Groups

```bash
# Create group
curl -s -X POST http://localhost:5000/v3/groups \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"group": {"name": "developers", "description": "Developer group"}}' | jq

# Add user to group
curl -s -X PUT "http://localhost:5000/v3/groups/{group_id}/users/{user_id}" \
  -H "X-Auth-Token: $TOKEN"

# List group users
curl -s "http://localhost:5000/v3/groups/{group_id}/users" \
  -H "X-Auth-Token: $TOKEN" | jq
```

## Nova (Compute)

### Servers

```bash
# List servers
curl -s http://localhost:8774/v2.1/servers \
  -H "X-Auth-Token: $TOKEN" | jq

# List servers (detailed)
curl -s http://localhost:8774/v2.1/servers/detail \
  -H "X-Auth-Token: $TOKEN" | jq

# Create server
curl -s -X POST http://localhost:8774/v2.1/servers \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "server": {
      "name": "test-server",
      "flavorRef": "1",
      "imageRef": "{image_id}"
    }
  }' | jq

# Get server
curl -s http://localhost:8774/v2.1/servers/{server_id} \
  -H "X-Auth-Token: $TOKEN" | jq

# Server actions
curl -s -X POST http://localhost:8774/v2.1/servers/{server_id}/action \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"os-stop": null}'

curl -s -X POST http://localhost:8774/v2.1/servers/{server_id}/action \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"os-start": null}'

curl -s -X POST http://localhost:8774/v2.1/servers/{server_id}/action \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"reboot": {"type": "SOFT"}}'

# Hard reboot: also from SHUTOFF, PAUSED, SUSPENDED, ERROR and during a soft reboot
curl -s -X POST http://localhost:8774/v2.1/servers/{server_id}/action \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"reboot": {"type": "HARD"}}'

# Admin only: record the server as being in error (or active), as Nova's
# os-resetState does; the guest itself is left alone
curl -s -X POST http://localhost:8774/v2.1/servers/{server_id}/action \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"os-resetState": {"state": "error"}}'

# Delete server
curl -s -X DELETE http://localhost:8774/v2.1/servers/{server_id} \
  -H "X-Auth-Token: $TOKEN"
```

Server details follow the requested microversion (`OpenStack-API-Version:
compute 2.87`, `compute latest`, or the older `X-OpenStack-Nova-API-Version`).
Without one, a request gets 2.1. The response headers echo the version it was
built for. From 2.47 the flavor is embedded, as it was
when the server got it, so its sizes survive the flavor's deletion; from 2.19
servers carry a `description`.

```bash
curl -s http://localhost:8774/v2.1/servers/{server_id} \
  -H "X-Auth-Token: $TOKEN" -H "OpenStack-API-Version: compute 2.87" | jq .server.flavor
# {"original_name": "m1.small", "vcpus": 1, "ram": 2048, "disk": 20,
#  "ephemeral": 0, "swap": 0, "extra_specs": {}}

# Place a server in a server group (listed in the group's members until deleted);
# "OS-SCH-HNT:scheduler_hints", which openstacksdk sends, works the same
curl -s -X POST http://localhost:8774/v2.1/servers \
  -H "X-Auth-Token: $TOKEN" -H "Content-Type: application/json" \
  -d '{"server": {"name": "web-2", "imageRef": "...", "flavorRef": "1"},
       "os:scheduler_hints": {"group": "<server group id>"}}'

# Rescue (200, with the rescue admin password) and unrescue
curl -s -X POST http://localhost:8774/v2.1/servers/{server_id}/action \
  -H "X-Auth-Token: $TOKEN" -H "Content-Type: application/json" -d '{"rescue": null}'
curl -s -X POST http://localhost:8774/v2.1/servers/{server_id}/action \
  -H "X-Auth-Token: $TOKEN" -H "Content-Type: application/json" -d '{"unrescue": null}'
```

### Server metadata

Metadata can be handed to the server at boot through the `metadata` key of the
create body. Afterwards, `POST` merges pairs into what the server already
carries, `PUT` replaces the whole mapping, and a key is dropped by deleting it
individually. The `metadata_items` quota is checked against the result of the
write, so a small `POST` can still be refused with a 403 on a server that is
already near the limit.

```bash
# Read metadata
curl -s http://localhost:8774/v2.1/servers/{server_id}/metadata \
  -H "X-Auth-Token: $TOKEN" | jq

# Merge pairs into the existing metadata (what novaclient's set_meta does)
curl -s -X POST http://localhost:8774/v2.1/servers/{server_id}/metadata \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"metadata": {"env": "prod", "role": "db"}}' | jq

# Replace the metadata wholesale
curl -s -X PUT http://localhost:8774/v2.1/servers/{server_id}/metadata \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"metadata": {"env": "prod"}}' | jq

# Read, set and delete a single item
curl -s http://localhost:8774/v2.1/servers/{server_id}/metadata/env \
  -H "X-Auth-Token: $TOKEN" | jq

curl -s -X PUT http://localhost:8774/v2.1/servers/{server_id}/metadata/env \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"meta": {"env": "prod"}}' | jq

curl -s -X DELETE http://localhost:8774/v2.1/servers/{server_id}/metadata/env \
  -H "X-Auth-Token: $TOKEN"
```

### Flavors

```bash
# List flavors
curl -s http://localhost:8774/v2.1/flavors \
  -H "X-Auth-Token: $TOKEN" | jq

# List flavors (detailed)
curl -s http://localhost:8774/v2.1/flavors/detail \
  -H "X-Auth-Token: $TOKEN" | jq

# Get flavor
curl -s http://localhost:8774/v2.1/flavors/{flavor_id} \
  -H "X-Auth-Token: $TOKEN" | jq
```

### Keypairs

```bash
# List keypairs
curl -s http://localhost:8774/v2.1/os-keypairs \
  -H "X-Auth-Token: $TOKEN" | jq

# Create keypair
curl -s -X POST http://localhost:8774/v2.1/os-keypairs \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"keypair": {"name": "my-key"}}' | jq

# Import keypair
curl -s -X POST http://localhost:8774/v2.1/os-keypairs \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"keypair": {"name": "my-key", "public_key": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4f me@host"}}' | jq
# The fingerprint is Nova's: MD5 of the decoded key, as `ssh-keygen -l -E md5`
# prints it. A malformed key (a truncated placeholder like "ssh-rsa AAAA...")
# is refused (400), and a name already taken by the user is a conflict (409).
# A preset keypair with such a key fails its row and the load reports it.

# Delete keypair
curl -s -X DELETE http://localhost:8774/v2.1/os-keypairs/my-key \
  -H "X-Auth-Token: $TOKEN"
```

## Cinder (Block Storage)

### Volumes

```bash
# List volumes
curl -s "http://localhost:8776/v3/$PROJECT_ID/volumes/detail" \
  -H "X-Auth-Token: $TOKEN" | jq

# Create volume
curl -s -X POST "http://localhost:8776/v3/$PROJECT_ID/volumes" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"volume": {"name": "my-volume", "size": 10}}' | jq

# Get volume
curl -s "http://localhost:8776/v3/$PROJECT_ID/volumes/{volume_id}" \
  -H "X-Auth-Token: $TOKEN" | jq

# Update volume
curl -s -X PUT "http://localhost:8776/v3/$PROJECT_ID/volumes/{volume_id}" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"volume": {"name": "renamed-volume"}}' | jq

# Extend volume
curl -s -X POST "http://localhost:8776/v3/$PROJECT_ID/volumes/{volume_id}/action" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"os-extend": {"new_size": 20}}'

# Delete volume
curl -s -X DELETE "http://localhost:8776/v3/$PROJECT_ID/volumes/{volume_id}" \
  -H "X-Auth-Token: $TOKEN"
```

### Snapshots

```bash
# List snapshots
curl -s "http://localhost:8776/v3/$PROJECT_ID/snapshots/detail" \
  -H "X-Auth-Token: $TOKEN" | jq

# Create snapshot
curl -s -X POST "http://localhost:8776/v3/$PROJECT_ID/snapshots" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"snapshot": {"name": "my-snapshot", "volume_id": "{volume_id}"}}' | jq

# Delete snapshot
curl -s -X DELETE "http://localhost:8776/v3/$PROJECT_ID/snapshots/{snapshot_id}" \
  -H "X-Auth-Token: $TOKEN"
```

### Volume Types

```bash
# List volume types
curl -s "http://localhost:8776/v3/$PROJECT_ID/types" \
  -H "X-Auth-Token: $TOKEN" | jq

# Create volume type
curl -s -X POST "http://localhost:8776/v3/$PROJECT_ID/types" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"volume_type": {"name": "ssd", "description": "SSD storage"}}' | jq

# Change a volume's type (available or in-use volumes; 404 for an unknown type,
# 400 for the type it already has). Per-type quota usage follows the volume.
curl -s -X POST "http://localhost:8776/v3/$PROJECT_ID/volumes/{volume_id}/action" \
  -H "X-Auth-Token: $TOKEN" -H "Content-Type: application/json" \
  -d '{"os-retype": {"new_type": "ssd", "migration_policy": "never"}}'
```

## Glance (Image)

### Images

```bash
# List images
curl -s "http://localhost:9292/v2/images" \
  -H "X-Auth-Token: $TOKEN" | jq

# Create image
curl -s -X POST "http://localhost:9292/v2/images" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "my-image", "container_format": "bare", "disk_format": "qcow2"}' | jq

# Get image
curl -s "http://localhost:9292/v2/images/{image_id}" \
  -H "X-Auth-Token: $TOKEN" | jq

# Update image (JSON Patch)
curl -s -X PATCH "http://localhost:9292/v2/images/{image_id}" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/openstack-images-v2.1-json-patch" \
  -d '[{"op": "replace", "path": "/name", "value": "new-name"}]' | jq

# Upload image data
curl -s -X PUT "http://localhost:9292/v2/images/{image_id}/file" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/octet-stream" \
  --data-binary @/path/to/image.qcow2

# Add tag
curl -s -X PUT "http://localhost:9292/v2/images/{image_id}/tags/my-tag" \
  -H "X-Auth-Token: $TOKEN"

# Deactivate image
curl -s -X POST "http://localhost:9292/v2/images/{image_id}/actions/deactivate" \
  -H "X-Auth-Token: $TOKEN"

# Delete image
curl -s -X DELETE "http://localhost:9292/v2/images/{image_id}" \
  -H "X-Auth-Token: $TOKEN"
```

### Image Sharing

```bash
# Set visibility to shared
curl -s -X PATCH "http://localhost:9292/v2/images/{image_id}" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/openstack-images-v2.1-json-patch" \
  -d '[{"op": "replace", "path": "/visibility", "value": "shared"}]'

# Add member (share with project)
curl -s -X POST "http://localhost:9292/v2/images/{image_id}/members" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"member": "{project_id}"}' | jq

# List members
curl -s "http://localhost:9292/v2/images/{image_id}/members" \
  -H "X-Auth-Token: $TOKEN" | jq
```

## Neutron (Networking)

### Networks

```bash
# List networks
curl -s "http://localhost:9696/v2.0/networks" \
  -H "X-Auth-Token: $TOKEN" | jq

# Create network
curl -s -X POST "http://localhost:9696/v2.0/networks" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"network": {"name": "my-network", "admin_state_up": true}}' | jq

# Get network
curl -s "http://localhost:9696/v2.0/networks/{network_id}" \
  -H "X-Auth-Token: $TOKEN" | jq

# Delete network
curl -s -X DELETE "http://localhost:9696/v2.0/networks/{network_id}" \
  -H "X-Auth-Token: $TOKEN"
```

### Sharing a network with another project (RBAC)

```bash
# Share a network with one project
curl -s -X POST "http://localhost:9696/v2.0/rbac-policies" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"rbac_policy": {"object_type": "network", "object_id": "{network_id}",
       "target_tenant": "{project_id}", "action": "access_as_shared"}}' | jq

# List the policies on a network. The policy is owned by the network's project,
# not by the admin session that created it.
curl -s "http://localhost:9696/v2.0/rbac-policies?object_id={network_id}" \
  -H "X-Auth-Token: $TOKEN" | jq

# Revoking a share still in use is a 409 until the target project's ports are gone
curl -s -X DELETE "http://localhost:9696/v2.0/rbac-policies/{policy_id}" \
  -H "X-Auth-Token: $TOKEN" | jq
```

The target project may create ports on a network shared this way, but may not
pin `fixed_ips[].ip_address` on it — that is admin-or-network-owner in Neutron
and answers `403`. See
[Tenant Isolation → Network Sharing](./architecture/tenant-isolation.md#network-sharing).

### Subnets

```bash
# List subnets
curl -s "http://localhost:9696/v2.0/subnets" \
  -H "X-Auth-Token: $TOKEN" | jq

# Create subnet
curl -s -X POST "http://localhost:9696/v2.0/subnets" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "subnet": {
      "name": "my-subnet",
      "network_id": "{network_id}",
      "ip_version": 4,
      "cidr": "10.0.0.0/24"
    }
  }' | jq

# Create an IPv6 subnet. SLAAC and dhcpv6-stateless derive each port's address
# from the prefix, so both need a /64; dhcpv6-stateful allocates from a pool and
# does not.
curl -s -X POST "http://localhost:9696/v2.0/subnets" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "subnet": {
      "name": "my-v6-subnet",
      "network_id": "{network_id}",
      "ip_version": 6,
      "cidr": "2001:db8:1::/64",
      "ipv6_ra_mode": "slaac",
      "ipv6_address_mode": "slaac"
    }
  }' | jq

# Delete subnet
curl -s -X DELETE "http://localhost:9696/v2.0/subnets/{subnet_id}" \
  -H "X-Auth-Token: $TOKEN"
```

Both address modes are read-only once the subnet exists, and the create call
validates them:

| Condition | Status | Message |
|-----------|--------|---------|
| A mode on an IPv4 subnet | 400 | `ipv6_ra_mode is not valid when ip_version is 4` |
| A mode outside `slaac` / `dhcpv6-stateful` / `dhcpv6-stateless` | 400 | `Invalid value for <attribute>: <value>` |
| `slaac` or `dhcpv6-stateless` without a /64 | 400 | `Invalid CIDR <cidr> for IPv6 address mode…` |
| Either mode named in a `PUT` | 400 | `Cannot update read-only attribute <attribute>` |

A subnet with no `gateway_ip` of its own gets one derived from the prefix
(`2001:db8:1::1`), along with an allocation pool covering the rest of it — a
client that will not attach a router to a gateway-less subnet therefore behaves
the same here as on a real cloud.

On a SLAAC or stateless subnet a port's address is the modified EUI-64 of its
MAC, so ask for the subnet and let Neutron fill it in
(`"fixed_ips": [{"subnet_id": "{subnet_id}"}]`). Naming an address there is
refused with `400 InvalidInput` — except the address the port already holds,
so a client may read the list, change one entry and send the whole list back.
A port on a dual-stack network gets one address per family.

### Ports

```bash
# List ports
curl -s "http://localhost:9696/v2.0/ports" \
  -H "X-Auth-Token: $TOKEN" | jq

# Create port
curl -s -X POST "http://localhost:9696/v2.0/ports" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"port": {"name": "my-port", "network_id": "{network_id}"}}' | jq

# Delete port
curl -s -X DELETE "http://localhost:9696/v2.0/ports/{port_id}" \
  -H "X-Auth-Token: $TOKEN"
```

### Routers

```bash
# List routers
curl -s "http://localhost:9696/v2.0/routers" \
  -H "X-Auth-Token: $TOKEN" | jq

# Create router
curl -s -X POST "http://localhost:9696/v2.0/routers" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"router": {"name": "my-router", "admin_state_up": true}}' | jq

# Set external gateway
curl -s -X PUT "http://localhost:9696/v2.0/routers/{router_id}" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"router": {"external_gateway_info": {"network_id": "{external_network_id}"}}}' | jq

# Add router interface
curl -s -X PUT "http://localhost:9696/v2.0/routers/{router_id}/add_router_interface" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"subnet_id": "{subnet_id}"}' | jq

# Remove router interface
curl -s -X PUT "http://localhost:9696/v2.0/routers/{router_id}/remove_router_interface" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"subnet_id": "{subnet_id}"}' | jq

# Delete router
curl -s -X DELETE "http://localhost:9696/v2.0/routers/{router_id}" \
  -H "X-Auth-Token: $TOKEN"
```

### Floating IPs

A list filter given more than once matches any of its values, as in Neutron
(this is how neutronclient sends a list): `?port_id=a&port_id=b` returns the
floating IPs of both ports. This holds for every ID filter on every list.

```bash
# List floating IPs
curl -s "http://localhost:9696/v2.0/floatingips" \
  -H "X-Auth-Token: $TOKEN" | jq

# Create floating IP
curl -s -X POST "http://localhost:9696/v2.0/floatingips" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"floatingip": {"floating_network_id": "{external_network_id}"}}' | jq

# Associate with port
curl -s -X PUT "http://localhost:9696/v2.0/floatingips/{floatingip_id}" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"floatingip": {"port_id": "{port_id}"}}' | jq

# Delete floating IP
curl -s -X DELETE "http://localhost:9696/v2.0/floatingips/{floatingip_id}" \
  -H "X-Auth-Token: $TOKEN"
```

The create call rejects an unusable target network the way Neutron does, so a
client can tell a configuration mistake from a missing resource:

| Condition | Status | Message |
|-----------|--------|---------|
| Network does not exist | 404 | `External network not found` |
| Network exists but is not external | 400 | `Network <id> is not a valid external network` |
| External network has no IPv4 subnet | 400 | `Network <id> does not contain any IPv4 subnet` |

A network shared to the project through an `access_as_external` RBAC policy counts
as external here, exactly as it does for a router gateway.

The port that holds the address (`device_owner: network:floatingip`) belongs to no
project, as in real Neutron — *"This external port is never exposed to the
project"* — so it does not appear in the tenant's `/v2.0/ports` listing and is only
retrievable with an admin token. The same is true of a router's
`network:router_gateway` port.

### Security Groups

```bash
# List security groups
curl -s "http://localhost:9696/v2.0/security-groups" \
  -H "X-Auth-Token: $TOKEN" | jq

# Create security group
curl -s -X POST "http://localhost:9696/v2.0/security-groups" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"security_group": {"name": "web-servers", "description": "Security group for web servers"}}' | jq

# Create rule (SSH)
curl -s -X POST "http://localhost:9696/v2.0/security-group-rules" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "security_group_rule": {
      "security_group_id": "{security_group_id}",
      "direction": "ingress",
      "protocol": "tcp",
      "port_range_min": 22,
      "port_range_max": 22,
      "remote_ip_prefix": "0.0.0.0/0"
    }
  }' | jq

# Create rule (HTTP)
curl -s -X POST "http://localhost:9696/v2.0/security-group-rules" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "security_group_rule": {
      "security_group_id": "{security_group_id}",
      "direction": "ingress",
      "protocol": "tcp",
      "port_range_min": 80,
      "port_range_max": 80,
      "remote_ip_prefix": "0.0.0.0/0"
    }
  }' | jq

# Delete rule
curl -s -X DELETE "http://localhost:9696/v2.0/security-group-rules/{rule_id}" \
  -H "X-Auth-Token: $TOKEN"

# Delete security group
curl -s -X DELETE "http://localhost:9696/v2.0/security-groups/{security_group_id}" \
  -H "X-Auth-Token: $TOKEN"
```

#### A server's security groups

As in Nova with Neutron, a server's groups are its ports' groups. A port Nova
creates for a `networks: [{"uuid": ...}]` boot gets the groups named in
`security_groups` (or the project's `default`), and a port created through
Neutron without `security_groups` also lands in `default`. Changing a port's
groups through Neutron shows up in both views below.

```bash
# Groups of a server (one entry per port and group, as Nova returns them)
curl -s "http://localhost:8774/v2.1/servers/{server_id}/os-security-groups" \
  -H "X-Auth-Token: $TOKEN" | jq

# Add a group to every port of the server (name or ID; 404 if unknown,
# 409 if the name is ambiguous, 400 if a port has port security disabled)
curl -s -X POST "http://localhost:8774/v2.1/servers/{server_id}/action" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"addSecurityGroup": {"name": "web-servers"}}'

# Remove it again (404 if no port of the server has it)
curl -s -X POST "http://localhost:8774/v2.1/servers/{server_id}/action" \
  -H "X-Auth-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"removeSecurityGroup": {"name": "web-servers"}}'
```

## Placement (Resource Providers)

```bash
# List resource providers (one seeded provider mirrors the default hypervisor)
curl -s "http://localhost:8778/resource_providers" \
  -H "X-Auth-Token: $TOKEN" | jq

# Pick the first provider's UUID
RP_UUID=$(curl -s "http://localhost:8778/resource_providers" \
  -H "X-Auth-Token: $TOKEN" | jq -r '.resource_providers[0].uuid')

# Inventories: VCPU / MEMORY_MB / DISK_GB capacity, with reserved + allocation_ratio
curl -s "http://localhost:8778/resource_providers/$RP_UUID/inventories" \
  -H "X-Auth-Token: $TOKEN" | jq

# Usages: the sum of the allocations below
curl -s "http://localhost:8778/resource_providers/$RP_UUID/usages" \
  -H "X-Auth-Token: $TOKEN" | jq

# Allocations, by consumer (a Nova server) and by provider (the one named like
# the server's host, else the default). They come from the servers' flavors: a
# stopped server keeps its allocation, a shelved-offloaded one has none, and
# DISK_GB is root + ephemeral + swap, without the root disk for a server booted
# from a volume. An unknown consumer gets empty allocations, as in Placement.
curl -s "http://localhost:8778/allocations/{server_id}" -H "X-Auth-Token: $TOKEN" | jq
curl -s "http://localhost:8778/resource_providers/$RP_UUID/allocations" \
  -H "X-Auth-Token: $TOKEN" | jq

# Traits: set them with the provider's current generation (409 when stale);
# allocation_candidates honors required and forbidden (`!`) traits.
curl -s -X PUT "http://localhost:8778/resource_providers/$RP_UUID/traits" \
  -H "X-Auth-Token: $TOKEN" -H "Content-Type: application/json" \
  -d '{"traits": ["CUSTOM_GPU"], "resource_provider_generation": 0}' | jq

# Allocation candidates: pre-flight scheduler check. `resources` is comma-joined
# CLASS:amount. `allocation_requests` is non-empty when a provider can place the
# request, and empty when the cloud is full (effective capacity minus usage).
curl -s "http://localhost:8778/allocation_candidates?resources=VCPU:2,MEMORY_MB:2048" \
  -H "X-Auth-Token: $TOKEN" | jq

# A request larger than any provider's effective capacity returns no candidates
curl -s "http://localhost:8778/allocation_candidates?resources=VCPU:1000" \
  -H "X-Auth-Token: $TOKEN" | jq '.allocation_requests'
```

## Limits and Quotas

```bash
# Nova limits
curl -s "http://localhost:8774/v2.1/limits" \
  -H "X-Auth-Token: $TOKEN" | jq

# Cinder limits
curl -s "http://localhost:8776/v3/$PROJECT_ID/limits" \
  -H "X-Auth-Token: $TOKEN" | jq

# Neutron quotas
curl -s "http://localhost:9696/v2.0/quotas/$PROJECT_ID" \
  -H "X-Auth-Token: $TOKEN" | jq
```

## Object Storage (Swift)

The account is the `AUTH_<project id>` segment of the storage URL, which is what
the service catalog points a client at.

```bash
ACCOUNT="AUTH_$PROJECT_ID"

# Account metadata, usage totals and quotas
curl -s -I "http://localhost:8080/v1/$ACCOUNT" -H "X-Auth-Token: $TOKEN"

# Set a byte quota. Only a reseller (an admin token here) may write this;
# X-Account-Meta-Quota-Bytes is the obsoleted spelling and is translated.
curl -s -X POST "http://localhost:8080/v1/$ACCOUNT" \
  -H "X-Auth-Token: $TOKEN" -H "X-Account-Quota-Bytes: 10737418240"

# Containers and objects
curl -s -X PUT "http://localhost:8080/v1/$ACCOUNT/backups" -H "X-Auth-Token: $TOKEN"
curl -s -X PUT "http://localhost:8080/v1/$ACCOUNT/backups/dump.tar" \
  -H "X-Auth-Token: $TOKEN" --data-binary @dump.tar
curl -s "http://localhost:8080/v1/$ACCOUNT/backups?format=json" \
  -H "X-Auth-Token: $TOKEN" | jq

# An upload over the quota is refused with 413
```

## Per-volume-type quotas (Cinder)

Cinder derives a quota key per metric for every volume type, so a quota set
carries `gigabytes_<type>`, `volumes_<type>` and `snapshots_<type>` alongside the
totals. A key naming a type that does not exist is a 400.

```bash
curl -s -X PUT "http://localhost:8776/v3/$PROJECT_ID/os-quota-sets/$PROJECT_ID" \
  -H "X-Auth-Token: $TOKEN" -H 'Content-Type: application/json' \
  -d '{"quota_set": {"gigabytes": 2000, "gigabytes_nvme": 500, "volumes_nvme": 20}}' | jq

# With usage, every key reports limit / in_use / reserved
curl -s "http://localhost:8776/v3/$PROJECT_ID/os-quota-sets/$PROJECT_ID?usage=true" \
  -H "X-Auth-Token: $TOKEN" | jq
```

## Rating (CloudKitty)

```bash
# Summary grouped by project, table format (the default)
curl -s "http://localhost:8889/v2/summary?groupby=project_id" \
  -H "X-Auth-Token: $TOKEN" | jq

# Object format, filtered to one metric
curl -s "http://localhost:8889/v2/summary?response_format=object&filters=type:instance" \
  -H "X-Auth-Token: $TOKEN" | jq

# The individual rating points behind the summary
curl -s "http://localhost:8889/v2/dataframes" -H "X-Auth-Token: $TOKEN" | jq
```

## Federated identity

See [Federated identity (OIDC)](./federation.md) for the full flow. In short:

```bash
# Get an access token from the embedded OpenID Provider
ACCESS_TOKEN=$(curl -s -X POST http://localhost:5556/token \
  -d grant_type=password -d username=alice -d password=password \
  -d client_id=waldur -d client_secret=secret | jq -r .access_token)

# Exchange it for an unscoped Keystone token
curl -s -i -X POST \
  "http://localhost:5000/v3/OS-FEDERATION/identity_providers/keycloak/protocols/openid/auth" \
  -H "Authorization: Bearer $ACCESS_TOKEN" | grep -i x-subject-token

# Discover what it may scope to
curl -s http://localhost:5000/v3/OS-FEDERATION/projects \
  -H "X-Auth-Token: $UNSCOPED_TOKEN" | jq
```

## Project tags

```bash
curl -s -X PUT "http://localhost:5000/v3/projects/$PROJECT_ID/tags/managed-by-agent" \
  -H "X-Auth-Token: $TOKEN"

curl -s "http://localhost:5000/v3/projects?tags=managed-by-agent" \
  -H "X-Auth-Token: $TOKEN" | jq '.projects[].name'
```

## DNS (Designate)

Zones and recordsets are scoped to the token's project. Changes apply at once,
so a zone is `ACTIVE` in the 202 response. A new zone gets an SOA and an apex NS
recordset, which cannot be changed or deleted. Zone names are unique across
projects, and a project cannot create a zone inside (or above) another
project's zone. An admin token may add `X-Auth-All-Projects: true` or
`X-Auth-Sudo-Project-Id: <project>`.

```bash
ZONE_ID=$(curl -s -X POST http://localhost:9001/v2/zones \
  -H "X-Auth-Token: $TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "apps.example.org.", "email": "hostmaster@example.org", "ttl": 3600}' | jq -r .id)

curl -s -X POST "http://localhost:9001/v2/zones/$ZONE_ID/recordsets" \
  -H "X-Auth-Token: $TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "www.apps.example.org.", "type": "A", "records": ["192.0.2.10"], "ttl": 300}'

curl -s "http://localhost:9001/v2/zones/$ZONE_ID/recordsets" -H "X-Auth-Token: $TOKEN" | jq '.recordsets[] | {name, type, records}'
```

A zone can be shared with another project (Designate's shared zones). The
target project then sees the zone, may create recordsets of its own in it and
subzones under it, and may change only its own recordsets; the owner keeps
every right. A shared zone is deleted only with `X-Designate-Delete-Shares:
true`, and a share cannot be removed while the target still has recordsets in
the zone.

```bash
curl -s -X POST "http://localhost:9001/v2/zones/$ZONE_ID/shares" \
  -H "X-Auth-Token: $TOKEN" -H "Content-Type: application/json" \
  -d "{\"target_project_id\": \"$OTHER_PROJECT_ID\"}"

curl -s "http://localhost:9001/v2/zones/$ZONE_ID/shares" -H "X-Auth-Token: $TOKEN" | jq '.shared_zones'
```

Neutron's `dns-integration` extension publishes a floating IP when it is
created with both `dns_name` and `dns_domain`: an A record
`<dns_name>.<dns_domain>` appears in the zone of that name, and goes when the
floating IP is deleted. As in Neutron, the two attributes are set at create
only; an unknown domain is `404 DNSDomainNotFound`, a taken name
`409 DuplicateRecordSet`.

```bash
curl -s -X POST http://localhost:9696/v2.0/floatingips \
  -H "X-Auth-Token: $TOKEN" -H "Content-Type: application/json" \
  -d "{\"floatingip\": {\"floating_network_id\": \"$EXT_NET_ID\", \"dns_name\": \"app1\", \"dns_domain\": \"apps.example.org.\"}}"
```

## Related Documentation

- [Usage Guide](./usage.md) - General usage instructions
- [Federated identity (OIDC)](./federation.md) - Keystone federation and the embedded provider
- [Scenario Injection](./scenarios.md) - Failure testing
