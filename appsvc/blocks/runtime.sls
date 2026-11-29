#!pyobjects
# vim: set ft=python:

from salt.utils.pyobjects import StateFactory
Git = StateFactory("git")


def install_runtime(prefix, kind, plan, prepared):
    """Install the runtime and its versions, then select the first as default."""
    if not plan:
        return []

    sid = "_".join(prefix + [kind])
    target_key, default_id, install_options = ("root", "_global", {"timeout": 3600}) if kind == "pyenv" else (
        "dir", "_default", {})
    user = {"user": plan["user"]} if plan["user"] else {}
    run = dict(shell="/bin/bash", env=plan["env"])
    if plan["user"]:
        run["runas"] = plan["user"]

    require = list(prepared)
    if plan["build_pkgs"]:
        Pkg.installed(sid + "_build_pkgs", pkgs=plan["build_pkgs"])
        require.append(Pkg(sid + "_build_pkgs"))

    repo_id = sid + "_repo"
    Git.latest(repo_id, name=plan["repo"], target=plan[target_key], rev=plan["rev"],
               force_reset=False, require=require, **user)
    refs = [Git(repo_id)]

    installs = []
    for item in plan["installs"]:
        state_id = sid + "_install_" + item["suffix"]
        Cmd.run(state_id, name=item["name"], unless=item["unless"],
                require=[Git(repo_id)], **run, **install_options)
        installs.append(Cmd(state_id))

    Cmd.run(sid + default_id, name=plan["default_cmd"]["name"],
            unless=plan["default_cmd"]["unless"], require=installs[:1], **run)
    return refs + installs + [Cmd(sid + default_id)]
