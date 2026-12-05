# vim: set ft=python:

# build_plan(ctx): everything init.sls used to do between reading pillar and
# emitting states - merge, expand and check every instance, then dispatch the
# selected ones into a Plan (lib/plan.py). Plain Python, no Salt: init.sls builds
# the ctx from the renderer's globals and emits the returned states; tests pass
# a fake ctx.
#
# ctx:
#   appsvc          the `appsvc` pillar subtree ({} when there is none)
#   pillar_lookup   path -> value, or PILLAR_MISSING (for `when_pillar` and
#                   `pillar:` refs; the whole pillar, not only the subtree)
#   grains          {"id", "osarch", "kernel", "cpuarch"}
#   load_file       (salt_url, missing_ok=False) -> str | None: the contents of a
#                   salt:// file (defaults.yaml, presets)
#   log             a logger: debug/warning

import yaml

from salt://appsvc/compat.py import check_compat
from salt://appsvc/lib/core.py import INSTALL_DIR_PLACEHOLDER, PILLAR_MISSING, check_map_key, pillar_gate, resolve_pillar_refs, append_at_path, check_dir_isolation, check_svc_root_owned, check_install_dir_set, check_layer_keys, check_no_install_dir_used, check_vars, collect_scrape_jobs, expand, join_args, merge_settings, parse_filter, select_instances, selected_blocks, split_dir_perms, user_home
from salt://appsvc/lib/release.py import expand_release_phase, fetch_target, normalize_osarch
from salt://appsvc/lib/runtimes.py import RUNTIME_PLACEHOLDERS, runtime_paths
from salt://appsvc/lib/systemd.py import check_unit_names, systemd_plan
from salt://appsvc/lib/web.py import check_web_ownership, web_plan
from salt://appsvc/lib/dispatch.py import dispatch
from salt://appsvc/blocks/cron.py import check_cron_identifiers
from salt://appsvc/lib/plan.py import Plan

# Phase-1 placeholders (see the main loop).
PHASE1_PLACEHOLDERS = ("name", "type", "version", "tag", "tag_vstrip", "tag_re", "tag_vstrip_re",
                       "osarch", "kernel_lower",
                       "cpuarch", "grain_id")
# Placeholder names injected into the phase-2 scope (see below).
PHASE2_PLACEHOLDERS = ("install_dir", "exec", "args", "user_name", "user_group", "svc_target", "venv_dir", "home",
                      # filled per systemd unit by lib/systemd.py:systemd_plan
                      "unit", "unit_name",
                      # filled per vhost / pool by lib/web.py
                      "vhost", "vhost_name", "pool", "pool_name", "php_version") + RUNTIME_PLACEHOLDERS
# A var can't take any of these names - each has one meaning, the formula's own
# value. "file"/"binary"/"confname" are filled late by fetch / config.
RESERVED_PLACEHOLDERS = PHASE1_PLACEHOLDERS + PHASE2_PLACEHOLDERS + ("file", "binary", "confname")


def _cfg(appsvc, key, default=None):
    """The value at the `:`-separated `key` in the appsvc pillar subtree, or
    `default` when any step is missing or not a mapping."""
    pointer = appsvc
    for part in key.split(":"):
        if not isinstance(pointer, dict) or part not in pointer:
            return default
        pointer = pointer[part]
    return pointer


def build_plan(ctx):
    """The ordered list of state entries (lib/plan.py) for the whole pillar."""
    appsvc = ctx["appsvc"]
    pillar_lookup = ctx["pillar_lookup"]
    grains = ctx["grains"]
    load_file = ctx["load_file"]
    log = ctx["log"]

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

    instances = cfg("instances", {})

    # Old pillar shapes (formats a later appsvc version changed) fail first, all at
    # once, each pointing at its CHANGELOG.md entry - see compat.py.
    check_compat(instances, cfg("presets", {}), appsvc)
    check_layer_keys(instances, cfg("presets", {}))

    # Operator-defined placeholders: appsvc:vars is the bottom settings layer, under
    # the preset's and the instance's own `vars` (the later layer silently wins).
    global_vars = cfg("vars", None)
    if global_vars is not None and not isinstance(global_vars, dict):
        raise ValueError("appsvc:vars must be a mapping, got {!r}".format(global_vars))

    # `when_pillar` (instance or preset): an instance whose pillar path is missing
    # or empty is dropped here, as if it weren't in pillar - no states, no unit-name
    # or scrape participation, and nothing it deployed earlier is removed. Old-shape
    # checks above still cover it.
    # Every instance, before gating and filtering: the key is {name} in paths
    # (install_dir, logrotate, vhost/pool names) and the preset key is {type}.
    for instance_name, instance in instances.items():
        check_map_key("appsvc:instances", instance_name)
    # Override keys too: they are looked up by the instance's `preset` string,
    # so an unquoted `123:` (a YAML number) would silently never apply.
    for preset_name in cfg("presets", {}) or {}:
        check_map_key("appsvc:presets", preset_name)
    for instance_name, instance in instances.items():
        if (instance or {}).get("preset") is not None:
            check_map_key("appsvc:instances:{}: preset".format(instance_name), instance["preset"])

    gated = {}
    for instance_name, instance in instances.items():
        instance = instance or {}
        preset = load_preset(instance["preset"]) if instance.get("preset") else {}
        # The instance's own key wins, an explicit null included (turns a preset's
        # gate off); no settings merge needed for one key.
        gate = instance["when_pillar"] if "when_pillar" in instance else preset.get("when_pillar")
        try:
            missing = pillar_gate(gate, pillar_lookup)
        except ValueError as exc:
            raise ValueError("appsvc:instances:{}: {}".format(instance_name, exc)) from None
        if missing is None:
            gated[instance_name] = instance
        else:
            log.debug("appsvc: skipping instance %s: when_pillar %s is missing or empty",
                      instance_name, missing)
    instances = gated

    # Optional `appsvc:filter` (operator-typed, usually on the CLI) scopes this apply
    # to a subset - e.g. pillar='{appsvc: {filter: "name: vm* *gra*; block: cron"}}'.
    # name/preset gate the expensive `latest` resolution (pass 1) and dispatch
    # (pass 2); `block` limits which blocks dispatch emits for the selected
    # instances. Formatting itself runs for every instance so cross-instance scrape
    # gathering and unit-name checks stay correct.
    filter_spec = parse_filter(cfg("filter", ""))
    selected = select_instances(instances, filter_spec)
    blocks = selected_blocks(filter_spec)
    if not selected and instances:
        log.warning("appsvc:filter %r matched no instances; nothing to apply",
                    cfg("filter", ""))

    release_context = {
        "osarch": normalize_osarch(grains.get("osarch") or ""),
        "cache_dir": DEFAULTS.get("cache_dir"),
        "resolve_cache_ttl": DEFAULTS.get("resolve_cache_ttl", 0),
        "github_token": cfg("github_token", None),
    }

    # Pass 1: merge + two-phase expand every instance into a fully formatted dict.
    expanded = {}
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
            settings, base_scope = expand_release_phase(
                settings, identity, release_context if instance_name in selected else None)
        except ValueError as exc:
            raise ValueError("appsvc:instances:{}: {}".format(instance_name, exc)) from None

        # Phase 2: a second pass for keys only resolvable once phase 1 has
        # produced install_dir/exec/user - avoids fragile nested-placeholder
        # syntax like "{svc[exec]}" in pillar/presets.
        svc = settings.get("svc") or {}
        user = settings.get("user") or {}
        user_name = user.get("name", "root")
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
                           user_name=user.get("name", "root"),
                           user_group=user.get("group", user.get("name", "root")),
                           home=user_home(user),
                           # Guarded on svc.source so a no-svc (or not-yet-resolved,
                           # e.g. grafana's intentionally-empty source pre-resolve)
                           # instance gets "" instead of fetch_target's ValueError.
                           # {svc_target} is what makes a plaintext-script instance
                           # near zero-config: ExecStart: "{venv_dir}/bin/python {svc_target}".
                           svc_target=fetch_target(svc, settings.get("install_dir", INSTALL_DIR_PLACEHOLDER)) if svc.get("source") else "",
                           # Already resolved by phase 1 (venv.dir's default
                           # "{install_dir}/venv" self-resolves the same way
                           # install_dir/svc.source do - see WHITEPAPER.md §5).
                           venv_dir=(settings.get("venv") or {}).get("dir", ""))
        try:
            settings = expand(settings, extra_scope)
        except ValueError as exc:
            raise ValueError("appsvc:instances:{}: {}".format(instance_name, exc)) from None

        if no_install_dir:
            check_no_install_dir_used(settings, instance_name,
                                      systemd_plan(settings.get("systemd"), instance_name, settings.get("user")))
            settings["install_dir"] = None

        expanded[instance_name] = settings

    # Unit names are host-global: two instances must not manage the same unit.
    # Checked across ALL instances, not just the selected ones.
    unit_plans = {instance_name: systemd_plan(settings.get("systemd"), instance_name, settings.get("user"))
                  for instance_name, settings in expanded.items()}
    check_unit_names(unit_plans)
    # Cron identifiers share a user's crontab across instances: same rule.
    check_cron_identifiers(expanded)
    # A user in the group that guards another instance's 750 home/install_dir
    # (typically www-data) could read it.
    check_dir_isolation(expanded)
    check_svc_root_owned(expanded)
    web_plans = {}
    if selected and (blocks is None or blocks & {"nginx", "php_fpm", "logrotate"}):
        web_plans = {name: web_plan(settings, name, blocks) for name, settings in expanded.items()}
        check_web_ownership(web_plans, blocks)

    # Pass 2: gather cross-instance scrape jobs and dispatch the selected instances.
    for instance_name, settings in expanded.items():
        if instance_name not in selected:
            continue

        if "scrape_collect" in settings:
            jobs = collect_scrape_jobs(expanded, instance_name)
            append_at_path(settings, settings["scrape_collect"], jobs, unique_key="job_name")

        try:
            dispatch(plan, ["appsvc", instance_name], settings, blocks, web_plans.get(instance_name))
        except ValueError as exc:
            # A block's diagnostic names the entry (commands:<key>: ...); add the instance.
            raise ValueError("appsvc:instances:{}: {}".format(instance_name, exc)) from None

    return plan.states
