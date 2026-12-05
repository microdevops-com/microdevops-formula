import pytest

from appsvc_blocks.nginx_vhost import nginx_template_context, nginx_vhost
from appsvc_lib.plan import Plan
from appsvc_lib.web import normalize_nginx_vhosts


def _vh(**kw):
    base = {"names": ["a.example.com"], "upstream": "127.0.0.1:9000"}
    base.update(kw)
    return base


def _norm(vhosts, instance="app", sockets=None):
    return normalize_nginx_vhosts({"manage": True, "vhosts": vhosts}, instance)


def test_nginx_template_context_has_reserved_names_and_vars_on_top():
    [v] = _norm({"w": _vh(name="svc", upstream=None, template="salt://t.conf",
                          acme_account="a", vars={"port": 1})}, "app")
    ctx = nginx_template_context(v, {"w": "/run/php/x.sock"})
    assert ctx == {
        "vhost_name": "svc", "domain": "a.example.com", "names": ["a.example.com"],
        "ssl_cert": "/opt/acme/cert/svc_a.example.com_fullchain.cer",
        "ssl_key": "/opt/acme/cert/svc_a.example.com_key.key",
        "access_log": "/var/log/nginx/svc.access.log",
        "error_log": "/var/log/nginx/svc.error.log",
        "htpasswd_file": "", "php_fpm_sockets": {"w": "/run/php/x.sock"}, "port": 1,
    }


def test_nginx_template_context_empty_strings_without_tls_and_reserved_clash():
    [v] = _norm({"w": _vh(upstream=None, template="salt://t.conf")})
    ctx = nginx_template_context(v)
    assert ctx["ssl_cert"] == "" and ctx["ssl_key"] == "" and ctx["php_fpm_sockets"] == {}
    [bad] = _norm({"w": _vh(upstream=None, template="salt://t.conf", vars={"domain": "x"})})
    with pytest.raises(ValueError, match="collide with reserved"):
        nginx_template_context(bad)


def test_vhost_is_staged_and_activated_with_link():
    [v] = _norm({"w": _vh(acme_account="acc", auth_basic=[{"username": "u", "password": "p"}])})
    plan = Plan()
    log_refs = {"/var/log/nginx": ("file", "app_logs"), "/l/php": ("file", "app_php_logs")}
    nginx_vhost(plan, ["app"], [v], {}, log_refs=log_refs)
    states = {(e["state"], e["id"]): e["kwargs"] for e in plan.states}
    assert not [k for k in states if k[1].endswith(("_reload", "_enabled"))]
    staged = states[("file.managed", "app_nginx_w_vhost")]
    assert staged["name"] == "/etc/appsvc/staged/etc/nginx/sites-available/app_w.conf"
    assert (staged["user"], staged["group"], staged["mode"], staged["makedirs"]) == ("root", "root", "644", True)
    assert "require" not in staged
    act = states[("cmd.script", "app_nginx_w_activate")]
    assert act["require"] == [("file", "app_nginx_w_vhost"), ("file", "app_logs"),
                              ("file", "app_nginx_w_htpasswd"), ("cmd", "app_nginx_w_acme")]
    assert ("--live /etc/nginx/sites-available/app_w.conf --link /etc/nginx/sites-enabled/app_w.conf "
            "--test 'nginx -t' --reload 'nginx -s reload'") in act["name"]
