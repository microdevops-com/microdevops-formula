from collections import OrderedDict

import pytest

from appsvc_blocks.commands import (
    check_command,
    parse_onchanges,
    resolve_onchanges,
    select_commands,
)


def test_select_commands_filters_by_phase_and_defaults_to_post():
    commands = OrderedDict([
        ("setup", {"cmd": "setup", "phase": "pre"}),
        ("api", {"cmd": "api"}),
    ])
    assert select_commands(commands, "pre", {}) == [("setup", commands["setup"])]
    assert select_commands(commands, "post", {}) == [("api", commands["api"])]


def test_select_commands_when_set_skips_missing_or_falsy_and_includes_truthy():
    commands = OrderedDict([
        ("reset", {"cmd": "reset", "when_set": "admin_password"}),
    ])
    assert select_commands(commands, "post", {}) == []
    assert select_commands(commands, "post", {"vars": {"admin_password": ""}}) == []
    assert select_commands(commands, "post", {"vars": {"admin_password": "secret"}}) == [("reset", commands["reset"])]
    # a top-level key no longer counts: when_set names a var
    assert select_commands(commands, "post", {"admin_password": "secret"}) == []


@pytest.mark.parametrize("item,error", [
    ("echo bad", "commands:x: must be a mapping"),
    (None, "commands:x: must be a mapping"),
    ({"phase": "post"}, "commands:x: `cmd` must be a non-empty string"),
    ({"cmd": "  "}, "commands:x: `cmd` must be a non-empty string"),
    ({"cmd": "migrate", "phase": "before"}, "commands:x: `phase` must be pre or post, got 'before'"),
    ({"cmd": "migrate", "unles": "test -f x"}, "commands:x: unknown key\\(s\\) unles"),
])
def test_malformed_command_fails_loud_in_either_pass(item, error):
    # Before, each of these silently vanished from the apply.
    commands = OrderedDict([("good", {"cmd": "echo good"}), ("x", item)])
    for phase in ("pre", "post"):
        with pytest.raises(ValueError, match=error):
            select_commands(commands, phase, {})


def test_gated_command_is_validated_but_not_selected():
    gated = {"cmd": "seed", "when_set": "seed_enabled"}
    assert select_commands({"seed": gated}, "post", {}) == []
    with pytest.raises(ValueError, match="phase"):
        select_commands({"seed": dict(gated, phase="later")}, "post", {})
    assert select_commands({}, "post", {}) == [] and select_commands(None, "pre", {}) == []


def test_every_documented_command_key_is_accepted():
    check_command("x", {"cmd": "c", "phase": "pre", "when_set": "v", "onchanges": ["sources"], "cwd": "/",
                        "runas": "root", "unless": "u", "onlyif": "o", "stdin": "s", "env": [],
                        "output_loglevel": "quiet"})


def test_select_commands_preserves_declaration_order():
    commands = OrderedDict([
        ("first", {"cmd": "1"}),
        ("second", {"cmd": "2"}),
        ("third", {"cmd": "3"}),
    ])
    assert [name for name, _ in select_commands(commands, "post", {})] == ["first", "second", "third"]


def test_parse_onchanges_key_and_whole_block():
    assert parse_onchanges(["sources:backend", "sources"]) == [("sources", "backend"), ("sources", None)]


@pytest.mark.parametrize("spec,match", [
    ("sources:backend", "must be a list"),
    (None, "must be a list"),
    ([], "empty"),
    (["dirs:x"], "unknown block.*sources"),
    (["nonsense"], "unknown block"),
    (["sources:"], "empty key"),
    ([5], "string"),
])
def test_parse_onchanges_raises(spec, match):
    with pytest.raises(ValueError, match=match):
        parse_onchanges(spec)


def test_resolve_onchanges_per_key_and_all():
    refs = {"sources": {"a": "REF_A", "b": "REF_B"}}
    assert resolve_onchanges("c", ["sources:b"], refs) == ["REF_B"]
    assert resolve_onchanges("c", ["sources"], refs) == ["REF_A", "REF_B"]
    assert resolve_onchanges("c", ["sources:a", "sources"], refs) == ["REF_A", "REF_B"]


def test_resolve_onchanges_unknown_key_and_empty_resolution_raise():
    with pytest.raises(ValueError, match="sources:nope"):
        resolve_onchanges("c", ["sources:nope"], {"sources": {"a": "R"}})
    with pytest.raises(ValueError, match="never run"):
        resolve_onchanges("c", ["sources"], {"sources": {}})
    with pytest.raises(ValueError, match="never run"):
        resolve_onchanges("c", ["sources"], None)


def test_resolve_onchanges_on_skipped_block_means_skip_the_command():
    # appsvc:filter block: without sources - the source states are not in the
    # run, so they cannot change; still validated (a typo still fails).
    assert resolve_onchanges("c", ["sources:back"], {"sources": {}}, skipped={"sources"}) is None
    with pytest.raises(ValueError, match="unknown block"):
        resolve_onchanges("c", ["sourcez:back"], {}, skipped={"sources"})


def test_select_commands_keeps_onchanges_entries_in_order():
    commands = OrderedDict([
        ("a", {"cmd": "a", "phase": "pre", "onchanges": ["sources:x"]}),
        ("b", {"cmd": "b", "phase": "pre"}),
        ("c", {"cmd": "c", "phase": "pre", "onchanges": ["sources"]}),
    ])
    assert [n for n, _ in select_commands(commands, "pre", {})] == ["a", "b", "c"]
    assert select_commands(commands, "pre", {})[0][1]["onchanges"] == ["sources:x"]
