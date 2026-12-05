import pytest

from appsvc_blocks.nginx_vhost import nginx_template_context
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
