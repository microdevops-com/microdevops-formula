# vim: set ft=python:

# build_plan(ctx): everything init.sls used to do between reading pillar and
# emitting states - merge, expand and check every instance, then dispatch the
# selected ones into a Plan (lib/plan.py). Plain Python, no Salt: edge.py builds
# the ctx from the renderer's globals and emits the returned states; tests pass
# a fake ctx.
#
# ctx:
#   appsvc          the `appsvc` pillar subtree ({} when there is none)
#   pillar_lookup   (path, missing) -> value, or `missing` as given (for `when_pillar` and
#                   `pillar:` refs; the whole pillar, not only the subtree)
#   grains          {"id", "osarch", "kernel", "cpuarch"}
#   load_file       (salt_url, missing_ok=False) -> str | None: the contents of a
#                   salt:// file (defaults.yaml, presets)
#   log             a logger: debug/warning
#   stage           optional stage name from a stage entrypoint (`appsvc.<stage>`);
#                   None for `appsvc` (all stages)

import yaml

from salt://appsvc/compat.py import check_compat
from salt://appsvc/lib/core.py import INSTALL_DIR_PLACEHOLDER, check_map_key, check_stage, minion_gate, pillar_gate, resolve_pillar_refs, append_at_path, check_dir_isolation, check_path_claims, check_svc_root_owned, check_install_dir_set, check_layer_keys, check_no_install_dir_used, check_vars, collect_scrape_jobs, expand, flag, join_args, merge_settings, parse_filter, select_instances, selected_blocks, split_dir_perms, user_home, user_owner
from salt://appsvc/lib/release.py import check_release_deferred, expand_release_phase, fetch_target, normalize_osarch
from salt://appsvc/lib/runtimes.py import RUNTIME_PLACEHOLDERS, check_runtime_sharing, runtime_paths
from salt://appsvc/lib/systemd.py import check_unit_names, systemd_plan
from salt://appsvc/lib/docker.py import check_ci_request, check_container_names, docker_plan
from salt://appsvc/lib/rabbitmq.py import rabbitmq_endpoints, rabbitmq_plan
from salt://appsvc/lib/web.py import check_web_ownership, web_plan
from salt://appsvc/lib/dispatch.py import dispatch
from salt://appsvc/blocks/cron.py import check_cron_identifiers
from salt://appsvc/blocks/rabbitmq.py import rabbitmq
from salt://appsvc/lib/plan.py import Plan

# The keys of the appsvc pillar subtree. `_ci_deploy_docker_v1` is the machine
# interface of a CI deploy (blocks/docker.py), `ci_deploy_docker_full` the
# operator's: both deploy `ci_deploy_only` containers.
APPSVC_KEYS = ("instances", "presets", "vars", "filter", "github_token", "_ci_deploy_docker_v1",
               "ci_deploy_docker_full")

PHASE1_PLACEHOLDERS = ("name", "type", "version", "tag", "tag_vstrip", "tag_re", "tag_vstrip_re",
                       "osarch", "kernel_lower",
                       "cpuarch", "grain_id")
PHASE2_PLACEHOLDERS = ("install_dir", "exec", "args", "user_name", "user_group", "svc_target", "venv_dir", "home",
                      # filled per systemd unit by lib/systemd.py:systemd_plan
                      "unit", "unit_name",
                      # filled per docker container by lib/docker.py
                      "container", "container_name",
                      # filled per vhost / pool by lib/web.py
                      "vhost", "vhost_name", "pool", "pool_name", "php_version") + RUNTIME_PLACEHOLDERS
# A var can't take any of these names - each has one meaning, the formula's own
# value. "file"/"binary"/"confname" are filled late by fetch / config.
RESERVED_PLACEHOLDERS = PHASE1_PLACEHOLDERS + PHASE2_PLACEHOLDERS + ("file", "binary", "confname")


def _cfg(appsvc, key, default=None):
    """The value at the `:`-separated `key` in the appsvc pillar subtree, or
    `default` when a step is missing (or null). A step that is present but not
    a mapping, where the path goes deeper, fails: it is a pillar mistake, not
    an absent key."""
    pointer = appsvc
    walked = "appsvc"
    for part in key.split(":"):
        if pointer is None:
            return default
        if not isinstance(pointer, dict):
            raise ValueError("{}: must be a mapping, got {!r}".format(walked, pointer))
        if part not in pointer:
            return default
        pointer = pointer[part]
        walked += ":" + part
    return pointer


def _mapping(value, path):
    """`value` as a mapping: null is an empty one, anything else that is not
    a mapping fails naming `path`."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("{}: must be a mapping, got {!r}".format(path, value))
    return value


def _deploy_request(request, expanded, docker_plans):
    """The `deploy` argument of dispatch for a validated CI request, once the
    instance's settings are expanded: the container must exist, be
    `ci_deploy_only` and not `delete: true`, docker must be managed, and
    `environment_file` variables need an `environment_file` to land in."""
    where = "appsvc:_ci_deploy_docker_v1"
    instance, key = request["instance"], request["container"]
    if not flag(expanded[instance].get("docker") or {}, "manage", True, "instance {}: docker".format(instance)):
        raise ValueError("{}: instance {!r} has docker.manage: false".format(where, instance))
    containers = {c["key"]: c for c in docker_plans[instance]}
    if key not in containers:
        raise ValueError("{}: instance {!r} has no container {!r} (declared: {})".format(
            where, instance, key, ", ".join(containers) or "none"))
    container = containers[key]
    if not container["ci_deploy_only"]:
        raise ValueError("{}: container {!r} is not ci_deploy_only: a CI deploy is for those, "
                         "`state.apply appsvc` deploys the others".format(where, key))
    if container["delete"]:
        raise ValueError("{}: container {!r} is `delete: true`, nothing to deploy".format(where, key))
    if request["has_environment_file"] and not container["environment_file"]:
        raise ValueError("{}: environment_file given but container {!r} has no environment_file "
                         "(nowhere to mount it)".format(where, key))
    return {"container": key, "image": request["image"], "environment": request["environment"],
            "environment_file_vars": request["environment_file_vars"]}


def build_plan(ctx):
    """The ordered list of state entries (lib/plan.py) for the whole pillar."""
    appsvc = _mapping(ctx["appsvc"], "appsvc")
    pillar_lookup = ctx["pillar_lookup"]
    grains = ctx["grains"]
    load_file = ctx["load_file"]
    log = ctx["log"]
    entry_stage = ctx.get("stage")
    if entry_stage is not None:
        check_stage(entry_stage, "appsvc entrypoint stage")

    def cfg(key, default=None):
        return _cfg(appsvc, key, default)

    # --- defaults & presets ---------------------------------------------------
    DEFAULTS = yaml.safe_load(load_file("salt://appsvc/defaults.yaml") or "") or {}

    _preset_cache = {}

    def load_preset(name):
        """Lazily load & cache a bundled preset (salt://appsvc/presets/{name}.yaml),
        deep-merged with any pillar override at appsvc:presets:{name}. Presets ship
        with the formula so instances only need to override what differs, instead
        of copying whole app configs into pillar. A preset name with no matching
        bundled file is treated as empty - only the pillar override applies."""
        if name not in _preset_cache:
            _content = load_file("salt://appsvc/presets/{}.yaml".format(name), missing_ok=True)
            bundled = yaml.safe_load(_content or "") or {}
            override = cfg("presets:{}".format(name), {})
            _preset_cache[name] = merge_settings(bundled, override)
        return _preset_cache[name]

    plan = Plan()

    # --- main loop: merge+format every instance, then gather+dispatch the selected -
    #
    # Two passes, because cross-instance scrape collection needs every producer
    # already formatted. Pass 1 (merge + expand) is purely per-instance and runs for
    # ALL instances, so a selected consumer can gather any producer's expanded
    # `scrape` jobs - including producers excluded from this apply. Pass 2 gathers
    # and dispatches only the `selected` subset. Expansion is uniform: scrape configs
    # are expanded by the same two-phase pass as everything else, in the producer's
    # own scope - no separate formatting step.

    instances = _mapping(cfg("instances", {}), "appsvc:instances")
    for instance_name, instance in instances.items():
        _mapping(instance, "appsvc:instances:{}".format(instance_name))
    presets = _mapping(cfg("presets", {}), "appsvc:presets")
    for preset_name, preset in presets.items():
        _mapping(preset, "appsvc:presets:{}".format(preset_name))

    # Old pillar shapes (formats a later appsvc version changed) fail first, all at
    # once, each pointing at its CHANGELOG.md entry - see compat.py.
    check_compat(instances, presets, appsvc)
    check_layer_keys(instances, presets)
    # A misspelled or future top-level key (e.g. _ci_deploy_docker_v2 before it
    # exists) must fail, not silently deploy nothing.
    unknown = sorted(str(key) for key in appsvc if key not in APPSVC_KEYS)
    if unknown:
        raise ValueError("appsvc: unknown key(s) {} - allowed: {}".format(", ".join(unknown), ", ".join(APPSVC_KEYS)))
    deploy_full = flag(appsvc, "ci_deploy_docker_full", False, "appsvc")
    request = check_ci_request(cfg("_ci_deploy_docker_v1")) if "_ci_deploy_docker_v1" in appsvc else None

    # Operator-defined placeholders: appsvc:vars is the bottom settings layer, under
    # the preset's and the instance's own `vars` (the later layer silently wins).
    global_vars = cfg("vars", None)
    if global_vars is not None and not isinstance(global_vars, dict):
        raise ValueError("appsvc:vars must be a mapping, got {!r}".format(global_vars))

    # `only_on_minion` (instance or preset): an instance not listing this minion's
    # id is dropped here, before `when_pillar` is even looked at.
    # `when_pillar` (instance or preset): an instance whose pillar path is missing
    # or empty is dropped here, as if it weren't in pillar - no states, no unit-name
    # or scrape participation, and nothing it deployed earlier is removed. Old-shape
    # checks above still cover it.
    # Every instance, before gating and filtering: the key is {name} in paths
    # (install_dir, logrotate, vhost/pool names) and the preset key is {type}.
    for instance_name in instances:
        check_map_key("appsvc:instances", instance_name)
    # Override keys too: they are looked up by the instance's `preset` string,
    # so an unquoted `123:` (a YAML number) would silently never apply.
    for preset_name in presets:
        check_map_key("appsvc:presets", preset_name)
    for instance_name, instance in instances.items():
        if (instance or {}).get("preset") is not None:
            check_map_key("appsvc:instances:{}: preset".format(instance_name), instance["preset"])

    declared = instances
    gated = {}
    dropped = {}    # {instance: the gate that dropped it}
    instance_stages = {}
    for instance_name, instance in instances.items():
        instance = instance or {}
        preset = load_preset(instance["preset"]) if instance.get("preset") else {}
        # The instance's own key wins, an explicit null included (turns a preset's
        # gate off, or resets `stage` to the default 'app').
        only_on = instance["only_on_minion"] if "only_on_minion" in instance else preset.get("only_on_minion")
        gate = instance["when_pillar"] if "when_pillar" in instance else preset.get("when_pillar")
        raw_stage = instance["stage"] if "stage" in instance else preset.get("stage")
        try:
            on_this_minion = minion_gate(only_on, grains.get("id"))
            missing = pillar_gate(gate, pillar_lookup) if on_this_minion else None
            effective_stage = check_stage(raw_stage, "stage") if on_this_minion and missing is None else None
        except ValueError as exc:
            raise ValueError("appsvc:instances:{}: {}".format(instance_name, exc)) from None
        if not on_this_minion:
            dropped[instance_name] = "only_on_minion"
            log.debug("appsvc: skipping instance %s: only_on_minion does not list this minion",
                      instance_name)
        elif missing is None:
            gated[instance_name] = instance
            instance_stages[instance_name] = effective_stage
        else:
            dropped[instance_name] = "when_pillar"
            log.debug("appsvc: skipping instance %s: when_pillar %s is missing or empty",
                      instance_name, missing)
    instances = gated

    # Optional `appsvc:filter` (operator-typed, usually on the CLI) scopes this apply
    # to a subset - e.g. pillar='{appsvc: {filter: "stage: monitoring; name: vm*; block: cron"}}'.
    # stage/name/preset gate the expensive `latest` resolution (pass 1) and dispatch
    # (pass 2); `block` limits which blocks dispatch emits for the selected
    # instances, and a block clause without svc skips the resolution too. Formatting
    # itself runs for every instance so cross-instance scrape gathering and unit-name
    # checks stay correct.
    filter_spec = parse_filter(cfg("filter", ""))
    has_filter = bool(filter_spec)
    if entry_stage is not None:
        if "stage" in filter_spec:
            raise ValueError("appsvc.{} cannot be combined with a 'stage:' clause in appsvc:filter".format(entry_stage))
        if request is not None:
            raise ValueError("appsvc:_ci_deploy_docker_v1 cannot be combined with appsvc.{}".format(entry_stage))
        filter_spec = dict(filter_spec, stage=[entry_stage])
    selected = select_instances(instances, filter_spec, stages=instance_stages)
    blocks = selected_blocks(filter_spec)
    # A CI deploy request (`_ci_deploy_docker_v1`) selects its one instance and
    # the docker block, and nothing else. Each way it could silently deploy
    # nothing (a green CI job with no container touched) fails here instead.
    if request is not None:
        if cfg("filter"):
            raise ValueError("appsvc:_ci_deploy_docker_v1 cannot be combined with appsvc:filter")
        if deploy_full:
            raise ValueError("appsvc:_ci_deploy_docker_v1 cannot be combined with appsvc:ci_deploy_docker_full")
        if request["instance"] not in declared:
            raise ValueError("appsvc:_ci_deploy_docker_v1: instance {!r} is not in appsvc:instances (declared: {})"
                             .format(request["instance"], ", ".join(sorted(map(str, declared))) or "none"))
        if request["instance"] not in instances:
            raise ValueError("appsvc:_ci_deploy_docker_v1: instance {!r} is not applied on this minion "
                             "(dropped by its {} gate)".format(request["instance"], dropped[request["instance"]]))
        selected = {request["instance"]}
        blocks = {"docker"}
    if not selected and instances:
        if entry_stage is not None:
            if has_filter:
                log.warning("appsvc.%s with filter %r matched no instances; nothing to apply",
                            entry_stage, cfg("filter", ""))
            else:
                log.debug("appsvc.%s: no instances in stage %r; nothing to apply",
                          entry_stage, entry_stage)
        else:
            log.warning("appsvc:filter %r matched no instances; nothing to apply",
                        cfg("filter", ""))

    # `latest` is looked up only when the svc block runs: no block clause, or
    # one that names svc (ADR 0006). Otherwise the lookup is deferred and
    # check_release_deferred fails the render if a running block needs it.
    resolve = blocks is None or "svc" in blocks

    release_context = {
        "osarch": normalize_osarch(grains.get("osarch") or ""),
        "cache_dir": DEFAULTS.get("cache_dir"),
        "resolve_cache_ttl": DEFAULTS.get("resolve_cache_ttl", 0),
        "github_token": cfg("github_token", None),
    }

    # Pass 1: merge + two-phase expand every instance into a fully formatted dict.
    expanded = {}
    unit_plans = {}
    docker_plans = {}
    rabbitmq_plans = {}
    for instance_name, instance in instances.items():
        preset_name = instance.get("preset")
        preset = load_preset(preset_name) if preset_name else {}

        # install_dir / user.home may be a path or {name, group, mode}: lifted to
        # mappings so the layers merge key by key, then back to path strings
        # before expand (see lib/core.py:lift_dir_specs / split_dir_perms).
        settings = merge_settings(DEFAULTS, {"vars": global_vars} if global_vars else {}, preset, instance)
        settings["name"] = instance_name
        try:
            check_vars(settings.get("vars"), RESERVED_PLACEHOLDERS)
            settings = resolve_pillar_refs(settings, pillar_lookup)
        except ValueError as exc:
            raise ValueError("appsvc:instances:{}: {}".format(instance_name, exc)) from None
        # No default install_dir: the preset or the instance sets it (null = none).
        check_install_dir_set(settings, instance_name)
        settings = split_dir_perms(settings)
        # Omit a null install_dir from both scopes so references stay literal
        # for check_no_install_dir_used.
        no_install_dir = settings.get("install_dir") is None
        if no_install_dir:
            settings.pop("install_dir")
        settings.setdefault("type", preset_name or instance_name)
        check_map_key("appsvc:instances:{}: type".format(instance_name), settings["type"])

        identity = dict(
            name=instance_name,
            type=settings["type"],
            osarch=release_context["osarch"],
            kernel_lower=(grains.get("kernel") or "").lower(),
            cpuarch=grains.get("cpuarch") or "",
            grain_id=grains.get("id") or "",
        )
        try:
            in_scope = instance_name in selected
            settings, base_scope = expand_release_phase(
                settings, identity, release_context if in_scope and resolve else None,
                defer_latest=in_scope and not resolve)
        except ValueError as exc:
            raise ValueError("appsvc:instances:{}: {}".format(instance_name, exc)) from None

        # Phase 2: a second pass for keys only resolvable once phase 1 has
        # produced install_dir/exec/user - avoids fragile nested-placeholder
        # syntax like "{svc[exec]}" in pillar/presets.
        svc = _mapping(settings.get("svc"), "appsvc:instances:{}: svc".format(instance_name))
        venv = _mapping(settings.get("venv"), "appsvc:instances:{}: venv".format(instance_name))
        user = settings.get("user")
        user_name, user_group = user_owner(user)
        home = user_home(user)
        # Runtime paths (nvm_dir/pyenv_root/tools_dir/env_sh): per-user layout for a
        # non-root user, global for root, explicit nvm.dir/pyenv.root/shell_env.path win.
        runtime = runtime_paths(user_name, home, instance_name, settings.get("nvm"),
                                settings.get("pyenv"), settings.get("shell_env"),
                                scope={"home": home, "user_name": user_name,
                                       "install_dir": settings.get("install_dir", INSTALL_DIR_PLACEHOLDER)})
        extra_scope = dict(base_scope,
                           nvm_dir=runtime["nvm_dir"],
                           pyenv_root=runtime["pyenv_root"],
                           tools_dir=runtime["tools_dir"],
                           env_sh=runtime["env_sh"],
                           exec=svc.get("exec", ""),
                           args=join_args(svc.get("args", []), svc["args_prefix"] if svc.get("args_prefix") is not None else "-"),
                           user_name=user_name,
                           user_group=user_group,
                           home=home,
                           # Guarded on svc.source so a no-svc (or not-yet-resolved,
                           # e.g. grafana's intentionally-empty source pre-resolve)
                           # instance gets "" instead of fetch_target's ValueError.
                           # {svc_target} is what makes a plaintext-script instance
                           # near zero-config: ExecStart: "{venv_dir}/bin/python {svc_target}".
                           svc_target=fetch_target(svc, settings.get("install_dir", INSTALL_DIR_PLACEHOLDER)) if svc.get("source") else "",
                           # Already resolved by phase 1 (venv.dir's default
                           # "{install_dir}/venv" self-resolves the same way
                           # install_dir/svc.source do - see WHITEPAPER.md §5).
                           venv_dir=venv.get("dir", ""))
        deferred = instance_name in selected and not resolve
        if deferred and "source" in svc and not svc["source"]:
            # A resolver fills this source (grafana's, pinned or latest), and
            # the lookup is skipped: leave {svc_target} literal, so
            # check_release_deferred catches a block that uses it, rather
            # than hand it "".
            del extra_scope["svc_target"]
        try:
            settings = expand(settings, extra_scope)
        except ValueError as exc:
            raise ValueError("appsvc:instances:{}: {}".format(instance_name, exc)) from None
        if deferred:
            check_release_deferred(settings, instance_name)

        unit_plans[instance_name] = systemd_plan(settings.get("systemd"), instance_name, settings.get("user"))
        config_map = _mapping(settings.get("config"), "appsvc:instances:{}: config".format(instance_name))
        docker_plans[instance_name] = docker_plan(settings.get("docker"), instance_name, list(config_map.keys()))
        try:
            rabbitmq_plans[instance_name] = rabbitmq_plan(settings.get("rabbitmq"), instance_name)
        except ValueError as exc:
            raise ValueError("appsvc:instances:{}: {}".format(instance_name, exc)) from None
        if no_install_dir:
            check_no_install_dir_used(settings, instance_name, unit_plans[instance_name])
            settings["install_dir"] = None

        expanded[instance_name] = settings

    # Unit names are host-global: two instances must not manage the same unit.
    # Checked across ALL instances, not just the selected ones.
    check_unit_names(unit_plans)
    # Container names are host-global too.
    check_container_names(docker_plans)
    deploy = _deploy_request(request, expanded, docker_plans) if request is not None else None
    # Cron identifiers share a user's crontab across instances: same rule.
    check_cron_identifiers(expanded)
    # A user in the group that guards another instance's 750 home/install_dir
    # (typically www-data) could read it.
    check_dir_isolation(expanded)
    check_svc_root_owned(expanded)
    # config, dirs and docker env files: one owner per host path.
    check_path_claims(expanded, docker_plans)
    # nvm/pyenv checkouts and defaults shared by several instances must agree.
    check_runtime_sharing(expanded)
    web_plans = {}
    if selected and (blocks is None or blocks & {"nginx", "php_fpm", "logrotate"}):
        web_plans = {name: web_plan(settings, name, blocks) for name, settings in expanded.items()}
        check_web_ownership(web_plans, blocks)

    # RabbitMQ is an independent block (WHITEPAPER §6): merged across every
    # applicable instance, one state per broker endpoint, before every
    # instance and with no requisite in or out.
    rabbitmq(plan, rabbitmq_endpoints(rabbitmq_plans, selected, blocks, stage=entry_stage))

    # Pass 2: gather cross-instance scrape jobs and dispatch the selected instances.
    for instance_name, settings in expanded.items():
        if instance_name not in selected:
            continue

        if "scrape_collect" in settings:
            jobs = collect_scrape_jobs(expanded, instance_name)
            append_at_path(settings, settings["scrape_collect"], jobs, unique_key="job_name")

        try:
            dispatch(plan, ["appsvc", instance_name], settings, blocks, web_plans.get(instance_name),
                     unit_plans[instance_name], docker_plans[instance_name], deploy=deploy, full=deploy_full)
        except ValueError as exc:
            # A block's diagnostic names the entry (commands:<key>: ...); add the instance.
            raise ValueError("appsvc:instances:{}: {}".format(instance_name, exc)) from None

    # Salt exits non-zero for an SLS with no states, so `appsvc.<stage>` on a
    # minion without states in that stage would look failed. One no-op state
    # makes it a success. A filter that matched nothing stays empty (and
    # non-zero), as it does for plain `appsvc` (ADR 0031).
    if entry_stage is not None and not plan.states and not has_filter:
        plan.add("test.nop", "appsvc_stage_{}_empty".format(entry_stage))

    return plan.states
