# vim: set ft=python:

from salt://appsvc/blocks/script.py import activate_staged, staged_path
from salt://appsvc/lib/web.py import pool_log_dirs

def render_php_pool(pool):
    """Render one normalized pool to a pool.d file body (same shape as
    app/files/php-generic/pool.conf). error_log / slowlog lines only when set;
    `config` is appended verbatim after a blank line; ends with a newline."""
    lines = [
        "[{}]".format(pool["name"]),
        "user = {}".format(pool["user"]),
        "group = {}".format(pool["group"]),
        "",
        "listen = {}".format(pool["listen"]),
        "listen.owner = {}".format(pool["listen_owner"]),
        "listen.group = {}".format(pool["listen_group"]),
        "listen.mode = {}".format(pool["listen_mode"]),
    ]
    if pool["error_log"]:
        lines += ["",
                  "php_admin_value[error_log] = {}".format(pool["error_log"]),
                  "php_admin_flag[log_errors] = on"]
    if pool["slow_log"]:
        lines += ["",
                  "slowlog = {}".format(pool["slow_log"]),
                  "request_slowlog_timeout = {}".format(pool["slow_timeout"]),
                  "request_slowlog_trace_depth = {}".format(pool["slow_trace_depth"])]
    body = "\n".join(lines) + "\n"
    if pool["config"]:
        body += "\n" + pool["config"]
        if not body.endswith("\n"):
            body += "\n"
    return body


# php-fpm pools only - this block never installs PHP. Driven by
# `settings["php_fpm"]["pools"]` (keyed map, see pillar.example):
#
#   php_fpm:
#     pools:
#       web:
#         version: "8.3"            # required, MUST be a quoted string
#         log:
#           error: "{install_dir}/log/php/web.error.log"
#           slow: "{install_dir}/log/php/web.slow.log"   # + slow_timeout (10), slow_trace_depth (0)
#         config: |
#           pm = dynamic
#           pm.max_children = 20


def php_fpm(plan, prefix, pools, log_refs=None):
    """Render the planned pool files to the staging dir, then activate each:
    live file, `php-fpm<v> -t`, reload, rollback on failure (ADR 0025).
    `reload: false` keeps the test but reloads nothing.
    `log_refs`: {dir: ref} from blocks/dirs.py:log_dirs; a pool requires the
    directories of its own logs."""
    sid = "_".join(prefix + ["php_fpm"])
    for pool in pools:
        file_id = "{}_{}".format(sid, pool["key"])
        version = pool["version"]
        plan.add("file.managed", file_id,
                 name=staged_path(pool["path"]),
                 user="root",
                 group="root",
                 mode="644",
                 makedirs=True,
                 contents=render_php_pool(pool))
        logs = [log_refs[d] for d in pool_log_dirs(pool)] if log_refs is not None else []
        reload_cmd = "systemctl reload php{}-fpm".format(version) if pool["reload"] else "true"
        activate_staged(plan, file_id + "_activate", pool["path"], "php-fpm{} -t".format(version), reload_cmd,
                        require=[("file", file_id)] + logs)
