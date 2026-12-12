# vim: set ft=python:

import configparser
import io
import json

import yaml

from salt://appsvc/lib/core.py import _check_unknown_keys, absolute_path, check_map_key, check_mode, deep_format, flag, path_inside, sources_containing, user_owner

# Renders the instance's config file(s) from `settings["config"]` (keyed map,
# see pillar.example). Each entry's key is available as `{confname}` within the
# entry so a filename can be declared once as the key instead of repeated in
# `name`.


def render_config(contents, fmt="yaml"):
    """Render `contents` to a config-file body string in `fmt` (yaml|ini|json).

    Raises ValueError on an unsupported format. Placeholders in `contents` are
    already expanded by lib/build.py before this runs.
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
    flag(item, "show_changes", False, "config:{}".format(key))
    if "require" in item:
        require = item["require"]
        if not isinstance(require, list) or not all(isinstance(ref, str) and ref in CONFIG_REQUIRE
                                                    for ref in require):
            raise ValueError("config:{}: `require` must be a list of: {}, got {!r}".format(
                key, ", ".join(CONFIG_REQUIRE), require))


def config_files(plan, prefix, settings, source_refs=None, fetch_refs=(),
                 require=(), install_dir_refs=(), dir_refs=None):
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
    dir_refs = dir_refs or {}
    install_dir = settings.get("install_dir")

    config = settings.get("config")
    if config is None:
        return {}
    if not isinstance(config, dict):
        raise ValueError("config must be a keyed map, got {!r}".format(config))
    owner_name, owner_group = user_owner(settings.get("user"))
    sid = "_".join(prefix + ["config"])
    changed = {}

    for key, item in config.items():
        check_config(key, item)
        if "svc" in item.get("require", ()) and not settings.get("svc"):
            raise ValueError("config:{}: `require: [svc]`, but the instance has no svc".format(key))

        # {confname} = this entry's key; narrow late expansion (like fetch's
        # {file}), so the filename lives in one place. Other
        # placeholders are already resolved by lib/build.py and left untouched.
        item = deep_format(item, {"confname": key})

        item_id = "{}_{}".format(sid, key)
        absolute_path(item["name"], "config:{}: `name`".format(key))
        kwargs = dict(name=item["name"],
                      user=item.get("user", owner_name),
                      group=item.get("group", owner_group),
                      mode=check_mode("config:{}: `mode`".format(key), item.get("mode", "644"), example="644"),
                      makedirs=flag(item, "makedirs", True, "config:{}".format(key)))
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

        needs = list(require)
        if install_dir_refs and install_dir and path_inside(item["name"], install_dir):
            needs += list(install_dir_refs)
        needs += [ref for parent, ref in dir_refs.items() if path_inside(item["name"], parent)]
        needs += [source_refs[k] for k in sources_containing(item["name"], settings.get("sources"))
                  if k in source_refs]
        if fetch_refs and ("svc" in item.get("require", ()) or (install_dir and path_inside(item["name"], install_dir))):
            needs += list(fetch_refs)
        needs = list(dict.fromkeys(needs))
        if needs:
            kwargs["require"] = needs

        changed[key] = plan.add("file.managed", item_id, **kwargs)

    return changed
