# vim: set ft=python:

from salt://appsvc/lib/core.py import _check_unknown_keys, check_map_key

# Pure selection logic for the commands block (`commands`, `onchanges`).


COMMAND_KEYS = ("cmd", "phase", "when_set", "onchanges", "cwd", "runas", "unless", "onlyif",
                "stdin", "env", "output_loglevel")
PHASES = ("pre", "post")


def check_command(name, item):
    """Raise ValueError unless `commands:<name>` is a well-formed entry. A
    malformed one must never just vanish from the apply: a typo in `phase`
    matched neither pass, and one in `unless` dropped the guard."""
    check_map_key("commands", name)   # part of the state ID
    if not isinstance(item, dict):
        raise ValueError("commands:{}: must be a mapping with `cmd`, got {!r}".format(name, item))
    _check_unknown_keys("commands", name, item, COMMAND_KEYS)
    cmd = item.get("cmd")
    if not isinstance(cmd, str) or not cmd.strip():
        raise ValueError("commands:{}: `cmd` must be a non-empty string, got {!r}".format(name, cmd))
    if item.get("phase", "post") not in PHASES:
        raise ValueError("commands:{}: `phase` must be pre or post, got {!r}".format(name, item["phase"]))


def select_commands(commands, phase, settings):
    """Pick command entries for `phase`, preserving declaration order.

    Every entry is validated first (check_command), whatever its phase or
    gate. Skips entries for another phase (default: post) and entries gated
    by `when_set` when the named var (`vars.<name>`) is absent/falsy.
    """
    if commands is None:
        return []
    if not isinstance(commands, dict):
        raise ValueError("commands must be a keyed map, got {!r}".format(commands))
    for name, item in commands.items():
        check_command(name, item)
    selected = []
    for name, item in commands.items():
        if item.get("phase", "post") != phase:
            continue
        when = item.get("when_set")
        if when is not None and not (settings.get("vars") or {}).get(when):
            continue
        selected.append((name, item))
    return selected


ONCHANGES_BLOCKS = ("sources",)


def parse_onchanges(spec):
    """Validate a command's `onchanges` list and return [(block, key_or_None)].
    Entries are "<block>" (any entry of that block changed) or "<block>:<key>".
    Only `sources` is a valid block in this step. Raises ValueError on a
    non-list, an empty list (the gate could never fire), a non-string entry,
    an unknown block, or an empty key."""
    if not isinstance(spec, list):
        raise ValueError("commands onchanges must be a list like [sources:backend], "
                         "got {!r}".format(spec))
    if not spec:
        raise ValueError("commands onchanges is empty - the command would never run")
    parsed = []
    for entry in spec:
        if not isinstance(entry, str):
            raise ValueError("commands onchanges entry {!r} must be a string".format(entry))
        block, sep, key = entry.partition(":")
        if block not in ONCHANGES_BLOCKS:
            raise ValueError("commands onchanges {!r}: unknown block {!r}, valid: {}".format(
                entry, block, ", ".join(ONCHANGES_BLOCKS)))
        if sep and not key:
            raise ValueError("commands onchanges {!r}: empty key after ':'".format(entry))
        parsed.append((block, key if sep else None))
    return parsed


def resolve_onchanges(cmd_name, spec, refs, skipped=()):
    """Resolve a command's `onchanges` spec against `refs` ({block: {key: ref}})
    to a flat, de-duplicated list of refs. Raises ValueError for an unknown
    key or when nothing resolves (the command could never run).

    `skipped` names blocks a filtered apply leaves out (appsvc:filter block:).
    Entries on a skipped block are dropped: its states are not in this run, so
    they cannot change. When every entry is dropped, returns None - the caller
    skips the command, exactly as Salt would with no change to react to."""
    refs = refs or {}
    resolved = []
    parsed = parse_onchanges(spec)
    parsed = [(block, key) for block, key in parsed if block not in skipped]
    if not parsed:
        return None
    for block, key in parsed:
        available = refs.get(block) or {}
        if key is None:
            picked = list(available.values())
        elif key in available:
            picked = [available[key]]
        else:
            raise ValueError("commands:{}: onchanges {}:{} - no such {} entry (declared: {})".format(
                cmd_name, block, key, block, ", ".join(sorted(available)) or "none"))
        resolved.extend(picked)
    resolved = list(dict.fromkeys(resolved))
    if not resolved:
        raise ValueError("commands:{}: onchanges {!r} resolved to nothing (no {} declared) - "
                         "the command could never run".format(cmd_name, spec, "/".join(ONCHANGES_BLOCKS)))
    return resolved


def run_commands(plan, prefix, settings, phase, require=None, refs=None, skipped=()):
    """Add cmd.run states for `settings["commands"]` entries in `phase`.

    Commands do not feed the changed/watch restart contract. Use `unless` or
    `onlyif` on entries that must be idempotent. `require` is threaded in by
    dispatch so pre-commands wait for fetch/config, and post-commands wait for
    the units' _reconcile states, or, without a kept unit, for everything
    prepared and changed (pre commands included).

    An entry with `onchanges: [sources:<key>, ...]` (or `[sources]` for any)
    only runs when one of those states reported changes. `refs` is
    {"sources": {key: ref}} from dispatch; an unknown key, or a list that
    resolves to nothing, raises. `onchanges` composes with `phase`, which still
    decides when in the run the command sits. In a filtered apply, `skipped`
    names the blocks left out: an `onchanges` that only watches skipped blocks
    cannot fire, so the command is not emitted at all.

    Commands run as the instance user (`user.name`), like the `sources`
    checkouts; `runas: root` (or any other account) overrides it. A root
    instance user adds no `runas` at all.
    """
    user_name = (settings.get("user") or {}).get("name", "root")
    emitted = []
    sid = "_".join(prefix + ["cmd"])
    for name, item in select_commands(settings.get("commands"), phase, settings):
        cmd_id = "{}_{}".format(sid, name)
        kwargs = dict(name=item["cmd"], shell="/bin/bash")
        if require:
            kwargs["require"] = list(require)
        if "onchanges" in item:
            onchanges = resolve_onchanges(name, item["onchanges"], refs, skipped)
            if onchanges is None:
                continue
            kwargs["onchanges"] = onchanges
        for key in ("cwd", "runas", "unless", "onlyif", "stdin", "env"):
            if key in item:
                kwargs[key] = item[key]
        runas = kwargs.setdefault("runas", user_name)
        if not isinstance(runas, str) or not runas:
            raise ValueError("commands:{}: `runas` must be a user name, got {!r}".format(name, runas))
        if runas == "root":
            del kwargs["runas"]             # Salt already runs as root
        if "stdin" in item:
            kwargs["output_loglevel"] = item.get("output_loglevel", "quiet")
        elif "output_loglevel" in item:
            kwargs["output_loglevel"] = item["output_loglevel"]
        emitted.append(plan.add("cmd.run", cmd_id, **kwargs))
    return emitted
