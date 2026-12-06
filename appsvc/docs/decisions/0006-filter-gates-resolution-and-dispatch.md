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
