import pytest

from skein import scope


def test_an_empty_scope_places_no_restriction():
    for raw in (None, {}, {"allow": [], "deny": []}, '{"allow": []}', "not json"):
        rules = scope.load(raw)
        assert scope.restricted(rules) is False
        view = scope.evaluate(rules, ["anything/at/all.py"])
        assert view == {
            "restricted": False,
            "ok": True,
            "violations": [],
            "unverified": False,
            "files": 0,
        }
        assert scope.describe(rules) == ""


def test_allow_lists_restrict_changes_to_matching_paths():
    rules = scope.normalize({"allow": ["backend/**", "docs/"]})
    view = scope.evaluate(rules, ["backend/app.py", "backend/sub/db.py", "docs/a.md"])
    assert view["ok"] is True and view["violations"] == []
    assert view["files"] == 3

    out = scope.evaluate(rules, ["backend/app.py", "frontend/src/App.tsx", "README.md"])
    assert out["ok"] is False
    assert out["violations"] == ["README.md", "frontend/src/App.tsx"]


def test_deny_wins_over_allow_and_a_bare_directory_covers_its_subtree():
    rules = scope.normalize({"allow": ["backend/**"], "deny": ["backend/migrations", "*.lock"]})
    view = scope.evaluate(
        rules,
        ["backend/app.py", "backend/migrations/001.sql", "backend/deep/x.py", "poetry.lock"],
    )
    assert view["violations"] == ["backend/migrations/001.sql", "poetry.lock"]


def test_a_missing_file_list_cannot_be_verified_against_a_restricted_scope():
    rules = scope.normalize({"deny": ["frontend"]})
    view = scope.evaluate(rules, None)
    assert view == {
        "restricted": True,
        "ok": False,
        "violations": [],
        "unverified": True,
        "files": 0,
    }
    # An empty list is a real report: no files changed, nothing out of scope.
    assert scope.evaluate(rules, [])["ok"] is True


@pytest.mark.parametrize(
    "raw",
    [
        ["frontend"],
        {"allow": "frontend"},
        {"allow": [1]},
        {"allow": ["a"], "include": ["b"]},
    ],
)
def test_bad_scope_shapes_are_rejected(raw):
    with pytest.raises((TypeError, ValueError)):
        scope.normalize(raw)


def test_normalize_cleans_paths_and_bounds_the_lists():
    rules = scope.normalize({"allow": ["./src\\api/", " src/api ", "", "/docs/"]})
    assert rules == {"allow": ["src/api", "docs"], "deny": []}
    many = scope.normalize({"deny": [f"dir{i}/" for i in range(scope.LIST_LIMIT + 5)]})
    assert len(many["deny"]) == scope.LIST_LIMIT
    assert scope.describe(rules) == "allowed: src/api, docs"
