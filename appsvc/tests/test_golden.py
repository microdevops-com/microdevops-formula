"""Golden snapshot of everything dispatch() emits.

The snapshots in tests/golden/*.json were taken from the pyobjects-based code
BEFORE blocks became plan builders (see WIP-blocks-as-plans.md). They pin the
emission (state, id, kwargs, kwarg order, requisites, emission order) so the
refactor can be shown to change nothing. Never regenerate them to make a test
pass; a diff is a bug unless it is a pure representation change.

Each case is a list of instances plus a block filter. A recorded state is
[module, function, id, kwargs], refs normalized to {module: id}.

Regenerate (only for an intended behaviour change, reviewed as such):
    APPSVC_GOLDEN_WRITE=1 ~/venv/bin/python -m pytest appsvc/tests/test_golden.py
"""

import json
import os

import pytest

import fake_pyobjects
from appsvc_lib.core import BLOCKS
from appsvc_sls.dispatch import dispatch
from test_dispatch import APP, VM, _settings

GOLDEN = os.path.join(os.path.dirname(__file__), "golden")
WRITE = bool(os.environ.get("APPSVC_GOLDEN_WRITE"))

VM_USER = {"manage": True, "name": "vm", "group": "vm"}

# Blocks APP/VM never reach (pyenv, venv, ssh, kind: file, tools, shell_env,
# the htpasswd / acme / ssl vhost branches, ...).
RUNTIMES = {
    "install_dir": "/opt/rt",
    "user": {"manage": True, "name": "rt", "group": "rt", "groups": ["docker", "rt"], "shell": "/bin/bash",
             "home": {"name": "/home/rt", "group": "rt", "mode": "700"}},
    "ssh": {"keys": {"id_ed25519": "KEY"}, "authorized_keys": ["ssh-ed25519 AAAA a", "ssh-ed25519 BBBB b"],
            "config": "Host *\n", "known_hosts": {"hosts": ["gitlab.example.com", "git.example.com:2222:ecdsa:AAAAKEY"]}},
    "pyenv": {"versions": ["3.12.4", "3.11.9"]},
    "nvm": {"versions": ["20", "22"]},
    "tools": {"composer": {"source": "https://example.com/composer.phar", "source_hash": "https://example.com/c.sha"}},
    "venv": {"manage": True, "requirements": ["flask==3.0"], "requirements_files": ["/opt/rt/req.txt"],
             "pip_args": "--index-url https://x/simple", "upgrade_pip": True, "recreate_on_change": False,
             "python": "/home/helium/.pyenv/versions/3.12.4/bin/python"},
    "svc": {"source": "https://example.com/rt/run.sh", "source_hash": "sha256=abc", "exec": "/opt/rt/run.sh",
            "mode": "750", "data_dirs": ["/opt/rt/data", "/opt/rt/cache"]},
    "systemd": {"units": {"main": {"Service": {"ExecStart": "/opt/rt/run.sh"}, "Install": {"WantedBy": "multi-user.target"}}}},
    "cron": {"gc": {"schedule": "@daily", "cmd": "true", "absent": True},
             "tick": {"schedule": "*/5 * * * *", "cmd": "true", "comment": "tick"}},
}
ARCHIVE = {
    "preset": "vmagent", "install_dir": "/opt/ar", "user": VM_USER,
    "svc": {"version_stamp": True, "tar": {"args": "--strip-components=1"},
            "move": {"src": "{install_dir}/a", "dst": "{install_dir}/b"},
            "data_dirs": ["{install_dir}/data"]},
}
ARCHIVE_CHECK = {
    "type": "ac", "install_dir": "/opt/ac", "user": VM_USER,
    "svc": {"source": "https://example.com/a-1.0-{osarch}.tar.gz", "tar": {"unpack": "a-1.0"},
            "exec": "/opt/ac/bin/a --x", "version_check": "[[ $({binary} -v) =~ 1.0 ]]", "executable": False},
}
WEB = {
    "install_dir": "/var/www/w", "user": {"manage": True, "name": "w", "group": "w"},
    "php_fpm": {"pools": {"one": {"version": "8.3"}, "two": {"version": "8.2", "log": {"error": "/var/www/w/e.log"}},
                          "three": {"version": "8.3"}}},
    "nginx": {"manage": True, "vhosts": {
        "proxy": {"names": ["a.example.com", "b.example.com"], "upstream": "127.0.0.1:9000",
                  "acme_account": "example_com", "auth_basic": [{"username": "u1", "password": "p1"},
                                                                {"username": "u2", "password": "p2"}]},
        "tls": {"names": ["c.example.com"], "upstream": "127.0.0.1:9001",
                "ssl_cert": "/etc/ssl/c.pem", "ssl_key": "/etc/ssl/c.key"},
        "plain": {"names": ["d.example.com"], "upstream": "127.0.0.1:9002"}}},
}
NO_ROTATE = {"install_dir": "/var/www/n", "nginx": {"manage": True, "vhosts": {"x": {
    "names": ["n.example.com"], "upstream": "127.0.0.1:1"}}}, "logrotate": {"manage": False}}

# name -> (instances, blocks)
_BOTH = [("app", APP), ("vm", VM)]
CASES = {"both_full": (_BOTH, None)}
CASES.update({"both_only_" + block: (_BOTH, {block}) for block in BLOCKS})
for _label, _blocks in {
        "cron_nginx": {"cron", "nginx"}, "config_commands": {"config", "commands"},
        "sources_commands": {"sources", "commands"}, "systemd_commands": {"systemd", "commands"},
        "svc_systemd": {"svc", "systemd"}, "all_but_sources": set(BLOCKS) - {"sources"},
        "all_but_php_fpm": set(BLOCKS) - {"php_fpm"}, "dirs_sources_config": {"dirs", "sources", "config"},
        "user_install_dir": {"user", "install_dir"}}.items():
    CASES["both_" + _label] = (_BOTH, _blocks)
CASES.update({
    "user_scope_unit": ([("vm", {"install_dir": "/opt/vm", "user": {"manage": True, "name": "vm", "group": "vmg"},
                                 "systemd": {"units": {"main": {"name": "appsvc_vm", "scope": "user",
                                                                "Service": {"ExecStart": "/opt/vm/bin"},
                                                                "Install": {"WantedBy": "default.target"}}}}})], None),
    "delete_unit": ([("vm", dict(VM, systemd={"units": {"old": {"delete": True}}}))], {"systemd"}),
    "venv_stamp": ([("vm", dict(VM, svc={"version_stamp": True}, venv={
        "manage": True, "requirements_files": ["/opt/vm/requirements.txt"]}))], {"svc", "venv", "systemd"}),
    "exporter_ping": ([("exporter_ping", {"preset": "exporter_ping", "install_dir": "/opt/ping"})], {"svc"}),
    "log_dirs_without_dirs": ([("app", dict(APP, dirs={}))], None),
    "log_dir_in_checkout": ([("app", dict(APP, dirs={}, php_fpm={"pools": {"back": {
        "version": "8.3", "log": {"error": "/var/www/helium/crm/back/var/log/php.error.log"}}}},
        nginx={"manage": True, "vhosts": {"back": {"names": ["app.example.com"],
                                                   "upstream": "http://127.0.0.1:8000"}}}))], None),
    "commands_runas": ([("app", dict(APP, commands={
        "plain": {"cmd": "composer install"}, "as_root": {"cmd": "x", "runas": "root"},
        "as_other": {"cmd": "true", "runas": "www-data"}})),
        ("r", {"install_dir": "/opt/r", "commands": {"plain": {"cmd": "true"}}})], None),
    "runtimes_full": ([("rt", RUNTIMES)], None),
    "runtimes_only_pyenv_env_sh": ([("rt", RUNTIMES)], {"pyenv", "shell_env", "venv"}),
    "archive_stamp_move": ([("ar", ARCHIVE)], None),
    "archive_check": ([("ac", ARCHIVE_CHECK)], None),
    "web_full": ([("w", WEB)], None),
    "web_nginx_only": ([("w", WEB)], {"nginx"}),
    "web_php_only": ([("w", WEB)], {"php_fpm"}),
    "web_logrotate_only": ([("w", WEB)], {"logrotate"}),
    "no_rotate": ([("n", NO_ROTATE)], None),
})


def _normalize(value):
    if isinstance(value, fake_pyobjects.Ref):
        return {value.module: value.state_id}
    if isinstance(value, dict):
        return {key: _normalize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize(item) for item in value]
    return value


def emission(instances, blocks):
    """The ordered [module, function, id, kwargs] list a dispatch run emits."""
    fake_pyobjects.reset()
    for name, instance in instances:
        dispatch(["appsvc", name], _settings(name, instance), blocks)
    # dict insertion order is emission order
    return [[module, function, state_id, _normalize(kwargs)]
            for (module, state_id), (function, kwargs) in fake_pyobjects.STATES.items()]


@pytest.mark.parametrize("case", sorted(CASES))
def test_emission_matches_golden(case):
    instances, blocks = CASES[case]
    actual = json.loads(json.dumps(emission(instances, blocks)))
    path = os.path.join(GOLDEN, case + ".json")
    if WRITE:
        os.makedirs(GOLDEN, exist_ok=True)
        with open(path, "w") as f:
            json.dump(actual, f, indent=1)
            f.write("\n")
    with open(path) as f:
        expected = json.load(f)
    # dumps without sort_keys: also pins kwarg order and emission order
    assert json.dumps(actual, indent=1) == json.dumps(expected, indent=1)


def test_golden_files_have_a_case():
    assert sorted(f[:-5] for f in os.listdir(GOLDEN)) == sorted(CASES)
