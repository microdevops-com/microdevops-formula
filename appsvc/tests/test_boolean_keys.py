"""Every appsvc boolean key takes a real bool: a quoted "false" or a {var}
placeholder (a string) would count as true by truthiness."""
import pytest

from appsvc_blocks.config_file import config_files
from appsvc_blocks.cron import normalize_cron
from appsvc_blocks.dirs import normalize_dirs
from appsvc_blocks.fetch import fetch_source
from appsvc_blocks.sources import git_source_state
from appsvc_blocks.user_ssh import user_and_ssh
from appsvc_blocks.venv import python_venv
from appsvc_lib.core import flag
from appsvc_lib.plan import Plan
from appsvc_lib.systemd import systemd_plan
from appsvc_lib.web import normalize_php_pools, web_plan

from test_build import PLAIN, _build

NOT_BOOLS = ["false", "true", 0, 1, None, "yes"]


@pytest.mark.parametrize("value", NOT_BOOLS)
def test_flag_rejects_everything_but_a_bool(value):
    with pytest.raises(ValueError, match=r"^somewhere: `k` must be true or false \(a boolean\), got "):
        flag({"k": value}, "k", True, "somewhere")


@pytest.mark.parametrize("value", [True, False])
def test_flag_returns_a_bool(value):
    assert flag({"k": value}, "k", not value, "x") is value


@pytest.mark.parametrize("default", [True, False])
def test_flag_absent_takes_the_default(default):
    assert flag({}, "k", default, "x") is default


def _cron(key, value):
    return lambda: normalize_cron({"j": {"cmd": "c", "schedule": "@daily", key: value}}, "i", "root")


def _dirs(key, value):
    return lambda: normalize_dirs({"d": {"name": "/srv/d", key: value}}, "u", "g")


def _config(key, value):
    return lambda: config_files(Plan(), ["i"], {"install_dir": "/opt/i", "user": {"name": "root"},
                                                "config": {"c": {"name": "/etc/c", "contents": "x", key: value}}})


def _systemd(value):
    return lambda: systemd_plan({"manage": value}, "i")


def _unit_delete(value):
    return lambda: systemd_plan({"defaults": {"name": "appsvc_i_{unit}", "Service": {"ExecStart": "/bin/x"}}, "units": {"m": {"delete": value}}}, "i")


def _venv(key, value):
    def run():
        settings = {"install_dir": "/opt/app", "user": {"name": "root"},
                    "venv": {"manage": True, "dir": "/opt/app/venv", "requirements": ["x"], key: value}}
        python_venv(Plan(), ["app"], settings)
    return run


def _venv_manage(value):
    return lambda: python_venv(Plan(), ["app"], {"venv": {"manage": value}})


def _source(key, value):
    return lambda: git_source_state("s", {"git": "g", "target": "/srv/s", key: value}, "root")


def _nginx(value):
    return lambda: web_plan({"nginx": {"manage": value}}, "i", {"nginx"})


def _php(value):
    return lambda: web_plan({"php_fpm": {"manage": value}}, "i", {"php_fpm"})


def _logrotate(value):
    return lambda: web_plan({"logrotate": {"manage": value}}, "i", {"logrotate"})


def _pool(value):
    return lambda: normalize_php_pools({"p": {"version": "8.3", "reload": value}}, "i", "web", "webgrp")


def _user_manage(value):
    return lambda: user_and_ssh(Plan(), ["i"], {"user": {"name": "app", "manage": value}})


def _fetch(key, value):
    def run():
        fetch_source(Plan(), ["a", "i"], {"type": "t", "install_dir": "/opt/i", "user": {"name": "root"},
                                          "svc": {"source": "https://x.example/a.tar.gz",
                                                  "tar": {}, "executable": False, key: value}})
    return run


def _docker(value):
    return lambda: _build({"instances": {"x": dict(PLAIN, docker={"manage": value})}})


def _container(key, value):
    return lambda: _build({"instances": {"x": dict(PLAIN, docker={
        "containers": {"c": {"image": "i", key: value}}})}})


def _cases():
    table = [
        ("`absent`", lambda v: _cron("absent", v)),
        ("`disabled`", lambda v: _cron("disabled", v)),
        ("`makedirs`", lambda v: _dirs("makedirs", v)),
        ("`recurse`", lambda v: _dirs("recurse", v)),
        ("`makedirs`", lambda v: _config("makedirs", v)),
        ("`show_changes`", lambda v: _config("show_changes", v)),
        ("`manage`", _systemd),
        ("`delete`", _unit_delete),
        ("`manage`", _venv_manage),
        ("`upgrade_pip`", lambda v: _venv("upgrade_pip", v)),
        ("`recreate_on_change`", lambda v: _venv("recreate_on_change", v)),
        ("`once`", lambda v: _source("once", v)),
        ("`force_reset`", lambda v: _source("force_reset", v)),
        ("`submodules`", lambda v: _source("submodules", v)),
        ("`force_checkout`", lambda v: _source("force_checkout", v)),
        ("`force_clone`", lambda v: _source("force_clone", v)),
        ("`force_fetch`", lambda v: _source("force_fetch", v)),
        ("`manage`", _nginx),
        ("`manage`", _php),
        ("`manage`", _logrotate),
        ("`reload`", _pool),
        ("`manage`", _user_manage),
        ("`version_stamp`", lambda v: _fetch("version_stamp", v)),
        ("`manage`", _docker),
        ("`delete`", lambda v: _container("delete", v)),
        ("`ci_deploy_only`", lambda v: _container("ci_deploy_only", v)),
    ]
    return [pytest.param(key, make, value, id="{}-{!r}".format(key.strip("`"), value) + str(i))
            for i, (key, make) in enumerate(table) for value in NOT_BOOLS]


@pytest.mark.parametrize("key, make, value", _cases())
def test_boolean_keys_reject_non_bools_naming_the_key(key, make, value):
    run = make(value)
    with pytest.raises(ValueError) as error:
        run()
    assert key + " must be true or false (a boolean)" in str(error.value)


@pytest.mark.parametrize("value", [True, False])
def test_real_bools_are_accepted(value):
    _cron("absent", value)()
    _cron("disabled", value)()
    _dirs("recurse", value)()
    _dirs("makedirs", value)()
    _config("show_changes", value)()
    _config("makedirs", value)()
    _systemd(value)()
    _unit_delete(value)()
    _nginx(value)()
    _php(value)()
    _logrotate(value)()
    _pool(value)()
    _source("once", value)()
    _source("force_reset", value)()
    _venv("upgrade_pip", value)()
    _venv("recreate_on_change", value)()
    _docker(value)()


@pytest.mark.parametrize("value", [True, "", None, 0, ["/x"]])
def test_executable_must_be_a_path_or_false(value):
    plan = Plan()
    svc = {"source": "https://x.example/a.tar.gz", "executable": value}
    with pytest.raises(ValueError, match="`executable` must be a non-empty path or false"):
        fetch_source(plan, ["a", "i"], {"type": "t", "install_dir": "/opt/i",
                                        "user": {"name": "root"}, "svc": svc})
