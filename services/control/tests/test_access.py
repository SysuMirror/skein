"""The permission matrix: every cell is pinned, and only here."""

import pytest

from skein import access

ALL_CONSOLE = tuple(access.ROLE_GRANTS)


def test_roles_are_ordered():
    assert access.rank(access.MEMBER) < access.rank(access.ADMIN) < access.rank(access.OWNER)
    assert access.rank(None) < access.rank(access.MEMBER)
    assert access.rank("nonsense") < 0


@pytest.mark.parametrize("permission", ALL_CONSOLE)
def test_higher_roles_inherit_every_lower_permission(permission):
    minimum = access.ROLE_GRANTS[permission]
    for role in access.ROLES:
        expected = access.rank(role) >= access.rank(minimum)
        assert access.allows(access.SESSION, role, permission) is expected


def test_member_can_read_only():
    assert set(access.permissions_of(access.SESSION, access.MEMBER)) == {
        access.READ,
        access.TICKET_FILE,
    }


def test_admin_can_operate_and_manage_connectors():
    assert access.allows(access.SESSION, access.ADMIN, access.TICKET_OPERATE)
    assert access.allows(access.SESSION, access.ADMIN, access.CONNECTOR_MANAGE)
    assert access.allows(access.SESSION, access.ADMIN, access.NODE_MANAGE)
    assert not access.allows(access.SESSION, access.MEMBER, access.NODE_MANAGE)
    assert access.allows(access.MACHINE, None, access.NODE_MANAGE)


def test_binding_and_incident_management_are_admin_actions():
    for permission in (access.BINDING_MANAGE, access.INCIDENT_MANAGE):
        assert access.ROLE_GRANTS[permission] == access.ADMIN
        assert access.allows(access.SESSION, access.ADMIN, permission)
        assert access.allows(access.SESSION, access.OWNER, permission)
        assert not access.allows(access.SESSION, access.MEMBER, permission)
        # Machines may run the plumbing; only the human-only actions stay closed.
        assert access.allows(access.MACHINE, None, permission)


def test_recovery_and_pr_review_are_human_only():
    for permission in (access.RECOVERY_OPERATE, access.PR_REVIEW):
        assert access.ROLE_GRANTS[permission] == access.ADMIN
        assert access.allows(access.SESSION, access.ADMIN, permission)
        assert access.allows(access.SESSION, access.OWNER, permission)
        assert not access.allows(access.SESSION, access.MEMBER, permission)
        assert not access.allows(access.MACHINE, None, permission)


def test_owner_has_everything():
    for permission in ALL_CONSOLE:
        assert access.allows(access.SESSION, access.OWNER, permission)


def test_machine_cannot_review_or_chat():
    for permission in ALL_CONSOLE:
        expected = permission not in access.HUMAN_ONLY
        assert access.allows(access.MACHINE, None, permission) is expected
    assert access.HUMAN_ONLY == {
        access.TICKET_REVIEW,
        access.ROUTER_CHAT,
        access.RECOVERY_OPERATE,
        access.PR_REVIEW,
    }


def test_connector_only_reaches_the_public_api():
    for permission in access.CONNECTOR_GRANTS:
        assert access.allows(access.CONNECTOR, None, permission)
    for permission in ALL_CONSOLE:
        assert not access.allows(access.CONNECTOR, None, permission)
    assert not access.allows(access.MACHINE, None, access.API_TRIGGER_CREATE)
    assert not access.allows(access.SESSION, access.OWNER, access.API_TRIGGER_CREATE)


def test_unknown_kind_or_permission_is_denied():
    assert access.allows("root", access.OWNER, access.READ) is False
    assert access.allows(access.SESSION, access.OWNER, "god.mode") is False
    assert access.allows(access.MACHINE, None, access.API_TRIGGER_CREATE) is False


def test_check_raises_for_denied():
    with pytest.raises(access.NotAllowed):
        access.check(access.SESSION, access.MEMBER, access.TICKET_OPERATE)
    access.check(access.SESSION, access.MEMBER, access.READ)


def test_every_permission_has_a_description():
    assert set(access.DESCRIPTIONS) == set(access.ROLE_GRANTS)


def test_matrix_cells_match_role_grants():
    for role in access.ROLES:
        assert access.allows(access.SESSION, role, access.READ)
    assert access.allows(access.MACHINE, None, access.READ)
    for permission in (access.TICKET_REVIEW, access.ROUTER_CHAT):
        assert access.ROLE_GRANTS[permission] == access.ADMIN
        assert not access.allows(access.SESSION, access.MEMBER, permission)
        assert access.allows(access.SESSION, access.ADMIN, permission)
        assert access.allows(access.SESSION, access.OWNER, permission)
        assert not access.allows(access.MACHINE, None, permission)
        assert permission in access.HUMAN_ONLY
