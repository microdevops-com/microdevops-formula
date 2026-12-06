# 0014. Grafana resolves package source through the API, even for pinned versions

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: `lib/release.py`, `presets/grafana.yaml`

Grafana's versions API exposes stable versions (`13.0.2`), but the package
URL contains an extra build ID segment (`..._26816849631_...`) that is only
present in `/versions/<version>/packages`. Therefore `version_resolver:
grafana` is a package resolver: for `latest`, first pick the newest stable
version; for both `latest` and concrete versions, select the Linux package
matching normalized `osarch`, then fill `source` and `source_hash`. Requiring
users to guess or copy the full URL for pinned versions would make the preset
less correct than the API.

Facts behind it (verified 2026-06-18, from TODO.md item 11):

- `https://grafana.com/api/grafana/versions/latest` returns **404**; it does
  not exist.
- `https://grafana.com/api/grafana/versions` returns `{"items": [...]}`,
  newest first, **including nightly/beta**: filter on
  `channels.stable == true`.
- Version strings have **no leading `v`**.
