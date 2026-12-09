# vim: set ft=python:

import configparser
import io
import json

import yaml

from salt://appsvc/lib/core.py import _check_unknown_keys, absolute_path, check_map_key, deep_format, path_inside, sources_containing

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
#     secrets.env:
#       name: "{install_dir}/secrets.env"
#       mode: "600"
#       show_changes: false                # no diff in salt's output (secrets)
#       contents: "TOKEN=...\n"
#     sudoers:
#       name: /etc/sudoers.d/app
#       mode: "440"
#       contents: "app ALL=(root) NOPASSWD: /usr/bin/systemctl restart app\n"
#       check_cmd: /usr/sbin/visudo -c -f  # gets the new file appended; written only on exit 0
#       tmp_dir: /etc/sudoers.d            # where that file is created (salt's default: its cwd)
#     app.yaml:
#       name: /etc/app/app.yaml
#       contents: {...}
#       check_cmd: "/usr/local/bin/app check --config"   # the binary this apply fetches
#       require: [svc]                     # so it waits for that fetch; a failed one blocks the write
#
# This deliberately stays narrower than _include/file_manager - it covers the
# common case of explicitly named files per instance.


# Render a config-file body from structured `contents` in a chosen format.


def render_config(contents, fmt="yaml"):
    """Render `contents` to a config-file body string in `fmt` (yaml|ini|json).

    Raises ValueError on an unsupported format. Placeholders in `contents` are
    already expanded by init.sls before this runs.
    """
    if fmt in ("yaml", "yml"):
        return yaml.safe_dump(contents, default_flow_style=False)
    if fmt == "json":
        return json.dumps(contents, indent=2) + "\n"
    if fmt == "ini":
        return _render_ini(contents)
    raise ValueError("unsupported config format: {!r}".format(fmt))


def _render_ini(contents):
    """Render one-level INI sections: {section: {key: value}}.

    Raises on non-mapping input or deeper nesting so bad pillar fails clearly
    instead of flattening into a surprising file.
    """
    if not isinstance(contents, dict):
        raise ValueError("ini config must be a mapping of sections, got {}".format(type(contents).__name__))

    # interpolation=None: a literal % in a value (e.g. a time format like %Y)
    # must not be parsed as interpolation syntax - configparser otherwise raises.
    # optionxform=str: preserve key case (configparser lowercases keys by default).
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    for section, options in contents.items():
        if not isinstance(options, dict):
            raise ValueError("ini config: section {!r} must map to a dict".format(section))
        parser[section] = {}
        for key, value in options.items():
            if isinstance(value, (dict, list)):
                raise ValueError("ini supports section/key/value only; {}.{} is nested".format(section, key))
            parser[section][key] = str(value)

    buf = io.StringIO()
    parser.write(buf)
    return buf.getvalue()


CONFIG_KEYS = ("name", "contents", "format", "source", "template", "user", "group", "mode", "makedirs",
               "show_changes", "check_cmd", "tmp_dir", "require")
# What a config entry's `require` may name: the instance's blocks, as `<block>`
# or `<block>:<key>` (the grammar of commands' onchanges and docker's watch).
# Only svc for now: the one real case.
CONFIG_REQUIRE = ("svc",)


def check_config(key, item):
    """Raise ValueError unless `config:<key>` is a well-formed entry: a
    mapping with `name` and exactly one of `contents` / `source`, and no
    unknown key. A malformed one must never just vanish from the apply."""
    check_map_key("config", key)   # {confname} in file paths
    if not isinstance(item, dict):
        raise ValueError("config:{}: must be a mapping with `name`, got {!r}".format(key, item))
    _check_unknown_keys("config", key, item, CONFIG_KEYS)
    if "name" not in item:
        raise ValueError("config:{}: `name` is required".format(key))
    if ("contents" in item) == ("source" in item):
        raise ValueError("config:{}: set exactly one of `contents` and `source`".format(key))
    # file.managed takes any truthy value as "show the diff": the string "false"
    # (a quoted Jinja result, say) would print the file's secrets.
    if "show_changes" in item and not isinstance(item["show_changes"], bool):
        raise ValueError("config:{}: `show_changes` must be true or false (a boolean), got {!r}".format(
            key, item["show_changes"]))
    if "require" in item:
        require = item["require"]
        if not isinstance(require, list) or not all(isinstance(ref, str) and ref in CONFIG_REQUIRE
                                                    for ref in require):
            raise ValueError("config:{}: `require` must be a list of: {}, got {!r}".format(
                key, ", ".join(CONFIG_REQUIRE), require))


def config_files(plan, prefix, settings, source_refs=None, fetch_refs=()):
    """Render the instance's config file(s). Returns {key: ref}: the refs trigger a restart when they
    change, and the docker block watches entries by key.

    An entry whose `name` lies inside a `sources` target requires that
    source's state (`source_refs`, {key: ref}): otherwise a failed clone still
    lets the entry's makedirs create the target, and every later git.cloned
    refuses the non-empty non-repo directory.

    An entry inside `install_dir` requires the fetch (`fetch_refs`, the svc
    block's restart refs): an archive extracted after it could overwrite it
    with the vendor's copy, and the service would start with that. An entry
    elsewhere requires it only when it says so (`require: [svc]`), e.g. when
    its check_cmd runs the binary this apply installs. Both are dropped when
    the svc block isn't in the apply (ADR 0007)."""

    source_refs = source_refs or {}
    install_dir = settings.get("install_dir")

    config = settings.get("config", {})
    owner = settings.get("user") or {}
    sid = "_".join(prefix + ["config"])
    changed = {}

    for key, item in config.items():
        check_config(key, item)
        if "svc" in item.get("require", ()) and not settings.get("svc"):
            raise ValueError("config:{}: `require: [svc]`, but the instance has no svc".format(key))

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
        # Passed to file.managed only when set (unset = salt's defaults).
        # check_cmd: salt writes the new contents to a temporary file in
        # tmp_dir (with the entry's owner and mode), runs check_cmd with that
        # path appended - without a shell - and replaces the file only if it
        # exits 0; otherwise the state fails and the file stays as it was.
        for opt in ("show_changes", "check_cmd", "tmp_dir"):
            if opt in item:
                kwargs[opt] = item[opt]

        if "source" in item:
            kwargs["source"] = item["source"]
            kwargs["template"] = item.get("template", "jinja")
        else:
            contents = item["contents"]
            if isinstance(contents, (dict, list)):
                contents = render_config(contents, item.get("format", "yaml"))
            kwargs["contents"] = contents

        needs = [source_refs[k] for k in sources_containing(item["name"], settings.get("sources"))
                 if k in source_refs]
        if fetch_refs and ("svc" in item.get("require", ()) or (install_dir and path_inside(item["name"], install_dir))):
            needs += [ref for ref in fetch_refs if ref not in needs]
        if needs:
            kwargs["require"] = needs

        changed[key] = plan.add("file.managed", item_id, **kwargs)

    return changed
