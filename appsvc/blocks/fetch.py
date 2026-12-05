# vim: set ft=python:

import shlex

from salt://appsvc/lib/core.py import deep_format
from salt://appsvc/lib/release.py import archive_path, tar_extract_command, fetch_kind, fetch_target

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
                "lib/release.py".format(bad[0]))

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
