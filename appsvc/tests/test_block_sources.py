import pytest

from appsvc_blocks.sources import (
    git_source_state,
)


def test_git_source_state_latest_minimal_as_root_omits_user():
    fn, kw = git_source_state("b", {"git": "g@h:r.git", "target": "/srv/b"}, "root")
    assert fn == "latest"
    assert kw == {"name": "g@h:r.git", "target": "/srv/b"}   # force_reset NOT defaulted


def test_git_source_state_latest_passes_only_present_optionals_and_user():
    fn, kw = git_source_state("b", {
        "git": "u", "target": "/srv/b", "branch": "main", "rev": "v1", "identity": "/k",
        "depth": 1, "submodules": True, "force_reset": True, "force_checkout": False,
        "force_clone": True, "force_fetch": False}, "releaser")
    assert fn == "latest"
    assert kw == {"name": "u", "target": "/srv/b", "user": "releaser", "branch": "main",
                  "rev": "v1", "identity": "/k", "depth": 1, "submodules": True,
                  "force_reset": True, "force_checkout": False, "force_clone": True,
                  "force_fetch": False}


def test_git_source_state_once_uses_cloned_with_branch_identity_only():
    fn, kw = git_source_state("b", {"git": "u", "target": "/srv/b", "once": True,
                                    "branch": "m", "identity": "/k"}, "releaser")
    assert fn == "cloned"
    assert kw == {"name": "u", "target": "/srv/b", "user": "releaser", "branch": "m", "identity": "/k"}
    assert "once" not in kw


def test_git_source_state_once_false_is_latest():
    assert git_source_state("b", {"git": "u", "target": "/srv/t", "once": False}, "root")[0] == "latest"


@pytest.mark.parametrize("source,match", [
    ({"target": "/srv/b"}, "git"),
    ({"git": "", "target": "/srv/b"}, "git"),
    ({"git": "u"}, "target"),
    ({"git": "u", "target": "~/b"}, "target"),
    ({"git": "u", "target": "{home}/b"}, "target"),
    ({"git": "u", "target": "rel/b"}, "target"),
    ({"git": "u", "target": "/srv/b", "bogus": 1}, "bogus"),
    ({"git": "u", "target": "/srv/b", "once": True, "rev": "x"}, "rev"),
    ({"git": "u", "target": "/srv/b", "once": True, "force_reset": False}, "force_reset"),
    ({"git": "u", "target": "/srv/b", "once": True, "depth": 1}, "depth"),
    ("not-a-dict", "mapping"),
])
def test_git_source_state_raises_naming_the_problem(source, match):
    with pytest.raises(ValueError, match=match):
        git_source_state("b", source, "root")


def test_git_source_state_error_names_source_key_and_rejects_bad_key():
    with pytest.raises(ValueError, match="sources:backend"):
        git_source_state("backend", {"git": "u"}, "root")
    with pytest.raises(ValueError, match="invalid key"):
        git_source_state("bad key", {"git": "u", "target": "/x"}, "root")
