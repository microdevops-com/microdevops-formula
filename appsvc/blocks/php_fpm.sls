#!pyobjects
# vim: set ft=python:

from salt://appsvc/lib/web.py import render_php_pool, php_reload_command

# php-fpm pools only - this block never installs PHP. Driven by
# `settings["php_fpm"]["pools"]` (keyed map, see presets/generic.yaml):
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


def php_fpm(prefix, pools, require=None):
    """Write the planned pool files and reload affected PHP versions.
    `require`: the log directories (blocks/dirs.sls:log_dirs)."""
    sid = "_".join(prefix + ["php_fpm"])
    reloading = {}
    for pool in pools:
        file_id = "{}_{}".format(sid, pool["key"])
        File.managed(file_id,
                     name=pool["path"],
                     user="root",
                     group="root",
                     mode="644",
                     contents=render_php_pool(pool),
                     **({"require": list(require)} if require else {}))
        if pool["reload"]:
            reloading.setdefault(pool["version"], []).append(File(file_id))

    for version, refs in reloading.items():
        Cmd.run("{}_reload_{}".format(sid, version.replace(".", "_")),
                name=php_reload_command(version),
                onchanges=refs)
