"""The permission matrix: every cell is pinned, and only here."""

import pytest

from skein import access

ALL_GRANTS = tuple(access.ROLE_GRANTS)


def test_roles_are_ordered():
    assert access.rank(access.MEMBER) < access.rank(access.ADMIN) < access.rank(access.OWNER)
    assert access.rank(None) < access.rank(access.MEMBER)
    assert access.rank("nonsense") < 0


@pytest.mark.parametrize("permission", ALL_GRANTS)
def test_higher_roles_inherit_every_lower_permission(permission):
    minimum = access.ROLE_GRANTS[permission]
    for role in access.ROLES:
        expected = access.rank(role) >= access.rank(minimum)
        assert access.allows(access.SESSION, role, permission) is expected


def test_member_can_read_and_file_work_only():
    assert set(access.permissions_of(access.SESSION, access.MEMBER)) == {
        access.READ,
        access.WORK_FILE,
    }


def test_admin_operates_reviews_chats_and_manages_memory():
    for permission in (
        access.WORK_OPERATE,
        access.WORK_REVIEW,
        access.AGENT_CHAT,
        access.MEMORY_MANAGE,
    ):
        assert access.ROLE_GRANTS[permission] == access.ADMIN
        assert access.allows(access.SESSION, access.ADMIN, permission)
        assert access.allows(access.SESSION, access.OWNER, permission)
        assert not access.allows(access.SESSION, access.MEMBER, permission)


def test_owner_has_everything():
    for permission in ALL_GRANTS:
        assert access.allows(access.SESSION, access.OWNER, permission)


def test_machine_cannot_review_or_chat():
    for permission in ALL_GRANTS:
        expected = permission not in access.HUMAN_ONLY
        assert access.allows(access.MACHINE, None, permission) is expected
    assert access.HUMAN_ONLY == {
        access.WORK_REVIEW, access.AGENT_CHAT, access.PROJECT_MANAGE, access.PROJECT_LOGS,
    }


def test_unknown_kind_or_permission_is_denied():
    assert access.allows("root", access.OWNER, access.READ) is False
    assert access.allows(access.SESSION, access.OWNER, "god.mode") is False


def test_check_raises_for_denied():
    with pytest.raises(access.NotAllowed):
        access.check(access.SESSION, access.MEMBER, access.WORK_OPERATE)
    access.check(access.SESSION, access.MEMBER, access.READ)


def test_every_permission_has_a_description():
    assert set(access.DESCRIPTIONS) == set(access.ROLE_GRANTS) | {access.FEEDBACK_FILE}


def test_feedback_permission_is_exclusive_to_the_collector():
    assert access.permissions_of(access.COLLECTOR, None) == [access.FEEDBACK_FILE]
    for kind in (access.MACHINE, access.SESSION):
        assert not access.allows(kind, access.OWNER, access.FEEDBACK_FILE)


def test_matrix_cells_match_role_grants():
    for role in access.ROLES:
        assert access.allows(access.SESSION, role, access.READ)
    assert access.allows(access.MACHINE, None, access.READ)
    for permission in (access.WORK_REVIEW, access.AGENT_CHAT):
        assert access.ROLE_GRANTS[permission] == access.ADMIN
        assert not access.allows(access.SESSION, access.MEMBER, permission)
        assert access.allows(access.SESSION, access.ADMIN, permission)
        assert access.allows(access.SESSION, access.OWNER, permission)
        assert not access.allows(access.MACHINE, None, permission)
        assert permission in access.HUMAN_ONLY
