import asyncio
import http.server
import importlib.util
import json
import re
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def rc(monkeypatch):
    path = ROOT / "files/scripts/rabbitmq_check/rabbitmq_check.py"
    spec = importlib.util.spec_from_file_location("appsvc_rabbitmq_check", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "wall_now", lambda: "WALL")
    monkeypatch.setattr(module.socket, "getfqdn", lambda *args: "host.example")
    return module


def _config(rc, **sections):
    config = rc.deep_merge(rc.DEFAULTS, {})
    for section, values in sections.items():
        config = rc.deep_merge(config, {section: values})
    return config


def _q(vhost, name, ready=0, unacked=0, consumers=0):
    return {"vhost": vhost, "name": name, "messages_ready": ready,
            "messages_unacknowledged": unacked, "consumers": consumers}


# ── rules ─────────────────────────────────────────────────────────────────────

def test_first_matching_rule_wins_and_most_severe_bucket(rc):
    config = _config(rc, check={"rules": [
        {"vhost": "shop", "queue": ".*_retry", "ignore": True},
        {"vhost": "shop", "queue": "orders", "no_consumers_critical": 1, "ready_warning": 100},
        {"ready_warning": 10, "ready_critical": 1000},
    ]})
    rules, order = rc.compile_rules(config), config["alert"]["severity_order"]
    assert rc.evaluate(_q("shop", "x_retry", ready=10 ** 6), rules, order) is None
    assert rc.evaluate(_q("shop", "orders", ready=500), rules, order) == (
        "critical", [("no_consumers", 500, 1.0, "critical"), ("ready", 500, 100.0, "warning")])
    assert rc.evaluate(_q("shop", "orders", ready=500, consumers=2), rules, order) == (
        "warning", [("ready", 500, 100.0, "warning")])
    assert rc.evaluate(_q("other", "q", ready=5000), rules, order) == (
        "critical", [("ready", 5000, 1000.0, "critical")])       # highest bucket only
    assert rc.evaluate(_q("other", "q", ready=9), rules, order) is None
    # regexes match the whole name, not a prefix
    assert rc.evaluate(_q("shop2", "orders", ready=500), rules, order) == (
        "warning", [("ready", 500, 10.0, "warning")])


def test_unknown_or_null_consumers_never_counts_as_zero(rc):
    config = _config(rc, check={"rules": [{"no_consumers_critical": 1}]})
    rules = rc.compile_rules(config)
    queue = _q("v", "q", ready=5)
    queue["consumers"] = None
    assert rc.evaluate(queue, rules, config["alert"]["severity_order"]) is None


@pytest.mark.parametrize("rules, match", [
    ({"a": 1}, r"check.rules must be a list"),
    (["x"], r"check.rules\[0\]: must be a mapping"),
    ([{"ready_warnin": 1}], r"ready_warnin: severity 'warnin' is not in alert.severity_order"),
    ([{"redy_warning": 1}], r"unknown key 'redy_warning'"),
    ([{"messages_warning": 1}], r"unknown key 'messages_warning'"),
    ([{"ready_warning": "10"}], r"ready_warning: must be a number or null"),
    ([{"ready_warning": True}], r"must be a number or null"),
    ([{"ready_warning": float("nan")}], r"threshold must be finite"),
    ([{"ready_warning": 100, "ready_critical": 100}], r"ready_critical: threshold must be greater than ready_warning"),
    ([{"ready_warning": 100, "ready_critical": 10}], r"ready_critical: threshold must be greater than ready_warning"),
    ([{"ignore": "false"}], r"check.rules\[0\].ignore: must be a boolean"),
    ([{"ready_bogus": 1}], r"severity 'bogus' is not in alert.severity_order"),
    ([{"queue": "("}], r"check.rules\[0\].queue: bad regex"),
])
def test_bad_rules_fail_at_start(rc, rules, match):
    with pytest.raises(ValueError, match=match):
        rc.compile_rules(_config(rc, check={"rules": rules}))


def test_null_bucket_is_disabled_and_default_rules_compile(rc):
    rules = rc.compile_rules(_config(rc, check={"rules": [{"ready_warning": None}]}))
    assert rules[0]["buckets"]["ready"] == []
    assert rc.compile_rules(rc.DEFAULTS)[0]["buckets"]["ready"] == [(100000.0, "critical"), (10000.0, "warning")]


def test_custom_severity_order_controls_thresholds_and_winning_metric(rc):
    order = ["warning", "critical"]
    config = _config(rc, alert={"severity_order": order}, check={"rules": [
        {"ready_warning": 100, "unacked_critical": 10, "ready_critical": 10},
    ]})
    rules = rc.compile_rules(config)
    assert rc.evaluate(_q("/", "q", ready=110, unacked=100), rules, order) == (
        "warning", [("ready", 110, 100, "warning"), ("unacked", 100, 10, "critical")])
    config["alert"]["severity_order"] = list(reversed(order))
    with pytest.raises(ValueError, match="ready_critical: threshold must be greater than ready_warning"):
        rc.compile_rules(config)


# ── API ───────────────────────────────────────────────────────────────────────

@pytest.fixture
def api():
    state = {"status": 200, "body": b"[]", "auth": None, "responses": {}}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            state["auth"], state["path"] = self.headers.get("Authorization"), self.path
            status, body = state["responses"].get(self.path, (state["status"], state["body"]))
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state["url"] = "http://127.0.0.1:{}/".format(server.server_port)
    yield state
    server.shutdown()


def test_fetch_queues_sends_basic_auth_and_columns(rc, api):
    api["body"] = json.dumps([_q("v", "q", ready=3)]).encode()
    config = _config(rc, rabbitmq={"url": api["url"], "user": "mon", "password": "p:w"})
    assert rc.fetch_queues(config, rc.Endpoint(api["url"])) == [_q("v", "q", ready=3)]
    assert api["auth"] == "Basic bW9uOnA6dw=="          # mon:p:w
    assert api["path"] == "/api/queues?columns=" + rc.QUEUE_COLUMNS


@pytest.mark.parametrize("status, body, reason", [
    (401, b"", "auth_error"), (403, b"", "auth_error"), (500, b"", "http_error"),
    (200, b"<html>", "bad_response"), (200, b"{}", "bad_response"),
    (200, b"[null]", "bad_response"), (200, b'[{"name":"q"}]', "bad_response"),
])
def test_fetch_queues_classifies_failures(rc, api, status, body, reason):
    api["status"], api["body"] = status, body
    with pytest.raises(rc.ApiError) as exc:
        rc.fetch_queues(_config(rc), rc.Endpoint(api["url"]))
    assert exc.value.reason == reason


def test_fetch_queues_connection_refused(rc):
    with pytest.raises(rc.ApiError) as exc:
        rc.fetch_queues(_config(rc, rabbitmq={"timeout": 2}), rc.Endpoint("http://127.0.0.1:9"))
    assert exc.value.reason == "conn_error"


@pytest.fixture
def garbage_server():
    """Accepts a connection and answers non-HTTP bytes, like a TLS listener
    answering plain HTTP."""
    import socket as socket_mod
    server = socket_mod.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                conn.recv(1024)
                conn.sendall(b"\x15\x03\x03\x00\x02\x02\x46")      # a TLS alert record

    threading.Thread(target=serve, daemon=True).start()
    yield "http://127.0.0.1:{}".format(server.getsockname()[1])
    server.close()


def test_auto_endpoint_skips_unreachable_and_uses_overview(rc, api, garbage_server):
    api["body"] = b'{"management_version": "3.12.4"}'
    https_on_plain = api["url"].replace("http:", "https:")       # TLS handshake vs plain HTTP
    config = _config(rc, rabbitmq={"auto_urls": [https_on_plain, garbage_server,
                                                 "http://127.0.0.1:9", api["url"]]})
    endpoint, error = rc.find_endpoint(config)
    assert error is None and endpoint.url == api["url"].rstrip("/") and endpoint.context is None
    assert api["path"] == "/api/overview" and api["auth"] == "Basic Z3Vlc3Q6Z3Vlc3Q="


@pytest.mark.parametrize("status, body", [
    (404, b""), (500, b""), (200, b"<html>"), (200, b"[]"), (200, b"{}"),
])
def test_auto_endpoint_skips_candidates_without_valid_overview(rc, api, status, body):
    api["responses"]["/other/api/overview"] = (status, body)
    api["responses"]["/api/overview"] = (200, b'{"management_version": "3.12.4"}')
    auto_urls = [api["url"] + "other", api["url"]]
    endpoint, error = rc.find_endpoint(_config(rc, rabbitmq={"auto_urls": auto_urls}))
    assert error is None and endpoint.url == api["url"].rstrip("/")


def test_auto_endpoint_reports_failed_overview_probes(rc, api):
    api["responses"]["/other/api/overview"] = (404, b"")
    api["responses"]["/api/overview"] = (200, b"{}")
    auto_urls = [api["url"] + "other", api["url"]]
    endpoint, error = rc.find_endpoint(_config(rc, rabbitmq={"auto_urls": auto_urls}))
    assert endpoint is None and error.reason == "connect_error"
    assert "HTTP 404" in error.tried[0]
    assert "/api/overview response lacks management_version" in error.tried[1]


@pytest.mark.parametrize("status", [401, 403])
def test_auto_endpoint_refusing_credentials_is_found(rc, api, status):
    # Wrong credentials are the API alert's business, not "can't connect".
    api["responses"]["/other/api/overview"] = (404, b"")
    api["responses"]["/api/overview"] = (status, b"")
    auto_urls = [api["url"] + "other", api["url"]]
    endpoint, error = rc.find_endpoint(_config(rc, rabbitmq={"auto_urls": auto_urls}))
    assert error is None and endpoint.url == api["url"].rstrip("/")


@pytest.mark.parametrize("status", [401, 403])
def test_auto_endpoint_prefers_a_verified_candidate_over_a_refusal(rc, api, status):
    api["responses"]["/other/api/overview"] = (status, b"")
    api["responses"]["/api/overview"] = (200, b'{"management_version": "3.12.4"}')
    auto_urls = [api["url"] + "other", api["url"]]
    endpoint, error = rc.find_endpoint(_config(rc, rabbitmq={"auto_urls": auto_urls}))
    assert error is None and endpoint.url == api["url"].rstrip("/")


def test_auto_endpoint_keeps_the_first_refusal_when_none_verifies(rc, api):
    api["responses"]["/first/api/overview"] = (401, b"")
    api["responses"]["/second/api/overview"] = (403, b"")
    api["responses"]["/api/overview"] = (200, b"{}")
    auto_urls = [api["url"] + "first", api["url"] + "second", api["url"]]
    endpoint, error = rc.find_endpoint(_config(rc, rabbitmq={"auto_urls": auto_urls}))
    assert error is None and endpoint.url == api["url"] + "first"


def test_auto_endpoint_https_skips_verification_and_explicit_url_does_not_probe(rc, api):
    endpoint, error = rc.find_endpoint(_config(rc, rabbitmq={"auto_urls": ["https://127.0.0.1:9"]}))
    assert endpoint is None and error.reason == "connect_error"
    assert error.args[0].startswith("can't connect to RabbitMQ management API (https://127.0.0.1:9: ")
    endpoint, error = rc.find_endpoint(_config(rc, rabbitmq={"url": "https://rmq.example:15672/"}))
    assert error is None and endpoint.url == "https://rmq.example:15672" and endpoint.context is None
    context = rc.unverified_context()
    assert context.verify_mode == rc.ssl.CERT_NONE and not context.check_hostname


def test_no_endpoint_alerts_fatal_waits_and_exits_1(rc, tmp_path, monkeypatch, capsys):
    import json as json_mod
    config = _config(rc, rabbitmq={"auto_urls": ["http://127.0.0.1:9"]},
                     reporting={"connect_retry": 0.05}, ops={"state_file": str(tmp_path / "s.json")})
    assert asyncio.run(rc.run(config, print_only=True)) == 1
    alerts = [json_mod.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(a["event"], a["severity"], a["resource"]) for a in alerts] == [
        ("rabbitmq_check_api_error", "fatal", "host.example:rabbitmq:api")]
    assert alerts[0]["text"] == "Can't connect to RabbitMQ management API"
    assert [line.split(": ")[0] for line in alerts[0]["attributes"]["tried"]] == ["http://127.0.0.1:9"]
    assert json_mod.loads((tmp_path / "s.json").read_text())["clean_stop"] is False   # counts as a crash


def test_stop_during_connect_retry_is_a_clean_stop(rc, tmp_path):
    import json as json_mod
    import os
    import signal as signal_mod
    config = _config(rc, rabbitmq={"auto_urls": ["http://127.0.0.1:9"]},
                     reporting={"connect_retry": 30}, ops={"state_file": str(tmp_path / "s.json")})

    async def scenario():
        asyncio.get_running_loop().call_later(0.3, os.kill, os.getpid(), signal_mod.SIGTERM)
        return await asyncio.wait_for(rc.run(config, print_only=True), timeout=10)

    assert asyncio.run(scenario()) == 0
    assert json_mod.loads((tmp_path / "s.json").read_text())["clean_stop"] is True


# ── tracker: what gets sent when ──────────────────────────────────────────────

class Log(list):
    """Alerts passed to send_alert; .result["ok"] is what it returns."""


@pytest.fixture
def sent(rc, monkeypatch):
    log = Log()
    result = {"ok": True}

    async def send(config, alert, print_only):
        log.append(alert)
        return result["ok"]

    monkeypatch.setattr(rc, "send_alert", send)
    log.result = result
    return log


def _events(alerts):
    return [(a["event"], a["resource"].split(":", 2)[-1], a["severity"]) for a in alerts]


def test_tracker_live_values_first_seen_heartbeat_hold_and_ok(rc, sent, monkeypatch):
    config = _config(rc, check={"rules": [{"ready_warning": 10, "ready_critical": 100}]},
                     reporting={"heartbeat_interval": 100, "recovery_hold": 30})
    rules, tracker = rc.compile_rules(config), rc.Tracker(config, print_only=False)
    tracker.stats["sent"] = False   # no start-up stats baseline here
    run = lambda queues, now: asyncio.run(tracker.queues_result(queues, rules, now))  # noqa: E731
    walls = iter("T{}".format(n) for n in range(100))
    monkeypatch.setattr(rc, "wall_now", lambda: next(walls))

    run([_q("v", "a", ready=50), _q("v", "b")], 0)
    assert _events(sent) == [("rabbitmq_check_queue", "v(v)/q(a)", "warning")]
    assert sent[0]["attributes"]["datetime"] == "T0"
    run([_q("v", "a", ready=60, unacked=5000)], 10)          # same severity: no send yet
    assert len(sent) == 1
    run([_q("v", "a", ready=500)], 20)                       # severity change: at once
    assert _events(sent[1:]) == [("rabbitmq_check_queue", "v(v)/q(a)", "critical")]
    assert sent[1]["value"] == "ready 500 >= 100"
    assert sent[1]["attributes"]["datetime"] == "T0"         # first_seen survives
    run([_q("v", "a", ready=3000000)], 121)                  # heartbeat: live counts
    assert len(sent) == 3
    assert sent[2]["value"] == "ready 3000000 >= 100"
    assert sent[2]["attributes"]["messages-ready"] == 3000000
    assert sent[2]["attributes"]["datetime"] == "T0"
    run([_q("v", "a", ready=0)], 130)                        # clean, within recovery_hold
    run([_q("v", "a", ready=0)], 140)
    assert len(sent) == 3
    run([_q("v", "a", ready=0)], 151)                        # held 30s since last bad (121)
    assert _events(sent[3:]) == [("rabbitmq_check_queue_ok", "v(v)/q(a)", "ok")]
    assert sent[-1]["attributes"]["messages-ready"] == 0
    assert sent[-1]["attributes"]["violations"] == []
    assert tracker.queues == {}
    run([_q("v", "a", ready=50)], 160)                       # a new episode: new first_seen
    assert sent[-1]["attributes"]["datetime"] not in ("T0", "WALL")


def _tracker(rc, **reporting):
    config = _config(rc, check={"rules": [{"ready_warning": 10}]},
                     reporting={"heartbeat_interval": 1000, "recovery_hold": 30, **reporting})
    tracker = rc.Tracker(config, print_only=False)
    tracker.stats["sent"] = False   # no start-up stats baseline here
    return tracker, rc.compile_rules(config)


def _poll(tracker, rules, queues, now):
    asyncio.run(tracker.queues_result(queues, rules, now))


def test_failed_gone_alert_is_kept_and_resent(rc, sent):
    tracker, rules = _tracker(rc)
    _poll(tracker, rules, [_q("v", "a", ready=50)], 0)
    sent.result["ok"] = False
    _poll(tracker, rules, [], 1)                                  # queue deleted, send fails
    assert ("v", "a") in tracker.queues
    _poll(tracker, rules, [], 2)                                  # still gone: resent
    assert [a["event"] for a in sent] == ["rabbitmq_check_queue"] + ["rabbitmq_check_queue_ok"] * 2
    assert sent[-1]["attributes"]["messages-ready"] is None
    sent.result["ok"] = True
    _poll(tracker, rules, [], 3)
    assert len(sent) == 4 and tracker.queues == {}
    _poll(tracker, rules, [], 4)
    assert len(sent) == 4


def test_failed_recovery_is_kept_and_resent_when_still_healthy(rc, sent):
    tracker, rules = _tracker(rc)
    _poll(tracker, rules, [_q("v", "a", ready=50)], 0)
    sent.result["ok"] = False
    _poll(tracker, rules, [_q("v", "a")], 31)                     # held 30s: ok, send fails
    assert ("v", "a") in tracker.queues
    sent.result["ok"] = True
    _poll(tracker, rules, [_q("v", "a")], 32)
    assert _events(sent)[-1] == ("rabbitmq_check_queue_ok", "v(v)/q(a)", "ok")
    assert len(sent) == 3 and tracker.queues == {}


def test_failed_recovery_then_bad_again_sends_the_problem(rc, sent):
    tracker, rules = _tracker(rc)
    _poll(tracker, rules, [_q("v", "a", ready=50)], 0)
    sent.result["ok"] = False
    _poll(tracker, rules, [_q("v", "a")], 31)
    sent.result["ok"] = True
    _poll(tracker, rules, [_q("v", "a", ready=50)], 32)           # heartbeat not due, same severity
    assert tracker.queues[("v", "a")]["last_bad"] == 32
    assert len(sent) == 2                                         # the open alert stands


def test_failed_problem_alert_retries_next_poll(rc, sent):
    tracker, rules = _tracker(rc)
    sent.result["ok"] = False
    _poll(tracker, rules, [_q("v", "a", ready=50)], 0)
    _poll(tracker, rules, [_q("v", "a", ready=50)], 1)
    assert len(sent) == 2
    assert tracker.queues[("v", "a")]["severity"] is None
    sent.result["ok"] = True
    _poll(tracker, rules, [_q("v", "a", ready=50)], 2)
    assert len(sent) == 3 and tracker.queues[("v", "a")]["severity"] == "warning"
    _poll(tracker, rules, [_q("v", "a", ready=50)], 3)
    assert len(sent) == 3                                         # delivered: quiet again


def test_failed_partial_counts_heartbeat_retries(rc, sent):
    tracker, rules = _tracker(rc, heartbeat_interval=5)
    _poll(tracker, rules, [_q("v", "a", ready=50)], 0)
    partial = _partial(_q("v", "a"), "messages_ready")
    sent.result["ok"] = False
    _poll(tracker, rules, [partial], 6)
    _poll(tracker, rules, [partial], 7)
    assert len(_queue_alerts(sent)) == 3                          # retried each poll
    sent.result["ok"] = True
    _poll(tracker, rules, [partial], 8)
    _poll(tracker, rules, [partial], 9)
    assert len(_queue_alerts(sent)) == 4


def test_failed_api_alert_retries_next_poll(rc, sent):
    tracker, _ = _tracker(rc)
    error = rc.ApiError("conn_error", "refused")
    sent.result["ok"] = False
    asyncio.run(tracker.api_result(error, 0))
    asyncio.run(tracker.api_result(error, 1))
    assert len(sent) == 2 and tracker.api["sent"] is None
    sent.result["ok"] = True
    asyncio.run(tracker.api_result(error, 2))
    asyncio.run(tracker.api_result(error, 3))
    assert len(sent) == 3 and tracker.api["sent"] == "conn_error"


def test_failed_stats_alert_retries_next_poll(rc, sent):
    tracker, rules = _tracker(rc)
    fresh = _q("v", "f")
    del fresh["messages_ready"], fresh["messages_unacknowledged"]
    _poll(tracker, rules, [fresh], 0)
    sent.result["ok"] = False
    _poll(tracker, rules, [fresh], 1)
    _poll(tracker, rules, [fresh], 2)
    assert [a["event"] for a in sent] == ["rabbitmq_check_stats_missing"] * 2
    assert tracker.stats["sent"] is False
    sent.result["ok"] = True
    _poll(tracker, rules, [fresh], 3)
    _poll(tracker, rules, [fresh], 4)
    assert len(sent) == 3 and tracker.stats["sent"] is True


def test_undelivered_queue_entry_is_saved(rc, sent, tmp_path):
    path = tmp_path / "queues.json"
    config = _config(rc, check={"rules": [{"ready_warning": 10}]},
                     reporting={"heartbeat_interval": 1000, "recovery_hold": 30})
    rules = rc.compile_rules(config)
    tracker = rc.Tracker(config, False, str(path))
    tracker.stats["sent"] = False
    _poll(tracker, rules, [_q("v", "a", ready=50)], 0)
    sent.result["ok"] = False
    _poll(tracker, rules, [], 1)                                  # gone, undelivered
    assert [q["queue"] for q in json.loads(path.read_text())["queues"]] == ["a"]
    assert ("v", "a") in rc.Tracker(config, False, str(path)).queues


def test_tracker_saves_only_open_alert_identities(rc, sent, tmp_path, monkeypatch):
    path = tmp_path / "queues.json"
    monkeypatch.setattr(rc, "wall_now", lambda: "FIRST")
    config = _config(rc, check={"rules": [{"ready_critical": 10}]},
                     reporting={"heartbeat_interval": 1000, "recovery_hold": 30})
    rules = rc.compile_rules(config)
    tracker = rc.Tracker(config, False, str(path))
    tracker.stats["sent"] = False   # no start-up stats baseline here
    asyncio.run(tracker.queues_result([_q("v", "a", ready=50), _q("v", "b")], rules, 100.0))
    assert json.loads(path.read_text()) == {
        "queues": [{"vhost": "v", "queue": "a", "first_seen": "FIRST", "last_bad": 100.0}]}

    monkeypatch.setattr(rc, "wall_now", lambda: "LATER")
    tracker = rc.Tracker(config, False, str(path))             # restart: resent at once,
    asyncio.run(tracker.queues_result([_q("v", "a", ready=70)], rules, 110.0))   # first_seen kept
    queue_alerts = lambda: _queue_alerts(sent)   # noqa: E731 - each restart adds a stats baseline
    assert [a["attributes"]["datetime"] for a in queue_alerts()] == ["FIRST", "FIRST"]
    assert queue_alerts()[-1]["attributes"]["messages-ready"] == 70

    tracker = rc.Tracker(config, False, str(path))             # restart while clean: hold kept
    asyncio.run(tracker.queues_result([_q("v", "a")], rules, 120.0))
    assert len(queue_alerts()) == 2
    asyncio.run(tracker.queues_result([_q("v", "a")], rules, 140.0))
    assert _events(queue_alerts())[-1] == ("rabbitmq_check_queue_ok", "v(v)/q(a)", "ok")
    assert json.loads(path.read_text()) == {"queues": []}
    assert rc.Tracker(config, False, str(path)).queues == {}


@pytest.mark.parametrize("content", [
    "not json", '{"queues": [{"vhost": "v"}]}', '{"queues": [{"vhost": "v", "queue": 1, '
    '"first_seen": "x", "last_bad": 1}]}', '{"queues": "x"}', '[]',
])
def test_tracker_ignores_bad_queue_state(rc, tmp_path, content):
    path = tmp_path / "queues.json"
    path.write_text(content)
    assert rc.Tracker(_config(rc), False, str(path)).queues == {}


def test_missing_counts_one_alert_per_checker_and_keep_open_queue_alerts(rc, sent):
    config = _config(rc, reporting={"recovery_hold": 0, "heartbeat_interval": 5})
    tracker = rc.Tracker(config, print_only=False)
    tracker.stats["sent"] = False   # no start-up stats baseline here
    rules = rc.compile_rules(config)
    bad = _q("/", "active", ready=12000, consumers=1)
    incomplete = _q("/", "active", consumers=1)
    del incomplete["messages_ready"]
    other = _q("/", "other")
    other["messages_unacknowledged"] = None
    no_consumers = _q("/", "stream", consumers=None)               # normal for some queues

    fresh = _q("/", "fresh")
    del fresh["messages_ready"], fresh["messages_unacknowledged"]

    asyncio.run(tracker.queues_result([bad, no_consumers], rules, 0))
    assert _events(sent) == [("rabbitmq_check_queue", "v(/)/q(active)", "warning")]
    asyncio.run(tracker.queues_result([incomplete, other, no_consumers, fresh], rules, 1))
    assert len(sent) == 1                       # one poll without counts: maybe just created
    assert ("/", "active") in tracker.queues
    asyncio.run(tracker.queues_result([incomplete, other, no_consumers], rules, 2))
    assert _events(sent[1:]) == [("rabbitmq_check_stats_missing", "statistics", "warning")]
    assert sent[-1]["attributes"]["missing-metrics"] == ["messages_ready", "messages_unacknowledged"]
    assert sent[-1]["attributes"]["affected-queues"] == 2
    asyncio.run(tracker.queues_result([incomplete, other, no_consumers], rules, 7))
    # heartbeats: the open queue alert is re-sent as it was (no counts can't
    # prove a recovery), so Alerta doesn't expire it; and the stats alert
    assert [alert["event"] for alert in sent[2:]] == ["rabbitmq_check_queue", "rabbitmq_check_stats_missing"]
    assert sent[2] == sent[0]
    assert ("/", "active") in tracker.queues                 # the queue alert is still open
    asyncio.run(tracker.queues_result([_q("/", "active"), _q("/", "other"), no_consumers], rules, 8))
    assert _events(sent)[-2:] == [
        ("rabbitmq_check_queue_ok", "v(/)/q(active)", "ok"),
        ("rabbitmq_check_stats_ok", "statistics", "ok"),
    ]
    assert sent[-1]["attributes"]["affected-queues"] == 0


def _queue_alerts(alerts):
    return [a for a in alerts if a["event"].startswith("rabbitmq_check_queue")]


def _partial(queue, *fields):
    for field in fields:
        del queue[field]
    return queue


def test_partial_counts_still_report_a_known_breach_with_heartbeats(rc, sent):
    config = _config(rc, check={"rules": [{"ready_warning": 10, "ready_critical": 100}]},
                     reporting={"heartbeat_interval": 5, "recovery_hold": 0})
    rules, tracker = rc.compile_rules(config), rc.Tracker(config, print_only=False)
    run = lambda queues, now: asyncio.run(tracker.queues_result(queues, rules, now))  # noqa: E731
    over = lambda: _partial(_q("/", "q", ready=500, consumers=1), "messages_unacknowledged")  # noqa: E731
    run([over()], 0)
    assert _events(_queue_alerts(sent)) == [("rabbitmq_check_queue", "v(/)/q(q)", "critical")]
    run([over()], 3)
    assert len(_queue_alerts(sent)) == 1                    # not due yet
    run([over()], 5)
    assert _events(_queue_alerts(sent)) == [("rabbitmq_check_queue", "v(/)/q(q)", "critical")] * 2


def test_partial_counts_never_downgrade_or_recover_an_open_alert(rc, sent):
    config = _config(rc, check={"rules": [{"ready_warning": 10, "ready_critical": 100,
                                           "unacked_warning": 10, "unacked_critical": 100}]},
                     reporting={"heartbeat_interval": 5, "recovery_hold": 0})
    rules, tracker = rc.compile_rules(config), rc.Tracker(config, print_only=False)
    tracker.stats["sent"] = False   # no start-up stats baseline here
    run = lambda queues, now: asyncio.run(tracker.queues_result(queues, rules, now))  # noqa: E731
    run([_q("/", "q", ready=20, unacked=500, consumers=1)], 0)          # critical from unacked
    assert _events(sent) == [("rabbitmq_check_queue", "v(/)/q(q)", "critical")]
    first = sent[0]
    # unacked missing; ready alone says warning: no downgrade, heartbeat the critical
    run([_partial(_q("/", "q", ready=20, consumers=1), "messages_unacknowledged")], 5)
    assert _queue_alerts(sent) == [first, first]
    # ready missing; unacked alone says fine: no recovery, heartbeat again
    run([_partial(_q("/", "q", unacked=0, consumers=1), "messages_ready")], 10)
    assert _queue_alerts(sent) == [first] * 3 and ("/", "q") in tracker.queues
    # a complete healthy sample recovers as before
    run([_q("/", "q", consumers=1)], 11)
    assert _queue_alerts(sent)[-1]["event"] == "rabbitmq_check_queue_ok"


def test_stats_ok_baseline_once_after_start(rc, sent):
    config = _config(rc, reporting={"heartbeat_interval": 5, "recovery_hold": 0})
    rules, tracker = rc.compile_rules(config), rc.Tracker(config, print_only=False)
    run = lambda now: asyncio.run(tracker.queues_result([_q("/", "q", consumers=1)], rules, now))  # noqa: E731
    incomplete = _partial(_q("/", "q", consumers=1), "messages_ready")
    asyncio.run(tracker.queues_result([incomplete], rules, 0))
    assert sent == []                       # not every queue counted: no verdict yet
    run(1)
    assert _events(sent) == [("rabbitmq_check_stats_ok", "statistics", "ok")]
    run(2)
    run(10)
    assert len(sent) == 1                   # a baseline, not an ok heartbeat


@pytest.mark.parametrize("override, message", [
    ({"check": {"interval": "never"}}, "check.interval: must be a number > 0"),
    ({"check": {"interval": 0}}, "check.interval: must be a number > 0"),
    ({"rabbitmq": {"timeout": float("inf")}}, "rabbitmq.timeout: must be a number > 0"),
    ({"rabbitmq": {"url": "ftp://x"}}, "rabbitmq.url: must be auto or a usable URL: must be an http(s):// URL"),
    ({"rabbitmq": {"url": "https://localhost:abc"}}, "rabbitmq.url: must be auto or a usable URL: "
                                                     "invalid port in 'https://localhost:abc'"),
    ({"rabbitmq": {"url": "http://h:99999"}}, "invalid port in 'http://h:99999'"),
    ({"rabbitmq": {"url": "http://:15672"}}, "no hostname in 'http://:15672'"),
    # H9 of #1: credentials belong in user/password; the message hides them
    ({"rabbitmq": {"url": "http://u:s3cret@h:x"}}, "must not hold a user name or password (use rabbitmq.user and rabbitmq.password): 'http://h:x'"),
    ({"rabbitmq": {"url": "https://u:s3cret@h:15672"}}, "must not hold a user name or password (use rabbitmq.user and rabbitmq.password): 'https://h:15672'"),
    ({"rabbitmq": {"auto_urls": ["http://u:p@127.0.0.1:15672"]}}, "rabbitmq.auto_urls[0]: must not hold a user name"),
    ({"rabbitmq": {"auto_urls": ["http://a:15672", "http://b:15672", "https://c:abc"]}},
     "rabbitmq.auto_urls[2]: invalid port in 'https://c:abc'"),
    ({"rabbitmq": {"auto_urls": ["http://a:15672", 5]}}, "rabbitmq.auto_urls[1]: must be an http(s):// URL"),
    ({"rabbitmq": {"auto_urls": []}}, "rabbitmq.auto_urls: must be a non-empty list"),
    ({"rabbitmq": {"password": None}}, "rabbitmq.password: must be a string"),
    ({"reporting": {"recovery_hold": -1}}, "reporting.recovery_hold: must be a number >= 0"),
    ({"alert": "x"}, "alert: must be a mapping"),
    ({"check": {"rules": [{"ready_warnin": 1}]}}, "check.rules[0]"),
])
def test_validate_config_rejects_unusable_values(rc, override, message):
    config = rc.deep_merge(rc.DEFAULTS, override)
    with pytest.raises(ValueError, match=re.escape(message)):
        rc.validate_config(config)


@pytest.mark.parametrize("url", ["http://rmq", "https://rmq:15671/", "http://[::1]:15672", "http://10.0.0.1:15672"])
def test_validate_config_accepts_usable_urls(rc, url):
    rc.validate_config(_config(rc, rabbitmq={"url": url}))
    rc.validate_config(_config(rc, rabbitmq={"url": "auto", "auto_urls": [url]}))


def test_invalid_url_message_never_shows_the_password(rc):
    with pytest.raises(ValueError) as exc:
        rc.validate_config(_config(rc, rabbitmq={"url": "http://u:s3cret@h:x"}))
    assert "s3cret" not in str(exc.value)


def test_validate_config_accepts_defaults_and_zero_reporting(rc):
    config = _config(rc, reporting={"recovery_hold": 0}, rabbitmq={"url": "https://rmq:15672"})
    assert len(rc.validate_config(config)) == 1


def test_queue_alert_shape(rc):
    config = _config(rc, alert={"client": "acme"})
    finding = ("critical", [("no_consumers", 7, 1.0, "critical"), ("ready", 7, 5.0, "warning")])
    alert = rc.build_queue_alert(config, ("shop", "orders"), finding, _q("shop", "orders", ready=7), "WALL")
    assert alert["resource"] == "host.example:rabbitmq:v(shop)/q(orders)"
    assert alert["group"] == "host.example" and alert["client"] == "acme"
    assert alert["text"] == "RabbitMQ queue shop/orders: backlog without consumers"
    assert alert["value"] == "ready, no consumers 7 >= 1"
    assert alert["attributes"]["violations"] == [
        "ready, no consumers 7 >= 1 (critical)", "ready 7 >= 5 (warning)"]
    assert alert["correlate"] == ["rabbitmq_check_queue_ok"] and alert["timeout"] == 1800


@pytest.mark.parametrize("key, suffix", [
    (("a/b", "c"), "v(a/b)/q(c)"),
    (("a", "b/c"), "v(a)/q(b/c)"),
    (("a)/q(b", "c"), "v(a%29/q%28b)/q(c)"),
    (("a", "b)/q(c"), "v(a)/q(b%29/q%28c)"),
    (("a%29", "c"), "v(a%2529)/q(c)"),
])
def test_queue_resource_delimits_and_encodes_names(rc, key, suffix):
    config = _config(rc)
    queue = _q(*key, ready=12)
    finding = ("warning", [("ready", 12, 10, "warning")])
    for state in (finding, None):
        alert = rc.build_queue_alert(config, key, state, queue, "WALL")
        assert alert["resource"] == "host.example:rabbitmq:" + suffix
        assert (alert["attributes"]["vhost"], alert["attributes"]["queue"]) == key


def test_check_config_hides_password(rc, tmp_path, monkeypatch, capsys):
    pytest.importorskip("yaml")
    path = tmp_path / "c.yaml"
    path.write_text("rabbitmq: {password: s3cret}\n")
    monkeypatch.setattr(sys, "argv", ["rabbitmq_check.py", "--config", str(path), "--check-config"])
    assert rc.main() == 0
    out = capsys.readouterr().out
    assert "s3cret" not in out and "password: '***'" in out


# ── restart loop (shared mechanism with redis_check) ──────────────────────────

def test_restart_loop_alert_after_max_unclean_starts(rc, sent, tmp_path):
    config = _config(rc, ops={"state_file": str(tmp_path / "s.json")})
    path = config["ops"]["state_file"]
    for now in range(7):
        state = asyncio.run(rc.track_start(config, path, False, now=float(now)))
    assert _events(sent) == [("rabbitmq_check_restart_loop", "checker", "critical")]
    rc.mark_clean_stop(path, state)
    asyncio.run(rc.track_start(config, path, False, now=8.0))
    assert len(sent) == 1               # a clean stop doesn't count


def test_a_redirect_is_not_followed_with_the_credentials(rc):
    # H9 of #1: urllib would resend Authorization to the redirect target.
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = "http://127.0.0.1:{}".format(server.server_port)
        with pytest.raises(rc.ApiError) as exc:
            rc.fetch_queues(_config(rc, rabbitmq={"url": url}), rc.Endpoint(url))
    finally:
        server.shutdown()
    assert exc.value.reason == "http_error" and "302" in str(exc.value)
    assert [path for path, _ in seen] == ["/api/queues?columns=" + rc.QUEUE_COLUMNS]


@pytest.mark.parametrize("url, loopback", [
    ("https://127.0.0.1:15672", True), ("https://127.8.0.1:1", True), ("https://[::1]:15672", True),
    ("https://localhost:15672", True), ("https://rmq.example:15672", False),
    ("https://10.0.0.5:15672", False), ("https://localhost.example:1", False)])
def test_only_loopback_auto_urls_skip_certificate_checks(rc, monkeypatch, url, loopback):
    assert rc.is_loopback(url) is loopback
    used = []
    real = rc.unverified_context
    monkeypatch.setattr(rc, "unverified_context", lambda: used.append(url) or real())
    rc.find_endpoint(_config(rc, rabbitmq={"auto_urls": [url.rsplit(":", 1)[0] + ":9"], "timeout": 1}))
    assert bool(used) is loopback
