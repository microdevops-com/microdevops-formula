# Placeholders

A `{name}` in any string of an instance's settings is replaced with a value
appsvc knows about the instance. How and in which order they are filled:
[WHITEPAPER §5](../../WHITEPAPER.md#5-placeholder-expansion).

## Built-in


| Placeholder | Value |
|---|---|
| `{name}` | the instance key |
| `{type}` | `type`, default: the preset name, else `{name}` |
| `{version}` | `svc.version`, resolved when `latest` ([how-version-resolution.md](how-version-resolution.md)) |
| `{tag}` | the release tag (usually the version, e.g. `v1.9.0`) |
| `{tag_vstrip}` | `{tag}` without a leading `v` (`1.9.0`) |
| `{tag_re}` | `{tag}` as an exact-match bash regex for `svc.version_check`: dots escaped, bounded by anything but a digit or a dot, so `1.2.3` doesn't match `1.2.30`, `11.2.3` or `1.2.3.4` |
| `{tag_vstrip_re}` | the same for `{tag_vstrip}` |
| `{osarch}` | GOARCH-style arch: `amd64`, `arm64`, ... |
| `{kernel_lower}` | the lowercased kernel grain (`linux`) |
| `{cpuarch}` | the `cpuarch` grain |
| `{grain_id}` | the minion id |
| `{install_dir}` | the resolved `install_dir` |
| `{exec}` | the resolved `svc.exec` |
| `{args}` | `svc.args` rendered with `svc.args_prefix` |
| `{user_name}` | `user.name` (default `root`) |
| `{user_group}` | `user.group` (default `{user_name}`) |
| `{home}` | `user.home`, else `/root` for root, else `/home/<user.name>` |
| `{svc_target}` | where the fetch puts `svc.source` (kind `file`'s target), else `""` |
| `{venv_dir}` | `venv.dir` |
| `{nvm_dir}`, `{pyenv_root}`, `{tools_dir}`, `{env_sh}` | runtime paths: under `{home}` for a non-root user; for root `/usr/local/nvm`, `/usr/local/pyenv`, `/usr/local/bin`, `/etc/profile.d/appsvc-<name>.sh`. `nvm.dir`, `pyenv.root`, `shell_env.path` override them |

Only inside their own entry:

| Placeholder | Where | Value |
|---|---|---|
| `{confname}` | `config.<key>` | the entry's key (e.g. `custom.ini`) |
| `{unit}`, `{unit_name}` | `systemd.units.<key>` | the key, the resolved unit name |
| `{container}`, `{container_name}` | `docker.containers.<key>` | the key, the resolved container name |
| `{vhost}`, `{vhost_name}` | `nginx.vhosts.<key>` | the key, the resolved vhost name |
| `{pool}`, `{pool_name}`, `{php_version}` | `php_fpm.pools.<key>` | the key, the resolved pool name, the pool's PHP version |
| `{file}` | `svc.tar`, `svc.move`, `svc.version_check` | the downloaded archive in the minion's cache |
| `{binary}` | `svc.version_check` | the first token of `svc.exec` |

Other settings keys are not placeholders: `{svc}` or `{port}` stay as written.

Every name on this page is reserved: a `vars` entry with one of them fails
the render.

## Your own: `vars`

`vars: {key: value}` defines `{key}`, in three layers, the later winning:
`appsvc:vars` (every instance), the preset's `vars`, the instance's `vars`.
Values are strings or numbers and may use other placeholders, `vars` included;
a cycle fails the render, naming the chain.

## Where they can be used

Anywhere in the instance's settings, with one exception: the release lookup
inputs (`svc.version`, `svc.version_resolver`, the GitHub repository) may use
only `vars`, instance identity and grain placeholders. Anything else left in
them fails the render. Bundled presets use the same placeholders.

## What gets expanded

Only a bare `{name}`: one identifier (letters, digits, `_`, `-`) in single
braces, whose name is known. Everything else is left byte for byte, with no
escaping needed and none available:

- an unknown name: `{nosuch}` stays `{nosuch}`, so a typo shows up verbatim
  in the rendered file rather than failing the render;
- a shell variable: `${VAR}`, `${VAR:-x}`;
- doubled braces: `{{name}}`, `{{ jinja }}`, `{name}}`, `{{name}`. Before 0.2,
  `{{`/`}}` were Python format escapes and came out single. Now they stay
  double, so drop any doubling that was only there to escape;
- Python format syntax: `{x[key]}`, `{x.attr}`, `{x:>10}`, `{x!r}`. Use a
  built-in placeholder (`{exec}`, not `{svc[exec]}`) or Salt's Jinja in the
  pillar;
- other braces: JSON, `awk '{print $1}'`, nginx blocks, a shell group
  `{ a; b; }`, a lone `{` or `}`.

Secrets and regexes are no exception: a password (a registry login, an
`environment_file` var, a RabbitMQ user) or a permission regex holding a
known `{name}` is expanded like any other value. Regex quantifiers such as
`{2}` or `{2,3}` are not names and stay.

## Pillar values: `{pillar:a:b:c}`

Reads another formula's pillar; see
[readme.md, "Pillar references"](readme.md#pillar-references).
