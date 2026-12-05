# vim: set ft=python:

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


def php_reload_command(version):
    """Validate the config, then reload the versioned php-fpm unit."""
    return "php-fpm{v} -t && systemctl reload php{v}-fpm".format(v=version)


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


def php_fpm(plan, prefix, pools, require=None):
    """Write the planned pool files and reload affected PHP versions.
    `require`: the log directories (blocks/dirs.py:log_dirs)."""
    sid = "_".join(prefix + ["php_fpm"])
    reloading = {}
    for pool in pools:
        file_id = "{}_{}".format(sid, pool["key"])
        plan.add("file.managed", file_id,
                 name=pool["path"],
                 user="root",
                 group="root",
                 mode="644",
                 contents=render_php_pool(pool),
                 **({"require": list(require)} if require else {}))
        if pool["reload"]:
            reloading.setdefault(pool["version"], []).append(("file", file_id))

    for version, refs in reloading.items():
        plan.add("cmd.run", "{}_reload_{}".format(sid, version.replace(".", "_")),
                 name=php_reload_command(version),
                 onchanges=refs)
