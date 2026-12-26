"""Tests for the Designate (DNS) API emulator and Neutron's dns-integration."""

import pytest
from fastapi.testclient import TestClient

from emulator.api.unified_app import create_all_service_apps
from emulator.core.database import db
from tests.conftest import scoped_token

_apps = create_all_service_apps()
client = TestClient(_apps["designate"])
neutron = TestClient(_apps["neutron"])


@pytest.fixture(autouse=True)
def reset_database():
    """Reset DNS and networking before each test."""
    db.reset_neutron()
    db.reset_designate()
    yield


def _token(project: str) -> str:
    return scoped_token(project_name=project, project_id=project).id


def _admin_token() -> str:
    return scoped_token(project_name="admin", project_id="admin", role_name="admin").id


def _headers(token: str, **extra: str) -> dict[str, str]:
    return {"X-Auth-Token": token, **extra}


def _create_zone(token: str, name: str = "example.org.", **attrs) -> dict:
    response = client.post(
        "/v2/zones",
        json={"name": name, "email": "hostmaster@example.org", **attrs},
        headers=_headers(token),
    )
    assert response.status_code == 202, response.text
    return response.json()


def _create_recordset(
    token: str, zone_id: str, name: str, rs_type: str, records: list[str], **attrs
):
    return client.post(
        f"/v2/zones/{zone_id}/recordsets",
        json={"name": name, "type": rs_type, "records": records, **attrs},
        headers=_headers(token),
    )


class TestServiceRegistration:
    def test_health(self):
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["service"] == "designate"

    def test_versions(self):
        response = client.get("/")
        assert response.status_code == 200
        assert response.json()["versions"][0]["id"] == "v2.1"

    def test_catalog_lists_dns(self):
        """Clients discover Designate through the token's catalog, as type dns."""
        catalog = db._generate_service_catalog("http://localhost:5000")
        dns = [service for service in catalog if service["type"] == "dns"]
        assert len(dns) == 1
        assert dns[0]["name"] == "designate"
        assert dns[0]["endpoints"][0]["url"] == "http://localhost:9001"

    def test_neutron_advertises_dns_integration(self):
        response = neutron.get("/v2.0/extensions/dns-integration")
        assert response.status_code == 200


class TestZones:
    def test_create_zone_is_accepted_and_active(self):
        token = _token("dns-a")
        zone = _create_zone(token, ttl=600, description="apps")
        assert zone["name"] == "example.org."
        assert zone["project_id"] == "dns-a"
        assert zone["ttl"] == 600
        assert zone["type"] == "PRIMARY"
        assert zone["status"] == "ACTIVE"
        assert zone["links"]["self"] == f"/v2/zones/{zone['id']}"

    def test_new_zone_has_soa_and_ns_recordsets(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        response = client.get(f"/v2/zones/{zone['id']}/recordsets", headers=_headers(token))
        assert response.status_code == 200
        types = sorted(rs["type"] for rs in response.json()["recordsets"])
        assert types == ["NS", "SOA"]
        assert response.json()["metadata"]["total_count"] == 2

    def test_name_needs_trailing_dot(self):
        response = client.post(
            "/v2/zones",
            json={"name": "example.org", "email": "a@example.org"},
            headers=_headers(_token("dns-a")),
        )
        assert response.status_code == 400
        assert response.json()["type"] == "invalid_object"

    def test_primary_zone_needs_email(self):
        response = client.post(
            "/v2/zones", json={"name": "example.org."}, headers=_headers(_token("dns-a"))
        )
        assert response.status_code == 400

    def test_duplicate_zone_in_any_project_is_409(self):
        _create_zone(_token("dns-a"))
        response = client.post(
            "/v2/zones",
            json={"name": "EXAMPLE.org.", "email": "a@example.org"},
            headers=_headers(_token("dns-b")),
        )
        assert response.status_code == 409
        assert response.json() == {
            "code": 409,
            "type": "duplicate_zone",
            "message": "Duplicate Zone",
        }

    def test_subzone_of_another_projects_zone_is_forbidden(self):
        _create_zone(_token("dns-a"))
        response = client.post(
            "/v2/zones",
            json={"name": "apps.example.org.", "email": "a@example.org"},
            headers=_headers(_token("dns-b")),
        )
        assert response.status_code == 403

    def test_owner_may_create_a_subzone(self):
        token = _token("dns-a")
        _create_zone(token)
        _create_zone(token, name="apps.example.org.")

    def test_parent_of_another_projects_zone_is_forbidden(self):
        _create_zone(_token("dns-a"), name="apps.example.org.")
        response = client.post(
            "/v2/zones",
            json={"name": "example.org.", "email": "a@example.org"},
            headers=_headers(_token("dns-b")),
        )
        assert response.status_code == 403

    def test_projects_see_only_their_zones(self):
        zone = _create_zone(_token("dns-a"))
        other = _token("dns-b")
        assert client.get("/v2/zones", headers=_headers(other)).json()["zones"] == []
        response = client.get(f"/v2/zones/{zone['id']}", headers=_headers(other))
        assert response.status_code == 404
        assert response.json()["type"] == "zone_not_found"

    def test_admin_lists_all_projects_with_header(self):
        _create_zone(_token("dns-a"))
        admin = _admin_token()
        assert client.get("/v2/zones", headers=_headers(admin)).json()["zones"] == []
        zones = client.get(
            "/v2/zones", headers=_headers(admin, **{"X-Auth-All-Projects": "true"})
        ).json()["zones"]
        assert [z["project_id"] for z in zones] == ["dns-a"]

    def test_admin_acts_as_project_with_sudo(self):
        response = client.post(
            "/v2/zones",
            json={"name": "example.org.", "email": "a@example.org"},
            headers=_headers(_admin_token(), **{"X-Auth-Sudo-Project-Id": "dns-a"}),
        )
        assert response.status_code == 202
        assert response.json()["project_id"] == "dns-a"
        assert len(client.get("/v2/zones", headers=_headers(_token("dns-a"))).json()["zones"]) == 1

    def test_all_projects_header_is_forbidden_for_tenants(self):
        response = client.get(
            "/v2/zones", headers=_headers(_token("dns-a"), **{"X-Auth-All-Projects": "true"})
        )
        assert response.status_code == 403

    def test_filter_by_name(self):
        token = _token("dns-a")
        _create_zone(token)
        _create_zone(token, name="example.net.")
        zones = client.get("/v2/zones?name=example.net.", headers=_headers(token)).json()["zones"]
        assert [z["name"] for z in zones] == ["example.net."]

    def test_pagination_follows_next_link(self):
        token = _token("dns-a")
        for i in range(3):
            _create_zone(token, name=f"z{i}.example.")
        first = client.get("/v2/zones?limit=2", headers=_headers(token)).json()
        assert len(first["zones"]) == 2
        assert first["metadata"]["total_count"] == 3
        second = client.get(first["links"]["next"], headers=_headers(token)).json()
        assert [z["name"] for z in second["zones"]] == ["z2.example."]
        assert "next" not in second["links"]

    def test_update_zone_bumps_serial(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        response = client.patch(
            f"/v2/zones/{zone['id']}", json={"ttl": 300}, headers=_headers(token)
        )
        assert response.status_code == 202
        assert response.json()["ttl"] == 300
        assert response.json()["serial"] > zone["serial"]

    def test_zone_name_cannot_change(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        response = client.patch(
            f"/v2/zones/{zone['id']}", json={"name": "other.org."}, headers=_headers(token)
        )
        assert response.status_code == 422

    def test_delete_zone_removes_recordsets(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        _create_recordset(token, zone["id"], "www.example.org.", "A", ["192.0.2.1"])
        response = client.delete(f"/v2/zones/{zone['id']}", headers=_headers(token))
        assert response.status_code == 202
        assert response.json()["action"] == "DELETE"
        assert client.get(f"/v2/zones/{zone['id']}", headers=_headers(token)).status_code == 404
        assert client.get("/v2/recordsets", headers=_headers(token)).json()["recordsets"] == []

    def test_zone_with_subzone_cannot_be_deleted(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        _create_zone(token, name="apps.example.org.")
        response = client.delete(f"/v2/zones/{zone['id']}", headers=_headers(token))
        assert response.status_code == 400
        assert response.json()["type"] == "zone_has_sub_zone"


class TestRecordSets:
    def test_create_and_get_recordset(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        response = _create_recordset(
            token, zone["id"], "www.example.org.", "A", ["192.0.2.1"], ttl=60
        )
        assert response.status_code == 202, response.text
        rs = response.json()
        assert rs["zone_name"] == "example.org."
        assert rs["records"] == ["192.0.2.1"]
        assert rs["ttl"] == 60
        fetched = client.get(
            f"/v2/zones/{zone['id']}/recordsets/{rs['id']}", headers=_headers(token)
        )
        assert fetched.status_code == 200
        assert fetched.json()["id"] == rs["id"]

    def test_create_bumps_zone_serial(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        _create_recordset(token, zone["id"], "www.example.org.", "A", ["192.0.2.1"])
        assert (
            client.get(f"/v2/zones/{zone['id']}", headers=_headers(token)).json()["serial"]
            > zone["serial"]
        )

    def test_name_outside_zone_is_refused(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        response = _create_recordset(token, zone["id"], "www.example.net.", "A", ["192.0.2.1"])
        assert response.status_code == 400
        assert response.json()["type"] == "invalid_recordset_location"

    def test_name_inside_child_zone_is_refused(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        _create_zone(token, name="apps.example.org.")
        response = _create_recordset(token, zone["id"], "x.apps.example.org.", "A", ["192.0.2.1"])
        assert response.status_code == 400

    def test_bad_ipv4_is_refused(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        assert (
            _create_recordset(
                token, zone["id"], "www.example.org.", "A", ["2001:db8::1"]
            ).status_code
            == 400
        )
        assert (
            _create_recordset(
                token, zone["id"], "www.example.org.", "AAAA", ["2001:db8::1"]
            ).status_code
            == 202
        )

    def test_duplicate_name_and_type_is_409(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        _create_recordset(token, zone["id"], "www.example.org.", "A", ["192.0.2.1"])
        response = _create_recordset(token, zone["id"], "www.example.org.", "A", ["192.0.2.2"])
        assert response.status_code == 409
        assert response.json()["type"] == "duplicate_recordset"

    def test_cname_cannot_share_a_name(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        _create_recordset(token, zone["id"], "www.example.org.", "A", ["192.0.2.1"])
        response = _create_recordset(
            token, zone["id"], "www.example.org.", "CNAME", ["other.example.org."]
        )
        assert response.status_code == 400

    def test_soa_cannot_be_created(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        assert _create_recordset(token, zone["id"], "example.org.", "SOA", ["x"]).status_code == 400

    def test_managed_recordsets_cannot_be_deleted(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        rsets = client.get(
            f"/v2/zones/{zone['id']}/recordsets?type=SOA", headers=_headers(token)
        ).json()
        soa = rsets["recordsets"][0]
        response = client.delete(
            f"/v2/zones/{zone['id']}/recordsets/{soa['id']}", headers=_headers(token)
        )
        assert response.status_code == 400

    def test_update_records_and_clear_ttl(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        rs = _create_recordset(
            token, zone["id"], "www.example.org.", "A", ["192.0.2.1"], ttl=60
        ).json()
        url = f"/v2/zones/{zone['id']}/recordsets/{rs['id']}"
        response = client.put(
            url, json={"records": ["192.0.2.9", "192.0.2.10"]}, headers=_headers(token)
        )
        assert response.status_code == 202
        assert response.json()["records"] == ["192.0.2.9", "192.0.2.10"]
        assert response.json()["ttl"] == 60
        response = client.put(url, json={"ttl": None}, headers=_headers(token))
        assert response.json()["ttl"] is None

    def test_delete_recordset(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        rs = _create_recordset(token, zone["id"], "www.example.org.", "A", ["192.0.2.1"]).json()
        url = f"/v2/zones/{zone['id']}/recordsets/{rs['id']}"
        assert client.delete(url, headers=_headers(token)).status_code == 202
        assert client.get(url, headers=_headers(token)).status_code == 404

    def test_other_project_cannot_write_to_zone(self):
        zone = _create_zone(_token("dns-a"))
        response = _create_recordset(
            _token("dns-b"), zone["id"], "www.example.org.", "A", ["192.0.2.1"]
        )
        assert response.status_code == 404

    def test_cross_zone_list_filters(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        _create_recordset(token, zone["id"], "www.example.org.", "A", ["192.0.2.1"])
        _create_recordset(token, zone["id"], "api.example.org.", "A", ["192.0.2.2"])
        rsets = client.get("/v2/recordsets?type=A&data=192.0.2.2", headers=_headers(token)).json()[
            "recordsets"
        ]
        assert [rs["name"] for rs in rsets] == ["api.example.org."]


class TestFloatingIpDns:
    """Neutron's dns-integration with the Designate driver."""

    def _external_network_id(self) -> str:
        networks = neutron.get("/v2.0/networks?router:external=true").json()["networks"]
        return networks[0]["id"]

    def _create_fip(self, token: str, **attrs):
        return neutron.post(
            "/v2.0/floatingips",
            json={"floatingip": {"floating_network_id": self._external_network_id(), **attrs}},
            headers=_headers(token),
        )

    def test_floating_ip_publishes_a_record(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        response = self._create_fip(token, dns_name="app1", dns_domain="example.org.")
        assert response.status_code == 201, response.text
        fip = response.json()["floatingip"]
        assert fip["dns_name"] == "app1"
        assert fip["dns_domain"] == "example.org."
        rsets = client.get(
            f"/v2/zones/{zone['id']}/recordsets?name=app1.example.org.", headers=_headers(token)
        ).json()["recordsets"]
        assert [rs["records"] for rs in rsets] == [[fip["floating_ip_address"]]]

    def test_deleting_floating_ip_removes_record(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        fip = self._create_fip(token, dns_name="app1", dns_domain="example.org.").json()[
            "floatingip"
        ]
        assert (
            neutron.delete(f"/v2.0/floatingips/{fip['id']}", headers=_headers(token)).status_code
            == 204
        )
        rsets = client.get(
            f"/v2/zones/{zone['id']}/recordsets?type=A", headers=_headers(token)
        ).json()
        assert rsets["recordsets"] == []

    def test_unknown_domain_fails_the_create(self):
        token = _token("dns-a")
        response = self._create_fip(token, dns_name="app1", dns_domain="nowhere.org.")
        assert response.status_code == 404
        assert response.json()["NeutronError"]["type"] == "DNSDomainNotFound"
        assert neutron.get("/v2.0/floatingips", headers=_headers(token)).json()["floatingips"] == []

    def test_taken_name_is_409(self):
        token = _token("dns-a")
        _create_zone(token)
        assert (
            self._create_fip(token, dns_name="app1", dns_domain="example.org.").status_code == 201
        )
        response = self._create_fip(token, dns_name="app1", dns_domain="example.org.")
        assert response.status_code == 409
        assert response.json()["NeutronError"]["type"] == "DuplicateRecordSet"

    def test_name_without_domain_is_stored_unpublished(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        response = self._create_fip(token, dns_name="app1")
        assert response.status_code == 201
        rsets = client.get(
            f"/v2/zones/{zone['id']}/recordsets?type=A", headers=_headers(token)
        ).json()
        assert rsets["recordsets"] == []

    def test_domain_needs_trailing_dot(self):
        response = self._create_fip(_token("dns-a"), dns_name="app1", dns_domain="example.org")
        assert response.status_code == 400

    def test_dns_attributes_are_read_only_after_create(self):
        token = _token("dns-a")
        fip = self._create_fip(token).json()["floatingip"]
        response = neutron.put(
            f"/v2.0/floatingips/{fip['id']}",
            json={"floatingip": {"dns_name": "late"}},
            headers=_headers(token),
        )
        assert response.status_code == 400

    def test_deleting_the_record_unlinks_the_floating_ip(self):
        token = _token("dns-a")
        zone = _create_zone(token)
        fip = self._create_fip(token, dns_name="app1", dns_domain="example.org.").json()[
            "floatingip"
        ]
        rs = client.get(
            f"/v2/zones/{zone['id']}/recordsets?type=A", headers=_headers(token)
        ).json()["recordsets"][0]
        client.delete(f"/v2/zones/{zone['id']}/recordsets/{rs['id']}", headers=_headers(token))
        assert db.get_floating_ip(fip["id"]).dns_recordset_id is None


class TestZoneShares:
    """Designate shared zones: the target project may see the zone and manage
    recordsets of its own in it."""

    def _share(self, owner: str, zone_id: str, target: str):
        return client.post(
            f"/v2/zones/{zone_id}/shares",
            json={"target_project_id": target},
            headers=_headers(owner),
        )

    def _shared_zone(self):
        owner = _token("dns-owner")
        zone = _create_zone(owner, name="apps.example.org.")
        response = self._share(owner, zone["id"], "dns-target")
        assert response.status_code == 201, response.text
        return owner, _token("dns-target"), zone, response.json()

    def test_share_is_listed_and_zone_marked_shared(self):
        owner, _target, zone, share = self._shared_zone()
        assert share["project_id"] == "dns-owner"
        assert share["target_project_id"] == "dns-target"
        shares = client.get(f"/v2/zones/{zone['id']}/shares", headers=_headers(owner)).json()
        assert [sh["id"] for sh in shares["shared_zones"]] == [share["id"]]
        assert (
            client.get(f"/v2/zones/{zone['id']}", headers=_headers(owner)).json()["shared"] is True
        )

    def test_target_sees_the_zone(self):
        _owner, target, zone, _share = self._shared_zone()
        zones = client.get("/v2/zones", headers=_headers(target)).json()["zones"]
        assert [(z["id"], z["project_id"]) for z in zones] == [(zone["id"], "dns-owner")]

    def test_other_projects_do_not_see_the_zone(self):
        _owner, _target, zone, _share = self._shared_zone()
        response = client.get(f"/v2/zones/{zone['id']}", headers=_headers(_token("dns-other")))
        assert response.status_code == 404

    def test_target_creates_and_owns_recordsets(self):
        _owner, target, zone, _share = self._shared_zone()
        response = _create_recordset(
            target, zone["id"], "app1.apps.example.org.", "A", ["192.0.2.1"]
        )
        assert response.status_code == 202, response.text
        assert response.json()["project_id"] == "dns-target"
        rsets = client.get("/v2/recordsets?type=A", headers=_headers(target)).json()["recordsets"]
        assert [rs["name"] for rs in rsets] == ["app1.apps.example.org."]

    def test_target_cannot_change_the_owners_recordsets(self):
        owner, target, zone, _share = self._shared_zone()
        rs = _create_recordset(
            owner, zone["id"], "www.apps.example.org.", "A", ["192.0.2.1"]
        ).json()
        url = f"/v2/zones/{zone['id']}/recordsets/{rs['id']}"
        assert (
            client.put(url, json={"records": ["192.0.2.2"]}, headers=_headers(target)).status_code
            == 403
        )
        assert client.delete(url, headers=_headers(target)).status_code == 403

    def test_owner_may_change_the_targets_recordsets(self):
        owner, target, zone, _share = self._shared_zone()
        rs = _create_recordset(
            target, zone["id"], "app1.apps.example.org.", "A", ["192.0.2.1"]
        ).json()
        url = f"/v2/zones/{zone['id']}/recordsets/{rs['id']}"
        assert (
            client.put(url, json={"records": ["192.0.2.2"]}, headers=_headers(owner)).status_code
            == 202
        )

    def test_target_cannot_update_or_delete_the_zone(self):
        _owner, target, zone, _share = self._shared_zone()
        url = f"/v2/zones/{zone['id']}"
        assert client.patch(url, json={"ttl": 60}, headers=_headers(target)).status_code == 403
        assert client.delete(url, headers=_headers(target)).status_code == 403

    def test_target_cannot_share_further(self):
        _owner, target, zone, _share = self._shared_zone()
        assert self._share(target, zone["id"], "dns-other").status_code == 403

    def test_target_may_create_a_subzone(self):
        _owner, target, _zone, _share = self._shared_zone()
        _create_zone(target, name="team.apps.example.org.")

    def test_cannot_share_with_owner_or_twice(self):
        owner, _target, zone, _share = self._shared_zone()
        assert self._share(owner, zone["id"], "dns-owner").status_code == 400
        response = self._share(owner, zone["id"], "dns-target")
        assert response.status_code == 409
        assert response.json()["type"] == "duplicate_zone_share"

    def test_shared_zone_needs_delete_shares(self):
        owner, _target, zone, _share = self._shared_zone()
        url = f"/v2/zones/{zone['id']}"
        response = client.delete(url, headers=_headers(owner))
        assert response.status_code == 400
        assert response.json()["type"] == "zone_shared"
        response = client.delete(
            url, headers=_headers(owner, **{"X-Designate-Delete-Shares": "true"})
        )
        assert response.status_code == 202
        assert db.list_dns_zone_shares(zone["id"], all_projects=True) is None

    def test_unshare(self):
        owner, target, zone, share = self._shared_zone()
        url = f"/v2/zones/{zone['id']}/shares/{share['id']}"
        assert client.delete(url, headers=_headers(owner)).status_code == 204
        assert client.get(f"/v2/zones/{zone['id']}", headers=_headers(target)).status_code == 404
        assert (
            client.get(f"/v2/zones/{zone['id']}", headers=_headers(owner)).json()["shared"] is False
        )

    def test_unshare_refused_while_target_has_recordsets(self):
        owner, target, zone, share = self._shared_zone()
        _create_recordset(target, zone["id"], "app1.apps.example.org.", "A", ["192.0.2.1"])
        response = client.delete(
            f"/v2/zones/{zone['id']}/shares/{share['id']}", headers=_headers(owner)
        )
        assert response.status_code == 400
        assert response.json()["type"] == "zone_share_has_recordsets"
