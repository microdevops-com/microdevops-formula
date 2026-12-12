import fnmatch
import os
import subprocess

import pytest
import yaml

from appsvc_lib.core import BLOCKS, expand, merge_settings, split_dir_perms
from appsvc_lib.dispatch import dispatch
from appsvc_lib.plan import REQUISITE_KEYS, Plan
from appsvc_lib.release import version_regex

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _yaml(path):
    with open(os.path.join(ROOT, path)) as f:
        return yaml.safe_load(f) or {}


SCOPE = {"type": "t", "user_name": "helium", "user_group": "helium", "home": "/home/helium",
         "nvm_dir": "/home/helium/.nvm", "pyenv_root": "/home/helium/.pyenv",
         "tools_dir": "/home/helium/.local/bin", "env_sh": "/home/helium/.appsvc/app.sh",
         "exec": "/opt/vm/vmagent", "args": "-a=1", "svc_target": "/opt/vm/x.tar.gz",
         "tag": "v1.0.0", "version": "1.0.0", "osarch": "amd64", "venv_dir": "/opt/vm/venv",
         "tag_re": version_regex("v1.0.0"), "tag_vstrip_re": version_regex("1.0.0")}

# Every block with something to emit, and every cross-block link: config inside
# a source (require), commands onchanges on a source, pre/post commands, nvm +
# tools + env_sh, php pool -> nginx template sockets, systemd units watching
# `changed`, cron, logrotate composed from pool and vhost logs.
APP = {
    "install_dir": {"name": "/var/www/helium/crm", "group": "www-data", "mode": "750"},
    "user": {"manage": True, "name": "helium", "group": "helium", "shell": "/bin/bash",
             "home": {"name": "/var/www/helium", "group": "www-data", "mode": "750"}},
    "dirs": {"php_log": "/var/www/helium/crm/log/php", "nginx_log": "/var/www/helium/crm/log/nginx"},
    "nvm": {"versions": ["22"]},
    "tools": {"composer": {"source": "https://getcomposer.org/download/2.8.6/composer.phar"}},
    "sources": {
        "back": {"git": "git@gitlab.example.com:g/back.git", "target": "/var/www/helium/crm/back"},
        "front": {"git": "git@gitlab.example.com:g/front.git", "target": "/var/www/helium/crm/front",
                  "once": True},
    },
    "config": {"env_local": {"name": "/var/www/helium/crm/back/.env.local", "contents": "A=1\n"}},
    "php_fpm": {"pools": {"back": {"version": "8.3",
                                   "log": {"error": "/var/www/helium/crm/log/php/back.error.log",
                                           "slow": "/var/www/helium/crm/log/php/back.slow.log"}}}},
    "commands": {
        "composer_install": {"cmd": "composer install", "phase": "pre", "onchanges": ["sources:back"]},
        "warmup": {"cmd": "bin/console cache:warmup"},
    },
    "systemd": {"units": {"consumer": {"Service": {"ExecStart": "/usr/bin/php bin/console messenger:consume"}}}},
    "cron": {"sessions": {"schedule": "0 * * * *", "cmd": "find /tmp -mtime +10 -delete"}},
    "nginx": {"manage": True, "vhosts": {"back": {
        "names": ["app.example.com"], "acme_account": "example_com",
        "template": "salt://x/back.conf",
        "log": {"access": "/var/www/helium/crm/log/nginx/back.access.log",
                "error": "/var/www/helium/crm/log/nginx/back.error.log"}}}},
}

# A binary service from a bundled preset: svc fetch -> systemd watch.
VM = {"preset": "vmagent", "install_dir": "/opt/vm", "user": {"manage": True, "name": "vm", "group": "vm"}}


def _settings(name, instance):
    preset = _yaml("presets/{}.yaml".format(instance["preset"])) if "preset" in instance else {}
    settings = merge_settings(_yaml("defaults.yaml"), preset, instance)   # as lib/build.py does
    settings["name"] = name
    settings = split_dir_perms(settings)
    # One expand with the fixed SCOPE stands in for lib/build.py's two phases.
    # Of the settings, only the EXPAND_FOLD keys ({install_dir}) and `vars`
    # join the scope, as in production.
    return expand(settings, dict(SCOPE, name=name))


def _states(plan):
    """The plan as {(module, id): (function, kwargs)}, in emission order."""
    states = {}
    for entry in plan.states:
        module, function = entry["state"].split(".", 1)
        states[module, entry["id"]] = (function, entry["kwargs"])
    return states


def dangling(states):
    """['<state> <requisite> -> <missing ref>', ...] for every requisite that
    names a state not emitted in this run, or is not a (module, id) ref - the
    thing Salt fails an apply on ("requisite not found")."""
    problems = []
    for (module, state_id), (_, kwargs) in states.items():
        for requisite in REQUISITE_KEYS:
            for ref in kwargs.get(requisite) or []:
                if not (isinstance(ref, tuple) and len(ref) == 2):
                    problems.append("{}.{} {} holds {!r}, not a (module, id) ref".format(module, state_id, requisite, ref))
                elif ref not in states:
                    problems.append("{}.{} {} -> {!r}".format(module, state_id, requisite, ref))
    return problems


def _emit_plan(instances, blocks):
    plan = Plan()
    for name, instance in instances:
        dispatch(plan, ["appsvc", name], _settings(name, instance), blocks)
    return plan


def _emit(blocks):
    return _states(_emit_plan((("app", APP), ("vm", VM)), blocks))


def _emit_instances(blocks, instances):
    return _states(_emit_plan(instances, blocks))


# Which block emitted a state, from its ID (appsvc_<instance>_<part>...).
ID_BLOCKS = [
    ("*_user*", "user"), ("*_ssh_*", "user"), ("*_install_dir", "install_dir"),
    ("*_data_dir_*", "svc"), ("*_log_dir_*", "log_dirs"), ("*_dir_*", "dirs"),
    ("*_pyenv_*", "pyenv"), ("*_nvm_*", "nvm"), ("*_tool_*", "tools"), ("*_tools_*", "tools"),
    ("*_env_sh*", "shell_env"), ("*_source_*", "sources"), ("*_config_*", "config"),
    ("*_venv*", "venv"), ("*_php_fpm_*", "php_fpm"), ("*_cmd_*", "commands"),
    ("*_systemd_*", "systemd"), ("*_docker_*", "docker"), ("*_cron_*", "cron"), ("*_nginx*", "nginx"),
    ("*_logrotate*", "logrotate"),
]


def _block_of(state_id):
    for pattern, block in ID_BLOCKS:
        if fnmatch.fnmatchcase(state_id, pattern):
            return block
    return "svc"


def test_full_dispatch_covers_every_block():
    emitted = {_block_of(state_id) for _, state_id in _emit(None)}
    # not used by either instance (docker has its own tests: APP and VM stay as the golden snapshots have them); APP's log dirs are all explicit `dirs`
    # rabbitmq is an independent block: build_plan emits it, dispatch never does
    assert emitted == set(BLOCKS) - {"pyenv", "venv", "docker", "rabbitmq"}


@pytest.mark.parametrize("blocks", [None] + [{b} for b in BLOCKS] + [
    {"cron", "nginx"}, {"config", "commands"}, {"sources", "commands"}, {"systemd", "commands"},
    {"svc", "systemd"}, set(BLOCKS) - {"sources"}, set(BLOCKS) - {"php_fpm"},
])
def test_filtered_dispatch_has_no_dangling_requisites(blocks):
    states = _emit(blocks)
    assert dangling(states) == []
    if blocks is not None:
        emitted = {_block_of(state_id) for _, state_id in states}
        if "log_dirs" in emitted:           # the web blocks' own prerequisite
            assert blocks & {"php_fpm", "nginx"}
            emitted.remove("log_dirs")
        assert emitted <= blocks


def test_skipped_sources_drop_onchanges_command_and_config_require():
    states = _emit({"config", "commands"})
    assert ("cmd", "appsvc_app_cmd_composer_install") not in states
    assert ("cmd", "appsvc_app_cmd_warmup") in states
    _, kwargs = states[("file", "appsvc_app_config_env_local")]
    assert "require" not in kwargs
    with_sources = _emit({"sources", "config", "commands"})
    assert with_sources[("cmd", "appsvc_app_cmd_composer_install")][1]["onchanges"] == [
        ("git", "appsvc_app_source_back")]
    assert with_sources[("file", "appsvc_app_config_env_local")][1]["require"] == [
        ("git", "appsvc_app_source_back")]


def test_config_file_managed_options_pass_through_only_when_set():
    app = dict(APP, config={
        "secret.env": {"name": "/etc/helium/secret.env", "contents": "TOKEN=x\n", "show_changes": False},
        "sudoers": {"name": "/etc/sudoers.d/helium", "contents": "x\n",
                    "check_cmd": "/usr/sbin/visudo -c -f", "tmp_dir": "/etc/sudoers.d"},
        "plain.conf": {"name": "/etc/helium/plain.conf", "contents": "a: 1\n"},
    })
    states = _emit_instances({"config"}, [("app", app)])
    assert states[("file", "appsvc_app_config_secret.env")][1]["show_changes"] is False
    sudoers = states[("file", "appsvc_app_config_sudoers")][1]
    assert (sudoers["check_cmd"], sudoers["tmp_dir"]) == ("/usr/sbin/visudo -c -f", "/etc/sudoers.d")
    plain = states[("file", "appsvc_app_config_plain.conf")][1]
    assert not {"show_changes", "check_cmd", "tmp_dir"} & set(plain)


# The variable systemd sets for each *Directory= of a system unit, and its base.
UNIT_DIRECTORY_VARS = {
    "StateDirectory": ("STATE_DIRECTORY", "/var/lib/"),
    "RuntimeDirectory": ("RUNTIME_DIRECTORY", "/run/"),
    "CacheDirectory": ("CACHE_DIRECTORY", "/var/cache/"),
    "LogsDirectory": ("LOGS_DIRECTORY", "/var/log/"),
    "ConfigurationDirectory": ("CONFIGURATION_DIRECTORY", "/etc/"),
}


BINWAVE = {"preset": "binwave", "config": {"config.yaml": {"contents": "a: 1\n"}}}


def _binwave_unit(states):
    contents = states[("file", "appsvc_binwave_systemd_main_unit")][1]["contents"]
    return dict(line.split("=", 1) for line in contents.splitlines() if "=" in line)


def test_binwave_preset_is_one_file_kept_out_of_salt_output():
    # The passwords live in config.yaml: one file, so a new host and its new
    # password land together or not at all; no env file, no diff in output.
    states = _emit_instances({"config", "systemd"}, [("binwave", BINWAVE)])
    files = [key for key in states if key[1].startswith("appsvc_binwave_config_")]
    assert files == [("file", "appsvc_binwave_config_config.yaml")]
    config = states[files[0]][1]
    assert (config["name"], config["user"], config["mode"], config["show_changes"]) == \
        ("/etc/binwave/config.yaml", "root", "640", False)
    assert config["group"] == _binwave_unit(states)["Group"]
    assert "EnvironmentFile" not in _binwave_unit(states)


def test_binwave_config_is_written_only_after_the_check():
    # check_cmd: salt writes the new contents to a temporary file in tmp_dir
    # (/run: always there, before /etc/binwave is), appends it - and runs the
    # command without a shell - and replaces config.yaml only on exit 0. Both
    # checks run the way the unit runs binwave: its user and the variables of
    # its *Directory= settings - variables only: the transient unit must not
    # manage, and on stop remove, the service's directories.
    states = _emit_instances({"config", "commands", "systemd"}, [("binwave", BINWAVE)])
    unit = _binwave_unit(states)
    binary, config_path = unit["ExecStart"].split(" run --config ")

    options = ["--uid=" + unit["User"], "--gid=" + unit["Group"]]
    options += ["--setenv={}={}{}".format(var, base, unit[key])
                for key, (var, base) in UNIT_DIRECTORY_VARS.items() if key in unit]
    assert len(options) == 4  # StateDirectory and RuntimeDirectory
    check_cmd = "systemd-run --quiet --wait --pipe --collect {} {} check --config".format(
        " ".join(options), binary)

    config = states[("file", "appsvc_binwave_config_config.yaml")][1]
    assert config["name"] == config_path and config["tmp_dir"] == "/run"
    assert config["check_cmd"] == check_cmd

    pre = states[("cmd", "appsvc_binwave_cmd_check_config")][1]
    assert pre["name"] == check_cmd + " " + config_path
    assert pre["unless"] == pre["name"] + " >/dev/null 2>&1"
    assert "Directory" not in config["check_cmd"] + pre["name"]
    # systemd-run needs root; commands default to the instance user (binwave)
    assert "runas" not in pre
    assert ("cmd", "appsvc_binwave_cmd_check_config") in \
        states[("cmd", "appsvc_binwave_systemd_main_reconcile")][1]["require"]


@pytest.mark.parametrize("blocks", [None, {"config"}])
def test_config_require_svc_waits_for_the_selected_fetch(blocks):
    # Only `require: [svc]` makes an entry outside install_dir wait for the
    # fetch: a check_cmd alone (visudo, say) runs no fetched binary.
    instance = dict(BINWAVE, config={
        **BINWAVE["config"],
        "plain": {"name": "/etc/binwave/plain", "contents": "plain"},
        "checked": {"name": "/etc/sudoers.d/binwave", "contents": "x\n", "check_cmd": "/usr/sbin/visudo -c -f"},
    })
    states = _emit_instances(blocks, [("binwave", instance)])
    fetch = ("file", "appsvc_binwave_file")
    required = states[("file", "appsvc_binwave_config_config.yaml")][1]
    assert (fetch in states) == (blocks is None)
    expected = [("user", "appsvc_binwave_user"), fetch] if blocks is None else []
    assert required.get("require", []) == expected
    for key in ("plain", "checked"):
        assert fetch not in states[("file", "appsvc_binwave_config_" + key)][1].get("require", [])
    assert not dangling(states)


def test_config_require_svc_on_an_instance_without_svc_fails():
    app = dict(APP, config={"a": {"name": "/etc/helium/a", "contents": "x", "require": ["svc"]}})
    with pytest.raises(ValueError, match=r"config:a: `require: \[svc\]`, but the instance has no svc"):
        _emit_instances({"config"}, [("app", app)])


def _expected_usage(preset):
    """The instance in a preset's "Expected usage" comment block, parsed."""
    with open(os.path.join(ROOT, "presets", preset + ".yaml")) as f:
        lines = f.read().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("# ── Expected usage"))
    body = [line[2:] for line in lines[start + 1:] if line.startswith("# ")]
    body = body[next(i for i, line in enumerate(body) if line.startswith("appsvc:")):]
    return yaml.safe_load("\n".join(body))["appsvc"]["instances"][preset]


def test_binwave_expected_usage_writes_passwords_in():
    # No ${NAME} references: binwave would find no variable to expand them.
    instance = _expected_usage("binwave")
    assert set(instance["config"]) == {"config.yaml"}
    states = _emit_instances({"config"}, [("binwave", instance)])
    contents = states[("file", "appsvc_binwave_config_config.yaml")][1]["contents"]
    assert "${" not in contents
    assert contents.count("    password: ") == 2


def test_nginx_alone_still_gets_php_sockets():
    full = _emit(None)
    alone = _emit({"nginx"})
    key = ("file", "appsvc_app_nginx_back_vhost")
    without_require = lambda state: {k: v for k, v in state[1].items() if k != "require"}  # noqa: E731
    assert without_require(alone[key]) == without_require(full[key])
    assert alone[key][1]["context"]["php_fpm_sockets"] == {"back": "/run/php/php8.3-fpm-app_back.sock"}
    # alone, the `dirs` block doesn't run: going live waits for its own log dir
    assert ("file", "appsvc_app_log_dir_/var/www/helium/crm/log/nginx") \
        in alone[("cmd", "appsvc_app_nginx_back_activate")][1]["require"]


def test_systemd_alone_restarts_only_on_unit_file():
    _, kwargs = _emit({"systemd"})[("cmd", "appsvc_app_systemd_consumer_mark")]
    assert kwargs["onchanges_any"] == [("file", "appsvc_app_systemd_consumer_unit")]


def test_home_and_install_dir_permissions():
    states = _emit({"user", "install_dir"})
    function, home = states[("file", "appsvc_app_user_home")]
    assert function == "directory"
    assert (home["name"], home["user"], home["group"], home["mode"]) == \
        ("/var/www/helium", "helium", "www-data", "750")
    assert home["require"] == [("user", "appsvc_app_user")]
    _, app = states[("file", "appsvc_app_install_dir")]
    assert (app["group"], app["mode"]) == ("www-data", "750")
    _, vm = states[("file", "appsvc_vm_install_dir")]
    # the vmagent preset: root-owned install_dir and home (ADR 0023)
    assert (vm["user"], vm["group"], vm["mode"]) == ("root", "root", "755")
    _, vm_home = states[("file", "appsvc_vm_user_home")]
    assert (vm_home["name"], vm_home["user"], vm_home["group"], vm_home["mode"]) == ("/opt/services/t", "root", "root", "755")


def test_systemd_and_post_commands_require_successful_preparation():
    states = _emit(None)
    prefix = "appsvc_app_systemd_consumer"
    _, unit = states["file", prefix + "_unit"]
    _, mark = states["cmd", prefix + "_mark"]
    _, reconcile = states["cmd", prefix + "_reconcile"]
    _, post = states["cmd", "appsvc_app_cmd_warmup"]
    for gone in ("_restart_pending", "_enabled", "_restart", "_running"):
        assert not [k for k in states if k[1] == prefix + gone]

    assert (unit["user"], unit["group"]) == ("root", "root")
    unit_ref = ("file", prefix + "_unit")
    assert unit_ref in mark["onchanges_any"]
    assert ("file", "appsvc_app_config_env_local") in mark["onchanges_any"]
    assert "require" not in mark
    assert mark["source"] == "salt://appsvc/files/scripts/appsvc_unit/appsvc_unit.py"
    assert mark["template"] == "jinja"
    assert mark["name"] == "salt://appsvc/files/scripts/appsvc_unit/appsvc_unit.py mark appsvc_app_consumer.service"
    assert mark["stateful"] == [{"test_name": "salt://appsvc/files/scripts/appsvc_unit/appsvc_unit.py mark appsvc_app_consumer.service --dry-run"}]
    assert reconcile["name"] == "salt://appsvc/files/scripts/appsvc_unit/appsvc_unit.py reconcile appsvc_app_consumer.service --settle 5"
    assert reconcile["stateful"] == [{"test_name":
        "salt://appsvc/files/scripts/appsvc_unit/appsvc_unit.py reconcile appsvc_app_consumer.service --settle 5 --dry-run"}]
    assert reconcile["require"][:2] == [unit_ref, ("cmd", prefix + "_mark")]
    assert ("cmd", "appsvc_app_cmd_composer_install") in reconcile["require"]
    assert ("user", "appsvc_app_user") in reconcile["require"]
    # activation waits for every watched input too, not only for the marker
    assert ("file", "appsvc_app_config_env_local") in reconcile["require"]
    assert post["require"] == [("cmd", prefix + "_reconcile")]


def test_user_scope_unit_flags_and_ownership():
    instance = {"install_dir": "/opt/vm", "user": {"manage": True, "name": "vm", "group": "vmg"},
                "systemd": {"units": {"main": {"name": "appsvc_vm", "scope": "user",
                                               "Service": {"ExecStart": "/opt/vm/bin"},
                                               "Install": {"WantedBy": "default.target"}}}}}
    states = _emit_instances(None, [("vm", instance)])
    _, unit = states["file", "appsvc_vm_systemd_main_unit"]
    assert unit["name"] == "/home/vm/.config/systemd/user/appsvc_vm.service"
    assert (unit["user"], unit["group"], unit["makedirs"]) == ("vm", "vmg", True)
    _, mark = states["cmd", "appsvc_vm_systemd_main_mark"]
    _, reconcile = states["cmd", "appsvc_vm_systemd_main_reconcile"]
    assert mark["name"] == "salt://appsvc/files/scripts/appsvc_unit/appsvc_unit.py --user vm mark appsvc_vm.service"
    assert mark["stateful"][0]["test_name"] == "salt://appsvc/files/scripts/appsvc_unit/appsvc_unit.py --user vm mark appsvc_vm.service --dry-run"
    assert reconcile["name"] == "salt://appsvc/files/scripts/appsvc_unit/appsvc_unit.py --user vm reconcile appsvc_vm.service --settle 5"
    assert reconcile["stateful"][0]["test_name"] == reconcile["name"] + " --dry-run"
    assert dangling(states) == []


def test_delete_unit_is_one_state():
    instance = {"preset": "vmagent", "install_dir": "/opt/vm", "user": {"manage": True, "name": "vm", "group": "vm"},
                "systemd": {"units": {"old": {"delete": True}}}}
    states = _emit_instances({"systemd"}, [("vm", instance)])
    _, delete = states["cmd", "appsvc_vm_systemd_old_delete"]
    assert delete["name"] == ("salt://appsvc/files/scripts/appsvc_unit/appsvc_unit.py delete appsvc_vm_old.service "
                              "--path /etc/systemd/system/appsvc_vm_old.service")
    assert delete["stateful"][0]["test_name"] == delete["name"] + " --dry-run" and "onlyif" not in delete
    assert delete["cwd"] == "/var/tmp" and "require" not in delete
    assert dangling(states) == []


def test_venv_and_archive_stamp_depend_on_finalized_install():
    from appsvc_lib.core import merge

    instance = merge(VM, {"svc": {"version_stamp": True}, "venv": {
        "manage": True, "requirements_files": ["/opt/vm/requirements.txt"],
    }})
    states = _emit_instances({"svc", "venv", "systemd"}, [("vm", instance)])
    extract = ("cmd", "appsvc_vm_extract")
    move = ("file", "appsvc_vm_move")
    executable = ("file", "appsvc_vm_executable")
    stamp = ("file", "appsvc_vm_version_stamp")
    assert states["file", "appsvc_vm_version_stamp"][1]["require"] == [executable]
    assert states["file", "appsvc_vm_version_stamp"][1]["onchanges"] == [extract]
    assert states["cmd", "appsvc_vm_venv"][1]["require"][:4] == [extract, move, executable, stamp]
    fun, venv = states["cmd", "appsvc_vm_venv"]
    script = "salt://appsvc/files/scripts/appsvc_venv/appsvc_venv.py"
    assert fun == "script" and venv["source"] == script and venv["cwd"] == "/var/tmp"
    assert venv["template"] == "jinja"
    assert venv["name"].startswith(script + " ensure --dir /opt/vm/venv --python /usr/bin/python3 --stamp ")
    assert "--requirement /opt/vm/requirements.txt" in venv["name"]
    assert venv["stateful"] == [{"test_name": venv["name"] + " --dry-run"}]
    assert dangling(states) == []


def test_exporter_ping_uses_release_stamp_and_recovers_missing_binary(tmp_path):
    settings = _settings("exporter_ping", {"preset": "exporter_ping", "install_dir": str(tmp_path)})
    settings["svc"].update(exec=str(tmp_path / "ping_exporter"), tag="v1.3.2")
    plan = Plan()
    dispatch(plan, ["appsvc", "exporter_ping"], settings, {"svc"})

    states = _states(plan)
    _, extract = states["cmd", "appsvc_exporter_ping_extract"]
    _, stamp = states["file", "appsvc_exporter_ping_version_stamp"]
    guard = extract["unless"][0]

    (tmp_path / ".appsvc_version").write_text(stamp["contents"] + "\n")
    assert subprocess.run(["bash", "-c", guard]).returncode != 0

    binary = tmp_path / "ping_exporter"
    binary.write_text("#!/bin/sh\necho 'Version: 1.3.1'\n")
    binary.chmod(0o755)
    assert subprocess.run(["bash", "-c", guard]).returncode == 0

    (tmp_path / ".appsvc_version").write_text("older-release\n")
    assert subprocess.run(["bash", "-c", guard]).returncode != 0


# ── log directories ───────────────────────────────────────────────────────────

def _log_dir_states(states):
    return {state_id: kwargs for (kind, state_id), (_, kwargs) in states.items()
            if kind == "file" and "_log_dir_" in state_id}


def test_log_dirs_created_if_missing_unless_dirs_declares_them():
    full = _emit(None)
    assert _log_dir_states(full) == {}                  # APP declares both in `dirs`
    without_dirs = dict(APP, dirs={})
    states = _emit_instances(None, [("app", without_dirs)])
    dirs = _log_dir_states(states)
    assert list(dirs) == ["appsvc_app_log_dir_/var/www/helium/crm/log/php",
                          "appsvc_app_log_dir_/var/www/helium/crm/log/nginx"]
    php = dirs["appsvc_app_log_dir_/var/www/helium/crm/log/php"]
    assert php == {"name": "/var/www/helium/crm/log/php", "user": "helium", "group": "helium",
                   "mode": "755", "makedirs": True,
                   "unless": "test -d /var/www/helium/crm/log/php",
                   "require": [("user", "appsvc_app_user"), ("file", "appsvc_app_user_home"),
                               ("file", "appsvc_app_install_dir")]}
    # each consumer requires the directories of its own logs, not every one
    php_ref, nginx_ref = [("file", state_id) for state_id in dirs]
    assert states[("cmd", "appsvc_app_php_fpm_back_activate")][1]["require"][1:] == [php_ref]
    assert states[("cmd", "appsvc_app_nginx_back_activate")][1]["require"][1:2] == [nginx_ref]
    assert nginx_ref not in states[("cmd", "appsvc_app_php_fpm_back_activate")][1]["require"]
    assert php_ref not in states[("cmd", "appsvc_app_nginx_back_activate")][1]["require"]
    assert dangling(states) == []


def test_log_dir_declared_in_dirs_is_the_consumers_requisite():
    states = _emit(None)
    assert _log_dir_states(states) == {}
    php = states[("cmd", "appsvc_app_php_fpm_back_activate")][1]["require"]
    nginx = states[("cmd", "appsvc_app_nginx_back_activate")][1]["require"]
    assert php[1:] == [("file", "appsvc_app_dir_php_log")]
    assert nginx[1:2] == [("file", "appsvc_app_dir_nginx_log")]
    assert ("file", "appsvc_app_dir_php_log") not in nginx
    assert dangling(states) == []


def test_log_dir_created_under_a_declared_parent_waits_for_it():
    app = dict(APP, dirs={"log": "/var/www/helium/crm/log"})
    states = _emit_instances(None, [("app", app)])
    dirs = _log_dir_states(states)
    for path in ("/var/www/helium/crm/log/php", "/var/www/helium/crm/log/nginx"):
        assert dirs["appsvc_app_log_dir_" + path]["require"] == [
            ("user", "appsvc_app_user"), ("file", "appsvc_app_user_home"),
            ("file", "appsvc_app_install_dir"), ("file", "appsvc_app_dir_log")]
    assert dangling(states) == []


def test_log_dirs_match_dirs_and_checkouts_by_normalized_path():
    # Spelling differences ("//", "/./", "x/..", trailing "/") name the same
    # directory: no second state for a declared dir, and the clone requisite holds.
    app = dict(APP, dirs={"php_log": "//var/www/helium/crm/./log/php/"},
               sources=dict(APP["sources"], back=dict(APP["sources"]["back"],
                                                      target="/var/www//helium/crm/x/../back/")),
               php_fpm={"pools": {"back": {"version": "8.3", "log": {
                   "error": "/var/www/helium//crm/log/php/back.error.log",
                   "slow": "/var/www/helium/crm/back/var/../log/back.slow.log"}}}})
    states = _emit_instances({"dirs", "sources", "php_fpm"}, [("app", app)])
    dirs = _log_dir_states(states)
    assert list(dirs) == ["appsvc_app_log_dir_/var/www/helium/crm/back/log"]
    assert dirs["appsvc_app_log_dir_/var/www/helium/crm/back/log"]["require"] == [
        ("git", "appsvc_app_source_back")]
    php = states[("cmd", "appsvc_app_php_fpm_back_activate")][1]["require"]
    assert ("file", "appsvc_app_dir_php_log") in php
    assert dangling(states) == []


def test_log_dirs_follow_the_web_blocks_in_a_filtered_apply():
    # `block: nginx` alone must still create the vhost's log dir, even when
    # `dirs` declares it (the dirs block doesn't run).
    states = _emit({"nginx"})
    assert list(_log_dir_states(states)) == ["appsvc_app_log_dir_/var/www/helium/crm/log/nginx"]
    states = _emit({"php_fpm"})
    assert list(_log_dir_states(states)) == ["appsvc_app_log_dir_/var/www/helium/crm/log/php"]
    other = _emit({"dirs", "sources", "config"})
    assert _log_dir_states(other) == {}
    assert dangling(states) == [] and dangling(other) == []


def test_log_dir_in_a_checkout_waits_for_the_clone_and_distro_dirs_are_shared():
    app = dict(APP, dirs={}, php_fpm={"pools": {"back": {
        "version": "8.3", "log": {"error": "/var/www/helium/crm/back/var/log/php.error.log"}}}},
        nginx={"manage": True, "vhosts": {"back": {"names": ["app.example.com"],
                                                   "upstream": "http://127.0.0.1:8000"}}})
    states = _emit_instances(None, [("app", app)])
    dirs = _log_dir_states(states)
    inside = dirs["appsvc_app_log_dir_/var/www/helium/crm/back/var/log"]
    assert inside["require"] == [("user", "appsvc_app_user"), ("file", "appsvc_app_user_home"),
                                 ("file", "appsvc_app_install_dir"), ("git", "appsvc_app_source_back")]
    # default vhost logs live in /var/log/nginx: create-if-missing leaves it alone
    assert dirs["appsvc_app_log_dir_/var/log/nginx"]["unless"] == "test -d /var/log/nginx"
    assert dirs["appsvc_app_log_dir_/var/log/nginx"]["require"] == [
        ("user", "appsvc_app_user"), ("file", "appsvc_app_user_home")]


# ── commands run as ───────────────────────────────────────────────────────────

def test_commands_run_as_the_instance_user_unless_runas_says_otherwise():
    app = dict(APP, commands={
        "plain": {"cmd": "composer install"},
        "as_root": {"cmd": "install -d -o helium /srv/x", "runas": "root"},
        "as_other": {"cmd": "true", "runas": "www-data"},
    })
    root_app = {"install_dir": "/opt/r", "commands": {"plain": {"cmd": "true"}}}
    states = _emit_instances(None, [("app", app), ("r", root_app)])
    assert states[("cmd", "appsvc_app_cmd_plain")][1]["runas"] == "helium"
    assert "runas" not in states[("cmd", "appsvc_app_cmd_as_root")][1]
    assert states[("cmd", "appsvc_app_cmd_as_other")][1]["runas"] == "www-data"
    assert "runas" not in states[("cmd", "appsvc_r_cmd_plain")][1]     # root instance: unchanged


@pytest.mark.parametrize("runas", [None, "", 0])
def test_commands_reject_an_empty_runas(runas):
    app = dict(APP, commands={"bad": {"cmd": "true", "runas": runas}})
    with pytest.raises(ValueError, match="commands:bad: `runas` must be a user name"):
        _emit_instances(None, [("app", app)])


def test_bundled_svc_presets_pass_the_root_owned_rule():
    import glob
    from appsvc_lib.core import check_svc_root_owned
    names = sorted(os.path.basename(f)[:-5] for f in glob.glob(os.path.join(os.path.dirname(__file__), "..", "presets", "*.yaml")))
    checked = []
    for name in names:
        settings = _settings("x", {"preset": name})
        if settings.get("svc"):
            check_svc_root_owned({"x": settings})
            checked.append(name)
    assert len(checked) == 13


def _unitless(**extra):
    app = {key: value for key, value in APP.items() if key != "systemd"}
    app.update(extra)
    return app


@pytest.mark.parametrize("instance", [
    _unitless(),
    _unitless(systemd={"units": {"consumer": {"delete": True}}}),
])
def test_post_commands_without_a_kept_unit_require_preparation(instance):
    states = _emit_instances(None, (("app", instance),))
    _, post = states["cmd", "appsvc_app_cmd_warmup"]
    for ref in (("cmd", "appsvc_app_cmd_composer_install"),   # pre command
                ("git", "appsvc_app_source_back"),            # checkout
                ("file", "appsvc_app_config_env_local"),      # config
                ("user", "appsvc_app_user")):
        assert ref in post["require"], ref


def test_post_commands_with_systemd_filtered_out_require_preparation():
    states = _emit(sorted(set(BLOCKS) - {"systemd"}))
    _, post = states["cmd", "appsvc_app_cmd_warmup"]
    assert ("cmd", "appsvc_app_cmd_composer_install") in post["require"]
    assert not [ref for ref in post["require"] if "systemd" in ref[1]]
    # commands alone: the pre command watches a skipped source, so it isn't
    # emitted, and nothing selected is left to wait for
    states = _emit(["commands"])
    assert ("cmd", "appsvc_app_cmd_composer_install") not in states
    _, post = states["cmd", "appsvc_app_cmd_warmup"]
    assert "require" not in post


def test_data_dirs_gate_startup_but_never_restart():
    states = {k: v for k, v in _emit(None).items() if k[1].startswith("appsvc_vm_")}
    data = sorted(k for k in states if "_data_dir_" in k[1])
    assert data, "the vmagent preset declares svc.data_dirs"
    reconcile = [v for k, (_, v) in states.items() if k[1].endswith("_reconcile")]
    marks = [v for k, (_, v) in states.items() if k[1].endswith("_mark")]
    assert reconcile and marks
    for ref in data:
        assert all(ref in r["require"] for r in reconcile), ref
        assert all(ref not in m["onchanges_any"] for m in marks), ref


def test_config_inside_install_dir_waits_for_the_extraction():
    instance = dict(VM, config={"inside": {"name": "/opt/vm/conf/vm.yaml", "contents": "a: 1\n"},
                                "outside": {"name": "/etc/vm.yaml", "contents": "a: 1\n"}})
    plan = _emit_plan((("vm", instance),), None)
    ids = [entry["id"] for entry in plan.states]
    states = _states(plan)
    _, inside = states["file", "appsvc_vm_config_inside"]
    _, outside = states["file", "appsvc_vm_config_outside"]
    assert ("cmd", "appsvc_vm_extract") in inside["require"]
    assert ("file", "appsvc_vm_install_dir") in inside["require"]
    assert ("user", "appsvc_vm_user") in inside["require"]
    assert outside["require"] == [("user", "appsvc_vm_user"), ("file", "appsvc_vm_user_home")]
    assert ids.index("appsvc_vm_extract") < ids.index("appsvc_vm_config_inside")
    # config filtered alone: no fetch selected, nothing to wait for
    _, alone = _states(_emit_plan((("vm", instance),), ["config"]))["file", "appsvc_vm_config_inside"]
    assert "require" not in alone


# ── account and SSH identity ──────────────────────────────────────────────────

SSH = {"keys": {"deploy": "PRIVATE"}, "config": "IdentityFile ~/.ssh/deploy\n",
       "authorized_keys": ["ssh-ed25519 AAAA x"],
       "known_hosts": {"hosts": ["gitlab.example.com:22:ssh-ed25519:AAAA"]}}


def test_dirs_and_checkouts_wait_for_the_account_and_its_ssh_identity():
    states = _emit_instances(None, [("app", dict(APP, ssh=SSH))])
    account = [("user", "appsvc_app_user"), ("file", "appsvc_app_user_home")]
    assert states[("file", "appsvc_app_install_dir")][1]["require"] == account
    assert states[("file", "appsvc_app_dir_php_log")][1]["require"] == account
    identity = [("file", "appsvc_app_ssh_dir"), ("file", "appsvc_app_ssh_key_deploy"),
                ("file", "appsvc_app_ssh_config"),
                ("ssh_known_hosts", "appsvc_app_ssh_known_gitlab.example.com_22_ssh-ed25519")]
    for key in ("back", "front"):
        _, kwargs = states[("git", "appsvc_app_source_" + key)]
        assert kwargs["require"] == account + identity
    # a clone uses neither the derived public key nor authorized_keys
    require = states[("git", "appsvc_app_source_back")][1]["require"]
    assert ("cmd", "appsvc_app_ssh_pubkey_deploy") not in require
    assert ("file", "appsvc_app_ssh_authorized_keys") not in require
    assert dangling(states) == []


def test_filtered_out_user_adds_no_requisites():
    states = _emit_instances({"sources", "dirs", "install_dir"}, [("app", dict(APP, ssh=SSH))])
    assert "require" not in states[("git", "appsvc_app_source_back")][1]
    assert "require" not in states[("file", "appsvc_app_install_dir")][1]
    assert dangling(states) == []


def test_post_commands_wait_for_a_requested_systemd_deletion():
    # next to a kept unit: its reconcile and the delete
    app = dict(APP, systemd={"units": {"consumer": APP["systemd"]["units"]["consumer"], "old": {"delete": True}}})
    states = _emit_instances(None, (("app", app),))
    _, post = states["cmd", "appsvc_app_cmd_warmup"]
    assert ("cmd", "appsvc_app_systemd_consumer_reconcile") in post["require"]
    assert ("cmd", "appsvc_app_systemd_old_delete") in post["require"]
    assert dangling(states) == []
    # only a delete: preparation is still required, plus the delete
    states = _emit_instances(None, (("app", _unitless(systemd={"units": {"old": {"delete": True}}})),))
    _, post = states["cmd", "appsvc_app_cmd_warmup"]
    for ref in (("cmd", "appsvc_app_systemd_old_delete"), ("cmd", "appsvc_app_cmd_composer_install"),
                ("git", "appsvc_app_source_back"), ("user", "appsvc_app_user")):
        assert ref in post["require"], ref
    assert dangling(states) == []


def test_venv_waits_for_account_dirs_pyenv_and_checkouts_but_not_config():
    instance = {
        "install_dir": "/opt/app",
        "user": {"manage": True, "name": "app", "group": "app"},
        "dirs": {"data": "/opt/app/data"},
        "pyenv": {"versions": ["3.12.3"]},
        "sources": {"back": {"git": "git@gitlab.example.com:g/back.git", "target": "/opt/app/back"}},
        "config": {"env": {"name": "/opt/app/.env", "contents": "A=1\n"}},
        "venv": {"manage": True, "dir": "/opt/app/venv", "requirements_files": ["/opt/app/back/requirements.txt"]},
    }
    states = _emit_instances(None, [("app", instance)])
    require = states["cmd", "appsvc_app_venv"][1]["require"]
    for ref in (("user", "appsvc_app_user"), ("file", "appsvc_app_install_dir"),
                ("file", "appsvc_app_dir_data"), ("git", "appsvc_app_source_back"),
                ("git", "appsvc_app_pyenv_repo")):
        assert ref in require, ref
    assert any(ref[1].startswith("appsvc_app_pyenv_install_") for ref in require)
    assert ("file", "appsvc_app_config_env") not in require
    assert len(require) == len(set(require))
    assert dangling(states) == []


def test_venv_alone_still_renders_without_its_producers():
    instance = {"install_dir": "/opt/app", "user": {"manage": True, "name": "app", "group": "app"},
                "dirs": {"data": "/opt/app/data"}, "pyenv": {"versions": ["3.12.3"]},
                "sources": {"back": {"git": "git@gitlab.example.com:g/back.git", "target": "/opt/app/back"}},
                "venv": {"manage": True, "dir": "/opt/app/venv", "requirements": ["x"]}}
    states = _emit_instances({"venv"}, [("app", instance)])
    assert states["cmd", "appsvc_app_venv"][1]["require"] == [
        ("pkg", "appsvc_app_pkgs"), ("file", "appsvc_app_requirements")]       # its own only
    assert "require" not in states["file", "appsvc_app_requirements"][1]
    assert dangling(states) == []


def test_downstream_blocks_wait_for_account_and_install_dir():
    instance = dict(
        APP,
        dirs={**APP["dirs"], "conf": "/var/www/helium/crm/conf"},
        config={
            **APP["config"],
            "in_dir": {"name": "/var/www/helium/crm/conf/app.yaml", "contents": "a: 1\n"},
            "outside": {"name": "/etc/helium/app.yaml", "contents": "a: 1\n"},
        },
        cron={
            "own": {"schedule": "0 * * * *", "cmd": "/bin/true"},
            "as_root": {"schedule": "0 * * * *", "cmd": "/bin/true", "user": "root"},
        },
        systemd={"units": {"user_svc": {"scope": "user",
                                        "Service": {"ExecStart": "/bin/true"},
                                        "Install": {"WantedBy": "default.target"}}}},
        venv={"manage": True, "dir": "/var/www/helium/crm/venv", "requirements": ["click"]},
    )
    states = _emit_instances(None, [("app", instance)])
    account = [("user", "appsvc_app_user"), ("file", "appsvc_app_user_home")]
    install = ("file", "appsvc_app_install_dir")

    # config: account always; install_dir & parent dir only when inside them
    assert states["file", "appsvc_app_config_outside"][1]["require"] == account
    assert states["file", "appsvc_app_config_in_dir"][1]["require"] == (
        account + [install, ("file", "appsvc_app_dir_conf")])
    # tools, shell_env, cron (for instance user only), user-scope systemd unit
    assert states["file", "appsvc_app_tool_composer"][1]["require"] == account
    assert states["file", "appsvc_app_env_sh"][1]["require"] == account
    assert states["file", "appsvc_app_env_sh_profile"][1]["require"] == account
    assert states["cron", "appsvc_app_cron_own"][1]["require"] == account
    assert "require" not in states["cron", "appsvc_app_cron_as_root"][1]
    assert states["file", "appsvc_app_systemd_user_svc_unit"][1]["require"] == account
    # inline venv requirements file waits for install_dir
    assert states["file", "appsvc_app_requirements"][1]["require"] == [install]
    assert dangling(states) == []

    # Filtering out user & install_dir leaves no dangling requisites
    filtered = _emit_instances({"config", "tools", "shell_env", "cron", "systemd", "venv"},
                               [("app", instance)])
    assert "require" not in filtered["file", "appsvc_app_config_outside"][1]
    assert "require" not in filtered["file", "appsvc_app_tool_composer"][1]
    assert "require" not in filtered["file", "appsvc_app_env_sh"][1]
    assert "require" not in filtered["cron", "appsvc_app_cron_own"][1]
    assert "require" not in filtered["file", "appsvc_app_systemd_user_svc_unit"][1]
    assert "require" not in filtered["file", "appsvc_app_requirements"][1]
    assert dangling(filtered) == []


def test_secret_bearing_presets_harden_config_defaults():
    vmauth = _yaml("presets/vmauth.yaml")["config"]["auth.config.yml"]
    assert vmauth["mode"] == "600"
    assert vmauth["show_changes"] is False
    redis_check = _yaml("presets/redis_check.yaml")["config"]["redis_check.yaml"]
    assert redis_check["show_changes"] is False
