# 0002. GitHub release resolvers read releases, not tags

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: `lib/release.py`

GitHub's `/tags` is
unsorted (repo-internal order, not date/semver) and can include tags never
published as downloadable releases. The default `github` resolver uses
`/releases/latest`, which matches GitHub's own latest-release pointer. Repos
with LTS branches can use `github_versionsort`: it lists releases, filters out
prereleases/drafts, strips known suffixes like `-cluster`, and picks the
highest semver-like tag. VictoriaMetrics-family presets use this because
GitHub's latest pointer can target an LTS branch while a higher current
release exists.
