#!pyobjects
# vim: set ft=python:

import posixpath
import shlex

from salt://appsvc/lib/core.py import dir_perms
from salt://appsvc/lib/app.py import normalize_dirs, check_dirs_outside_sources

# Every directory appsvc creates for an instance, in three steps dispatch calls
# at different points of the run (they differ in source, ownership rule and
# timing):
#
#   install_dir  the `install_dir` setting       owner/mode enforced   first
#   dirs         the explicit `dirs` keyed map   owner/mode enforced   before sources
#   log_dirs     parents of php-fpm/nginx logs   created if missing    before php-fpm/nginx
#
# `user.home` is not here: user.present creates it with the account.


def install_dir(prefix, settings):
    """File.directory settings["install_dir"], owned by the service user
    unless install_dir.{user,group} say otherwise; install_dir.mode if set
    (the directory itself, never recursive). No-op when install_dir is unset.
    Returns a preparation requisite for consumers of the directory."""

    entry = dir_perms(settings).get("install_dir")
    if not entry:
        return

    sid = "_".join(prefix)
    kwargs = dict(name=entry["name"], user=entry["user"], group=entry["group"], makedirs=True)
    if entry.get("mode"):
        kwargs["mode"] = entry["mode"]
    File.directory(sid + "_install_dir", **kwargs)
    return [File(sid + "_install_dir")]


def _owner(settings):
    user = settings.get("user") or {}
    name = user.get("name", "root")
    return name, user.get("group", name)


def dirs(prefix, settings):
    """Create the writable/working directories in `settings["dirs"]` (a keyed
    map; string shorthand = path). Does not replace `svc.data_dirs`. Raises if a
    dir lies inside a `sources` target. Returns preparation requisites."""
    user_name, user_group = _owner(settings)
    sid = "_".join(prefix + ["dir"])

    entries = normalize_dirs(settings.get("dirs"), user_name, user_group)
    # dirs run before sources: one inside a checkout would block the clone.
    check_dirs_outside_sources(entries, settings.get("sources"))

    refs = []
    for key, kwargs in entries:
        state_id = sid + "_" + key
        File.directory(state_id, **kwargs)
        refs.append(File(state_id))
    return refs


def log_dirs(prefix, settings, paths, source_refs=None, explicit=True):
    """Create each directory in `paths` (lib/web.py:log_dirs) that is missing,
    as the instance user, mode 755, parents included. An existing directory is
    never touched (`unless: test -d`), so a log in /var/log/nginx leaves the
    distro's directory alone. With `explicit` (the dirs block runs too), a path
    the `dirs` map already declares is left to it. A directory inside a source
    checkout waits for that source (`source_refs`: {key: ref}), so it can't
    block the clone. Returns requisites for the pools and vhosts."""
    user_name, user_group = _owner(settings)
    skip = set()
    if explicit:
        skip = {posixpath.normpath(kwargs["name"])
                for _, kwargs in normalize_dirs(settings.get("dirs"), user_name, user_group)}
    targets = [(key, posixpath.normpath(source["target"]))
               for key, source in (settings.get("sources") or {}).items()
               if isinstance(source, dict) and source.get("target")]

    refs = []
    for path in paths:
        if path in skip:
            continue
        state_id = "_".join(prefix + ["log_dir", path])
        kwargs = dict(name=path, user=user_name, group=user_group, mode="755", makedirs=True,
                      unless="test -d " + shlex.quote(path))
        require = [(source_refs or {})[key] for key, target in targets
                   if key in (source_refs or {}) and (path == target or path.startswith(target + "/"))]
        if require:
            kwargs["require"] = require
        File.directory(state_id, **kwargs)
        refs.append(File(state_id))
    return refs
