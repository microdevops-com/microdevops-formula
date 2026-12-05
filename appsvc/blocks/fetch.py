# vim: set ft=python:

import shlex

from salt://appsvc/lib/core.py import deep_format
from salt://appsvc/lib/release.py import fetch_target, source_basename


def archive_path(cache_dir, kind, source):
    """Local cache path for a downloaded file: <cache_dir>/<kind>/<basename>,
    the basename without ?query/#fragment (a signed URL's token never lands in
    the file name). The basename is also what Salt matches in a source_hash
    manifest. Two sources of one kind with the same basename share the file."""
    basename = source_basename(source)
    if basename in ("", ".", ".."):
        raise ValueError("svc.source needs a filename")
    return "{}/{}/{}".format(cache_dir.rstrip("/"), kind, basename)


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


def fetch_source(plan, prefix, settings):
    """Fetch settings["svc"]["source"] per its detected kind (fetch_kind):
    "file" downloads/compares a single script or binary in place; "archive"
    downloads into a local cache and optionally tar-extracts and/or moves it
    into install_dir, stamps its version, and ensures it's executable. Returns
    the list of refs that should trigger a restart
    when they change - the dispatcher wires these into the systemd block."""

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
        plan.add("file.managed", sid + "_file",
                 name=target,
                 source=svc["source"],
                 user="root", group="root",
                 mode=svc.get("mode", "755"),
                 makedirs=True,
                 **({"source_hash": source_hash} if source_hash else {"skip_verify": True}))
        changed = [("file", sid + "_file")]
        _data_dirs(plan, sid, svc, owner, changed)
        return changed

    if not install_dir:
        raise ValueError("svc: a kind: archive source extracts into install_dir, "
                         "but install_dir is null")

    source = svc["source"]
    archive = archive_path(settings.get("cache_dir", "/var/cache/salt/appsvc"), settings["type"], source)
    source_hash = svc.get("source_hash")

    archive_kwargs = dict(name=archive, source=source, makedirs=True)
    if source_hash:
        archive_kwargs["source_hash"] = source_hash
    else:
        archive_kwargs["skip_verify"] = True
    plan.add("file.managed", sid + "_archive", **archive_kwargs)

    dependencies = [("file", sid + "_archive")]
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
        if not check and svc.get("version_stamp"):
            stamp = shlex.quote(install_dir + "/.appsvc_version")
            check = 'test -f {stamp} && [ "$(cat -- {stamp})" = {tag} ]'.format(
                stamp=stamp, tag=shlex.quote(tag))
            if executable:
                check = "test -f {} && {}".format(shlex.quote(executable), check)
        if check:
            extract_kwargs["unless"] = [deep_format(check, dict(file_scope, binary=binary))]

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

    _data_dirs(plan, sid, svc, owner, dependencies)
    return changed or dependencies


def _data_dirs(plan, sid, svc, owner, changed):
    """Service-owned writable state. Emitted for *both* fetch kinds: what a
    service must be able to write into has nothing to do with how its code
    arrived, and a silently-ignored data_dirs on the "file" path would be a
    permission bug discovered at runtime instead of at render.

    Fetching runs as root (extraction with --no-same-owner), so anything the
    archive *ships* lands root-owned; dirs the service must write into (e.g.
    Grafana's data/db, plugins, logs) must be the service user's. Kept distinct
    from the root-owned program files on purpose - a compromised service can't
    rewrite its own binary. recurse fixes ownership of any contents the tarball
    shipped. Not added to `changed`: an ownership fixup isn't a "new binary"
    restart trigger. data_dirs are already concrete here (init.sls expands
    {install_dir}/... before dispatch)."""

    for index, data_dir in enumerate(svc.get("data_dirs", [])):
        plan.add("file.directory", sid + "_data_dir_" + str(index),
                 name=data_dir,
                 user=owner.get("name", "root"),
                 group=owner.get("group", owner.get("name", "root")),
                 makedirs=True,
                 recurse=["user", "group"],
                 require=changed)
