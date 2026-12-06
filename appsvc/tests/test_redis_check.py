import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest


@pytest.fixture
def checker(monkeypatch):
    pytest.importorskip("redis.asyncio")
    path = Path(__file__).resolve().parents[1] / "files/scripts/redis_check/redis_check.py"
    spec = importlib.util.spec_from_file_location("appsvc_redis_check", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def test_worker_failure_exits_the_daemon(checker, monkeypatch):
    async def fail(config, queue, stop):
        raise ValueError("probe failed")

    monkeypatch.setattr(checker, "prober", fail)
    with pytest.raises(ValueError, match="probe failed"):
        asyncio.run(checker.run(checker.DEFAULTS, print_only=True))


def test_failed_delivery_retries_before_heartbeat(checker, monkeypatch):
    async def exercise():
        stop = asyncio.Event()
        attempts = []

        async def send(config, alert, print_only):
            attempts.append(alert)
            if len(attempts) == 2:
                stop.set()
                return True
            return False

        monkeypatch.setattr(checker, "send_alert", send)
        config = checker.deep_merge(checker.DEFAULTS, {"reporting": {"report_interval": 0.01}})
        await asyncio.wait_for(checker.reporter(config, asyncio.Queue(), stop, False), timeout=1)
        assert [alert["event"] for alert in attempts] == ["redis_check_ok", "redis_check_ok"]

    asyncio.run(exercise())


def test_notifier_timeout_is_a_failed_delivery(checker, monkeypatch, tmp_path):
    notifier = tmp_path / "notify"
    notifier.write_text("#!/bin/sh\nexec sleep 5\n")
    notifier.chmod(0o755)
    monkeypatch.setattr(checker, "NOTIFY_TIMEOUT", 0.025)
    config = checker.deep_merge(checker.DEFAULTS, {"ops": {"notify_devilry_path": str(notifier)}})
    alert = {"severity": "critical", "event": "redis_check_error"}
    assert asyncio.run(checker.send_alert(config, alert, print_only=False)) is False


# ── restart-loop detection (stdlib only: no redis needed) ─────────────────────

@pytest.fixture
def plain(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "files/scripts/redis_check/redis_check.py"
    spec = importlib.util.spec_from_file_location("appsvc_redis_check_plain", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)   # must not need redis or yaml
    return module


@pytest.fixture
def sent(plain, monkeypatch):
    alerts, results = [], []

    async def send(config, alert, print_only):
        alerts.append(alert)
        return results.pop(0) if results else True

    monkeypatch.setattr(plain, "send_alert", send)
    return alerts, results


def _start(plain, path, now, **reporting):
    config = plain.deep_merge(plain.DEFAULTS, {"reporting": reporting})
    return asyncio.run(plain.track_start(config, str(path), False, now=now))


def _crash_starts(plain, path, times):
    """Starts that each follow an unclean exit (the state stays running)."""
    for now in times:
        state = _start(plain, path, now)
    return state


def test_first_start_and_clean_restart_count_nothing(plain, sent, tmp_path):
    path = tmp_path / "state.json"
    state = _start(plain, path, 1000.0)
    assert state == {"crashes": [], "alert_sent": None, "clean_stop": False}
    plain.mark_clean_stop(str(path), state)
    assert _start(plain, path, 1010.0)["crashes"] == [] and sent[0] == []


def test_more_than_max_unclean_starts_alert_once_then_resend(plain, sent, tmp_path):
    alerts, _ = sent
    path = tmp_path / "state.json"
    _start(plain, path, 0.0)                      # first start ever
    _crash_starts(plain, path, [10.0 * i for i in range(1, 6)])
    assert alerts == []                           # 5 crashes: not more than max
    state = _crash_starts(plain, path, [60.0])    # 6th
    assert len(alerts) == 1 and state["alert_sent"] == 60.0
    alert = alerts[0]
    assert (alert["event"], alert["severity"], alert["text"]) == (
        "redis_check_restart_loop", "critical", "redis_check stuck in restart loop")
    assert alert["attributes"]["restarts"] == 6 and alert["correlate"] == ["redis_check_restart_loop_ok"]
    _crash_starts(plain, path, [70.0, 80.0])      # within restart_loop_resend
    assert len(alerts) == 1
    _crash_starts(plain, path, [90.0 + 10.0 * i for i in range(87)])  # every 10s up to 950
    assert len(alerts) == 1                       # still inside restart_loop_resend
    _crash_starts(plain, path, [960.0])           # resend due, loop still going
    assert len(alerts) == 2


def test_crashes_older_than_window_are_dropped(plain, sent, tmp_path):
    path = tmp_path / "state.json"
    _start(plain, path, 0.0)
    _crash_starts(plain, path, [1.0, 2.0, 3.0, 4.0, 5.0])
    state = _crash_starts(plain, path, [1000.0])  # window 900s: the five expired
    assert state["crashes"] == [1000.0] and sent[0] == []


def test_failed_delivery_is_retried_on_the_next_start(plain, sent, tmp_path):
    alerts, results = sent
    path = tmp_path / "state.json"
    _start(plain, path, 0.0)
    _crash_starts(plain, path, [1.0, 2.0, 3.0, 4.0, 5.0])
    results.append(False)
    assert _crash_starts(plain, path, [6.0])["alert_sent"] is None
    assert _crash_starts(plain, path, [7.0])["alert_sent"] == 7.0 and len(alerts) == 2


def test_corrupt_state_starts_over_and_unwritable_disables(plain, sent, tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{not json")
    assert _start(plain, path, 0.0)["crashes"] == [0.0]   # {} = unknown, counted as unclean
    assert _start(plain, tmp_path / "missing" / "state.json", 0.0) is None


def test_healthy_uptime_clears_crashes_and_sends_ok(plain, sent, tmp_path):
    alerts, _ = sent
    path = tmp_path / "state.json"
    config = plain.deep_merge(plain.DEFAULTS, {"reporting": {"restart_loop_healthy": 0.01}})
    for alert_sent, expected in ((None, []), (5.0, ["redis_check_restart_loop_ok"])):
        alerts.clear()
        state = {"crashes": [1.0, 2.0], "alert_sent": alert_sent, "clean_stop": False}
        asyncio.run(plain.clear_when_healthy(config, str(path), state, asyncio.Event(), False))
        assert [a["event"] for a in alerts] == expected
        assert state == {"crashes": [], "alert_sent": None, "clean_stop": False}
        assert plain.load_state(str(path)) == state


def test_run_marks_clean_stop_only_on_signal(plain, sent, tmp_path, monkeypatch):
    import os
    import signal

    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    path = tmp_path / plain.STATE_NAME

    async def idle(config, queue, stop, *args):
        await stop.wait()

    async def stop_soon(config, queue, stop, *args):
        asyncio.get_running_loop().call_later(0.01, os.kill, os.getpid(), signal.SIGTERM)
        await stop.wait()

    monkeypatch.setattr(plain, "reporter", idle)
    monkeypatch.setattr(plain, "prober", stop_soon)
    assert asyncio.run(plain.run(plain.DEFAULTS, print_only=False)) == 0
    assert plain.load_state(str(path))["clean_stop"] is True

    async def crash(config, queue, stop):
        raise ValueError("probe failed")

    monkeypatch.setattr(plain, "prober", crash)
    with pytest.raises(ValueError):
        asyncio.run(plain.run(plain.DEFAULTS, print_only=False))
    assert plain.load_state(str(path)) == {"crashes": [], "alert_sent": None, "clean_stop": False}


def test_unreadable_config_still_counts_the_crash(plain, sent, tmp_path, monkeypatch):
    pytest.importorskip("yaml")
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    config = tmp_path / "redis_check.yaml"
    config.write_text("redis: [unclosed\n")
    monkeypatch.setattr(sys, "argv", ["redis_check.py", "--config", str(config)])
    (tmp_path / plain.STATE_NAME).write_text('{"crashes": [], "clean_stop": false}')
    with pytest.raises(Exception):
        plain.main()
    assert len(plain.load_state(str(tmp_path / plain.STATE_NAME))["crashes"]) == 1


# ── sanitize_uri: allowlisted label, no secrets (stdlib only) ─────────────────

@pytest.mark.parametrize("uri, label", [
    ("redis://127.0.0.1:6379/0", "redis://127.0.0.1:6379/0"),
    ("redis://localhost/0?password=s3cret", "redis://localhost/0"),
    ("redis://localhost/0?username=u&password=s3cret&socket_timeout=5",
     "redis://localhost/0"),
    ("rediss://u:s3cret@h:6380/1", "rediss://u:***@h:6380/1"),
    ("redis://:s3cret@h/0", "redis://:***@h/0"),
    ("redis://:s3cret@[::1]:6379/0", "redis://:***@[::1]:6379/0"),
    ("redis://[::1]/0", "redis://[::1]/0"),
    ("unix:///run/redis.sock?db=2&password=s3cret", "unix:///run/redis.sock?db=2"),
    ("unix://:s3cret@/run/redis.sock", "unix://:***@/run/redis.sock"),
    ("redis://h/0#s3cret", "redis://h/0"),
])
def test_sanitize_uri_is_an_allowlisted_label(plain, uri, label):
    assert plain.sanitize_uri(uri) == label
    assert "s3cret" not in plain.sanitize_uri(uri)


def test_alert_carries_the_sanitized_uri(plain):
    config = plain.deep_merge(plain.DEFAULTS, {"redis": {"uri": "redis://h:6380/0?password=s3cret"}})
    alert = plain.build_alert(config, "error", "critical", "timeout", 1.0, "now")
    assert alert["attributes"]["redis-uri"] == "redis://h:6380/0"
    assert "s3cret" not in repr(alert)


def test_ok_alert_clears_the_incident_attributes(plain):
    # Alerta merges attributes on correlation: a key the ok alert lacks keeps
    # the failure's value on the recovered alert.
    config = plain.deep_merge(plain.DEFAULTS, {})
    bad = plain.build_alert(config, "bad", "critical", "timeout", 1503.24, "then")
    ok = plain.build_alert(config, "ok", config["alert"]["ok_severity"], None, 0.0, "now")
    assert set(ok["attributes"]) == set(bad["attributes"])
    assert (bad["attributes"]["reason"], bad["attributes"]["rtt-ms"]) == ("timeout", 1503.2)
    assert (ok["attributes"]["reason"], ok["attributes"]["rtt-ms"]) == (None, None)
