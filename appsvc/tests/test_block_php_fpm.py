from appsvc_blocks.php_fpm import php_fpm, render_php_pool
from appsvc_lib.plan import Plan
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


def _states(pools, log_refs=None):
    plan = Plan()
    php_fpm(plan, ["inst"], _pools(pools), log_refs=log_refs)
    return {(e["state"], e["id"]): e["kwargs"] for e in plan.states}


def test_pool_is_staged_and_activated():
    # the pool requires the directories of its own logs, not every log dir
    logs = [("file", "inst_dir_err"), ("file", "inst_log_dir_slow")]
    log_refs = {"/l/err": logs[0], "/l/slow": logs[1], "/var/log/nginx": ("file", "inst_log_dir_nginx")}
    states = _states({"a": {"version": "8.3", "log": {"error": "/l/err/a.log", "slow": "/l/slow/a.log"}}},
                     log_refs=log_refs)
    assert set(states) == {("file.managed", "inst_php_fpm_a"), ("cmd.script", "inst_php_fpm_a_activate")}
    staged = states[("file.managed", "inst_php_fpm_a")]
    assert staged["name"] == "/etc/appsvc/staged/etc/php/8.3/fpm/pool.d/inst_a.conf"
    assert (staged["user"], staged["group"], staged["mode"], staged["makedirs"]) == ("root", "root", "644", True)
    assert "require" not in staged
    act = states[("cmd.script", "inst_php_fpm_a_activate")]
    assert act["require"] == [("file", "inst_php_fpm_a")] + logs
    assert ("--staged /etc/appsvc/staged/etc/php/8.3/fpm/pool.d/inst_a.conf "
            "--live /etc/php/8.3/fpm/pool.d/inst_a.conf "
            "--test 'php-fpm8.3 -t' --reload 'systemctl reload php8.3-fpm'") in act["name"]
    assert "--link" not in act["name"]


def test_pool_reload_false_keeps_the_test_but_reloads_nothing():
    states = _states({"a": {"version": "8.3", "reload": False}})
    act = states[("cmd.script", "inst_php_fpm_a_activate")]
    assert "--test 'php-fpm8.3 -t' --reload true" in act["name"]
    assert act["require"] == [("file", "inst_php_fpm_a")]


def test_each_pool_has_its_own_activation():
    states = _states({"a": {"version": "8.3"}, "b": {"version": "8.2"}})
    assert [k[1] for k in states if k[0] == "cmd.script"] == ["inst_php_fpm_a_activate", "inst_php_fpm_b_activate"]
