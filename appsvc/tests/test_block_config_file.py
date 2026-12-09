import json

import pytest
import yaml

from appsvc_blocks.config_file import (
    check_config,
    config_files,
    render_config,
)


def test_render_config_yaml_round_trips():
    rendered = render_config({"a": {"b": 1}}, "yaml")
    assert yaml.safe_load(rendered) == {"a": {"b": 1}}


def test_render_config_json_round_trips():
    rendered = render_config({"a": {"b": 1}}, "json")
    assert json.loads(rendered) == {"a": {"b": 1}}
    assert rendered.endswith("\n")


def test_render_config_ini_renders_sections_and_stringifies_values():
    rendered = render_config({"server": {"http_port": 3000}}, "ini")
    assert "[server]" in rendered
    assert "http_port = 3000" in rendered


def test_render_config_ini_preserves_key_case():
    # configparser lowercases option names by default - _render_ini must not.
    rendered = render_config({"section": {"MixedCaseKey": "x"}}, "ini")
    assert "MixedCaseKey = x" in rendered


def test_render_config_ini_allows_percent_in_values():
    # a literal % (e.g. a time format) must not be parsed as interpolation.
    rendered = render_config({"log": {"fmt": "%Y-%m-%d"}}, "ini")
    assert "fmt = %Y-%m-%d" in rendered


def test_render_config_ini_rejects_deeper_nesting():
    with pytest.raises(ValueError):
        render_config({"a": {"b": {"c": 1}}}, "ini")


def test_render_config_ini_rejects_non_mapping():
    with pytest.raises(ValueError):
        render_config(["x"], "ini")


def test_render_config_unknown_format_raises():
    with pytest.raises(ValueError):
        render_config({}, "toml")


def test_render_config_defaults_to_yaml():
    assert render_config({"a": 1}) == render_config({"a": 1}, "yaml")


# --- entry shape --------------------------------------------------------------

@pytest.mark.parametrize("item,error", [
    (None, "config:app.yml: must be a mapping"),
    ({"contents": "x"}, "config:app.yml: `name` is required"),
    ({"name": "/etc/app.yml"}, "config:app.yml: set exactly one of `contents` and `source`"),
    ({"name": "/etc/app.yml", "contents": "x", "source": "salt://x"}, "exactly one"),
    ({"name": "/etc/app.yml", "contens": "x"}, "config:app.yml: unknown key\\(s\\) contens"),
    # a string is truthy for file.managed: "false" would print the diff, secrets included
    ({"name": "/etc/app.yml", "contents": "x", "show_changes": "false"},
     "config:app.yml: `show_changes` must be true or false \\(a boolean\\), got 'false'"),
    ({"name": "/etc/app.yml", "contents": "x", "show_changes": 0}, "`show_changes` must be true or false"),
    ({"name": "/etc/app.yml", "contents": "x", "require": "svc"},
     "config:app.yml: `require` must be a list of: svc, got 'svc'"),
    ({"name": "/etc/app.yml", "contents": "x", "require": ["sources:backend"]}, "`require` must be a list of: svc"),
])
def test_malformed_config_entry_fails_loud(item, error):
    from appsvc_lib.plan import Plan
    with pytest.raises(ValueError, match=error):
        config_files(Plan(), ["appsvc", "i"], {"config": {"app.yml": item}})


def test_config_entry_forms_that_stay_valid():
    check_config("a", {"name": "/a", "contents": ""})          # an explicitly empty file
    check_config("b", {"name": "/b", "source": "salt://b", "template": "jinja", "user": "u", "group": "g",
                       "mode": "640", "makedirs": False})
    check_config("c", {"name": "/c", "contents": {"k": 1}, "format": "json"})
    check_config("d", {"name": "/d", "contents": "x", "show_changes": False})
    check_config("e", {"name": "/e", "contents": "x", "show_changes": True})
    check_config("f", {"name": "/f", "contents": "x", "require": ["svc"]})
    check_config("g", {"name": "/g", "contents": "x", "require": []})
