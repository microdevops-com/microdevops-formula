#!pyobjects
# vim: set ft=python:

from salt://appsvc/lib/core.py import deep_format
from salt://appsvc/lib/app.py import absolute_path, render_config, sources_containing

# Renders the instance's config file(s) from `settings["config"]`, a dict of
# named entries each describing one file. The entry's key is available as
# `{confname}` within the entry, so a filename can be declared once (as the key)
# instead of repeated in `name`:
#
#   config:
#     custom.ini:                          # {confname} == "custom.ini"
#       name: "{install_dir}/conf/{confname}"
#       format: ini                        # optional: yaml (default), ini, json
#       contents: {server: {http_port: 3000}}  # dict/list -> rendered via format; strings used verbatim
#     extra:
#       name: "{install_dir}/extra.conf"
#       source: salt://my-formula/files/extra.conf.jinja
#       template: jinja
#
# This deliberately stays narrower than _include/file_manager - it covers the
# common case of explicitly named files per instance.


def config_files(prefix, settings, source_refs=None):
    """Render the instance's config file(s). Returns the list of pyobjects
    requisite references that should trigger a restart when they change.

    An entry whose `name` lies inside a `sources` target requires that
    source's state (`source_refs`, {key: ref}): otherwise a failed clone still
    lets the entry's makedirs create the target, and every later git.cloned
    refuses the non-empty non-repo directory."""

    source_refs = source_refs or {}

    config = settings.get("config", {})
    owner = settings.get("user") or {}
    sid = "_".join(prefix + ["config"])
    changed = []

    for key, item in config.items():
        if not isinstance(item, dict) or "name" not in item:
            continue

        # {confname} = this entry's key; narrow late expansion (like fetch's
        # {file}), so the filename lives in one place. Other
        # placeholders are already resolved by init.sls and left untouched.
        item = deep_format(item, {"confname": key})

        item_id = "{}_{}".format(sid, key)
        absolute_path(item["name"], "config:{}: `name`".format(key))
        kwargs = dict(name=item["name"],
                      user=item.get("user", owner.get("name", "root")),
                      group=item.get("group", owner.get("group", owner.get("name", "root"))),
                      mode=item.get("mode", "644"),
                      makedirs=item.get("makedirs", True))

        if "source" in item:
            kwargs["source"] = item["source"]
            kwargs["template"] = item.get("template", "jinja")
        elif "contents" in item:
            contents = item["contents"]
            if isinstance(contents, (dict, list)):
                contents = render_config(contents, item.get("format", "yaml"))
            kwargs["contents"] = contents

        needs = [source_refs[k] for k in sources_containing(item["name"], settings.get("sources"))
                 if k in source_refs]
        if needs:
            kwargs["require"] = needs

        File.managed(item_id, **kwargs)
        changed.append(File(item_id))

    return changed
