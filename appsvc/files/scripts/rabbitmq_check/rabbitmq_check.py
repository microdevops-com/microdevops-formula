#!/usr/bin/env python3
"""RabbitMQ queue checker daemon.

Polls the management HTTP API (`GET /api/queues`, one call for every vhost)
and reports queues that break a rule to notify_devilry (and thus alerta): a
backlog of ready or unacknowledged messages, or a backlog nobody consumes.

The API endpoint: `rabbitmq.url: auto` (default) tries `rabbitmq.auto_urls`
in order on start - https://127.0.0.1:15672 with TLS verification off, then
http://127.0.0.1:15672. It keeps the first candidate whose authenticated
`GET /api/overview` returns `management_version`. When none does, it keeps the
first one that refused the credentials with 401/403 (an endpoint that is
probably right; the API alert then reports the credentials). When no
candidate did either, it sends a `fatal` "can't connect" alert, waits
`reporting.connect_retry` (300s) and exits 1 for systemd to restart it. An
explicit URL is used as is, TLS verified, without probing.

One alert per offending queue (resource `<fqdn>:rabbitmq:v(<vhost>)/q(<queue>)`),
sent when it starts or changes severity and refreshed every heartbeat while it
lasts, always with the current counts; its `datetime` is when the queue was
first seen breaking a rule. An ok follows once the queue has been clean for
`recovery_hold` (or is gone). Open queue alerts are saved next to the restart
state, so a restart keeps them. The API itself is one more resource
(`<fqdn>:rabbitmq:api`): its ok is the checker's liveness heartbeat, its error
says the checker can't see the queues (queue alerts then keep their last state
rather than flapping to ok). Queues listed without message counts in two polls
in a row (a new queue has none for a few seconds) raise one
`<fqdn>:rabbitmq:statistics` alert for the checker; their open alerts stay open.
Alerts are handed to notify_devilry once; delivering them is its job.

Rules (config `check.rules`) are matched per queue, first match wins; `vhost`
and `queue` are regexes over the whole name (default: anything). A rule sets
buckets `<metric>_<severity>: N` - the key suffix is the alerta severity name:

    ready_<sev>         messages_ready >= N
    unacked_<sev>       messages_unacknowledged >= N
    no_consumers_<sev>  consumers == 0 and messages_ready >= N

or `ignore: true` to skip matching queues. The most severe bucket met (by
`alert.severity_order`) decides the alert's severity.

The unit restarts it forever (StartLimitIntervalSec=0); a crash loop is
detected here from a state file ($STATE_DIRECTORY) and alerted first thing on
start - the same mechanism as redis_check.py. Only stdlib is imported at
module level, so a broken venv (yaml missing) still gets that alert out.
"""

import argparse
import asyncio
import base64
import http.client
import ipaddress
import json
import logging
import math
import os
import re
import signal
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import suppress
from datetime import datetime, timezone


ORIGIN = "rabbitmq_check.py"
NOTIFY_TIMEOUT = 30
LOG = logging.getLogger("rabbitmq_check")
METRICS = ("ready", "unacked", "no_consumers")
_BUCKET = re.compile(r"(ready|unacked|no_consumers)_([a-z]+)")
QUEUE_METRICS = ("messages_ready", "messages_unacknowledged", "consumers")
QUEUE_COLUMNS = ",".join(("name", "vhost") + QUEUE_METRICS)
# A queue without these can't be judged (statistics off, or not collected yet).
# consumers is not one of them: it is null for some queue types/states, which
# only disables no_consumers.
COUNT_FIELDS = ("messages_ready", "messages_unacknowledged")

DEFAULTS = {
    "rabbitmq": {
        "url": "auto",
        # url: auto - tried in order on start, TLS verification off.
        "auto_urls": ["https://127.0.0.1:15672", "http://127.0.0.1:15672"],
        "user": "guest",
        "password": "guest",
        "timeout": 10.0,
    },
    "check": {
        "interval": 60.0,
        # First matching rule wins; a pillar list replaces this one wholesale.
        "rules": [
            {"vhost": ".*", "queue": ".*", "ready_warning": 10000, "ready_critical": 100000},
        ],
    },
    "reporting": {
        "heartbeat_interval": 900.0,
        "recovery_hold": 300.0,
        # Restart-loop detection, as in redis_check.py.
        "restart_loop_max": 5,
        "restart_loop_window": 900.0,
        "restart_loop_resend": 900.0,
        "restart_loop_healthy": 900.0,
        "report_interval": 10.0,    # retry cadence of a restart-loop ok
        # Wait this long after failed auto discovery before exiting.
        "connect_retry": 300.0,
    },
    "alert": {
        "service": "rabbitmq",
        "environment": "prod",
        "client": None,
        "group": None,              # default: this host's fqdn
        "resource_prefix": None,    # default: "{fqdn}:rabbitmq"
        "ok_severity": "ok",
        "api_error_severity": "critical",
        "stats_missing_severity": "warning",    # queues listed without message counts
        "connect_severity": "fatal",    # url: auto found no endpoint on start
        "timeout": 1800,            # alerta auto-clear; keep > heartbeat_interval
        "restart_loop_severity": "critical",
        # Most severe first; decides between buckets of different metrics.
        "severity_order": ["fatal", "security", "critical", "major", "minor", "warning",
                           "indeterminate", "informational", "debug"],
    },
    "ops": {
        "notify_devilry_path": "/opt/sysadmws/notify_devilry/notify_devilry.py",
        "log_file": None,
        "log_level": "INFO",
        "state_file": None,         # default $STATE_DIRECTORY/restart_state.json
    },
}


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
def deep_merge(base: dict, override: dict) -> dict:
    result = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def load_config(path: str) -> dict:
    import yaml  # lazily: see the module docstring

    config = {section: dict(values) for section, values in DEFAULTS.items()}
    if path and os.path.exists(path):
        with open(path, "r") as handle:
            loaded = yaml.safe_load(handle) or {}
        config = deep_merge(config, loaded)
    return config


def _url_problem(value):
    """Why `value` is no usable http(s) API URL, or None. Offline: the parse
    the client does, so --check-config catches a port it could never use."""
    if not isinstance(value, str):
        return "must be an http(s):// URL, got {!r}".format(value)
    parsed = urllib.parse.urlsplit(value)
    # userinfo (if any) hidden: the message lands in logs
    label = value.replace(parsed.netloc, parsed.netloc.rpartition("@")[2]) if "@" in parsed.netloc else value
    if "@" in parsed.netloc:
        return "must not hold a user name or password (use rabbitmq.user and rabbitmq.password): " \
               "{!r}".format(label)
    if parsed.scheme not in ("http", "https"):
        return "must be an http(s):// URL, got {!r}".format(label)
    if not parsed.hostname:
        return "no hostname in {!r}".format(label)
    try:
        parsed.port                      # non-numeric or out of 0-65535 raises
    except ValueError:
        return "invalid port in {!r}".format(label)
    return None


def _finite(value, positive: bool) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and \
        math.isfinite(value) and (value > 0 if positive else value >= 0)


def validate_config(config: dict) -> list:
    """The compiled check.rules, or ValueError naming every bad setting. The
    daemon, --once and --check-config all run it; it makes no requests."""
    errors = [section + ": must be a mapping" for section in DEFAULTS
              if not isinstance(config.get(section), dict)]
    if errors:
        raise ValueError("; ".join(errors))
    api = config["rabbitmq"]
    if api["url"] != "auto":
        problem = _url_problem(api["url"])
        if problem:
            errors.append("rabbitmq.url: must be auto or a usable URL: " + problem)
    elif not (isinstance(api["auto_urls"], list) and api["auto_urls"]):
        errors.append("rabbitmq.auto_urls: must be a non-empty list of http(s):// URLs")
    else:
        for index, url in enumerate(api["auto_urls"]):
            problem = _url_problem(url)
            if problem:
                errors.append("rabbitmq.auto_urls[{}]: {}".format(index, problem))
    for key in ("user", "password"):
        if not isinstance(api[key], str):
            errors.append("rabbitmq.{}: must be a string".format(key))
    for section, key in (("rabbitmq", "timeout"), ("check", "interval")):
        if not _finite(config[section][key], positive=True):
            errors.append("{}.{}: must be a number > 0".format(section, key))
    for key, value in config["reporting"].items():
        if key in DEFAULTS["reporting"] and not _finite(value, positive=False):
            errors.append("reporting.{}: must be a number >= 0".format(key))
    try:
        rules = compile_rules(config)
    except ValueError as exc:
        errors.append(str(exc))
    if errors:
        raise ValueError("; ".join(errors))
    return rules


def compile_rules(config: dict) -> list:
    """check.rules -> [{"vhost": re, "queue": re, "ignore": bool,
    "buckets": {metric: [(threshold, severity), ...] most severe first}}].
    Within a metric, thresholds must increase with severity."""
    order = config["alert"]["severity_order"]
    rules = config["check"]["rules"]
    if not isinstance(rules, list):
        raise ValueError("check.rules must be a list")
    compiled = []
    for index, rule in enumerate(rules):
        where = "check.rules[{}]".format(index)
        if not isinstance(rule, dict):
            raise ValueError("{}: must be a mapping".format(where))
        ignore = rule.get("ignore", False)
        if not isinstance(ignore, bool):
            raise ValueError("{}.ignore: must be a boolean".format(where))
        entry = {"ignore": ignore, "buckets": {m: [] for m in METRICS}}
        for key in ("vhost", "queue"):
            try:
                entry[key] = re.compile(str(rule.get(key, ".*")))
            except re.error as exc:
                raise ValueError("{}.{}: bad regex: {}".format(where, key, exc)) from None
        for key, value in rule.items():
            if key in ("vhost", "queue", "ignore"):
                continue
            match = _BUCKET.fullmatch(str(key))
            if not match:
                raise ValueError("{}: unknown key {!r} (expected vhost, queue, ignore or "
                                 "<{}>_<severity>)".format(where, key, "|".join(METRICS)))
            if value is None:
                continue        # bucket disabled
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError("{}.{}: must be a number or null, got {!r}".format(where, key, value))
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("{}.{}: threshold must be finite".format(where, key))
            if match[2] not in order:
                raise ValueError("{}.{}: severity {!r} is not in alert.severity_order".format(
                    where, key, match[2]))
            entry["buckets"][match[1]].append((value, match[2]))
        for metric, buckets in entry["buckets"].items():
            buckets.sort(key=lambda bucket: order.index(bucket[1]))
            for (higher, severe), (lower, mild) in zip(buckets, buckets[1:]):
                if higher <= lower:
                    raise ValueError("{}.{}_{}: threshold must be greater than {}_{}".format(
                        where, metric, severe, metric, mild))
        compiled.append(entry)
    return compiled


def sanitized(config: dict) -> dict:
    return deep_merge(config, {"rabbitmq": {"password": "***"}})


def wall_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S %z UTC")


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #
class ApiError(Exception):
    def __init__(self, reason: str, detail: str, tried=None):
        super().__init__(detail)
        self.tried = tried or []    # connect_error: "<url>: <error>" per candidate
        self.reason = reason    # auth_error | http_error | conn_error | bad_response | connect_error


class Endpoint:
    """The API base URL and the TLS context to reach it with (None: default,
    verified)."""

    def __init__(self, url: str, context=None):
        self.url, self.context = url.rstrip("/"), context


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would resend the Authorization header to wherever it points
    (urllib keeps it, even to another host): a 3xx is an http_error instead."""

    def redirect_request(self, *args, **kwargs):
        return None


def is_loopback(url: str) -> bool:
    host = urllib.parse.urlsplit(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def unverified_context():
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def _fetch_json(config: dict, endpoint: Endpoint, path: str):
    api = config["rabbitmq"]
    token = base64.b64encode("{}:{}".format(api["user"], api["password"]).encode()).decode()
    request = urllib.request.Request(endpoint.url + path, headers={
        "Accept": "application/json", "Authorization": "Basic " + token,
    })
    try:
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=endpoint.context), NoRedirect())
        with opener.open(request, timeout=float(api["timeout"])) as response:
            body = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ApiError("auth_error", "HTTP {} from the management API".format(exc.code)) from None
        raise ApiError("http_error", "HTTP {} from the management API".format(exc.code)) from None
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        # HTTPException: e.g. plain HTTP answered by a TLS listener (BadStatusLine).
        raise ApiError("conn_error", "{}: {}".format(
            type(exc).__name__, getattr(exc, "reason", exc))) from None
    try:
        return json.loads(body)
    except ValueError as exc:
        raise ApiError("bad_response", "not JSON: {}".format(exc)) from None


def fetch_queues(config: dict, endpoint: Endpoint) -> list:
    """Every queue of every vhost, only the columns the rules use (blocking)."""
    queues = _fetch_json(config, endpoint, "/api/queues?columns=" + QUEUE_COLUMNS)
    if not isinstance(queues, list):
        raise ApiError("bad_response", "expected a list of queues")
    for index, queue in enumerate(queues):
        if not isinstance(queue, dict) or not all(isinstance(queue.get(key), str) for key in ("vhost", "name")):
            raise ApiError("bad_response", "invalid queue identity at row {}".format(index))
    return queues


def find_endpoint(config: dict):
    """(endpoint, None) - the configured URL, or for url: auto the first of
    auto_urls whose /api/overview returns management_version, else the first
    that refused the credentials (401/403); else (None,
    ApiError("connect_error")) naming what each candidate failed with
    (blocking)."""
    api = config["rabbitmq"]
    if api["url"] != "auto":
        return Endpoint(api["url"]), None
    failures, refused = [], None
    for url in api["auto_urls"]:
        # A loopback listener's certificate names no host it could match;
        # anywhere else the certificate is verified as for a configured URL.
        endpoint = Endpoint(url, unverified_context() if url.startswith("https:") and is_loopback(url) else None)
        try:
            overview = _fetch_json(config, endpoint, "/api/overview")
            if not isinstance(overview, dict) or "management_version" not in overview:
                raise ApiError("bad_response", "/api/overview response lacks management_version")
        except ApiError as error:
            failures.append("{}: {}".format(url, error))
            if error.reason == "auth_error" and refused is None:
                refused = endpoint
            continue
        LOG.info("management API at %s", endpoint.url)
        return endpoint, None
    if refused is not None:
        # Nothing verified, but one refused the credentials: report the
        # credentials through the API alert rather than "can't connect".
        LOG.warning("management API at %s (refused the credentials; tried: %s)",
                    refused.url, "; ".join(failures))
        return refused, None
    return None, ApiError("connect_error", "can't connect to RabbitMQ management API ({})".format(
        "; ".join(failures)), tried=failures)


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #
def _count(queue: dict, key: str):
    value = queue.get(key)
    return value if type(value) is int and value >= 0 else None


def evaluate(queue: dict, rules: list, order: list):
    """None when the queue is fine (or ignored / unmatched), else
    (severity, [(metric, value, threshold, severity), ...]) with the most
    severe matching bucket per metric, sorted by configured severity."""
    vhost, name = str(queue.get("vhost", "")), str(queue.get("name", ""))
    for rule in rules:
        if rule["vhost"].fullmatch(vhost) and rule["queue"].fullmatch(name):
            break
    else:
        return None
    if rule["ignore"]:
        return None
    ready = _count(queue, "messages_ready")
    values = {
        "ready": ready,
        "unacked": _count(queue, "messages_unacknowledged"),
        # consumers is null for some queue types/states: only a reported 0 counts.
        "no_consumers": ready if _count(queue, "consumers") == 0 else None,
    }
    hits = []
    for metric in METRICS:
        value = values[metric]
        if value is None:
            continue
        for threshold, severity in rule["buckets"][metric]:
            if value >= threshold:
                hits.append((metric, value, threshold, severity))
                break
    if not hits:
        return None
    hits.sort(key=lambda hit: order.index(hit[3]))
    return hits[0][3], hits


# --------------------------------------------------------------------------- #
# Alerts
# --------------------------------------------------------------------------- #
METRIC_TEXT = {"ready": "ready", "unacked": "unacked", "no_consumers": "ready, no consumers"}


def _base_alert(config: dict, resource: str, event_wall: str) -> dict:
    alert_cfg = config["alert"]
    fqdn = socket.getfqdn()
    prefix = alert_cfg["resource_prefix"] or "{}:rabbitmq".format(fqdn)
    alert = {
        "service": alert_cfg["service"],
        "resource": "{}:{}".format(prefix, resource),
        "environment": alert_cfg["environment"],
        "group": alert_cfg["group"] or fqdn,
        "origin": ORIGIN,
        "type": "sysadmws-utils",
        "attributes": {"datetime": event_wall, "api-url": config["rabbitmq"].get("endpoint")
                       or config["rabbitmq"]["url"]},
    }
    if alert_cfg.get("client"):
        alert["client"] = alert_cfg["client"]
    if alert_cfg.get("timeout") is not None:
        alert["timeout"] = alert_cfg["timeout"]
    return alert


def build_queue_alert(config: dict, key: tuple, finding, queue: dict, event_wall: str) -> dict:
    """finding: (severity, hits) for a bad queue, None for its ok."""
    vhost, name = key
    resource = "v({})/q({})".format(urllib.parse.quote(vhost), urllib.parse.quote(name))
    alert = _base_alert(config, resource, event_wall)
    alert["attributes"].update({
        "vhost": vhost, "queue": name,
        "messages-ready": _count(queue, "messages_ready"),
        "messages-unacked": _count(queue, "messages_unacknowledged"),
        "consumers": _count(queue, "consumers"),
        "violations": [],
    })
    if finding is None:
        alert.update({"severity": config["alert"]["ok_severity"], "event": "rabbitmq_check_queue_ok",
                      "value": "ok", "text": "RabbitMQ queue ok",
                      "correlate": ["rabbitmq_check_queue"]})
        return alert
    severity, hits = finding
    alert["attributes"]["violations"] = [
        "{} {} >= {:g} ({})".format(METRIC_TEXT[m], v, t, s) for m, v, t, s in hits
    ]
    metric, value, threshold, _ = hits[0]
    alert.update({
        "severity": severity,
        "event": "rabbitmq_check_queue",
        "value": "{} {} >= {:g}".format(METRIC_TEXT[metric], value, threshold),
        "text": "RabbitMQ queue {}/{}: {}".format(
            vhost, name, "backlog without consumers" if metric == "no_consumers"
            else "{} messages backlog".format(METRIC_TEXT[metric])),
        "correlate": ["rabbitmq_check_queue_ok"],
    })
    return alert


def build_api_alert(config: dict, error, event_wall: str) -> dict:
    """error: ApiError, or None for the api ok (the liveness heartbeat)."""
    alert = _base_alert(config, "api", event_wall)
    alert["attributes"].update({"reason": error.reason if error else None,
                               "tried": error.tried if error else []})
    if error is None:
        alert.update({"severity": config["alert"]["ok_severity"], "event": "rabbitmq_check_api_ok",
                      "value": "ok", "text": "RabbitMQ management API ok",
                      "correlate": ["rabbitmq_check_api_error"]})
    else:
        severity = config["alert"]["connect_severity" if error.reason == "connect_error"
                                   else "api_error_severity"]
        text = "Can't connect to RabbitMQ management API" if error.reason == "connect_error" \
            else "RabbitMQ management API: {}".format(error)
        alert.update({"severity": severity,
                      "event": "rabbitmq_check_api_error", "value": error.reason,
                      "text": text,
                      "correlate": ["rabbitmq_check_api_ok"]})
    return alert


def build_stats_alert(config: dict, missing: set, affected: int) -> dict:
    """One per checker: the API answers, but `affected` queues come without
    the message counts in `missing` (an ok when that is over)."""
    alert_cfg = config["alert"]
    alert = _base_alert(config, "statistics", wall_now())
    event = "rabbitmq_check_stats_missing"
    ok_event = "rabbitmq_check_stats_ok"
    alert.update(
        severity=alert_cfg["stats_missing_severity"] if missing else alert_cfg["ok_severity"],
        event=event if missing else ok_event,
        value=str(affected) if missing else "ok",
        text="RabbitMQ queue statistics unavailable" if missing else "RabbitMQ queue statistics available",
        correlate=[ok_event if missing else event],
    )
    alert["attributes"].update({"missing-metrics": sorted(missing), "affected-queues": affected})
    return alert


async def send_alert(config: dict, alert: dict, print_only: bool) -> bool:
    payload = json.dumps(alert, ensure_ascii=False)
    if print_only:
        print(payload, flush=True)
        LOG.info("alert (print-only) severity=%s event=%s resource=%s value=%s",
                 alert["severity"], alert["event"], alert["resource"], alert.get("value"))
        return True

    path = config["ops"]["notify_devilry_path"]
    try:
        proc = await asyncio.create_subprocess_exec(
            path,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(input=payload.encode()),
                                               timeout=NOTIFY_TIMEOUT)
        finally:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
                await proc.communicate()
    except (OSError, asyncio.TimeoutError) as exc:
        LOG.error("notify_devilry (%s) failed: %s: %s", path, type(exc).__name__, exc)
        return False
    if proc.returncode != 0:
        LOG.error("notify_devilry exit=%s stderr=%s",
                  proc.returncode, (stderr or b"").decode(errors="replace"))
        return False
    LOG.info("sent severity=%s event=%s resource=%s value=%s",
             alert["severity"], alert["event"], alert["resource"], alert.get("value"))
    return True


# --------------------------------------------------------------------------- #
# Checker
# --------------------------------------------------------------------------- #
class Tracker:
    """Alert state for the API, the queue statistics and every queue that
    breaks a rule. A transition (alert, recovery, gone, stats, API) counts as
    done only once send_alert reports delivery; a failed send is logged and
    the next poll retries it.

    A queue enters when it first breaks a rule (`first_seen`, kept through
    severity changes) and leaves with its ok, sent once it has been clean for
    recovery_hold or is gone. Every alert carries the current poll's counts.
    A severity change is sent at once; otherwise the alert is refreshed every
    heartbeat_interval. Only the identities and timestamps are saved
    (`state_path`), so a restart keeps first_seen and the hold and resends
    every open alert on its first poll."""

    def __init__(self, config: dict, print_only: bool, state_path=None):
        self.config, self.print_only = config, print_only
        self.heartbeat = float(config["reporting"]["heartbeat_interval"])
        self.hold = float(config["reporting"]["recovery_hold"])
        self.state_path = state_path
        # (vhost, name) -> {"first_seen", "last_bad", "severity", "sent_at", "alert"};
        # severity/sent_at: what was last sent (None after a restart).
        self.queues = load_queue_state(state_path) if state_path else {}
        self.saved = None
        self.uncounted = set()      # queues listed without counts by the previous poll
        self.api = {"error": None, "wall": None, "sent": None, "sent_at": None}
        # sent: None until the first stats alert of this process. Not saved:
        # a warning sent before a restart may still be open in Alerta, so the
        # first settled poll sends a baseline (see queues_result).
        self.stats = {"sent": None, "sent_at": None}

    async def _send(self, alert):
        return await send_alert(self.config, alert, self.print_only)

    def _heartbeat_due(self, entry, now):
        sent_at = entry["sent_at"]
        return sent_at is None or now < sent_at or now - sent_at >= self.heartbeat

    def _due(self, entry, sent_key, now):
        sent_at = entry["sent_at"]
        return entry["sent"] != sent_key or sent_at is None or now < sent_at or \
            now - sent_at >= self.heartbeat

    async def api_result(self, error, now):
        entry = self.api
        if (error is None) != (entry["error"] is None) or \
                (error is not None and error.reason != entry["error"].reason):
            entry["wall"] = wall_now()
        entry["error"] = error
        sent_key = None if error is None else error.reason
        if self._due(entry, sent_key, now):
            if await self._send(build_api_alert(self.config, error, entry["wall"] or wall_now())):
                entry.update(sent=sent_key, sent_at=now)

    async def queues_result(self, queues: list, rules: list, now: float):
        """One poll. `now` is wall-clock seconds (it is saved across restarts)."""
        order = self.config["alert"]["severity_order"]
        samples = {(queue["vhost"], queue["name"]): queue for queue in queues}
        missing, uncounted = set(), set()
        for key in sorted(set(self.queues) | set(samples)):
            queue, entry = samples.get(key), self.queues.get(key)
            if queue is None:                           # gone: nothing left to alert on
                # Kept until delivered: the next poll finds it gone again and resends.
                if await self._send(build_queue_alert(self.config, key, None, {}, wall_now())):
                    del self.queues[key]
                continue
            finding = evaluate(queue, rules, order)
            unknown = {field for field in COUNT_FIELDS if _count(queue, field) is None}
            if unknown:
                # A queue created moments ago has no counts until the broker's
                # next stats collection (seconds), so only a queue without
                # counts in two polls in a row joins the stats alert.
                uncounted.add(key)
                if key in self.uncounted:
                    missing |= unknown
                # Partial counts: a breach they show is real, but they can't
                # prove a recovery or a lower severity. An open alert stays
                # open and keeps its heartbeat with the last alert sent.
                if entry is not None and (finding is None or (
                        entry["severity"] is not None
                        and order.index(finding[0]) > order.index(entry["severity"]))):
                    entry["last_bad"] = now
                    if entry.get("alert") is not None and self._heartbeat_due(entry, now):
                        if await self._send(entry["alert"]):
                            entry["sent_at"] = now
                    continue
                if finding is None:
                    continue
            if finding is not None:
                if entry is None:
                    entry = self.queues[key] = {"first_seen": wall_now(), "severity": None,
                                                "sent_at": None}
                entry["last_bad"] = now
                if entry["severity"] != finding[0] or self._heartbeat_due(entry, now):
                    alert = build_queue_alert(self.config, key, finding, queue, entry["first_seen"])
                    if await self._send(alert):
                        entry.update(severity=finding[0], sent_at=now, alert=alert)
            elif entry is not None and now - entry["last_bad"] >= self.hold:
                # Kept until delivered: the next poll re-evaluates and resends.
                if await self._send(build_queue_alert(self.config, key, None, queue, wall_now())):
                    del self.queues[key]
        affected = len(uncounted & self.uncounted)
        self.uncounted = uncounted
        stats_key = bool(affected)
        # The first poll in which every queue has its counts sends one ok, as
        # a baseline: it clears a warning left open by an earlier run.
        baseline = self.stats["sent"] is None and not uncounted
        if (stats_key or self.stats["sent"] or baseline) and self._due(self.stats, stats_key, now):
            if await self._send(build_stats_alert(self.config, missing, affected)):
                self.stats.update(sent=stats_key, sent_at=now)
        self._save()

    def _save(self):
        if not self.state_path:
            return
        state = {"queues": [{"vhost": vhost, "queue": name, "first_seen": entry["first_seen"],
                             "last_bad": entry["last_bad"]}
                            for (vhost, name), entry in sorted(self.queues.items())]}
        if state == self.saved:
            return
        try:
            save_state(self.state_path, state)
            self.saved = state
        except OSError as exc:
            LOG.error("queue state %s not writable: %s", self.state_path, exc)


async def in_thread(func, *args):
    """asyncio.to_thread for Python 3.8 (Ubuntu 20.04 hosts): run a blocking
    call in the default executor."""
    return await asyncio.get_running_loop().run_in_executor(None, func, *args)


async def checker(config: dict, rules: list, endpoint: Endpoint, stop: asyncio.Event,
                  print_only: bool):
    interval = float(config["check"]["interval"])
    path = state_path(config)
    tracker = Tracker(config, print_only, path + ".queues" if path and not print_only else None)
    next_tick = time.monotonic()
    while not stop.is_set():
        now = time.monotonic()
        try:
            queues = await in_thread(fetch_queues, config, endpoint)
        except ApiError as error:
            LOG.warning("management API: %s (%s)", error, error.reason)
            await tracker.api_result(error, now)
        else:
            LOG.debug("fetched %d queues", len(queues))
            await tracker.api_result(None, now)
            await tracker.queues_result(queues, rules, time.time())

        next_tick += interval
        sleep_for = next_tick - time.monotonic()
        if sleep_for <= 0:
            next_tick = time.monotonic()
            sleep_for = 0
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=sleep_for)


# --------------------------------------------------------------------------- #
# Restart-loop detection (as in redis_check.py)
# --------------------------------------------------------------------------- #
STATE_NAME = "restart_state.json"


def state_path(config: dict):
    """ops.state_file, else $STATE_DIRECTORY/restart_state.json, else None
    (detection off)."""
    if config["ops"].get("state_file"):
        return config["ops"]["state_file"]
    directory = os.environ.get("STATE_DIRECTORY")
    # systemd joins several StateDirectory= entries with ":".
    return os.path.join(directory.split(":")[0], STATE_NAME) if directory else None


def load_state(path: str):
    """The saved state, None when there is none yet (first start ever), {}
    when it is unreadable (start over rather than crash)."""
    try:
        with open(path) as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        LOG.warning("state %s unreadable (%s), starting over", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def load_queue_state(path: str) -> dict:
    """{(vhost, name): entry} of the open queue alerts saved by Tracker; {}
    when there are none or the file is not what we wrote."""
    saved = load_state(path) or {}
    queues = {}
    try:
        for item in saved.get("queues", []):
            key = (item["vhost"], item["queue"])
            first_seen, last_bad = item["first_seen"], item["last_bad"]
            if not all(isinstance(value, str) for value in key + (first_seen,)) or \
                    type(last_bad) not in (int, float) or not math.isfinite(last_bad):
                raise ValueError("invalid entry {!r}".format(item))
            queues[key] = {"first_seen": first_seen, "last_bad": last_bad,
                           "severity": None, "sent_at": None}
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        LOG.warning("queue state %s invalid (%s), starting over", path, exc)
        return {}
    return queues


def save_state(path: str, state: dict):
    tmp = path + ".tmp"
    with open(tmp, "w") as handle:
        json.dump(state, handle)
    os.replace(tmp, path)


def _number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def build_loop_alert(config: dict, looping: bool, restarts: int) -> dict:
    alert = _base_alert(config, "checker", wall_now())
    window = float(config["reporting"]["restart_loop_window"])
    alert["attributes"]["restarts"] = restarts
    if looping:
        alert.update({
            "severity": config["alert"]["restart_loop_severity"],
            "event": "rabbitmq_check_restart_loop",
            "value": f"{restarts} restarts in {window / 60:.0f}m",
            "text": "rabbitmq_check stuck in restart loop",
            "correlate": ["rabbitmq_check_restart_loop_ok"],
        })
    else:
        alert.update({
            "severity": config["alert"]["ok_severity"],
            "event": "rabbitmq_check_restart_loop_ok",
            "value": "ok",
            "text": "rabbitmq_check restart loop ended",
            "correlate": ["rabbitmq_check_restart_loop"],
        })
    return alert


async def track_start(config: dict, path: str, print_only: bool, now: float = None):
    """Record this start (a crash when the previous run did not stop cleanly),
    alert on a restart loop, and save the state marked as running. Returns the
    state dict, or None when the state file can't be written (detection off -
    never a reason to crash the checker)."""
    now = time.time() if now is None else now
    reporting = config["reporting"]
    saved = load_state(path)
    crashes, alert_sent = [], None
    if saved is not None:
        crashes = [t for t in map(_number, saved.get("crashes") or []) if t is not None]
        alert_sent = _number(saved.get("alert_sent"))
        if not saved.get("clean_stop", False):
            crashes.append(now)
    window = float(reporting["restart_loop_window"])
    crashes = [t for t in crashes if now - t < window]
    state = {"crashes": crashes, "alert_sent": alert_sent, "clean_stop": False}

    if len(crashes) > int(reporting["restart_loop_max"]):
        LOG.error("restart loop: %d unclean restarts in the last %.0fs", len(crashes), window)
        if alert_sent is None or now - alert_sent >= float(reporting["restart_loop_resend"]):
            if await send_alert(config, build_loop_alert(config, True, len(crashes)), print_only):
                state["alert_sent"] = now
    try:
        save_state(path, state)
    except OSError as exc:
        LOG.error("restart state %s not writable (%s): restart-loop detection off", path, exc)
        return None
    return state


async def clear_when_healthy(config: dict, path: str, state: dict,
                             stop: asyncio.Event, print_only: bool):
    """After restart_loop_healthy seconds up, forget the crashes and, if a loop
    alert went out, send its ok (retried every report_interval until it is
    delivered)."""
    reporting = config["reporting"]
    try:
        await asyncio.wait_for(stop.wait(), timeout=float(reporting["restart_loop_healthy"]))
        return
    except asyncio.TimeoutError:
        pass
    while not stop.is_set():
        if state["alert_sent"] is None or await send_alert(
                config, build_loop_alert(config, False, len(state["crashes"])), print_only):
            state.update(crashes=[], alert_sent=None)
            try:
                save_state(path, state)
            except OSError as exc:
                LOG.error("restart state %s not writable: %s", path, exc)
            return
        try:
            await asyncio.wait_for(stop.wait(), timeout=float(reporting["report_interval"]))
        except asyncio.TimeoutError:
            pass


def mark_clean_stop(path: str, state: dict):
    state["clean_stop"] = True
    try:
        save_state(path, state)
    except OSError as exc:
        LOG.error("restart state %s not writable: %s", path, exc)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def setup_logging(config: dict):
    level = getattr(logging, str(config["ops"]["log_level"]).upper(), logging.INFO)
    log_file = config["ops"]["log_file"]
    handler = logging.FileHandler(log_file) if log_file else logging.StreamHandler(sys.stderr)
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[handler])


async def run(config: dict, print_only: bool) -> int:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    signals = (signal.SIGINT, signal.SIGTERM)
    for sig in signals:
        loop.add_signal_handler(sig, stop.set)

    # First, before RabbitMQ or the rules are touched: whatever crashes later
    # can't stop this.
    path = state_path(config)
    restart_state = await track_start(config, path, print_only) if path else None

    rules = validate_config(config)     # a bad config crashes here, counted above
    LOG.info("rabbitmq_check starting: url=%s interval=%.0fs rules=%d",
             config["rabbitmq"]["url"], float(config["check"]["interval"]), len(rules))
    endpoint, error = await in_thread(find_endpoint, config)
    if endpoint is None:
        # Alert, then hold off connect_retry before exiting for systemd to
        # restart us: slow enough that it never reads as a restart loop.
        LOG.error("%s", error)
        await send_alert(config, build_api_alert(config, error, wall_now()), print_only)
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=float(config["reporting"]["connect_retry"]))
        for sig in signals:
            loop.remove_signal_handler(sig)
        if stop.is_set():
            if restart_state is not None:
                mark_clean_stop(path, restart_state)
            return 0
        return 1
    config["rabbitmq"]["endpoint"] = endpoint.url
    worker = asyncio.create_task(checker(config, rules, endpoint, stop, print_only), name="checker")
    shutdown = asyncio.create_task(stop.wait(), name="shutdown")
    tasks = [worker, shutdown]
    background = []
    if restart_state is not None:
        background.append(asyncio.create_task(
            clear_when_healthy(config, path, restart_state, stop, print_only), name="healthy"))
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if worker in done:
            worker.result()
            if not stop.is_set():
                raise RuntimeError("checker exited before shutdown")
        LOG.info("rabbitmq_check stopping")
        if restart_state is not None:
            # Only a signal gets here; a crash skips it, so the next start counts.
            mark_clean_stop(path, restart_state)
    finally:
        for sig in signals:
            loop.remove_signal_handler(sig)
        for task in tasks + background:
            task.cancel()
        await asyncio.gather(*tasks, *background, return_exceptions=True)
    return 0


async def once(config: dict) -> int:
    """--once: one fetch, print what would alert, exit 0 (1 on an API error)."""
    rules = validate_config(config)
    endpoint, error = find_endpoint(config)
    try:
        if endpoint is None:
            raise error
        queues = fetch_queues(config, endpoint)
    except ApiError as error:
        print(json.dumps(build_api_alert(config, error, wall_now()), ensure_ascii=False))
        return 1
    tracker = Tracker(config, print_only=True)
    await tracker.queues_result(queues, rules, time.time())
    LOG.info("%d queues, %d would alert", len(queues), len(tracker.queues))
    return 0


def main() -> int:
    default_config = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "rabbitmq_check.yaml"
    )
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=default_config,
                        help="Path to rabbitmq_check.yaml (defaults apply if missing)")
    parser.add_argument("--print", dest="print_only", action="store_true",
                        help="Print alerts to stdout instead of sending to notify_devilry")
    parser.add_argument("--check-config", action="store_true",
                        help="Validate the config, print it (password hidden), and exit")
    parser.add_argument("--once", action="store_true",
                        help="Check once, print the alerts that would be sent, and exit")
    args = parser.parse_args()

    try:
        config = load_config(args.config)
    except Exception:
        # Unreadable config, or yaml missing from the venv: still count the
        # crash and alert (with the default notify_devilry path), then fail.
        config = deep_merge(DEFAULTS, {})
        setup_logging(config)
        if not (args.check_config or args.once) and state_path(config):
            asyncio.run(track_start(config, state_path(config), args.print_only))
        raise
    setup_logging(config)

    if args.check_config:
        import yaml

        validate_config(config)
        print(yaml.safe_dump(sanitized(config), sort_keys=False, default_flow_style=False))
        return 0
    if args.once:
        return asyncio.run(once(config))

    try:
        return asyncio.run(run(config, args.print_only))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
