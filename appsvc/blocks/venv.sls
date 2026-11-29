#!pyobjects
# vim: set ft=python:

import shlex

from salt://appsvc/lib/release.py import venv_requirement_paths, VENV_STAMP_NAME
from salt://appsvc/blocks/script.sls import run_script

def python_venv(prefix, settings, fetch_refs=()):
    """Ensure the venv exists and matches the declared requirement set.
    No-op unless venv.manage. Returns [Cmd(sid + "_venv")] - the restart
    trigger dispatch folds into the changed/watch contract."""

    venv = settings.get("venv") or {}
    if not venv.get("manage", False):
        return []

    install_dir = settings["install_dir"]
    sid = "_".join(prefix)

    paths = venv_requirement_paths(venv, install_dir)

    # The venv stays root-owned (Cmd.run defaults to root, same as fetch's
    # archive extraction) - the service user gets read+execute only, not write.
    # Consistent with fetch's "a compromised service can't rewrite its own
    # binary" rule; writable state still goes through svc.data_dirs.
    require = list(fetch_refs)
    if venv.get("pkgs"):
        # Guarded: an operator whose base state already installs python3-venv
        # can set pkgs: [], and Salt's pkg.installed rejects an empty pkgs list.
        Pkg.installed(sid + "_pkgs", pkgs=venv["pkgs"])
        require.append(Pkg(sid + "_pkgs"))

    if venv.get("requirements"):
        # Outside {venv_dir} on purpose: a recreate_on_change --clear rebuild
        # must not eat the requirements file mid-run. paths[0] is this file -
        # venv_requirement_paths always puts the inline path first when present.
        File.managed(sid + "_requirements",
                     name=paths[0],
                     contents="\n".join(venv["requirements"]),
                     user="root", group="root", mode="644",
                     makedirs=True)
        require.append(File(sid + "_requirements"))

    # Inside {venv_dir} on purpose: a --clear recreate wipes it along with the
    # rest of the venv, so a stale stamp can never survive a rebuild.
    stamp_path = venv["dir"].rstrip("/") + "/" + VENV_STAMP_NAME

    # files/scripts/appsvc_venv: up to date (no change) or rebuilt, with the
    # reason in the comment; a change is the restart trigger.
    args = ["ensure", "--dir", venv["dir"], "--python", venv.get("python", "python3"),
            "--stamp", stamp_path]
    for path in paths:
        args += ["--requirement", path]
    if venv.get("pip_args"):
        # One token with "=": a value starting with "--" would otherwise be
        # read by argparse as an option of its own.
        args.append("--pip-args=" + venv["pip_args"])
    if venv.get("upgrade_pip", False):
        args.append("--upgrade-pip")
    if not venv.get("recreate_on_change", True):
        args.append("--no-recreate-on-change")
    run_script(sid + "_venv", "appsvc_venv/appsvc_venv.py", " ".join(shlex.quote(a) for a in args),
               require=require)

    return [Cmd(sid + "_venv")]
