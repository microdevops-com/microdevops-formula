import glob
import os
import re

import pytest
import yaml

from appsvc_lib.core import deep_format, expand, merge
from appsvc_lib.runtimes import runtime_paths
from appsvc_lib.systemd import check_unit_names, systemd_plan
from compat import CHECKS, ROOT_CHECKS, SETTINGS_KEYS, check_compat, find_problems

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _yaml(path):
    with open(os.path.join(ROOT, path)) as f:
        return yaml.safe_load(f) or {}


def _bundled_presets():
    return {os.path.basename(p)[:-5]: _yaml(p)
            for p in sorted(glob.glob(os.path.join(ROOT, "presets", "*.yaml")))}


def _changelog():
    with open(os.path.join(ROOT, "CHANGELOG.md")) as f:
        return f.read()


# ── the checks themselves ────────────────────────────────────────────────────

@pytest.mark.parametrize("conf,anchor,found", [
    ({"systemd": {"Service": {"ExecStart": "x"}}}, "0.2-systemd-units", ["systemd.Service"]),
    ({"systemd": {"unit": "x", "Unit": {}, "Install": {}}}, "0.2-systemd-units",
     ["systemd.Unit", "systemd.Install", "systemd.unit"]),
    ({"nginx": {"manage": True, "vhost_name": "g", "upstream": "u"}}, "0.1-nginx-vhosts",
     ["nginx.upstream", "nginx.vhost_name"]),
])
def test_old_shape_detected(conf, anchor, found):
    [(path, got, check)] = find_problems({"inst": conf}, None)
    assert path == "appsvc:instances:inst" and got == found and check.anchor == anchor


def test_top_level_placeholder_keys_and_globals_detected():
    [(path, got, check)] = find_problems({"mt": {"preset": "mt", "dev": "helium", "db_password": "x",
                                                 "vars": {"ok": 1}}}, None)
    assert (path, got, check.anchor) == ("appsvc:instances:mt", ["db_password", "dev"], "0.2-vars")
    [(path, got, check)] = find_problems(None, None, root={"globals": {"dc": "eu"}, "vars": {}})
    assert (path, got, check.anchor) == ("appsvc", ["globals"], "0.2-vars")
    assert find_problems(None, None, root={"vars": {"dc": "eu"}, "instances": {}}) == []
    with pytest.raises(ValueError, match=r"appsvc: globals: rename appsvc:globals to appsvc:vars"):
        check_compat({}, {}, {"globals": {}})


# The code reads these top-level settings keys (settings.get("x") / settings["x"]);
# each must be a known key, or compat would reject a pillar that uses it.
def test_settings_keys_cover_every_key_the_code_reads():
    read = set()
    paths = glob.glob(os.path.join(ROOT, "*.sls")) + glob.glob(os.path.join(ROOT, "edge.py")) \
        + glob.glob(os.path.join(ROOT, "blocks", "*.py")) + glob.glob(os.path.join(ROOT, "lib", "*.py"))
    assert len(paths) > 20              # the code moved once; don't scan nothing
    for path in paths:
        with open(path) as f:
            read |= set(re.findall(r'\bsettings(?:\.get\(|\[)"([a-z_]+)"', f.read()))
    read.discard("_dir_perms")          # internal, set by split_dir_perms
    assert read <= set(SETTINGS_KEYS), sorted(read - set(SETTINGS_KEYS))
    shipped = set(_yaml("defaults.yaml"))
    for preset in _bundled_presets().values():
        shipped |= set(preset)
    assert shipped <= set(SETTINGS_KEYS), sorted(shipped - set(SETTINGS_KEYS))


def test_new_shapes_pass():
    assert find_problems({"a": {"systemd": {"manage": False, "units": {"main": {"Service": {}}}}},
                          "b": {"nginx": {"vhosts": {"w": {"upstream": "u"}}}},
                          "c": {}, "d": None}, {}) == []


def test_pillar_presets_are_checked_and_all_problems_reported_at_once():
    with pytest.raises(ValueError) as err:
        check_compat({"a": {"systemd": {"Service": {}}}, "b": {"nginx": {"servers": []}}},
                     {"mt": {"systemd": {"unit": "x"}}})
    msg = str(err.value)
    assert msg.startswith("appsvc: pillar uses a format that has changed - see appsvc/CHANGELOG.md:")
    assert "appsvc:instances:a: systemd.Service: move" in msg
    assert "[0.2, appsvc/CHANGELOG.md#0.2-systemd-units]" in msg
    assert "appsvc:instances:b: nginx.servers:" in msg
    assert "appsvc:presets:mt: systemd.unit:" in msg


def test_every_check_has_a_changelog_entry():
    changelog = _changelog()
    for check in CHECKS + ROOT_CHECKS:
        assert '<a id="{}"></a>'.format(check.anchor) in changelog, check.anchor
        assert re.search(r"^## {}$".format(re.escape(check.since)), changelog, re.M), check.since
        assert check.anchor.startswith(check.since + "-")


# ── what we ship is current ──────────────────────────────────────────────────

def test_bundled_presets_and_pillar_example_use_current_shapes():
    example = _yaml("pillar.example")["appsvc"]
    assert find_problems(_bundled_presets(), None) == []
    assert find_problems(example.get("instances"), example.get("presets"), root=example) == []


def test_bundled_presets_have_expected_stages():
    from appsvc_lib.core import DEFAULT_STAGE, check_stage

    monitoring = {
        "exporter_mysqld", "exporter_node", "exporter_ping", "exporter_redis",
        "grafana", "rabbitmq_check", "redis_check",
        "vlagent", "vlserver", "vmagent", "vmauth", "vmserver",
    }
    presets = _bundled_presets()
    for name, preset in presets.items():
        stage = check_stage(preset.get("stage"), "presets/{}.yaml: stage".format(name))
        assert stage == ("monitoring" if name in monitoring else DEFAULT_STAGE), name


def test_bundled_preset_units_keep_pre_0_2_names():
    # Fleet hosts run appsvc_<instance>.service; a bundled preset renaming its
    # unit would start a second copy next to the old one.
    defaults = _yaml("defaults.yaml")
    for name, preset in _bundled_presets().items():
        settings = deep_format(merge(defaults, preset), {"name": "inst"})
        units = systemd_plan(settings.get("systemd"), "inst") if settings["systemd"].get("manage", True) else []
        for unit in units:
            assert unit["key"] == "main" and unit["name"] == "appsvc_inst", name


def test_pillar_example_units_plan():
    defaults, bundled = _yaml("defaults.yaml"), _bundled_presets()
    example = _yaml("pillar.example")["appsvc"]
    plans = {}
    for name, instance in example["instances"].items():
        preset_name = instance.get("preset")
        preset = merge(bundled.get(preset_name, {}), (example.get("presets") or {}).get(preset_name, {})) \
            if preset_name else {}
        settings = deep_format(merge(defaults, preset, instance), {"name": name})
        plans[name] = systemd_plan(settings.get("systemd"), name)
    check_unit_names(plans)
    assert plans["example"] == []
    assert [u["name"] for u in plans["custom_exporter"]] == ["appsvc_custom_exporter"]
    assert [(u["name"], u["delete"]) for u in plans["shop"]] == [
        ("appsvc_shop_consumer", False), ("appsvc_shop_old_worker", True)]


def test_pillar_example_documents_every_key():
    # pillar.example is the key reference: a key the code accepts but the file
    # never mentions (commented or not) is an undocumented feature.
    from appsvc_blocks import commands, config_file, cron, dirs, fetch, sources, user_ssh, venv
    from appsvc_lib import core, docker, rabbitmq, runtimes, systemd, web
    text = open(os.path.join(os.path.dirname(__file__), "..", "pillar.example")).read()
    keys = set(SETTINGS_KEYS) - {"name", "resolve_cache_ttl"}
    keys |= set(core.FILTER_KEYS) - {"name", "preset"}
    for group in (core.INSTALL_DIR_KEYS, core.HOME_KEYS, sources.SOURCE_KEYS, dirs.DIR_KEYS,
                  commands.COMMAND_KEYS, config_file.CONFIG_KEYS,
                  cron.CRON_KEYS, runtimes.NVM_KEYS, runtimes.PYENV_KEYS, runtimes.ENV_SH_KEYS,
                  runtimes.TOOL_KEYS, systemd.SYSTEMD_KEYS, systemd.SYSTEMD_UNIT_KEYS,
                  web.PHP_POOL_KEYS, web.PHP_LOG_KEYS, web.NGINX_VHOST_KEYS,
                  web.NGINX_LOG_KEYS, web.LOGROTATE_KEYS, docker.DOCKER_KEYS, docker.CONTAINER_KEYS,
                  docker.REGISTRY_LOGIN_KEYS, docker.ENVIRONMENT_FILE_KEYS, docker.EXEC_KEYS,
                  docker.CI_REQUEST_KEYS, docker.CI_ENV_FILE_KEYS, rabbitmq.RABBITMQ_KEYS,
                  rabbitmq.ENDPOINT_KEYS, rabbitmq.USER_KEYS, rabbitmq.VHOST_KEYS,
                  fetch.SVC_KEYS, fetch.TAR_KEYS, fetch.MOVE_KEYS, venv.VENV_KEYS, web.NGINX_KEYS,
                  web.PHP_FPM_KEYS, user_ssh.SSH_KEYS, user_ssh.KNOWN_HOSTS_KEYS):
        keys |= set(group)
    missing = sorted(k for k in keys if not re.search(r"\b{}:".format(re.escape(k)), text))
    assert missing == []


def _example_value(block, key):
    """The commented `<block>: ... <key>: <value>` of pillar.example's
    runtimes section, as YAML would read it once uncommented."""
    text = open(os.path.join(ROOT, "pillar.example")).read()
    section = text[re.search(r"^      # {}:".format(block), text, re.M).start():]
    match = re.search(r"^      #   {}: (\S+)".format(key), section, re.M)
    return yaml.safe_load(match.group(1))


@pytest.mark.parametrize("user", ["app", "root"])
def test_pillar_example_runtime_paths_render_when_copied(user):
    # A path key whose example is its own placeholder ({nvm_dir} for nvm.dir)
    # is a cycle; render the documented values the way lib/build.py does.
    home = "/home/app" if user == "app" else "/root"
    settings = {"nvm": {"dir": _example_value("nvm", "dir")},
                "pyenv": {"root": _example_value("pyenv", "root")},
                "shell_env": {"path": _example_value("shell_env", "path")},
                "commands": {"x": {"cmd": ". {env_sh} && ls {nvm_dir} {pyenv_root}"}}}
    runtime = runtime_paths(user, home, "inst", settings["nvm"], settings["pyenv"], settings["shell_env"],
                            scope={"home": home, "user_name": user})
    scope = {"home": home, "user_name": user, "nvm_dir": runtime["nvm_dir"],
             "pyenv_root": runtime["pyenv_root"], "env_sh": runtime["env_sh"]}
    rendered = expand(settings, scope)
    assert rendered["commands"]["x"]["cmd"] == ". {}/.appsvc/env.sh && ls /srv/nvm /srv/pyenv".format(home)
