"""build_plan(ctx) end to end with a fake ctx: dict pillar, fake grains,
load_file reading from the repo. No Salt anywhere."""

import json
import logging
import os

import pytest

from appsvc_lib.build import build_plan
from appsvc_lib.plan import normalize

ROOT = os.path.join(os.path.dirname(__file__), "..")
GRAINS = {"id": "host1.example.com", "osarch": "amd64", "kernel": "Linux", "cpuarch": "x86_64"}

VMAGENT = {"preset": "vmagent", "svc": {"version": "v1.100.0"}}
SHOP = {"install_dir": "/var/www/shop", "user": {"manage": True, "name": "shop", "group": "shop"},
        "cron": {"gc": {"schedule": "@daily", "cmd": "true"}}}


def load_file(url, missing_ok=False):
    path = os.path.join(ROOT, url[len("salt://appsvc/"):])
    if not os.path.exists(path):
        if missing_ok:
            return None
        raise ImportError("Could not find the file '{}'".format(url))
    with open(path) as f:
        return f.read()


class Log:
    def __init__(self):
        self.messages = []

    def debug(self, message, *args):
        self.messages.append(("debug", message % args))

    def warning(self, message, *args):
        self.messages.append(("warning", message % args))


def _build(appsvc, pillar=None, log=None, stage=None):
    pillar = dict(pillar or {}, appsvc=appsvc)

    def pillar_lookup(path, missing):
        pointer = pillar
        for part in path.split(":"):
            if not isinstance(pointer, dict) or part not in pointer:
                return missing
            pointer = pointer[part]
        return pointer

    ctx = {"appsvc": appsvc, "pillar_lookup": pillar_lookup, "grains": GRAINS,
           "load_file": load_file, "log": log or Log()}
    if stage is not None:
        ctx["stage"] = stage
    return build_plan(ctx)


def test_builds_the_ordered_state_list_of_every_instance():
    states = _build({"instances": {"vm": VMAGENT, "shop": SHOP}})
    ids = [entry["id"] for entry in states]
    assert ids.index("appsvc_vm_user") < ids.index("appsvc_vm_systemd_main_unit")
    assert ids.index("appsvc_vm_systemd_main_unit") < ids.index("appsvc_shop_user")
    assert "appsvc_shop_cron_gc" in ids
    by_id = {entry[2]: entry for entry in normalize(states)}
    # a pinned release: grains fed {osarch}, presets came through load_file
    archive = by_id["appsvc_vm_archive"][3]
    assert archive["source"].endswith("vmutils-linux-amd64-v1.100.0.tar.gz")
    assert by_id["appsvc_vm_user"][3]["require"] == [{"user": "appsvc_vm_user_create"}]


def test_filter_scopes_instances_and_blocks():
    states = _build({"instances": {"vm": VMAGENT, "shop": SHOP}, "filter": "name: shop; block: cron"})
    assert [entry["id"] for entry in states] == ["appsvc_shop_cron_gc"]


def test_filter_matching_nothing_warns():
    log = Log()
    assert _build({"instances": {"shop": SHOP}, "filter": "name: nope"}, log=log) == []
    assert [level for level, _ in log.messages] == ["warning"]
    assert "matched no instances" in log.messages[0][1]


def test_when_pillar_gates_an_instance_and_logs_it():
    log = Log()
    gated = dict(SHOP, when_pillar="shop:enabled")
    assert _build({"instances": {"shop": gated}}, log=log) == []
    assert log.messages[0][0] == "debug"
    assert _build({"instances": {"shop": gated}}, pillar={"shop": {"enabled": True}})


def test_preset_override_from_pillar():
    # svc.args merge by flag (merge_settings): the override replaces one flag
    # of the bundled preset and keeps the others.
    override = {"vmagent": {"svc": {"args": {"httpListenAddr": "0.0.0.0:8429"}}}}
    states = _build({"instances": {"vm": VMAGENT}, "presets": override})
    unit = [s for s in states if s["id"] == "appsvc_vm_systemd_main_unit"][0]["kwargs"]["contents"]
    assert "-httpListenAddr=0.0.0.0:8429" in unit and "127.0.0.1:8429" not in unit
    assert "-remoteWrite.url=http://127.0.0.1:8428/api/v1/write" in unit


def test_errors_name_the_instance():
    with pytest.raises(ValueError, match="appsvc:instances:bad: install_dir is not set"):
        _build({"instances": {"bad": {"cron": {}}}})


@pytest.mark.parametrize("section, entry, error", [
    ("commands", {"cmd": "migrate", "phase": "before"}, "commands:e: `phase` must be pre or post"),
    ("config", {"contents": "x"}, "config:e: `name` is required"),
    ("config", {"name": "/etc/e", "contents": "x", "show_changes": "false"}, "config:e: `show_changes` must be true or false"),
])
def test_block_errors_name_the_instance_and_entry(section, entry, error):
    with pytest.raises(ValueError, match="appsvc:instances:x: " + error):
        _build({"instances": {"x": dict(PLAIN, **{section: {"e": entry}})}})


def test_missing_subtree_is_an_empty_plan():
    assert _build({}) == []
    assert build_plan({"appsvc": None, "pillar_lookup": lambda path, missing: missing, "grains": GRAINS,
                       "load_file": load_file, "log": Log()}) == []


# ── keys that become path components ──────────────────────────────────────────

BAD_KEYS = ["a/b", "..", ".", "", "a b"]
PLAIN = {"install_dir": "/srv/x"}


@pytest.mark.parametrize("key", BAD_KEYS)
def test_instance_key_must_be_a_safe_path_component(key):
    # No units, no preset: nothing else would look at the key.
    with pytest.raises(ValueError, match="appsvc:instances: invalid key"):
        _build({"instances": {key: dict(PLAIN)}})


def test_bad_instance_key_fails_even_when_filtered_out_or_gated():
    with pytest.raises(ValueError, match=r"invalid key '\.\.'"):
        _build({"instances": {"shop": SHOP, "..": dict(PLAIN)}, "filter": "name: shop"})
    with pytest.raises(ValueError, match=r"invalid key '\.\.'"):
        _build({"instances": {"..": dict(PLAIN, when_pillar="nope:missing")}})


@pytest.mark.parametrize("instance, match", [
    ({"preset": "../vmagent"}, "x: preset: invalid key"),
    ({"preset": 5}, "x: preset: invalid key"),
    (dict(PLAIN, type=".."), "x: type: invalid key"),
])
def test_preset_and_type_are_safe_path_components(instance, match):
    with pytest.raises(ValueError, match=match):
        _build({"instances": {"x": instance}})


@pytest.mark.parametrize("section, entry", [
    ("config", {"name": "/srv/x/{confname}", "contents": "x"}),
    ("commands", {"cmd": "true"}),
])
@pytest.mark.parametrize("key", ["..", "a/b"])
def test_config_and_command_keys_are_checked(section, entry, key):
    with pytest.raises(ValueError, match="{}: invalid key".format(section)):
        _build({"instances": {"x": dict(PLAIN, **{section: {key: entry}})}})


@pytest.mark.parametrize("key", ["..", "a/b", "."])
def test_ssh_key_names_are_checked(key):
    instance = dict(PLAIN, user={"manage": True, "name": "x"}, ssh={"keys": {key: "PRIVATE"}})
    with pytest.raises(ValueError, match="ssh.keys: invalid key"):
        _build({"instances": {"x": instance}})


@pytest.mark.parametrize("section, name", [("vhost", ".."), ("pool", "..")])
def test_explicit_web_names_reject_dot_dot(section, name):
    if section == "vhost":
        web = {"nginx": {"manage": True, "vhosts": {"v": {"name": name, "names": ["a.example"],
                                                           "upstream": "127.0.0.1:1"}}}}
    else:
        web = {"php_fpm": {"pools": {"p": {"name": name, "version": "8.3"}}}}
    with pytest.raises(ValueError, match=r"invalid `name` '\.\.'"):
        _build({"instances": {"x": dict(PLAIN, **web)}})


def test_dotted_keys_stay_valid():
    _build({"instances": {"a.b-c_1": dict(PLAIN, config={"x.yaml": {"name": "/srv/x/{confname}",
                                                                     "contents": "x"}})}})


# ── cron identifiers across instances ─────────────────────────────────────────

JOB = {"schedule": "@daily", "cmd": "true"}


def test_cron_identifier_collision_across_instances_fails():
    # appsvc_a_b_c twice in root's crontab
    with pytest.raises(ValueError, match=r"appsvc_a_b_c for user root: a \(cron:b_c\) and a_b \(cron:c\)"):
        _build({"instances": {"a": dict(PLAIN, cron={"b_c": JOB}), "a_b": dict(PLAIN, cron={"c": JOB})}})


def test_cron_identifier_collision_with_a_filtered_out_instance_fails():
    with pytest.raises(ValueError, match="appsvc_a_b_c"):
        _build({"filter": "name: a", "instances": {"a": dict(PLAIN, cron={"b_c": JOB}),
                                                   "a_b": dict(PLAIN, cron={"c": JOB})}})


def test_same_cron_identifier_in_separate_crontabs_is_fine():
    _build({"instances": {"a": dict(PLAIN, cron={"b_c": dict(JOB, user="one")}),
                          "a_b": dict(PLAIN, cron={"c": dict(JOB, user="two")})}})


def test_absent_entry_with_every_special_is_one_owner():
    _build({"instances": {"a": dict(PLAIN, cron={"old": {"absent": True}, "new": JOB})}})



# ── numeric keys (YAML scalars) ───────────────────────────────────────────────

PRESET_OVERRIDE = {"config": {"app.yml": {"name": "/srv/x/app.yml", "contents": "x"}}}


def test_quoted_numeric_preset_override_applies():
    states = _build({"instances": {"i": dict(PLAIN, preset="123")}, "presets": {"123": PRESET_OVERRIDE}})
    assert "appsvc_i_config_app.yml" in str(states)


@pytest.mark.parametrize("key", [123, 1.1, True])
def test_unquoted_preset_override_key_fails_with_a_hint(key):
    # Before, `presets: {123: ...}` never matched `preset: "123"`: silently dropped.
    with pytest.raises(ValueError, match=r"appsvc:presets: invalid key .*, a YAML \w+ - quote it"):
        _build({"instances": {"i": dict(PLAIN, preset=str(key))}, "presets": {key: PRESET_OVERRIDE}})


def test_unquoted_numeric_instance_key_fails_with_a_hint():
    with pytest.raises(ValueError, match=r'appsvc:instances: invalid key 123, a YAML int - quote it \("123"\)'):
        _build({"instances": {123: PLAIN}})


# ── docker: container names, top-level keys, CI deploys ───────────────────────

REG = "registry.example.com:5001"
DOCK = {"install_dir": "/srv/shop", "cron": {"gc": JOB}, "config": {"inc": {"name": "/srv/shop/a.inc", "contents": "x"}},
        "docker": {"defaults": {"networks": ["shop"]}, "containers": {
            "app": {"image": REG + "/shop/app:master", "ci_deploy_only": True,
                    "environment": {"APP_ENV": "prod"},
                    "environment_file": {"target": "/app/.env", "target_uid": 33, "vars": {"DB": "pw"}},
                    "exec": {"x": {"cmd": ["/x"], "when": "on_change"}}},
            "plain": {"image": "redis:7.4", "ci_deploy_only": False},
            "dead": {"delete": True, "ci_deploy_only": True},
            "noenv": {"image": REG + "/shop/noenv:1", "ci_deploy_only": True}}}}
BLOG = {"install_dir": "/srv/blog", "cron": {"gc": JOB}}


def _docker_ids(states):
    return [entry["id"] for entry in states if "_docker_" in entry["id"]]


def _deploy(**request):
    return {"instances": {"shop": DOCK, "blog": BLOG},
            "_ci_deploy_docker_v1": dict({"instance": "shop", "container": "app", "image": REG + "/shop/app:x"},
                                         **request)}


def test_container_name_defaults_to_instance_and_key():
    states = normalize(_build({"instances": {"shop": DOCK}}))
    by_id = {entry[2]: entry for entry in states}
    assert by_id["appsvc_shop_docker_plain"][3]["name"] == "shop-plain"
    assert by_id["appsvc_shop_docker_plain"][3]["networks"] == ["shop"]
    assert "appsvc_shop_docker_app_skipped" in by_id and "appsvc_shop_docker_app" not in by_id


def test_container_names_are_unique_across_all_instances_even_filtered_out():
    other = {"install_dir": "/srv/o", "docker": {"containers": {"plain": {"image": "x", "name": "shop-plain"}}}}
    with pytest.raises(ValueError, match=r"shop-plain <- shop:plain, other:plain"):
        _build({"instances": {"shop": DOCK, "other": other}, "filter": "name: blog"})


def test_docker_errors_name_the_instance_and_container():
    bad = dict(DOCK, docker={"containers": {"app": {"image": "x", "log_opt": {"a": "b"}}}})
    with pytest.raises(ValueError, match="instance shop: docker.containers.app: `log_opt` without `log_driver`"):
        _build({"instances": {"shop": bad}})


@pytest.mark.parametrize("appsvc, match", [
    ({"instances": {}, "typo": 1}, r"appsvc: unknown key\(s\) typo - allowed: instances, presets"),
    ({"instances": {}, "_ci_deploy_docker_v2": {}}, r"unknown key\(s\) _ci_deploy_docker_v2"),
    ({"instances": {}, "ci_deploy_docker_full": "yes"}, "`ci_deploy_docker_full` must be true or false"),
])
def test_top_level_appsvc_keys_are_checked(appsvc, match):
    with pytest.raises(ValueError, match=match):
        _build(appsvc)


def test_every_documented_top_level_key_passes():
    _build({"instances": {}, "presets": {}, "vars": {}, "filter": "", "github_token": "x",
            "ci_deploy_docker_full": False})


def test_full_deploys_ci_only_containers_and_combines_with_filter():
    full = _docker_ids(_build({"instances": {"shop": DOCK, "blog": BLOG}, "ci_deploy_docker_full": True}))
    assert "appsvc_shop_docker_app" in full and "appsvc_shop_docker_app_skipped" not in full
    assert "appsvc_shop_docker_noenv" in full
    scoped = _build({"instances": {"shop": DOCK, "blog": BLOG}, "ci_deploy_docker_full": True,
                     "filter": "name: blog"})
    assert _docker_ids(scoped) == []
    scoped = _build({"instances": {"shop": DOCK, "blog": BLOG}, "ci_deploy_docker_full": True,
                     "filter": "name: shop; block: docker"})
    assert "appsvc_shop_docker_app" in _docker_ids(scoped) and all(e["id"].startswith("appsvc_shop_docker")
                                                                    or "pull" in e["id"] for e in scoped)


def test_valid_ci_request_emits_only_that_containers_states():
    states = _build(_deploy(environment={"RELEASE": "x"}, environment_file={"vars": {"K": "v"}}))
    assert _docker_ids(states) == [
        "appsvc_shop_docker_pull_shared", "appsvc_shop_docker_app_envfile", "appsvc_shop_docker_app_mark",
        "appsvc_shop_docker_app_replace", "appsvc_shop_docker_app", "appsvc_shop_docker_app_clear",
        "appsvc_shop_docker_app_restore", "appsvc_shop_docker_app_exec_x"]
    assert len(states) == 8                     # no cron, no config, no other instance, no other container
    by_id = {entry[2]: entry for entry in normalize(states)}
    assert by_id["appsvc_shop_docker_app"][3]["image"] == REG + "/shop/app:x"
    assert by_id["appsvc_shop_docker_app"][3]["environment"] == {"APP_ENV": "prod", "RELEASE": "x"}
    assert by_id["appsvc_shop_docker_app_envfile"][3]["contents"] == "DB=pw\nK=v\n"
    assert json_images(by_id["appsvc_shop_docker_pull_shared"]) == [{"image": REG + "/shop/app:x", "pull": "always"}]


def json_images(entry):
    import json
    return json.loads(entry[3]["stdin"])["images"]


def test_ci_request_without_variables_needs_no_environment_file():
    states = _build({"instances": {"shop": DOCK}, "_ci_deploy_docker_v1": {
        "instance": "shop", "container": "noenv", "image": REG + "/shop/noenv:x"}})
    assert _docker_ids(states) == ["appsvc_shop_docker_pull_shared", "appsvc_shop_docker_noenv"]


def _gone(instance, **extra):
    return {"instances": {"shop": dict(DOCK, **instance), "blog": BLOG},
            "_ci_deploy_docker_v1": {"instance": "shop", "container": "app", "image": "i:1"}, **extra}


@pytest.mark.parametrize("appsvc, match", [
    (_deploy(instance="nope"), r"instance 'nope' is not in appsvc:instances \(declared: blog, shop\)"),
    (_gone({"when_pillar": "no:such"}), r"instance 'shop' is not applied on this minion \(dropped by its when_pillar gate\)"),
    (_gone({"only_on_minion": "elsewhere"}), r"instance 'shop' is not applied on this minion \(dropped by its only_on_minion gate\)"),
    (_gone({"only_on_minion": "elsewhere", "when_pillar": "no:such"}), "dropped by its only_on_minion gate"),
    (_gone({}, filter="name: shop"), "cannot be combined with appsvc:filter"),
    (_gone({}, ci_deploy_docker_full=True), "cannot be combined with appsvc:ci_deploy_docker_full"),
    (_gone({"docker": dict(DOCK["docker"], manage=False)}), "instance 'shop' has docker.manage: false"),
    (_deploy(container="nope"), r"no container 'nope' \(declared: app, plain, dead, noenv\)"),
    (_deploy(container="plain"), "container 'plain' is not ci_deploy_only"),
    (_deploy(container="dead"), "container 'dead' is `delete: true`"),
    (_deploy(container="noenv", environment_file={"vars": {"K": "v"}}),
     "environment_file given but container 'noenv' has no environment_file"),
    (_deploy(image=""), "`image` is required"),
    (_deploy(environment={"A": 1}), "value must be a string, got int"),
    (_deploy(environment={"A-B": "x"}), "invalid variable name"),
    (_deploy(environment_file={"vars": {"A": "x\ny"}}), "newline"),
    (_deploy(environment_file={"target": "/x"}), "unknown key.*target"),
    (_deploy(extra=1), "unknown key.*extra"),
])
def test_ci_request_failures_each_name_their_cause(appsvc, match):
    with pytest.raises(ValueError, match=match):
        _build(appsvc)


def test_ci_request_must_be_a_mapping():
    with pytest.raises(ValueError, match="_ci_deploy_docker_v1 must be a mapping"):
        _build({"instances": {"shop": DOCK}, "_ci_deploy_docker_v1": None})


# ── only_on_minion ────────────────────────────────────────────────────────────

THIS = GRAINS["id"]


def _ids(appsvc, **kwargs):
    return [entry["id"] for entry in _build(appsvc, **kwargs)]


def test_only_on_minion_string_applies_here_only():
    assert "appsvc_shop_cron_gc" in _ids({"instances": {"shop": dict(SHOP, only_on_minion=THIS)}})
    log = Log()
    assert _ids({"instances": {"shop": dict(SHOP, only_on_minion="other.example.com")}}, ) == []
    assert _build({"instances": {"shop": dict(SHOP, only_on_minion="other.example.com")}}, log=log) == []
    assert log.messages[0][0] == "debug" and "only_on_minion" in log.messages[0][1] and "shop" in log.messages[0][1]


def test_only_on_minion_list_and_case():
    assert _ids({"instances": {"shop": dict(SHOP, only_on_minion=["a", THIS])}})
    assert _ids({"instances": {"shop": dict(SHOP, only_on_minion=[THIS.upper()])}}) == []


@pytest.mark.parametrize("value", [5, "", [], [""], ["a", 1], True])
def test_only_on_minion_rejects_bad_values_naming_the_instance(value):
    with pytest.raises(ValueError, match="appsvc:instances:shop: only_on_minion must be a minion id or a list"):
        _build({"instances": {"shop": dict(SHOP, only_on_minion=value)}})


@pytest.mark.parametrize("value", ["{pillar:a:b}", "{name}", ["ok", "{grain_id}"]])
def test_only_on_minion_rejects_pillar_refs_and_placeholders(value):
    with pytest.raises(ValueError, match="only_on_minion"):
        _build({"instances": {"shop": dict(SHOP, only_on_minion=value)}})


def test_only_on_minion_comes_from_the_preset_and_null_clears_it():
    presets = {"vmagent": {"only_on_minion": "other.example.com"}}
    assert _build({"instances": {"vm": VMAGENT}, "presets": presets}) == []
    assert _build({"instances": {"vm": dict(VMAGENT, only_on_minion=None)}, "presets": presets})
    assert _build({"instances": {"vm": dict(VMAGENT, only_on_minion=THIS)}, "presets": presets})
    assert _build({"instances": {"vm": dict(VMAGENT, only_on_minion="x")}, "presets": {"vmagent": {"only_on_minion": THIS}}}) == []


def test_a_dropped_instance_renders_nothing_and_raises_nothing():
    broken = dict(SHOP, only_on_minion="other.example.com", config={"c": {"name": "/x", "contents": "{pillar:no:such}"}},
                  when_pillar="also:missing")
    log = Log()
    assert _build({"instances": {"shop": broken}}, log=log) == []
    assert len(log.messages) == 1 and "only_on_minion" in log.messages[0][1]
    # applied here, the same settings fail on the missing reference
    with pytest.raises(ValueError, match="no:such"):
        _build({"instances": {"shop": dict(broken, only_on_minion=THIS, when_pillar=None)}})


def test_only_on_minion_is_checked_before_when_pillar():
    log = Log()
    _build({"instances": {"shop": dict(SHOP, only_on_minion="other", when_pillar="gone:missing")}}, log=log)
    assert "only_on_minion" in log.messages[0][1] and "when_pillar" not in log.messages[0][1]
    # on the right minion when_pillar still gates
    log = Log()
    _build({"instances": {"shop": dict(SHOP, only_on_minion=THIS, when_pillar="gone:missing")}}, log=log)
    assert "when_pillar" in log.messages[0][1]


def test_a_dropped_instance_does_not_take_part_in_cross_instance_checks():
    twin = dict(PLAIN, systemd={"units": {"main": {"name": "same", "Service": {"ExecStart": "/x"}}}})
    both = {"a": twin, "b": dict(twin, only_on_minion="other.example.com")}
    assert _build({"instances": both})
    with pytest.raises(ValueError, match="same"):
        _build({"instances": {"a": twin, "b": dict(twin, only_on_minion=THIS)}})


def test_dropped_instance_declared_in_gone_ci_request_is_still_declared():
    with pytest.raises(ValueError, match="not applied on this minion"):
        _build(_gone({"only_on_minion": ["x", "y"]}))


# ── rabbitmq ──────────────────────────────────────────────────────────────────

ADMIN = {"api_url": "http://127.0.0.1:15672", "api_user": "admin", "api_password": "sentinel-admin-pw"}
USER_PW = "sentinel-user-pw"
RMQ = {"defaults": ADMIN, "users": {"app": {"password": USER_PW, "tags": ["management"],
                                            "vhosts": {"app_jobs": [".*", ".*", ".*"]}}}}
RMQ_ID = "appsvc_rabbitmq_127.0.0.1_15672"
REQUISITES = ("require", "watch", "onchanges", "onchanges_any", "onfail", "onfail_any", "prereq", "use", "listen",
              "require_any", "watch_any")


def _rmq(states):
    return [entry for entry in states if entry["id"].startswith("appsvc_rabbitmq_")]


def _requisite_targets(states):
    return {ref for entry in states for key in REQUISITES for ref in (entry["kwargs"].get(key) or [])}


def test_rabbitmq_states_come_before_every_instance_state():
    states = _build({"instances": {"vm": VMAGENT, "shop": dict(SHOP, rabbitmq=RMQ)}})
    ids = [entry["id"] for entry in states]
    assert ids[0] == RMQ_ID and ids.count(RMQ_ID) == 1
    assert all(i.startswith("appsvc_") for i in ids)
    assert len(ids) > 3


def test_rabbitmq_states_have_no_requisites_in_or_out():
    states = _build({"instances": {"vm": VMAGENT, "shop": dict(SHOP, rabbitmq=RMQ)}})
    assert ("cmd", RMQ_ID) not in _requisite_targets(states)
    for entry in _rmq(states):
        assert not [key for key in REQUISITES if key in entry["kwargs"]]


def test_rabbitmq_state_is_a_helper_call_with_everything_on_stdin():
    (entry,) = _rmq(_build({"instances": {"shop": dict(SHOP, rabbitmq=RMQ)}}))
    kwargs = entry["kwargs"]
    assert entry["state"] == "cmd.script"
    assert kwargs["name"] == "salt://appsvc/files/scripts/appsvc_rabbitmq/appsvc_rabbitmq.py apply"
    assert kwargs["stateful"] == [{"test_name": kwargs["name"] + " --dry-run"}]
    assert kwargs["stdin_raw_newlines"] is True and kwargs["output_loglevel"] == "quiet"
    assert json.loads(kwargs["stdin"]) == {
        "api": {"url": ADMIN["api_url"], "user": "admin", "password": "sentinel-admin-pw"},
        "vhosts": {"app_jobs": "present"},
        "users": {"app": {"absent": False, "password": USER_PW, "tags": ["management"]}},
        "permissions": [{"user": "app", "vhost": "app_jobs", "configure": ".*", "write": ".*", "read": ".*"}]}


def test_secrets_appear_only_in_the_stdin_kwarg():
    states = _build({"instances": {"shop": dict(SHOP, rabbitmq=RMQ)}})
    for entry in states:
        for key, value in [("id", entry["id"])] + list(entry["kwargs"].items()):
            if entry["id"] == RMQ_ID and key == "stdin":
                assert USER_PW in value and "sentinel-admin-pw" in value
            else:
                assert USER_PW not in json.dumps(value) and "sentinel-admin-pw" not in json.dumps(value)


def test_two_endpoints_make_two_states_in_id_order():
    rmq = {"defaults": ADMIN, "users": {
        "app": dict(RMQ["users"]["app"]),
        "other": {"password": USER_PW, "api_url": "http://mq-2:15673", "vhosts": {"o": [".*", ".*", ".*"]}}}}
    ids = [entry["id"] for entry in _rmq(_build({"instances": {"shop": dict(SHOP, rabbitmq=rmq)}}))]
    assert ids == [RMQ_ID, "appsvc_rabbitmq_mq-2_15673"]


def test_manage_false_and_instances_without_the_block_need_no_credentials():
    assert _rmq(_build({"instances": {"a": SHOP, "b": dict(SHOP, rabbitmq={"manage": False, "users": {"x": {}}})}})) == []
    # no endpoint of its own, no entries: nothing to plan, nothing required
    assert _rmq(_build({"instances": {"a": dict(SHOP, rabbitmq={"users": {}})}})) == []
    # with entries the credentials are required
    with pytest.raises(ValueError, match="appsvc:instances:a: rabbitmq:vhosts:v: api_url is required"):
        _build({"instances": {"a": dict(SHOP, rabbitmq={"vhosts": {"v": None}})}})


def test_block_rabbitmq_emits_only_the_rabbitmq_states():
    ids = _ids({"instances": {"vm": VMAGENT, "shop": dict(SHOP, rabbitmq=RMQ)}, "filter": "block: rabbitmq"})
    assert ids == [RMQ_ID]


def test_other_blocks_and_a_ci_docker_request_emit_none():
    instances = {"shop": dict(DOCK, rabbitmq=RMQ), "blog": BLOG}
    assert RMQ_ID not in _ids({"instances": instances, "filter": "block: cron"})
    assert RMQ_ID in _ids({"instances": instances})
    states = _build({"instances": instances, "_ci_deploy_docker_v1": {
        "instance": "shop", "container": "noenv", "image": REG + "/shop/noenv:x"}})
    assert _rmq(states) == [] and states


def test_the_name_filter_narrows_the_payload_but_conflicts_still_fail():
    other = {"install_dir": "/srv/o", "rabbitmq": {"defaults": ADMIN, "users": {
        "rep": {"password": USER_PW, "perms": {"app_jobs": ["^$", "^$", ".*"]}}}}}
    instances = {"shop": dict(SHOP, rabbitmq=RMQ), "report": other}
    (entry,) = _rmq(_build({"instances": instances, "filter": "name: report"}))
    payload = json.loads(entry["kwargs"]["stdin"])
    assert list(payload["users"]) == ["rep"] and payload["vhosts"] == {}      # shop's vhost is not applied
    assert [p["vhost"] for p in payload["permissions"]] == ["app_jobs"]
    clash = dict(RMQ, users={"app": dict(RMQ["users"]["app"], password="sentinel-other-pw")})
    with pytest.raises(ValueError) as exc:
        _build({"instances": {"shop": dict(SHOP, rabbitmq=RMQ), "report": dict(other, rabbitmq=clash)},
                "filter": "name: report"})
    assert "password differs" in str(exc.value) and "shop" in str(exc.value) and "report" in str(exc.value)
    assert "sentinel" not in str(exc.value)


def test_rabbitmq_errors_name_the_instance_and_path():
    bad = dict(RMQ, users={"app": {"password": USER_PW, "tags": "management"}})
    with pytest.raises(ValueError, match="appsvc:instances:shop: rabbitmq:users:app: tags must be a list"):
        _build({"instances": {"shop": dict(SHOP, rabbitmq=bad)}})


def test_a_gated_out_instance_does_not_take_part_in_the_merge():
    clash = dict(RMQ, users={"app": dict(RMQ["users"]["app"], password="sentinel-other-pw")})
    instances = {"shop": dict(SHOP, rabbitmq=RMQ), "db": dict(SHOP, rabbitmq=clash, only_on_minion="other")}
    (entry,) = _rmq(_build({"instances": instances}))
    assert json.loads(entry["kwargs"]["stdin"])["users"]["app"]["password"] == USER_PW


def test_pillar_references_work_in_rabbitmq_settings():
    rmq = dict(RMQ, defaults=dict(ADMIN, api_password="{pillar:rabbitmq:admin:password}"))
    (entry,) = _rmq(_build({"instances": {"shop": dict(SHOP, rabbitmq=rmq)}},
                           pillar={"rabbitmq": {"admin": {"password": "sentinel-from-pillar"}}}))
    assert json.loads(entry["kwargs"]["stdin"])["api"]["password"] == "sentinel-from-pillar"


# ── latest resolution under a block filter (ADR 0006) ─────────────────────────

LATEST = {"preset": "vmagent", "svc": {"version": "latest"}}


@pytest.fixture
def lookups(monkeypatch):
    """Record each `latest` lookup instead of calling the network; resolve to v9.9.9."""
    import appsvc_lib.release as release
    calls = []

    def fake(svc, resolver, context):
        calls.append(svc.get("source"))
        return dict(svc, version="v9.9.9", tag="v9.9.9")
    monkeypatch.setattr(release, "resolve_latest", fake)
    return calls


@pytest.mark.parametrize("spec", ["block: rabbitmq", "block: systemd cron config", "name: vm; block: docker"])
def test_a_block_clause_without_svc_skips_the_latest_lookup(lookups, spec):
    _build({"instances": {"vm": LATEST, "shop": SHOP}, "filter": spec})
    assert lookups == []


@pytest.mark.parametrize("spec", [None, "block: svc", "block: systemd svc", "name: vm"])
def test_no_block_clause_or_one_naming_svc_looks_latest_up(lookups, spec):
    appsvc = {"instances": {"vm": LATEST, "shop": SHOP}}
    if spec:
        appsvc["filter"] = spec
    by_id = {entry[2]: entry for entry in normalize(_build(appsvc))}
    assert len(lookups) == 1
    if spec in (None, "block: svc", "block: systemd svc"):
        assert by_id["appsvc_vm_archive"][3]["source"].endswith("vmutils-linux-amd64-v9.9.9.tar.gz")


# What an instance of a preset must set itself before it renders at all.
PRESET_REQUIRED = {"binwave": {"config": {"config.yaml": {"contents": "a: 1\n"}}}}


# presets/ also holds usage pages (presets/<name>.md): only the .yaml files are presets.
@pytest.mark.parametrize("preset", sorted(name[:-len(".yaml")] for name in os.listdir(os.path.join(ROOT, "presets"))
                                          if name.endswith(".yaml")))
def test_no_shipped_preset_needs_the_release_outside_svc(lookups, preset):
    instance = dict(PRESET_REQUIRED.get(preset, {}), preset=preset, svc={"version": "latest"})
    _build({"instances": {"x": instance},
            "filter": "block: user install_dir dirs config systemd docker cron nginx logrotate"})
    assert lookups == []


@pytest.mark.parametrize("extra,path", [
    ({"systemd": {"units": {"main": {"Service": {"Environment": "V={tag}"}}}}},
     "systemd.units.main.Service.Environment"),
    ({"svc": {"version": "latest", "args": ["--version={version}"]}},
     "systemd.units.main.Service.ExecStart, svc.args.4"),   # appended after the preset's 4 args
    ({"vars": {"rel": "r-{tag_vstrip}"}, "config": {"promscrape.yml": {"name": "{install_dir}/{rel}.yml"}}},
     "config.promscrape.yml.name"),
    ({"install_dir": "/opt/vm-{version}"}, "install_dir"),
])
def test_a_deferred_latest_used_by_a_running_block_fails_the_render(lookups, extra, path):
    instance = dict(LATEST, **extra)
    with pytest.raises(ValueError) as exc:
        _build({"instances": {"vm": instance}, "filter": "block: systemd config"})
    assert str(exc.value).startswith("appsvc:instances:vm: the block filter leaves out svc")
    assert path in str(exc.value) and "add svc to the filter's block clause" in str(exc.value)
    assert lookups == []
    _build({"instances": {"vm": instance}, "filter": "block: systemd config svc"})   # resolved: renders
    assert lookups != []


@pytest.mark.parametrize("version", ["latest", "12.0.0"])
def test_a_resolver_filled_source_leaves_svc_target_to_the_check(lookups, version):
    # Grafana's source is filled by its resolver (pinned too); with
    # svc filtered out, {svc_target} must not silently become "".
    instance = {"preset": "grafana", "svc": {"version": version},
                "config": {"x": {"name": "/etc/x.conf", "contents": "bin={svc_target}\n"}}}
    with pytest.raises(ValueError, match=r"config\.x\.contents.*add svc to the filter"):
        _build({"instances": {"g": instance}, "filter": "block: config"})
    assert lookups == []
    del instance["config"]
    _build({"instances": {"g": instance}, "filter": "block: config"})   # unused: renders


def test_a_deferred_check_spares_pinned_and_unselected_instances(lookups):
    uses_tag = {"systemd": {"units": {"main": {"Service": {"Environment": "V={tag}"}}}}}
    pinned = dict(VMAGENT, **uses_tag)
    _build({"instances": {"vm": pinned}, "filter": "block: systemd"})
    _build({"instances": {"vm": dict(LATEST, **uses_tag), "shop": SHOP}, "filter": "name: shop; block: cron"})
    assert lookups == []


def test_secret_bearing_files_emit_no_diff():
    # The rabbitmq_check preset's config holds the admin password.
    pillar = {"rabbitmq": {"admin": {"name": "admin", "password": "s3cret"}}}
    states = _build({"instances": {"rmq": {"preset": "rabbitmq_check"}}}, pillar=pillar)
    config = [e for e in states if e["state"] == "file.managed" and "s3cret" in json.dumps(e["kwargs"])]
    assert config and all(e["kwargs"].get("show_changes") is False for e in config)


@pytest.mark.parametrize("root", ["invalid", [], 5, False, ["instances"]])
def test_a_non_mapping_root_fails(root):
    with pytest.raises(ValueError, match="appsvc: must be a mapping"):
        _build(root)


@pytest.mark.parametrize("appsvc, path", [
    ({"instances": 5}, "appsvc:instances"),
    ({"instances": []}, "appsvc:instances"),
    ({"instances": {"x": 5}}, "appsvc:instances:x"),
    ({"instances": {"x": []}}, "appsvc:instances:x"),
    ({"instances": {}, "presets": "p"}, "appsvc:presets"),
    ({"instances": {}, "presets": {"p": 5}}, "appsvc:presets:p"),
])
def test_non_mapping_intermediates_fail_instead_of_defaulting(appsvc, path):
    with pytest.raises(ValueError, match=path + ": must be a mapping"):
        _build(appsvc)


def test_cfg_fails_on_a_non_mapping_step_and_defaults_on_absent_or_null():
    from appsvc_lib.build import _cfg

    with pytest.raises(ValueError, match="appsvc:presets: must be a mapping, got 5"):
        _cfg({"presets": 5}, "presets:x", {})
    assert _cfg({}, "presets:x", "d") == "d"
    assert _cfg({"presets": None}, "presets:x", "d") == "d"
    assert _build({"instances": None, "presets": None}) == []


@pytest.mark.parametrize("a, b, clash", [
    ({"config": {"x": {"name": "/etc/app/x.conf", "contents": "a"}}},
     {"config": {"y": {"name": "/etc/app//x.conf", "contents": "b"}}},
     "/etc/app/x.conf (one:config.x and two:config.y)"),
    ({"config": {"x.conf": {"name": "/etc/app/{confname}", "contents": "a"}}},
     {"dirs": {"d": "/etc/app/x.conf/"}},
     "/etc/app/x.conf (one:config.x.conf and two:dirs.d)"),
    ({"dirs": {"b": "/opt/b"}}, {"dirs": {"b": {"name": "/opt/b/"}}}, "/opt/b (one:dirs.b and two:dirs.b)"),
    ({"config": {"env": {"name": "/etc/appsvc/docker/web.env", "contents": "A=1\n"}}},
     {"docker": {"containers": {"web": {"image": "nginx:1", "environment_file": {
         "source": "/etc/appsvc/docker/web.env", "target": "/app/.env", "target_uid": 0,
         "vars": {"A": "2"}}}}}},
     "/etc/appsvc/docker/web.env (one:config.env and two:docker.containers.web.environment_file)"),
])
def test_a_host_path_declared_twice_fails(a, b, clash):
    # Two desired contents/ownerships for one path flip every apply.
    with pytest.raises(ValueError, match="host paths declared more than once") as exc:
        _build({"instances": {"one": dict(a, install_dir=None), "two": dict(b, install_dir=None)}})
    assert clash in str(exc.value)


def test_two_dirs_of_one_instance_with_one_path_fail():
    # the dirs refs are keyed by normalized path: one of them was dropped.
    with pytest.raises(ValueError, match=r"/opt/b \(one:dirs.a and one:dirs.b\)"):
        _build({"instances": {"one": {"install_dir": None, "dirs": {"a": "/opt/b", "b": "/opt/b/"}}}})


def _rt(kind, *versions, **extra):
    return dict({"install_dir": None, kind: dict({"versions": list(versions)}, **extra)})


@pytest.mark.parametrize("kind", ["nvm", "pyenv"])
def test_root_instances_with_different_runtime_defaults_fail(kind):
    # Both set the default of /usr/local/<kind>, each its own.
    with pytest.raises(ValueError, match=r"{} /usr/local/{} is shared by one and two, which differ: "
                                         r"default '1' vs '2'".format(kind, kind)):
        _build({"instances": {"one": _rt(kind, "1", "3"), "two": _rt(kind, "2", "1")}})


def test_a_shared_runtime_that_agrees_renders_and_an_own_dir_separates():
    _build({"instances": {"one": _rt("nvm", "20"), "two": _rt("nvm", "20", "18")}})
    _build({"instances": {"one": _rt("nvm", "20"), "two": _rt("nvm", "18", dir="/opt/nvm-two")}})


def test_a_shared_runtime_with_another_rev_fails():
    with pytest.raises(ValueError, match=r"rev 'v2.4.0' vs 'v2.3.0'"):
        _build({"instances": {"one": _rt("pyenv", "3.12.4"), "two": _rt("pyenv", "3.12.4", rev="v2.3.0")}})


def test_path_claims_and_runtime_sharing_normalize_double_slashes():
    with pytest.raises(ValueError, match=r"/opt/shared \(one:dirs.d and two:dirs.d\)"):
        _build({"instances": {"one": {"install_dir": None, "dirs": {"d": "/opt/shared"}},
                              "two": {"install_dir": None, "dirs": {"d": "//opt/shared"}}}})
    with pytest.raises(ValueError, match=r"nvm /usr/local/nvm is shared by one and two"):
        _build({"instances": {"one": _rt("nvm", "20", dir="/usr/local/nvm"),
                              "two": _rt("nvm", "22", dir="/usr/local//nvm")}})


def test_runtime_sharing_still_checks_nvm_when_pyenv_is_invalid():
    one = dict(_rt("nvm", "20"), pyenv={"versions": "not-a-list"})
    with pytest.raises(ValueError, match=r"nvm /usr/local/nvm is shared by one and two"):
        _build({"instances": {"one": one, "two": _rt("nvm", "22")}, "filter": "name: two"})


def test_user_group_null_falls_back_to_user_name_everywhere():
    states = _build({"instances": {"a": {
        "install_dir": "/opt/a",
        "user": {"manage": True, "name": "app", "group": None},
        "config": {"c": {"name": "/opt/a/c", "contents": "grp={user_group}"}},
        "dirs": {"d": "/opt/a/d"},
    }}})
    by_id = {s["id"]: s for s in states}
    assert by_id["appsvc_a_user_group"]["kwargs"]["name"] == "app"
    assert by_id["appsvc_a_user"]["kwargs"]["groups"] == ["app"]
    assert by_id["appsvc_a_install_dir"]["kwargs"]["group"] == "app"
    assert by_id["appsvc_a_dir_d"]["kwargs"]["group"] == "app"
    assert by_id["appsvc_a_config_c"]["kwargs"]["group"] == "app"
    assert by_id["appsvc_a_config_c"]["kwargs"]["contents"] == "grp=app"


# ── stages ────────────────────────────────────────────────────────────────────

def _nop(stage):
    return {"state": "test.nop", "id": "appsvc_stage_{}_empty".format(stage), "kwargs": {}}


def _instance_ids(states, name):
    prefix = "appsvc_{}_".format(name)
    return [s["id"] for s in states if s["id"].startswith(prefix)]


def test_stages_plain_apply_runs_all_and_stage_entrypoint_scopes():
    instances = {
        "boot": dict(PLAIN, stage="bootstrap", cron={"gc": JOB}),
        "db": dict(PLAIN, stage="infra", cron={"gc": JOB}),
        "vm": VMAGENT,          # inherits stage: monitoring from preset
        "shop": SHOP,           # omitted -> app
    }
    all_states = _build({"instances": instances})
    for name in ("boot", "db", "vm", "shop"):
        assert _instance_ids(all_states, name), name

    for stage, expected in (("bootstrap", "boot"), ("infra", "db"), ("monitoring", "vm"), ("app", "shop")):
        states = _build({"instances": instances}, stage=stage)
        present = {name for name in instances if _instance_ids(states, name)}
        assert present == {expected}
        # equivalent via appsvc:filter
        filtered = _build({"instances": instances, "filter": "stage: " + stage})
        present_f = {name for name in instances if _instance_ids(filtered, name)}
        assert present_f == {expected}


def test_stage_layering_preset_override_and_null_reset():
    # vmagent preset sets stage: monitoring; instance null resets to app;
    # pillar preset override changes the default for every vmagent instance.
    instances = {
        "vm_default": VMAGENT,
        "vm_app": dict(VMAGENT, stage=None),
        "vm_infra": dict(VMAGENT, stage="infra"),
    }
    assert {n for n in instances if _instance_ids(_build({"instances": instances}, stage="monitoring"), n)} == {"vm_default"}
    assert {n for n in instances if _instance_ids(_build({"instances": instances}, stage="app"), n)} == {"vm_app"}
    assert {n for n in instances if _instance_ids(_build({"instances": instances}, stage="infra"), n)} == {"vm_infra"}

    # appsvc:presets:vmagent overrides the bundled preset's stage
    states = _build({"instances": {"vm": VMAGENT}, "presets": {"vmagent": {"stage": "infra"}}}, stage="infra")
    assert _instance_ids(states, "vm")
    assert _build({"instances": {"vm": VMAGENT}, "presets": {"vmagent": {"stage": "infra"}}}, stage="monitoring") == [_nop("monitoring")]


def test_stage_preserves_cross_stage_scrape_collection_and_collision_checks():
    app_with_scrape = dict(SHOP, scrape={"vmagent": "vm", "config": [{"job_name": "shop_metrics"}]})
    states = _build({"instances": {"vm": VMAGENT, "shop": app_with_scrape}}, stage="monitoring")
    assert _instance_ids(states, "vm") and not _instance_ids(states, "shop")
    prom = [s for s in states if s["id"] == "appsvc_vm_config_promscrape.yml"][0]["kwargs"]["contents"]
    assert "shop_metrics" in prom

    # Host-wide path clash across stages still fails when applying only one stage.
    with pytest.raises(ValueError, match="host paths declared more than once"):
        _build({"instances": {
            "a": {"install_dir": None, "stage": "app", "dirs": {"d": "/opt/shared"}},
            "b": {"install_dir": None, "stage": "bootstrap", "dirs": {"d": "/opt/shared"}},
        }}, stage="app")


def test_stage_entrypoint_filter_combinations_and_logging():
    instances = {
        "vm1": VMAGENT,
        "vm2": dict(VMAGENT, install_dir="/opt/services/vmagent/vm2"),
        "shop": SHOP,
    }
    # stage entrypoint AND name AND block
    states = _build({"instances": instances, "filter": "name: vm1; block: config"}, stage="monitoring")
    assert [s["id"] for s in states] == ["appsvc_vm1_config_promscrape.yml"]

    # stage entrypoint + stage: clause in filter -> fail loud
    with pytest.raises(ValueError, match="appsvc.app cannot be combined with a 'stage:' clause"):
        _build({"instances": instances, "filter": "stage: monitoring"}, stage="app")

    # stage entrypoint + CI deploy -> fail loud
    with pytest.raises(ValueError, match="appsvc:_ci_deploy_docker_v1 cannot be combined with appsvc.app"):
        _build({"instances": {"shop": DOCK},
                "_ci_deploy_docker_v1": {"instance": "shop", "container": "app", "image": "img:1"}},
               stage="app")

    # empty stage logs debug (no warning) when no filter, warning when filter was given
    log_quiet = Log()
    assert _build({"instances": {"shop": SHOP}}, log=log_quiet, stage="bootstrap") == [_nop("bootstrap")]
    assert [lvl for lvl, _ in log_quiet.messages] == ["debug"]
    log_warn = Log()
    assert _build({"instances": {"shop": SHOP}, "filter": "name: nope"}, log=log_warn, stage="app") == []
    assert [lvl for lvl, _ in log_warn.messages] == ["warning"]


def test_stage_entrypoint_qualifies_rabbitmq_endpoint_state_id():
    ep = {"api_url": "http://mq.internal:15672", "api_user": "admin", "api_password": "secret"}
    instances = {
        "boot": {"install_dir": None, "stage": "bootstrap",
                 "rabbitmq": {"defaults": ep, "vhosts": {"/boot": {}}}},
        "shop": {"install_dir": None, "stage": "app",
                 "rabbitmq": {"defaults": ep, "vhosts": {"/shop": {}}}},
    }
    all_ids = [s["id"] for s in _build({"instances": instances}) if s["id"].startswith("appsvc_rabbitmq_")]
    assert all_ids == ["appsvc_rabbitmq_mq.internal_15672"]

    boot_ids = [s["id"] for s in _build({"instances": instances}, stage="bootstrap")
                if s["id"].startswith("appsvc_rabbitmq_")]
    app_ids = [s["id"] for s in _build({"instances": instances}, stage="app")
               if s["id"].startswith("appsvc_rabbitmq_")]
    assert boot_ids == ["appsvc_rabbitmq_bootstrap_mq.internal_15672"]
    assert app_ids == ["appsvc_rabbitmq_app_mq.internal_15672"]


def test_empty_stage_emits_one_nop_so_salt_exits_zero():
    # Salt exits non-zero for an SLS with no states; an empty stage is not a failure.
    assert _build({}, stage="infra") == [_nop("infra")]
    assert _build({"instances": {"shop": SHOP}}, stage="infra") == [_nop("infra")]
    # Whitespace-only filter is "no filter", and a zero-state instance in the stage
    # also yields one no-op so Salt still exits zero.
    assert _build({"instances": {"shop": SHOP}, "filter": "   ; "}, stage="infra") == [_nop("infra")]
    inert = {"install_dir": None, "stage": "infra", "logrotate": {"manage": False}}
    assert _build({"instances": {"noop": inert}}, stage="infra") == [_nop("infra")]
    # A stage with instances, plain appsvc, and a filter matching nothing stay as they were.
    assert not any(s["state"] == "test.nop" for s in _build({"instances": {"shop": SHOP}}, stage="app"))
    assert _build({}) == []
    assert _build({"instances": {"shop": SHOP}, "filter": "name: nope"}, stage="app") == []
