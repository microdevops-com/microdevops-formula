# vim: set ft=python:

from salt://appsvc/lib/core.py import user_owner


def env_sh(plan, prefix, settings, env, require=()):
    """Write the generated env file that puts nvm / pyenv / tools on PATH, and
    (when a profile is configured) source it from that rc file. No-op when none
    of nvm / pyenv / tools is active. Returns preparation requisites."""
    if not env:
        return
    sid = "_".join(prefix + ["env_sh"])
    extra = {"require": list(require)} if require else {}

    plan.add("file.managed", sid, name=env["path"], contents=env["body"], mode="644",
             user=env["owner"], group=env["group"], makedirs=True, **extra)

    refs = [("file", sid)]
    if env["profile"]:
        user_name, user_group = user_owner(settings.get("user"))
        # Ensure the rc file exists without touching its content.
        plan.add("file.managed", sid + "_profile", name=env["profile"], replace=False,
                 user=user_name, group=user_group, **extra)
        # Prepend, NOT append: Ubuntu's stock .bashrc returns early for
        # non-interactive shells, and CI deploys run `ssh user@host '<cmd>'`
        # non-interactively - a line at the end would never be reached, so
        # node/composer would be missing from PATH exactly where deploys need them.
        plan.add("file.prepend", sid + "_profile_line", name=env["profile"], text=env["profile_line"],
                 require=[("file", sid + "_profile"), ("file", sid)])
        refs.append(("file", sid + "_profile_line"))
    return refs
