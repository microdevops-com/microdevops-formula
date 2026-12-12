import pytest
from appsvc_lib.core import merge

from appsvc_blocks.logrotate import render_logrotate
from appsvc_blocks.php_fpm import render_php_pool
from appsvc_lib.web import (
    acme_cert_paths,
    logrotate_plan,
    normalize_nginx_vhosts,
    normalize_php_pools,
    check_web_ownership,
    web_plan,
    php_reopen_command,
)


# ── nginx ─────────────────────────────────────────────────────────────────────

def test_acme_cert_paths_match_acme_verify_and_issue_naming():
    assert acme_cert_paths("vmserver", "vm.example.com") == (
        "/opt/acme/cert/vmserver_vm.example.com_fullchain.cer",
        "/opt/acme/cert/vmserver_vm.example.com_key.key",
    )


def _vh(**kw):
    base = {"names": ["a.example.com"], "upstream": "127.0.0.1:9000"}
    base.update(kw)
    return base


def _norm(vhosts, instance="app", sockets=None):
    return normalize_nginx_vhosts({"manage": True, "vhosts": vhosts}, instance)


def test_nginx_vhosts_derive_acme_tls_paths_and_defaults():
    [v] = _norm({"web": _vh(names=["logs.example.com", "logs-alt.example.com"],
                            acme_account="example_com")}, "vlogs")
    assert v["key"] == "web"
    assert v["name"] == "vlogs_web"
    assert v["domain"] == "logs.example.com logs-alt.example.com"
    assert v["tls"] is True
    assert v["acme_account"] == "example_com"
    assert v["ssl_cert"] == "/opt/acme/cert/vlogs_web_logs.example.com_fullchain.cer"
    assert v["ssl_key"] == "/opt/acme/cert/vlogs_web_logs.example.com_key.key"
    assert v["upstream"] == "127.0.0.1:9000" and v["template"] is None
    assert v["access_log"] == "/var/log/nginx/vlogs_web.access.log"
    assert v["error_log"] == "/var/log/nginx/vlogs_web.error.log"
    assert v["auth_basic"] == [] and v["htpasswd_file"] is None


def test_nginx_vhost_name_override_keeps_old_cert_name():
    [v] = _norm({"x": _vh(name="vmserver", acme_account="a", names=["vm.example.com"])})
    assert v["ssl_cert"] == "/opt/acme/cert/vmserver_vm.example.com_fullchain.cer"


def test_nginx_vhosts_keep_operator_tls_plain_and_order():
    result = _norm({
        "acme": _vh(acme_account="example_com"),
        "static": _vh(ssl_cert="/cert.pem", ssl_key="/key.pem"),
        "plain": _vh(),
    })
    assert [v["key"] for v in result] == ["acme", "static", "plain"]
    assert [v["tls"] for v in result] == [True, True, False]
    assert result[1]["ssl_cert"] == "/cert.pem"
    assert result[2]["ssl_cert"] is None and result[2]["acme_account"] is None


def test_nginx_vhost_auth_basic_sets_htpasswd_file():
    [v] = _norm({"web": _vh(name="svc", auth_basic=[{"username": "admin", "password": "x"}])})
    assert v["htpasswd_file"] == "/etc/nginx/htpasswd/svc"


def test_nginx_vhosts_reject_ambiguous_and_partial_tls():
    with pytest.raises(ValueError, match="both acme_account and ssl_cert/ssl_key"):
        _norm({"w": _vh(acme_account="a", ssl_cert="/c", ssl_key="/k")})
    with pytest.raises(ValueError, match="must set both ssl_cert and ssl_key"):
        _norm({"w": _vh(ssl_cert="/c")})
    with pytest.raises(ValueError, match="must set both ssl_cert and ssl_key"):
        _norm({"w": _vh(ssl_key="/k")})


def test_nginx_vhosts_reject_bad_names():
    with pytest.raises(ValueError, match="`names` must be a non-empty list"):
        _norm({"w": {"upstream": "x:1"}})
    with pytest.raises(ValueError, match="`names` must be a non-empty list"):
        _norm({"w": _vh(names=[])})


def test_nginx_vhosts_upstream_xor_template_and_vars_need_template():
    with pytest.raises(ValueError, match="exactly one of"):
        _norm({"w": {"names": ["a.example.com"]}})
    with pytest.raises(ValueError, match="exactly one of"):
        _norm({"w": _vh(template="salt://x.conf")})
    with pytest.raises(ValueError, match="`vars` is only used with a custom"):
        _norm({"w": _vh(vars={"a": 1})})


def test_nginx_vhosts_reject_bad_key_name_and_unknown_key():
    with pytest.raises(ValueError, match="invalid key"):
        _norm({"bad key": _vh()})
    with pytest.raises(ValueError, match="invalid `name`"):
        _norm({"w": _vh(name="a/b")})
    with pytest.raises(ValueError, match="unknown key"):
        _norm({"w": _vh(bogus=1)})


def test_no_vhosts_is_no_vhosts():
    assert normalize_nginx_vhosts({}, "app") == []
    assert normalize_nginx_vhosts({"vhosts": {}}, "app") == []


def test_nginx_vhost_log():
    [v] = _norm({"w": _vh(log={"access": "/l/a.log", "error": "/l/e.log"})})
    assert (v["access_log"], v["error_log"]) == ("/l/a.log", "/l/e.log")
    [v] = _norm({"w": _vh(log={"error": "/l/e.log"})})        # access keeps its default
    assert (v["access_log"], v["error_log"]) == ("/var/log/nginx/app_w.access.log", "/l/e.log")
    with pytest.raises(ValueError, match="unknown key.*slow"):
        _norm({"w": _vh(log={"slow": "/l/s.log"})})
    with pytest.raises(ValueError, match="must be a mapping"):
        _norm({"w": _vh(log="/l/a.log")})
    with pytest.raises(ValueError, match="unknown key.*access_log"):
        _norm({"w": _vh(access_log="/l/a.log")})


def test_nginx_vhost_defaults_merge_and_placeholders():
    nginx = {"manage": True, "defaults": merge(_repo_defaults()["nginx"]["defaults"], {
                 "template": "salt://t/{vhost}.conf",
                 "log": {"access": "/srv/log/nginx/{vhost}.access.log"}}),
             "vhosts": {"back": {"names": ["b.example.com"]},
                        "front": {"names": ["f.example.com"], "name": "legacy_{vhost}",
                                  "log": {"error": "/srv/e.log"}}}}
    back, front = normalize_nginx_vhosts(nginx, "inst")
    assert (back["template"], back["access_log"], back["error_log"]) == \
        ("salt://t/back.conf", "/srv/log/nginx/back.access.log", "/var/log/nginx/inst_back.error.log")
    assert (front["name"], front["access_log"], front["error_log"]) == \
        ("legacy_front", "/srv/log/nginx/front.access.log", "/srv/e.log")
    with pytest.raises(ValueError, match="nginx:defaults: unknown key"):
        normalize_nginx_vhosts(dict(nginx, defaults={"names2": 1}), "inst")


# ── php-fpm ───────────────────────────────────────────────────────────────────

def _pools(pools, instance="inst"):
    return normalize_php_pools(pools, instance, "web", "webgrp")


def test_php_pools_defaults_resolved():
    [p] = _pools({"back": {"version": "8.3"}})
    assert p == {
        "key": "back", "name": "inst_back", "version": "8.3", "user": "web", "group": "webgrp",
        "listen": "/run/php/php8.3-fpm-inst_back.sock",
        "listen_owner": "www-data", "listen_group": "www-data", "listen_mode": "0660",
        "error_log": None, "slow_log": None, "slow_timeout": None, "slow_trace_depth": None,
        "reload": True, "config": "",
        "path": "/etc/php/8.3/fpm/pool.d/inst_back.conf",
    }


def test_php_pools_empty_and_order_and_overrides():
    assert _pools(None) == [] and _pools({}) == []
    result = _pools({"b": {"version": "8.1", "name": "x", "user": "u", "reload": False,
                           "listen": "/run/{pool_name}-{php_version}-{pool}.sock"},
                     "a": {"version": "8.10"}})
    assert [p["key"] for p in result] == ["b", "a"]
    assert result[0]["listen"] == "/run/x-8.1-b.sock"
    assert result[0]["user"] == "u" and result[0]["reload"] is False
    assert result[1]["path"] == "/etc/php/8.10/fpm/pool.d/inst_a.conf"


def test_php_pools_validation():
    with pytest.raises(ValueError, match="quote it"):
        _pools({"a": {"version": 8.3}})
    with pytest.raises(ValueError, match="quote it"):
        _pools({"a": {}})
    with pytest.raises(ValueError, match="must look like"):
        _pools({"a": {"version": "8"}})
    with pytest.raises(ValueError, match="invalid key"):
        _pools({"a b": {"version": "8.3"}})
    with pytest.raises(ValueError, match="unknown key"):
        _pools({"a": {"version": "8.3", "bogus": 1}})
    with pytest.raises(ValueError, match="invalid `name`"):
        _pools({"a": {"version": "8.3", "name": "a b"}})
    with pytest.raises(ValueError, match="listen_mode"):
        _pools({"a": {"version": "8.3", "listen_mode": 660}})


def test_php_slow_log():
    [p] = _pools({"a": {"version": "8.3", "log": {"slow": "/l/s.log"}}})
    assert (p["slow_log"], p["slow_timeout"], p["slow_trace_depth"]) == ("/l/s.log", "10s", 0)
    assert render_php_pool(p).endswith(
        "listen.mode = 0660\n\nslowlog = /l/s.log\nrequest_slowlog_timeout = 10s\n"
        "request_slowlog_trace_depth = 0\n")
    [q] = _pools({"a": {"version": "8.3", "log": {"slow": "/l/s.log", "slow_timeout": "1m",
                                                   "slow_trace_depth": 20}}})
    assert (q["slow_timeout"], q["slow_trace_depth"]) == ("1m", 20)
    [r] = _pools({"a": {"version": "8.3", "log": {"slow": "/l/s.log", "slow_timeout": 3}}})
    assert r["slow_timeout"] == "3s"


@pytest.mark.parametrize("log, error", [
    ({"slow": "/s", "slow_timeout": 0}, "slow_timeout"),
    ({"slow": "/s", "slow_timeout": "10 s"}, "slow_timeout"),
    ({"slow": "/s", "slow_timeout": True}, "slow_timeout"),
    ({"slow": "/s", "slow_trace_depth": -1}, "slow_trace_depth"),
    ({"slow": "/s", "slow_trace_depth": "5"}, "slow_trace_depth"),
    ({"access": "/a"}, "unknown key"),
    ("/l/e.log", "must be a mapping"),
])
def test_php_log_validation(log, error):
    with pytest.raises(ValueError, match=error):
        _pools({"a": {"version": "8.3", "log": log}})


def test_php_slow_tuning_unused_without_slow():
    [p] = _pools({"a": {"version": "8.3", "log": {"error": "/e", "slow_timeout": 5}}})
    assert (p["slow_log"], p["slow_timeout"]) == (None, None)
    assert "slowlog" not in render_php_pool(p)


def _repo_defaults():
    import os, yaml
    with open(os.path.join(os.path.dirname(__file__), "..", "defaults.yaml")) as f:
        return yaml.safe_load(f)


def test_php_pool_defaults_merge_and_placeholders():
    defaults = merge(_repo_defaults()["php_fpm"]["defaults"], {
        "version": "8.3",
        "log": {"error": "/srv/log/php/{pool}.error.log", "slow": "/srv/log/php/{pool_name}.slow.log"},
        "config": "php_value[x] = {php_version}\n"})
    a, b = normalize_php_pools({"a": None, "b": {"version": "8.1", "log": {"slow_timeout": "2s"}}},
                               "inst", "web", "webgrp", defaults)
    assert (a["version"], a["error_log"], a["slow_log"], a["slow_timeout"], a["slow_trace_depth"]) == \
        ("8.3", "/srv/log/php/a.error.log", "/srv/log/php/inst_a.slow.log", "10s", 0)
    assert a["config"] == "php_value[x] = 8.3\n"
    assert (b["version"], b["slow_timeout"], b["listen"]) == \
        ("8.1", "2s", "/run/php/php8.1-fpm-inst_b.sock")
    [c] = normalize_php_pools({"c": {}}, "inst", "web", "webgrp", {"version": "8.3", "name": "x_{pool}"})
    assert c["name"] == "x_c" and c["path"] == "/etc/php/8.3/fpm/pool.d/x_c.conf"
    with pytest.raises(ValueError, match="php_fpm:defaults: unknown key"):
        normalize_php_pools({"c": {}}, "inst", "web", "webgrp", {"bogus": 1})
    with pytest.raises(ValueError, match="defaults must be a mapping"):
        normalize_php_pools({"c": {}}, "inst", "web", "webgrp", "x")


def test_php_old_error_log_key_rejected():
    with pytest.raises(ValueError, match="unknown key.*error_log"):
        _pools({"a": {"version": "8.3", "error_log": "/l/e.log"}})



# --- logrotate ----------------------------------------------------------------

def _pool(key, version, error_log):
    return {"key": key, "version": version, "error_log": error_log}


def _vhost(key, access_log, error_log):
    return {"key": key, "access_log": access_log, "error_log": error_log}


def test_logrotate_groups_nginx_and_php_per_version():
    plan = logrotate_plan(
        {}, [_pool("a", "8.3", "/srv/log/php/a.log"), _pool("b", "8.1", "/srv/log/php/b.log"),
             _pool("c", "8.3", "/srv/log/php/c.log")],
        [_vhost("w", "/srv/log/nginx/w.access.log", "/srv/log/nginx/w.error.log")],
        "helium", "helium")
    assert [s["paths"] for s in plan["stanzas"]] == [
        ["/srv/log/nginx/w.access.log", "/srv/log/nginx/w.error.log"],
        ["/srv/log/php/a.log", "/srv/log/php/c.log"],
        ["/srv/log/php/b.log"]]
    assert plan["stanzas"][0]["postrotate"] == "/usr/sbin/nginx -s reopen"
    assert plan["stanzas"][1]["postrotate"] == php_reopen_command("8.3")
    body = render_logrotate(plan, "crm")
    assert "/srv/log/nginx/w.access.log\n/srv/log/nginx/w.error.log {" in body
    assert "    create 640 helium helium" in body and "    rotate 31" in body
    assert body.count("postrotate") == 3


def test_logrotate_skips_distro_nginx_logs_and_pools_without_error_log():
    plan = logrotate_plan({}, [_pool("a", "8.3", None)],
                          [_vhost("w", "/var/log/nginx/w.access.log", "/var/log/nginx/w.error.log")],
                          "root", "root")
    assert plan["stanzas"] == []


def test_logrotate_includes_php_slow_log():
    pool = dict(_pool("a", "8.3", "/srv/log/php/a.log"), slow_log="/srv/log/php/a.slow.log")
    plan = logrotate_plan({}, [pool, dict(_pool("b", "8.3", None), slow_log="/srv/log/php/b.slow.log")],
                          [], "u", "u")
    assert [s["paths"] for s in plan["stanzas"]] == [
        ["/srv/log/php/a.log", "/srv/log/php/a.slow.log", "/srv/log/php/b.slow.log"]]


def test_logrotate_duplicate_path_raises():
    with pytest.raises(ValueError, match="declared by both"):
        logrotate_plan({}, [_pool("a", "8.3", "/srv/x.log")], [_vhost("w", "/srv/x.log", "/srv/y.log")],
                       "u", "u")


@pytest.mark.parametrize("conf", [{"rotate": "31"}, {"frequency": "often"}, {"mode": 640},
                                  {"skip": "/var/log/*"}, {"bogus": 1}])
def test_logrotate_rejects_bad_options(conf):
    with pytest.raises(ValueError):
        logrotate_plan(conf, [], [], "u", "u")


def test_logrotate_relative_path_raises():
    with pytest.raises(ValueError, match="absolute"):
        logrotate_plan({}, [_pool("a", "8.3", "log/a.log")], [], "u", "u")


def _with_defaults(instance):
    return merge(_repo_defaults(), instance)


def test_vhosts_and_pools_are_managed_without_a_manage_key():
    plan = web_plan(_with_defaults({"nginx": {"vhosts": {"web": _vh()}},
                                    "php_fpm": {"pools": {"fpm": {"version": "8.3"}}}}), "app")
    assert [v["key"] for v in plan["vhosts"]] == ["web"]
    assert [p["key"] for p in plan["pools"]] == ["fpm"]


@pytest.mark.parametrize("block", ["nginx", "php_fpm"])
def test_manage_false_is_hands_off_even_with_entries(block):
    instance = {"nginx": {"vhosts": {"web": _vh()}}, "php_fpm": {"pools": {"fpm": {"version": "8.3"}}}}
    instance[block]["manage"] = False
    plan = web_plan(_with_defaults(instance), "app")
    assert plan["vhosts" if block == "nginx" else "pools"] == []
    assert plan["pools" if block == "nginx" else "vhosts"] != []


def test_no_vhosts_and_no_pools_plan_nothing():
    plan = web_plan(_with_defaults({}), "app")
    assert plan["vhosts"] == [] and plan["pools"] == [] and plan["log_dirs"] == []


def test_defaults_manage_list_blocks_and_not_single_resources():
    # docs/usage/readme.md, "`manage` inconsistency": a block driven by a list (or logrotate)
    # is on by default and does nothing without entries; a single-resource
    # block's defaults describe a real resource, so it needs manage: true.
    defaults = _repo_defaults()
    assert {b: defaults[b]["manage"] for b in ("nginx", "php_fpm", "systemd", "docker", "logrotate", "rabbitmq")} == \
        dict.fromkeys(("nginx", "php_fpm", "systemd", "docker", "logrotate", "rabbitmq"), True)
    assert {b: defaults[b]["manage"] for b in ("user", "venv")} == {"user": False, "venv": False}
    assert sorted(b for b, v in defaults.items() if isinstance(v, dict) and "manage" in v) == \
        ["docker", "logrotate", "nginx", "php_fpm", "rabbitmq", "systemd", "user", "venv"]


def test_unrelated_filter_does_not_plan_php():
    settings = {"php_fpm": {"pools": {"web": {"version": 8.3}}}}
    assert web_plan(settings, "app", {"cron"})["pools"] == []


@pytest.mark.parametrize(("blocks", "settings", "match"), [
    ({"nginx"}, {"nginx": {"manage": True, "vhosts": {
        "web": {"name": "shared", "names": ["example.com"], "upstream": "localhost:80"},
    }}}, "nginx vhost"),
    ({"php_fpm"}, {"php_fpm": {"pools": {"web": {"version": "8.3", "name": "shared"}}}}, "PHP pool file"),
    ({"php_fpm"}, {"php_fpm": {"pools": {
        "web": {"version": "8.3", "listen": "/run/php/shared.sock"},
    }}}, "PHP pool socket"),
    ({"logrotate"}, {"php_fpm": {"pools": {
        "web": {"version": "8.3", "log": {"error": "/var/log/apps/shared.log"}},
    }}}, "logrotate path"),
])
def test_web_ownership_checks_across_instances(blocks, settings, match):
    plans = {name: web_plan(settings, name, blocks) for name in ("first", "second")}
    with pytest.raises(ValueError, match=match):
        check_web_ownership(plans, blocks)


def _acme_vhosts(**vhosts):
    return {"nginx": {"manage": True, "vhosts": {
        key: dict({"name": key} if "template" in conf else {"name": key, "upstream": "localhost:80"}, **conf)
        for key, conf in vhosts.items()}}}


def test_two_vhosts_on_one_acme_certificate_record_fail():
    plans = {"first": web_plan(_acme_vhosts(a={"names": ["a.example.com"], "acme_account": "acc"}), "first"),
             "second": web_plan(_acme_vhosts(b={"names": ["a.example.com", "b.example.com"],
                                                 "acme_account": "acc"}), "second")}
    with pytest.raises(ValueError, match=r"ACME certificate 'a.example.com \(account acc\)' is declared by "
                                         r"both first:nginx.vhosts.a and second:nginx.vhosts.b"):
        check_web_ownership(plans)


def test_acme_certificate_records_are_per_account_and_main_domain():
    # (custom templates: the built-in one would claim a.example.com twice)
    own = "salt://site/vhost.conf"
    settings = _acme_vhosts(a={"names": ["a.example.com"], "acme_account": "one"},
                            b={"names": ["a.example.com"], "acme_account": "two", "template": own},
                            c={"names": ["c.example.com", "a.example.com"], "acme_account": "one",
                               "template": own},
                            d={"names": ["a.example.com"], "template": own})
    check_web_ownership({"app": web_plan(settings, "app")})


def test_two_built_in_vhosts_serving_one_name_fail():
    # nginx would serve only one of them and just warn.
    plans = {"first": web_plan(_acme_vhosts(a={"names": ["A.example.com"]}), "first"),
             "second": web_plan(_acme_vhosts(b={"names": ["b.example.com", "a.example.com"]}), "second")}
    with pytest.raises(ValueError, match=r"nginx server_name 'a.example.com' is declared by both "
                                         r"first:nginx.vhosts.a and second:nginx.vhosts.b"):
        check_web_ownership(plans)


def test_a_custom_template_vhost_claims_no_server_name():
    plans = {"first": web_plan(_acme_vhosts(a={"names": ["a.example.com"]}), "first"),
             "second": web_plan(_acme_vhosts(b={"names": ["a.example.com"],
                                                "template": "salt://site/vhost.conf"}), "second")}
    check_web_ownership(plans)


@pytest.mark.parametrize("suffix, middle", [("\n", ""), ("", "\n")])
def test_web_validators_reject_line_breaks(suffix, middle):
    def spoil(value):
        return value + suffix if suffix else value[:1] + middle + value[1:]

    with pytest.raises(ValueError, match="must look like"):
        _pools({"a": {"version": spoil("8.3")}})
    with pytest.raises(ValueError, match="slow_timeout"):
        _pools({"a": {"version": "8.3", "log": {"slow": "/l/s.log", "slow_timeout": spoil("5s")}}})
    with pytest.raises(ValueError, match="logrotate.mode"):
        logrotate_plan({"mode": spoil("640")}, [], [], "u", "g")


def test_nginx_rejects_duplicate_names_and_unknown_auth_basic_keys():
    with pytest.raises(ValueError, match="duplicate server name"):
        normalize_nginx_vhosts({"vhosts": {"a": {"names": ["a.example.com", "A.example.com"],
                                                 "upstream": "127.0.0.1:8000"}}}, "inst")
    with pytest.raises(ValueError, match="unknown key.*extra"):
        normalize_nginx_vhosts({"vhosts": {"a": {"names": ["a.example.com"], "upstream": "127.0.0.1:8000",
                                                 "auth_basic": [{"username": "u", "password": "p", "extra": 1}]}}}, "inst")


def test_logrotate_rejects_non_string_skip_entry():
    with pytest.raises(ValueError, match="logrotate.skip"):
        logrotate_plan({"skip": [123]}, [], [], "u", "g")
