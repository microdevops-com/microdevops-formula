#!/usr/bin/env python3
"""RabbitMQ queue checker daemon.

Polls the management HTTP API (`GET /api/queues`, one call for every vhost)
and reports queues that break a rule to notify_devilry (and thus alerta): a
backlog of ready or unacknowledged messages, or a backlog nobody consumes.

The API endpoint: `rabbitmq.url: auto` (default) tries `rabbitmq.auto_urls`
in order on start - https://127.0.0.1:15672 with TLS verification off, then
http://127.0.0.1:15672 - and keeps the first that answers HTTP at all (a 401
included: the scheme is right, the credentials are the API alert's business).
When none answers, it sends a `fatal` "can't connect" alert, waits
`reporting.connect_retry` (300s) and exits 1 for systemd to restart it. An
explicit URL is used as is, TLS verified, without probing.

One alert per offending queue (resource `<fqdn>:rabbitmq:<vhost>/<queue>`),
sent on a transition and refreshed on a heartbeat while it lasts; an ok
follows once the queue has been clean for `recovery_hold` (or is gone). The
API itself is one more resource (`<fqdn>:rabbitmq:api`): its ok is the
checker's liveness heartbeat, its error says the checker can't see the queues
(queue alerts then keep their last state rather than flapping to ok).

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
import json
import logging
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
QUEUE_COLUMNS = "name,vhost,messages_ready,messages_unacknowledged,consumers"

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
        # url: auto and nothing answers: wait this long after the alert, exit 1.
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


def compile_rules(config: dict) -> list:
    """check.rules -> [{"vhost": re, "queue": re, "ignore": bool,
    "buckets": {metric: [(threshold, severity), ...] highest first}}].
    Raises ValueError on an unknown key, a bad regex or a non-numeric bucket,
    so a typo fails at start (and in --check-config) instead of never firing."""
    order = config["alert"]["severity_order"]
    rules = config["check"]["rules"]
    if not isinstance(rules, list):
        raise ValueError("check.rules must be a list")
    compiled = []
    for index, rule in enumerate(rules):
        where = "check.rules[{}]".format(index)
        if not isinstance(rule, dict):
            raise ValueError("{}: must be a mapping".format(where))
        entry = {"ignore": bool(rule.get("ignore", False)), "buckets": {m: [] for m in METRICS}}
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
            if match[2] not in order:
                raise ValueError("{}.{}: severity {!r} is not in alert.severity_order".format(
                    where, key, match[2]))
            entry["buckets"][match[1]].append((float(value), match[2]))
        for buckets in entry["buckets"].values():
            buckets.sort(reverse=True)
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


def unverified_context():
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def fetch_queues(config: dict, endpoint: Endpoint) -> list:
    """Every queue of every vhost, only the columns the rules use (blocking)."""
    api = config["rabbitmq"]
    url = "{}/api/queues?columns={}".format(endpoint.url, QUEUE_COLUMNS)
    token = base64.b64encode("{}:{}".format(api["user"], api["password"]).encode()).decode()
    request = urllib.request.Request(url, headers={"Authorization": "Basic " + token})
    try:
        with urllib.request.urlopen(request, timeout=float(api["timeout"]),
                                    context=endpoint.context) as response:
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
        queues = json.loads(body)
    except ValueError as exc:
        raise ApiError("bad_response", "not JSON: {}".format(exc)) from None
    if not isinstance(queues, list):
        raise ApiError("bad_response", "expected a list of queues")
    return queues


def find_endpoint(config: dict):
    """(endpoint, None) - the configured URL, or for url: auto the first of
    auto_urls that answers HTTP at all; else (None, ApiError("connect_error"))
    naming what each candidate failed with (blocking)."""
    api = config["rabbitmq"]
    if api["url"] != "auto":
        return Endpoint(api["url"]), None
    failures = []
    for url in api["auto_urls"]:
        endpoint = Endpoint(url, unverified_context() if url.startswith("https:") else None)
        try:
            fetch_queues(config, endpoint)
        except ApiError as error:
            if error.reason == "conn_error":
                failures.append("{}: {}".format(url, error))
                continue
        LOG.info("management API at %s", endpoint.url)
        return endpoint, None
    return None, ApiError("connect_error", "can't connect to RabbitMQ management API ({})".format(
        "; ".join(failures)), tried=failures)


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #
def _count(queue: dict, key: str) -> int:
    value = queue.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def evaluate(queue: dict, rules: list, order: list):
    """None when the queue is fine (or ignored / unmatched), else
    (severity, [(metric, value, threshold, severity), ...]) - every bucket the
    queue meets, most severe first."""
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
        "no_consumers": ready if queue.get("consumers") == 0 else None,
    }
    hits = []
    for metric in METRICS:
        value = values[metric]
        if value is None:
            continue
        for threshold, severity in rule["buckets"][metric]:
            if value >= threshold:
                hits.append((metric, value, threshold, severity))
                break       # highest bucket of this metric only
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
    alert = _base_alert(config, "{}/{}".format(vhost, name), event_wall)
    alert["attributes"].update({"vhost": vhost, "queue": name})
    if finding is None:
        alert.update({"severity": config["alert"]["ok_severity"], "event": "rabbitmq_check_queue_ok",
                      "value": "ok", "text": "RabbitMQ queue ok",
                      "correlate": ["rabbitmq_check_queue"]})
        return alert
    severity, hits = finding
    alert["attributes"].update({
        "messages-ready": _count(queue, "messages_ready"),
        "messages-unacked": _count(queue, "messages_unacknowledged"),
        "consumers": queue.get("consumers"),
        "violations": ["{} {} >= {:g} ({})".format(METRIC_TEXT[m], v, t, s) for m, v, t, s in hits],
    })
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
    if error is None:
        alert.update({"severity": config["alert"]["ok_severity"], "event": "rabbitmq_check_api_ok",
                      "value": "ok", "text": "RabbitMQ management API ok",
                      "correlate": ["rabbitmq_check_api_error"]})
    else:
        alert["attributes"]["reason"] = error.reason
        severity = config["alert"]["connect_severity" if error.reason == "connect_error"
                                   else "api_error_severity"]
        if error.tried:
            alert["attributes"]["tried"] = error.tried
        text = "Can't connect to RabbitMQ management API" if error.reason == "connect_error" \
            else "RabbitMQ management API: {}".format(error)
        alert.update({"severity": severity,
                      "event": "rabbitmq_check_api_error", "value": error.reason,
                      "text": text,
                      "correlate": ["rabbitmq_check_api_ok"]})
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
    """Alert state per queue and for the API, deciding what to (re)send.

    A queue enters when it first breaks a rule and leaves once its ok is
    delivered. While bad, a changed (severity, metrics) is a transition (sent
    now); otherwise it is refreshed every heartbeat_interval. A failed delivery
    is retried on the next round."""

    def __init__(self, config: dict, print_only: bool):
        self.config, self.print_only = config, print_only
        self.heartbeat = float(config["reporting"]["heartbeat_interval"])
        self.hold = float(config["reporting"]["recovery_hold"])
        self.queues = {}    # (vhost, name) -> {"finding", "queue", "wall", "last_bad", "sent", "sent_at"}
        self.api = {"error": None, "wall": None, "sent": None, "sent_at": None}

    async def _send(self, alert):
        return await send_alert(self.config, alert, self.print_only)

    def _due(self, entry, sent_key, now):
        return entry["sent"] != sent_key or entry["sent_at"] is None or \
            now - entry["sent_at"] >= self.heartbeat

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

    async def queues_result(self, queues: list, rules: list, now):
        order = self.config["alert"]["severity_order"]
        seen = set()
        for queue in queues:
            key = (str(queue.get("vhost", "")), str(queue.get("name", "")))
            seen.add(key)
            finding = evaluate(queue, rules, order)
            entry = self.queues.get(key)
            if finding is not None:
                if entry is None:
                    entry = self.queues[key] = {"sent": None, "sent_at": None, "wall": wall_now()}
                elif self._kind(entry.get("finding")) != self._kind(finding):
                    entry["wall"] = wall_now()
                entry.update(finding=finding, queue=queue, last_bad=now)
            elif entry is not None:
                entry["queue"] = queue
        for key in list(self.queues):
            entry = self.queues[key]
            recovered = entry["last_bad"] != now and (key not in seen or now - entry["last_bad"] >= self.hold)
            if recovered:
                if entry["sent"] is None or await self._send(
                        build_queue_alert(self.config, key, None, entry["queue"], wall_now())):
                    del self.queues[key]
                continue
            sent_key = self._kind(entry["finding"])
            if self._due(entry, sent_key, now):
                alert = build_queue_alert(self.config, key, entry["finding"], entry["queue"], entry["wall"])
                if await self._send(alert):
                    entry.update(sent=sent_key, sent_at=now)

    @staticmethod
    def _kind(finding):
        """What makes a change a transition: the severity and which metrics hit."""
        if finding is None:
            return None
        severity, hits = finding
        return severity, tuple(hit[0] for hit in hits)


async def in_thread(func, *args):
    """asyncio.to_thread for Python 3.8 (Ubuntu 20.04 hosts): run a blocking
    call in the default executor."""
    return await asyncio.get_running_loop().run_in_executor(None, func, *args)


async def checker(config: dict, endpoint: Endpoint, stop: asyncio.Event, print_only: bool):
    rules = compile_rules(config)
    interval = float(config["check"]["interval"])
    tracker = Tracker(config, print_only)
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
            await tracker.queues_result(queues, rules, now)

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
        LOG.warning("restart state %s unreadable (%s), starting over", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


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

    LOG.info("rabbitmq_check starting: url=%s interval=%.0fs rules=%d",
             config["rabbitmq"]["url"], float(config["check"]["interval"]),
             len(config["check"]["rules"]))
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
    worker = asyncio.create_task(checker(config, endpoint, stop, print_only), name="checker")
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
    rules = compile_rules(config)
    order = config["alert"]["severity_order"]
    endpoint, error = find_endpoint(config)
    try:
        if endpoint is None:
            raise error
        queues = fetch_queues(config, endpoint)
    except ApiError as error:
        print(json.dumps(build_api_alert(config, error, wall_now()), ensure_ascii=False))
        return 1
    bad = 0
    for queue in queues:
        finding = evaluate(queue, rules, order)
        if finding is not None:
            bad += 1
            key = (str(queue.get("vhost", "")), str(queue.get("name", "")))
            print(json.dumps(build_queue_alert(config, key, finding, queue, wall_now()),
                             ensure_ascii=False))
    LOG.info("%d queues, %d would alert", len(queues), bad)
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

        compile_rules(config)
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
