# appsvc

A Salt state that deploys and runs applications and services: several per
host, each described in pillar.

Target systems: Debian-based (apt, systemd), Debian itself first of all.

> **Upstream:** `appsvc` is developed and maintained in
> [github.com/vvrein/appsvc](https://github.com/vvrein/appsvc) and may be
> mirrored or merged as snapshots into other repositories (such as
> `microdevops-formula`). Please submit issues and pull requests upstream.

## What it does, and what it doesn't

appsvc is built to take an application from "the host is ready" to "the code
runs". It works through blocks, each managing its own scope, and the name and
settings of a block say what that scope is: `user`, `sources`, `config`,
`venv`, `systemd`, `docker`, `php_fpm`, `nginx`, `cron`, `logrotate`,
`rabbitmq` and more
([all blocks](docs/usage/blocks.md)).

It doesn't take a bare Linux host to a working environment. Services the
application depends on, such as nginx, PHP, MySQL, RabbitMQ or Docker, come
from other formulas, and must be installed and in a working, manageable state
before appsvc uses them. So do the ACME accounts behind vhost certificates
(the `acme` formula) and the alerting the checker presets report through
(notify_devilry). What appsvc does install is what its own blocks
need: release binaries and scripts downloaded from the internet, language
runtimes (nvm, pyenv) with their build packages, and the packages a Python
venv needs.

## How to use it

1. Look at the bundled presets (`presets/*.yaml`, ready-made instances such
   as `vmagent` or `grafana`). Each ends with the pillar a typical instance
   needs.
2. Or start from `pillar.example`: it lists every setting with its default.
   Copy all of it, or the blocks you need.
3. Set the settings of each block you use.
4. `salt '<minion>' state.apply appsvc test=True`, and read what it would do.
5. The same without `test=True`.

Everything else about using it: [docs/usage/readme.md](docs/usage/readme.md).

## Core ideas

1. **The pillar shape is open to growth.** A new feature arrives as a new
   block (say `syncthing:`) or a new key, next to what exists, instead of
   reshaping it: existing pillar keeps working. When a shape does have to
   change, the render fails and says how to fix it
   ([compatibility](docs/usage/compatibility.md)).
2. **Blocks share what they know.** No `runas: <user>` or `owner: <user>` on
   every entry: blocks take the instance's `user` unless you set one
   explicitly. Blocks know about each other too: `logrotate` rotates the logs
   your `nginx` vhosts and `php_fpm` pools declare, without being configured.
3. **Placeholders instead of Jinja.** Define `vars: {key: value}` and write
   `{key}` in any setting of the instance. Built-in ones come with every
   instance: `{name}`, `{install_dir}`, `{user_name}`, `{home}`, `{version}`
   and more ([placeholders](docs/usage/placeholders.md)). Salt's Jinja still
   works in pillar when you need it.
4. **Presets.** Write an instance template once and reuse it wherever it's
   needed; override it per instance, or for every instance from pillar. That
   keeps data out of code: phpMyAdmin on bare metal and Selenium in Docker
   are two instances, not two states.
5. **Filtering.** Apply only the piece you need: some instances, some blocks
   ([gating & targeting](docs/usage/readme.md#gating--targeting)).

## Further reading

- [docs/usage/](docs/usage/readme.md): using appsvc, and how it does what
  plain Salt states don't.
- [CHANGELOG.md](CHANGELOG.md): what changed, and how to migrate.
- [WHITEPAPER.md](WHITEPAPER.md): how it works inside, for maintainers.
- [docs/decisions/](docs/decisions/): why it works this way, one decision per
  file.
- [Issues](https://github.com/vvrein/appsvc/issues): planned work.
