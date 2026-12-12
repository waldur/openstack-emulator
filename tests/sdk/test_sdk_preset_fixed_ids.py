"""Presets that reproduce a cloud whose object IDs a client already holds.

A client that stores backend IDs (Waldur's demo presets do) can only run
against the emulator if the emulator serves its objects under those IDs: a pull
that cannot find an object by ID treats it as gone. These tests load such a
preset and read it back through openstacksdk, the way a client would.
"""

from pathlib import Path

import pytest
from openstack.connection import Connection

from emulator.core.database import Database, db
from emulator.core.presets.loader import PresetLoader


def mirrored_cloud() -> dict:
    """Two tenants of a small cloud, every object under a fixed, non-UUID ID."""
    return {
        "name": "mirrored",
        "keystone": {
            "projects": [
                {
                    "name": "web-production",
                    "id": "tenant-web-001",
                    "users": [
                        {
                            "name": "web-user",
                            "id": "user-web-001",
                            "password": "demo",
                            "roles": ["member"],
                        }
                    ],
                    "quotas": {
                        "instances": 10,
                        "cores": 8,
                        "ram": 16384,
                        "volumes": 20,
                        "gigabytes": 100,
                        "floatingip": 5,
                        "security_group": 10,
                    },
                },
                {"name": "dev-sandbox", "id": "tenant-dev-001"},
            ]
        },
        "glance": {"images": [{"name": "Ubuntu 22.04", "id": "image-ubuntu-2204"}]},
        "neutron": {
            "networks": [
                {
                    "name": "public",
                    "id": "net-external-001",
                    "external": True,
                    "shared": True,
                    "subnets": [
                        {
                            "name": "public-subnet",
                            "id": "subnet-external-001",
                            "cidr": "198.51.100.0/24",
                            "enable_dhcp": False,
                        }
                    ],
                },
                {
                    "name": "web-net",
                    "id": "net-web-001",
                    "project": "web-production",
                    "subnets": [
                        {"name": "web-subnet", "id": "subnet-web-001", "cidr": "192.168.10.0/24"}
                    ],
                },
            ],
            # Both tenants have a group called "default"; each keeps its own ID.
            "security_groups": [
                {"name": "default", "id": "sg-web-default", "project": "web-production"},
                {
                    "name": "web",
                    "id": "sg-web-http",
                    "project": "web-production",
                    "rules": [{"protocol": "tcp", "port_range_min": 443, "port_range_max": 443}],
                },
                {"name": "default", "id": "sg-dev-default", "project": "dev-sandbox"},
            ],
            "ports": [
                {
                    "name": "web-01-port",
                    "id": "port-web-001",
                    "network": "web-net",
                    "project": "web-production",
                    "mac_address": "fa:16:3e:01:00:0b",
                    "fixed_ips": [{"subnet": "web-subnet", "ip_address": "192.168.10.11"}],
                    "security_groups": ["default", "web"],
                }
            ],
            "floating_ips": [
                {
                    "id": "fip-001",
                    "project": "web-production",
                    "floating_network": "public",
                    "address": "198.51.100.21",
                    "port": "web-01-port",
                }
            ],
        },
        "nova": {
            "flavors": [
                {"name": "m1.small", "id": "flavor-small-001", "vcpus": 1, "ram": 2048, "disk": 20},
                {"name": "m1.custom", "id": "flavor-custom-001", "vcpus": 3, "ram": 6144},
            ],
            "servers": [
                {
                    "name": "web-01",
                    "id": "instance-web-001",
                    "project": "web-production",
                    "flavor": "m1.small",
                    "ports": ["port-web-001"],
                    "boot_volume": "web-01-system",
                }
            ],
        },
        "cinder": {
            "volume_types": [{"name": "ssd", "id": "volume-type-ssd"}],
            "volumes": [
                {
                    "name": "web-01-system",
                    "id": "vol-web-sys-001",
                    "project": "web-production",
                    "size": 20,
                    "volume_type": "ssd",
                    "image": "Ubuntu 22.04",
                },
                {
                    "name": "web-01-data",
                    "id": "vol-web-data-001",
                    "project": "web-production",
                    "size": 50,
                    "attach_to": "instance-web-001",
                    "device": "/dev/vdb",
                },
            ],
        },
    }


@pytest.fixture
def restore_flavors():
    """The preset replaces default flavors, which the shared reset does not undo."""
    yield
    db._flavors.clear()
    db._init_default_flavors()


@pytest.fixture
def mirrored(restore_flavors):
    result = PresetLoader(db).load_preset_from_dict(mirrored_cloud())
    assert result.success, result.errors
    assert result.errors == []
    return result


class TestFixedIds:
    def test_projects_and_users(self, openstack_connection: Connection, mirrored):
        project = openstack_connection.identity.get_project("tenant-web-001")
        user = openstack_connection.identity.get_user("user-web-001")

        assert project.name == "web-production"
        assert user.name == "web-user"

    def test_network_objects(self, openstack_connection: Connection, mirrored):
        net = openstack_connection.network
        assert net.get_network("net-web-001").name == "web-net"
        assert net.get_subnet("subnet-web-001").cidr == "192.168.10.0/24"
        assert net.get_network("net-external-001").is_router_external

        port = net.get_port("port-web-001")
        assert port.fixed_ips == [{"subnet_id": "subnet-web-001", "ip_address": "192.168.10.11"}]
        assert port.mac_address == "fa:16:3e:01:00:0b"
        assert sorted(port.security_group_ids) == ["sg-web-default", "sg-web-http"]

    def test_security_groups_keep_their_tenant(self, openstack_connection: Connection, mirrored):
        net = openstack_connection.network
        assert net.get_security_group("sg-web-default").project_id == "tenant-web-001"
        assert net.get_security_group("sg-dev-default").project_id == "tenant-dev-001"

    def test_server_on_its_port_and_boot_volume(self, openstack_connection: Connection, mirrored):
        server = openstack_connection.compute.get_server("instance-web-001")

        assert server.name == "web-01"
        assert server.flavor.id == "flavor-small-001"
        assert not dict(server.image or {}).get("id")  # Nova sends "" for a volume boot
        assert sorted(sg["name"] for sg in server.security_groups) == ["default", "web"]
        port = openstack_connection.network.get_port("port-web-001")
        assert port.device_id == "instance-web-001"
        attached = {v["id"] for v in server.attached_volumes}
        assert attached == {"vol-web-sys-001", "vol-web-data-001"}

    def test_volumes(self, openstack_connection: Connection, mirrored):
        storage = openstack_connection.block_storage
        system = storage.get_volume("vol-web-sys-001")
        data = storage.get_volume("vol-web-data-001")

        assert system.is_bootable
        assert system.volume_type == "ssd"
        assert system.attachments[0]["device"] == "/dev/vda"
        assert system.attachments[0]["server_id"] == "instance-web-001"
        assert not data.is_bootable
        assert data.attachments[0]["device"] == "/dev/vdb"
        assert storage.get_type("volume-type-ssd").name == "ssd"

    def test_floating_ip_on_its_port(self, openstack_connection: Connection, mirrored):
        fip = openstack_connection.network.get_ip("fip-001")

        assert fip.floating_ip_address == "198.51.100.21"
        assert fip.port_id == "port-web-001"
        assert fip.fixed_ip_address == "192.168.10.11"
        assert fip.floating_network_id == "net-external-001"

    def test_flavors_replace_the_default_of_the_same_name(
        self, openstack_connection: Connection, mirrored
    ):
        flavors = {f.id: f for f in openstack_connection.compute.flavors()}

        assert "flavor-small-001" in flavors
        assert "2" not in flavors  # the default m1.small
        assert [f.name for f in flavors.values()].count("m1.small") == 1
        assert flavors["flavor-custom-001"].vcpus == 3
        assert "1" in flavors  # untouched defaults stay

    def test_images(self, openstack_connection: Connection, mirrored):
        assert openstack_connection.image.get_image("image-ubuntu-2204").name == "Ubuntu 22.04"

    def test_quotas(self, openstack_connection: Connection, mirrored):
        compute = openstack_connection.compute.get_quota_set("tenant-web-001")
        storage = openstack_connection.block_storage.get_quota_set("tenant-web-001")
        network = openstack_connection.network.get_quota("tenant-web-001")

        assert (compute.instances, compute.cores, compute.ram) == (10, 8, 16384)
        assert (storage.volumes, storage.gigabytes) == (20, 100)
        assert (network.floating_ips, network.security_groups) == (5, 10)

    def test_tenant_user_can_sign_in_to_its_tenant(self, emulator_servers, mirrored):
        import openstack

        conn = openstack.connect(
            auth_url=emulator_servers.get_url("keystone") + "/v3",
            username="web-user",
            password="demo",
            project_id="tenant-web-001",
            user_domain_id="default",
            region_name="RegionOne",
            identity_endpoint_override=emulator_servers.get_url("keystone") + "/v3",
            compute_endpoint_override=emulator_servers.get_url("nova") + "/v2.1",
        )
        names = [s.name for s in conn.compute.servers()]
        assert names == ["web-01"]

    def test_reloading_the_same_preset_changes_nothing(self, mirrored):
        servers = len(db.list_servers())
        volumes = len(db.list_volumes())

        result = PresetLoader(db).load_preset_from_dict(mirrored_cloud())

        assert result.errors == []
        assert len(db.list_servers()) == servers
        assert len(db.list_volumes()) == volumes


class TestRejectedPresets:
    def test_duplicate_id_names_the_row(self, restore_flavors):
        config = mirrored_cloud()
        config["neutron"]["networks"].append(
            {"name": "other-net", "id": "net-web-001", "project": "web-production"}
        )

        result = PresetLoader(db).load_preset_from_dict(config)

        assert any("other-net" in e and "net-web-001" in e for e in result.errors)

    def test_name_taken_under_another_id(self, restore_flavors):
        PresetLoader(db).load_preset_from_dict(mirrored_cloud())
        config = mirrored_cloud()
        config["neutron"]["networks"][1]["id"] = "net-web-999"

        result = PresetLoader(db).load_preset_from_dict(config)

        assert any("web-net" in e and "net-web-999" in e for e in result.errors)

    def test_missing_reference_names_the_row(self, restore_flavors):
        config = mirrored_cloud()
        config["nova"]["servers"][0]["ports"] = ["no-such-port"]

        result = PresetLoader(db).load_preset_from_dict(config)

        assert any("web-01" in e and "no-such-port" in e for e in result.errors)

    def test_server_needs_an_image_or_a_boot_volume(self, restore_flavors):
        config = mirrored_cloud()
        del config["nova"]["servers"][0]["boot_volume"]

        result = PresetLoader(db).load_preset_from_dict(config)

        assert any("web-01" in e and "boot_volume" in e for e in result.errors)

    def test_unknown_quota_key(self, restore_flavors):
        config = mirrored_cloud()
        config["keystone"]["projects"][0]["quotas"]["vcpu"] = 8

        result = PresetLoader(db).load_preset_from_dict(config)

        assert any("web-production" in e and "vcpu" in e for e in result.errors)


def test_fixed_ids_survive_persistence(tmp_path: Path, restore_flavors):
    path = tmp_path / "state.json"
    source = Database(persist_path=str(path))
    result = PresetLoader(source).load_preset_from_dict(mirrored_cloud())
    assert result.errors == []
    source.save()

    loaded = Database(persist_path=str(path))

    assert loaded.get_server("instance-web-001").name == "web-01"
    assert loaded.get_port("port-web-001").device_id == "instance-web-001"
    assert loaded.get_volume("vol-web-sys-001").bootable
    assert loaded.get_floating_ip("fip-001").port_id == "port-web-001"
    assert loaded.get_flavor("flavor-small-001").name == "m1.small"
    assert loaded.get_project("tenant-web-001").name == "web-production"


@pytest.mark.parametrize(
    "name", sorted(p.stem for p in PresetLoader.BUILTIN_PRESETS_DIR.glob("*.yaml"))
)
def test_builtin_presets_still_load_cleanly(name, restore_flavors):
    result = PresetLoader(db).load_preset_by_name(name)

    assert result.success
    assert result.errors == []
