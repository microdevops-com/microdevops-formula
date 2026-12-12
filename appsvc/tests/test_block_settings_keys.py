"""A block's own settings reject unknown keys: a typo such
as `source_hahs` used to drop the setting silently (here: download
verification)."""
import pytest

from appsvc_blocks.fetch import fetch_source
from appsvc_blocks.user_ssh import user_and_ssh
from appsvc_blocks.venv import python_venv
from appsvc_lib.core import block_settings
from appsvc_lib.plan import Plan
from appsvc_lib.web import web_plan

from test_build import PLAIN, _build

SVC = {"source": "https://x.example/a.tar.gz", "source_hash": "sha256=" + "0" * 64, "tar": {},
       "executable": False}


def _fetch(svc):
    return lambda: fetch_source(Plan(), ["appsvc", "i"], {"type": "t", "install_dir": "/opt/i",
                                                          "user": {"name": "root"}, "svc": svc})


@pytest.mark.parametrize("run, where, bad", [
    (_fetch(dict(SVC, source_hahs="sha256=0")), "instance i: svc", "source_hahs"),
    (_fetch(dict(SVC, tar={"unpak": "x"})), "instance i: svc.tar", "unpak"),
    (_fetch(dict(SVC, move={"src": "/opt/i/a", "dest": "/opt/i/b"})), "instance i: svc.move", "dest"),
    (lambda: python_venv(Plan(), ["appsvc", "i"], {"venv": {"manag": True}}), "instance i: venv", "manag"),
    (lambda: web_plan({"nginx": {"vhost": {}}}, "i", {"nginx"}), "instance i: nginx", "vhost"),
    (lambda: web_plan({"php_fpm": {"pool": {}}}, "i", {"php_fpm"}), "instance i: php_fpm", "pool"),
    (lambda: user_and_ssh(Plan(), ["appsvc", "i"], {"user": {"name": "app", "manage": True},
                                                    "ssh": {"key": {}}}), "instance i: ssh", "key"),
    (lambda: user_and_ssh(Plan(), ["appsvc", "i"], {"user": {"name": "app", "manage": True},
                                                    "ssh": {"known_hosts": {"host": []}}}),
     "instance i: ssh.known_hosts", "host"),
    (lambda: web_plan({"logrotate": {"manage": False, "typo": 1}}, "i", {"logrotate"}),
     "instance i: logrotate", "typo"),
])
def test_unknown_block_keys_fail_naming_the_block(run, where, bad):
    with pytest.raises(ValueError, match=r"^{}: unknown key\(s\) {} - allowed: ".format(where, bad)):
        run()


def test_the_review_example_fails_the_whole_render():
    with pytest.raises(ValueError, match="svc: unknown key.s. source_hahs"):
        _build({"instances": {"x": dict(PLAIN, install_dir="/opt/x", svc={
            "source": "https://x.example/tool", "source_hahs": "sha256=" + "0" * 64})}})


def test_block_settings_shapes():
    assert block_settings(None, "w", ("a",)) == {}
    assert block_settings({"a": 1}, "w", ("a",)) == {"a": 1}
    with pytest.raises(ValueError, match="^w: must be a mapping, got 'x'"):
        block_settings("x", "w", ("a",))


@pytest.mark.parametrize("override", [
    {"logrotate": True},
    {"user": ["bad"]},
    {"config": ["bad"]},
    {"sources": ["bad"]},
    {"commands": ["bad"]},
    {"svc": ["bad"]},
    {"venv": ["bad"]},
    {"user": {"manage": True, "name": "app", "groups": "wheel"}},
    {"user": {"manage": True, "name": "app"}, "ssh": {"keys": ["bad"]}},
    {"user": {"manage": True, "name": "app"}, "ssh": {"authorized_keys": "bad"}},
    {"user": {"manage": True, "name": "app"}, "ssh": {"config": ["bad"]}},
    {"user": {"manage": True, "name": "app"}, "ssh": {"known_hosts": {"hosts": "bad"}}},
    {"install_dir": {"name": "/opt/x", "user": "root", "group": "root"},
     "svc": {"source": "salt://x/y.py", "data_dirs": "/opt/x/data"}},
])
def test_wrong_section_types_raise_value_error(override):
    with pytest.raises(ValueError):
        _build({"instances": {"x": dict(PLAIN, **override)}})


def test_null_optional_sections_and_subkeys_are_empty():
    _build({"instances": {"x": dict(
        PLAIN,
        install_dir={"name": "/opt/x", "user": "root", "group": "root"},
        config=None, sources=None, commands=None,
        user={"manage": True, "name": "app", "groups": None,
              "home": {"name": "/opt", "user": "root", "group": "root", "mode": "755"}},
        ssh={"keys": None, "authorized_keys": None, "config": None, "known_hosts": None},
        svc={"source": "salt://x/y.py", "data_dirs": None},
    )}})


@pytest.mark.parametrize("bad_mode", [384, "abc", "0644\n", "755\nuser = root"])
@pytest.mark.parametrize("case", [
    lambda m: {"config": {"c": {"name": "/etc/c", "contents": "x", "mode": m}}},
    lambda m: {"install_dir": {"name": "/opt/x", "user": "root", "group": "root"},
               "svc": {"source": "salt://x/y.py", "mode": m}},
    lambda m: {"dirs": {"d": {"name": "/opt/d", "mode": m}}},
    lambda m: {"tools": {"t": {"source": "https://x/t", "mode": m}}},
    lambda m: {"php_fpm": {"pools": {"p": {"version": "8.3", "listen_mode": m}}}},
    lambda m: {"logrotate": {"mode": m}},
])
def test_every_mode_key_requires_quoted_octal(case, bad_mode):
    with pytest.raises(ValueError, match="quoted octal"):
        _build({"instances": {"x": dict(PLAIN, **case(bad_mode))}})


@pytest.mark.parametrize("mode", ["2750", "1777", "3770", "0750"])
def test_dir_modes_allow_four_digit_special_bits(mode):
    _build({"instances": {"x": dict(
        PLAIN,
        install_dir={"name": "/opt/x", "mode": mode},
        user={"manage": True, "name": "app", "home": {"name": "/home/app", "mode": mode}},
        dirs={"d": {"name": "/opt/d", "mode": mode}},
    )}})


@pytest.mark.parametrize("case", [
    lambda: {"config": {"c": {"name": "/etc/c", "contents": "x", "mode": "4755"}}},
    lambda: {"install_dir": {"name": "/opt/x", "user": "root", "group": "root"},
             "svc": {"source": "salt://x/y.py", "mode": "4755"}},
    lambda: {"tools": {"t": {"source": "https://x/t", "mode": "4755"}}},
    lambda: {"php_fpm": {"pools": {"p": {"version": "8.3", "listen_mode": "2660"}}}},
    lambda: {"logrotate": {"mode": "2640"}},
])
def test_file_and_socket_modes_reject_special_bits(case):
    with pytest.raises(ValueError, match="quoted octal"):
        _build({"instances": {"x": dict(PLAIN, **case())}})


def test_runtimes_unknown_key_and_profile_error_formatting():
    with pytest.raises(ValueError, match=r"instance x: nvm: unknown key\(s\) bogus"):
        _build({"instances": {"x": dict(PLAIN, nvm={"bogus": 1})}})
    with pytest.raises(ValueError, match=r"shell_env:profile must be a path string or false"):
        _build({"instances": {"x": dict(PLAIN, shell_env={"profile": 123})}})
