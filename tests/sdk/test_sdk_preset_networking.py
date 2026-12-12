"""Presets with the networking a real cloud has: RBAC-shared networks and
security groups, provider networks, IPv6-only and dual-stack subnets, groups
that admit each other, routers on ports with static routes.

Read back through openstacksdk, as admin and as a tenant user, the way a
client mirroring such a cloud would see it.
"""

import openstack
import pytest
from openstack.connection import Connection

from emulator.core.database import db, eui64_address
from emulator.core.presets.loader import PresetLoader

V6_MAC = "fa:16:3e:00:60:01"
V6_ADDRESS = eui64_address("2001:db8:10::/64", V6_MAC)


def networking_cloud() -> dict:
    users = [{"name": "{}-user", "password": "demo", "roles": ["member"]}]
    return {
        "name": "networking",
        "keystone": {
            "projects": [
                {"name": "net-team", "id": "tenant-net"},
                {
                    "name": "app-a",
                    "id": "tenant-a",
                    "users": [{**users[0], "name": "app-a-user"}],
                },
                {
                    "name": "app-b",
                    "id": "tenant-b",
                    "users": [{**users[0], "name": "app-b-user"}],
                },
            ]
        },
        "glance": {"images": [{"name": "debian-12", "id": "image-debian"}]},
        "neutron": {
            "networks": [
                # Not router:external itself, which would open it to every
                # project: app-a gets it through an access_as_external policy.
                {
                    "name": "public",
                    "id": "net-public",
                    "project": "net-team",
                    "subnets": [
                        {
                            "name": "public-v4",
                            "id": "subnet-public-v4",
                            "cidr": "198.51.100.0/24",
                            "enable_dhcp": False,
                        }
                    ],
                },
                {
                    "name": "shared-services",
                    "id": "net-shared",
                    "project": "net-team",
                    "description": "Directory and backup services",
                    "mtu": 9000,
                    "provider_network_type": "vlan",
                    "provider_physical_network": "physnet1",
                    "provider_segmentation_id": 120,
                    "subnets": [
                        {"name": "shared-v4", "id": "subnet-shared-v4", "cidr": "10.50.0.0/24"}
                    ],
                },
                {
                    "name": "v6-only",
                    "id": "net-v6",
                    "project": "app-a",
                    "subnets": [
                        {
                            "name": "v6-slaac",
                            "id": "subnet-v6",
                            "cidr": "2001:db8:10::/64",
                            "ip_version": 6,
                            "ipv6_ra_mode": "slaac",
                            "ipv6_address_mode": "slaac",
                        }
                    ],
                },
                {
                    "name": "app-a-net",
                    "id": "net-a",
                    "project": "app-a",
                    "subnets": [
                        {"name": "app-a-v4", "id": "subnet-a-v4", "cidr": "192.168.50.0/24"}
                    ],
                },
                {
                    "name": "dual-stack",
                    "id": "net-dual",
                    "project": "app-b",
                    "subnets": [
                        {
                            "name": "dual-v4",
                            "id": "subnet-dual-v4",
                            "cidr": "10.20.0.0/24",
                            "host_routes": [
                                {"destination": "10.99.0.0/16", "nexthop": "10.20.0.254"}
                            ],
                        },
                        {
                            "name": "dual-v6",
                            "id": "subnet-dual-v6",
                            "cidr": "2001:db8:20::/64",
                            "ip_version": 6,
                            "ipv6_ra_mode": "dhcpv6-stateful",
                            "ipv6_address_mode": "dhcpv6-stateful",
                        },
                    ],
                },
            ],
            "security_groups": [
                {
                    "name": "default",
                    "id": "sg-a-default",
                    "project": "app-a",
                    # Repeats Neutron's default IPv4 egress rule: takes it over.
                    "rules": [
                        {
                            "id": "rule-a-egress-v4",
                            "direction": "egress",
                            "ethertype": "IPv4",
                        }
                    ],
                },
                {
                    "name": "web",
                    "id": "sg-a-web",
                    "project": "app-a",
                    "rules": [
                        # Admits a group declared further down.
                        {
                            "id": "rule-web-from-lb",
                            "protocol": "tcp",
                            "port_range_min": 8080,
                            "port_range_max": 8080,
                            "remote_group": "lb",
                        },
                        {
                            "id": "rule-web-https-v6",
                            "ethertype": "IPv6",
                            "protocol": "tcp",
                            "port_range_min": 443,
                            "port_range_max": 443,
                            "remote_ip_prefix": "::/0",
                        },
                    ],
                },
                {
                    "name": "lb",
                    "id": "sg-a-lb",
                    "project": "app-a",
                    # Members of the group talk to each other.
                    "rules": [{"id": "rule-lb-self", "remote_group": "lb"}],
                },
                {
                    "name": "monitoring",
                    "id": "sg-net-monitoring",
                    "project": "net-team",
                    "rules": [
                        {
                            "protocol": "tcp",
                            "port_range_min": 9100,
                            "port_range_max": 9100,
                            "remote_ip_prefix": "10.50.0.0/24",
                        }
                    ],
                },
            ],
            "ports": [
                {
                    "name": "web-v6",
                    "id": "port-web-v6",
                    "network": "v6-only",
                    "project": "app-a",
                    "mac_address": V6_MAC,
                    "fixed_ips": [{"subnet": "v6-slaac", "ip_address": V6_ADDRESS}],
                    "security_groups": ["web"],
                },
                {
                    "name": "lb-1",
                    "id": "port-lb-1",
                    "network": "app-a-net",
                    "project": "app-a",
                    "fixed_ips": [{"subnet": "app-a-v4", "ip_address": "192.168.50.11"}],
                    "security_groups": ["lb"],
                    "allowed_address_pairs": [{"ip_address": "192.168.50.100"}],
                },
                {
                    "name": "appliance",
                    "id": "port-appliance",
                    "network": "app-a-net",
                    "project": "app-a",
                    "port_security_enabled": False,
                },
                {
                    "name": "router-a-net",
                    "id": "port-router-a",
                    "network": "app-a-net",
                    "project": "app-a",
                    "fixed_ips": [{"subnet": "app-a-v4", "ip_address": "192.168.50.1"}],
                },
                {
                    "name": "dual-1",
                    "id": "port-dual-1",
                    "network": "dual-stack",
                    "project": "app-b",
                },
            ],
            "routers": [
                {
                    "name": "router-a",
                    "id": "router-a",
                    "project": "app-a",
                    "external_network": "public",
                    "interfaces": [{"subnet": "v6-slaac"}, {"port": "router-a-net"}],
                    "routes": [{"destination": "10.99.0.0/16", "nexthop": "192.168.50.254"}],
                }
            ],
            "rbac_policies": [
                {
                    "id": "rbac-shared-to-a",
                    "object": "shared-services",
                    "target_project": "app-a",
                },
                {
                    "id": "rbac-public-external-a",
                    "object": "public",
                    "action": "access_as_external",
                    "target_project": "app-a",
                },
                {
                    "id": "rbac-monitoring-to-all",
                    "object_type": "security_group",
                    "object": "monitoring",
                    "project": "net-team",
                    "target_project": "*",
                },
            ],
        },
        "nova": {
            "servers": [
                {
                    "name": "web-v6",
                    "id": "instance-web-v6",
                    "project": "app-a",
                    "flavor": "m1.small",
                    "image": "debian-12",
                    "ports": ["web-v6"],
                }
            ]
        },
    }


@pytest.fixture
def cloud():
    result = PresetLoader(db).load_preset_from_dict(networking_cloud())
    assert result.errors == []
    return result


def _tenant_connection(emulator_servers, username, project_id) -> Connection:
    return openstack.connect(
        auth_url=emulator_servers.get_url("keystone") + "/v3",
        username=username,
        password="demo",
        project_id=project_id,
        user_domain_id="default",
        region_name="RegionOne",
        identity_endpoint_override=emulator_servers.get_url("keystone") + "/v3",
        network_endpoint_override=emulator_servers.get_url("neutron") + "/v2.0",
        compute_endpoint_override=emulator_servers.get_url("nova") + "/v2.1",
    )


class TestNetworks:
    def test_provider_attributes_and_mtu(self, openstack_connection: Connection, cloud):
        net = openstack_connection.network.get_network("net-shared")

        assert net.provider_network_type == "vlan"
        assert net.provider_physical_network == "physnet1"
        assert net.provider_segmentation_id == 120
        assert net.mtu == 9000
        assert net.description == "Directory and backup services"

    def test_ipv6_only_network(self, openstack_connection: Connection, cloud):
        subnets = list(openstack_connection.network.subnets(network_id="net-v6"))

        assert [(s.id, s.ip_version) for s in subnets] == [("subnet-v6", 6)]
        assert subnets[0].ipv6_ra_mode == "slaac"
        assert subnets[0].ipv6_address_mode == "slaac"

    def test_dual_stack_subnet_routes_and_port(self, openstack_connection: Connection, cloud):
        net = openstack_connection.network
        assert net.get_subnet("subnet-dual-v4").host_routes == [
            {"destination": "10.99.0.0/16", "nexthop": "10.20.0.254"}
        ]

        port = net.get_port("port-dual-1")

        assert sorted(ip["subnet_id"] for ip in port.fixed_ips) == [
            "subnet-dual-v4",
            "subnet-dual-v6",
        ]


class TestIpv6Ports:
    def test_slaac_port_keeps_the_address_its_mac_yields(
        self, openstack_connection: Connection, cloud
    ):
        port = openstack_connection.network.get_port("port-web-v6")

        assert port.mac_address == V6_MAC
        assert port.fixed_ips == [{"subnet_id": "subnet-v6", "ip_address": V6_ADDRESS}]

    def test_server_on_an_ipv6_only_network(self, openstack_connection: Connection, cloud):
        server = openstack_connection.compute.get_server("instance-web-v6")

        addresses = [a for net in server.addresses.values() for a in net]
        assert [(a["addr"], a["version"]) for a in addresses] == [(V6_ADDRESS, 6)]

    def test_slaac_address_without_a_mac_is_refused(self):
        config = networking_cloud()
        del config["neutron"]["ports"][0]["mac_address"]

        result = PresetLoader(db).load_preset_from_dict(config)

        assert any("web-v6" in e and "mac_address" in e for e in result.errors)

    def test_slaac_address_the_mac_does_not_yield_is_refused(self):
        config = networking_cloud()
        config["neutron"]["ports"][0]["fixed_ips"][0]["ip_address"] = "2001:db8:10::5"

        result = PresetLoader(db).load_preset_from_dict(config)

        assert any("web-v6" in e and "2001:db8:10::5" in e for e in result.errors)


class TestSecurityGroups:
    def test_rule_admits_a_group_declared_later(self, openstack_connection: Connection, cloud):
        rule = openstack_connection.network.get_security_group_rule("rule-web-from-lb")

        assert rule.remote_group_id == "sg-a-lb"
        assert rule.security_group_id == "sg-a-web"

    def test_rule_admitting_its_own_group(self, openstack_connection: Connection, cloud):
        rule = openstack_connection.network.get_security_group_rule("rule-lb-self")

        assert rule.remote_group_id == "sg-a-lb"

    def test_ipv6_rule(self, openstack_connection: Connection, cloud):
        rule = openstack_connection.network.get_security_group_rule("rule-web-https-v6")

        assert rule.ether_type == "IPv6"
        assert rule.remote_ip_prefix == "::/0"

    def test_declared_rule_takes_over_the_default_egress_rule(
        self, openstack_connection: Connection, cloud
    ):
        rules = list(
            openstack_connection.network.security_group_rules(security_group_id="sg-a-default")
        )
        egress_v4 = [r for r in rules if r.direction == "egress" and r.ether_type == "IPv4"]

        assert [r.id for r in egress_v4] == ["rule-a-egress-v4"]

    def test_unknown_remote_group_names_the_rule(self):
        config = networking_cloud()
        config["neutron"]["security_groups"][1]["rules"][0]["remote_group"] = "nope"

        result = PresetLoader(db).load_preset_from_dict(config)

        assert any("rule-web-from-lb" in e and "nope" in e for e in result.errors)


class TestPorts:
    def test_allowed_address_pairs(self, openstack_connection: Connection, cloud):
        port = openstack_connection.network.get_port("port-lb-1")

        assert [p["ip_address"] for p in port.allowed_address_pairs] == ["192.168.50.100"]

    def test_port_security_disabled(self, openstack_connection: Connection, cloud):
        port = openstack_connection.network.get_port("port-appliance")

        assert port.is_port_security_enabled is False
        assert port.security_group_ids == []


class TestRouters:
    def test_gateway_interfaces_and_routes(self, openstack_connection: Connection, cloud):
        net = openstack_connection.network
        router = net.get_router("router-a")

        assert router.external_gateway_info["network_id"] == "net-public"
        assert router.routes == [{"destination": "10.99.0.0/16", "nexthop": "192.168.50.254"}]
        assert net.get_port("port-router-a").device_id == "router-a"
        interface_subnets = {
            ip["subnet_id"]
            for port in net.ports(device_id="router-a")
            if port.device_owner == "network:router_interface"
            for ip in port.fixed_ips
        }
        assert interface_subnets == {"subnet-v6", "subnet-a-v4"}

    def test_interface_on_a_missing_port_is_reported(self):
        config = networking_cloud()
        config["neutron"]["routers"][0]["interfaces"].append({"port": "nope"})

        result = PresetLoader(db).load_preset_from_dict(config)

        assert any("router-a" in e and "nope" in e for e in result.errors)


class TestRbac:
    def test_policies_keep_their_ids(self, openstack_connection: Connection, cloud):
        net = openstack_connection.network
        shared = net.get_rbac_policy("rbac-shared-to-a")
        external = net.get_rbac_policy("rbac-public-external-a")
        monitoring = net.get_rbac_policy("rbac-monitoring-to-all")

        assert (shared.object_id, shared.target_project_id, shared.action) == (
            "net-shared",
            "tenant-a",
            "access_as_shared",
        )
        assert (external.object_id, external.action) == ("net-public", "access_as_external")
        assert (monitoring.object_type, monitoring.object_id, monitoring.target_project_id) == (
            "security_group",
            "sg-net-monitoring",
            "*",
        )

    def test_shared_network_is_visible_to_its_target_only(self, emulator_servers, cloud):
        app_a = _tenant_connection(emulator_servers, "app-a-user", "tenant-a")
        app_b = _tenant_connection(emulator_servers, "app-b-user", "tenant-b")

        assert "net-shared" in {n.id for n in app_a.network.networks()}
        assert "net-shared" not in {n.id for n in app_b.network.networks()}

    def test_external_by_rbac_serves_router_gateways_of_its_target_only(self, cloud):
        assert db.is_network_external_for("net-public", "tenant-a")
        assert not db.is_network_external_for("net-public", "tenant-b")

    def test_reloading_does_not_duplicate_policies(self, cloud):
        before = len(db.list_rbac_policies())

        result = PresetLoader(db).load_preset_from_dict(networking_cloud())

        assert result.errors == []
        assert len(db.list_rbac_policies()) == before

    def test_policy_on_a_missing_project_is_reported(self):
        config = networking_cloud()
        config["neutron"]["rbac_policies"][0]["target_project"] = "nope"

        result = PresetLoader(db).load_preset_from_dict(config)

        assert any("rbac-shared-to-a" in e and "nope" in e for e in result.errors)

    def test_external_access_to_a_security_group_is_refused(self):
        config = networking_cloud()
        config["neutron"]["rbac_policies"][2]["action"] = "access_as_external"

        result = PresetLoader(db).load_preset_from_dict(config)

        assert any("rbac-monitoring-to-all" in e and "networks only" in e for e in result.errors)
