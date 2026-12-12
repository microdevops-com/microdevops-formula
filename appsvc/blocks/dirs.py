# vim: set ft=python:

import shlex

from salt://appsvc/lib/core.py import _check_unknown_keys, absolute_path, check_map_key, check_mode, dir_perms, flag, path_inside, sources_containing, user_owner


DIR_KEYS = ("name", "user", "group", "mode", "makedirs", "recurse")


def normalize_dirs(dirs, user_name, user_group):
    """Turn the `dirs` keyed map into an ordered list of `(key, kwargs)` for
    File.directory. A string value is shorthand for `{name: <string>}`.
    Defaults: user/group = the instance user/group, mode "755", makedirs true;
    `recurse: true` -> recurse=["user", "group"] (never mode). `mode` must be a
    string (an unquoted YAML 750 / 0750 is an int and would be silently wrong).
    Raises ValueError on bad keys, unknown keys, or a missing/relative name."""
    if not dirs:
        return []
    if not isinstance(dirs, dict):
        raise ValueError("dirs must be a keyed map, got {!r}".format(dirs))
    result = []
    for key, item in dirs.items():
        check_map_key("dirs", key)
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            raise ValueError("dirs:{}: must be a path string or a mapping, got {!r}".format(key, item))
        _check_unknown_keys("dirs", key, item, DIR_KEYS)
        name = item.get("name")
        if not isinstance(name, str) or not name.startswith("/"):
            raise ValueError("dirs:{}: `name` must be an absolute path after expansion "
                             "(use {{home}}, not ~), got {!r}".format(key, name))
        mode = check_mode("dirs:{}: `mode`".format(key), item.get("mode", "755"), example="750", allow_special=True)
        kwargs = {
            "name": name,
            "user": item.get("user", user_name),
            "group": item.get("group", user_group),
            "mode": mode,
            "makedirs": flag(item, "makedirs", True, "dirs:{}".format(key)),
        }
        if flag(item, "recurse", False, "dirs:{}".format(key)):
            kwargs["recurse"] = ["user", "group"]
        result.append((key, kwargs))
    return result


def check_dirs_outside_sources(dirs_normalized, sources):
    """Raise ValueError when a normalized `dirs` entry (the `(key, kwargs)` list
    from normalize_dirs) lies inside a `sources` target. dirs run before
    sources, so the directory would make the checkout's target non-empty and
    non-repo and every git.cloned/git.latest would refuse it."""
    for key, kwargs in dirs_normalized:
        inside = sources_containing(kwargs["name"], sources)
        if inside:
            raise ValueError(
                "dirs:{}: {!r} is inside the checkout of sources:{} - dirs run before "
                "sources, so it would make the clone target non-empty and block the "
                "clone. Use a `commands` entry with `onchanges: [sources:{}]` to create "
                "it after the checkout, or put the directory outside the checkout"
                .format(key, kwargs["name"], inside[0], inside[0]))

# Every directory appsvc creates for an instance, in three steps dispatch calls
# at different points of the run (they differ in source, ownership rule and
# timing):
#
#   install_dir  the `install_dir` setting       owner/mode enforced   first
#   dirs         the explicit `dirs` keyed map   owner/mode enforced   before sources
#   log_dirs     parents of php-fpm/nginx logs   created if missing    before php-fpm/nginx
#
# `user.home` is not here: user.present creates it with the account.


def install_dir(plan, prefix, settings, require=()):
    """file.directory settings["install_dir"], owned by the service user
    unless install_dir.{user,group} say otherwise; install_dir.mode if set
    (the directory itself, never recursive). No-op when install_dir is unset.
    Returns a preparation requisite for consumers of the directory."""

    entry = dir_perms(settings).get("install_dir")
    if not entry:
        return

    sid = "_".join(prefix)
    kwargs = dict(name=entry["name"], user=entry["user"], group=entry["group"], makedirs=True)
    if require:
        kwargs["require"] = list(require)     # the account it is owned by
    if entry.get("mode"):
        kwargs["mode"] = entry["mode"]
    return [plan.add("file.directory", sid + "_install_dir", **kwargs)]


def dirs(plan, prefix, settings, require=()):
    """Create the writable/working directories in `settings["dirs"]` (a keyed
    map; string shorthand = path). Does not replace `svc.data_dirs`. Raises if a
    dir lies inside a `sources` target. Returns {normalized path: ref}: the
    preparation requisites, and what log_dirs needs to find a declared one."""
    user_name, user_group = user_owner(settings.get("user"))
    sid = "_".join(prefix + ["dir"])

    entries = normalize_dirs(settings.get("dirs"), user_name, user_group)
    check_dirs_outside_sources(entries, settings.get("sources"))

    refs = {}
    for key, kwargs in entries:
        state_id = sid + "_" + key
        if require:
            kwargs = dict(kwargs, require=list(require))   # the account it is owned by
        refs[absolute_path(kwargs["name"], "dirs:" + key)] = plan.add("file.directory", state_id, **kwargs)
    return refs


def log_dirs(plan, prefix, settings, paths, source_refs=None, dir_refs=None,
             require=(), install_dir_refs=()):
    """The directory of each log in `paths` (lib/web.py:log_dirs), as
    {path: ref} for the pools and vhosts, which each require only their own.
    A path the `dirs` block declares in this run (`dir_refs`, from dirs())
    maps to that state, which enforces owner and mode. Any other one is
    created if missing, as the instance user, mode 755, parents included; an
    existing directory is never touched (`unless: test -d`), so a log in
    /var/log/nginx leaves the distro's directory alone. A created one waits
    for the account, install_dir (when inside it), the `dirs` entries above it
    and, inside a source checkout, for that source (`source_refs`: {key: ref}),
    so it can't block the clone."""
    user_name, user_group = user_owner(settings.get("user"))
    dir_refs = dir_refs or {}
    source_refs = source_refs or {}
    install = settings.get("install_dir")

    refs = {}
    for path in paths:
        if path in dir_refs:
            refs[path] = dir_refs[path]
            continue
        state_id = "_".join(prefix + ["log_dir", path])
        kwargs = dict(name=path, user=user_name, group=user_group, mode="755", makedirs=True,
                      unless="test -d " + shlex.quote(path))
        needs = list(require)
        if install_dir_refs and install and path_inside(path, install):
            needs += list(install_dir_refs)
        needs += [ref for parent, ref in dir_refs.items() if path_inside(path, parent)]
        needs += [source_refs[key] for key in sources_containing(path, settings.get("sources"))
                  if key in source_refs]
        needs = list(dict.fromkeys(needs))
        if needs:
            kwargs["require"] = needs
        refs[path] = plan.add("file.directory", state_id, **kwargs)
    return refs
