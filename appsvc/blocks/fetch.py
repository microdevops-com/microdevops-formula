# vim: set ft=python:

import posixpath
import shlex

from salt://appsvc/lib/core.py import deep_format
from salt://appsvc/lib/release.py import fetch_target, source_basename


def archive_path(cache_dir, kind, instance, source):
    """Local cache path for a downloaded file:
    <cache_dir>/<kind>/<instance>/<basename>, the basename without
    ?query/#fragment (a signed URL's token never lands in the file name). The
    basename is also what Salt matches in a source_hash manifest. Per instance,
    so two instances whose different sources share a basename never write the
    same file; two on the same URL download it twice."""
    basename = source_basename(source)
    if basename in ("", ".", ".."):
        raise ValueError("svc.source needs a filename")
    return "{}/{}/{}/{}".format(cache_dir.rstrip("/"), kind, instance, basename)


def run_as_user(command, user):
    """`command` (bash) wrapped to run as `user`: runuser -u <user> -- bash -c
    <command>. Unwrapped for root or no user. runuser takes -u since
    util-linux 2.27 (Ubuntu 16.04)."""
    if not user or user == "root":
        return command
    return "runuser -u {} -- /bin/bash -c {}".format(shlex.quote(user), shlex.quote(command))


# Apply-time half of ADR 0023. The render rule sees the pillar, not the host: a
# directory created by hand or by another formula can still be the service
# user's. This state fails the apply when any existing component of the
# program files' directory chain is not root-owned or is group/world-writable
# (symlinks: owner only, their mode is always 777), checking both the path as
# written and the resolved one. It only stats; nothing from those paths runs.
# A cmd.run that is skipped (onlyif false) on a correct host, so it reports no
# change; it exists only to fail.
_CHAIN_BAD = (
    'bad() { local p=$1 s u m; case $p in /*) ;; *) return 0;; esac; '
    'while :; do '
    'if [ -L "$p" ]; then u=$(stat -c %u -- "$p") || return 0; [ "$u" = 0 ] || return 0; '
    'elif [ -e "$p" ]; then s=$(stat -c "%u %a" -- "$p") || return 0; u=${s% *}; m=${s#* }; '
    '[ "$u" = 0 ] || return 0; [ $((8#$m & 8#22)) -eq 0 ] || return 0; fi; '
    '[ "$p" = / ] && return 1; p=$(dirname -- "$p"); done; }; '
    'for d in "$@"; do bad "$d" && exit 0; bad "$(realpath -m -- "$d")" && exit 0; done; exit 1'
)


def chain_check_command(paths):
    """Shell command, exit 0 when some existing component from any of `paths`
    up to / is not owned by root or is group- or world-writable."""
    return "/bin/bash -c {} bash {}".format(shlex.quote(_CHAIN_BAD), " ".join(shlex.quote(p) for p in paths))


def chain_guard(plan, sid, paths, require=()):
    """The fail-only guard state for the directory chains of `paths`; returns
    its ref."""
    message = ("appsvc: {} is not in a root-owned chain: a component is not owned by root or is "
               "group/world-writable, so its owner could replace what root installs or runs "
               "(docs/decisions/0023-root-never-runs-user-controlled-files.md)".format(", ".join(paths)))
    kwargs = dict(name="echo {} >&2; exit 1".format(shlex.quote(message)), shell="/bin/bash",
                  onlyif=[chain_check_command(paths)])
    if require:
        kwargs["require"] = list(require)
    return plan.add("cmd.run", sid + "_root_chain", **kwargs)


def tar_extract_command(archive, install_dir, args="", unpack=""):
    """`tar` invocation extracting `archive` into `install_dir`."""
    parts = ["tar"]
    if args:
        parts.append(args)
    parts += ["--no-same-owner", "--directory", shlex.quote(install_dir), "--extract", "--file", shlex.quote(archive)]
    if unpack:
        parts.append(unpack)
    return " ".join(parts)


# `blocks/fetch.py` (formerly `fetch_archive.sls`) covers two fetch strategies:
# "archive" (download, cache, optionally tar-extract - the original shape, and
# still the right one for release tarballs) and "file" (a single script or
# binary compared as-is via File.managed - the shape a plaintext daemon like
# redis_check.py, or a bare binary, actually has). fetch_kind picks between
# them; fetch_target computes the "file" destination.

ARCHIVE_SUFFIXES = (".tar.gz", ".tgz", ".tar.bz2", ".tbz2",
                    ".tar.xz", ".txz", ".tar.zst", ".tar")

# Recognized-but-unsupported: appsvc extracts with `tar` only. Failing loud
# beats silently "downloading" a .zip and calling it an executable.
UNSUPPORTED_ARCHIVE_SUFFIXES = (".zip", ".7z", ".rar", ".gz", ".bz2", ".xz")


def fetch_kind(svc):
    """Return "archive" or "file".

    Precedence (explicit beats inferred):
      1. svc["kind"] if set - must be "archive" or "file", else ValueError.
      2. "tar" in svc            -> "archive"
      3. basename ends with an ARCHIVE_SUFFIXES entry -> "archive"
      4. basename ends with an UNSUPPORTED_ARCHIVE_SUFFIXES entry -> ValueError
         naming the suffix and pointing at svc.kind as the override.
      5. otherwise -> "file"

    3 is checked before 4 so ".tar.gz" (which also ends in ".gz") resolves to
    archive rather than tripping the unsupported-".gz" check.
    """
    kind = svc.get("kind")
    if kind is not None:
        if kind not in ("archive", "file"):
            raise ValueError("svc.kind must be 'archive' or 'file', got {!r}".format(kind))
        return kind

    if "tar" in svc:
        return "archive"

    basename = source_basename(svc.get("source", ""))
    if basename.endswith(ARCHIVE_SUFFIXES):
        return "archive"
    if basename.endswith(UNSUPPORTED_ARCHIVE_SUFFIXES):
        raise ValueError(
            "source {!r} looks like an archive appsvc can't extract (tar only); "
            "set svc.kind explicitly to override".format(basename))
    return "file"


ARCHIVE_ONLY_KEYS = ("tar", "move", "version_check", "version_stamp", "executable")


def fetch_source(plan, prefix, settings, require=()):
    """Fetch settings["svc"]["source"] per its detected kind (fetch_kind):
    "file" downloads/compares a single script or binary in place; "archive"
    downloads into a local cache and optionally tar-extracts and/or moves it
    into install_dir, stamps its version, and ensures it's executable.
    Returns (changed, prepared): `changed` are the refs that trigger a restart
    when they change (the dispatcher wires them into the systemd block);
    `prepared` are the svc.data_dirs states, which gate startup and pre
    commands but never restart anything (see _data_dirs).
    `require`: the instance's preparation states (home, install_dir), which
    the root-chain guard waits for, so a first apply that fixes ownership
    passes it."""

    svc = settings["svc"]
    install_dir = settings.get("install_dir")
    owner = settings.get("user") or {}
    sid = "_".join(prefix)

    kind = fetch_kind(svc)

    if kind == "file":
        bad = [key for key in ARCHIVE_ONLY_KEYS if key in svc]
        if bad:
            raise ValueError(
                "svc.{} only applies to kind: archive, but this instance's "
                "svc.kind is (or resolves to) 'file' - see fetch_kind in "
                "blocks/fetch.py".format(bad[0]))

        if not svc.get("source"):
            raise ValueError(
                "svc.source is empty - a kind: file instance must set it")

        if not install_dir and not svc.get("target"):
            raise ValueError("svc: install_dir is null, so a kind: file source "
                             "needs an explicit svc.target")
        target = fetch_target(svc, install_dir)
        source_hash = svc.get("source_hash")

        # No cache hop, no move, no version_check/version_stamp:
        # File.managed compares hashes itself and reports "changed" only when
        # the content actually differs - the restart trigger we want, for both
        # https://... (re-fetched to cache each run, then compared) and
        # salt://... (fileserver-hashed) sources.
        guard = chain_guard(plan, sid, [posixpath.dirname(target)], require)
        plan.add("file.managed", sid + "_file",
                 name=target,
                 source=svc["source"],
                 user="root", group="root",
                 mode=svc.get("mode", "755"),
                 makedirs=True, require=[guard],
                 **({"source_hash": source_hash} if source_hash else {"skip_verify": True}))
        changed = [("file", sid + "_file")]
        return changed, _data_dirs(plan, sid, svc, owner, changed)

    if not install_dir:
        raise ValueError("svc: a kind: archive source extracts into install_dir, "
                         "but install_dir is null")

    source = svc["source"]
    archive = archive_path(settings.get("cache_dir", "/var/cache/salt/appsvc"), settings["type"],
                           prefix[-1], source)
    source_hash = svc.get("source_hash")

    guard = chain_guard(plan, sid, [install_dir], require)

    archive_kwargs = dict(name=archive, source=source, makedirs=True)
    if source_hash:
        archive_kwargs["source_hash"] = source_hash
    else:
        archive_kwargs["skip_verify"] = True
    plan.add("file.managed", sid + "_archive", **archive_kwargs)

    dependencies = [("file", sid + "_archive"), guard]
    changed = []

    # {file} only becomes known once the archive's local cache path is
    # computed above, so tar.unpack/move.{src,dst} get a narrow expansion
    # pass here rather than in init.sls's generic settings expansion.
    file_scope = {"file": archive, "install_dir": install_dir}

    tag = svc.get("tag", svc.get("version", ""))

    # Set executable: false when exec points into a venv built after fetch.
    exec_parts = (svc.get("exec") or "").split(maxsplit=1)
    binary = exec_parts[0] if exec_parts else ""
    executable = svc.get("executable", binary)

    tar = svc.get("tar")
    if tar is not None:
        tar = deep_format(tar, file_scope)
        command = tar_extract_command(
            archive, install_dir, args=tar.get("args", ""), unpack=tar.get("unpack", "")
        )

        extract_kwargs = dict(name=command, shell="/bin/bash", require=dependencies)

        # An explicit check takes priority over the archive's version stamp.
        check = svc.get("version_check")
        if check:
            # version_check executes the extracted binary, and the instance
            # user can replace it (it owns install_dir): run it as that user,
            # never as root (ADR 0023). The stamp check below only reads a file.
            check = run_as_user(deep_format(check, dict(file_scope, binary=binary)), owner.get("name"))
        elif svc.get("version_stamp"):
            stamp = shlex.quote(install_dir + "/.appsvc_version")
            check = 'test -f {stamp} && [ "$(cat -- {stamp})" = {tag} ]'.format(
                stamp=stamp, tag=shlex.quote(tag))
            if executable:
                check = "test -f {} && {}".format(shlex.quote(executable), check)
        if check:
            extract_kwargs["unless"] = [check]
            if check.startswith("runuser "):
                # runuser keeps the caller's cwd (salt-ssh's root-only thin
                # dir), which the service user can't enter; some binaries
                # (grafana) fail on that. tar uses absolute paths.
                extract_kwargs["cwd"] = "/"

        plan.add("cmd.run", sid + "_extract", **extract_kwargs)
        dependencies = [("cmd", sid + "_extract")]
        changed += dependencies
    elif svc.get("version_stamp"):
        raise ValueError(
            "svc.version_stamp requires svc.tar - there is no extract to stamp")

    move = svc.get("move")
    if move is not None:
        move = deep_format(move, file_scope)
        plan.add("file.rename", sid + "_move", name=move["dst"], source=move["src"],
                 force=True, makedirs=True, require=dependencies)
        dependencies = [("file", sid + "_move")]
        changed += dependencies

    if executable:
        plan.add("file.exists", sid + "_executable_exists", name=executable, require=dependencies)
        plan.add("file.managed", sid + "_executable",
                 name=executable, replace=False,
                 user="root", group="root", mode="755",
                 require=[("file", sid + "_executable_exists")])
        dependencies = [("file", sid + "_executable")]
        changed += dependencies

    if svc.get("version_stamp"):
        plan.add("file.managed", sid + "_version_stamp",
                 name=install_dir + "/.appsvc_version",
                 contents=tag, user="root", group="root", mode="644",
                 require=dependencies, onchanges=[("cmd", sid + "_extract")])
        dependencies = [("file", sid + "_version_stamp")]
        changed += dependencies

    prepared = _data_dirs(plan, sid, svc, owner, dependencies)
    # The guard only gates; it is never a restart trigger.
    return changed or [ref for ref in dependencies if ref != guard], prepared


def _data_dirs(plan, sid, svc, owner, after):
    """svc.data_dirs: the service-owned writable dirs (e.g. Grafana's data/db,
    plugins), recursively owned by the instance user, after the fetch states
    in `after`. Both fetch kinds. Fetching runs as root, so what an archive
    ships lands root-owned; these stay separate from the root-owned program
    files (ADR 0023).

    Returns their refs as preparation: they gate startup and pre commands,
    but are not restart triggers - an ownership fix needs no restart."""

    refs = []
    for index, data_dir in enumerate(svc.get("data_dirs", [])):
        plan.add("file.directory", sid + "_data_dir_" + str(index),
                 name=data_dir,
                 user=owner.get("name", "root"),
                 group=owner.get("group", owner.get("name", "root")),
                 makedirs=True,
                 recurse=["user", "group"],
                 require=after)
        refs.append(("file", sid + "_data_dir_" + str(index)))
    return refs
