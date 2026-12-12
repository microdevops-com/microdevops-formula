# vim: set ft=python:

def install_runtime(plan, prefix, kind, runtime, prepared):
    """Install the runtime and its versions, then select the first as default."""
    if not runtime:
        return []

    sid = "_".join(prefix + [kind])
    target_key, default_id, install_options = ("root", "_global", {"timeout": 3600}) if kind == "pyenv" else (
        "dir", "_default", {})
    user = {"user": runtime["user"]} if runtime["user"] else {}
    run = dict(shell="/bin/bash", env=runtime["env"])
    if runtime["user"]:
        run["runas"] = runtime["user"]

    require = list(prepared)
    if runtime["build_pkgs"]:
        plan.add("pkg.installed", sid + "_build_pkgs", pkgs=runtime["build_pkgs"])
        require.append(("pkg", sid + "_build_pkgs"))

    repo_id = sid + "_repo"
    plan.add("git.latest", repo_id, name=runtime["repo"], target=runtime[target_key], rev=runtime["rev"],
             force_reset=False, force_fetch=True, require=require, **user)
    refs = [("git", repo_id)]

    installs = []
    for item in runtime["installs"]:
        state_id = sid + "_install_" + item["suffix"]
        plan.add("cmd.run", state_id, name=item["name"], unless=item["unless"],
                 require=[("git", repo_id)], **run, **install_options)
        installs.append(("cmd", state_id))

    plan.add("cmd.run", sid + default_id, name=runtime["default_cmd"]["name"],
             unless=runtime["default_cmd"]["unless"], require=installs[:1], **run)
    return refs + installs + [("cmd", sid + default_id)]
