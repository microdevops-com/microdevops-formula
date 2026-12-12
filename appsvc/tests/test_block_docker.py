"""blocks/docker.py through dispatch(): the states and requisites of the
docker block for a normal apply, ci_deploy_only containers, a full deploy, a
CI deploy and delete."""

import json
import shlex

import pytest

from appsvc_lib.core import merge
from appsvc_lib.dispatch import dispatch
from appsvc_lib.docker import docker_plan
from appsvc_lib.plan import Plan
from test_dispatch import _settings, _states, dangling

REGISTRY = "registry.example.com:5001"
LOGIN = {"registry": REGISTRY, "username": "salt", "password": "s3cret-pw"}
OTHER = {"registry": REGISTRY, "username": "salt", "password": "other-pw"}
SCRIPT = "salt://appsvc/files/scripts/appsvc_docker/appsvc_docker.py"

DOCKER = {
    "install_dir": "/srv/shop",
    "config": {"nginx_inc": {"name": "/srv/shop/nginx.inc", "contents": "x\n"}},
    "commands": {"warm": {"cmd": "true"}},
    "docker": {
        "defaults": {"registry_login": LOGIN, "networks": ["shop"], "log_driver": "json-file",
                     "log_opt": {"max-size": "10m"}},
        "containers": {
            "app": {
                "image": REGISTRY + "/shop/app:master", "pull": "always", "ci_deploy_only": True,
                "watch": ["config:nginx_inc"], "stop_timeout": 2100, "shutdown_timeout": 2100,
                "environment": {"APP_ENV": "prod"}, "binds": ["{install_dir}/data:/app/data:rw"],
                "environment_file": {"target": "/app/.env", "target_uid": 33, "vars": {"DB_PASSWORD": "pw"}},
                "exec": {"preload": {"cmd": ["/app/preload.sh"], "user": "www-data", "when": "on_change"},
                         "reset": {"cmd": ["sh", "-c", "php reset.php"], "when": "always"}}},
            "web": {"image": REGISTRY + "/shop/web:1", "name": "shop-web", "port_bindings": ["127.0.0.1:8080:80"]},
            "db": {"image": "postgres:16.4", "registry_login": None, "log_driver": "none", "log_opt": None},
            "old": {"delete": True, "environment_file": {"target": "/x", "target_uid": 0, "vars": {}}},
        }},
}


def emit(instance=DOCKER, blocks=None, full=False, deploy=None):
    plan = Plan()
    settings = _settings("shop", instance)
    dispatch(plan, ["appsvc", "shop"], settings, blocks, full=full, deploy=deploy)
    return _states(plan)


def only(states, prefix):
    """The ids of the states of the docker block for one container."""
    return [state_id for (_, state_id) in states if state_id.startswith("appsvc_shop_docker_" + prefix)]


def kwargs_of(states, module, state_id):
    return states[module, state_id][1]


def containers_of(instance=DOCKER):
    settings = _settings("shop", instance)
    return docker_plan(settings["docker"], "shop", list(settings["config"]))


# ── normal apply ──────────────────────────────────────────────────────────────

def test_normal_apply_skips_the_ci_container_with_a_note_and_a_mark():
    states = emit()
    assert dangling(states) == []
    app = only(states, "app")
    assert app == ["appsvc_shop_docker_app_skipped", "appsvc_shop_docker_app_mark"]
    function, skipped = states["test", "appsvc_shop_docker_app_skipped"]
    assert function == "succeed_without_changes" and list(skipped) == ["name"]
    assert "shop-app" in skipped["name"] and "_ci_deploy_docker_v1" in skipped["name"] \
        and "ci_deploy_docker_full" in skipped["name"]
    mark = kwargs_of(states, "cmd", "appsvc_shop_docker_app_mark")
    assert mark["onchanges_any"] == [("file", "appsvc_shop_config_nginx_inc")]
    assert mark["name"] == SCRIPT + " mark --container shop-app"
    assert mark["stateful"] == [{"test_name": SCRIPT + " mark --container shop-app --dry-run"}]
    assert ("file", "appsvc_shop_docker_app_envfile") not in states          # written only by a deploy
    assert ("docker_container", "appsvc_shop_docker_app") not in states


def test_skipped_container_without_watch_has_no_mark():
    instance = merge(DOCKER, {"docker": {"containers": {"app": {"watch": []}}}})
    assert only(emit(instance), "app") == ["appsvc_shop_docker_app_skipped"]


def test_plain_container_states_and_requisites():
    states = emit()
    assert only(states, "web") == ["appsvc_shop_docker_web"]
    function, web = states["docker_container", "appsvc_shop_docker_web"]
    assert function == "running"
    pull = ("cmd", "appsvc_shop_docker_pull_shared")
    assert web == {
        "name": "shop-web", "image": REGISTRY + "/shop/web:1",
        "restart_policy": "unless-stopped", "networks": ["shop"], "log_driver": "json-file",
        "log_opt": {"max-size": "10m"}, "port_bindings": ["127.0.0.1:8080:80"],
        "require": [pull, ("file", "appsvc_shop_install_dir"), ("file", "appsvc_shop_config_nginx_inc")]}
    assert "watch" not in web and "watch_action" not in web and "detach" not in web


def test_pull_states_one_per_config_dir_with_credentials_on_stdin():
    states = emit()
    function, shared = states["cmd", "appsvc_shop_docker_pull_shared"]
    assert function == "script"
    assert shared["name"] == SCRIPT + " pull --config /root/.docker/appsvc/shop/shared"
    assert shared["stateful"] == [{"test_name": shared["name"] + " --dry-run"}]
    assert shared["stdin_raw_newlines"] is True and shared["output_loglevel"] == "quiet"
    assert not {"bg", "use_vt"} & set(shared)
    assert json.loads(shared["stdin"]) == {
        "registry_login": LOGIN, "images": [{"image": REGISTRY + "/shop/web:1", "pull": "missing"}]}
    # the password rides on stdin only
    assert "s3cret-pw" not in shared["name"] and "s3cret-pw" not in shared["stateful"][0]["test_name"]
    _, own = states["cmd", "appsvc_shop_docker_pull_containers_db"]
    assert own["name"] == SCRIPT + " pull --config /root/.docker/appsvc/shop/containers/db"
    assert json.loads(own["stdin"]) == {"registry_login": None, "images": [{"image": "postgres:16.4", "pull": "missing"}]}
    assert kwargs_of(states, "docker_container", "appsvc_shop_docker_db")["require"][0] == (
        "cmd", "appsvc_shop_docker_pull_containers_db")
    # skipped and deleted containers add nothing to a pull
    assert REGISTRY + "/shop/app:master" not in shared["stdin"]


def test_a_container_keyed_shared_with_its_own_login_does_not_collide_with_the_shared_pull():
    instance = merge(DOCKER, {"docker": {"containers": {"shared": {
        "image": "x:1", "name": "shop-shared", "registry_login": OTHER}}}})
    states = emit(instance)
    assert ("cmd", "appsvc_shop_docker_pull_shared") in states
    own = kwargs_of(states, "cmd", "appsvc_shop_docker_pull_containers_shared")
    assert own["name"].endswith("--config /root/.docker/appsvc/shop/containers/shared")
    assert json.loads(own["stdin"])["registry_login"] == OTHER
    assert dangling(states) == []


def test_one_pull_lists_every_image_of_its_directory_and_always_wins():
    instance = merge(DOCKER, {"docker": {"containers": {
        "web2": {"image": REGISTRY + "/shop/web:1", "name": "shop-web2", "pull": "always"},
        "web3": {"image": REGISTRY + "/shop/web3:1", "name": "shop-web3"}}}})
    stdin = json.loads(kwargs_of(emit(instance), "cmd", "appsvc_shop_docker_pull_shared")["stdin"])
    assert stdin["images"] == [{"image": REGISTRY + "/shop/web:1", "pull": "always"},
                               {"image": REGISTRY + "/shop/web3:1", "pull": "missing"}]


def test_container_requires_what_dispatch_prepared_and_post_commands_wait_for_it():
    states = emit()
    web = kwargs_of(states, "docker_container", "appsvc_shop_docker_web")
    assert ("file", "appsvc_shop_config_nginx_inc") in web["require"]
    warm = kwargs_of(states, "cmd", "appsvc_shop_cmd_warm")
    for ref in (("docker_container", "appsvc_shop_docker_web"), ("docker_container", "appsvc_shop_docker_db")):
        assert ref in warm["require"]
    assert ("docker_container", "appsvc_shop_docker_app") not in warm["require"]    # skipped
    ids = [state_id for _, state_id in states]
    assert ids.index("appsvc_shop_docker_web") < ids.index("appsvc_shop_cmd_warm")


def test_filter_without_docker_or_with_only_docker():
    assert not [s for _, s in emit(blocks={"config", "commands"}) if "_docker_" in s]
    states = emit(blocks={"docker"})
    assert dangling(states) == []
    assert {s for _, s in states if "_docker_" not in s} == set()
    # config is filtered out: a watch has nothing to watch, nothing is marked
    assert ("cmd", "appsvc_shop_docker_app_mark") not in states


# ── full deploy ───────────────────────────────────────────────────────────────

def test_full_deploys_the_ci_container_with_its_pillar_image():
    states = emit(full=True)
    assert dangling(states) == []
    assert only(states, "app") == [
        "appsvc_shop_docker_app_envfile", "appsvc_shop_docker_app_mark", "appsvc_shop_docker_app_replace",
        "appsvc_shop_docker_app", "appsvc_shop_docker_app_clear", "appsvc_shop_docker_app_restore",
        "appsvc_shop_docker_app_exec_preload",
        "appsvc_shop_docker_app_exec_reset"]
    assert ("test", "appsvc_shop_docker_app_skipped") not in states
    env = ("file", "appsvc_shop_docker_app_envfile")
    mark = ("cmd", "appsvc_shop_docker_app_mark")
    replace = ("cmd", "appsvc_shop_docker_app_replace")
    pull = ("cmd", "appsvc_shop_docker_pull_shared")
    config = ("file", "appsvc_shop_config_nginx_inc")

    function, envfile = states[env]
    assert function == "managed"
    assert envfile == {"name": "/etc/appsvc/docker/shop-app.env", "contents": "DB_PASSWORD=pw\n", "user": 33,
                       "group": 0, "mode": "0400", "show_changes": False, "makedirs": True, "dir_mode": "0700"}
    mark_kwargs = states[mark][1]
    assert mark_kwargs["onchanges_any"] == [env, config]
    assert mark_kwargs["name"] == SCRIPT + " mark --container shop-app"
    replace_kwargs = states[replace][1]
    assert replace_kwargs["name"] == SCRIPT + " replace --container shop-app --timeout 2100"
    # the replacement waits for everything the container waits for (prepared + changed)
    assert replace_kwargs["require"] == [mark, pull, env, config, ("file", "appsvc_shop_install_dir")]
    container = kwargs_of(states, "docker_container", "appsvc_shop_docker_app")
    assert container["name"] == "shop-app" and container["image"] == REGISTRY + "/shop/app:master"
    assert container["require"] == [pull, replace, ("file", "appsvc_shop_install_dir"), config]
    assert container["binds"] == ["/srv/shop/data:/app/data:rw", "/etc/appsvc/docker/shop-app.env:/app/.env:ro"]
    assert container["stop_timeout"] == 2100 and container["shutdown_timeout"] == 2100
    assert container["environment"] == {"APP_ENV": "prod"}
    clear = kwargs_of(states, "cmd", "appsvc_shop_docker_app_clear")
    assert clear["name"] == SCRIPT + " clear --container shop-app"
    assert clear["require"] == [("docker_container", "appsvc_shop_docker_app")]
    restore = kwargs_of(states, "cmd", "appsvc_shop_docker_app_restore")
    assert restore["name"] == SCRIPT + " restore --container shop-app"
    assert restore["onfail"] == [("docker_container", "appsvc_shop_docker_app")] and "require" not in restore
    stdin = json.loads(kwargs_of(states, "cmd", "appsvc_shop_docker_pull_shared")["stdin"])
    assert {"image": REGISTRY + "/shop/app:master", "pull": "always"} in stdin["images"]


def test_without_env_file_or_watch_there_is_no_marker_machinery():
    # Salt replaces such a container itself (a new one under a temporary name first)
    states = emit()
    assert only(states, "web") == ["appsvc_shop_docker_web"]
    assert only(states, "db") == ["appsvc_shop_docker_db"]


def test_env_file_alone_marks_and_replaces_without_watch_refs():
    instance = merge(DOCKER, {"docker": {"containers": {"app": {"watch": [], "ci_deploy_only": False}}}})
    states = emit(instance)
    mark = kwargs_of(states, "cmd", "appsvc_shop_docker_app_mark")
    assert mark["onchanges_any"] == [("file", "appsvc_shop_docker_app_envfile")]
    replace = kwargs_of(states, "cmd", "appsvc_shop_docker_app_replace")
    assert replace["require"] == [("cmd", "appsvc_shop_docker_app_mark"),
                                  ("cmd", "appsvc_shop_docker_pull_shared"),
                                  ("file", "appsvc_shop_docker_app_envfile"),
                                  ("file", "appsvc_shop_install_dir"), ("file", "appsvc_shop_config_nginx_inc")]


def test_watch_only_with_config_filtered_out_still_replaces_a_pending_marker():
    # a deploy run selects only `docker`: a marker an earlier normal apply left must be honoured
    instance = merge(DOCKER, {"docker": {"containers": {"app": {"environment_file": None}}}})
    states = emit(instance, blocks={"docker"}, full=True)
    assert dangling(states) == []
    assert ("cmd", "appsvc_shop_docker_app_mark") not in states
    assert kwargs_of(states, "cmd", "appsvc_shop_docker_app_replace")["require"] == [
        ("cmd", "appsvc_shop_docker_pull_shared")]
    assert ("cmd", "appsvc_shop_docker_app_clear") in states
    assert ("cmd", "appsvc_shop_docker_app_restore") in states


# ── exec ──────────────────────────────────────────────────────────────────────

def test_exec_commands_in_declaration_order():
    states = emit(full=True)
    container = ("docker_container", "appsvc_shop_docker_app")
    function, preload = states["cmd", "appsvc_shop_docker_app_exec_preload"]
    assert function == "run"
    assert preload == {"name": "docker exec -u www-data shop-app /app/preload.sh", "onchanges": [container]}
    _, reset = states["cmd", "appsvc_shop_docker_app_exec_reset"]
    assert reset["name"] == "docker exec shop-app sh -c 'php reset.php'"
    assert reset["require"] == [container, ("cmd", "appsvc_shop_docker_app_exec_preload")]
    assert "onchanges" not in reset
    ids = [state_id for _, state_id in states]
    assert ids.index("appsvc_shop_docker_app_exec_preload") < ids.index("appsvc_shop_docker_app_exec_reset")
    warm = kwargs_of(states, "cmd", "appsvc_shop_cmd_warm")
    assert ("cmd", "appsvc_shop_docker_app_exec_reset") in warm["require"]


def test_exec_quotes_every_argument_and_an_int_user():
    instance = merge(DOCKER, {"docker": {"containers": {"web": {"exec": {
        "q": {"cmd": ["echo", "a b", "$HOME", "it's"], "user": 33, "when": "always"}}}}}})
    states = emit(instance)
    name = kwargs_of(states, "cmd", "appsvc_shop_docker_web_exec_q")["name"]
    assert name == "docker exec -u 33 shop-web echo 'a b' '$HOME' " + shlex.quote("it's")
    assert shlex.split(name)[-4:] == ["echo", "a b", "$HOME", "it's"]


# ── CI deploy ─────────────────────────────────────────────────────────────────

DEPLOY = {"container": "app", "image": REGISTRY + "/shop/app:feature-x", "environment": {},
          "environment_file_vars": {}}


def test_ci_deploy_touches_only_its_container_with_its_image_and_always_pulls():
    states = emit(blocks={"docker"}, deploy=DEPLOY)
    assert dangling(states) == []
    assert {state_id for _, state_id in states} == {
        "appsvc_shop_docker_pull_shared", "appsvc_shop_docker_app_envfile", "appsvc_shop_docker_app_mark",
        "appsvc_shop_docker_app_replace",
        "appsvc_shop_docker_app", "appsvc_shop_docker_app_clear", "appsvc_shop_docker_app_restore",
        "appsvc_shop_docker_app_exec_preload",
        "appsvc_shop_docker_app_exec_reset"}
    container = kwargs_of(states, "docker_container", "appsvc_shop_docker_app")
    assert container["image"] == REGISTRY + "/shop/app:feature-x"
    stdin = json.loads(kwargs_of(states, "cmd", "appsvc_shop_docker_pull_shared")["stdin"])
    assert stdin["images"] == [{"image": REGISTRY + "/shop/app:feature-x", "pull": "always"}]
    assert stdin["registry_login"] == LOGIN


def test_ci_deploy_variables_go_under_pillar_and_ignored_keys_are_named_not_valued():
    deploy = dict(DEPLOY, environment={"APP_ENV": "ci-secret-1", "RELEASE": "feature-x"},
                  environment_file_vars={"DB_PASSWORD": "ci-secret-2", "API_KEY": "k"})
    states = emit(blocks={"docker"}, deploy=deploy)
    container = kwargs_of(states, "docker_container", "appsvc_shop_docker_app")
    assert container["environment"] == {"APP_ENV": "prod", "RELEASE": "feature-x"}
    assert kwargs_of(states, "file", "appsvc_shop_docker_app_envfile")["contents"] == "API_KEY=k\nDB_PASSWORD=pw\n"
    function, ignored = states["test", "appsvc_shop_docker_app_ci_ignored"]
    assert function == "succeed_without_changes"
    assert "APP_ENV" in ignored["name"] and "DB_PASSWORD" in ignored["name"]
    assert "ci-secret" not in ignored["name"] and "pw" not in ignored["name"].replace("password", "")


def test_ci_deploy_without_clashes_has_no_ignored_state():
    states = emit(blocks={"docker"}, deploy=dict(DEPLOY, environment={"RELEASE": "x"}))
    assert ("test", "appsvc_shop_docker_app_ci_ignored") not in states


def test_ci_deploy_of_an_unknown_container_fails():
    with pytest.raises(ValueError, match="deploy of container 'nope'"):
        emit(blocks={"docker"}, deploy=dict(DEPLOY, container="nope"))


# ── delete ────────────────────────────────────────────────────────────────────

def test_delete_is_one_helper_call_and_removes_the_env_file():
    states = emit()
    assert only(states, "old") == ["appsvc_shop_docker_old_delete", "appsvc_shop_docker_old_envfile"]
    function, delete = states["cmd", "appsvc_shop_docker_old_delete"]
    assert function == "script"
    assert delete["name"] == SCRIPT + " delete --container shop-old"
    assert delete["stateful"] == [{"test_name": delete["name"] + " --dry-run"}]
    assert "require" not in delete and "stdin" not in delete
    function, absent = states["file", "appsvc_shop_docker_old_envfile"]
    assert function == "absent" and absent["name"] == "/etc/appsvc/docker/shop-old.env"
    assert absent["require"] == [("cmd", "appsvc_shop_docker_old_delete")]
    assert ("docker_container", "appsvc_shop_docker_old") not in states


def test_delete_runs_on_full_and_never_in_a_deploy_of_another_container():
    assert "appsvc_shop_docker_old_delete" in [s for _, s in emit(full=True)]
    states = emit(blocks={"docker"}, deploy=DEPLOY)
    assert not only(states, "old") and not only(states, "web") and not only(states, "db")


def test_delete_uses_the_containers_shutdown_timeout():
    instance = merge(DOCKER, {"docker": {"containers": {"old": {"shutdown_timeout": 300}}}})
    assert emit(instance)[("cmd", "appsvc_shop_docker_old_delete")][1]["name"].endswith("--timeout 300")


def test_instance_without_docker_emits_nothing_and_manage_false_too():
    assert not [s for _, s in emit({"install_dir": "/srv/x"}) if "_docker_" in s]
    off = merge(DOCKER, {"docker": {"manage": False}})
    assert not [s for _, s in emit(off) if "_docker_" in s]


def test_a_failed_pre_command_never_removes_the_running_container():
    # replace stops and removes the old container: it must wait for everything
    # the new one waits for, or a failed pre command leaves no container at all
    # (the marker survives and the next apply replaces it).
    instance = merge(DOCKER, {"commands": {"migrate": {"cmd": "true", "phase": "pre"}},
                              "docker": {"containers": {"app": {"ci_deploy_only": False}}}})
    states = emit(instance)
    container = kwargs_of(states, "docker_container", "appsvc_shop_docker_app")
    replace = kwargs_of(states, "cmd", "appsvc_shop_docker_app_replace")
    assert ("cmd", "appsvc_shop_cmd_migrate") in container["require"]
    assert set(container["require"]) - {("cmd", "appsvc_shop_docker_app_replace")} <= set(replace["require"])


def test_post_commands_wait_for_a_requested_container_deletion():
    states = emit()
    warm = kwargs_of(states, "cmd", "appsvc_shop_cmd_warm")
    assert ("cmd", "appsvc_shop_docker_old_delete") in warm["require"]
    assert ("file", "appsvc_shop_docker_old_envfile") in warm["require"]
    # a delete without an environment file adds only the cmd
    instance = merge(DOCKER, {"docker": {"containers": {"old": {"environment_file": None}}}})
    states = emit(instance)
    warm = kwargs_of(states, "cmd", "appsvc_shop_cmd_warm")
    assert ("cmd", "appsvc_shop_docker_old_delete") in warm["require"]
    assert not [r for r in warm["require"] if r[1].endswith("old_envfile")]
