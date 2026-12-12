"""lib/docker.py: docker_plan validation, defaults merge, placeholders,
registry config directories, container names, env files, CI merge."""

import os

import pytest
import yaml

from appsvc_lib.core import deep_format
from appsvc_lib.docker import (OLD_SUFFIX, check_ci_request, check_container_names, check_env, docker_plan, merge_ci,
                               render_env_file)

with open(os.path.join(os.path.dirname(__file__), "..", "defaults.yaml")) as _f:
    SHIPPED = yaml.safe_load(_f)["docker"]

LOGIN = {"registry": "registry.example.com:5001", "username": "salt", "password": "s3cret"}
OTHER = {"registry": "registry.example.com:5001", "username": "salt", "password": "other"}


def plan(containers, defaults=None, instance="shop", config_keys=(), **top):
    """docker_plan over the shipped defaults.yaml `docker` section, {name} expanded (phase 1) as in production."""
    shipped = deep_format(SHIPPED["defaults"], {"name": instance})
    docker = {"manage": True, "defaults": dict(shipped, **(defaults or {})), "containers": containers}
    docker.update(top)
    return docker_plan(docker, instance, config_keys)


def one(entry, **kwargs):
    return plan({"app": entry}, **kwargs)[0]


# ── shape, defaults, placeholders ─────────────────────────────────────────────

def test_no_docker_no_plan():
    assert docker_plan(None, "shop") == []
    assert docker_plan({}, "shop") == []
    assert docker_plan({"containers": {"a": {"image": "x"}}, "manage": False}, "shop") == []


def test_defaults_merge_name_and_placeholders():
    containers = plan(
        {"app": {"image": "app:1", "binds": ["/srv/{container}:/data"], "environment": {"N": "{container_name}"}},
         "db": {"image": "postgres:16", "name": "db-{container}", "pull": "always"}},
        defaults={"networks": ["shop"], "environment": {"A": 1}})
    app, db = containers
    assert (app["key"], app["name"], app["pull"]) == ("app", "shop-app", "missing")
    assert app["salt"] == {"restart_policy": "unless-stopped", "networks": ["shop"], "binds": ["/srv/app:/data"],
                           "environment": {"A": "1", "N": "shop-app"}}
    assert (db["name"], db["pull"], db["image"]) == ("db-db", "always", "postgres:16")
    assert [c["key"] for c in containers] == ["app", "db"]
    assert app["salt"]["networks"] == ["shop"] and app["salt"]["restart_policy"] == "unless-stopped"


def test_defaults_name_resolved_with_the_instance_name():
    # lib/build.py expands {name} (phase 1) before docker_plan runs
    shipped = dict(SHIPPED["defaults"], name="shop-{container}")
    [app] = docker_plan({"defaults": shipped, "containers": {"app": {"image": "x"}}}, "shop")
    assert app["name"] == "shop-app"


def test_container_overrides_defaults_deeply():
    [app] = plan({"app": {"image": "x", "log_opt": {"max-file": "9"}}},
                 defaults={"log_driver": "json-file", "log_opt": {"max-size": "10m", "max-file": "5"}})[0:1]
    assert app["salt"]["log_opt"] == {"max-size": "10m", "max-file": "9"}


def test_image_goes_apart_from_the_salt_arguments():
    app = one({"image": "app:1", "stop_timeout": 30, "port_bindings": ["127.0.0.1:9000:9000"]})
    assert app["image"] == "app:1" and "image" not in app["salt"]
    assert app["salt"]["stop_timeout"] == 30 and app["salt"]["port_bindings"] == ["127.0.0.1:9000:9000"]
    assert app["shutdown_timeout"] is None and "shutdown_timeout" not in app["salt"]
    assert one({"image": "x", "shutdown_timeout": 2100})["shutdown_timeout"] == 2100


def test_null_pass_through_value_is_dropped():
    assert "networks" not in one({"image": "x", "networks": None}, defaults={"networks": ["a"]})["salt"]


@pytest.mark.parametrize("entry, match", [
    ({"image": "x", "detach": True}, "unknown key.*detach"),
    ({"image": "x", "auto_remove": True}, "unknown key.*auto_remove"),
    ({"image": "x", "host_config": {}}, "unknown key.*host_config"),
    ({"image": "x", "lxc_conf": {}}, "unknown key.*lxc_conf"),
    ({"image": "x", "publish": ["1:1"]}, "unknown key.*publish"),       # a Salt alias: no aliases
    ({"image": "x", "env": {}}, "unknown key.*env"),
    ({"image": "x", "cmd": "a"}, "unknown key.*cmd"),
    ({"image": "x", "typo": 1}, "unknown key.*typo"),
    ({}, "`image` is required"),
    ({"image": ""}, "`image` is required"),
    ({"image": 5}, "`image` is required"),
    ({"image": "x", "delete": "yes"}, "`delete` must be true or false"),
    ({"image": "x", "ci_deploy_only": 1}, "`ci_deploy_only` must be true or false"),
    ({"image": "x", "pull": "sometimes"}, "`pull` must be missing or always"),
    ({"image": "x", "name": "-bad"}, "invalid container `name`"),
    ({"image": "x", "name": "a b"}, "invalid container `name`"),
    ({"image": "x", "name": "{other}"}, "invalid container `name`"),
    ({"image": "x", "name": "api.appsvc-old"}, "appsvc reserves"),
    ({"image": "x", "name": ""}, "`name` must be a non-empty string"),
    ({"image": "x", "shutdown_timeout": "30"}, "`shutdown_timeout` must be a number"),
    ({"image": "x", "shutdown_timeout": True}, "`shutdown_timeout` must be a number"),
    ({"image": "x", "binds": "a:b"}, "`binds` must be a list of strings"),
    ({"image": "x", "binds": [1]}, "`binds` must be a list of strings"),
    ({"image": "x", "environment": ["A=1"]}, "environment: must be a mapping"),
])
def test_container_validation_fails_loud(entry, match):
    with pytest.raises(ValueError, match=match):
        one(entry)


def test_unknown_key_in_defaults_and_top_level_and_shapes():
    with pytest.raises(ValueError, match="docker:defaults: unknown key.*bogus"):
        plan({"app": {"image": "x"}}, defaults={"bogus": 1})
    with pytest.raises(ValueError, match="docker: unknown key.*containerz"):
        docker_plan({"containerz": {}}, "shop")
    with pytest.raises(ValueError, match="docker: must be a mapping"):
        docker_plan(["a"], "shop")
    with pytest.raises(ValueError, match="docker.containers must be a keyed map"):
        docker_plan({"defaults": SHIPPED["defaults"], "containers": ["a"]}, "shop")
    with pytest.raises(ValueError, match="docker:defaults: must be a mapping"):
        docker_plan({"defaults": ["a"]}, "shop")
    with pytest.raises(ValueError, match="app: must be a mapping"):
        plan({"app": "x"})
    with pytest.raises(ValueError, match="invalid key"):
        plan({"a/b": {"image": "x"}})
    with pytest.raises(ValueError, match="quote it"):
        plan({123: {"image": "x"}})


def test_delete_needs_no_image_but_is_still_validated():
    [old] = plan({"old": {"delete": True}})
    assert old["delete"] is True and old["image"] is None
    with pytest.raises(ValueError, match="unknown key.*typo"):
        plan({"old": {"delete": True, "typo": 1}})


def test_missing_pull_default_is_not_invented():
    with pytest.raises(ValueError, match="`pull` must be missing or always, got None"):
        docker_plan({"containers": {"a": {"image": "x", "name": "a"}}}, "shop")


# ── log_opt trap ──────────────────────────────────────────────────────────────

def test_log_opt_without_log_driver_fails_naming_the_trap():
    with pytest.raises(ValueError, match="`log_opt` without `log_driver`.*`none`"):
        one({"image": "x", "log_opt": {"max-size": "10m"}})


def test_log_driver_from_defaults_satisfies_log_opt():
    app = one({"image": "x", "log_opt": {"max-size": "10m"}}, defaults={"log_driver": "json-file"})
    assert app["salt"]["log_driver"] == "json-file"
    assert one({"image": "x", "log_driver": "none"})["salt"]["log_driver"] == "none"


# ── registry config directories ───────────────────────────────────────────────

def test_config_dir_shared_when_the_login_is_the_defaults_login():
    containers = plan({"a": {"image": "x", "name": "a"}, "b": {"image": "y", "name": "b", "registry_login": OTHER},
                       "c": {"image": "z", "name": "c", "registry_login": dict(LOGIN)}},
                      defaults={"registry_login": LOGIN})
    assert [(c["key"], c["config_dir"], c["config_shared"]) for c in containers] == [
        ("a", "/root/.docker/appsvc/shop/shared", True),
        ("b", "/root/.docker/appsvc/shop/containers/b", False),
        ("c", "/root/.docker/appsvc/shop/shared", True)]      # literal ==, an equal copy shares
    assert containers[1]["registry_login"] == OTHER


def test_config_dir_without_any_login_is_shared_and_null_override_leaves_it():
    [a] = plan({"a": {"image": "x"}})
    assert (a["registry_login"], a["config_dir"]) == (None, "/root/.docker/appsvc/shop/shared")
    [a] = plan({"a": {"image": "x", "registry_login": None}}, defaults={"registry_login": LOGIN})
    assert (a["registry_login"], a["config_dir"]) == (None, "/root/.docker/appsvc/shop/containers/a")


def test_containers_keyed_shared_and_defaults_stay_out_of_the_shared_dir():
    containers = plan({"shared": {"image": "x", "name": "s", "registry_login": OTHER},
                       "defaults": {"image": "y", "name": "d", "registry_login": OTHER},
                       "plain": {"image": "z", "name": "p"}}, defaults={"registry_login": LOGIN})
    assert [c["config_dir"] for c in containers] == [
        "/root/.docker/appsvc/shop/containers/shared", "/root/.docker/appsvc/shop/containers/defaults",
        "/root/.docker/appsvc/shop/shared"]


def test_config_dir_is_per_instance():
    assert one({"image": "x"}, instance="blog")["config_dir"] == "/root/.docker/appsvc/blog/shared"


@pytest.mark.parametrize("login, match", [
    ("user:pw", "`registry_login` must be a mapping"),
    ({"registry": "r", "username": "u"}, "registry_login.password is required"),
    ({"registry": "", "username": "u", "password": "p"}, "registry_login.registry is required"),
    ({"registry": "r", "username": "u", "password": 5}, "registry_login.password is required"),
    (dict(LOGIN, token="x"), "unknown key.*token"),
])
def test_registry_login_validation(login, match):
    with pytest.raises(ValueError, match=match):
        one({"image": "x", "registry_login": login})


# ── names ─────────────────────────────────────────────────────────────────────

def test_check_container_names_across_and_within_instances():
    check_container_names({"a": plan({"x": {"image": "i", "name": "one"}}),
                           "b": plan({"x": {"image": "i", "name": "two"}})})
    with pytest.raises(ValueError, match=r"one <- a:x, b:x"):
        check_container_names({"a": plan({"x": {"image": "i", "name": "one"}}),
                               "b": plan({"x": {"image": "i", "name": "one"}})})
    with pytest.raises(ValueError, match=r"dup <- a:x, a:y"):
        check_container_names({"a": plan({"x": {"image": "i", "name": "dup"}, "y": {"image": "i", "name": "dup"}})})
    with pytest.raises(ValueError, match="more than once"):         # a delete entry owns the name too
        check_container_names({"a": plan({"x": {"image": "i", "name": "dup"}, "y": {"delete": True, "name": "dup"}})})


# ── env ───────────────────────────────────────────────────────────────────────

def test_environment_values_become_strings_in_order():
    app = one({"image": "x", "environment": {"B": 2, "A": "x", "C": 1.5}})
    assert list(app["salt"]["environment"].items()) == [("B", "2"), ("A", "x"), ("C", "1.5")]


@pytest.mark.parametrize("variables, match", [
    ({"1BAD": "x"}, "invalid variable name"),
    ({"A-B": "x"}, "invalid variable name"),
    ({1: "x"}, "invalid variable name"),
    ({"A": True}, "value must be a string or number, got bool"),
    ({"A": None}, "value must be a string or number, got NoneType"),
    ({"A": ["x"]}, "got list"),
    ({"A": {"b": 1}}, "got dict"),
])
def test_environment_rejects_bad_names_and_values(variables, match):
    with pytest.raises(ValueError, match=match):
        one({"image": "x", "environment": variables})


def test_check_env_strict_and_file_modes():
    assert check_env("w", {"A": "x"}, strict=True) == {"A": "x"}
    with pytest.raises(ValueError, match="value must be a string, got int"):
        check_env("w", {"A": 1}, strict=True)
    with pytest.raises(ValueError, match="cannot hold a newline"):
        check_env("w", {"A": "a\nb"}, file=True)
    with pytest.raises(ValueError, match="cannot hold a newline"):
        check_env("w", {"A": "a\rb"}, file=True)
    assert check_env("w", {"A": "a\nb"}) == {"A": "a\nb"}           # container env may


def test_render_env_file_is_sorted_by_key():
    assert render_env_file({"B": "2", "A": "1", "C": 3}) == "A=1\nB=2\nC=3\n"
    assert render_env_file({}) == ""
    with pytest.raises(ValueError, match="newline"):
        render_env_file({"A": "x\ny"})


ENV_FILE = {"target": "/app/.env", "target_uid": 33, "vars": {"DB": "pw"}}


def test_environment_file_defaults_and_bind():
    app = one({"image": "x", "name": "web", "binds": ["/srv:/data"], "environment_file": dict(ENV_FILE)})
    assert app["environment_file"] == {"source": "/etc/appsvc/docker/web.env", "target": "/app/.env",
                                       "target_uid": 33, "target_mode": "0400", "vars": {"DB": "pw"}}
    assert app["salt"]["binds"] == ["/srv:/data", "/etc/appsvc/docker/web.env:/app/.env:ro"]
    app = one({"image": "x", "environment_file": dict(ENV_FILE, source="/e/{container}.env", target_mode="0440")})
    assert app["environment_file"]["source"] == "/e/app.env" and app["environment_file"]["target_mode"] == "0440"
    assert app["salt"]["binds"] == ["/e/app.env:/app/.env:ro"]
    assert one({"image": "x"})["environment_file"] is None


def test_environment_file_default_source_uses_the_container_name():
    app = one({"image": "x", "name": "shop-web", "environment_file": dict(ENV_FILE)})
    assert app["environment_file"]["source"] == "/etc/appsvc/docker/shop-web.env"


def test_environment_file_comes_through_defaults_too():
    app = one({"image": "x"}, defaults={"environment_file": dict(ENV_FILE)})
    assert app["environment_file"]["target"] == "/app/.env"


@pytest.mark.parametrize("env_file, match", [
    ({"target_uid": 33}, "target \\(required\\): must be an absolute path"),
    ({"target": "app/.env", "target_uid": 33}, "must be an absolute path"),
    ({"target": "/a"}, "target_uid is required"),
    ({"target": "/a", "target_uid": "33"}, "target_uid is required"),
    ({"target": "/a", "target_uid": True}, "target_uid is required"),
    ({"target": "/a", "target_uid": -1}, "target_uid is required"),
    ({"target": "/a", "target_uid": 1, "target_mode": 400}, "target_mode must be a quoted octal"),
    ({"target": "/a", "target_uid": 1, "target_mode": "0999"}, "target_mode must be a quoted octal"),
    ({"target": "/a", "target_uid": 1, "source": "rel.env"}, "source: must be an absolute path"),
    ({"target": "/a", "target_uid": 1, "vars": {"A": "x\ny"}}, "newline"),
    ({"target": "/a", "target_uid": 1, "vars": {"A": True}}, "string or number"),
    ({"target": "/a", "target_uid": 1, "vars": ["A=1"]}, "must be a mapping"),
    ({"target": "/a", "target_uid": 1, "mode": "0400"}, "unknown key.*mode"),
])
def test_environment_file_validation(env_file, match):
    with pytest.raises(ValueError, match=match):
        one({"image": "x", "environment_file": env_file})
    with pytest.raises(ValueError, match="`environment_file` must be a mapping"):
        one({"image": "x", "environment_file": "x"})


def test_env_file_bind_clashing_with_an_existing_target_fails():
    with pytest.raises(ValueError, match="mounts the environment_file target /app/.env"):
        one({"image": "x", "binds": ["/srv/other.env:/app/.env:ro"], "environment_file": dict(ENV_FILE)})
    with pytest.raises(ValueError, match="mounts the environment_file target"):
        one({"image": "x", "binds": ["/app/.env"], "environment_file": dict(ENV_FILE)})   # anonymous volume there
    one({"image": "x", "binds": ["/app/.env:/other"], "environment_file": dict(ENV_FILE)})  # only the target counts


# ── exec ──────────────────────────────────────────────────────────────────────

def test_exec_entries_in_declaration_order():
    app = one({"image": "x", "exec": {
        "b": {"cmd": ["/a.sh"], "when": "on_change"},
        "a": {"cmd": ["sh", "-c", "x y"], "user": 33, "when": "always"}}})
    assert app["exec"] == [("b", {"cmd": ["/a.sh"], "user": None, "when": "on_change"}),
                           ("a", {"cmd": ["sh", "-c", "x y"], "user": 33, "when": "always"})]


@pytest.mark.parametrize("item, match", [
    ({"when": "always"}, "`cmd` must be a non-empty list of strings"),
    ({"cmd": [], "when": "always"}, "`cmd` must be a non-empty list"),
    ({"cmd": "run it", "when": "always"}, "`cmd` must be a non-empty list"),
    ({"cmd": ["a", 1], "when": "always"}, "`cmd` must be a non-empty list"),
    ({"cmd": ["a"]}, "`when` is required: on_change or always"),
    ({"cmd": ["a"], "when": "sometimes"}, "`when` is required"),
    ({"cmd": ["a"], "when": "always", "user": ""}, "`user` must be a non-empty string or an int"),
    ({"cmd": ["a"], "when": "always", "user": True}, "`user` must be"),
    ({"cmd": ["a"], "when": "always", "user": ["x"]}, "`user` must be"),
    ({"cmd": ["a"], "when": "always", "workdir": "/"}, "unknown key.*workdir"),
    ("a", "must be a mapping with `cmd` and `when`"),
])
def test_exec_validation(item, match):
    with pytest.raises(ValueError, match=match):
        one({"image": "x", "exec": {"e": item}})
    with pytest.raises(ValueError, match="`exec` must be a keyed map"):
        one({"image": "x", "exec": ["a"]})
    with pytest.raises(ValueError, match="invalid key"):
        one({"image": "x", "exec": {"a/b": {"cmd": ["a"], "when": "always"}}})


# ── watch ─────────────────────────────────────────────────────────────────────

def test_watch_config_entries():
    app = one({"image": "x", "watch": ["config:nginx_inc", "config:app.yml", "config:nginx_inc"]},
              config_keys=["nginx_inc", "app.yml"])
    assert app["watch"] == ["nginx_inc", "app.yml"]
    assert one({"image": "x"})["watch"] == []


@pytest.mark.parametrize("watch, match", [
    (["config:missing"], "no such config entry \\(declared: nginx_inc\\)"),
    (["sources:back"], "only `config` entries can be watched"),
    (["nginx_inc"], "must be config:<key>"),
    (["config:"], "must be config:<key>"),
    ([5], "must be config:<key>"),
    ("config:nginx_inc", "`watch` must be a list"),
])
def test_watch_validation(watch, match):
    with pytest.raises(ValueError, match=match):
        one({"image": "x", "watch": watch}, config_keys=["nginx_inc"])


# ── CI request and merge ──────────────────────────────────────────────────────

def test_check_ci_request_shape():
    request = check_ci_request({"instance": "shop", "container": "app", "image": "i:1",
                                "environment": {"A": "1"}, "environment_file": {"vars": {"K": "v"}}})
    assert request == {"instance": "shop", "container": "app", "image": "i:1", "environment": {"A": "1"},
                       "environment_file_vars": {"K": "v"}, "has_environment_file": True}
    minimal = check_ci_request({"instance": "shop", "container": "app", "image": "i:1"})
    assert (minimal["environment"], minimal["environment_file_vars"], minimal["has_environment_file"]) == (
        {}, {}, False)


@pytest.mark.parametrize("ci_request, match", [
    ("x", "must be a mapping"),
    ({"container": "a", "image": "i"}, "`instance` is required"),
    ({"instance": "s", "image": "i"}, "`container` is required"),
    ({"instance": "s", "container": "a"}, "`image` is required"),
    ({"instance": "s", "container": "a", "image": ""}, "`image` is required"),
    ({"instance": "s", "container": "a", "image": "i", "tag": "x"}, "unknown key.*tag"),
    ({"instance": "s", "container": "a", "image": "i", "environment": ["A"]}, "must be a mapping"),
    ({"instance": "s", "container": "a", "image": "i", "environment": {"A": 1}}, "value must be a string, got int"),
    ({"instance": "s", "container": "a", "image": "i", "environment": {"1A": "x"}}, "invalid variable name"),
    ({"instance": "s", "container": "a", "image": "i", "environment_file": ["x"]}, "must be a mapping with `vars`"),
    ({"instance": "s", "container": "a", "image": "i", "environment_file": {"target": "/x"}}, "unknown key.*target"),
    ({"instance": "s", "container": "a", "image": "i", "environment_file": {"vars": {"A": "x\ny"}}}, "newline"),
    ({"instance": "s", "container": "a", "image": "i", "environment_file": {"vars": {"A": 1}}}, "must be a string"),
])
def test_check_ci_request_fails_loud(ci_request, match):
    with pytest.raises(ValueError, match=match):
        check_ci_request(ci_request)


def test_merge_ci_pillar_wins_and_reports_ignored_keys():
    app = one({"image": "x", "environment": {"A": "pillar", "B": "b"},
               "environment_file": dict(ENV_FILE, vars={"DB": "pillar", "Z": "z"})})
    merged, ignored = merge_ci(app, {"A": "ci", "NEW": "n", "ALSO": "a"}, {"DB": "ci", "API": "k"})
    assert merged["salt"]["environment"] == {"A": "pillar", "B": "b", "ALSO": "a", "NEW": "n"}
    assert merged["environment_file"]["vars"] == {"DB": "pillar", "Z": "z", "API": "k"}
    assert ignored == ["A", "DB"]
    assert app["salt"]["environment"] == {"A": "pillar", "B": "b"}          # the input is untouched
    assert app["environment_file"]["vars"] == {"DB": "pillar", "Z": "z"}


def test_merge_ci_values_are_never_expanded_and_files_hold_only_their_own():
    app = one({"image": "x", "environment_file": dict(ENV_FILE, vars={})})
    merged, ignored = merge_ci(app, {"A": "{container}"}, {"K": "{container_name}"})
    assert merged["salt"]["environment"] == {"A": "{container}"}
    assert merged["environment_file"]["vars"] == {"K": "{container_name}"} and ignored == []
    # no cross-check between environment and environment_file
    merged, ignored = merge_ci(app, {"K": "1"}, {"K": "2"})
    assert ignored == [] and merged["environment_file"]["vars"] == {"K": "2"}


def test_merge_ci_without_variables_is_a_copy():
    app = one({"image": "x"})
    merged, ignored = merge_ci(app)
    assert merged == app and merged is not app and ignored == []
    with pytest.raises(ValueError, match="has no environment_file"):
        merge_ci(app, None, {"K": "v"})
    with pytest.raises(ValueError, match="must be a string"):
        merge_ci(app, {"A": 1})


def test_a_login_using_container_placeholders_gets_a_dir_per_container():
    # one config.json holds one login: {container} makes the credentials differ
    login = dict(LOGIN, username="{container}")
    app, web = plan({"app": {"image": "x"}, "web": {"image": "y"}}, defaults={"registry_login": login})
    assert app["registry_login"]["username"] == "app" and web["registry_login"]["username"] == "web"
    assert app["config_dir"] == "/root/.docker/appsvc/shop/containers/app" and not app["config_shared"]
    assert web["config_dir"] == "/root/.docker/appsvc/shop/containers/web"


def test_environment_file_sources_are_unique_host_wide():
    env = {"target": "/app/.env", "target_uid": 33, "source": "/etc/shop.env"}
    with pytest.raises(ValueError, match=r"environment_file.source used more than once: /etc/shop.env <- a:x, a:y"):
        check_container_names({"a": plan({"x": {"image": "i"}, "y": {"image": "j"}},
                                         defaults={"environment_file": env})})
    with pytest.raises(ValueError, match=r"/etc/shop.env <- a:x, b:old"):      # a delete removes the file
        check_container_names({"a": plan({"x": {"image": "i", "environment_file": env}}),
                               "b": plan({"old": {"delete": True, "environment_file": env}})})
    check_container_names({"a": plan({"x": {"image": "i"}, "y": {"image": "j"}},         # default: per name
                                     defaults={"environment_file": {"target": "/app/.env", "target_uid": 33}})})


@pytest.mark.parametrize("request_", [
    {"instance": "shop", "container": "app", "image": "x", "environment_file": "API_KEY=dummy-secret-123"},
    {"instance": "shop", "container": "app", "image": "x", "environment": "API_KEY=dummy-secret-123"},
    {"instance": "shop", "container": "app", "image": "x", "environment_file": {"vars": "dummy-secret-123"}},
    "API_KEY=dummy-secret-123",
])
def test_a_malformed_ci_request_never_echoes_its_values(request_):
    with pytest.raises(ValueError) as err:
        check_ci_request(request_)
    assert "dummy-secret-123" not in str(err.value)


def test_a_malformed_environment_file_never_echoes_its_value():
    with pytest.raises(ValueError) as err:
        one({"image": "x", "environment_file": "DB_PASSWORD=dummy-secret-123"})
    assert "dummy-secret-123" not in str(err.value)


def test_reserved_suffix_matches_the_helper():
    helper = os.path.join(os.path.dirname(__file__), "..", "files", "scripts", "appsvc_docker", "appsvc_docker.py")
    with open(helper) as f:
        assert 'OLD = "{}"'.format(OLD_SUFFIX) in f.read()


@pytest.mark.parametrize("value", [[], "", 0, False])
def test_falsy_wrong_types_are_not_an_empty_docker(value):
    with pytest.raises(ValueError, match="docker: must be a mapping"):
        docker_plan(value, "shop")
    with pytest.raises(ValueError, match="docker.containers must be a keyed map"):
        docker_plan({"containers": value}, "shop")
    with pytest.raises(ValueError, match="docker:defaults: must be a mapping"):
        docker_plan({"defaults": value}, "shop")
    with pytest.raises(ValueError, match="docker.containers.app: must be a mapping"):
        docker_plan({"containers": {"app": value}}, "shop")


def test_null_docker_sections_are_empty():
    assert docker_plan(None, "shop") == []
    assert docker_plan({"defaults": None, "containers": None}, "shop") == []


@pytest.mark.parametrize("mode", ["0400\n", "04\n00"])
def test_environment_file_mode_rejects_line_breaks(mode):
    with pytest.raises(ValueError, match="target_mode must be a quoted octal"):
        one({"image": "x", "environment_file": {"target": "/a", "target_uid": 1, "target_mode": mode}})


@pytest.mark.parametrize("bind", ["/host/x:/app/.env/:ro", "/host/x://app//.env:ro", "/host/x:/app/sub/../.env:ro"])
def test_bind_target_collision_normalizes_paths(bind):
    with pytest.raises(ValueError, match="mounts the environment_file target /app/.env"):
        one({"image": "x", "binds": [bind],
             "environment_file": {"target": "/app/.env", "target_uid": 33, "vars": {"A": "1"}}})
