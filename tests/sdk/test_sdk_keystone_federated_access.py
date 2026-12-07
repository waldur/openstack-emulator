"""Keystone federation fidelity, driven through python-keystoneclient.

Waldur's OpenStack plugin mirrors project roles to federated users' Keystone
role assignments (waldur/waldur-mastermind#925) with python-keystoneclient. These
tests make the same calls against the emulator over HTTP and check the answers
against what upstream Keystone returns. Each expectation cites the Keystone
source it follows.
"""

import hashlib
from urllib.parse import quote

import pytest
from keystoneauth1 import session as ks_session
from keystoneauth1.exceptions.http import BadRequest, Conflict, Forbidden
from keystoneauth1.identity import v3
from keystoneclient import exceptions as ksc_exceptions
from keystoneclient.v3 import client as ks_client

from emulator.core.database import db
from emulator.core.presets.loader import PresetLoader

IDP = "keycloak"
PROTOCOL = "openid"
FEDERATED_DOMAIN = "keycloak-users"


@pytest.fixture
def keystone_url(emulator_servers):
    return emulator_servers.get_url("keystone") + "/v3"


@pytest.fixture
def admin(keystone_url):
    """An admin keystoneclient, as Waldur builds one from the service settings."""
    auth = v3.Password(
        auth_url=keystone_url,
        username="admin",
        password="s4l4dus",
        user_domain_id="default",
        project_name="admin",
        project_domain_id="default",
    )
    session = ks_session.Session(auth=auth)
    return ks_client.Client(session=session, endpoint_override=keystone_url)


@pytest.fixture
def federation(admin):
    """Keystone federation as a cloud behind Keycloak sets it up: a domain for
    the identity provider's users, the provider, an ephemeral mapping keyed on
    the email claim, and the OIDC protocol."""
    domain = admin.domains.create(name=FEDERATED_DOMAIN)
    admin.federation.identity_providers.create(id=IDP, domain_id=domain.id, enabled=True)
    admin.federation.mappings.create(
        mapping_id="email-ephemeral",
        rules=[
            {
                "local": [{"user": {"name": "{0}", "email": "{0}"}}],
                "remote": [{"type": "email"}],
            }
        ],
    )
    admin.federation.protocols.create(PROTOCOL, IDP, mapping="email-ephemeral")
    db.create_oidc_client(client_id="waldur", client_secret="secret")
    return domain


def _oidc_user(username, email):
    db.create_oidc_user(username=username, password="password", email=email)


def _federated_session(emulator_servers, username, project_id=None):
    """A keystoneauth session for a federated end user, as Horizon's WebSSO or
    ``openstack --os-auth-type v3oidcpassword`` gets one."""
    keystone = emulator_servers.get_url("keystone") + "/v3"
    kwargs = {}
    if project_id:
        kwargs["project_id"] = project_id
    auth = v3.OidcPassword(
        auth_url=keystone,
        identity_provider=IDP,
        protocol=PROTOCOL,
        client_id="waldur",
        client_secret="secret",
        discovery_endpoint=emulator_servers.get_url("oidc") + "/.well-known/openid-configuration",
        username=username,
        password="password",
        **kwargs,
    )
    return ks_session.Session(auth=auth)


def _shadow_id(domain_id, unique_id):
    """keystone/identity/shadow_backends/sql.py create_federated_user with the
    sha256 ID generator: the sorted values of domain_id, entity_type, local_id."""
    return hashlib.sha256(f"{domain_id}user{unique_id}".encode()).hexdigest()


class TestExactNameFilters:
    """Keystone matches ``name`` exactly; keystoneclient's find() relies on it."""

    def test_find_member_role_ignores_member_variants(self, admin):
        # The bootstrap data also has "Member" and "_member_".
        role = admin.roles.find(name="member")
        assert role.name == "member"

    def test_find_domain_and_user_by_exact_name(self, admin):
        domain = admin.domains.create(name="federated")
        admin.domains.create(name="federated-2")
        admin.users.create(name="alice", domain=domain)
        admin.users.create(name="alice2", domain=domain)

        assert admin.domains.find(name="federated").id == domain.id
        assert [u.name for u in admin.users.list(domain=domain, name="alice")] == ["alice"]


class TestRoleAssignmentNames:
    """``include_names`` (keystone/assignment/core.py
    _get_names_from_role_assignments, keystone/api/role_assignments.py)."""

    def test_user_assignment_carries_names(self, admin):
        domain = admin.domains.create(name="names")
        project = admin.projects.create(name="tenant", domain=domain)
        user = admin.users.create(name="carol", domain=domain)
        member = admin.roles.find(name="member")
        admin.roles.grant(member, user=user, project=project)

        [assignment] = admin.role_assignments.list(project=project, include_names=True)

        assert assignment.user == {
            "id": user.id,
            "name": "carol",
            "domain": {"id": domain.id, "name": "names"},
        }
        assert assignment.role == {"id": member.id, "name": "member"}
        assert assignment.scope == {
            "project": {
                "id": project.id,
                "name": "tenant",
                "domain": {"id": domain.id, "name": "names"},
            }
        }
        assert assignment.links["assignment"].endswith(
            f"/v3/projects/{project.id}/users/{user.id}/roles/{member.id}"
        )

    def test_group_assignment_carries_names(self, admin):
        project = admin.projects.create(name="tenant", domain="default")
        group = admin.groups.create(name="hpc", domain="default")
        reader = admin.roles.find(name="reader")
        admin.roles.grant(reader, group=group, project=project)

        [assignment] = admin.role_assignments.list(project=project, include_names=True)

        assert assignment.group == {
            "id": group.id,
            "name": "hpc",
            "domain": {"id": "default", "name": "Default"},
        }

    def test_without_include_names_only_ids(self, admin):
        project = admin.projects.create(name="tenant", domain="default")
        user = admin.users.create(name="dave", domain="default")
        admin.roles.grant(admin.roles.find(name="member"), user=user, project=project)

        [assignment] = admin.role_assignments.list(project=project)

        assert assignment.user == {"id": user.id}
        assert assignment.scope == {"project": {"id": project.id}}

    def test_deleted_user_has_empty_names(self, admin):
        project = admin.projects.create(name="tenant", domain="default")
        user = admin.users.create(name="erin", domain="default")
        member = admin.roles.find(name="member")
        admin.roles.grant(member, user=user, project=project)
        # Keystone keeps assignments of users its identity backend no longer
        # returns (e.g. removed from LDAP or Keycloak); reproduce that state.
        del db._users[user.id]

        [assignment] = admin.role_assignments.list(project=project, include_names=True)

        assert assignment.user == {"id": user.id, "name": "", "domain": {"id": "", "name": ""}}


class TestEffectiveAssignments:
    """``effective`` (keystone/assignment/core.py _list_effective_role_assignments
    and add_implied_roles, formatted by role_assignments._format_entity)."""

    def test_group_grant_expands_to_members(self, admin):
        project = admin.projects.create(name="tenant", domain="default")
        group = admin.groups.create(name="hpc", domain="default")
        user = admin.users.create(name="frank", domain="default")
        admin.users.add_to_group(user, group)
        reader = admin.roles.find(name="reader")
        admin.roles.grant(reader, group=group, project=project)

        [assignment] = admin.role_assignments.list(project=project, effective=True)

        assert assignment.user == {"id": user.id}
        assert not hasattr(assignment, "group")
        assert assignment.links["membership"].endswith(f"/v3/groups/{group.id}/users/{user.id}")
        assert assignment.links["assignment"].endswith(
            f"/v3/projects/{project.id}/groups/{group.id}/roles/{reader.id}"
        )

    def test_implied_roles_follow_the_chain(self, admin):
        project = admin.projects.create(name="tenant", domain="default")
        user = admin.users.create(name="grace", domain="default")
        manager = admin.roles.find(name="manager")
        member = admin.roles.find(name="member")
        reader = admin.roles.find(name="reader")
        admin.roles.grant(manager, user=user, project=project)

        assignments = admin.role_assignments.list(user=user, project=project, effective=True)
        by_role = {a.role["id"]: a for a in assignments}

        assert set(by_role) == {manager.id, member.id, reader.id}
        assert "prior_role" not in by_role[manager.id].links
        # Keystone's quirks, kept: the assignment link ends with the prior
        # role, and prior_role names the two the other way round.
        implied = by_role[reader.id]
        assert implied.links["assignment"].endswith(
            f"/projects/{project.id}/users/{user.id}/roles/{member.id}"
        )
        assert implied.links["prior_role"].endswith(f"/prior_role/{reader.id}/implies/{member.id}")

    def test_role_filter_matches_implied_roles(self, admin):
        project = admin.projects.create(name="tenant", domain="default")
        user = admin.users.create(name="heidi", domain="default")
        admin.roles.grant(admin.roles.find(name="member"), user=user, project=project)
        reader = admin.roles.find(name="reader")

        assert len(admin.role_assignments.list(project=project, role=reader, effective=True)) == 1
        assert admin.role_assignments.list(project=project, role=reader) == []

    def test_effective_with_group_filter_is_refused(self, admin):
        group = admin.groups.create(name="hpc", domain="default")
        with pytest.raises(BadRequest):
            admin.role_assignments.list(group=group, effective=True)


class TestImpliedRoles:
    """keystone/api/roles.py, keystone/api/role_inferences.py."""

    def test_bootstrap_chain(self, admin):
        names = {role.id: role.name for role in admin.roles.list()}
        chain = {
            (names[rule.prior_role["id"]], names[implied["id"]])
            for rule in admin.inference_rules.list_inference_roles()
            for implied in rule.implies
        }
        assert chain == {("admin", "manager"), ("manager", "member"), ("member", "reader")}

    def test_create_get_check_list_delete(self, admin):
        prior = admin.roles.create(name="operator")
        implied = admin.roles.find(name="reader")

        rule = admin.inference_rules.create(prior, implied)
        assert rule.prior_role["id"] == prior.id
        assert rule.implies["id"] == implied.id
        assert admin.inference_rules.get(prior, implied).implies["name"] == "reader"
        # HEAD answers 204; keystoneclient turns that into True.
        assert admin.inference_rules.check(prior, implied) is True
        assert [r["id"] for r in admin.inference_rules.list(prior).implies] == [implied.id]

        admin.inference_rules.delete(prior, implied)
        assert admin.inference_rules.list(prior).implies == []
        with pytest.raises(ksc_exceptions.NotFound):
            admin.inference_rules.get(prior, implied)

    def test_duplicate_rule_conflicts(self, admin):
        prior = admin.roles.create(name="operator")
        reader = admin.roles.find(name="reader")
        admin.inference_rules.create(prior, reader)
        with pytest.raises(Conflict):
            admin.inference_rules.create(prior, reader)

    def test_admin_cannot_be_implied(self, admin):
        prior = admin.roles.create(name="operator")
        with pytest.raises(Forbidden):
            admin.inference_rules.create(prior, admin.roles.find(name="admin"))

    def test_project_token_carries_implied_roles(self, admin, keystone_url):
        project = admin.projects.create(name="tenant", domain="default")
        user = admin.users.create(name="ivan", domain="default", password="pw")
        admin.roles.grant(admin.roles.find(name="manager"), user=user, project=project)

        auth = v3.Password(
            auth_url=keystone_url,
            username="ivan",
            password="pw",
            user_domain_id="default",
            project_id=project.id,
        )
        session = ks_session.Session(auth=auth)
        roles = session.auth.get_auth_ref(session).role_names

        assert sorted(roles) == ["manager", "member", "reader"]


class TestFederatedUsers:
    """Pre-provisioned federated users (Keystone since Ussuri) and shadow users."""

    def test_federated_attribute_round_trip_and_filters(self, admin, federation):
        federated = [
            {"idp_id": IDP, "protocols": [{"protocol_id": PROTOCOL, "unique_id": "sub-1"}]}
        ]
        user = admin.users.create(name="judy", domain=federation, federated=federated)
        admin.users.create(name="other", domain=federation)

        assert admin.users.get(user).federated == federated
        [found] = admin.users.list(idp_id=IDP, protocol_id=PROTOCOL, unique_id="sub-1")
        assert found.id == user.id
        # Keystone adds federated on GET of one user only.
        assert not hasattr(found, "federated")
        assert admin.users.list(idp_id=IDP, protocol_id=PROTOCOL, unique_id="sub-2") == []
        assert not hasattr(admin.users.get(admin.users.find(name="other")), "federated")

    def test_federated_needs_known_provider_and_protocol(self, admin, federation):
        with pytest.raises(BadRequest):
            admin.users.create(
                name="kim",
                domain=federation,
                federated=[
                    {"idp_id": "nope", "protocols": [{"protocol_id": PROTOCOL, "unique_id": "x"}]}
                ],
            )
        with pytest.raises(BadRequest):
            admin.users.create(
                name="kim",
                domain=federation,
                federated=[
                    {"idp_id": IDP, "protocols": [{"protocol_id": "saml2", "unique_id": "x"}]}
                ],
            )

    def test_update_replaces_federated(self, admin, federation):
        user = admin.users.create(
            name="leo",
            domain=federation,
            federated=[
                {"idp_id": IDP, "protocols": [{"protocol_id": PROTOCOL, "unique_id": "old"}]}
            ],
        )
        new = [{"idp_id": IDP, "protocols": [{"protocol_id": PROTOCOL, "unique_id": "new"}]}]

        admin.users.update(user, federated=new)

        assert admin.users.get(user).federated == new
        assert admin.users.list(idp_id=IDP, unique_id="old") == []

    def test_first_login_creates_shadow_user(self, admin, federation, emulator_servers):
        _oidc_user("mallory", "mallory@example.org")

        session = _federated_session(emulator_servers, "mallory")
        user_id = session.get_user_id()

        # validate_and_prepare_federated_user URL-quotes the unique ID.
        unique_id = quote("mallory@example.org")
        assert unique_id == "mallory%40example.org"
        assert user_id == _shadow_id(federation.id, unique_id)
        user = admin.users.get(user_id)
        assert user.domain_id == federation.id
        assert user.name == "mallory@example.org"
        [found] = admin.users.list(idp_id=IDP, protocol_id=PROTOCOL, unique_id=unique_id)
        assert found.id == user_id

        # A second login is the same user, not another one.
        assert _federated_session(emulator_servers, "mallory").get_user_id() == user_id

    def test_mapping_domain_wins_over_provider_domain(self, admin, federation, emulator_servers):
        other = admin.domains.create(name="mapped-domain")
        admin.federation.mappings.update(
            "email-ephemeral",
            rules=[
                {
                    "local": [{"user": {"name": "{0}", "domain": {"name": "mapped-domain"}}}],
                    "remote": [{"type": "email"}],
                }
            ],
        )
        _oidc_user("nina", "nina@example.org")

        user_id = _federated_session(emulator_servers, "nina").get_user_id()

        assert user_id == _shadow_id(other.id, quote("nina@example.org"))
        assert admin.users.get(user_id).domain_id == other.id

    def test_login_lands_on_pre_provisioned_user(self, admin, federation, emulator_servers):
        project = admin.projects.create(name="tenant", domain=federation)
        user = admin.users.create(
            name="olivia",
            domain=federation,
            federated=[
                {
                    "idp_id": IDP,
                    "protocols": [
                        {"protocol_id": PROTOCOL, "unique_id": quote("olivia@example.org")}
                    ],
                }
            ],
        )
        admin.roles.grant(admin.roles.find(name="member"), user=user, project=project)
        _oidc_user("olivia", "olivia@example.org")

        session = _federated_session(emulator_servers, "olivia", project_id=project.id)
        auth_ref = session.auth.get_auth_ref(session)

        assert auth_ref.user_id == user.id
        assert auth_ref.project_id == project.id
        assert sorted(auth_ref.role_names) == ["member", "reader"]

    def test_unquoted_unique_id_does_not_match(self, admin, federation, emulator_servers):
        """As in Keystone, the stored unique_id is compared with the quoted
        form, so an email stored as is never matches the login."""
        user = admin.users.create(
            name="pat",
            domain=federation,
            federated=[
                {
                    "idp_id": IDP,
                    "protocols": [{"protocol_id": PROTOCOL, "unique_id": "pat@example.org"}],
                }
            ],
        )
        _oidc_user("pat", "pat@example.org")

        assert _federated_session(emulator_servers, "pat").get_user_id() != user.id


class TestAuthProjects:
    """``GET /v3/auth/projects`` and ``/v3/auth/domains`` (keystone/api/auth.py)."""

    def test_federated_user_sees_granted_projects(self, admin, federation, emulator_servers):
        granted = admin.projects.create(name="granted", domain=federation)
        admin.projects.create(name="other", domain=federation)
        _oidc_user("quinn", "quinn@example.org")
        user_id = _federated_session(emulator_servers, "quinn").get_user_id()
        admin.roles.grant(admin.roles.find(name="member"), user=user_id, project=granted)

        client = ks_client.Client(session=_federated_session(emulator_servers, "quinn"))

        assert [p.id for p in client.auth.projects()] == [granted.id]
        assert client.auth.domains() == []

    def test_group_and_disabled_projects_count(self, admin, keystone_url):
        user = admin.users.create(name="rita", domain="default", password="pw")
        group = admin.groups.create(name="hpc", domain="default")
        admin.users.add_to_group(user, group)
        through_group = admin.projects.create(name="via-group", domain="default")
        disabled = admin.projects.create(name="disabled", domain="default", enabled=False)
        reader = admin.roles.find(name="reader")
        admin.roles.grant(reader, group=group, project=through_group)
        admin.roles.grant(reader, user=user, project=disabled)
        admin.roles.grant(reader, user=user, domain="default")

        auth = v3.Password(
            auth_url=keystone_url,
            username="rita",
            password="pw",
            user_domain_id="default",
            project_id=through_group.id,
        )
        client = ks_client.Client(
            session=ks_session.Session(auth=auth), endpoint_override=keystone_url
        )

        assert {p.id for p in client.auth.projects()} == {through_group.id, disabled.id}
        assert [d.id for d in client.auth.domains()] == ["default"]


class TestPresetUsers:
    """Standalone ``keystone.users`` in a preset."""

    def test_fixed_id_domain_federated_and_roles(self, admin):
        config = {
            "name": "federated-users",
            "keystone": {
                "domains": [FEDERATED_DOMAIN],
                "projects": [{"name": "tenant", "domain": FEDERATED_DOMAIN}],
                "users": [
                    {
                        # A Keycloak-backed identity driver's ID: the subject
                        # UUID without dashes.
                        "id": "0f2b8e3c4d5a46b7a8c9d0e1f2a3b4c5",
                        "name": "sam",
                        "domain": FEDERATED_DOMAIN,
                        "federated": [
                            {
                                "idp_id": IDP,
                                "protocols": [{"protocol_id": PROTOCOL, "unique_id": "sam-sub"}],
                            }
                        ],
                        "roles": [{"project": "tenant", "role": "member"}],
                    }
                ],
            },
        }
        result = PresetLoader(db).load_preset_from_dict(config)
        assert result.success, result.errors

        user = admin.users.get("0f2b8e3c4d5a46b7a8c9d0e1f2a3b4c5")
        assert user.name == "sam"
        assert user.domain_id == admin.domains.find(name=FEDERATED_DOMAIN).id
        assert user.federated[0]["protocols"][0]["unique_id"] == "sam-sub"
        project = admin.projects.find(name="tenant")
        [assignment] = admin.role_assignments.list(project=project, include_names=True)
        assert assignment.user["name"] == "sam"
        assert assignment.role["name"] == "member"
