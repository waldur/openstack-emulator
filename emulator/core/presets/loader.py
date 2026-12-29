"""Preset loader for OpenStack emulator."""

from __future__ import annotations

import ipaddress
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml  # type: ignore[import-untyped]

from emulator.core.database import eui64_address, subnet_addresses_come_from_prefix
from emulator.core.models import CinderQuota, ContainerFormat, DiskFormat, ImageVisibility
from emulator.core.presets.schema import (
    CinderConfig,
    FloatingIPConfig,
    GlanceConfig,
    KeystoneConfig,
    ListenerConfig,
    LoadBalancerConfig,
    NetworkConfig,
    NeutronConfig,
    NovaConfig,
    OctaviaConfig,
    PoolConfig,
    PresetConfig,
    ProjectConfig,
    RouterConfig,
    SecurityGroupConfig,
    ServerConfig,
    SubnetConfig,
    VolumeConfig,
)

if TYPE_CHECKING:
    from emulator.core.database import Database

logger = logging.getLogger(__name__)


@dataclass
class PresetResult:
    """Result of loading a preset."""

    success: bool
    preset_name: str
    resources_created: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    @property
    def resource_count(self) -> int:
        """Total number of resources created."""
        return sum(self.resources_created.values())


class PresetLoader:
    """Loads and applies resource presets to the database."""

    # Built-in preset directory
    BUILTIN_PRESETS_DIR = Path(__file__).parent.parent.parent / "presets"

    def __init__(self, db: Database) -> None:
        """Initialize the preset loader.

        Args:
            db: The database instance to load presets into.
        """
        self.db = db
        # Maps resource names to IDs for cross-referencing
        self._resource_map: dict[str, dict[str, str]] = {
            "projects": {},
            "users": {},
            "networks": {},
            "subnets": {},
            "routers": {},
            "security_groups": {},
            "servers": {},
            "volumes": {},
            "images": {},
            "load_balancers": {},
            "listeners": {},
            "pools": {},
            "groups": {},
            "volume_types": {},
            "ports": {},
        }
        # Servers booting from a volume, attached once Cinder has created it:
        # (server ID, server name, volume name or ID).
        self._boot_volumes: list[tuple[str, str, str]] = []
        # Project quotas, set once the volume types their keys may name exist:
        # (project ID, project name, quotas).
        self._pending_quotas: list[tuple[str, str, dict[str, int]]] = []

    def list_available_presets(self) -> list[dict[str, str]]:
        """List all available built-in presets.

        Returns:
            List of preset info dicts with 'name' and 'description' keys.
        """
        presets = []
        if self.BUILTIN_PRESETS_DIR.exists():
            for preset_file in self.BUILTIN_PRESETS_DIR.glob("*.yaml"):
                try:
                    with open(preset_file) as f:
                        data = yaml.safe_load(f)
                        presets.append(
                            {
                                "name": data.get("name", preset_file.stem),
                                "description": data.get("description", ""),
                                "file": preset_file.name,
                            }
                        )
                except Exception as e:
                    logger.warning(f"Failed to read preset {preset_file}: {e}")
        return presets

    def load_preset_by_name(self, name: str) -> PresetResult:
        """Load a built-in preset by name.

        Args:
            name: The preset name (without .yaml extension).

        Returns:
            PresetResult with success status and resource counts.
        """
        preset_path = self.BUILTIN_PRESETS_DIR / f"{name}.yaml"
        if not preset_path.exists():
            return PresetResult(
                success=False,
                preset_name=name,
                errors=[f"Preset '{name}' not found"],
            )
        return self.load_preset(preset_path)

    def load_preset(self, preset_path: str | Path) -> PresetResult:
        """Load a preset from a YAML file.

        Args:
            preset_path: Path to the preset YAML file.

        Returns:
            PresetResult with success status and resource counts.
        """
        preset_path = Path(preset_path)
        if not preset_path.exists():
            return PresetResult(
                success=False,
                preset_name=str(preset_path),
                errors=[f"File not found: {preset_path}"],
            )

        try:
            with open(preset_path) as f:
                raw_config = yaml.safe_load(f)
        except yaml.YAMLError as e:
            return PresetResult(
                success=False,
                preset_name=str(preset_path),
                errors=[f"YAML parse error: {e}"],
            )

        try:
            config = PresetConfig(**raw_config)
        except Exception as e:
            return PresetResult(
                success=False,
                preset_name=str(preset_path),
                errors=[f"Validation error: {e}"],
            )

        return self._apply_preset(config)

    def load_preset_from_dict(self, config_dict: dict[str, Any]) -> PresetResult:
        """Load a preset from a dictionary.

        Args:
            config_dict: The preset configuration as a dictionary.

        Returns:
            PresetResult with success status and resource counts.
        """
        try:
            config = PresetConfig(**config_dict)
        except Exception as e:
            return PresetResult(
                success=False,
                preset_name=config_dict.get("name", "unknown"),
                errors=[f"Validation error: {e}"],
            )

        return self._apply_preset(config)

    def _apply_preset(self, config: PresetConfig) -> PresetResult:
        """Apply a validated preset, announcing none of it as a change."""
        with self.db.notifications.suppressed():
            return self._apply_config(config)

    def _apply_config(self, config: PresetConfig) -> PresetResult:
        """Create the resources of a validated preset configuration.

        Args:
            config: The validated preset configuration.

        Returns:
            PresetResult with success status and resource counts.
        """
        result = PresetResult(success=True, preset_name=config.name)

        # Reset resource map
        for key in self._resource_map:
            self._resource_map[key] = {}
        self._boot_volumes = []
        self._pending_quotas = []

        # Build initial resource map from existing resources
        self._build_existing_resource_map()

        # Apply resources in dependency order
        try:
            # 1. Keystone resources (projects, users, roles)
            self._apply_keystone(config.keystone, result)

            # 2. Glance images
            self._apply_glance(config.glance, result)

            # 3. Neutron resources (networks, subnets, security groups, routers)
            self._apply_neutron(config.neutron, result)

            # 4. Nova resources (keypairs, servers)
            self._apply_nova(config.nova, result)

            # 5. Cinder resources (volumes, snapshots)
            self._apply_cinder(config.cinder, result)

            # Project quotas, now that the volume types exist
            for project_id, project_name, quotas in self._pending_quotas:
                self._apply_quotas(project_id, project_name, quotas, result)

            # 6. Floating IPs, now that their ports and servers exist
            self._apply_floating_ips(config.neutron, result)

            # 7. Octavia resources (load balancers, listeners, pools)
            self._apply_octavia(config.octavia, result)

            # 8. Swift accounts and containers
            self._apply_swift(config.swift, result)

            # 9. Federation wiring and the embedded OpenID Provider
            self._apply_federation(config.federation, result)

        except Exception as e:
            result.success = False
            result.errors.append(f"Unexpected error: {e}")
            logger.exception("Error applying preset")

        return result

    def _build_existing_resource_map(self) -> None:
        """Build resource map from existing database resources."""
        # Projects
        for project in self.db.list_projects():
            self._resource_map["projects"][project.name] = project.id

        # Users
        for user in self.db.list_users():
            self._resource_map["users"][user.name] = user.id

        # Networks
        for network in self.db.list_networks():
            self._resource_map["networks"][network.name] = network.id

        # Subnets
        for subnet in self.db.list_subnets():
            self._resource_map["subnets"][subnet.name] = subnet.id

        # Security groups
        for sg in self.db.list_security_groups():
            self._resource_map["security_groups"][self._sg_key(sg.project_id, sg.name)] = sg.id

        # Routers
        for router in self.db.list_routers():
            self._resource_map["routers"][router.name] = router.id

        # Servers
        for server in self.db.list_servers():
            self._resource_map["servers"][server.name] = server.id

        # Volumes
        for volume in self.db.list_volumes():
            self._resource_map["volumes"][volume.name] = volume.id

        # Images
        for image in self.db.list_glance_images():
            self._resource_map["images"][image.name] = image.id

        # Ports (named ones: Nova's and the floating IPs' own ports have no name)
        for port in self.db.list_ports():
            if port.name:
                self._resource_map["ports"][port.name] = port.id

        # Load balancers
        for lb in self.db.list_load_balancers():
            self._resource_map["load_balancers"][lb.name] = lb.id

    def _resolve_project_id(self, project_name: str | None) -> str:
        """Resolve a project name to ID.

        Args:
            project_name: The project name or None for default.

        Returns:
            The project ID.
        """
        if not project_name:
            return self.db._default_project_id

        if self.db.get_project(project_name) is not None:
            return project_name

        # Check resource map first
        if project_name in self._resource_map["projects"]:
            return self._resource_map["projects"][project_name]

        # Try to find by name in database
        project = self.db.get_project_by_name(project_name)
        if project:
            self._resource_map["projects"][project_name] = project.id
            return project.id

        return self.db._default_project_id

    def _resolve_user_id(self, user_name: str | None) -> str:
        """Resolve a user name to ID."""
        if not user_name:
            return self.db._default_user_id

        if user_name in self._resource_map["users"]:
            return self._resource_map["users"][user_name]

        user = self.db.get_user_by_name(user_name)
        if user:
            self._resource_map["users"][user_name] = user.id
            return user.id

        return self.db._default_user_id

    def _resolve_network_id(self, network_name: str) -> str | None:
        """Resolve a network name or ID to its ID."""
        if self.db.get_network(network_name) is not None:
            return network_name
        if network_name in self._resource_map["networks"]:
            return self._resource_map["networks"][network_name]

        networks = self.db.list_networks(name=network_name)
        if networks:
            self._resource_map["networks"][network_name] = networks[0].id
            return networks[0].id

        return None

    def _resolve_subnet_id(self, subnet_name: str) -> str | None:
        """Resolve a subnet name or ID to its ID."""
        if self.db.get_subnet(subnet_name) is not None:
            return subnet_name
        if subnet_name in self._resource_map["subnets"]:
            return self._resource_map["subnets"][subnet_name]

        subnets = self.db.list_subnets(name=subnet_name)
        if subnets:
            self._resource_map["subnets"][subnet_name] = subnets[0].id
            return subnets[0].id

        return None

    def _resolve_security_group_id(self, sg_name: str, project_id: str) -> str | None:
        """Resolve a security group name in a project, or an ID, to its ID.

        Names are looked up within the project: every project has its own
        ``default`` group, and presets reuse names such as ``ssh`` across
        projects.
        """
        by_id = self.db.get_security_group(sg_name)
        if by_id is not None and by_id.project_id == project_id:
            return sg_name
        key = self._sg_key(project_id, sg_name)
        if key in self._resource_map["security_groups"]:
            return self._resource_map["security_groups"][key]

        sgs = self.db.list_security_groups(project_id=project_id)
        for sg in sgs:
            if sg.name == sg_name:
                self._resource_map["security_groups"][key] = sg.id
                return sg.id

        return None

    def _resolve_server_id(self, server_name: str) -> str | None:
        """Resolve a server name or ID to its ID."""
        if self.db.get_server(server_name) is not None:
            return server_name
        if server_name in self._resource_map["servers"]:
            return self._resource_map["servers"][server_name]

        servers = self.db.list_servers(name=server_name)
        if servers:
            self._resource_map["servers"][server_name] = servers[0].id
            return servers[0].id

        return None

    def _resolve_image_id(self, image_name: str) -> str | None:
        """Resolve an image name or ID to its ID."""
        if self.db.get_glance_image(image_name) is not None:
            return image_name
        if image_name in self._resource_map["images"]:
            return self._resource_map["images"][image_name]

        images = self.db.list_glance_images(name=image_name)
        if images:
            self._resource_map["images"][image_name] = images[0].id
            return images[0].id

        return None

    def _resolve_flavor_id(self, flavor_name: str) -> str | None:
        """Resolve a flavor name to ID."""
        flavors = self.db.list_flavors()
        for flv in flavors:
            if flv.name == flavor_name:
                return flv.id
        # Try by ID
        flv_by_id = self.db.get_flavor(flavor_name)
        if flv_by_id:
            return flv_by_id.id
        return None

    def _resolve_volume_id(self, volume_name: str) -> str | None:
        """Resolve a volume name or ID to its ID."""
        if self.db.get_volume(volume_name) is not None:
            return volume_name
        if volume_name in self._resource_map["volumes"]:
            return self._resource_map["volumes"][volume_name]

        volumes = self.db.list_volumes()
        for volume in volumes:
            if volume.name == volume_name:
                self._resource_map["volumes"][volume_name] = volume.id
                return volume.id

        return None

    @staticmethod
    def _sg_key(project_id: str, name: str) -> str:
        return f"{project_id}/{name}"

    @staticmethod
    def _id_conflict(
        kind: str, name: str, existing_id: str, wanted_id: str | None, result: PresetResult
    ) -> bool:
        """Whether an object of this name exists under another ID than the preset's.

        Reloading a preset over its own objects is fine; finding the name taken
        by an object with a different ID means the cloud cannot match the
        preset, so the row fails instead of silently reusing the other object.
        """
        if wanted_id is None or wanted_id == existing_id:
            return False
        result.errors.append(
            f"{kind} '{name}' already exists with ID {existing_id}, not {wanted_id}"
        )
        return True

    def _resolve_port_id(self, port_ref: str) -> str | None:
        """Resolve a port name or ID to its ID."""
        if self.db.get_port(port_ref) is not None:
            return port_ref
        if port_ref in self._resource_map["ports"]:
            return self._resource_map["ports"][port_ref]
        for port in self.db.list_ports():
            if port.name == port_ref:
                self._resource_map["ports"][port_ref] = port.id
                return port.id
        return None

    def _apply_keystone(self, config: KeystoneConfig, result: PresetResult) -> None:
        """Apply Keystone resources."""
        count = 0

        for domain_name in config.domains:
            if self.db.get_domain_by_name(domain_name) is None:
                self.db.create_domain(name=domain_name)
                count += 1

        for role_name in config.roles:
            if self.db.get_role_by_name(role_name) is None:
                self.db.create_role(name=role_name)
                count += 1

        for project_cfg in config.projects:
            project = self._create_project(project_cfg, result)
            if project:
                count += 1
                # Create users for this project
                for user_cfg in project_cfg.users:
                    user = self._create_user(
                        user_cfg, project.id, result, domain_id=project.domain_id
                    )
                    if user:
                        count += 1

        # Standalone users after projects, whose roles they may hold.
        for standalone_cfg in config.users:
            if self._create_standalone_user(standalone_cfg, result):
                count += 1

        # Groups come last: their role assignments reference projects created
        # above, and their members reference users created with them.
        for group_cfg in config.groups:
            if self._create_group(group_cfg, result):
                count += 1

        result.resources_created["keystone"] = count

    def _create_standalone_user(self, cfg: Any, result: PresetResult) -> Any | None:
        """Create a user declared under ``keystone.users``.

        Its ``federated`` identities are stored as given, without checking the
        identity provider exists: the federation section is applied after this
        one. Like Keystone, the stored ``unique_id`` must be the URL-quoted form
        a login maps to (``alice%40example.org`` for ``alice@example.org``).
        """
        if cfg.name in self._resource_map["users"]:
            return self.db.get_user(self._resource_map["users"][cfg.name])
        try:
            domain = self.db.get_domain_by_name(cfg.domain)
            domain_id = domain.id if domain else cfg.domain
            federated = [
                {
                    "idp_id": identity.idp_id,
                    "protocol_id": protocol.protocol_id,
                    "unique_id": protocol.unique_id,
                    "display_name": cfg.name,
                }
                for identity in cfg.federated
                for protocol in identity.protocols
            ]
            user = self.db.create_user(
                name=cfg.name,
                domain_id=domain_id,
                password=cfg.password,
                email=cfg.email,
                enabled=cfg.enabled,
                user_id=cfg.id,
                federated=federated,
            )
            self._resource_map["users"][cfg.name] = user.id
            for role_cfg in cfg.roles:
                project_id = self._resource_map["projects"].get(role_cfg.project)
                role = self.db.get_role_by_name(role_cfg.role)
                if project_id is None or role is None:
                    result.errors.append(
                        f"User '{cfg.name}': unknown project '{role_cfg.project}' "
                        f"or role '{role_cfg.role}'"
                    )
                    continue
                self.db.assign_role_to_user_on_project(role.id, user.id, project_id)
            logger.info(f"Created user: {cfg.name} ({user.id})")
            return user
        except Exception as e:
            result.errors.append(f"Failed to create user '{cfg.name}': {e}")
            return None

    def _create_group(self, cfg: Any, result: PresetResult) -> Any | None:
        """Create a group, its memberships and its role assignments."""
        if cfg.name in self._resource_map["groups"]:
            return self.db.get_group(self._resource_map["groups"][cfg.name])

        try:
            domain = self.db.get_domain_by_name(cfg.domain)
            domain_id = domain.id if domain else cfg.domain
            group = self.db.create_group(
                name=cfg.name, domain_id=domain_id, description=cfg.description
            )
            self._resource_map["groups"][cfg.name] = group.id

            for user_name in cfg.users:
                user = self.db.get_user_by_name(user_name, domain_id)
                if user is not None:
                    self.db.add_user_to_group(user.id, group.id)

            for assignment in cfg.role_assignments:
                project = self.db.get_project_by_name(assignment.get("project", ""), domain_id)
                role = self.db.get_role_by_name(assignment.get("role", ""))
                if project is not None and role is not None:
                    self.db.assign_role_to_group_on_project(role.id, group.id, project.id)

            logger.info(f"Created group: {cfg.name} ({group.id})")
            return group
        except Exception as e:
            result.errors.append(f"Failed to create group '{cfg.name}': {e}")
            return None

    def _create_project(self, cfg: ProjectConfig, result: PresetResult) -> Any | None:
        """Create a project from config."""
        # Skip if already exists
        if cfg.name in self._resource_map["projects"]:
            project_id = self._resource_map["projects"][cfg.name]
            if self._id_conflict("Project", cfg.name, project_id, cfg.id, result):
                return None
            logger.debug(f"Project '{cfg.name}' already exists, skipping")
            self._pending_quotas.append((project_id, cfg.name, cfg.quotas))
            return self.db.get_project(project_id)

        try:
            domain = self.db.get_domain_by_name(cfg.domain)
            project = self.db.create_project(
                name=cfg.name,
                domain_id=domain.id if domain else cfg.domain,
                description=cfg.description,
                tags=cfg.tags,
                project_id=cfg.id,
            )
            self._resource_map["projects"][cfg.name] = project.id
            logger.info(f"Created project: {cfg.name} ({project.id})")
            # Applied after Cinder, whose per-volume-type keys name the types.
            self._pending_quotas.append((project.id, cfg.name, cfg.quotas))
            return project
        except Exception as e:
            result.errors.append(f"Failed to create project '{cfg.name}': {e}")
            return None

    def _create_user(
        self,
        cfg: Any,
        project_id: str,
        result: PresetResult,
        domain_id: str = "default",
    ) -> Any | None:
        """Create a user from config.

        The user is placed in its project's domain rather than the default one:
        a user and the project it holds a role on have to be reachable from the
        same domain, and a federated mapping that names a domain resolves the
        account there.
        """
        # Skip if already exists
        if cfg.name in self._resource_map["users"]:
            user_id = self._resource_map["users"][cfg.name]
            if self._id_conflict("User", cfg.name, user_id, cfg.id, result):
                return None
            logger.debug(f"User '{cfg.name}' already exists, skipping")
            return self.db.get_user(user_id)

        try:
            user = self.db.create_user(
                name=cfg.name,
                password=cfg.password,
                domain_id=domain_id,
                email=cfg.email or f"{cfg.name}@example.com",
                default_project_id=project_id,
                user_id=cfg.id,
            )
            self._resource_map["users"][cfg.name] = user.id
            logger.info(f"Created user: {cfg.name} ({user.id})")

            # Assign roles
            for role_name in cfg.roles:
                role = self.db.get_role_by_name(role_name)
                if role:
                    self.db.assign_role_to_user_on_project(role.id, user.id, project_id)
                    logger.debug(f"Assigned role '{role_name}' to user '{cfg.name}'")

            return user
        except Exception as e:
            result.errors.append(f"Failed to create user '{cfg.name}': {e}")
            return None

    # Which service owns each quota key a preset may set: the limits the
    # emulator's quota sets carry, by their OpenStack names.
    _NOVA_QUOTAS = frozenset(
        {
            "instances",
            "cores",
            "ram",
            "metadata_items",
            "injected_files",
            "injected_file_content_bytes",
            "injected_file_path_bytes",
            "key_pairs",
            "server_groups",
            "server_group_members",
        }
    )
    _CINDER_QUOTAS = frozenset(
        {
            "volumes",
            "gigabytes",
            "snapshots",
            "per_volume_gigabytes",
            "backups",
            "backup_gigabytes",
            "groups",
        }
    )
    _NEUTRON_QUOTAS = frozenset(
        {
            "network",
            "subnet",
            "subnetpool",
            "port",
            "router",
            "floatingip",
            "security_group",
            "security_group_rule",
            "rbac_policy",
        }
    )

    def _apply_quotas(
        self, project_id: str, project_name: str, quotas: dict[str, int], result: PresetResult
    ) -> None:
        """Set a project's quota limits, each through the service that owns it.

        Cinder's per-volume-type keys (``gigabytes_<type>``, ``volumes_<type>``,
        ``snapshots_<type>``) are accepted for the volume types that exist.
        """
        type_names = {vt.name for vt in self.db.list_volume_types()}
        per_type = {
            key: value
            for key, value in quotas.items()
            if any(
                key == f"{metric}_{name}"
                for metric in CinderQuota.PER_TYPE_METRICS
                for name in type_names
            )
        }
        known = self._NOVA_QUOTAS | self._CINDER_QUOTAS | self._NEUTRON_QUOTAS
        unknown = sorted(set(quotas) - known - set(per_type))
        if unknown:
            result.errors.append(f"Project '{project_name}': unknown quota keys {unknown}")
        nova = {k: v for k, v in quotas.items() if k in self._NOVA_QUOTAS}
        neutron = {k: v for k, v in quotas.items() if k in self._NEUTRON_QUOTAS}
        if nova:
            self.db.update_nova_quota(project_id, **nova)
        if any(k in self._CINDER_QUOTAS for k in quotas) or per_type:
            self.db.update_cinder_quota(
                project_id,
                volumes=quotas.get("volumes"),
                gigabytes=quotas.get("gigabytes"),
                snapshots=quotas.get("snapshots"),
                per_volume_gigabytes=quotas.get("per_volume_gigabytes"),
                backups=quotas.get("backups"),
                backup_gigabytes=quotas.get("backup_gigabytes"),
                groups=quotas.get("groups"),
                per_type=per_type or None,
            )
        if neutron:
            self.db.update_neutron_quota(project_id, **neutron)

    def _apply_glance(self, config: GlanceConfig, result: PresetResult) -> None:
        """Apply Glance resources."""
        count = 0

        for image_cfg in config.images:
            if image_cfg.name in self._resource_map["images"]:
                logger.debug(f"Image '{image_cfg.name}' already exists, skipping")
                continue

            try:
                # Convert string values to enums
                visibility = ImageVisibility(image_cfg.visibility)
                container_format = (
                    ContainerFormat(image_cfg.container_format)
                    if image_cfg.container_format
                    else None
                )
                disk_format = DiskFormat(image_cfg.disk_format) if image_cfg.disk_format else None

                image = self.db.create_glance_image(
                    name=image_cfg.name,
                    owner="admin",
                    visibility=visibility,
                    container_format=container_format,
                    disk_format=disk_format,
                    min_disk=image_cfg.min_disk,
                    min_ram=image_cfg.min_ram,
                    architecture=image_cfg.architecture,
                    os_distro=image_cfg.os_distro,
                    os_version=image_cfg.os_version,
                    image_id=image_cfg.id,
                )
                self._resource_map["images"][image_cfg.name] = image.id
                count += 1
                logger.info(f"Created image: {image_cfg.name} ({image.id})")
            except Exception as e:
                result.errors.append(f"Failed to create image '{image_cfg.name}': {e}")

        result.resources_created["glance"] = count

    def _apply_neutron(self, config: NeutronConfig, result: PresetResult) -> None:
        """Apply Neutron resources."""
        count = 0

        # 1. Create networks and subnets
        for network_cfg in config.networks:
            network, subnet_count = self._create_network(network_cfg, result)
            if network:
                count += 1 + subnet_count

        # 2. Create security groups, then their rules: a rule may admit a group
        # declared after its own, or its own group.
        created_groups = []
        for sg_cfg in config.security_groups:
            sg, created = self._create_security_group(sg_cfg, result)
            if sg:
                count += 1
                if created:
                    created_groups.append((sg_cfg, sg))
        for sg_cfg, sg in created_groups:
            self._create_security_group_rules(sg_cfg, sg, result)

        # 3. Create ports, unbound; servers bind them in the Nova step, and
        # router interfaces may sit on them.
        for port_cfg in config.ports:
            if self._create_port(port_cfg, result):
                count += 1

        # 4. RBAC policies, once the networks, groups and projects exist, and
        # before routers, whose gateway may be external to them only by RBAC.
        for rbac_cfg in config.rbac_policies:
            if self._create_rbac_policy(rbac_cfg, result):
                count += 1

        # 5. Create routers, their interfaces and static routes
        for router_cfg in config.routers:
            router = self._create_router(router_cfg, result)
            if router:
                count += 1

        # Floating IPs come after the servers (see _apply_preset), which
        # they may be associated with.
        result.resources_created["neutron"] = count

    def _apply_floating_ips(self, config: NeutronConfig, result: PresetResult) -> None:
        """Create floating IPs, once the ports and servers they go to exist."""
        count = 0
        for fip_cfg in config.floating_ips:
            if self._create_floating_ip(fip_cfg, result):
                count += 1
        result.resources_created["neutron"] = result.resources_created.get("neutron", 0) + count

    def _create_port(self, cfg: Any, result: PresetResult) -> Any | None:
        """Create an unbound port with the fixed IPs and security groups given."""
        if cfg.id and self.db.get_port(cfg.id) is not None:
            logger.debug(f"Port '{cfg.name}' ({cfg.id}) already exists, skipping")
            return self.db.get_port(cfg.id)
        if cfg.name in self._resource_map["ports"]:
            port_id = self._resource_map["ports"][cfg.name]
            if self._id_conflict("Port", cfg.name, port_id, cfg.id, result):
                return None
            return self.db.get_port(port_id)

        project_id = self._resolve_project_id(cfg.project)
        network_id = self._resolve_network_id(cfg.network)
        if not network_id:
            result.errors.append(f"Port '{cfg.name}': network '{cfg.network}' not found")
            return None

        fixed_ips = []
        for ip_cfg in cfg.fixed_ips:
            subnet_id = self._resolve_subnet_id(ip_cfg.subnet)
            if not subnet_id:
                result.errors.append(f"Port '{cfg.name}': subnet '{ip_cfg.subnet}' not found")
                return None
            fixed_ip = {"subnet_id": subnet_id}
            subnet = self.db.get_subnet(subnet_id)
            if subnet is not None and subnet_addresses_come_from_prefix(subnet):
                # SLAAC: the address is the prefix plus the MAC, and Neutron
                # refuses a chosen one. A preset reproduces it by giving the MAC;
                # an address it lists must be the one that MAC yields.
                if ip_cfg.ip_address:
                    if not cfg.mac_address:
                        result.errors.append(
                            f"Port '{cfg.name}': {ip_cfg.ip_address} on {ip_cfg.subnet} comes "
                            f"from the MAC; give mac_address"
                        )
                        return None
                    derived = eui64_address(subnet.cidr, cfg.mac_address)
                    if ipaddress.ip_address(derived) != ipaddress.ip_address(ip_cfg.ip_address):
                        result.errors.append(
                            f"Port '{cfg.name}': MAC {cfg.mac_address} gives {derived} on "
                            f"{ip_cfg.subnet}, not {ip_cfg.ip_address}"
                        )
                        return None
            elif ip_cfg.ip_address:
                fixed_ip["ip_address"] = ip_cfg.ip_address
            fixed_ips.append(fixed_ip)

        security_groups = []
        for sg_ref in cfg.security_groups:
            sg_id = self._resolve_security_group_id(sg_ref, project_id)
            if not sg_id:
                result.errors.append(f"Port '{cfg.name}': security group '{sg_ref}' not found")
                return None
            security_groups.append(sg_id)

        try:
            port = self.db.create_port(
                network_id=network_id,
                project_id=project_id,
                name=cfg.name,
                description=cfg.description,
                mac_address=cfg.mac_address,
                fixed_ips=fixed_ips or None,
                security_groups=security_groups or None,
                validate_fixed_ips=bool(fixed_ips),
                port_security_enabled=cfg.port_security_enabled,
                allowed_address_pairs=cfg.allowed_address_pairs or None,
                port_id=cfg.id,
            )
            if port is None:
                result.errors.append(f"Failed to create port '{cfg.name}'")
                return None
            self._resource_map["ports"][cfg.name] = port.id
            logger.info(f"Created port: {cfg.name} ({port.id})")
            return port
        except Exception as e:
            result.errors.append(f"Failed to create port '{cfg.name}': {e}")
            return None

    def _create_network(self, cfg: NetworkConfig, result: PresetResult) -> tuple[Any | None, int]:
        """Create a network and its subnets."""
        # Skip if already exists
        if cfg.name in self._resource_map["networks"]:
            network_id = self._resource_map["networks"][cfg.name]
            if self._id_conflict("Network", cfg.name, network_id, cfg.id, result):
                return None, 0
            logger.debug(f"Network '{cfg.name}' already exists, skipping")
            return self.db.get_network(network_id), 0

        project_id = self._resolve_project_id(cfg.project)

        try:
            network = self.db.create_network(
                name=cfg.name,
                project_id=project_id,
                description=cfg.description,
                shared=cfg.shared,
                external=cfg.external,
                mtu=cfg.mtu,
                port_security_enabled=cfg.port_security_enabled,
                provider_network_type=cfg.provider_network_type,
                provider_physical_network=cfg.provider_physical_network,
                provider_segmentation_id=cfg.provider_segmentation_id,
                network_id=cfg.id,
            )
            self._resource_map["networks"][cfg.name] = network.id
            logger.info(f"Created network: {cfg.name} ({network.id})")

            # Create subnets
            subnet_count = 0
            for subnet_cfg in cfg.subnets:
                subnet = self._create_subnet(subnet_cfg, network.id, project_id, result)
                if subnet:
                    subnet_count += 1

            return network, subnet_count
        except Exception as e:
            result.errors.append(f"Failed to create network '{cfg.name}': {e}")
            return None, 0

    def _create_subnet(
        self,
        cfg: SubnetConfig,
        network_id: str,
        project_id: str,
        result: PresetResult,
    ) -> Any | None:
        """Create a subnet."""
        if cfg.name in self._resource_map["subnets"]:
            subnet_id = self._resource_map["subnets"][cfg.name]
            if self._id_conflict("Subnet", cfg.name, subnet_id, cfg.id, result):
                return None
            logger.debug(f"Subnet '{cfg.name}' already exists, skipping")
            return self.db.get_subnet(subnet_id)

        try:
            allocation_pools = None
            if cfg.allocation_pools:
                allocation_pools = cfg.allocation_pools

            subnet = self.db.create_subnet(
                network_id=network_id,
                cidr=cfg.cidr,
                project_id=project_id,
                name=cfg.name,
                ip_version=cfg.ip_version,
                gateway_ip=cfg.gateway,
                allocation_pools=allocation_pools,
                dns_nameservers=cfg.dns_nameservers if cfg.dns_nameservers else None,
                enable_dhcp=cfg.enable_dhcp,
                ipv6_ra_mode=cfg.ipv6_ra_mode,
                ipv6_address_mode=cfg.ipv6_address_mode,
                description=cfg.description,
                host_routes=cfg.host_routes or None,
                subnet_id=cfg.id,
            )
            if subnet is None:
                result.errors.append(f"Failed to create subnet '{cfg.name}': refused")
            if subnet:
                self._resource_map["subnets"][cfg.name] = subnet.id
                logger.info(f"Created subnet: {cfg.name} ({subnet.id})")
            return subnet
        except Exception as e:
            result.errors.append(f"Failed to create subnet '{cfg.name}': {e}")
            return None

    def _create_security_group(
        self, cfg: SecurityGroupConfig, result: PresetResult
    ) -> tuple[Any | None, bool]:
        """Create a security group, without its rules. Returns (group, created)."""
        project_id = self._resolve_project_id(cfg.project)

        # Check if exists
        existing_id = self._resolve_security_group_id(cfg.name, project_id)
        if existing_id and self._id_conflict(
            "Security group", cfg.name, existing_id, cfg.id, result
        ):
            return None, False
        if existing_id:
            logger.debug(f"Security group '{cfg.name}' already exists, skipping")
            return self.db.get_security_group(existing_id), False

        try:
            sg = self.db.create_security_group(
                name=cfg.name,
                project_id=project_id,
                description=cfg.description,
                security_group_id=cfg.id,
            )
            self._resource_map["security_groups"][self._sg_key(project_id, cfg.name)] = sg.id
            logger.info(f"Created security group: {cfg.name} ({sg.id})")
            return sg, True
        except Exception as e:
            result.errors.append(f"Failed to create security group '{cfg.name}': {e}")
            return None, False

    @staticmethod
    def _rule_signature(rule: Any) -> tuple:
        return (
            rule.direction,
            rule.ethertype,
            rule.protocol or None,
            rule.port_range_min,
            rule.port_range_max,
            rule.remote_ip_prefix or None,
            rule.remote_group_id or None,
        )

    def _create_security_group_rules(
        self, cfg: SecurityGroupConfig, sg: Any, result: PresetResult
    ) -> None:
        """Create a new group's rules.

        Neutron gives a new group default egress rules. A declared rule that
        repeats one is not added twice; with an ``id`` it takes that rule over,
        so a mirrored group keeps its rule IDs too.
        """
        for rule_cfg in cfg.rules:
            label = f"Security group '{cfg.name}' rule {rule_cfg.id or rule_cfg.direction}"
            remote_group_id = None
            if rule_cfg.remote_group:
                remote_group_id = self._resolve_security_group_id(
                    rule_cfg.remote_group, sg.project_id
                )
                if not remote_group_id:
                    result.errors.append(
                        f"{label}: remote group '{rule_cfg.remote_group}' not found"
                    )
                    continue
            wanted = (
                rule_cfg.direction,
                rule_cfg.ethertype,
                rule_cfg.protocol or None,
                rule_cfg.port_range_min,
                rule_cfg.port_range_max,
                rule_cfg.remote_ip_prefix or None,
                remote_group_id,
            )
            same = [
                r
                for r in self.db.list_security_group_rules(security_group_id=sg.id)
                if self._rule_signature(r) == wanted
            ]
            if same and (rule_cfg.id is None or same[0].id == rule_cfg.id):
                continue
            try:
                for old in same:
                    self.db.delete_security_group_rule(old.id)
                rule = self.db.create_security_group_rule(
                    security_group_id=sg.id,
                    project_id=sg.project_id,
                    direction=rule_cfg.direction,
                    protocol=rule_cfg.protocol,
                    port_range_min=rule_cfg.port_range_min,
                    port_range_max=rule_cfg.port_range_max,
                    remote_ip_prefix=rule_cfg.remote_ip_prefix,
                    remote_group_id=remote_group_id,
                    ethertype=rule_cfg.ethertype,
                    description=rule_cfg.description,
                    security_group_rule_id=rule_cfg.id,
                )
                if rule is None:
                    result.errors.append(f"{label}: refused")
            except Exception as e:
                result.errors.append(f"{label}: {e}")

    def _create_rbac_policy(self, cfg: Any, result: PresetResult) -> Any | None:
        """Share a network or a security group with one project or all of them."""
        label = f"RBAC policy {cfg.id or cfg.object}"
        if cfg.id and self.db.get_rbac_policy(cfg.id) is not None:
            return self.db.get_rbac_policy(cfg.id)

        owner_id = self._resolve_project_id(cfg.project) if cfg.project else None
        obj: Any = None
        if cfg.object_type == "network":
            object_id = self._resolve_network_id(cfg.object)
            obj = self.db.get_network(object_id) if object_id else None
        elif cfg.object_type == "security_group":
            obj = self.db.get_security_group(cfg.object)
            if obj is None and owner_id:
                sg_id = self._resolve_security_group_id(cfg.object, owner_id)
                obj = self.db.get_security_group(sg_id) if sg_id else None
        else:
            result.errors.append(
                f"{label}: object_type must be network or security_group, not {cfg.object_type}"
            )
            return None
        if obj is None:
            result.errors.append(f"{label}: {cfg.object_type} '{cfg.object}' not found")
            return None
        if cfg.action not in ("access_as_shared", "access_as_external"):
            result.errors.append(f"{label}: unknown action '{cfg.action}'")
            return None
        if cfg.action == "access_as_external" and cfg.object_type != "network":
            result.errors.append(f"{label}: access_as_external applies to networks only")
            return None

        target = cfg.target_project
        if target != "*":
            by_name = self._resource_map["projects"].get(target)
            project = self.db.get_project(target) or (
                self.db.get_project(by_name) if by_name else self.db.get_project_by_name(target)
            )
            if project is None:
                result.errors.append(f"{label}: target project '{target}' not found")
                return None
            target = project.id

        # Neutron keys a policy on (object, target, action); reloading finds it.
        for existing in self.db.list_rbac_policies(object_type=cfg.object_type):
            if (
                existing.object_id == obj.id
                and existing.target_project == target
                and existing.action == cfg.action
            ):
                if self._id_conflict(label, cfg.object, existing.id, cfg.id, result):
                    return None
                return existing
        try:
            policy = self.db.create_rbac_policy(
                object_type=cfg.object_type,
                object_id=obj.id,
                target_project=target,
                project_id=owner_id or obj.project_id,
                action=cfg.action,
                rbac_policy_id=cfg.id,
            )
            logger.info(f"Created RBAC policy: {cfg.action} {cfg.object} -> {target}")
            return policy
        except Exception as e:
            result.errors.append(f"Failed to create {label}: {e}")
            return None

    def _create_router(self, cfg: RouterConfig, result: PresetResult) -> Any | None:
        """Create a router and attach interfaces."""
        if cfg.name in self._resource_map["routers"]:
            router_id = self._resource_map["routers"][cfg.name]
            if self._id_conflict("Router", cfg.name, router_id, cfg.id, result):
                return None
            logger.debug(f"Router '{cfg.name}' already exists, skipping")
            return self.db.get_router(router_id)

        project_id = self._resolve_project_id(cfg.project)

        try:
            external_gateway_info = None
            if cfg.external_network:
                ext_network_id = self._resolve_network_id(cfg.external_network)
                if not ext_network_id:
                    result.errors.append(
                        f"Router '{cfg.name}': external network '{cfg.external_network}' not found"
                    )
                    return None
                external_gateway_info = {"network_id": ext_network_id}

            router = self.db.create_router(
                name=cfg.name,
                project_id=project_id,
                description=cfg.description,
                external_gateway_info=external_gateway_info,
                router_id=cfg.id,
            )
            self._resource_map["routers"][cfg.name] = router.id
            logger.info(f"Created router: {cfg.name} ({router.id})")

            # Attach interfaces
            for interface_cfg in cfg.interfaces:
                ref = interface_cfg.port or interface_cfg.subnet or ""
                subnet_id = (
                    self._resolve_subnet_id(interface_cfg.subnet) if interface_cfg.subnet else None
                )
                port_id = self._resolve_port_id(interface_cfg.port) if interface_cfg.port else None
                if not subnet_id and not port_id:
                    result.errors.append(f"Router '{cfg.name}': interface '{ref}' not found")
                    continue
                attached = self.db.add_router_interface(
                    router_id=router.id,
                    project_id=project_id,
                    subnet_id=None if port_id else subnet_id,
                    port_id=port_id,
                )
                if attached is None:
                    result.errors.append(f"Router '{cfg.name}': interface '{ref}' refused")
                    continue
                logger.debug(f"Added interface to router '{cfg.name}': {ref}")

            if cfg.routes:
                self.db.update_router(router.id, routes=cfg.routes)

            return router
        except Exception as e:
            result.errors.append(f"Failed to create router '{cfg.name}': {e}")
            return None

    def _create_floating_ip(self, cfg: FloatingIPConfig, result: PresetResult) -> Any | None:
        """Create a floating IP, and associate it with a port or a server's first port."""
        label = cfg.id or cfg.address or cfg.floating_network
        if cfg.id and self.db.get_floating_ip(cfg.id) is not None:
            logger.debug(f"Floating IP {label} already exists, skipping")
            return self.db.get_floating_ip(cfg.id)

        project_id = self._resolve_project_id(cfg.project)
        network_id = self._resolve_network_id(cfg.floating_network)

        if not network_id:
            result.errors.append(f"Floating IP: network '{cfg.floating_network}' not found")
            return None

        if cfg.address:
            taken = [
                f
                for f in self.db.list_floating_ips(floating_network_id=network_id)
                if f.floating_ip_address == cfg.address
            ]
            if taken:
                if cfg.id is None or taken[0].id == cfg.id:
                    logger.debug(f"Floating IP {cfg.address} already exists, skipping")
                    return taken[0]
                result.errors.append(
                    f"Floating IP {label}: address {cfg.address} is held by {taken[0].id}"
                )
                return None
            network = self.db.get_network(network_id)
            cidrs = (
                [
                    subnet.cidr
                    for subnet in (self.db.get_subnet(sid) for sid in network.subnets)
                    if subnet is not None
                ]
                if network
                else []
            )
            if not any(
                ipaddress.ip_address(cfg.address) in ipaddress.ip_network(cidr) for cidr in cidrs
            ):
                result.errors.append(
                    f"Floating IP {label}: address {cfg.address} is in no subnet of "
                    f"'{cfg.floating_network}'"
                )
                return None

        port_id = None
        if cfg.port:
            port_id = self._resolve_port_id(cfg.port)
            if not port_id:
                result.errors.append(f"Floating IP {label}: port '{cfg.port}' not found")
                return None
        elif cfg.server:
            server_id = self._resolve_server_id(cfg.server)
            ports = self.db.list_ports(device_id=server_id) if server_id else []
            if not ports:
                result.errors.append(f"Floating IP {label}: server '{cfg.server}' has no port")
                return None
            port_id = ports[0].id

        try:
            fip = self.db.create_floating_ip(
                floating_network_id=network_id,
                project_id=project_id,
                floating_ip_address=cfg.address,
                floatingip_id=cfg.id,
            )
            if not fip:
                result.errors.append(
                    f"Failed to create floating IP {label}: creation returned None"
                )
                return None

            logger.info(f"Created floating IP: {fip.floating_ip_address} ({fip.id})")

            if port_id:
                self.db.update_floating_ip(fip.id, project_id=project_id, port_id=port_id)

            return fip
        except Exception as e:
            result.errors.append(f"Failed to create floating IP {label}: {e}")
            return None

    def _apply_nova(self, config: NovaConfig, result: PresetResult) -> None:
        """Apply Nova resources."""
        count = 0

        # Create keypairs
        for kp_cfg in config.keypairs:
            if self._create_keypair(kp_cfg, result):
                count += 1

        # Flavors before the servers that use them
        for flavor_cfg in config.flavors:
            if self._create_flavor(flavor_cfg, result):
                count += 1

        # Create servers
        for server_cfg in config.servers:
            server = self._create_server(server_cfg, result)
            if server:
                count += 1

        result.resources_created["nova"] = count

    def _create_flavor(self, cfg: Any, result: PresetResult) -> Any | None:
        """Create a flavor, replacing an unused one of the same name.

        The emulator starts with the standard ``m1.*`` flavors under IDs 1-5.
        A preset mirroring a cloud gives those names other IDs and sizes, and
        two flavors sharing a name would make every lookup by name ambiguous.
        """
        by_id = self.db.get_flavor(cfg.id) if cfg.id else None
        if by_id is not None and by_id.name == cfg.name:
            logger.debug(f"Flavor '{cfg.name}' ({cfg.id}) already exists, skipping")
            return by_id
        same_name = [f for f in self.db.list_flavors() if f.name == cfg.name]
        if cfg.id is None and same_name:
            logger.debug(f"Flavor '{cfg.name}' already exists, skipping")
            return same_name[0]

        # Whatever holds the name, or the ID under another name (mirrored clouds
        # often number their flavors 1, 2, ... like the defaults), gives way,
        # unless a server uses it.
        in_the_way = same_name + ([by_id] if by_id is not None else [])
        used = {server.flavor_id for server in self.db.list_servers()}
        for existing in in_the_way:
            if existing.id in used:
                result.errors.append(
                    f"Flavor '{cfg.name}' ({cfg.id}): flavor '{existing.name}' "
                    f"({existing.id}) is in the way and a server uses it"
                )
                return None
        for existing in in_the_way:
            self.db.delete_flavor(existing.id)
        try:
            flavor = self.db.create_flavor(
                name=cfg.name,
                vcpus=cfg.vcpus,
                ram=cfg.ram,
                disk=cfg.disk,
                flavor_id=cfg.id,
                ephemeral=cfg.ephemeral,
                swap=cfg.swap,
                is_public=cfg.is_public,
            )
            logger.info(f"Created flavor: {cfg.name} ({flavor.id})")
            return flavor
        except Exception as e:
            result.errors.append(f"Failed to create flavor '{cfg.name}': {e}")
            return None

    def _create_keypair(self, cfg: Any, result: PresetResult) -> Any | None:
        """Create a keypair."""
        user_id = self._resolve_user_id(cfg.user)

        try:
            keypair = self.db.create_keypair(
                name=cfg.name,
                user_id=user_id,
                public_key=cfg.public_key,
            )
            logger.info(f"Created keypair: {cfg.name}")
            return keypair
        except Exception as e:
            result.errors.append(f"Failed to create keypair '{cfg.name}': {e}")
            return None

    def _create_server(self, cfg: ServerConfig, result: PresetResult) -> Any | None:
        """Create a server."""
        if cfg.name in self._resource_map["servers"]:
            server_id = self._resource_map["servers"][cfg.name]
            if self._id_conflict("Server", cfg.name, server_id, cfg.id, result):
                return None
            logger.debug(f"Server '{cfg.name}' already exists, skipping")
            return self.db.get_server(server_id)

        project_id = self._resolve_project_id(cfg.project)

        # Resolve flavor
        flavor_id = self._resolve_flavor_id(cfg.flavor)
        if not flavor_id:
            result.errors.append(f"Server '{cfg.name}': flavor '{cfg.flavor}' not found")
            return None

        # Resolve image. A server booted from a volume has none: Nova reports
        # its image as "".
        image_id = ""
        if cfg.image:
            resolved_image = self._resolve_image_id(cfg.image)
            if not resolved_image:
                result.errors.append(f"Server '{cfg.name}': image '{cfg.image}' not found")
                return None
            image_id = resolved_image
        elif not cfg.boot_volume:
            result.errors.append(f"Server '{cfg.name}': needs an image or a boot_volume")
            return None

        # Build networks list
        networks = []
        if cfg.network:
            network_id = self._resolve_network_id(cfg.network)
            if network_id:
                networks.append({"uuid": network_id})
        for net_name in cfg.networks:
            network_id = self._resolve_network_id(net_name)
            if network_id:
                networks.append({"uuid": network_id})
        port_sg_ids: list[str] = []
        for port_ref in cfg.ports:
            port_id = self._resolve_port_id(port_ref)
            if not port_id:
                result.errors.append(f"Server '{cfg.name}': port '{port_ref}' not found")
                return None
            networks.append({"port": port_id})
            port = self.db.get_port(port_id)
            for port_sg_id in port.security_groups if port else []:
                if port_sg_id not in port_sg_ids:
                    port_sg_ids.append(port_sg_id)

        # Build security groups list. A server on declared ports and no groups
        # of its own reports its ports' groups, as Nova does.
        security_groups = []
        for sg_name in cfg.security_groups:
            sg_id = self._resolve_security_group_id(sg_name, project_id)
            if sg_id:
                security_groups.append({"name": sg_name})
        # Only for a server on declared ports alone: groups the server holds
        # also go onto the ports Nova creates for its networks.
        if not security_groups and not cfg.network and not cfg.networks:
            for port_sg_id in port_sg_ids:
                sg = self.db.get_security_group(port_sg_id)
                if sg is not None:
                    security_groups.append({"name": sg.name})
        if not security_groups:
            security_groups = [{"name": "default"}]

        try:
            server = self.db.create_server(
                name=cfg.name,
                flavor_id=flavor_id,
                image_id=image_id,
                tenant_id=project_id,
                key_name=cfg.key_name,
                metadata=cfg.metadata,
                security_groups=security_groups,
                availability_zone=cfg.availability_zone or "nova",
                networks=networks if networks else None,
                server_id=cfg.id,
            )
            self._resource_map["servers"][cfg.name] = server.id
            if cfg.boot_volume:
                self._boot_volumes.append((server.id, cfg.name, cfg.boot_volume))
            logger.info(f"Created server: {cfg.name} ({server.id})")
            return server
        except Exception as e:
            result.errors.append(f"Failed to create server '{cfg.name}': {e}")
            return None

    def _apply_cinder(self, config: CinderConfig, result: PresetResult) -> None:
        """Apply Cinder resources."""
        count = 0

        # Volume types come first: per-volume-type quota keys are validated
        # against them, and volumes may reference them by name.
        for vtype_cfg in config.volume_types:
            existing_type = self.db.get_volume_type_by_name(vtype_cfg.name)
            if existing_type is not None:
                # Like flavors: the emulator's own types (``ssd`` among them)
                # give way to the preset's when no volume uses them yet.
                # Volumes record their type by name or, when created by ID, by ID.
                in_use = any(
                    v.volume_type in (existing_type.name, existing_type.id)
                    for v in self.db.list_volumes()
                )
                if vtype_cfg.id is None or vtype_cfg.id == existing_type.id or in_use:
                    self._id_conflict(
                        "Volume type", vtype_cfg.name, existing_type.id, vtype_cfg.id, result
                    )
                    continue
            try:
                vtype = self.db.create_volume_type(
                    name=vtype_cfg.name,
                    description=vtype_cfg.description,
                    is_public=vtype_cfg.is_public,
                    extra_specs=vtype_cfg.extra_specs,
                    volume_type_id=vtype_cfg.id,
                )
            except Exception as e:
                result.errors.append(f"Failed to create volume type '{vtype_cfg.name}': {e}")
                continue
            # The old type goes only once the new one exists, so a failed
            # create leaves the cloud as it was.
            if existing_type is not None:
                self.db.delete_volume_type(existing_type.id)
            self._resource_map["volume_types"][vtype_cfg.name] = vtype.id
            count += 1

        # Create volumes
        for volume_cfg in config.volumes:
            volume = self._create_volume(volume_cfg, result)
            if volume:
                count += 1

        # Servers that boot from a volume get it as /dev/vda
        for server_id, server_name, volume_ref in self._boot_volumes:
            self._attach_boot_volume(server_id, server_name, volume_ref, result)

        # Create snapshots
        for snapshot_cfg in config.snapshots:
            if self._create_snapshot(snapshot_cfg, result):
                count += 1

        result.resources_created["cinder"] = count

    def _create_volume(self, cfg: VolumeConfig, result: PresetResult) -> Any | None:
        """Create a volume."""
        if cfg.name in self._resource_map["volumes"]:
            volume_id = self._resource_map["volumes"][cfg.name]
            if self._id_conflict("Volume", cfg.name, volume_id, cfg.id, result):
                return None
            logger.debug(f"Volume '{cfg.name}' already exists, skipping")
            return self.db.get_volume(volume_id)

        project_id = self._resolve_project_id(cfg.project)
        user_id = self.db._default_user_id

        image_id = None
        if cfg.image:
            image_id = self._resolve_image_id(cfg.image)
            if not image_id:
                result.errors.append(f"Volume '{cfg.name}': image '{cfg.image}' not found")
                return None

        try:
            volume = self.db.create_volume(
                name=cfg.name,
                size=cfg.size,
                project_id=project_id,
                user_id=user_id,
                description=cfg.description,
                volume_type=cfg.volume_type,
                image_id=image_id,
                volume_id=cfg.id,
            )
            self._resource_map["volumes"][cfg.name] = volume.id
            logger.info(f"Created volume: {cfg.name} ({volume.id})")
            if cfg.bootable and not volume.bootable:
                self.db.set_volume_bootable(volume.id, True)

            # Attach to server if specified
            if cfg.attach_to:
                server_id = self._resolve_server_id(cfg.attach_to)
                if not server_id:
                    result.errors.append(f"Volume '{cfg.name}': server '{cfg.attach_to}' not found")
                if server_id:
                    self._attach(volume.id, server_id, project_id, cfg.device or "/dev/vdb")
                    logger.debug(f"Attached volume '{cfg.name}' to server '{cfg.attach_to}'")

            return volume
        except Exception as e:
            result.errors.append(f"Failed to create volume '{cfg.name}': {e}")
            return None

    def _attach(self, volume_id: str, server_id: str, project_id: str, device: str) -> None:
        """Attach a volume as the attach API does: on both the Nova and the Cinder side.

        Cinder goes first and refuses a volume already in use, so a failure
        leaves no one-sided attachment behind.
        """
        if not self.db.attach_volume(
            volume_id=volume_id, server_id=server_id, project_id=project_id, device=device
        ):
            raise ValueError(f"volume {volume_id} cannot be attached (already in use?)")
        self.db.attach_volume_to_server(server_id=server_id, volume_id=volume_id, device=device)

    def _attach_boot_volume(
        self, server_id: str, server_name: str, volume_ref: str, result: PresetResult
    ) -> None:
        """Attach a server's boot volume as /dev/vda and mark it bootable."""
        volume_id = self._resolve_volume_id(volume_ref)
        volume = self.db.get_volume(volume_id) if volume_id else None
        if volume is None:
            result.errors.append(f"Server '{server_name}': boot volume '{volume_ref}' not found")
            return
        if not any(a.server_id == server_id for a in volume.attachments):
            try:
                self._attach(volume.id, server_id, volume.project_id, "/dev/vda")
            except Exception as e:
                result.errors.append(
                    f"Server '{server_name}': failed to attach boot volume '{volume_ref}': {e}"
                )
                return
        if not volume.bootable:
            self.db.set_volume_bootable(volume.id, True)

    def _create_snapshot(self, cfg: Any, result: PresetResult) -> Any | None:
        """Create a volume snapshot."""
        project_id = self._resolve_project_id(cfg.project)
        volume_id = self._resolve_volume_id(cfg.volume)

        if not volume_id:
            result.errors.append(f"Snapshot '{cfg.name}': volume '{cfg.volume}' not found")
            return None

        try:
            snapshot = self.db.create_snapshot(
                volume_id=volume_id,
                name=cfg.name,
                project_id=project_id,
                user_id=self.db._default_user_id,
                description=cfg.description,
            )
            if not snapshot:
                result.errors.append(
                    f"Failed to create snapshot '{cfg.name}': creation returned None"
                )
                return None
            logger.info(f"Created snapshot: {cfg.name} ({snapshot.id})")
            return snapshot
        except Exception as e:
            result.errors.append(f"Failed to create snapshot '{cfg.name}': {e}")
            return None

    def _apply_swift(self, config: Any, result: PresetResult) -> None:
        """Apply Swift accounts, their quotas, and containers."""
        count = 0

        for account_cfg in config.accounts:
            project_id = self._resource_map["projects"].get(account_cfg.project)
            if project_id is None:
                result.errors.append(
                    f"Swift account references unknown project '{account_cfg.project}'"
                )
                continue
            sysmeta = {}
            if account_cfg.quota_bytes is not None:
                sysmeta["quota-bytes"] = str(account_cfg.quota_bytes)
            if account_cfg.quota_count is not None:
                sysmeta["quota-count"] = str(account_cfg.quota_count)
            self.db.update_swift_account(
                f"AUTH_{project_id}", metadata=account_cfg.metadata, sysmeta=sysmeta
            )
            count += 1

        for container_cfg in config.containers:
            project_id = self._resource_map["projects"].get(container_cfg.project or "")
            if project_id is None:
                result.errors.append(
                    f"Swift container references unknown project '{container_cfg.project}'"
                )
                continue
            self.db.create_swift_container(f"AUTH_{project_id}", container_cfg.name)
            count += 1

        result.resources_created["swift"] = count

    def _apply_federation(self, config: Any, result: PresetResult) -> None:
        """Apply federation wiring and seed the embedded OpenID Provider."""
        count = 0

        for idp_cfg in config.identity_providers:
            domain = self.db.get_domain_by_name(idp_cfg.domain)
            self.db.create_identity_provider(
                idp_id=idp_cfg.id,
                description=idp_cfg.description,
                enabled=idp_cfg.enabled,
                remote_ids=idp_cfg.remote_ids,
                domain_id=domain.id if domain else idp_cfg.domain,
            )
            count += 1

        for mapping_cfg in config.mappings:
            self.db.create_federation_mapping(mapping_id=mapping_cfg.id, rules=mapping_cfg.rules)
            count += 1

        for protocol_cfg in config.protocols:
            self.db.create_federation_protocol(
                protocol_cfg.identity_provider, protocol_cfg.id, protocol_cfg.mapping
            )
            count += 1

        for client_cfg in config.oidc_clients:
            self.db.create_oidc_client(
                client_id=client_cfg.client_id,
                client_secret=client_cfg.client_secret,
                redirect_uris=client_cfg.redirect_uris,
            )
            count += 1

        for user_cfg in config.oidc_users:
            self.db.create_oidc_user(
                username=user_cfg.username,
                password=user_cfg.password,
                email=user_cfg.email,
                name=user_cfg.name,
                groups=user_cfg.groups,
                claims=user_cfg.claims,
            )
            count += 1

        result.resources_created["federation"] = count

    def _apply_octavia(self, config: OctaviaConfig, result: PresetResult) -> None:
        """Apply Octavia resources."""
        count = 0

        for lb_cfg in config.load_balancers:
            lb, resource_count = self._create_load_balancer(lb_cfg, result)
            if lb:
                count += resource_count

        result.resources_created["octavia"] = count

    def _create_load_balancer(
        self, cfg: LoadBalancerConfig, result: PresetResult
    ) -> tuple[Any | None, int]:
        """Create a load balancer with listeners and pools."""
        if cfg.name in self._resource_map["load_balancers"]:
            logger.debug(f"Load balancer '{cfg.name}' already exists, skipping")
            lb_id = self._resource_map["load_balancers"][cfg.name]
            return self.db.get_load_balancer(lb_id), 0

        project_id = self._resolve_project_id(cfg.project)
        subnet_id = self._resolve_subnet_id(cfg.vip_subnet)

        if not subnet_id:
            result.errors.append(f"Load balancer '{cfg.name}': subnet '{cfg.vip_subnet}' not found")
            return None, 0

        try:
            lb = self.db.create_load_balancer(
                name=cfg.name,
                project_id=project_id,
                vip_subnet_id=subnet_id,
                vip_address=cfg.vip_address,
            )
            self._resource_map["load_balancers"][cfg.name] = lb.id
            logger.info(f"Created load balancer: {cfg.name} ({lb.id})")

            resource_count = 1

            # Create listeners
            for listener_cfg in cfg.listeners:
                listener, listener_count = self._create_listener(
                    listener_cfg, lb.id, project_id, result
                )
                if listener:
                    resource_count += listener_count

            return lb, resource_count
        except Exception as e:
            result.errors.append(f"Failed to create load balancer '{cfg.name}': {e}")
            return None, 0

    def _create_listener(
        self,
        cfg: ListenerConfig,
        lb_id: str,
        project_id: str,
        result: PresetResult,
    ) -> tuple[Any | None, int]:
        """Create a listener with optional pool."""
        try:
            listener = self.db.create_listener(
                name=cfg.name,
                loadbalancer_id=lb_id,
                protocol=cfg.protocol,
                protocol_port=cfg.port,
                project_id=project_id,
            )
            if not listener:
                return None, 0

            self._resource_map["listeners"][cfg.name] = listener.id
            logger.info(f"Created listener: {cfg.name} ({listener.id})")

            resource_count = 1

            # Create pool if specified
            if cfg.pool:
                pool, pool_count = self._create_pool(
                    cfg.pool, lb_id, listener.id, project_id, result
                )
                if pool:
                    resource_count += pool_count
                    # Update listener with pool
                    self.db.update_listener(
                        listener.id, project_id=project_id, default_pool_id=pool.id
                    )

            return listener, resource_count
        except Exception as e:
            result.errors.append(f"Failed to create listener '{cfg.name}': {e}")
            return None, 0

    def _create_pool(
        self,
        cfg: PoolConfig,
        lb_id: str,
        listener_id: str,
        project_id: str,
        result: PresetResult,
    ) -> tuple[Any | None, int]:
        """Create a pool with members."""
        try:
            pool = self.db.create_pool(
                name=cfg.name,
                protocol=cfg.protocol,
                lb_algorithm=cfg.lb_algorithm,
                project_id=project_id,
                loadbalancer_id=lb_id,
                listener_id=listener_id,
            )
            if not pool:
                return None, 0

            self._resource_map["pools"][cfg.name] = pool.id
            logger.info(f"Created pool: {cfg.name} ({pool.id})")

            resource_count = 1

            # Create members
            for member_cfg in cfg.members:
                address = member_cfg.address
                if not address and member_cfg.server:
                    # Get server IP
                    server_id = self._resolve_server_id(member_cfg.server)
                    if server_id:
                        server = self.db.get_server(server_id)
                        if server and server.addresses:
                            for addrs in server.addresses.values():
                                if addrs:
                                    address = addrs[0].get("addr")
                                    break

                if address:
                    member = self.db.create_pool_member(
                        pool_id=pool.id,
                        address=address,
                        protocol_port=member_cfg.port,
                        project_id=project_id,
                        weight=member_cfg.weight,
                    )
                    if member:
                        resource_count += 1
                        logger.debug(f"Created pool member: {address}:{member_cfg.port}")

            return pool, resource_count
        except Exception as e:
            result.errors.append(f"Failed to create pool '{cfg.name}': {e}")
            return None, 0
