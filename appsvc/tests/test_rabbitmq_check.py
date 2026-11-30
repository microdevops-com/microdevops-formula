import asyncio
import http.server
import importlib.util
import json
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


# ── API ───────────────────────────────────────────────────────────────────────

@pytest.fixture
def api():
    state = {"status": 200, "body": b"[]", "auth": None}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            state["auth"], state["path"] = self.headers.get("Authorization"), self.path
            self.send_response(state["status"])
            self.end_headers()
            self.wfile.write(state["body"])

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


def test_auto_endpoint_skips_unreachable_and_keeps_first_answer(rc, api, garbage_server):
    https_on_plain = api["url"].replace("http:", "https:")       # TLS handshake vs plain HTTP
    config = _config(rc, rabbitmq={"auto_urls": [https_on_plain, garbage_server,
                                                 "http://127.0.0.1:9", api["url"]]})
    endpoint, error = rc.find_endpoint(config)
    assert error is None and endpoint.url == api["url"].rstrip("/") and endpoint.context is None


def test_auto_endpoint_counts_401_as_reachable(rc, api):
    api["status"] = 401
    endpoint, error = rc.find_endpoint(_config(rc, rabbitmq={"auto_urls": [api["url"]]}))
    assert error is None and endpoint.url == api["url"].rstrip("/")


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


def test_tracker_transition_heartbeat_hold_and_ok(rc, sent):
    config = _config(rc, check={"rules": [{"ready_warning": 10, "ready_critical": 100}]},
                     reporting={"heartbeat_interval": 100, "recovery_hold": 30})
    rules, tracker = rc.compile_rules(config), rc.Tracker(config, print_only=False)
    run = lambda queues, now: asyncio.run(tracker.queues_result(queues, rules, now))  # noqa: E731

    run([_q("v", "a", ready=50), _q("v", "b")], 0)
    assert _events(sent) == [("rabbitmq_check_queue", "v/a", "warning")]
    run([_q("v", "a", ready=60)], 10)                        # same kind, no heartbeat yet
    assert len(sent) == 1
    run([_q("v", "a", ready=500)], 20)                       # severity change: transition
    assert _events(sent[1:]) == [("rabbitmq_check_queue", "v/a", "critical")]
    assert sent[1]["value"] == "ready 500 >= 100"
    run([_q("v", "a", ready=500)], 121)                      # heartbeat
    assert len(sent) == 3
    run([_q("v", "a", ready=0)], 130)                        # clean, within recovery_hold
    run([_q("v", "a", ready=0)], 140)
    assert len(sent) == 3
    run([_q("v", "a", ready=0)], 151)                        # held 30s since last bad (121)
    assert _events(sent[3:]) == [("rabbitmq_check_queue_ok", "v/a", "ok")]
    assert tracker.queues == {}


def test_tracker_gone_queue_oks_at_once_and_failed_send_retries(rc, sent):
    config = _config(rc, check={"rules": [{"ready_warning": 10}]},
                     reporting={"heartbeat_interval": 1000, "recovery_hold": 300})
    rules, tracker = rc.compile_rules(config), rc.Tracker(config, print_only=False)
    sent.result["ok"] = False
    asyncio.run(tracker.queues_result([_q("v", "a", ready=50)], rules, 0))
    asyncio.run(tracker.queues_result([_q("v", "a", ready=50)], rules, 1))  # retried, not heartbeat
    assert len(sent) == 2
    sent.result["ok"] = True
    asyncio.run(tracker.queues_result([_q("v", "a", ready=50)], rules, 2))
    asyncio.run(tracker.queues_result([], rules, 3))                         # queue deleted
    assert _events(sent)[-1] == ("rabbitmq_check_queue_ok", "v/a", "ok")
    assert tracker.queues == {}


def test_tracker_never_sends_ok_for_an_alert_it_never_delivered(rc, sent):
    config = _config(rc, check={"rules": [{"ready_warning": 10}]}, reporting={"recovery_hold": 0})
    rules, tracker = rc.compile_rules(config), rc.Tracker(config, print_only=False)
    sent.result["ok"] = False
    asyncio.run(tracker.queues_result([_q("v", "a", ready=50)], rules, 0))
    sent.clear()
    asyncio.run(tracker.queues_result([_q("v", "a")], rules, 1))
    assert sent == [] and tracker.queues == {}


def test_api_ok_is_a_heartbeat_and_errors_transition(rc, sent):
    config = _config(rc, reporting={"heartbeat_interval": 100})
    tracker = rc.Tracker(config, print_only=False)
    error = rc.ApiError("auth_error", "HTTP 401 from the management API")
    for result, now in ((None, 0), (None, 50), (None, 100), (error, 110), (error, 120), (None, 130)):
        asyncio.run(tracker.api_result(result, now))
    assert _events(sent) == [
        ("rabbitmq_check_api_ok", "api", "ok"), ("rabbitmq_check_api_ok", "api", "ok"),
        ("rabbitmq_check_api_error", "api", "critical"), ("rabbitmq_check_api_ok", "api", "ok")]
    assert sent[2]["text"] == "RabbitMQ management API: HTTP 401 from the management API"


def test_queue_alert_shape(rc):
    config = _config(rc, alert={"client": "acme"})
    finding = ("critical", [("no_consumers", 7, 1.0, "critical"), ("ready", 7, 5.0, "warning")])
    alert = rc.build_queue_alert(config, ("shop", "orders"), finding, _q("shop", "orders", ready=7), "WALL")
    assert alert["resource"] == "host.example:rabbitmq:shop/orders"
    assert alert["group"] == "host.example" and alert["client"] == "acme"
    assert alert["text"] == "RabbitMQ queue shop/orders: backlog without consumers"
    assert alert["value"] == "ready, no consumers 7 >= 1"
    assert alert["attributes"]["violations"] == [
        "ready, no consumers 7 >= 1 (critical)", "ready 7 >= 5 (warning)"]
    assert alert["correlate"] == ["rabbitmq_check_queue_ok"] and alert["timeout"] == 1800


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
