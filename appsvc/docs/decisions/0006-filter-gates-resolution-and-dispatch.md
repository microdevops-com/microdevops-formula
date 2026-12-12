# 0006. `appsvc:filter` gates resolution and dispatch, never merge/format

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: `lib/core.py` (`parse_filter`, `select_instances`), `lib/build.py`

An
operator-typed selector string (`"name: vm* *gra*; preset: exporter*"`,
semicolon clauses, union semantics, `fnmatch` globs) scopes a `state.apply` to
a subset of instances. It is intentionally a small **string DSL**, not
structured pillar, because it is typed by hand on the CLI where nested
`{"":{"":[""]}}` is error-prone; `parse_filter` hardens it (`split(":", 1)`,
fail loud on unknown key / empty globs). Pass 1 still merges **and formats**
every instance so `collect_scrape_jobs` sees them all expanded — the filter
gates only the `latest` resolution (the one network step) and the pass-2
`dispatch`. This is **manual scoping, not change detection**: filtering to a
new exporter won't refresh vmagent's scrape config until vmagent is also in
scope.

## Amendment (2026-12-09): a block clause without `svc` skips the lookup

A `block:` clause that doesn't name `svc` skips the `latest` lookup for every
instance, selected or not. Before, `block: rabbitmq` still asked GitHub for
the release of every instance with `version: latest`, and nothing used the
answer. With no block clause, or one that names `svc`, the selected instances
are looked up as before.

The release isn't only the fetch's business: `{version}`, `{tag}`,
`{tag_vstrip}`, `{tag_re}` and `{tag_vstrip_re}` (and `{svc_target}`, built
from `svc.source`) can appear in any block. So a skipped lookup leaves these
placeholders literal instead of filling them with `latest`, and
`check_release_deferred` (`lib/release.py`) fails the render if any remain
outside `vars` and the svc keys only the fetch reads (`FETCH_ONLY_SVC_KEYS`).
The error names the paths and says to add `svc` to the block clause. The
github resolvers never look up a pinned version, so it is unaffected;
grafana's does (next paragraph). No shipped preset uses
the release outside those keys; a test renders each of them under a
non-svc block clause.

A source the resolver fills (grafana's is empty in the preset, for pinned
versions too) has no `{svc_target}` until the lookup runs. With the lookup
skipped it stays literal as well, and the same check catches a block that
uses it; before, it became an empty string (review #1, M9).

Rejected: resolving such an instance anyway. That's a hidden exception to
the rule, and the operator who filtered by block didn't ask for it.
