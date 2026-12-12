# vim: set ft=python:

# Building-block dispatch for one instance: which blocks run, in which order,
# and how their requisites connect. Plain Python: it adds state entries to a
# Plan (lib/plan.py), so tests/test_dispatch.py can check that every requisite
# points at a state that exists - for every `appsvc:filter block:` selection.

from salt://appsvc/lib/core.py import BLOCKS
from salt://appsvc/lib/runtimes.py import runtime_plans
from salt://appsvc/lib/web.py import web_plan
from salt://appsvc/lib/systemd.py import systemd_plan
from salt://appsvc/lib/docker.py import docker_plan

from salt://appsvc/blocks/fetch.py import fetch_source
from salt://appsvc/blocks/venv.py import python_venv
from salt://appsvc/blocks/user_ssh.py import user_and_ssh
from salt://appsvc/blocks/dirs.py import install_dir, dirs, log_dirs
from salt://appsvc/blocks/runtime.py import install_runtime
from salt://appsvc/blocks/tools.py import tools
from salt://appsvc/blocks/env_sh.py import env_sh
from salt://appsvc/blocks/sources.py import sources
from salt://appsvc/blocks/config_file.py import config_files
from salt://appsvc/blocks/php_fpm.py import php_fpm
from salt://appsvc/blocks/commands.py import run_commands
from salt://appsvc/blocks/systemd_unit.py import systemd_unit
from salt://appsvc/blocks/docker.py import docker
from salt://appsvc/blocks/cron.py import cron
from salt://appsvc/blocks/nginx_vhost.py import nginx_vhost
from salt://appsvc/blocks/logrotate.py import logrotate


def dispatch(plan, prefix, settings, blocks=None, web=None, units=None, containers=None, deploy=None, full=False):
    """Add the selected instance blocks to `plan` and connect their requisites.

    Preparation refs gate activation, changed refs also trigger a restart,
    and per-source refs gate commands and config files inside checkouts.
    Filtered-out blocks contribute no requisites. `web`, `units` and
    `containers` are the instance's web_plan, systemd_plan and docker_plan when
    the caller already built them (lib/build.py, for its cross-instance
    checks); None builds them here. `deploy` (a CI deploy request) and `full`
    (ci_deploy_docker_full) are for the docker block, see blocks/docker.py.
    """

    def on(block):
        return blocks is None or block in blocks

    blocks = set(blocks) if blocks is not None else None
    skipped = set(BLOCKS) - blocks if blocks is not None else set()

    prepared = []
    # The account and its SSH identity: what owns the directories and runs the
    # checkouts must exist as declared, or those don't run.
    account, ssh_refs = user_and_ssh(plan, prefix, settings) if on("user") else ([], [])
    prepared += account
    install_dir_refs = []
    if on("install_dir"):
        install_dir_refs = install_dir(plan, prefix, settings, require=account) or []
        prepared += install_dir_refs
    dir_refs = {}
    if on("dirs"):
        dir_refs = dirs(plan, prefix, settings, require=account)
        prepared += list(dir_refs.values())

    changed = []
    pyenv_refs = []
    if blocks is None or blocks & {"pyenv", "nvm", "tools", "shell_env"}:
        runtimes = runtime_plans(settings, blocks)
        for runtime in ("pyenv", "nvm"):
            if on(runtime):
                refs = install_runtime(plan, prefix, runtime, runtimes[runtime], prepared)
                changed += refs
                if runtime == "pyenv":
                    pyenv_refs = refs
        if on("tools"):
            changed += tools(plan, prefix, runtimes["tools"], require=account)
        if on("shell_env"):
            prepared += env_sh(plan, prefix, settings, runtimes["env_sh"], require=account) or []

    source_refs = sources(plan, prefix, settings, require=account + ssh_refs) if on("sources") else {}
    changed += list(source_refs.values())

    # Fetch before config: a config file inside install_dir requires the
    # extraction, which could otherwise restore the vendor's copy over it.
    fetch_refs = []
    if settings.get("svc") and on("svc"):
        fetch_refs, data_refs = fetch_source(plan, prefix, settings, require=prepared)
        changed += fetch_refs
        prepared += data_refs
    config_refs = {}
    if on("config"):
        config_refs = config_files(plan, prefix, settings, source_refs, fetch_refs,
                                   require=account, install_dir_refs=install_dir_refs, dir_refs=dir_refs) or {}
        changed += list(config_refs.values())
    if on("venv"):
        # What the venv builds on: the fetch, the account and directories, the
        # pyenv interpreter and checkouts that may hold its requirements. Only
        # states of this apply exist here, so a filtered run keeps working.
        venv_require = list(dict.fromkeys(fetch_refs + prepared + pyenv_refs + list(source_refs.values())))
        changed = list(python_venv(plan, prefix, settings, venv_require,
                                   install_dir_refs=install_dir_refs) or []) + changed

    if web is None:
        web = web_plan(settings, prefix[-1], blocks)
    log_refs = {}
    if on("php_fpm") or on("nginx"):
        # The pools'/vhosts' own prerequisite, so it follows them (not `dirs`)
        # in a filtered apply: `block: nginx` alone must not fail `nginx -t`.
        # {dir: ref}: each pool and vhost requires the directories of its own logs.
        log_refs = log_dirs(plan, prefix, settings, web["log_dirs"], source_refs, dir_refs,
                            require=account, install_dir_refs=install_dir_refs)
    if on("php_fpm"):
        php_fpm(plan, prefix, web["pools"], log_refs=log_refs)

    refs = {"sources": source_refs}
    running = None
    if on("commands"):
        prepared += run_commands(plan, prefix, settings, phase="pre", require=prepared + changed,
                                 refs=refs, skipped=skipped)
    if on("systemd"):
        if units is None:
            units = systemd_plan(settings.get("systemd"), prefix[-1], settings.get("user"))
        running = systemd_unit(plan, prefix, settings, units, watch=changed, require=prepared,
                               account=account)
    docker_refs = []
    if on("docker"):
        if containers is None:
            cfg = settings.get("config")
            if cfg is not None and not isinstance(cfg, dict):
                raise ValueError("config must be a keyed map, got {!r}".format(cfg))
            containers = docker_plan(settings.get("docker"), prefix[-1], list((cfg or {}).keys()))
        docker_refs = docker(plan, prefix, containers, require=prepared + changed,
                             config_refs=config_refs, deploy=deploy, full=full)
    if on("commands"):
        # A kept unit's _reconcile already requires everything prepared and
        # changed (pre commands included). Without one (no units, only
        # `delete: true`, or systemd filtered out) post commands require those
        # directly, so a failed checkout, config or pre command stops them.
        # Requested deletions (systemd _delete, docker _delete and its env
        # file) and containers (with their exec commands) are waited for too.
        kept = bool(running) and any(not unit["delete"] for unit in units)
        post_require = (running if kept else prepared + changed + (running or [])) + docker_refs
        run_commands(plan, prefix, settings, phase="post", require=post_require, refs=refs, skipped=skipped)

    if on("cron"):
        cron(plan, prefix, settings, require=account)
    if on("nginx"):
        sockets = {pool["key"]: pool["listen"] for pool in web["pools"]}
        nginx_vhost(plan, prefix, web["vhosts"], sockets, log_refs=log_refs)
    if on("logrotate"):
        logrotate(plan, prefix, web["rotation"])
