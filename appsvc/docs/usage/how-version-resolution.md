# How versions are resolved: `latest` and resolvers

An instance with `svc` names a version (`svc.version`) and a source URL
template (`svc.source`). appsvc turns that into a concrete release while
rendering, before any state runs. Every key:
[`pillar.example`](../../pillar.example).

## Inputs

The requested version, the resolver name and the GitHub repository can use
`vars`, instance identity and grain placeholders, e.g. `svc.version:
"{release}"` with `vars.release: v1.9.0` pins that release. A lookup input
that still contains another placeholder, such as `{home}`, fails the render.
After the lookup, `{version}`, `{tag}`, `{tag_vstrip}` (and the `_re`
variants for `svc.version_check`) are filled in the asset URL and everywhere
else ([placeholders.md](placeholders.md)).

## Resolvers (`svc.version_resolver`)

- **`github`** (default): turns `version: latest` into a concrete release
  tag using `/releases/latest`, not `/tags` (the tags endpoint isn't sorted
  by date or semver and can return tags never published as releases). A
  concrete version is used as is.
- **`github_versionsort`**: lists the releases and picks the highest
  semver-like tag, for repos whose `/releases/latest` can point at an LTS
  branch.
- **`grafana`**: resolves both `latest` and concrete versions through
  Grafana's API, and fills `svc.source` and `svc.source_hash` itself: the
  archive names contain build IDs that can't be derived from the version.

## When the lookup runs

Every instance is merged and expanded on every apply, but only some are
looked up ([readme.md](readme.md#gating--targeting) for the filter). Take an
exporter with `svc.version: latest` (the latest release is `v1.9.0`) and one
pinned to `v1.8.0`:

| Run | Lookup | `{version}` of the `latest` one | of the pinned one |
|---|---|---|---|
| no filter, or the instance is selected and the block clause names `svc` (or there is none) | yes | `v1.9.0` | `v1.8.0` |
| the instance is not selected by `name:` / `preset:` | no | the text `latest` | `v1.8.0` |
| the instance is selected, the block clause leaves out `svc` | no | left literal; the render fails if any block of the instance uses it ([ADR 0006](../decisions/0006-filter-gates-resolution-and-dispatch.md)) | `v1.8.0` |

An unselected instance runs no blocks, so its values matter only where
another instance reads them: a scrape job it contributes to a selected
vmagent carries `latest` until a full apply
([how-scrape-collection.md](how-scrape-collection.md)).

`grafana` looks up pinned versions too (it fills `svc.source`): unselected,
`svc.source` and `{svc_target}` stay empty; with the block clause leaving out
`svc`, the render fails if any block of the instance uses `{svc_target}`.

## Rate limits and the cache

Responses are cached on the render host under `<cache_dir>/resolve/` (using
`defaults.yaml`'s `cache_dir`, `/var/cache/salt/appsvc`; not an instance
placeholder) for `resolve_cache_ttl` seconds (`defaults.yaml`: 1 hour; `0`
disables), so a
highstate over many minions makes one request per URL and resolves `latest`
to one version. A failed refresh serves the last known value instead of
failing the render.

Unauthenticated GitHub allows 60 requests per hour per IP. Minions that render
locally behind a shared NAT share that budget but not the cache: set
`appsvc:github_token` (5000 per hour; sent only to api.github.com). Why:
[ADR 0018](../decisions/0018-resolution-cache-and-nat.md).

## Re-extracting a release

A resolved version doesn't by itself tell the minion whether the archive is
already installed. `svc.version_check` (a command that succeeds when the
installed binary is that version) or `svc.version_stamp` guards the
re-extract; with neither, the archive is extracted, and the service
restarted, on every apply ([blocks.md](blocks.md), `fetch`).
