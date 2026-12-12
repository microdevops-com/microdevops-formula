# vim: set ft=python:

# Single-file downloads (composer & co.) from the keyed map `tools`.


def tools(plan, prefix, tools_plan, require=()):
    """One file.managed per tool. Returns their refs (they join `changed`);
    [] without tools."""
    sid = "_".join(prefix + ["tool"])
    refs = []
    for key, kwargs in tools_plan:
        if require:
            kwargs = dict(kwargs, require=list(require))
        refs.append(plan.add("file.managed", sid + "_" + key, **kwargs))
    return refs
