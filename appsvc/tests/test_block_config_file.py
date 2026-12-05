import json

import pytest
import yaml

from appsvc_blocks.config_file import (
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
