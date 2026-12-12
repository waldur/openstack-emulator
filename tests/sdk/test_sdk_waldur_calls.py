"""OpenStack calls Waldur makes, answered the way the real services answer them.

Each case here was found by surveying Waldur's OpenStack plugin against the
emulator: a call the emulator refused, or answered in a shape that made Waldur
store something wrong. Calls go through openstacksdk where it covers them, and
as raw HTTP where the request shape is the point (repeated query filters, the
scheduler hint beside the server body).
"""

import base64
import hashlib
import shutil
import struct
import subprocess

import openstack.exceptions
import pytest
import requests
from openstack.connection import Connection

from emulator.core.database import db

COMPUTE_287 = {"OpenStack-API-Version": "compute 2.87"}


def _key(seed: int) -> str:
    blob = struct.pack(">I", 11) + b"ssh-ed25519" + struct.pack(">I", 32) + bytes([seed] * 32)
    return "ssh-ed25519 " + base64.b64encode(blob).decode()


@pytest.fixture
def http(openstack_connection: Connection, emulator_servers):
    """Raw HTTP to a service, with the admin connection's token."""
    token = openstack_connection.auth_token

    def call(method: str, service: str, path: str, headers=None, **kwargs):
        merged = {"X-Auth-Token": token, **(headers or {})}
        return requests.request(
            method, emulator_servers.get_url(service) + path, headers=merged, timeout=10, **kwargs
        )

    return call


@pytest.fixture
def server(openstack_connection: Connection):
    image = next(openstack_connection.compute.images())
    flavor = openstack_connection.compute.find_flavor("m1.small")
    created = openstack_connection.compute.create_server(
        name="waldur-calls", image_id=image.id, flavor_id=flavor.id
    )
    return openstack_connection.compute.wait_for_server(created, wait=30)


class TestEmbeddedFlavor:
    def test_at_2_87_server_details_embed_the_flavor(self, http, server):
        body = http("GET", "nova", f"/v2.1/servers/{server.id}", COMPUTE_287).json()["server"]

        assert body["flavor"] == {
            "original_name": "m1.small",
            "vcpus": 1,
            "ram": 2048,
            "disk": 20,
            "ephemeral": 0,
            "swap": 0,
            "extra_specs": {},
        }

    def test_without_a_microversion_the_flavor_is_a_reference(self, http, server):
        body = http("GET", "nova", f"/v2.1/servers/{server.id}").json()["server"]

        assert set(body["flavor"]) == {"id", "links"}

    def test_latest_and_the_legacy_header_are_understood(self, http, server):
        latest = http(
            "GET", "nova", f"/v2.1/servers/{server.id}", {"OpenStack-API-Version": "compute latest"}
        ).json()["server"]
        legacy = http(
            "GET", "nova", f"/v2.1/servers/{server.id}", {"X-OpenStack-Nova-API-Version": "2.60"}
        ).json()["server"]

        assert latest["flavor"]["original_name"] == "m1.small"
        assert legacy["flavor"]["original_name"] == "m1.small"

    def test_the_flavor_survives_its_deletion(self, http, openstack_connection, server):
        flavor = openstack_connection.compute.create_flavor(
            name="short-lived", ram=1024, vcpus=3, disk=5
        )
        openstack_connection.compute.resize_server(server, flavor.id)
        openstack_connection.compute.confirm_server_resize(server)
        openstack_connection.compute.delete_flavor(flavor.id)

        body = http("GET", "nova", f"/v2.1/servers/{server.id}", COMPUTE_287).json()["server"]

        assert body["flavor"]["original_name"] == "short-lived"
        assert body["flavor"]["vcpus"] == 3

    def test_server_list_detail_embeds_it_too(self, http, server):
        servers = http("GET", "nova", "/v2.1/servers/detail", COMPUTE_287).json()["servers"]

        assert [s["flavor"]["original_name"] for s in servers] == ["m1.small"]


class TestDescription:
    def test_round_trip(self, http, server):
        http(
            "PUT",
            "nova",
            f"/v2.1/servers/{server.id}",
            COMPUTE_287,
            json={"server": {"description": "billing API"}},
        )
        shown = http("GET", "nova", f"/v2.1/servers/{server.id}", COMPUTE_287).json()["server"]
        cleared = http(
            "PUT",
            "nova",
            f"/v2.1/servers/{server.id}",
            COMPUTE_287,
            json={"server": {"description": None}},
        ).json()["server"]

        assert shown["description"] == "billing API"
        assert cleared["description"] is None

    def test_on_create(self, http, openstack_connection):
        image = next(openstack_connection.compute.images())
        response = http(
            "POST",
            "nova",
            "/v2.1/servers",
            COMPUTE_287,
            json={
                "server": {
                    "name": "described",
                    "imageRef": image.id,
                    "flavorRef": "1",
                    "description": "batch worker",
                }
            },
        )
        server_id = response.json()["server"]["id"]

        shown = http("GET", "nova", f"/v2.1/servers/{server_id}", COMPUTE_287).json()["server"]
        assert shown["description"] == "batch worker"

    def test_refused_before_2_19(self, http, server):
        response = http(
            "PUT", "nova", f"/v2.1/servers/{server.id}", json={"server": {"description": "x"}}
        )

        assert response.status_code == 400


class TestRescue:
    def test_rescue_and_unrescue(self, openstack_connection: Connection, server):
        openstack_connection.compute.rescue_server(server)
        rescued = openstack_connection.compute.get_server(server.id)
        openstack_connection.compute.unrescue_server(server)
        back = openstack_connection.compute.get_server(server.id)

        assert rescued.status == "RESCUE"
        assert back.status == "ACTIVE"

    def test_rescue_answers_with_an_admin_password(self, http, server):
        response = http("POST", "nova", f"/v2.1/servers/{server.id}/action", json={"rescue": None})

        assert response.status_code == 200
        assert response.json()["adminPass"]

    def test_rescuing_twice_is_a_conflict(self, http, server):
        http("POST", "nova", f"/v2.1/servers/{server.id}/action", json={"rescue": {}})

        again = http("POST", "nova", f"/v2.1/servers/{server.id}/action", json={"rescue": {}})

        assert again.status_code == 409

    def test_unknown_rescue_image(self, http, server):
        response = http(
            "POST",
            "nova",
            f"/v2.1/servers/{server.id}/action",
            json={"rescue": {"rescue_image_ref": "nope"}},
        )

        assert response.status_code == 400


class TestRetype:
    def test_retype(self, openstack_connection: Connection):
        storage = openstack_connection.block_storage
        storage.create_type(name="fast")
        volume = storage.wait_for_status(storage.create_volume(size=1, volume_type="lvmdriver-1"))

        storage.retype_volume(volume, "fast")

        assert storage.get_volume(volume.id).volume_type == "fast"

    def test_unknown_type_and_same_type(self, openstack_connection: Connection):
        storage = openstack_connection.block_storage
        volume = storage.wait_for_status(storage.create_volume(size=1, volume_type="lvmdriver-1"))

        with pytest.raises(openstack.exceptions.NotFoundException):
            storage.retype_volume(volume, "no-such-type")
        with pytest.raises(openstack.exceptions.BadRequestException):
            storage.retype_volume(volume, "lvmdriver-1")


class TestServerGroups:
    def test_hint_makes_the_server_a_member_until_deleted(self, http, openstack_connection):
        group = openstack_connection.compute.create_server_group(
            name="spread", policies=["anti-affinity"]
        )
        image = next(openstack_connection.compute.images())
        response = http(
            "POST",
            "nova",
            "/v2.1/servers",
            json={
                "server": {
                    "name": "member",
                    "imageRef": image.id,
                    "flavorRef": "1",
                },
                "os:scheduler_hints": {"group": group.id},
            },
        )
        server_id = response.json()["server"]["id"]

        assert openstack_connection.compute.get_server_group(group.id).member_ids == [server_id]

        openstack_connection.compute.delete_server(server_id)
        assert openstack_connection.compute.get_server_group(group.id).member_ids == []

    def test_unknown_group_is_refused(self, http, openstack_connection):
        image = next(openstack_connection.compute.images())
        response = http(
            "POST",
            "nova",
            "/v2.1/servers",
            json={
                "server": {"name": "x", "imageRef": image.id, "flavorRef": "1"},
                "os:scheduler_hints": {"group": "nope"},
            },
        )

        assert response.status_code == 400


class TestRepeatedFilters:
    @pytest.fixture
    def two_ports_with_ips(self, openstack_connection: Connection, admin_project_id):
        net = openstack_connection.network
        public = next(n for n in net.networks() if n.is_router_external)
        network = net.create_network(name="multi")
        net.create_subnet(network_id=network.id, cidr="10.77.0.0/24", ip_version=4)
        ports = [net.create_port(network_id=network.id) for _ in range(3)]
        fips = [net.create_ip(floating_network_id=public.id, port_id=p.id) for p in ports]
        return ports, fips

    def test_floating_ips_of_two_ports(self, http, two_ports_with_ips):
        ports, fips = two_ports_with_ips

        listed = http(
            "GET", "neutron", f"/v2.0/floatingips?port_id={ports[0].id}&port_id={ports[1].id}"
        )

        assert {f["id"] for f in listed.json()["floatingips"]} == {fips[0].id, fips[1].id}

    def test_a_single_filter_is_unchanged(self, http, two_ports_with_ips):
        ports, fips = two_ports_with_ips

        listed = http("GET", "neutron", f"/v2.0/floatingips?port_id={ports[2].id}")

        assert [f["id"] for f in listed.json()["floatingips"]] == [fips[2].id]

    def test_ports_by_two_ids_and_another_filter(self, http, two_ports_with_ips):
        ports, _ = two_ports_with_ips

        listed = http(
            "GET",
            "neutron",
            f"/v2.0/ports?id={ports[0].id}&id={ports[1].id}&network_id={ports[0].network_id}",
        )

        assert {p["id"] for p in listed.json()["ports"]} == {ports[0].id, ports[1].id}


class TestKeypairs:
    def test_fingerprint_is_novas(self, openstack_connection: Connection):
        public_key = _key(7) + " alice@example.com"

        keypair = openstack_connection.compute.create_keypair(name="alice", public_key=public_key)

        blob = base64.b64decode(public_key.split()[1])
        digest = hashlib.md5(blob).hexdigest()  # noqa: S324 - Nova's format
        assert keypair.fingerprint == ":".join(digest[i : i + 2] for i in range(0, 32, 2))

    @pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs ssh-keygen")
    def test_fingerprint_matches_ssh_keygen(self, openstack_connection: Connection, tmp_path):
        public_key = _key(9) + " bob@example.com"
        path = tmp_path / "bob.pub"
        path.write_text(public_key + "\n")
        printed = subprocess.run(
            ["ssh-keygen", "-l", "-E", "md5", "-f", str(path)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()[1]

        keypair = openstack_connection.compute.create_keypair(name="bob", public_key=public_key)

        assert printed == "MD5:" + keypair.fingerprint

    def test_duplicate_name_is_a_conflict(self, openstack_connection: Connection):
        openstack_connection.compute.create_keypair(name="dup", public_key=_key(1))

        with pytest.raises(openstack.exceptions.ConflictException):
            openstack_connection.compute.create_keypair(name="dup", public_key=_key(2))

    def test_malformed_key_is_refused(self, openstack_connection: Connection):
        with pytest.raises(openstack.exceptions.BadRequestException):
            openstack_connection.compute.create_keypair(name="bad", public_key="ssh-rsa AAAA...")


class TestPlacement:
    def _provider(self, http):
        return http("GET", "placement", "/resource_providers").json()["resource_providers"][0][
            "uuid"
        ]

    def test_server_allocation_and_usage(self, http, server):
        provider = self._provider(http)

        allocations = http("GET", "placement", f"/allocations/{server.id}").json()["allocations"]
        usages = http("GET", "placement", f"/resource_providers/{provider}/usages").json()["usages"]
        by_consumer = http("GET", "placement", f"/resource_providers/{provider}/allocations").json()

        assert allocations[provider]["resources"] == {"VCPU": 1, "MEMORY_MB": 2048, "DISK_GB": 20}
        assert usages == {"VCPU": 1, "MEMORY_MB": 2048, "DISK_GB": 20}
        assert by_consumer["allocations"][server.id]["resources"]["VCPU"] == 1

    def test_stopped_server_keeps_its_allocation_deleted_one_has_none(
        self, http, openstack_connection, server
    ):
        openstack_connection.compute.stop_server(server)
        stopped = http("GET", "placement", f"/allocations/{server.id}").json()["allocations"]
        openstack_connection.compute.delete_server(server)
        deleted = http("GET", "placement", f"/allocations/{server.id}").json()

        assert stopped
        assert deleted == {"allocations": {}}

    def test_volume_booted_server_allocates_no_disk(self, http, openstack_connection):
        volume = openstack_connection.block_storage.create_volume(size=1)
        response = http(
            "POST",
            "nova",
            "/v2.1/servers",
            json={
                "server": {
                    "name": "bfv",
                    "flavorRef": "2",
                    "block_device_mapping_v2": [
                        {
                            "boot_index": 0,
                            "uuid": volume.id,
                            "source_type": "volume",
                            "destination_type": "volume",
                        }
                    ],
                }
            },
        )
        server_id = response.json()["server"]["id"]

        allocations = http("GET", "placement", f"/allocations/{server_id}").json()["allocations"]

        assert next(iter(allocations.values()))["resources"]["DISK_GB"] == 0

    def test_traits_round_trip_and_generation_conflict(self, http):
        provider = self._provider(http)
        current = http("GET", "placement", f"/resource_providers/{provider}/traits").json()

        stored = http(
            "PUT",
            "placement",
            f"/resource_providers/{provider}/traits",
            json={
                "traits": ["HW_CPU_X86_AVX2", "CUSTOM_GPU"],
                "resource_provider_generation": current["resource_provider_generation"],
            },
        )
        stale = http(
            "PUT",
            "placement",
            f"/resource_providers/{provider}/traits",
            json={
                "traits": [],
                "resource_provider_generation": current["resource_provider_generation"],
            },
        )

        assert stored.json()["traits"] == ["CUSTOM_GPU", "HW_CPU_X86_AVX2"]
        assert stale.status_code == 409

    def test_allocation_candidates_honor_traits(self, http):
        provider = self._provider(http)
        generation = http("GET", "placement", f"/resource_providers/{provider}/traits").json()[
            "resource_provider_generation"
        ]
        http(
            "PUT",
            "placement",
            f"/resource_providers/{provider}/traits",
            json={"traits": ["CUSTOM_GPU"], "resource_provider_generation": generation},
        )

        def candidates(required):
            return http(
                "GET", "placement", f"/allocation_candidates?resources=VCPU:1&required={required}"
            ).json()

        assert candidates("CUSTOM_GPU")["allocation_requests"]
        assert not candidates("CUSTOM_FPGA")["allocation_requests"]
        assert not candidates("!CUSTOM_GPU")["allocation_requests"]


@pytest.fixture(autouse=True)
def _clean_traits():
    yield
    for provider in db.list_resource_providers():
        provider.traits = []


class TestReviewFixes:
    def test_sdk_scheduler_hints_key_places_the_server(self, openstack_connection: Connection):
        group = openstack_connection.compute.create_server_group(name="sdk", policies=["affinity"])
        image = next(openstack_connection.compute.images())

        server = openstack_connection.compute.create_server(
            name="sdk-member", image_id=image.id, flavor_id="1", scheduler_hints={"group": group.id}
        )

        assert openstack_connection.compute.get_server_group(group.id).member_ids == [server.id]

    def test_headers_echo_the_version_the_body_was_built_for(self, http, server):
        plain = http("GET", "nova", f"/v2.1/servers/{server.id}")
        asked = http("GET", "nova", f"/v2.1/servers/{server.id}", COMPUTE_287)

        assert plain.headers["openstack-api-version"] == "compute 2.1"
        assert plain.headers["x-openstack-nova-api-version"] == "2.1"
        assert asked.headers["openstack-api-version"] == "compute 2.87"

    def test_rescue_body_that_is_not_an_object(self, http, server):
        response = http("POST", "nova", f"/v2.1/servers/{server.id}/action", json={"rescue": "yes"})

        assert response.status_code == 400

    def test_disk_allocation_counts_ephemeral_and_swap(self, http, openstack_connection):
        flavor = openstack_connection.compute.create_flavor(
            name="big-disk", ram=1024, vcpus=1, disk=20, ephemeral=10, swap=2048
        )
        image = next(openstack_connection.compute.images())
        local = openstack_connection.compute.create_server(
            name="local", image_id=image.id, flavor_id=flavor.id
        )
        volume = openstack_connection.block_storage.create_volume(size=1)
        booted = http(
            "POST",
            "nova",
            "/v2.1/servers",
            json={
                "server": {
                    "name": "bfv",
                    "flavorRef": flavor.id,
                    "block_device_mapping_v2": [
                        {
                            "boot_index": 0,
                            "uuid": volume.id,
                            "source_type": "volume",
                            "destination_type": "volume",
                        }
                    ],
                }
            },
        ).json()["server"]["id"]

        def disk(server_id):
            allocations = http("GET", "placement", f"/allocations/{server_id}").json()[
                "allocations"
            ]
            return next(iter(allocations.values()))["resources"]["DISK_GB"]

        assert disk(local.id) == 32  # 20 root + 10 ephemeral + 2 swap
        assert disk(booted) == 12  # no local root disk

    def test_usages_are_per_provider(self, http, server):
        from emulator.core.models import ResourceProvider

        other = ResourceProvider(name="compute-host-2")
        other.root_provider_uuid = other.uuid
        db._resource_providers[other.uuid] = other
        try:
            usages = http("GET", "placement", f"/resource_providers/{other.uuid}/usages").json()
            candidates = http("GET", "placement", "/allocation_candidates?resources=VCPU:1").json()[
                "provider_summaries"
            ]
        finally:
            del db._resource_providers[other.uuid]

        assert usages["usages"] == {"VCPU": 0, "MEMORY_MB": 0, "DISK_GB": 0}
        assert candidates[other.uuid]["resources"]["VCPU"]["used"] == 0

    def test_traits_must_be_names(self, http):
        provider = http("GET", "placement", "/resource_providers").json()["resource_providers"][0]

        response = http(
            "PUT",
            "placement",
            f"/resource_providers/{provider['uuid']}/traits",
            json={
                "traits": ["CUSTOM_A", 1],
                "resource_provider_generation": provider["generation"],
            },
        )

        assert response.status_code == 400

    def test_retype_to_the_type_given_by_id_at_creation(self, openstack_connection: Connection):
        storage = openstack_connection.block_storage
        vtype = storage.create_type(name="by-id")
        volume = storage.wait_for_status(storage.create_volume(size=1, volume_type=vtype.id))

        with pytest.raises(openstack.exceptions.BadRequestException):
            storage.retype_volume(volume, "by-id")

    def test_traits_and_group_members_are_persisted(self, tmp_path):
        from emulator.core.database import Database

        path = tmp_path / "state.json"
        source = Database(persist_path=str(path), auto_save=True)
        provider = source.list_resource_providers()[0]
        source.set_resource_provider_traits(provider.uuid, ["CUSTOM_GPU"], provider.generation)
        group = source.create_server_group(
            name="g", policies=["affinity"], project_id="p", user_id="u"
        )
        source.add_server_to_group(group.id, "server-1")

        loaded = Database(persist_path=str(path))

        assert loaded.get_resource_provider(provider.uuid).traits == ["CUSTOM_GPU"]
        assert loaded.get_server_group(group.id).members == ["server-1"]
