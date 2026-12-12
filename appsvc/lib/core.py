"""appsvc lib/core.py

Shared helpers: placeholder expansion (expand/deep_format), the deep merge,
cross-instance scrape collection, the apply filter, user home,
keyed-map key validation, source containment (`sources` targets), and svc.args
merging/joining.

Pure Python, no Salt imports: formula modules import it with
`from salt://appsvc/lib/core.py import ...` (one line per import - that is all
the pyobjects renderer parses), and tests load it through tests/conftest.py.
"""

import copy
import fnmatch
import posixpath
import re


# ── substitute ───────────────────────────────────────────────────────────────
# Recursive {placeholder} expansion for nested dict/list/str structures.


_PLACEHOLDER = re.compile(r"(?<![${])\{([A-Za-z_][A-Za-z0-9_-]*)\}(?!})")


def _format(value, scope):
    if isinstance(value, str):
        return _PLACEHOLDER.sub(lambda match: str(scope.get(match[1], match[0])), value)
    if isinstance(value, dict):
        return {key: _format(item, scope) for key, item in value.items()}
    if isinstance(value, list):
        return [_format(item, scope) for item in value]
    return value


def first_placeholder(value):
    """The first `{name}` placeholder left in a string (e.g. "{home}"), else None.
    Non-strings have none."""
    match = _PLACEHOLDER.search(value) if isinstance(value, str) else None
    return match[0] if match else None


def deep_format(value, scope):
    """Render every {placeholder} string found anywhere inside `value`
    (recursing into dicts and lists) using `scope`. Returns a new structure;
    `value` is left untouched. Unknown placeholders are left as-is."""
    return _format(value, scope)


# ── pillar references ─────────────────────────────────────────────────────────
# {pillar:a:b:c} reads the pillar value at a:b:c (e.g. a password another
# formula's pillar already holds). Resolved FIRST, on the merged settings, so
# every later pass (release lookup, both phases, per-unit/vhost formatting) sees
# the plain value; a value holding a {identifier} token is refused, since those
# later passes would expand it.
PILLAR_REF = re.compile(r"(?<![${])\{pillar:([^{}\s]+)\}(?!})")
# The lookup gets this as its default and hands it back for a missing path.
# Never import it into another salt:// file to compare against: pyobjects runs
# each import of this file afresh, so every importer gets its own object().
PILLAR_MISSING = object()


def _pillar_value(path, lookup, where, allow_bool=False):
    value = lookup(path, PILLAR_MISSING)
    ref = "{pillar:" + path + "}"
    if value is PILLAR_MISSING:
        raise ValueError("{}: {} is not in pillar (to skip the instance without it: "
                         "when_pillar: {})".format(where, ref, path))
    if (isinstance(value, bool) and not allow_bool) or not isinstance(value, (str, int, float, bool)):
        expected = "a string, a number or a boolean" if allow_bool else "a string or a number"
        raise ValueError("{}: {} must be {}, got {!r}".format(
            where, ref, expected, type(value).__name__))
    placeholder = first_placeholder(value)
    if placeholder:
        raise ValueError("{}: {} holds {}, which appsvc would expand as a placeholder".format(
            where, ref, placeholder))
    return value


def resolve_pillar_refs(value, lookup, path=""):
    """Replace every {pillar:<path>} in strings anywhere inside `value`.
    `lookup(path, missing)` returns the pillar value or `missing`. A string that is
    exactly one reference takes the value's own type (a port stays an int, and
    outside `vars` a boolean stays a bool). Raises ValueError naming the
    settings path and the reference."""
    if isinstance(value, str):
        where = path or "value"
        whole = PILLAR_REF.fullmatch(value)
        if whole:
            in_vars = path == VARS_KEY or path.startswith(VARS_KEY + ".")
            return _pillar_value(whole[1], lookup, where, allow_bool=not in_vars)
        return PILLAR_REF.sub(lambda match: str(_pillar_value(match[1], lookup, where)), value)
    if isinstance(value, dict):
        return {key: resolve_pillar_refs(item, lookup, "{}.{}".format(path, key) if path else str(key))
                for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_pillar_refs(item, lookup, "{}.{}".format(path, index) if path else str(index))
                for index, item in enumerate(value)]
    return value


def pillar_gate(when, lookup):
    """`when_pillar` (a pillar path or a list of them) -> the first path that is
    missing or empty/false (the instance is skipped), else None (it applies)."""
    if when is None:
        return None
    paths = [when] if isinstance(when, str) else when
    if not isinstance(paths, list) or not paths or \
            not all(isinstance(item, str) and item for item in paths):
        raise ValueError("when_pillar must be a pillar path or a list of them, got {!r}".format(when))
    for item in paths:
        value = lookup(item, PILLAR_MISSING)
        if value is PILLAR_MISSING or not value:
            return item
    return None


def minion_gate(value, minion_id):
    """`only_on_minion` (a minion id or a list of them) -> True when the
    instance applies on `minion_id`, False when it is dropped here. None
    applies everywhere. Exact, case-sensitive comparison, no globs."""
    if value is None:
        return True
    ids = [value] if isinstance(value, str) else value
    if not isinstance(ids, list) or not ids or not all(isinstance(item, str) and item for item in ids):
        raise ValueError("only_on_minion must be a minion id or a list of them, got {!r}".format(value))
    return minion_id in ids


VARS_KEY = "vars"
# Top-level settings keys that join the scope on their own: install_dir (a
# path built from {name}/{type}, used everywhere in phase 1). Every other
# operator value goes through `vars`.
EXPAND_FOLD = ("install_dir",)
_VAR_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")   # fullmatch; same grammar as _PLACEHOLDER


def _order_placeholders(scope):
    """Check for cycles before substitution and return definitions in dependency order."""
    def references(name):
        value = scope[name]
        if isinstance(value, str):
            for match in _PLACEHOLDER.finditer(value):
                if match[1] in scope:
                    yield match[1]

    ordered = {}
    for root in scope:
        if root in ordered:
            continue
        stack = [(root, references(root))]
        visiting = {root: 0}
        while stack:
            name, refs = stack[-1]
            ref = next(refs, None)
            if ref is None:
                ordered[name] = scope[name]
                stack.pop()
                del visiting[name]
            elif ref in visiting:
                cycle = [key for key, _ in stack[visiting[ref]:]] + [ref]
                raise ValueError("placeholder cycle: " + " -> ".join(cycle))
            elif ref not in ordered:
                visiting[ref] = len(stack)
                stack.append((ref, references(ref)))
    return ordered


def expansion_scope(mapping, scope=None, fold=EXPAND_FOLD):
    """Resolve the available placeholders, including folded settings and operator vars."""
    current = dict(scope or {})
    current.update({key: mapping[key] for key in fold if key in mapping})
    current.update(mapping.get(VARS_KEY) or {})
    for name, value in _order_placeholders(current).items():
        current[name] = _format(value, current)
    return current


def expand(mapping, scope=None, fold=EXPAND_FOLD):
    """Expand settings, leaving unknown placeholders literal for later phases."""
    return _format(dict(mapping), expansion_scope(mapping, scope, fold))


def check_vars(variables, reserved):
    """Validate the merged `vars` (appsvc:vars, then the preset's, then the
    instance's - the later layer silently wins). Names must be placeholder
    identifiers and must not be one of the formula's `reserved` placeholders:
    `{install_dir}` & co. have one meaning, the instance's own value. Values
    must be scalars (strings or numbers): a var is pasted into a string.
    Raises ValueError naming the var."""
    if variables is None:
        return
    if not isinstance(variables, dict):
        raise ValueError("vars must be a mapping, got {!r}".format(variables))
    for name, value in variables.items():
        if not isinstance(name, str) or not _VAR_NAME_RE.fullmatch(name):
            raise ValueError("vars.{}: invalid name - letters, digits, _ and -, not starting "
                             "with a digit".format(name))
        if name in reserved:
            raise ValueError("vars.{0}: {{{0}}} is a reserved placeholder - set the setting "
                             "itself (e.g. top-level {0}:), not a var".format(name))
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError("vars.{}: must be a string or a number, got {!r} (quote "
                             "true/false/yes/no)".format(name, value))


# Settings keys that are valid in the merged settings but have no effect when
# written on a raw pillar layer: the value would be silently discarded.
_NAME_IGNORED = "the instance key is the name - rename the instance key instead"
_TTL_IGNORED = ("not configurable per instance - the release-lookup cache is shared by "
                "every instance (formula default, defaults.yaml)")
INEFFECTIVE_KEYS = {
    "appsvc:instances": {"name": _NAME_IGNORED, "resolve_cache_ttl": _TTL_IGNORED},
    "appsvc:presets": {"name": _NAME_IGNORED, "resolve_cache_ttl": _TTL_IGNORED,
                       "preset": "presets don't chain - set `preset:` on the instance and "
                                 "copy what you need into this preset"},
}


def check_layer_keys(instances, presets):
    """Report ignored keys and pillar references in selectors on raw layers."""
    found = []
    for root, layers in (("appsvc:instances", instances), ("appsvc:presets", presets)):
        for name, conf in (layers or {}).items():
            if not isinstance(conf, dict):
                continue
            for key, why in INEFFECTIVE_KEYS[root].items():
                if key in conf:
                    found.append("  - {}:{}: {}: {}".format(root, name, key, why))
            for key in ("preset", "when_pillar"):
                if key in INEFFECTIVE_KEYS[root]:
                    continue
                value = conf.get(key)
                values = value if isinstance(value, list) else [value]
                if any(isinstance(item, str) and PILLAR_REF.search(item) for item in values):
                    found.append("  - {}:{}: {}: use a literal value without {{pillar:...}} references"
                                 .format(root, name, key))
            # Evaluated before expansion: a placeholder would never match a minion id.
            value = conf.get("only_on_minion")
            values = value if isinstance(value, list) else [value]
            for item in values:
                if isinstance(item, str) and PILLAR_REF.search(item):
                    found.append("  - {}:{}: only_on_minion: use a literal minion id without "
                                 "{{pillar:...}} references".format(root, name))
                    break
                placeholder = first_placeholder(item)
                if placeholder:
                    found.append("  - {}:{}: only_on_minion: {} is never expanded here, the gate is "
                                 "evaluated first: use a literal minion id".format(root, name, placeholder))
                    break
            if "stage" in conf:
                try:
                    check_stage(conf["stage"], "stage")
                except ValueError as exc:
                    found.append("  - {}:{}: {}".format(root, name, exc))
    if found:
        raise ValueError("appsvc: invalid settings in pillar layers:\n" + "\n".join(found))


# ── merge ─────────────────────────────────────────────────────────────────────
# Deep dict merge for the defaults -> preset -> instance layering.


def merge(*layers):
    """Deep-merge dicts left to right; later layers win. Nested dicts are
    merged recursively; any other value (including lists) is replaced
    wholesale by the later layer. Returns a new dict; inputs are untouched."""
    result = {}
    for layer in layers:
        if not layer:
            continue
        for key, value in layer.items():
            existing = result.get(key)
            if isinstance(existing, dict) and isinstance(value, dict):
                result[key] = merge(existing, value)
            else:
                result[key] = copy.deepcopy(value)
    return result


# ── scrape collection ─────────────────────────────────────────────────────────
# Cross-instance scrape-config sharing for vmagent. Producers declare literal
# jobs in `scrape`; consumers opt in with `scrape_collect`.


def collect_scrape_jobs(merged_instances, consumer_name):
    """Gather literal scrape jobs targeting `consumer_name`.

    Producers use `scrape: {vmagent: <scalar|globs>, config: [<job>, ...]}`.
    `vmagent` is required when `scrape` is present; matching nothing is a no-op.
    """
    jobs = []
    for name, settings in merged_instances.items():
        scrape = settings.get("scrape")
        if not scrape:
            continue
        targets = scrape.get("vmagent")
        if targets is None:
            raise ValueError("instance {!r}: 'scrape' requires 'vmagent'".format(name))
        if isinstance(targets, str):
            targets = [targets]
        if any(fnmatch.fnmatch(consumer_name, pat) for pat in targets):
            jobs.extend(scrape.get("config") or [])
    return jobs


def append_at_path(container, path, items, sep=":", unique_key=None):
    """Append `items` to the list at `path`, creating missing dict/list nodes."""
    node = container
    keys = path.split(sep)
    for key in keys[:-1]:
        node = node.setdefault(key, {})
    target = node.setdefault(keys[-1], [])
    target.extend(items)
    if unique_key is not None:
        seen = set()
        for entry in target:
            value = entry.get(unique_key)
            if value in seen:
                raise ValueError("duplicate {}={!r} at {!r}".format(unique_key, value, path))
            seen.add(value)
    return container


# ── filter ────────────────────────────────────────────────────────────────────
# Operator-typed `appsvc:filter` selector to scope `state.apply` to a subset of
# instances (stage/name/preset) and, within them, to a subset of blocks (block).
# Parsing/matching only - the loop in lib/build.py still merges ALL instances first
# (so scrape aggregation and unit-name checks stay correct), then dispatches
# just the selected instances and blocks.

STAGES = ("bootstrap", "infra", "monitoring", "app")
DEFAULT_STAGE = "app"
FILTER_KEYS = ("stage", "name", "preset", "block")

# Block names for `block:` - the pillar keys an operator edits, in dispatch
# order. `user` covers user + ssh; `svc` is the fetch; `shell_env` the env_sh.
BLOCKS = ("rabbitmq", "user", "install_dir", "dirs", "pyenv", "nvm", "tools", "shell_env", "sources",
          "config", "svc", "venv", "php_fpm", "commands", "systemd", "docker", "cron", "nginx",
          "logrotate")


def check_stage(value, where="stage"):
    """Validate an instance or preset `stage` setting. None means the default
    ('app'); otherwise must be one of STAGES (literal, no placeholders)."""
    if value is None:
        return DEFAULT_STAGE
    if isinstance(value, str):
        if PILLAR_REF.search(value):
            raise ValueError("{}: use a literal stage name without {{pillar:...}} references".format(where))
        placeholder = first_placeholder(value)
        if placeholder:
            raise ValueError("{}: {} is never expanded here - use a literal stage name ({})".format(
                where, placeholder, ", ".join(STAGES)))
        if value in STAGES:
            return value
    raise ValueError("{}: unknown stage {!r} (allowed: {})".format(where, value, ", ".join(STAGES)))


def parse_filter(spec):
    """Parse a `appsvc:filter` selector string into {key: [values]}.

    Format: "stage: monitoring; name: vm* *gra*; preset: exporter*; block: cron nginx" -
    semicolon-separated clauses, each "<key>: <value> <value> ...". name/preset
    take globs; stage and block take exact names from STAGES / BLOCKS. An unknown
    key, stage or block, or a clause with no values, raises (a typo fails loud
    instead of silently selecting nothing). Returns {} for an empty/whitespace
    spec (no filter)."""
    result = {}
    for clause in (spec or "").split(";"):
        clause = clause.strip()
        if not clause:
            continue
        if ":" not in clause:
            raise ValueError(
                "appsvc:filter clause {!r} is not '<key>: <glob>...'".format(clause))
        key, globs = clause.split(":", 1)
        key = key.strip()
        if key not in FILTER_KEYS:
            raise ValueError(
                "appsvc:filter key {!r} unknown; expected one of {}".format(
                    key, ", ".join(FILTER_KEYS)))
        patterns = globs.split()
        if not patterns:
            raise ValueError("appsvc:filter key {!r} has no globs".format(key))
        if key == "stage":
            unknown = [p for p in patterns if p not in STAGES]
            if unknown:
                raise ValueError("appsvc:filter stage {} unknown; expected some of {}".format(
                    ", ".join(unknown), ", ".join(STAGES)))
        if key == "block":
            unknown = [p for p in patterns if p not in BLOCKS]
            if unknown:
                raise ValueError("appsvc:filter block {} unknown; expected some of {}".format(
                    ", ".join(unknown), ", ".join(BLOCKS)))
        result.setdefault(key, []).extend(patterns)
    return result


def selected_blocks(filter_spec):
    """The set of block names a parsed filter selects, or None for all."""
    blocks = (filter_spec or {}).get("block")
    return set(blocks) if blocks else None


def select_instances(merged_instances, filter_spec, stages=None):
    """Return the set of instance names to dispatch for a parsed `filter_spec`.

    Boolean rule: `stage AND (name OR preset)`. Each omitted axis matches all.
    Multiple values within `stage:` are OR; `name` and `preset` take globs and
    union with each other (a preset-less instance can only be matched by name).
    `block` never narrows the instance set. When `stages` ({instance: stage}) is
    omitted, each entry's own `stage` (default 'app') is read."""
    stage_set = set((filter_spec or {}).get("stage", []))
    name_globs = (filter_spec or {}).get("name", [])
    preset_globs = (filter_spec or {}).get("preset", [])
    if not stage_set and not name_globs and not preset_globs:
        return set(merged_instances)
    selected = set()
    for name, settings in merged_instances.items():
        if stage_set:
            if stages is not None:
                stage = stages[name]
            else:
                stage = settings.get("stage")
                stage = DEFAULT_STAGE if stage is None else stage
            if stage not in stage_set:
                continue
        if not name_globs and not preset_globs:
            selected.add(name)
            continue
        if any(fnmatch.fnmatch(name, g) for g in name_globs):
            selected.add(name)
            continue
        preset = settings.get("preset")
        if preset is not None and any(fnmatch.fnmatch(preset, g) for g in preset_globs):
            selected.add(name)
    return selected


# ── home ──────────────────────────────────────────────────────────────────────
# The {home} placeholder: apps live in the service user's home directory.


def user_owner(user):
    """(user_name, user_group) from an instance's `user` mapping. Missing or
    null values fall back to 'root' for name and to name for group."""
    if user is None:
        return "root", "root"
    if not isinstance(user, dict):
        raise ValueError("user: must be a mapping, got {!r}".format(user))
    name = user.get("name")
    if name is None:
        name = "root"
    elif not isinstance(name, str) or not name:
        raise ValueError("user.name: must be a non-empty string, got {!r}".format(name))
    group = user.get("group")
    if group is None:
        group = name
    elif not isinstance(group, str) or not group:
        raise ValueError("user.group: must be a non-empty string, got {!r}".format(group))
    return name, group


def user_home(user):
    """Home directory of the instance user: `user.home` if set, else /root for
    root (or an empty `user`), else /home/<name>."""
    name, _ = user_owner(user)
    if user and user.get("home"):
        return user["home"]
    return "/root" if name == "root" else "/home/{}".format(name)


# ── home / install_dir ownership and mode ─────────────────────────────────────
# `install_dir` and `user.home` take a path string or {name, group, mode} (plus
# `user` for install_dir), like the string-or-dict shorthand of dirs/sources.
# The typical use is per-site isolation: 750 <user>:www-data on the site's top
# directory lets nginx (www-data) traverse it and keeps every other site user
# out. Normalised by split_dir_perms right after merge - before expand, which
# folds install_dir into the placeholder scope (a dict install_dir would
# render {install_dir} as its repr).

INSTALL_DIR_KEYS = ("name", "user", "group", "mode")
HOME_KEYS = ("name", "user", "group", "mode")
_MODE_RE = re.compile(r"0?[0-7]{3}")
_DIR_MODE_RE = re.compile(r"[0-7]?[0-7]{3}")


def check_mode(where, mode, example="750", allow_special=False):
    """Validate an octal mode string like '750' or '0644' (rejects unquoted
    YAML ints such as 0750 -> 488 and non-octal strings). When `allow_special`
    is true (directories), the leading digit may carry setuid/setgid/sticky
    bits (e.g. '2750', '1777')."""
    pattern = _DIR_MODE_RE if allow_special else _MODE_RE
    if not isinstance(mode, str) or not pattern.fullmatch(mode):
        raise ValueError("{} must be a quoted octal string like \"{}\", got {!r} "
                         "(unquoted 0{} is the int {} in YAML)".format(
                             where, example, mode, example.lstrip("0") or "0", int(example, 8)))
    return mode


def _dir_spec(value, what, allowed, name_required=True):
    """(path, {perm: value}) from a string-or-dict directory setting. Without
    `name_required`, a mapping may omit `name` (path None = the default)."""
    if value is None or isinstance(value, str):
        return value, {}
    if not isinstance(value, dict):
        raise ValueError("{} must be a path string or a mapping with `name`, got {!r}".format(what, value))
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        raise ValueError("{}: unknown key(s) {} (allowed: {})".format(
            what, ", ".join(unknown), ", ".join(allowed)))
    if not value.get("name") and name_required:
        raise ValueError("{}: a mapping needs `name` (the path)".format(what))
    mode = value.get("mode")
    if mode is not None:
        check_mode(what + ".mode", mode, allow_special=True)
    perms = {key: value[key] for key in allowed if key != "name" and value.get(key) is not None}
    return value.get("name"), perms


def lift_dir_specs(layer):
    """One merge layer (defaults/preset/instance) with a string install_dir /
    user.home turned into {name: <string>}, so layers merge key by key: a
    preset's {group, mode} survives an instance's plain path, and an instance's
    {mode} keeps the default path. Returns a new dict (or the falsy layer)."""
    if not layer:
        return layer
    layer = dict(layer)
    if isinstance(layer.get("install_dir"), str):
        layer["install_dir"] = {"name": layer["install_dir"]}
    user = layer.get("user")
    if isinstance(user, dict) and isinstance(user.get("home"), str):
        layer["user"] = dict(user, home={"name": user["home"]})
    return layer


def split_dir_perms(settings):
    """Flatten `install_dir` / `user.home` back to path strings and keep their
    ownership/mode under `_dir_perms` (read by dir_perms). Returns a new dict.
    Raises on a bad shape, or on home permissions for an unmanaged user (that
    home is someone else's to manage)."""
    settings = dict(settings)
    install, install_perms = _dir_spec(settings.get("install_dir"), "install_dir", INSTALL_DIR_KEYS)
    if install is not None:
        settings["install_dir"] = install
    user = settings.get("user")
    if user is None:
        user = {}
    elif not isinstance(user, dict):
        raise ValueError("user: must be a mapping, got {!r}".format(user))
    else:
        user = dict(user)
    home, home_perms = _dir_spec(user.get("home"), "user.home", HOME_KEYS, name_required=False)
    if "home" in user:
        # {group, mode} without name: the default home (/home/<user>).
        if home:
            user["home"] = home
        else:
            user.pop("home")
        settings["user"] = user
    if home_perms and not flag(user, "manage", False, "user"):
        raise ValueError("user.home: group/mode need user.manage: true - appsvc only manages "
                         "the home of a user it manages")
    settings["_dir_perms"] = {"install_dir": install_perms, "home": home_perms}
    return settings


def dir_perms(settings):
    """Effective {name, user, group[, mode]} of the instance's managed home
    ("home", only when user.manage and group/mode were given) and of
    "install_dir" (when set), from fully expanded settings. Owner defaults to
    the instance user/group; no mode = leave it unmanaged. When install_dir IS
    the managed home, both get the home's permissions (two states fighting over
    one directory would flap every run); an explicit install_dir value that
    contradicts the home's raises."""
    perms = settings.get("_dir_perms") or {}
    user = settings.get("user")
    name, group = user_owner(user)
    result = {}

    home_perms = perms.get("home") or {}
    if home_perms and flag(user or {}, "manage", False, "user"):
        result["home"] = dict({"name": user_home(user), "user": name, "group": group}, **home_perms)

    path = settings.get("install_dir")
    if path:
        explicit = perms.get("install_dir") or {}
        home = result.get("home")
        same_as_home = False
        if home:
            if home["name"].startswith("/") and path.startswith("/"):
                same_as_home = absolute_path(home["name"], "user.home") == absolute_path(path, "install_dir")
            else:
                same_as_home = home["name"].rstrip("/") == path.rstrip("/")
        if same_as_home:
            clash = sorted(key for key in explicit if explicit[key] != home.get(key))
            if clash:
                raise ValueError("install_dir is user.home ({}) but sets different {} - set "
                                 "them once, on user.home".format(path, "/".join(clash)))
            result["install_dir"] = dict(home)
        else:
            result["install_dir"] = dict({"name": path, "user": name, "group": group}, **explicit)
    return result


# ── install_dir is required ───────────────────────────────────────────────────
# No default: a forgotten install_dir used to land silently in
# /opt/services/{type}/{name}. Bundled presets set it; an instance without a
# preset sets a path, or `install_dir: null` when it has no directory of its own.

INSTALL_DIR_PLACEHOLDER = "{install_dir}"
_INSTALL_DIR_NAME = ("install_dir",)


def check_install_dir_set(settings, instance_name):
    """Raise when the merged settings (defaults -> preset -> instance) have no
    `install_dir` key at all - `install_dir: null` counts as set."""
    if "install_dir" not in settings:
        raise ValueError(
            "appsvc:instances:{}: install_dir is not set (no default since 0.2). Set the "
            "path, e.g. /var/www/{{name}}/app, or install_dir: null if the instance has no "
            "directory of its own [0.2, appsvc/CHANGELOG.md#0.2-install-dir]".format(instance_name))


def placeholder_paths(value, names, path=""):
    """Dotted paths of the strings inside `value` that still hold any of the
    placeholders `names` (bare names, e.g. ("install_dir",))."""
    if isinstance(value, str):
        return [path] if any(match[1] in names for match in _PLACEHOLDER.finditer(value)) else []
    if isinstance(value, dict):
        items = value.items()
    elif isinstance(value, (list, tuple)):
        items = enumerate(value)
    else:
        return []
    found = []
    for key, item in items:
        found += placeholder_paths(item, names, "{}.{}".format(path, key) if path else str(key))
    return found


def check_no_install_dir_used(settings, instance_name, units):
    """Reject references to a missing install_dir in expanded settings and planned
    systemd units. A managed venv requires install_dir. Var definitions may
    retain {install_dir} until an instance uses them in a setting."""
    found = []
    for unit in units:
        if not unit.get("delete"):
            found += ["systemd.units.{}.{}".format(unit["key"], p)
                      for p in placeholder_paths(unit.get("sections"), _INSTALL_DIR_NAME)]
    if flag(settings.get("venv") or {}, "manage", False, "venv"):
        found.append("venv.manage")    # writes its requirements file into install_dir
    for key, value in settings.items():
        if key not in (VARS_KEY, "systemd", "venv", "_dir_perms"):
            found += placeholder_paths(value, _INSTALL_DIR_NAME, key)
    if found:
        raise ValueError(
            "appsvc:instances:{}: install_dir is null but {} still use{} {{install_dir}} - "
            "set install_dir, or replace the placeholder".format(
                instance_name, ", ".join(found), "s" if len(found) == 1 else ""))


def check_dir_isolation(expanded):
    """A locked directory (mode with no `x` for others) relies on nobody but
    its owner and its instance's user being in its group (`750 root:svc` is
    meant for svc). Raise if any other managed user is in that group: as
    primary group (user.group, or user.gid when set) or in user.groups - with
    www-data that user could read every site locked this way. A numeric user.gid raises: it can't be matched to a group
    name without asking the target.

    Only memberships declared in pillar are seen. Not seen, so only verifiable
    on the target: the primary group an existing account keeps when user.gid
    is omitted, and memberships added by other states or by hand."""
    locks = {}
    for instance_name, settings in expanded.items():
        instance_user, _ = user_owner(settings.get("user"))
        for which, entry in dir_perms(settings).items():
            mode = entry.get("mode")
            if mode and mode[-1] in "0246":
                locks.setdefault(entry["group"], []).append(
                    (instance_name, which, entry["name"], {entry["user"], instance_user}))

    problems = []
    for instance_name, settings in sorted(expanded.items()):
        user = settings.get("user") or {}
        if not flag(user, "manage", False, "user"):
            continue
        name, group = user_owner(user)
        member_of = {group} | set(user.get("groups") or [])
        if "gid" in user:
            gid = user["gid"]
            if not isinstance(gid, str) or gid.isdigit():
                raise ValueError("appsvc: {}: user.gid {!r} must be a group name, not a number: "
                                 "directory isolation is checked by name".format(instance_name, gid))
            member_of.add(gid)
        for group in sorted(member_of & set(locks)):
            others = ["{} {} ({})".format(lock_instance, which, path)
                      for lock_instance, which, path, meant_for in locks[group]
                      if name not in meant_for]
            if others:
                problems.append("{}: user {} is in group {}, which guards {} - it could read "
                                "them; drop {} from user.group/user.gid/user.groups".format(
                                    instance_name, name, group, ", ".join(others), group))
    if problems:
        raise ValueError("appsvc: directory isolation broken:\n  " + "\n  ".join(problems))


def check_path_claims(expanded, docker_plans):
    """Every host path an appsvc state writes with its own desired content or
    ownership - `config` entries, `dirs` entries, docker environment files -
    has one owner. Two claims (in one instance or two, `/opt/b` and
    `/opt/b/` alike) would overwrite each other on every apply and restart
    whatever watches them; raise naming both. Checked across every instance,
    selected or not, like unit names. A malformed entry is left to its block,
    which fails with the detail."""
    owners = {}
    clashes = []

    def claim(path, owner):
        if not isinstance(path, str) or not path.startswith("/"):
            return
        path = absolute_path(path, owner)
        previous = owners.setdefault(path, owner)
        if previous != owner:
            clashes.append("{} ({} and {})".format(path, previous, owner))

    for instance_name, settings in sorted(expanded.items()):
        config = settings.get("config")
        for key, item in sorted(config.items()) if isinstance(config, dict) else ():
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                claim(deep_format(item["name"], {"confname": key}),
                      "{}:config.{}".format(instance_name, key))
        dirs = settings.get("dirs")
        for key, item in sorted(dirs.items()) if isinstance(dirs, dict) else ():
            claim(item.get("name") if isinstance(item, dict) else item,
                  "{}:dirs.{}".format(instance_name, key))
        for container in docker_plans.get(instance_name) or ():
            if container["environment_file"]:
                claim(container["environment_file"]["source"],
                      "{}:docker.containers.{}.environment_file".format(instance_name, container["key"]))
    if clashes:
        raise ValueError("appsvc: host paths declared more than once: " + "; ".join(clashes))


def check_svc_root_owned(expanded):
    """An instance with `svc` has program files that root installs and, via
    the guard states, relies on staying root-owned (ADR 0023): its install_dir
    must be owned by root, and must not lie in a managed home the service user
    owns - that user could rename or replace anything below it. Raise naming
    each offending instance and the fix. Instances without svc, or without an
    install_dir, are not checked."""
    problems = []
    for instance_name, settings in sorted(expanded.items()):
        if not settings.get("svc") or not settings.get("install_dir"):
            continue
        perms = dir_perms(settings)
        entry = perms["install_dir"]
        if entry["user"] != "root":
            problems.append("{}: install_dir {} is owned by {} but holds program files that root "
                            "installs".format(instance_name, entry["name"], entry["user"]))
            continue
        home = perms.get("home")
        if not home and flag(settings.get("user") or {}, "manage", False, "user"):
            user = settings["user"]
            user_name, _ = user_owner(user)
            home = {"name": user_home(user), "user": user_name}
        if home and home["user"] != "root":
            if path_inside(entry["name"], home["name"]):
                problems.append("{}: install_dir {} is inside the home {} owned by {}".format(
                    instance_name, entry["name"], home["name"], home["user"]))
    if problems:
        raise ValueError(
            "appsvc: root must not run or write into paths the service user controls "
            "(docs/decisions/0023-root-never-runs-user-controlled-files.md):\n  "
            + "\n  ".join(problems)
            + "\nFix: set install_dir: {name: ..., user: root, group: root}; set user.home: "
              "{user: root, group: root, mode: \"755\"} when install_dir lies in the managed home; "
              "move what the service writes to svc.data_dirs / dirs")


# ── keyed-map keys ────────────────────────────────────────────────────────────
# Instance, preset and map keys (and explicit vhost/pool names) become part of
# Salt state IDs, crontab identifiers and file paths ({name}, {type},
# {confname}, ~/.ssh/<key>, /etc/nginx/htpasswd/<name>), so each must be one
# safe path component: no "/", and not "." or "..".

_KEY_RE = re.compile(r"[A-Za-z0-9_.-]+")


def is_safe_key(key):
    """True for a non-empty [A-Za-z0-9_.-]+ string other than "." and ".."."""
    return isinstance(key, str) and bool(_KEY_RE.fullmatch(key)) and key not in (".", "..")


def check_map_key(what, key):
    """Raise ValueError unless `key` is_safe_key. A non-string key is YAML's
    reading of an unquoted 123 / 1.10 / true: say to quote it, since a
    string lookup would never find it."""
    if isinstance(key, (bool, int, float)):
        raise ValueError("{}: invalid key {!r}, a YAML {} - quote it (\"{}\") so it is a "
                         "name".format(what, key, type(key).__name__, key))
    if not is_safe_key(key):
        raise ValueError("{}: invalid key {!r} - keys become part of state IDs and file "
                         "paths: allowed characters are [A-Za-z0-9_.-], not \".\" or \"..\""
                         .format(what, key))
    return key


def block_settings(value, where, allowed):
    """A block's own settings mapping, validated: None -> {}, a non-mapping or
    a key not in `allowed` raises naming `where` (a typo such as `source_hahs`
    must fail, not silently drop a setting)."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("{}: must be a mapping, got {!r}".format(where, value))
    unknown = sorted(str(k) for k in value if k not in allowed)
    if unknown:
        raise ValueError("{}: unknown key(s) {} - allowed: {}".format(
            where, ", ".join(unknown), ", ".join(sorted(allowed))))
    return value


def _check_unknown_keys(what, key, item, allowed):
    unknown = sorted(str(k) for k in item if k not in allowed)
    if unknown:
        raise ValueError("{}:{}: unknown key(s) {} - allowed: {}".format(
            what, key, ", ".join(unknown), ", ".join(sorted(allowed))))


# ── svc.args ──────────────────────────────────────────────────────────────────
# Structured `svc.args`: merged by flag name across layers, joined into {args}.


def merge_settings(*layers):
    """Merge pillar layers, including directory shorthands and structured svc.args."""
    settings = merge(*(lift_dir_specs(layer) for layer in layers))
    svc = settings.get("svc")
    if not isinstance(svc, dict) or "args" not in svc:
        return settings

    args = None
    for layer in layers:
        if not layer or "svc" not in layer:
            continue
        item = layer["svc"]
        if not isinstance(item, dict):
            args = None
        elif "args" in item:
            incoming = item["args"]
            args = merge_args(args, incoming) if args and incoming else copy.deepcopy(incoming)
    svc["args"] = args
    return settings


def merge_args(*layers):
    """Merge structured `args` layers by flag name.

    Layers may be a `{flag: value}` mapping, an ordered list of single-key
    mappings and/or raw string tokens, or a top-level raw string. A top-level
    string and repeated flags fall back to returning the last non-empty layer
    unchanged because there is no reliable key-level merge for those shapes.
    """
    non_empty = [layer for layer in layers if layer]
    if any(isinstance(layer, str) for layer in non_empty):
        return copy.deepcopy(non_empty[-1]) if non_empty else []

    def entries_of(layer):
        if not layer:
            return []
        if isinstance(layer, dict):
            return [("key", key, value) for key, value in layer.items()]
        if not isinstance(layer, list):
            raise ValueError("svc.args must be a string, mapping or list, got {!r}".format(layer))
        entries = []
        for entry in layer:
            if isinstance(entry, str):
                entries.append(("raw", entry, None))
            elif isinstance(entry, dict):
                entries.extend(("key", key, value) for key, value in entry.items())
            else:
                raise ValueError("svc.args entry must be a string or mapping, got {!r}".format(entry))
        return entries

    layer_entries = [entries_of(layer) for layer in non_empty]

    for entries in layer_entries:
        keys = [key for kind, key, _ in entries if kind == "key"]
        if len(set(keys)) != len(keys):
            return copy.deepcopy(non_empty[-1]) if non_empty else []

    order = []
    values = {}
    for entries in layer_entries:
        for kind, key, value in entries:
            if kind == "raw":
                order.append(("raw", key))
                continue
            if key not in values:
                order.append(("key", key))
            values[key] = value
    return [{value: values[value]} if kind == "key" else value
            for kind, value in order]


def join_args(args, prefix="-"):
    """Turn `{flag: value}` (or an ordered list of single-key mappings/raw
    string tokens) into a command-line string.

    Top-level raw string args are returned unchanged. Mapping entries render as
    `{prefix}{flag}={value}`, or as a bare `{prefix}{flag}` when the value is
    null (YAML `- foobar:`); raw string entries render as-is. `prefix` defaults
    to the short flag form.
    """
    def flag(key, value):
        if value is None:
            return "{}{}".format(prefix, key)
        return "{}{}={}".format(prefix, key, value)

    if args is None:
        return ""
    if isinstance(args, str):
        return args
    if isinstance(args, dict):
        items = [flag(key, value) for key, value in args.items()]
    elif isinstance(args, list):
        items = []
        for entry in args:
            if isinstance(entry, str):
                items.append(entry)
            elif isinstance(entry, dict):
                items.extend(flag(key, value) for key, value in entry.items())
            else:
                raise ValueError("svc.args entry must be a string or mapping, got {!r}".format(entry))
    else:
        raise ValueError("svc.args must be a string, mapping or list, got {!r}".format(args))
    return " ".join(items)


# ── source containment ────────────────────────────────────────────────────────
# Which `sources` checkouts contain a path (config files, dirs).


def absolute_path(path, where):
    """`path` normalized (dot segments, repeated and trailing slashes), which
    must be absolute after expansion: a relative path in pillar has no obvious
    root, so build it from a placeholder ({install_dir}, {home}, ...) instead.
    Raises ValueError naming `where`."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("{}: must be an absolute path after expansion (build it from "
                         "{{install_dir}}, {{home}}, ...; not ~ or a relative path), got {!r}"
                         .format(where, path))
    # normpath keeps a leading "//" (POSIX leaves it implementation-defined).
    return posixpath.normpath("/" + path.lstrip("/"))


def path_inside(path, root):
    """True when absolute `path` equals `root` or lies under it with a `/`
    boundary (/a/b is not inside /a/bc). Both are normalized with
    absolute_path, so `..`, `.` and repeated slashes can't hide containment."""
    path = absolute_path(path, "path {!r}".format(path))
    root = absolute_path(root, "path {!r}".format(root))
    return path == root or path.startswith(root.rstrip("/") + "/")


def sources_containing(path, sources):
    """Sorted keys of the `sources` entries whose `target` contains `path`:
    equal to it, or under it with a `/` boundary (/a/b is not inside /a/bc).
    Both sides are normalized with absolute_path, so `..`, `.` and repeated
    slashes can't hide containment; a relative `path` or `target` raises.
    `sources` is the expanded settings["sources"] map (may be empty/None)."""
    if not sources:
        return []
    absolute_path(path, "path {!r}".format(path))
    found = []
    for key, source in sources.items():
        target = source.get("target") if isinstance(source, dict) else None
        target = absolute_path(target, "sources:{}: `target`".format(key))
        if path_inside(path, target):
            found.append(key)
    return sorted(found)


def flag(mapping, key, default, where):
    """mapping[key] when it is a bool, `default` when the key is absent.
    Anything else raises ValueError("<where>: `<key>` must be true or false
    (a boolean), got <repr>"). No coercion: a quoted "false" or a {var}
    placeholder (a string) would otherwise count as true."""
    if key not in mapping:
        return default
    value = mapping[key]
    if not isinstance(value, bool):
        raise ValueError("{}: `{}` must be true or false (a boolean), got {!r}".format(where, key, value))
    return value
