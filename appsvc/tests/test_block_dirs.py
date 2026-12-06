from collections import OrderedDict

import pytest

from appsvc_blocks.dirs import (
    check_dirs_outside_sources,
    normalize_dirs,
)


SRC = {"back": {"git": "g", "target": "/var/www/app/back"},
       "front": {"git": "g", "target": "/var/www/app/front/"}}


def test_check_dirs_outside_sources_raises_naming_both_keys():
    entries = normalize_dirs({"logs": "/var/www/app/back/var/log"}, "u", "g")
    with pytest.raises(ValueError, match=r"dirs:logs.*sources:back.*onchanges: \[sources:back\]"):
        check_dirs_outside_sources(entries, SRC)
    ok = normalize_dirs({"logs": "/var/www/app/log", "sib": "/var/www/app/backend"}, "u", "g")
    check_dirs_outside_sources(ok, SRC)
    check_dirs_outside_sources(ok, None)


def test_normalize_dirs_string_shorthand_and_defaults():
    assert normalize_dirs({"s": "/var/lib/s"}, "u", "g") == [
        ("s", {"name": "/var/lib/s", "user": "u", "group": "g", "mode": "755", "makedirs": True})]


def test_normalize_dirs_full_entry_and_recurse_and_order():
    result = normalize_dirs(OrderedDict([
        ("z", "/z"),
        ("logs", {"name": "/l", "user": "x", "group": "y", "mode": "750",
                  "makedirs": False, "recurse": True}),
    ]), "u", "g")
    assert [k for k, _ in result] == ["z", "logs"]
    assert result[1][1] == {"name": "/l", "user": "x", "group": "y", "mode": "750",
                            "makedirs": False, "recurse": ["user", "group"]}


def test_normalize_dirs_empty_is_empty_list():
    assert normalize_dirs(None, "u", "g") == []
    assert normalize_dirs({}, "u", "g") == []


@pytest.mark.parametrize("dirs,match", [
    ({"bad key": "/x"}, "invalid key"),
    ({"a": "rel/x"}, "absolute"),
    ({"a": "~/x"}, "absolute"),
    ({"a": {"mode": "750"}}, "absolute"),
    ({"a": {"name": "/x", "owner": "u"}}, "owner"),
    ({"a": {"name": "/x", "mode": 750}}, "mode"),
    ({"a": 5}, "path string or a mapping"),
    (["/x"], "keyed map"),
])
def test_normalize_dirs_raises(dirs, match):
    with pytest.raises(ValueError, match=match):
        normalize_dirs(dirs, "u", "g")
