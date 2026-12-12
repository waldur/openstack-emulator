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
        # openstacksdk asks for the newest microversion; from 2.47 Nova embeds
        # the flavor by name and size rather than by ID.
        assert server.flavor["original_name"] == "m1.small"
        assert server.flavor["vcpus"] == 1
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


class TestReviewFixes:
    def test_flavor_id_held_by_a_default_gives_way(self, restore_flavors):
        # Mirrored clouds often number their flavors like the defaults do.
        config = mirrored_cloud()
        config["nova"]["flavors"] = [{"name": "m1.small", "id": "1", "vcpus": 2, "ram": 4096}]

        result = PresetLoader(db).load_preset_from_dict(config)

        assert result.errors == []
        assert db.get_flavor("1").name == "m1.small"
        assert db.get_flavor("1").vcpus == 2
        assert [f.name for f in db.list_flavors()].count("m1.small") == 1
        assert db.get_server("instance-web-001").flavor_id == "1"

    def test_volume_in_use_is_not_attached_one_sided(self, restore_flavors):
        config = mirrored_cloud()
        config["cinder"]["volumes"][1]["attach_to"] = "web-01"
        config["nova"]["servers"].append(
            {
                "name": "web-02",
                "project": "web-production",
                "image": "Ubuntu 22.04",
                "boot_volume": "web-01-data",  # already the data disk of web-01
            }
        )

        result = PresetLoader(db).load_preset_from_dict(config)

        assert any("web-02" in e and "web-01-data" in e for e in result.errors)
        web_02 = db.list_servers(name="web-02")[0]
        assert db.list_server_volume_attachments(web_02.id) == []

    def test_volumes_attached_reports_delete_on_termination(
        self, openstack_connection: Connection, mirrored
    ):
        for attachment in db.list_server_volume_attachments("instance-web-001"):
            attachment.delete_on_termination = attachment.volume_id == "vol-web-sys-001"

        server = openstack_connection.compute.get_server("instance-web-001")

        flags = {v["id"]: v["delete_on_termination"] for v in server.attached_volumes}
        assert flags == {"vol-web-sys-001": True, "vol-web-data-001": False}

    def test_floating_ip_address_held_by_another_is_refused(self, mirrored):
        config = mirrored_cloud()
        config["neutron"]["floating_ips"].append(
            {"id": "fip-002", "floating_network": "public", "address": "198.51.100.21"}
        )

        result = PresetLoader(db).load_preset_from_dict(config)

        assert any("fip-002" in e and "198.51.100.21" in e for e in result.errors)
        assert db.get_floating_ip("fip-002") is None

    def test_floating_ip_address_outside_the_network_is_refused(self, restore_flavors):
        config = mirrored_cloud()
        config["neutron"]["floating_ips"][0]["address"] = "10.9.9.9"

        result = PresetLoader(db).load_preset_from_dict(config)

        assert any("10.9.9.9" in e and "no subnet" in e for e in result.errors)

    def test_floating_ip_without_id_is_not_duplicated_on_reload(self, restore_flavors):
        config = mirrored_cloud()
        del config["neutron"]["floating_ips"][0]["id"]
        PresetLoader(db).load_preset_from_dict(config)

        result = PresetLoader(db).load_preset_from_dict(config)

        assert result.errors == []
        held = [f for f in db.list_floating_ips() if f.floating_ip_address == "198.51.100.21"]
        assert len(held) == 1

    def test_project_name_taken_under_another_id(self, restore_flavors):
        config = mirrored_cloud()
        config["keystone"]["projects"][0]["name"] = "admin"

        result = PresetLoader(db).load_preset_from_dict(config)

        assert any("'admin'" in e and "tenant-web-001" in e for e in result.errors)

    def test_quotas_apply_on_reload(self, mirrored):
        config = mirrored_cloud()
        config["keystone"]["projects"][0]["quotas"]["instances"] = 50

        result = PresetLoader(db).load_preset_from_dict(config)

        assert result.errors == []
        assert db.get_nova_quota("tenant-web-001").instances == 50

    def test_ports_without_id_are_not_recreated_on_reload(self, restore_flavors):
        config = mirrored_cloud()
        del config["neutron"]["ports"][0]["id"]
        config["nova"]["servers"][0]["ports"] = ["web-01-port"]
        PresetLoader(db).load_preset_from_dict(config)
        ports = len(db.list_ports())

        result = PresetLoader(db).load_preset_from_dict(config)

        assert result.errors == []
        assert len(db.list_ports()) == ports

    def test_port_groups_stay_off_ports_nova_creates(self, restore_flavors):
        config = mirrored_cloud()
        config["nova"]["servers"][0]["networks"] = ["web-net"]

        result = PresetLoader(db).load_preset_from_dict(config)

        assert result.errors == []
        nova_ports = [
            p for p in db.list_ports(device_id="instance-web-001") if p.id != "port-web-001"
        ]
        assert nova_ports
        assert "sg-web-http" not in nova_ports[0].security_groups

    def test_more_quota_keys_and_per_volume_type_keys(self, restore_flavors):
        config = mirrored_cloud()
        config["keystone"]["projects"][0]["quotas"].update(
            {"per_volume_gigabytes": 50, "gigabytes_ssd": 80, "subnetpool": 3}
        )

        result = PresetLoader(db).load_preset_from_dict(config)

        assert result.errors == []
        limits = db.get_cinder_quota_limits("tenant-web-001")
        assert limits["per_volume_gigabytes"] == 50
        assert limits["gigabytes_ssd"] == 80
        assert db.get_neutron_quota("tenant-web-001").subnetpool == 3

    def test_nova_flavor_api_refuses_a_taken_id(self, openstack_connection: Connection):
        import openstack.exceptions

        with pytest.raises(openstack.exceptions.ConflictException):
            openstack_connection.compute.create_flavor(name="dup", ram=512, vcpus=1, disk=1, id="1")


class TestReset:
    def test_reset_returns_to_a_fresh_cloud(self, mirrored):
        db.port_offset = 1000
        try:
            db.reset()

            assert db.get_server("instance-web-001") is None
            assert db.get_project("tenant-web-001") is None
            assert db.get_port("port-web-001") is None
            assert db.get_project_by_name("admin") is not None
            assert {f.id for f in db.list_flavors()} >= {"1", "2", "3", "4", "5"}
            assert db.get_flavor("flavor-small-001") is None
            assert db.port_offset == 1000
        finally:
            db.port_offset = 0

    def test_reset_with_persistence_saves_the_empty_state(self, tmp_path: Path, restore_flavors):
        path = tmp_path / "state.json"
        source = Database(persist_path=str(path))
        PresetLoader(source).load_preset_from_dict(mirrored_cloud())
        source.save()

        source.reset()

        assert Database(persist_path=str(path)).get_server("instance-web-001") is None


class TestInlineLoadEndpoint:
    URL = "/api/resource-presets/load/inline"

    @pytest.fixture
    def client(self):
        from fastapi.testclient import TestClient

        from emulator.api.unified_app import create_all_service_apps

        return TestClient(create_all_service_apps()["status"])

    @pytest.fixture
    def admin_token(self):
        return db.create_token().id

    def test_loads_into_a_reset_cloud(self, client, admin_token, restore_flavors):
        db.create_project(name="leftover")

        response = client.post(
            self.URL,
            json={"config": mirrored_cloud(), "reset": True},
            headers={"X-Auth-Token": admin_token},
        )

        assert response.status_code == 200, response.text
        assert response.json()["reset"] is True
        assert db.get_server("instance-web-001").name == "web-01"
        assert db.get_project_by_name("leftover") is None

    def test_without_reset_keeps_what_is_there(self, client, admin_token, restore_flavors):
        db.create_project(name="leftover")

        response = client.post(
            self.URL, json={"config": mirrored_cloud()}, headers={"X-Auth-Token": admin_token}
        )

        assert response.status_code == 200, response.text
        assert db.get_project_by_name("leftover") is not None

    def test_errors_are_returned_with_the_rows(self, client, admin_token, restore_flavors):
        config = mirrored_cloud()
        config["nova"]["servers"][0]["ports"] = ["no-such-port"]

        response = client.post(
            self.URL, json={"config": config, "reset": True}, headers={"X-Auth-Token": admin_token}
        )

        assert response.status_code == 400
        # The status app wraps errors the OpenStack way: {"error": {"message": ...}}
        detail = response.json()["error"]["message"]
        assert any("no-such-port" in e for e in detail["errors"])

    def test_needs_a_token(self, client):
        response = client.post(self.URL, json={"config": mirrored_cloud(), "reset": True})

        assert response.status_code == 401

    def test_needs_an_admin_token(self, client):
        from tests.conftest import scoped_token

        token = scoped_token(project_name="tenant-a", user_name="alice")

        response = client.post(
            self.URL,
            json={"config": mirrored_cloud(), "reset": True},
            headers={"X-Auth-Token": token.id},
        )

        assert response.status_code == 403
        assert db.get_project_by_name("tenant-a") is not None

    def test_accepts_the_status_ui_session_cookie(self, client, admin_token, restore_flavors):
        client.cookies.set("auth_token", admin_token)

        response = client.post(self.URL, json={"config": mirrored_cloud(), "reset": True})

        assert response.status_code == 200, response.text
