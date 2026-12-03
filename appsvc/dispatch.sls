#!pyobjects
# vim: set ft=python:

# Building-block dispatch for one instance: which blocks run, in which order,
# and how their requisites connect. Kept out of init.sls so tests/test_dispatch.py
# can run it against fake state factories and check that every requisite
# points at a state that exists - for every `appsvc:filter block:` selection.

from salt://appsvc/lib/core.py import BLOCKS
from salt://appsvc/lib/runtimes.py import runtime_plans
from salt://appsvc/lib/web.py import web_plan

from salt://appsvc/blocks/fetch.sls import fetch_source
from salt://appsvc/blocks/venv.sls import python_venv
from salt://appsvc/blocks/user_ssh.sls import user_and_ssh
from salt://appsvc/blocks/dirs.sls import install_dir, dirs, log_dirs
from salt://appsvc/blocks/runtime.sls import install_runtime
from salt://appsvc/blocks/tools.sls import tools
from salt://appsvc/blocks/env_sh.sls import env_sh
from salt://appsvc/blocks/sources.sls import sources
from salt://appsvc/blocks/config_file.sls import config_files
from salt://appsvc/blocks/php_fpm.sls import php_fpm
from salt://appsvc/blocks/commands.sls import run_commands
from salt://appsvc/blocks/systemd_unit.sls import systemd_unit
from salt://appsvc/blocks/cron.sls import cron
from salt://appsvc/blocks/nginx_vhost.sls import nginx_vhost
from salt://appsvc/blocks/logrotate.sls import logrotate


def dispatch(prefix, settings, blocks=None, web=None):
    """Emit the selected instance blocks and connect their requisites.

    Preparation refs gate activation, changed refs also trigger a restart,
    and per-source refs gate commands and config files inside checkouts.
    Filtered-out blocks contribute no requisites.
    """

    def on(block):
        return blocks is None or block in blocks

    blocks = set(blocks) if blocks is not None else None
    skipped = set(BLOCKS) - blocks if blocks is not None else set()

    prepared = []
    if on("user"):
        prepared += user_and_ssh(prefix, settings) or []
    if on("install_dir"):
        prepared += install_dir(prefix, settings) or []
    if on("dirs"):
        prepared += dirs(prefix, settings)

    changed = []
    if blocks is None or blocks & {"pyenv", "nvm", "tools", "shell_env"}:
        runtimes = runtime_plans(settings, blocks)
        for runtime in ("pyenv", "nvm"):
            if on(runtime):
                changed += install_runtime(prefix, runtime, runtimes[runtime], prepared)
        if on("tools"):
            changed += tools(prefix, runtimes["tools"])
        if on("shell_env"):
            prepared += env_sh(prefix, settings, runtimes["env_sh"]) or []

    source_refs = sources(prefix, settings) if on("sources") else {}
    changed += list(source_refs.values())
    if on("config"):
        changed += list(config_files(prefix, settings, source_refs) or [])

    fetch_refs = []
    if settings.get("svc") and on("svc"):
        fetch_refs = fetch_source(prefix, settings)
        changed += fetch_refs
    if on("venv"):
        changed = list(python_venv(prefix, settings, fetch_refs) or []) + changed

    if web is None:
        web = web_plan(settings, prefix[-1], blocks)
    log_refs = []
    if on("php_fpm") or on("nginx"):
        # The pools'/vhosts' own prerequisite, so it follows them (not `dirs`)
        # in a filtered apply: `block: nginx` alone must not fail `nginx -t`.
        log_refs = log_dirs(prefix, settings, web["log_dirs"], source_refs, explicit=on("dirs"))
    if on("php_fpm"):
        php_fpm(prefix, web["pools"], require=log_refs)

    refs = {"sources": source_refs}
    running = None
    if on("commands"):
        prepared += run_commands(prefix, settings, phase="pre", require=prepared + changed,
                                 refs=refs, skipped=skipped)
    if on("systemd"):
        running = systemd_unit(prefix, settings, watch=changed, require=prepared)
    if on("commands"):
        run_commands(prefix, settings, phase="post", require=running, refs=refs, skipped=skipped)

    if on("cron"):
        cron(prefix, settings)
    if on("nginx"):
        sockets = {pool["key"]: pool["listen"] for pool in web["pools"]}
        nginx_vhost(prefix, web["vhosts"], sockets, require=log_refs)
    if on("logrotate"):
        logrotate(prefix, web["rotation"])
