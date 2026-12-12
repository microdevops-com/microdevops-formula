# vim: set ft=python:

import shlex

from salt://appsvc/blocks/script.py import run_script
from salt://appsvc/lib/core.py import block_settings, flag


# Managed Python virtualenv for a Python-based daemon: blocks/venv.py hands
# the work to files/scripts/appsvc_venv (run from salt://), which decides
# "current or rebuild" on the MINION at runtime - interpreter version, pip
# args and the sha256 of every requirements file, so a requirements.txt that
# arrives inside a fetched archive is covered too. Only the paths are planned
# here.

VENV_INLINE_REQUIREMENTS_NAME = ".appsvc-requirements.txt"
VENV_STAMP_NAME = ".appsvc-requirements.sha256"


VENV_KEYS = ("manage", "dir", "python", "pkgs", "requirements", "requirements_files",
             "recreate_on_change", "upgrade_pip", "pip_args")

def _string_list(where, value):
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ValueError("{}: must be a list of non-empty strings, got {!r}".format(where, value))
    return list(value)


def venv_requirement_paths(venv_conf, install_dir):
    """Ordered list of `-r` paths: the inline requirements file
    ("{install_dir}/.appsvc-requirements.txt", only when venv["requirements"]
    is non-empty) followed by venv["requirements_files"]. Raises ValueError
    when both are empty - a managed venv with nothing to install is a
    preset/pillar bug, not a silently-empty no-op."""
    paths = []
    if _string_list("venv.requirements", venv_conf.get("requirements")):
        paths.append("{}/{}".format(install_dir.rstrip("/"), VENV_INLINE_REQUIREMENTS_NAME))
    paths.extend(_string_list("venv.requirements_files", venv_conf.get("requirements_files")))
    if not paths:
        raise ValueError(
            "venv.manage is true but venv.requirements and venv.requirements_files "
            "are both empty - nothing to install")
    return paths


def python_venv(plan, prefix, settings, require=(), install_dir_refs=()):
    """Ensure the venv exists and matches the declared requirement set.
    No-op unless venv.manage. Returns [("cmd", sid + "_venv")] - the restart
    trigger dispatch folds into the changed/watch contract. `require`: the
    states the venv builds on (fetch, preparation, pyenv, checkouts)."""

    venv = block_settings(settings.get("venv"), "instance {}: venv".format(prefix[-1]), VENV_KEYS)
    if not flag(venv, "manage", False, "venv"):
        return []

    install_dir = settings["install_dir"]
    sid = "_".join(prefix)

    paths = venv_requirement_paths(venv, install_dir)
    pkgs = _string_list("venv.pkgs", venv.get("pkgs"))
    requirements = _string_list("venv.requirements", venv.get("requirements"))
    venv_dir = venv.get("dir")
    if not isinstance(venv_dir, str) or not venv_dir:
        raise ValueError("venv.dir: must be a non-empty path string, got {!r}".format(venv_dir))
    python = venv.get("python", "/usr/bin/python3")
    if not isinstance(python, str) or not python:
        raise ValueError("venv.python: must be a non-empty string, got {!r}".format(python))
    pip_args = venv.get("pip_args", "")
    if pip_args is None:
        pip_args = ""
    elif not isinstance(pip_args, str):
        raise ValueError("venv.pip_args: must be a string, got {!r}".format(pip_args))

    # The helper runs pip and the venv's interpreters, which the instance user
    # can replace, so it runs as that user (ADR 0023): root never executes
    # code from a path the service account controls. The venv directory must
    # therefore be writable by that user. The requirements file is written as
    # root and only read by the helper.
    require = list(require)
    if pkgs:
        # Guarded: an operator whose base state already installs python3-venv
        # can set pkgs: [], and Salt's pkg.installed rejects an empty pkgs list.
        plan.add("pkg.installed", sid + "_pkgs", pkgs=pkgs)
        require.append(("pkg", sid + "_pkgs"))

    if requirements:
        # Outside {venv_dir} on purpose: a recreate_on_change --clear rebuild
        # must not eat the requirements file mid-run. paths[0] is this file -
        # venv_requirement_paths always puts the inline path first when present.
        req_kwargs = {"require": list(install_dir_refs)} if install_dir_refs else {}
        plan.add("file.managed", sid + "_requirements",
                 name=paths[0],
                 contents="\n".join(requirements),
                 user="root", group="root", mode="644",
                 makedirs=True, **req_kwargs)
        require.append(("file", sid + "_requirements"))

    # Inside {venv_dir} on purpose: a --clear recreate wipes it along with the
    # rest of the venv, so a stale stamp can never survive a rebuild.
    stamp_path = venv_dir.rstrip("/") + "/" + VENV_STAMP_NAME

    args = ["ensure", "--dir", venv_dir, "--python", python,
            "--stamp", stamp_path]
    for path in paths:
        args += ["--requirement", path]
    if pip_args:
        # One token with "=": a value starting with "--" would otherwise be
        # read by argparse as an option of its own.
        args.append("--pip-args=" + pip_args)
    if flag(venv, "upgrade_pip", False, "venv"):
        args.append("--upgrade-pip")
    if not flag(venv, "recreate_on_change", True, "venv"):
        args.append("--no-recreate-on-change")
    extra = {}
    runas = (settings.get("user") or {}).get("name")
    if runas and runas != "root":
        extra["runas"] = runas
    run_script(plan, sid + "_venv", "appsvc_venv/appsvc_venv.py", " ".join(shlex.quote(a) for a in args),
               require=require, **extra)

    return [("cmd", sid + "_venv")]
