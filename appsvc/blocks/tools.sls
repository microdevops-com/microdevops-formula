#!pyobjects
# vim: set ft=python:

# Single-file downloads (composer & co.) from the keyed map `tools`.


def tools(prefix, plans):
    """One File.managed per tool. Returns their refs (they join `changed`);
    [] without tools."""
    sid = "_".join(prefix + ["tool"])
    refs = []
    for key, kwargs in plans:
        File.managed(sid + "_" + key, **kwargs)
        refs.append(File(sid + "_" + key))
    return refs
