# vim: set ft=python:

import json
import shlex

from salt://appsvc/blocks/script.py import run_script
from salt://appsvc/lib/docker.py import merge_ci, render_env_file

# One `docker_container.running` per `docker.containers.<key>` entry
# (lib/docker.py:docker_plan validates and resolves names, defaults and
# placeholders). Image pulls and registry credentials, and the pending
# replacement of a container whose env file or watched config changed, go
# through the appsvc-docker script (files/scripts/appsvc_docker), run straight
# from salt:// by cmd.script like appsvc-unit: `pull` per Docker config
# directory, `mark` / `replace` / `clear` / `restore` per container.
# A `ci_deploy_only` container is left alone on a normal apply; a CI deploy
# (`deploy`) or `ci_deploy_docker_full` (`full`) deploys it. `delete: true`
# stops and removes it once. Containers dropped from pillar are left alone.

SCRIPT = "appsvc_docker/appsvc_docker.py"
SKIPPED = ("{name}: ci_deploy_only, left as is by a normal apply - deploy it from CI "
           "(_ci_deploy_docker_v1) or with ci_deploy_docker_full: true")


def _unique(refs):
    return list(dict.fromkeys(refs))


def _arg(name):
    return shlex.quote(name)


def docker(plan, prefix, containers, require=None, config_refs=None, deploy=None, full=False):
    """Add the states of the instance's `containers` (lib/docker.py:docker_plan)
    and return the refs commands(post) should require: every container state
    and exec state emitted, and the _delete state (with its env-file removal)
    of every `delete: true` container.

    `deploy` (a CI deploy: {container, image, environment,
    environment_file_vars}) handles only that container, with the request's
    image and `pull: always`, the CI variables merged under pillar's.
    `full` also deploys `ci_deploy_only` containers (with their pillar image).
    `config_refs` is {config key: ref}: the watch sources. `require` goes on
    every container state (dispatch's prepared + changed)."""
    config_refs = config_refs or {}
    require = list(require or [])
    if deploy is not None and deploy["container"] not in [c["key"] for c in containers]:
        raise ValueError("docker: deploy of container {!r}, which is not declared".format(deploy["container"]))

    todo = []           # (kind, container, ignored CI keys): deploy | delete | skip | apply
    for container in containers:
        key = container["key"]
        if deploy is not None:
            if key != deploy["container"]:
                continue
            container = dict(container, image=deploy["image"], pull="always")
            container, ignored = merge_ci(container, deploy.get("environment"), deploy.get("environment_file_vars"))
            todo.append(("deploy", container, ignored))
        elif container["delete"]:
            todo.append(("delete", container, []))
        elif container["ci_deploy_only"] and not full:
            todo.append(("skip", container, []))
        else:
            todo.append(("apply", container, []))

    # One pull state per Docker config directory used in this run, listing the
    # images of the containers that use it (and the login they share).
    pulls = {}          # config_dir -> {"id", "login", "images": {image: pull}}
    for kind, container, _ in todo:
        if kind not in ("apply", "deploy"):
            continue
        group = pulls.get(container["config_dir"])
        if group is None:
            where = "shared" if container["config_shared"] else "containers_" + container["key"]
            group = pulls[container["config_dir"]] = {
                "id": "_".join(prefix + ["docker", "pull", where]),
                "login": container["registry_login"], "images": {}}
        if group["images"].get(container["image"]) != "always":
            group["images"][container["image"]] = container["pull"]
    pull_refs = {}
    for config_dir, group in pulls.items():
        stdin = json.dumps({"registry_login": group["login"],
                            "images": [{"image": image, "pull": mode} for image, mode in group["images"].items()]})
        run_script(plan, group["id"], SCRIPT, "pull --config " + _arg(config_dir),
                   stdin=stdin, stdin_raw_newlines=True, output_loglevel="quiet")
        pull_refs[config_dir] = ("cmd", group["id"])

    emitted = []
    for kind, container, ignored in todo:
        sid = "_".join(prefix + ["docker", container["key"]])
        name = _arg(container["name"])
        # --timeout only when set: unset, `docker stop` uses the container's StopTimeout.
        timeout = "" if container["shutdown_timeout"] is None else " --timeout {}".format(container["shutdown_timeout"])
        env_file = container["environment_file"]
        watch = _unique(config_refs[k] for k in container["watch"] if k in config_refs)

        if kind == "delete":
            run_script(plan, sid + "_delete", SCRIPT, "delete --container {}{}".format(name, timeout))
            emitted.append(("cmd", sid + "_delete"))
            if env_file:
                emitted.append(plan.add("file.absent", sid + "_envfile", name=env_file["source"],
                                        require=[("cmd", sid + "_delete")]))
            continue

        if kind == "skip":
            plan.add("test.succeed_without_changes", sid + "_skipped", name=SKIPPED.format(name=container["name"]))
            if watch:
                # The change is recorded now and applied by the next deploy.
                run_script(plan, sid + "_mark", SCRIPT, "mark --container " + name, onchanges_any=watch)
            continue

        envfile = None
        if env_file:
            envfile = plan.add("file.managed", sid + "_envfile",
                               name=env_file["source"], contents=render_env_file(env_file["vars"]),
                               user=env_file["target_uid"], group=0, mode=env_file["target_mode"],
                               show_changes=False, makedirs=True, dir_mode="0700")
        pending = bool(env_file or container["watch"])
        mark = replace = None
        if pending:
            # _mark records ANY change of its sources; the replacement itself
            # waits for every one of them to succeed (the marker survives a
            # failed apply, so the next one retries).
            sources = ([envfile] if envfile else []) + watch
            if sources:
                mark = ("cmd", sid + "_mark")
                run_script(plan, sid + "_mark", SCRIPT, "mark --container " + name, onchanges_any=sources)
        pull = pull_refs[container["config_dir"]]
        if pending:
            replace = ("cmd", sid + "_replace")
            run_script(plan, sid + "_replace", SCRIPT,
                       "replace --container {}{}".format(name, timeout),
                       # Everything the container itself waits for: stopping the old
                       # container when its successor can't even be attempted (a failed
                       # pre command, dir, config) would only make _restore undo it.
                       require=_unique(([mark] if mark else []) + [pull] + ([envfile] if envfile else []) + watch
                                       + require))
        # An env file makes the container pending, so _replace already waits for it.
        ref = plan.add("docker_container.running", sid,
                       name=container["name"], image=container["image"], **container["salt"],
                       require=_unique([pull] + ([replace] if replace else []) + require))
        emitted.append(ref)
        if pending:
            # _replace kept the old container stopped as <name>.appsvc-old: removed once
            # the new one runs, renamed back and started if Salt failed to create or
            # start it (Salt checks networks, image and options only then).
            run_script(plan, sid + "_clear", SCRIPT, "clear --container " + name, require=[ref])
            run_script(plan, sid + "_restore", SCRIPT, "restore --container " + name, onfail=[ref])

        previous = None
        for exec_key, item in container["exec"]:
            user = "-u {} ".format(shlex.quote(str(item["user"]))) if item["user"] is not None else ""
            kwargs = {"onchanges": [ref]} if item["when"] == "on_change" else {"require": [ref]}
            if previous:
                kwargs["require"] = _unique(kwargs.get("require", []) + [previous])
            previous = plan.add("cmd.run", "{}_exec_{}".format(sid, exec_key),
                                name="docker exec {}{} {}".format(user, name, " ".join(shlex.quote(a) for a in item["cmd"])),
                                **kwargs)
            emitted.append(previous)

        if ignored:
            plan.add("test.succeed_without_changes", sid + "_ci_ignored",
                     name="{}: CI variables ignored, the pillar sets them: {}".format(
                         container["name"], ", ".join(ignored)))
    return emitted
