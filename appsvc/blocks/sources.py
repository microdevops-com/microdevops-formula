# vim: set ft=python:

from salt://appsvc/lib/core.py import _check_unknown_keys, check_map_key, flag


# Git checkouts (the `sources` block). Derivation of git.latest / git.cloned
# kwargs; the block only emits the state.

SOURCE_COMMON_KEYS = ("git", "target", "once", "branch", "identity")
SOURCE_BOOL_KEYS = ("submodules", "force_reset", "force_checkout", "force_clone", "force_fetch")
SOURCE_LATEST_ONLY_KEYS = ("rev", "depth", "submodules", "force_reset",
                           "force_checkout", "force_clone", "force_fetch")
SOURCE_KEYS = SOURCE_COMMON_KEYS + SOURCE_LATEST_ONLY_KEYS


def git_source_state(key, source, user_name):
    """Derive `(function_name, kwargs)` for one `sources` entry: function_name is
    "latest" or "cloned" (`once: true`), kwargs are ready for Git.<function_name>.

    `force_reset` is deliberately NOT defaulted (setting it true silently
    discards local changes on the server): unset, git.latest
    fails loud on a dirty tree. Raises ValueError (naming the key) on a bad
    map key, missing/empty `git`, missing or non-absolute `target`, unknown
    keys, or `once: true` combined with a git.latest-only key."""
    check_map_key("sources", key)
    if not isinstance(source, dict):
        raise ValueError("sources:{}: must be a mapping, got {!r}".format(key, source))
    _check_unknown_keys("sources", key, source, SOURCE_KEYS)

    if not source.get("git"):
        raise ValueError("sources:{}: `git` (repository URL) is required".format(key))
    target = source.get("target")
    if not target or not isinstance(target, str) or not target.startswith("/"):
        raise ValueError("sources:{}: `target` must be an absolute path after expansion "
                         "(use {{home}}, not ~), got {!r}".format(key, target))

    once = flag(source, "once", False, "sources:{}".format(key))
    if once:
        clash = [k for k in SOURCE_LATEST_ONLY_KEYS if k in source]
        if clash:
            raise ValueError("sources:{}: `once: true` uses git.cloned, which does not "
                             "support {} (git.latest-only)".format(key, ", ".join(clash)))

    kwargs = {"name": source["git"], "target": target}
    if user_name and user_name != "root":
        kwargs["user"] = user_name
    for opt in ("branch", "identity") + SOURCE_LATEST_ONLY_KEYS:
        if opt in source:
            if opt in SOURCE_BOOL_KEYS:
                flag(source, opt, False, "sources:{}".format(key))
            kwargs[opt] = source[opt]
    return ("cloned" if once else "latest"), kwargs


def sources(plan, prefix, settings, require=()):
    """Clone/update the git checkouts declared in `settings["sources"]` (a keyed
    map; see pillar.example). `once: true` -> git.cloned (clone if
    missing, never update); otherwise git.latest.

    Returns {key: ("git", <state id>)} - a dict, not a list, because commands'
    `onchanges: [sources:<key>]` needs per-key refs. dispatch also folds the
    values into the `changed` list so a daemon deployed from git restarts when
    its code changes. Returns {} when there are no sources.

    `require`: the account and its SSH identity (user_and_ssh), so a
    checkout never runs as a half-set-up user or with a stale key."""
    entries = settings.get("sources")
    if entries is None:
        return {}
    if not isinstance(entries, dict):
        raise ValueError("sources must be a keyed map, got {!r}".format(entries))
    sid = "_".join(prefix + ["source"])
    user_name = (settings.get("user") or {}).get("name", "root")

    refs = {}
    for key, source in entries.items():
        fn, kwargs = git_source_state(key, source, user_name)
        if require:
            kwargs["require"] = list(require)
        state_id = sid + "_" + key
        if fn == "latest":
            refs[key] = plan.add("git.latest", state_id, **kwargs)
        else:
            refs[key] = plan.add("git.cloned", state_id, **kwargs)
    return refs
