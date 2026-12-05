#!/usr/bin/env python3
"""Redis/Valkey availability and PING latency checker daemon.

Continuously pings a local Redis/Valkey and reports slow responses, timeouts,
connection and authentication failures to notify_devilry (and thus alerta).

Two asyncio tasks share a queue:
  - prober   : pings on a fixed cadence, pushes an Event for every bad sample.
  - reporter : drains the queue, keeps a state machine, and sends/refreshes
               alerts on a heartbeat so alerta never auto-clears a live state.

The unit restarts it forever (StartLimitIntervalSec=0), so a crash loop is
detected here instead: every start that follows an unclean exit is recorded in
a state file ($STATE_DIRECTORY, from systemd StateDirectory=), and more than
`restart_loop_max` of them within `restart_loop_window` sends a
"redis_check stuck in restart loop" alert - first thing on start, before Redis
or the full config are touched, so whatever crashes later can't prevent it.
Only stdlib is imported at module level for the same reason: a broken venv
(redis/yaml missing) still gets its alert out.
"""

import argparse
import asyncio
import json
import logging
import os
import signal
import socket
import sys
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlparse


ORIGIN = "redis_check.py"
NOTIFY_TIMEOUT = 30
LOG = logging.getLogger("redis_check")

# reason -> human text. Latency severity is configured via threshold_ms_<severity>
# keys; timeout/conn_error/auth_error severities are configured separately. This
# lets the operator map outcomes onto whatever severity names alerta expects.
REASON_TEXT = {
    "slow": "Redis PING slow",
    "timeout": "Redis PING timed out",
    "conn_error": "Redis connection error",
    "auth_error": "Redis authentication error",
}
# Bad samples within a report window are ranked by "badness score" (a latency
# magnitude in ms), not by severity name, so ranking stays consistent no matter
# how severities are named. Connection/auth failures are the worst possible.
UNREACHABLE_SCORE = float("inf")

DEFAULTS = {
    "redis": {
        "uri": "redis://127.0.0.1:6379/0",
        "connect_timeout": 1.0,
        "socket_timeout": 2.0,
    },
    "probe": {
        "ping_delay": 1.0,
        "command": "PING",
        # Latency -> severity buckets. Add/override threshold_ms_<severity> with
        # any alerta severity name; set one to null to disable that bucket.
        "threshold_ms_critical": 500.0,
        "threshold_ms_fatal": 1000.0,
        # Severities for non-latency failures.
        "timeout_severity": "critical",
        "conn_error_severity": "critical",
        "auth_error_severity": "critical",
    },
    "reporting": {
        "report_interval": 5.0,
        "heartbeat_interval": 900.0,
        "recovery_hold": 300.0,
        # Restart-loop detection (needs ops.state_file, see below): alert when
        # more than restart_loop_max starts after an unclean exit happen within
        # restart_loop_window seconds; repeat at most every restart_loop_resend;
        # after restart_loop_healthy seconds up, forget the crashes and clear
        # the alert.
        "restart_loop_max": 5,
        "restart_loop_window": 900.0,
        "restart_loop_resend": 900.0,
        "restart_loop_healthy": 900.0,
    },
    "alert": {
        "service": "database",
        "environment": "prod",
        "client": None,
        "group": None,       # default: this host's fqdn
        "resource": None,    # default: {fqdn}:redis:{port}
        "ok_severity": "ok", # severity used for the healthy/recovered alert
        "timeout": 1800,      # alerta auto-clear timeout; keep > heartbeat_interval
                              # and > reporting.restart_loop_resend
        "restart_loop_severity": "critical",
    },
    "ops": {
        "notify_devilry_path": "/opt/sysadmws/notify_devilry/notify_devilry.py",
        "log_file": None,
        "log_level": "INFO",
        # Restart-loop state; default $STATE_DIRECTORY/restart_state.json, and
        # detection is off when neither is set (e.g. a manual --print run).
        "state_file": None,
    },
}


@dataclass
class Event:
    mono: float       # time.monotonic() when the bad sample was taken
    wall: str         # human-readable wall-clock timestamp
    reason: str       # key into REASON_TEXT
    severity: str     # configured alerta severity name for this outcome
    rtt_ms: float     # measured PING round-trip, 0.0 when not applicable
    score: float      # badness magnitude in ms, used to rank within a window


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


def parse_thresholds(probe_cfg: dict):
    """Extract threshold_ms_<severity> keys as [(latency_ms, severity), ...],
    sorted by latency descending so the highest matching bucket wins."""
    thresholds = []
    for key, value in probe_cfg.items():
        if key.startswith("threshold_ms_") and value is not None:
            severity = key[len("threshold_ms_"):]
            thresholds.append((float(value), severity))
    thresholds.sort(reverse=True)
    return thresholds


def sanitize_uri(uri: str) -> str:
    """A label for logs, alerts and --check-config, built from an allowlist:
    scheme, username, *** for a password, host (IPv6 keeps its brackets), port,
    path and the `db` query option. Every other query option and the fragment
    are dropped: redis-py also reads credentials from the query
    (`?password=`), and masking a known list would miss the next one."""
    parsed = urlparse(uri)
    userinfo = parsed.username or ""
    if parsed.password is not None:
        userinfo += ":***"
    netloc = userinfo + "@" if userinfo else ""
    host = parsed.hostname or ""
    netloc += f"[{host}]" if ":" in host else host
    try:
        port = parsed.port
    except ValueError:   # a label must not crash the caller; redis reports it
        port = None
    if port:
        netloc += f":{port}"
    db = [value for key, value in parse_qsl(parsed.query) if key == "db"]
    query = "?" + urlencode([("db", db[-1])]) if db else ""
    return f"{parsed.scheme}://{netloc}{parsed.path}{query}"


def wall_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S %z UTC")


# --------------------------------------------------------------------------- #
# Prober
# --------------------------------------------------------------------------- #
async def prober(config: dict, queue: "asyncio.Queue[Event]", stop: asyncio.Event):
    import redis.asyncio as aioredis  # lazily: see the module docstring
    from redis.exceptions import (
        AuthenticationError,
        ConnectionError as RedisConnectionError,
        RedisError,
        TimeoutError as RedisTimeoutError,
    )

    redis_cfg = config["redis"]
    probe_cfg = config["probe"]

    uri = redis_cfg["uri"]
    command = probe_cfg["command"]
    ping_delay = float(probe_cfg["ping_delay"])
    socket_timeout = float(redis_cfg["socket_timeout"])
    connect_timeout = float(redis_cfg["connect_timeout"])
    thresholds = parse_thresholds(probe_cfg)
    timeout_severity = probe_cfg["timeout_severity"]
    conn_error_severity = probe_cfg["conn_error_severity"]
    auth_error_severity = probe_cfg["auth_error_severity"]
    # Hard guard so a hung await can never wedge the task.
    hard_timeout = socket_timeout + 1.0

    def classify_latency(rtt_ms: float):
        for latency, severity in thresholds:
            if rtt_ms >= latency:
                return severity
        return None

    async def push(reason: str, severity: str, rtt_ms: float, score: float):
        event = Event(time.monotonic(), wall_now(), reason, severity, rtt_ms, score)
        await queue.put(event)
        LOG.warning(
            "bad sample reason=%s severity=%s rtt_ms=%.1f",
            reason, severity, rtt_ms,
        )

    while not stop.is_set():
        client = aioredis.from_url(
            uri,
            socket_connect_timeout=connect_timeout,
            socket_timeout=socket_timeout,
            socket_keepalive=True,
            single_connection_client=True,
        )
        next_tick = time.monotonic()
        try:
            while not stop.is_set():
                started = time.perf_counter()
                try:
                    await asyncio.wait_for(
                        client.execute_command(command), timeout=hard_timeout
                    )
                    rtt_ms = (time.perf_counter() - started) * 1000.0
                    severity = classify_latency(rtt_ms)
                    if severity is not None:
                        await push("slow", severity, rtt_ms, rtt_ms)
                    else:
                        LOG.debug("ok rtt_ms=%.1f", rtt_ms)

                except (asyncio.TimeoutError, RedisTimeoutError):
                    await push("timeout", timeout_severity,
                               socket_timeout * 1000.0, socket_timeout * 1000.0)
                    break  # socket is questionable, reconnect
                except AuthenticationError:
                    await push("auth_error", auth_error_severity, 0.0, UNREACHABLE_SCORE)
                    break
                except RedisConnectionError:
                    await push("conn_error", conn_error_severity, 0.0, UNREACHABLE_SCORE)
                    break
                except RedisError as exc:
                    LOG.error("redis error: %s: %s", type(exc).__name__, exc)
                    await push("conn_error", conn_error_severity, 0.0, UNREACHABLE_SCORE)
                    break

                # Aligned scheduling: keep checks on their cadence rather than
                # adding the PING duration on top of ping_delay.
                next_tick += ping_delay
                sleep_for = next_tick - time.monotonic()
                if sleep_for > 0:
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=sleep_for)
                    except asyncio.TimeoutError:
                        pass
                else:
                    next_tick = time.monotonic()
        finally:
            try:
                close = getattr(client, "aclose", None) or client.close
                await close()
            except Exception:
                pass

        # Back off before reconnecting after a broken connection.
        if not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=ping_delay)
            except asyncio.TimeoutError:
                pass


# --------------------------------------------------------------------------- #
# Reporter
# --------------------------------------------------------------------------- #
def build_alert(config: dict, state: str, severity: str, reason: str,
                rtt_ms: float, event_wall: str) -> dict:
    alert_cfg = config["alert"]
    fqdn = socket.getfqdn()
    port = urlparse(config["redis"]["uri"]).port or 6379
    resource = alert_cfg["resource"] or f"{fqdn}:redis:{port}"
    group = alert_cfg["group"] or fqdn

    thresholds = {sev: lat for lat, sev in parse_thresholds(config["probe"])}
    attributes = {
        "datetime": event_wall,  # when the sample occurred, not when built
        "redis-uri": sanitize_uri(config["redis"]["uri"]),
        "thresholds-ms": thresholds,
        # Both on every alert, null on ok: Alerta merges attributes on
        # correlation, so a key only the error sets would outlive the recovery.
        "reason": None,
        "rtt-ms": None,
    }

    alert = {
        "service": alert_cfg["service"],
        "resource": resource,
        "environment": alert_cfg["environment"],
        "group": group,
        "origin": ORIGIN,
        "type": "sysadmws-utils",
        "attributes": attributes,
    }
    if alert_cfg.get("client"):
        alert["client"] = alert_cfg["client"]
    if alert_cfg.get("timeout") is not None:
        alert["timeout"] = alert_cfg["timeout"]

    if state == "ok":
        alert.update({
            "severity": alert_cfg["ok_severity"],
            "event": "redis_check_ok",
            "value": "ok",
            "text": "Redis PING ok detected",
            "correlate": ["redis_check_error"],
        })
    else:
        text = REASON_TEXT[reason]
        value = f"{rtt_ms:.0f}ms" if rtt_ms else text
        attributes["reason"] = reason
        attributes["rtt-ms"] = round(rtt_ms, 1)
        alert.update({
            "severity": severity,
            "event": "redis_check_error",
            "value": value,
            "text": text,
            "correlate": ["redis_check_ok"],
        })
    return alert


async def send_alert(config: dict, alert: dict, print_only: bool) -> bool:
    payload = json.dumps(alert, ensure_ascii=False)
    if print_only:
        print(payload, flush=True)
        LOG.info("alert (print-only) severity=%s event=%s value=%s",
                 alert["severity"], alert["event"], alert.get("value"))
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
    LOG.info("sent severity=%s event=%s value=%s",
             alert["severity"], alert["event"], alert.get("value"))
    return True


async def reporter(config: dict, queue: "asyncio.Queue[Event]",
                   stop: asyncio.Event, print_only: bool):
    report_interval = float(config["reporting"]["report_interval"])
    heartbeat_interval = float(config["reporting"]["heartbeat_interval"])
    recovery_hold = float(config["reporting"]["recovery_hold"])

    # Current effective state (bad state persists through recovery_hold).
    state = "ok"
    cur_severity = config["alert"]["ok_severity"]
    cur_reason = None
    cur_rtt = 0.0
    last_error_wall = None
    last_bad_mono = None       # None => no bad sample seen yet

    # What we last delivered, to decide transition vs heartbeat refresh.
    sent_key = None            # (state, severity, reason)
    last_send_mono = 0.0

    while not stop.is_set():
        # Drain everything queued since the last tick.
        events = []
        while True:
            try:
                events.append(queue.get_nowait())
            except asyncio.QueueEmpty:
                break

        now = time.monotonic()
        if events:
            worst = max(events, key=lambda e: (e.score, e.mono))
            state = "bad"
            cur_severity = worst.severity
            cur_reason = worst.reason
            cur_rtt = worst.rtt_ms
            last_error_wall = worst.wall
            last_bad_mono = now
        else:
            if last_bad_mono is None or (now - last_bad_mono) >= recovery_hold:
                # Healthy, or recovered after the anti-flap hold.
                state = "ok"
                cur_severity = config["alert"]["ok_severity"]
                cur_reason = None
                cur_rtt = 0.0
            # else: still within recovery_hold -> keep last bad state, refresh it.

        key = (state, cur_severity, cur_reason)
        transitioned = key != sent_key
        heartbeat_due = (now - last_send_mono) >= heartbeat_interval
        if transitioned or heartbeat_due:
            # Bad alerts carry the sample's own timestamp; ok has no event.
            event_wall = last_error_wall if state == "bad" else wall_now()
            alert = build_alert(config, state, cur_severity, cur_reason,
                                cur_rtt, event_wall)
            if await send_alert(config, alert, print_only):
                sent_key = key
                last_send_mono = now

        try:
            await asyncio.wait_for(stop.wait(), timeout=report_interval)
        except asyncio.TimeoutError:
            pass


# --------------------------------------------------------------------------- #
# Restart-loop detection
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
    alert = build_alert(config, "ok", config["alert"]["ok_severity"], None, 0.0, wall_now())
    window = float(config["reporting"]["restart_loop_window"])
    alert["attributes"]["restarts"] = restarts
    if looping:
        alert.update({
            "severity": config["alert"]["restart_loop_severity"],
            "event": "redis_check_restart_loop",
            "value": f"{restarts} restarts in {window / 60:.0f}m",
            "text": "redis_check stuck in restart loop",
            "correlate": ["redis_check_restart_loop_ok"],
        })
    else:
        alert.update({
            "event": "redis_check_restart_loop_ok",
            "value": "ok",
            "text": "redis_check restart loop ended",
            "correlate": ["redis_check_restart_loop"],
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
    handlers = []
    log_file = config["ops"]["log_file"]
    if log_file:
        handlers.append(logging.FileHandler(log_file))
    else:
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
    )


async def run(config: dict, print_only: bool) -> int:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    signals = (signal.SIGINT, signal.SIGTERM)
    for sig in signals:
        loop.add_signal_handler(sig, stop.set)

    # First, before Redis is touched: whatever crashes later can't stop this.
    path = state_path(config)
    restart_state = await track_start(config, path, print_only) if path else None

    queue: "asyncio.Queue[Event]" = asyncio.Queue()
    LOG.info("redis_check starting: uri=%s ping_delay=%.3fs thresholds=%s",
             sanitize_uri(config["redis"]["uri"]),
             config["probe"]["ping_delay"],
             {sev: lat for lat, sev in parse_thresholds(config["probe"])})

    workers = [
        asyncio.create_task(prober(config, queue, stop), name="prober"),
        asyncio.create_task(reporter(config, queue, stop, print_only), name="reporter"),
    ]
    shutdown = asyncio.create_task(stop.wait(), name="shutdown")
    tasks = workers + [shutdown]
    background = []
    if restart_state is not None:
        # Not awaited below: it finishes on its own, which is neither a
        # failure nor a shutdown.
        background.append(asyncio.create_task(
            clear_when_healthy(config, path, restart_state, stop, print_only), name="healthy"))
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in workers:
            if task in done:
                task.result()
                if not stop.is_set():
                    raise RuntimeError("{} exited before shutdown".format(task.get_name()))
        LOG.info("redis_check stopping")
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


def main() -> int:
    default_config = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "redis_check.yaml"
    )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=default_config,
                        help="Path to redis_check.yaml (defaults apply if missing)")
    parser.add_argument("--print", dest="print_only", action="store_true",
                        help="Print alerts to stdout instead of sending to notify_devilry")
    parser.add_argument("--check-config", action="store_true",
                        help="Load config, print the effective config, and exit")
    args = parser.parse_args()

    try:
        config = load_config(args.config)
    except Exception:
        # Unreadable config, or yaml missing from the venv: still count the
        # crash and alert (with the default notify_devilry path), then fail.
        config = deep_merge(DEFAULTS, {})
        setup_logging(config)
        if not args.check_config and state_path(config):
            asyncio.run(track_start(config, state_path(config), args.print_only))
        raise
    setup_logging(config)

    if args.check_config:
        import yaml

        printable = deep_merge(config, {"redis": {
            "uri": sanitize_uri(config["redis"]["uri"])
        }})
        print(yaml.safe_dump(printable, sort_keys=False, default_flow_style=False))
        return 0

    try:
        return asyncio.run(run(config, args.print_only))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
