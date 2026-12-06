# vim: set ft=python:

# Single-file downloads (composer & co.) from the keyed map `tools`.


def tools(plan, prefix, tools_plan):
    """One file.managed per tool. Returns their refs (they join `changed`);
    [] without tools."""
    sid = "_".join(prefix + ["tool"])
    refs = []
    for key, kwargs in tools_plan:
        refs.append(plan.add("file.managed", sid + "_" + key, **kwargs))
    return refs
