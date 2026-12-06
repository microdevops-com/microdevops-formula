# 0018. Version resolution is cached on disk at render time, with a NAT caveat

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: `lib/release.py` (`cached_get_json`), `defaults.yaml`

Resolution runs during rendering, so a many-minion highstate (or repeated
salt-ssh runs) would otherwise hit a fresh API request each time and blow the
unauthenticated GitHub limit (60 req/hr/IP). `cached_get_json` (`lib/release.py`) keeps
a TTL cache under `{cache_dir}/resolve/` (`resolve_cache_ttl`, default
1h, `0` disables). Both settings come from `defaults.yaml`. Render processes
on the same host share the cache. Fresh entries use lock-free reads; an `flock`-guarded, double-checked single refresh on a
cold/expired one; atomic temp+rename writes; and **serve-stale-on-error** so a
GitHub blip or rate-limit serves the last-known value instead of failing the
render. It also makes a whole highstate resolve `latest` to one consistent
version. **Known, accepted unhappy path:** minions that render *locally* behind
a shared NAT egress IP share the rate-limit budget but **not** this filesystem,
so the cache can't help them — use a GitHub token there. (Whether
rendering is host-shared depends on your setup; the cache is best-effort and a
harmless no-op for any render that doesn't share the cache dir.) An optional
top-level `appsvc:github_token` pillar lifts GitHub to 5000 req/hr (sent as a
Bearer header by the github resolver only, never to grafana.com, and kept out
of the cache key) — this is the mitigation for the NAT path.
