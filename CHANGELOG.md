# Changelog

All notable changes to openstack-emulator will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/).

## [0.8.0] - 2026-12-30

### Added
- Send Nova, Cinder and Neutron notifications to an AMQP broker in oslo.messaging's `messagingv2` format, with `--notification-url` and `--notification-topics` (or `EMULATOR_NOTIFICATION_*` variables); without a broker URL nothing is sent
- Add a log of the last 1,000 notifications, with or without a broker: over HTTP at `/notifications` on the Scenarios service, and live on the status UI's Notifications page
- Add `POST /notifications` on the Scenarios service to send a notification by hand, including a false one
- Add scenarios that lose, delay, duplicate or corrupt notifications
- Add `notifications` values to the Helm chart and a Docker Compose example with RabbitMQ

### Changed
- Require `kombu` 5.7 or later, a new dependency

### Fixed
- Fix issuing a Keystone token answering 200 instead of 201
- Fix the status UI ignoring the network chosen for a new server

## [0.7.0] - 2026-12-12

### Added
- Let presets reproduce a cloud whose object IDs a client already holds: every object a preset creates takes an optional `id`, and references accept a name or an ID
- Let presets declare flavors, unbound ports with fixed IPs, floating IP addresses and ports, project quotas (including per-volume-type keys), servers that boot from a volume, and volumes made from an image
- Let presets declare RBAC policies sharing networks (as shared or external) and security groups, provider network attributes, MTU, host routes, security group rules with IDs and forward or self references, allowed address pairs, port security, router interfaces on ports and static routes, and SLAAC ports reproduced through their MAC
- Add the `advanced-networking` built-in preset
- Add `POST /api/resource-presets/load/inline` on the status UI to load a preset sent in the request into a running emulator, optionally after a reset to a fresh cloud, behind an admin token
- Add `Database.reset()`, which returns the emulator to a fresh start and keeps deployment settings
- Emulate Keystone federated users, implied roles and effective role assignments
- Add Nova rescue and unrescue, Cinder `os-retype`, Placement `GET /allocations/{consumer}` and writable provider traits
- Read the requested Nova microversion from `OpenStack-API-Version` or `X-OpenStack-Nova-API-Version`, and echo it in the response headers

### Changed
- Embed the flavor in Nova server details from microversion 2.47, as the server got it, and carry a server `description` from 2.19
- Place a server in its server group from the `os:scheduler_hints` (or `OS-SCH-HNT:scheduler_hints`) group hint, and remove it when the server is deleted
- Report `os-extended-volumes:volumes_attached` in Nova server details
- Compute key fingerprints as Nova does (MD5 of the decoded key); refuse malformed keys with 400 and a taken key name with 409
- Match any of the values of a Neutron list filter given more than once
- Derive Placement allocations and usages from each provider's servers: stopped servers keep their allocation, and DISK_GB is root + ephemeral + swap, without the root disk for a server booted from a volume
- Page Swift listings by marker, end_marker and limit, as Swift does
- Replace the truncated SSH keys of the `development` and `production` presets with real public keys

### Fixed
- Fix security group names resolving across projects in presets, so each project keeps its own `default` group
- Fix floating IPs in presets never being associated with their server, and `bootable: true` on preset volumes being ignored
- Fix preset volume attachments being recorded on the Cinder side only
- Fix creating a project, user, flavor or other object with a taken ID silently replacing the existing one
- Remove the never-mounted presets router in `emulator/api/presets.py`

## [0.6.4] - 2026-11-12

### Added
- Add `--server-action-seconds` option so start, stop and reboot take time and step through Nova's task states
- Add `os-resetState` server action so admins can put a server into the error state

### Changed
- Check every Nova server action against Nova's `vm_state` and `task_state` rules, returning 409 errors worded as Nova words them
- Derive the displayed server status from `vm_state` and `task_state`, using Nova's state names
- Accept hard reboots from SHUTOFF, PAUSED, SUSPENDED and ERROR, and let them take over a soft reboot in progress
- Match `?status=ACTIVE` server filters on `vm_state`, so active servers in the middle of a task are included
- Match names exactly in Keystone, Glance and Cinder list filters, as OpenStack does

### Fixed
- Fix resize and snapshot being accepted while a server is in an incompatible state, such as during a stop
- Fix reboot and `os-resetState` request bodies not being validated: malformed bodies now return 400 and reboot types must use Nova's exact spellings
- Fix task phase lookup failing when the clock is stepped backwards
- Fix the status UI override not ending a running task
- Fix settled actions, resize, confirm/revert resize and reset state not triggering auto-save

## [0.6.3] - 2026-10-12

### Changed
- Attach the volumes a server boots from (`block_device_mapping_v2` with `source_type=volume`) on creation, as Nova does: they are listed in `os-volume_attachments` as `vda`, `vdb`, … in boot order, read as in-use, and are released (or deleted, if `delete_on_termination`) with the server

### Fixed
- Fix detaching a volume through `DELETE /servers/{id}/os-volume_attachments/{volume_id}` answering 404 for every attachment: it is addressed by the volume's id, as in Nova, and releases the Cinder side of the attachment too

## [0.6.2] - 2026-10-06

### Changed
- Filter Neutron network, subnet and port listings by owner when an admin passes `tenant_id` or `project_id`, as Neutron does; networks shared with that project over RBAC are no longer returned, and project-scoped callers still see their own, RBAC-shared and external networks
- Let an admin act on any project's volumes and snapshots (show, update, delete, metadata and volume actions), as Cinder does, while a project-scoped token is restricted to its own project whatever the URL names
- Make `os-force_delete` admin-only, as in Cinder's default policy

### Fixed
- Fix the subnets of networks shared with a project over RBAC missing from that project's subnet listing and `GET`
- Fix an admin being refused deletion of another project's default security group; a project still cannot delete its own, and a group still attached to a port is refused with 409 `SecurityGroupInUse`
- Fix `os-force_delete` answering 202 for an attached volume it kept; it now answers 400, as `DELETE` does

## [0.6.1] - 2026-10-02

### Changed
- Derive a server's security groups from its ports, as Nova does: the server detail shows one entry per port binding (the key is left out when there are none), and `os-security-groups` lists the groups sorted by tenant and name
- Default Neutron ports created without `security_groups` to the project's default group, except ports with port security disabled and `network:*` ports

### Fixed
- Fix ports created for network-booted servers having no security groups: they now get the requested groups or the project default
- Return 400 for an unknown security group and 409 for an ambiguous group name when booting a server
- Match Nova's errors for `addSecurityGroup` and `removeSecurityGroup`: 404 for an unknown group, 409 for an ambiguous name, 400 for a port without port security or an IP, and 404 when removing a group no port has

## [0.6.0] - 2026-09-17

### Added
- Add IPv6 and dual-stack emulation to Neutron, with one address allocated per family for ports and router gateways on dual-stack networks
- Accept `ipv6_ra_mode` and `ipv6_address_mode` on subnet create, validate them as Neutron does, and refuse changes to them after creation
- Derive a port's address from the subnet prefix and its MAC on SLAAC and stateless DHCPv6 subnets, and refuse a caller-chosen address there
- Accept `fixed_ips` and `allowed_address_pairs` on port update, replacing the whole list as Neutron does
- Refuse allowed address pairs that name or cover a multicast range
- Allocate Octavia VIPs from their VIP subnet, so an IPv6 VIP subnet yields an IPv6 VIP
- Carry `ip_version` and the IPv6 address modes through preset subnets

### Fixed
- Fix IPv6 address allocation so it computes addresses directly instead of listing every address in the prefix, which made IPv6 subnets unusable
- Fix IPv6 subnet gateway and allocation pool derivation, which parsed the prefix as IPv4
- Fix floating IPs to be allocated only from IPv4 subnets and associated with a port's IPv4 fixed IP
- Fix server address `version`, which was always reported as 4
- Fix `0.0.0.0/0` being refused as an allowed address pair
- Return Neutron's own error messages for refused allowed address pairs, invalid IPv6 address modes and fixed addresses on auto-address subnets

## [0.5.0] - 2026-09-10

### Fixed
- Fix Neutron router deletion so a missing router, or one owned by another project, returns 404 `RouterNotFound` instead of a 409
- Fix Neutron router deletion to return 409 `RouterInUse` ("Router <id> still has ports") when the router still has interfaces attached
- Fix router deletion being blocked by an external gateway port, which is now released along with the router, as Neutron does

## [0.4.4] - 2026-09-08

### Added
- Serve the Nova server metadata sub-resource
- Publish a chart landing page alongside the Helm repository index

### Changed
- Roll the deployment pod when the preset ConfigMap changes
- Wire the dependency licence gate into CI

### Fixed
- Honour the `tenant_id`/`project_id` filter when listing Neutron routers
- Fix two latent faults in the chart publish job

## [0.4.3] - 2026-08-17

### Fixed
- Return Neutron API errors in Neutron's own error envelope

## [0.4.2] - 2026-08-03

### Added
- Allocate an external fixed IP on the gateway port when a router gateway is set
- Allocate floating IPs from the external subnet's allocation pool

### Changed
- Pin the ids of the seeded default networks so they are deterministic across restarts
- Match Neutron's error contract for floating IP and router gateway failures
- Update the docs to match the emulator's actual behaviour

## [0.4.1] - 2026-08-02

### Fixed
- Honour domain identifiers given by name when scoping authentication and identity resources
- Match Neutron's RBAC rules for shared networks

## [0.4.0] - 2026-08-02

### Added
- Add Swift object storage service with container and object APIs
- Add OIDC federated identity with an embedded OpenID Provider
- Add CloudKitty rating service
- Add a real token authorization model requiring role assignments for scoped tokens
- Show Swift, federation and OpenID Provider state in the status dashboard

### Changed
- Improve quota fidelity across services
- Bind ports when a server is booted
- Pin ruff and mypy so CI and local environments behave identically

### Fixed
- Answer a rejected token with 401 instead of 404
- Apply the port offset to the status dashboard health checks and service catalog

## [0.3.0] - 2026-07-31

### Added
- Log injected scenario failures and report which records are dropped during database load

### Changed
- Rework database persistence so state is restored across restarts
- Isolate save failures per record so one bad record no longer halts all persistence

### Fixed
- Connect failure injection to the requests it is meant to affect

## [0.2.4] - 2026-07-28

### Fixed
- Validate port ownership in Nova interface attach

## [0.2.3] - 2026-07-08

### Added
- Add Placement `/allocation_candidates` endpoint

## [0.2.2] - 2026-07-07

### Added
- Allow admin users to access servers across all projects

## [0.2.1] - 2026-06-29

### Changed
- Version code, Docker image, and Helm chart together from a single release
- Stop auto-pushing releases to a hard-coded remote; push to the explicit upstream and print the push command instead

### Fixed
- Fix changelog insertion on an empty changelog and make the helm test version-independent

## [0.2.0] - 2026-06-29

### Added
- Version code, Docker image, and Helm chart together from a single release

### Fixed
- Fix changelog insertion when the changelog is empty
- Make Helm test version-independent
- Push release tag to GitLab explicitly instead of the default remote
