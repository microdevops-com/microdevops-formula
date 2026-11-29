#!pyobjects
# vim: set ft=python:

from salt://appsvc/lib/core.py import dir_perms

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
