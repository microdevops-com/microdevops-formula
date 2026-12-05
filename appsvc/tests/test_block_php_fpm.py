from appsvc_blocks.php_fpm import php_reload_command, render_php_pool
from appsvc_lib.web import normalize_php_pools


def _pools(pools, instance="inst"):
    return normalize_php_pools(pools, instance, "web", "webgrp")


def test_render_php_pool_with_and_without_error_log():
    [p] = _pools({"a": {"version": "8.3", "log": {"error": "/l/e.log"},
                        "config": "pm = dynamic\npm.max_children = 20\n"}})
    assert render_php_pool(p) == (
        "[inst_a]\nuser = web\ngroup = webgrp\n\n"
        "listen = /run/php/php8.3-fpm-inst_a.sock\nlisten.owner = www-data\n"
        "listen.group = www-data\nlisten.mode = 0660\n\n"
        "php_admin_value[error_log] = /l/e.log\nphp_admin_flag[log_errors] = on\n\n"
        "pm = dynamic\npm.max_children = 20\n")
    [q] = _pools({"a": {"version": "8.3", "config": "pm = static"}})
    out = render_php_pool(q)
    assert "error_log" not in out and out.endswith("listen.mode = 0660\n\npm = static\n")


def test_php_reload_command():
    assert php_reload_command("8.3") == "php-fpm8.3 -t && systemctl reload php8.3-fpm"
