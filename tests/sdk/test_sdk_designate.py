"""SDK tests for the Designate (DNS) service and Neutron's dns-integration."""

import pytest
from openstack import exceptions
from openstack.connection import Connection


def _zone(conn: Connection, name: str = "example.org.", **attrs):
    return conn.dns.create_zone(name=name, email="hostmaster@example.org", **attrs)


class TestDesignateZones:
    def test_zone_lifecycle(self, openstack_connection: Connection) -> None:
        conn = openstack_connection
        zone = _zone(conn, ttl=600, description="apps")
        assert zone.name == "example.org."
        assert zone.status == "ACTIVE"

        fetched = conn.dns.get_zone(zone.id)
        assert fetched.ttl == 600

        updated = conn.dns.update_zone(zone, ttl=300)
        assert updated.ttl == 300

        assert [z.id for z in conn.dns.zones(name="example.org.")] == [zone.id]

        conn.dns.delete_zone(zone)
        with pytest.raises(exceptions.NotFoundException):
            conn.dns.get_zone(zone.id)

    def test_find_zone_by_name(self, openstack_connection: Connection) -> None:
        zone = _zone(openstack_connection)
        assert openstack_connection.dns.find_zone("example.org.").id == zone.id

    def test_duplicate_zone_raises_conflict(self, openstack_connection: Connection) -> None:
        _zone(openstack_connection)
        with pytest.raises(exceptions.ConflictException):
            _zone(openstack_connection)

    def test_zones_page_through_all(self, openstack_connection: Connection) -> None:
        for i in range(5):
            _zone(openstack_connection, name=f"z{i}.example.")
        names = [z.name for z in openstack_connection.dns.zones(limit=2)]
        assert sorted(names) == [f"z{i}.example." for i in range(5)]


class TestDesignateRecordSets:
    def test_recordset_lifecycle(self, openstack_connection: Connection) -> None:
        conn = openstack_connection
        zone = _zone(conn)
        rs = conn.dns.create_recordset(
            zone, name="www.example.org.", type="A", records=["192.0.2.1"], ttl=60
        )
        assert rs.records == ["192.0.2.1"]

        fetched = conn.dns.get_recordset(rs, zone)
        assert fetched.name == "www.example.org."

        conn.dns.update_recordset(fetched, records=["192.0.2.2"])
        assert conn.dns.get_recordset(rs, zone).records == ["192.0.2.2"]

        types = sorted(r.type for r in conn.dns.recordsets(zone))
        assert types == ["A", "NS", "SOA"]

        conn.dns.delete_recordset(rs, zone)
        assert sorted(r.type for r in conn.dns.recordsets(zone)) == ["NS", "SOA"]

    def test_recordset_outside_zone_is_bad_request(self, openstack_connection: Connection) -> None:
        zone = _zone(openstack_connection)
        with pytest.raises(exceptions.BadRequestException):
            openstack_connection.dns.create_recordset(
                zone, name="www.example.net.", type="A", records=["192.0.2.1"]
            )


class TestFloatingIpDnsIntegration:
    def test_floating_ip_publishes_and_removes_a_record(
        self, openstack_connection: Connection
    ) -> None:
        conn = openstack_connection
        zone = _zone(conn)
        external = next(conn.network.networks(is_router_external=True))
        fip = conn.network.create_ip(
            floating_network_id=external.id, dns_name="app1", dns_domain="example.org."
        )
        assert fip.dns_name == "app1"
        assert fip.dns_domain == "example.org."

        records = [r for r in conn.dns.recordsets(zone) if r.type == "A"]
        assert [(r.name, r.records) for r in records] == [
            ("app1.example.org.", [fip.floating_ip_address])
        ]

        conn.network.delete_ip(fip)
        assert [r for r in conn.dns.recordsets(zone) if r.type == "A"] == []


class TestDesignateZoneShares:
    def test_share_lifecycle(self, openstack_connection: Connection) -> None:
        conn = openstack_connection
        zone = _zone(conn)
        share = conn.dns.create_zone_share(zone, target_project_id="other-project")
        assert share.target_project_id == "other-project"
        assert [s.id for s in conn.dns.zone_shares(zone)] == [share.id]
        assert conn.dns.get_zone(zone.id).is_shared is True
        assert conn.dns.get_zone_share(zone, share.id).id == share.id

        conn.dns.delete_zone_share(zone, share)
        assert list(conn.dns.zone_shares(zone)) == []

    def test_shared_zone_is_deleted_with_delete_shares(
        self, openstack_connection: Connection
    ) -> None:
        conn = openstack_connection
        zone = _zone(conn)
        conn.dns.create_zone_share(zone, target_project_id="other-project")
        with pytest.raises(exceptions.BadRequestException):
            conn.dns.delete_zone(zone)
        conn.dns.delete_zone(zone, delete_shares=True)
        with pytest.raises(exceptions.NotFoundException):
            conn.dns.get_zone(zone.id)
