"""appsvc lib/release.py

The `svc` path: the fetch target path and "latest" version resolution
(GitHub/Grafana resolvers, resolve cache) - the only module that talks to the network.

Pure Python, no Salt imports: formula modules import it with
`from salt://appsvc/lib/release.py import ...` (one line per import - that is all
the pyobjects renderer parses), and tests load it through tests/conftest.py.
"""

import fcntl
import hashlib
import json
import logging
import math
import os
import re
import tempfile
import time

import requests

from salt://appsvc/lib/core.py import VARS_KEY, deep_format, expand, expansion_scope, first_placeholder, placeholder_paths

log = logging.getLogger(__name__)


# ── fetch ─────────────────────────────────────────────────────────────────────
# Arch-name normalisation, source basenames and the "file" fetch target.


_OSARCH_ALIASES = {"x86_64": "amd64", "aarch64": "arm64"}


def normalize_osarch(osarch):
    """Map uname-style arch names to GOARCH-style names used in most release
    archive filenames (VictoriaMetrics, node_exporter, ...)."""
    return _OSARCH_ALIASES.get(osarch, osarch)


def source_basename(source):
    """Last path segment of a URL or path, with ?query and #fragment stripped."""
    return source.split("#", 1)[0].split("?", 1)[0].rsplit("/", 1)[-1]


def fetch_target(svc, install_dir):
    """Destination path for kind "file": svc["target"] if set, else
    "{install_dir}/{source_basename(source)}". Raises ValueError when the
    source is empty - an empty source is a real preset/pillar bug (grafana's
    intentionally-empty source is filled by its resolver before this runs)."""
    if svc.get("target"):
        return svc["target"]
    source = svc.get("source", "")
    if not source:
        raise ValueError("svc.source is empty; nothing to compute a fetch target from")
    return "{}/{}".format(install_dir.rstrip("/"), source_basename(source))


# ── release ───────────────────────────────────────────────────────────────────
# Version/source resolution. GitHub's default resolver uses /releases/latest
# (NOT /tags — that endpoint is unsorted and can return tags that were never
# published as releases). Repos with LTS release branches can instead use
# github_versionsort, which lists releases and picks the highest semver-like tag
# rather than GitHub's "latest" pointer. Grafana has a separate packages API
# because archive URLs contain build IDs that are not derivable from the version
# alone.


GITHUB_RELEASES_URL = "https://api.github.com/repos/{repo}/releases/latest"
GITHUB_RELEASES_LIST_URL = "https://api.github.com/repos/{repo}/releases?per_page=100&page={page}"
GRAFANA_VERSIONS_URL = "https://grafana.com/api/grafana/versions"
GRAFANA_PACKAGES_URL = "https://grafana.com/api/grafana/versions/{version}/packages"


def _get_json(url, timeout=10, headers=None):
    kwargs = {"timeout": timeout}
    if headers:
        kwargs["headers"] = headers
    response = requests.get(url, **kwargs)
    response.raise_for_status()
    return response.json()


# --- on-disk resolve cache (rate-limit + resilience) --------------------------
#
# Resolution runs at render time. Rendering for many minions on one host (master
# / salt-ssh controller), or repeated salt-ssh runs, would otherwise hit a fresh
# API request every time and blow the unauthenticated GitHub limit (60 req/hr/IP).
# A small TTL'd file cache, shared across render PROCESSES on that host, collapses
# them into one request per URL per TTL, and serves the last-known value if a
# refresh fails (so a GitHub blip / rate-limit doesn't fail the render).
#
# KNOWN UNHAPPY PATH (accepted): minions that render locally behind a shared NAT
# egress IP share the rate-limit budget but NOT this filesystem, so the cache
# can't help them. Use a GitHub token there. See docs/decisions/0018-resolution-cache-and-nat.md.


def _cache_path(cache_dir, url):
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    return os.path.join(cache_dir, "resolve", digest + ".json")


def _read_cache_entry(path):
    """The cache entry at `path`, or None when it is missing, unreadable or
    not shaped {"at": <finite number>, "data": ...}. None is a miss: fetch, and
    never a stale fallback."""
    try:
        with open(path, "r") as handle:
            entry = json.load(handle)
    except (IOError, OSError, ValueError):
        return None
    if not isinstance(entry, dict) or "data" not in entry:
        return None
    at = entry.get("at")
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
        return None
    return entry


def _cache_fresh(entry, ttl):
    return entry is not None and (time.time() - entry["at"]) < ttl


def _atomic_write_json(path, payload):
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp_")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(payload, handle)
        os.rename(tmp, path)  # atomic on POSIX, same filesystem
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class _file_lock:
    """Cross-process advisory lock (flock); auto-released on close/process exit."""

    def __init__(self, path):
        self.path = path
        self.fd = None

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


def cached_get_json(url, cache_dir, ttl, timeout=10, headers=None):
    """JSON GET with an on-disk TTL cache shared across render processes.

    Fast path: a fresh entry is read without locking. On a cold/expired entry an
    flock serializes contenders so only one process makes the real request
    (re-checked after acquiring the lock - someone may have just filled it); the
    result is written atomically. If the refresh fails but a (stale) entry exists,
    the stale value is served rather than failing the render; a failure with no
    cache at all propagates. See the cache-section comment for the NAT caveat.
    """
    path = _cache_path(cache_dir, url)

    entry = _read_cache_entry(path)
    if _cache_fresh(entry, ttl):
        return entry["data"]

    with _file_lock(path + ".lock"):
        entry = _read_cache_entry(path)
        if _cache_fresh(entry, ttl):
            return entry["data"]
        try:
            # headers (e.g. auth) affect the request, not the key: the response
            # for a URL is the same regardless of which token fetched it.
            data = _get_json(url, timeout, headers)
            _atomic_write_json(path, {"at": time.time(), "data": data})
            return data
        except Exception:
            if entry is not None:
                log.warning("appsvc: resolve refresh failed, serving stale cache for %s", url)
                return entry["data"]
            raise


def _get_json_via_context(url, context, headers=None):
    """Fetch JSON, honoring an optional on-disk cache configured in `context`
    (`cache_dir` + `resolve_cache_ttl`). Without a usable cache config, falls back
    to a direct request - so resolvers don't care whether caching is enabled.
    `headers` is the resolver's business (e.g. the GitHub auth header) - kept out
    of the cache key on purpose."""
    cache_dir = context.get("cache_dir")
    ttl = context.get("resolve_cache_ttl", 0)
    if cache_dir and ttl and ttl > 0:
        return cached_get_json(url, cache_dir, ttl, headers=headers)
    return _get_json(url, headers=headers)


def _check_release_input(field, value):
    placeholder = first_placeholder(value)
    if placeholder:
        raise ValueError("{} depends on {}, which is unavailable during release resolution".format(
            field, placeholder))


def repo_from_source(source):
    """Pull 'owner/repo' out of a github.com release/archive URL."""
    parts = source.split("/", 5)
    _check_release_input("svc.source (GitHub repository)", "/".join(parts[:5]))
    return "/".join(parts[3:5])


def repo_url(template, source):
    """Fill a '{repo}' URL template from a release/archive source URL."""
    return template.format(repo=repo_from_source(source))


def latest_from_release(body, strip=("-cluster",)):
    """GitHub /releases/latest response body -> tag name, with known
    non-version suffixes (e.g. VictoriaMetrics' '-cluster' builds) stripped."""
    tag = body["tag_name"]
    for suffix in strip:
        tag = tag.replace(suffix, "")
    return tag


def _github_headers(context):
    token = (context or {}).get("github_token")
    return {"Authorization": "Bearer {}".format(token)} if token else None


def _version_key(tag, strip=("-cluster",)):
    for suffix in strip:
        tag = tag.replace(suffix, "")
    numbers = re.findall(r"\d+", tag.lstrip("v"))
    return tuple(int(part) for part in numbers) if numbers else None


def github_latest(svc, context=None):
    """Latest published GitHub release tag (e.g. 'v1.50.0'); strips -cluster.
    Resolves only `version: latest`, and needs a source URL to derive the repo;
    returns None (nothing to resolve) otherwise. An optional `github_token` in
    context is sent as a Bearer auth header (lifts the 60->5000 req/hr limit) -
    GitHub only, never to other resolvers' endpoints."""
    if svc.get("version") != "latest" or "source" not in svc:
        return None
    context = context or {}
    headers = _github_headers(context)
    body = _get_json_via_context(repo_url(GITHUB_RELEASES_URL, svc["source"]), context, headers)
    return {"version": latest_from_release(body)}


def github_versionsort_latest(svc, context=None):
    """Highest semver-like published GitHub release tag.

    Use for repos whose GitHub "latest" pointer can point at an LTS branch. This
    still reads releases, not tags, so it ignores repo tags that were never
    published as downloadable releases.
    """
    if svc.get("version") != "latest" or "source" not in svc:
        return None

    context = context or {}
    headers = _github_headers(context)
    repo = repo_from_source(svc["source"])
    template = GITHUB_RELEASES_LIST_URL.replace("{repo}", repo)
    candidates = []
    page = 1
    while True:
        releases = _get_json_via_context(template.format(page=page), context, headers)
        for release in releases:
            if release.get("draft") or release.get("prerelease"):
                continue
            tag = latest_from_release(release)
            key = _version_key(tag, strip=())
            if key is not None:
                candidates.append((key, tag))
        if len(releases) < 100:
            break
        page += 1

    if not candidates:
        raise RuntimeError("no version-like GitHub releases found for {}".format(repo))
    return {"version": max(candidates, key=lambda item: item[0])[1]}


def _grafana_download_url(package):
    for link in package.get("links", []):
        if link.get("rel") == "download":
            return link.get("href")
    return package.get("url")


def grafana_latest(svc, context=None):
    """Resolve Grafana to a concrete stable version and API-provided tarball URL.

    grafana.com/api/grafana/versions is newest-first but includes nightly/beta,
    so `latest` filters channels.stable. Archive URLs include a build-id segment
    that is only exposed by /versions/<version>/packages, so concrete versions
    also go through the packages API. Returns None only when a concrete version
    already has a source filled (nothing left to resolve).
    """
    if svc.get("version") != "latest" and svc.get("source"):
        return None

    context = context or {}
    osarch = context.get("osarch")
    if not osarch:
        raise ValueError("grafana version_resolver requires osarch in context")

    version = svc.get("version")
    if version == "latest":
        version = None
        for item in _get_json_via_context(GRAFANA_VERSIONS_URL, context).get("items", []):
            if item.get("channels", {}).get("stable"):
                version = item["version"]
                break
        if not version:
            raise RuntimeError("no stable grafana version found in versions API")

    packages_url = GRAFANA_PACKAGES_URL.format(version=version)
    for package in _get_json_via_context(packages_url, context).get("items", []):
        if package.get("os") == "linux" and package.get("arch") == osarch:
            source = _grafana_download_url(package)
            if not source:
                raise RuntimeError("grafana package has no download URL: {}".format(version))
            resolved = {"version": version, "source": source}
            if package.get("sha256"):
                resolved["source_hash"] = "sha256={}".format(package["sha256"])
            return resolved

    raise RuntimeError("no grafana linux package found for arch {!r} and version {!r}".format(osarch, version))


VERSION_RESOLVERS = {
    "github": github_latest,
    "github_versionsort": github_versionsort_latest,
    "grafana": grafana_latest,
}


def resolve_latest(svc_settings, resolver_name, context=None):
    """Dispatch to the named resolver and apply its settings patch.

    Each resolver owns its own "is there anything to resolve?" decision and
    returns None when there isn't — so this stays free of per-resolver special
    cases. Returns a new dict (with `version`/`tag` and any source/source_hash
    the resolver supplied) when a patch is applied, else svc_settings unchanged.
    """
    resolver = VERSION_RESOLVERS.get(resolver_name)
    if resolver is None:
        raise ValueError("unknown version_resolver: {!r}".format(resolver_name))

    patch = resolver(svc_settings, context or {})
    if not patch:
        return svc_settings

    resolved = dict(svc_settings)
    resolved.update(patch)
    resolved["tag"] = resolved["version"]
    return resolved


def version_regex(text):
    """A bash `[[ ... =~ ]]` regex (unquoted) matching `text` exactly as a
    version inside a binary's version output: every non-alphanumeric char
    escaped (a `.` is a dot, not any char) and bounded by anything but a digit
    or a dot, so 1.2.3 matches "version 1.2.3 (" and "tags-v1.2.3-0" but not
    1.2.30, 11.2.3 or 1.2.3.4. A `v` before it is allowed."""
    escaped = "".join(c if c.isalnum() else "\\" + c for c in text)
    return "(^|[^0-9.])" + escaped + "($|[^0-9.])"


# The placeholders phase 1 fills from the svc release.
RELEASE_PLACEHOLDERS = ("version", "tag", "tag_vstrip", "tag_re", "tag_vstrip_re")
# The svc keys only the svc block (blocks/fetch.py) reads: a release placeholder
# left unresolved in them is harmless while that block doesn't run.
FETCH_ONLY_SVC_KEYS = ("version", "tag", "version_resolver", "source", "source_hash", "target", "kind",
                       "mode", "executable", "tar", "version_check", "version_stamp", "move", "data_dirs")


def expand_release_phase(settings, identity, context=None, defer_latest=False):
    """Resolve selection inputs, then expand settings with the resulting release identity.
    A filtered-out instance gets no resolver context and skips the lookup.

    defer_latest: the lookup is skipped because the svc block won't run (a block
    filter without svc, ADR 0006). An unresolved `latest` then leaves the release
    placeholders literal instead of filling them with "latest", so
    check_release_deferred can fail the render if a running block uses them."""
    svc = settings.get("svc") or {}
    if svc:
        early = expansion_scope(settings, identity)
        svc = dict(svc)
        for key in ("version", "version_resolver", "source", "tag"):
            if key in svc:
                svc[key] = deep_format(svc[key], early)
        explicit_tag = svc.get("tag")
        if "version" in svc and isinstance(explicit_tag, str) and not first_placeholder(explicit_tag):
            tag_scope = {"tag": explicit_tag, "tag_vstrip": explicit_tag.lstrip("v")}
            svc["version"] = deep_format(svc["version"], tag_scope)
        _check_release_input("svc.version", svc.get("version"))
        if context is not None and "source" in svc:
            resolver = svc.get("version_resolver", "github")
            _check_release_input("svc.version_resolver", resolver)
            svc = resolve_latest(svc, resolver, context)
        settings = dict(settings, svc=svc)

    version = svc.get("version", "")
    tag = deep_format(svc.get("tag", version), {"version": version})
    _check_release_input("svc.tag", tag)
    if defer_latest and version == "latest" and "source" in svc:
        scope = dict(identity)
    else:
        scope = dict(identity, version=version, tag=tag, tag_vstrip=tag.lstrip("v"),
                     tag_re=version_regex(tag), tag_vstrip_re=version_regex(tag.lstrip("v")))
    return expand(settings, scope), scope


def check_release_deferred(settings, instance_name):
    """Raise if expanded `settings` still hold a release placeholder outside
    the vars and the fetch-only svc keys: expand_release_phase deferred a
    `latest` lookup (or build_plan left {svc_target} of a resolver-filled
    source literal), and a block would render it unresolved."""
    found = []
    for key, value in settings.items():
        if key == VARS_KEY:
            continue
        if key == "svc" and isinstance(value, dict):
            value = {k: v for k, v in value.items() if k not in FETCH_ONLY_SVC_KEYS}
        found += placeholder_paths(value, RELEASE_PLACEHOLDERS + ("svc_target",), key)
    if found:
        raise ValueError(
            "appsvc:instances:{}: the block filter leaves out svc, so the release is not resolved, "
            "but {} use{} a release placeholder ({}) - add svc to the filter's block clause".format(
                instance_name, ", ".join(found), "s" if len(found) == 1 else "",
                ", ".join("{" + name + "}" for name in RELEASE_PLACEHOLDERS + ("svc_target",))))
