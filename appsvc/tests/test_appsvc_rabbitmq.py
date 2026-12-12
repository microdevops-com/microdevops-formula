"""files/scripts/appsvc_rabbitmq/appsvc_rabbitmq.py against a fake management API."""

import base64
import copy
import hashlib
import http.server
import json
import os
import subprocess
import sys
import threading
import urllib.parse

import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "files", "scripts", "appsvc_rabbitmq", "appsvc_rabbitmq.py")
SHA256 = "rabbit_password_hashing_sha256"
PASSWORD = "sentinel-user-pw-1"
ADMIN_PASSWORD = "sentinel-admin-pw-2"
ALL = [".*", ".*", ".*"]


def sha256_hash(password, salt=b"\x01\x02\x03\x04"):
    return base64.b64encode(salt + hashlib.sha256(salt + password.encode()).digest()).decode()


def sha512_hash(password, salt=b"\x01\x02\x03\x04"):
    return base64.b64encode(salt + hashlib.sha512(salt + password.encode()).digest()).decode()


class Broker:
    """In-memory broker plus the log of every request."""

    def __init__(self):
        self.vhosts = {"/"}
        self.users = {}             # name -> {"password_hash", "hashing_algorithm", "tags": str}
        self.permissions = {}       # (user, vhost) -> (c, w, r)
        self.requests = []          # (method, raw path, body, Authorization)
        self.fail = {}              # (method, decoded path) -> status
        self.raw_reply = {}         # decoded GET path -> body bytes
        self.tags_as_list = False   # 4.x sends tags as a list, 3.x as a comma string

    @property
    def writes(self):
        return [r for r in self.requests if r[0] != "GET"]


def make_handler(broker):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _answer(self, status, body=None):
            data = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _handle(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            body = json.loads(raw) if raw else None
            broker.requests.append((self.command, self.path, body, self.headers.get("Authorization")))
            parts = [urllib.parse.unquote(p) for p in self.path.split("/")[2:]]
            decoded = "/" + "/".join(parts)
            status = broker.fail.get((self.command, decoded))
            if status:
                return self._answer(status, {"error": "leaky body " + ADMIN_PASSWORD})
            if self.command == "GET":
                if decoded in broker.raw_reply:
                    return self._answer(200, broker.raw_reply[decoded])
                if parts == ["definitions"]:
                    users = [dict(name=n, password_hash=u["password_hash"], hashing_algorithm=u["hashing_algorithm"],
                                  tags=u["tags"].split(",") if broker.tags_as_list and u["tags"] else u["tags"])
                             for n, u in sorted(broker.users.items())]
                    return self._answer(200, {
                        "rabbit_version": "x", "users": users,
                        "vhosts": [{"name": v} for v in sorted(broker.vhosts)],
                        "permissions": [dict(user=u, vhost=v, configure=c, write=w, read=r)
                                        for (u, v), (c, w, r) in sorted(broker.permissions.items())]})
                return self._answer(404)
            if self.command == "PUT" and parts[0] == "vhosts":
                broker.vhosts.add(parts[1])
            elif self.command == "PUT" and parts[0] == "users":
                broker.users[parts[1]] = {k: body[k] for k in ("password_hash", "hashing_algorithm", "tags")}
            elif self.command == "PUT" and parts[0] == "permissions":
                broker.permissions[(parts[2], parts[1])] = (body["configure"], body["write"], body["read"])
            elif self.command == "DELETE" and parts[0] == "vhosts":
                broker.vhosts.discard(parts[1])
            elif self.command == "DELETE" and parts[0] == "users":
                broker.users.pop(parts[1], None)
            else:
                return self._answer(400)
            self._answer(201 if self.command == "PUT" else 204)

        do_GET = do_PUT = do_DELETE = _handle

    return Handler


@pytest.fixture
def broker():
    broker = Broker()
    server = http.server.HTTPServer(("127.0.0.1", 0), make_handler(broker))
    broker.url = "http://127.0.0.1:{}".format(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    yield broker
    server.shutdown()
    server.server_close()


def payload(broker, vhosts=None, users=None, permissions=None, url=None):
    return copy.deepcopy({"api": {"url": url or broker.url, "user": "admin", "password": ADMIN_PASSWORD},
                          "vhosts": vhosts or {}, "users": users or {}, "permissions": permissions or []})


def run(request, *flags):
    result = subprocess.run([sys.executable, SCRIPT, "apply"] + list(flags), input=json.dumps(request),
                            capture_output=True, text=True)
    assert PASSWORD not in result.stdout + result.stderr
    assert ADMIN_PASSWORD not in result.stdout + result.stderr
    return result


def report(result):
    out = json.loads(result.stdout)     # one JSON object and nothing else
    return out["changed"], out["comment"].split("; ")


def perm(user, vhost, triple=ALL):
    return {"user": user, "vhost": vhost, "configure": triple[0], "write": triple[1], "read": triple[2]}


APP = {"app": {"absent": False, "password": PASSWORD, "tags": ["management"]}}


def full(broker):
    return payload(broker, {"app_jobs": "present"}, APP, [perm("app", "app_jobs")])


def test_fresh_broker_creates_in_order(broker):
    result = run(full(broker))
    assert result.returncode == 0
    assert report(result) == (True, ["vhost app_jobs created", "user app created", "permission app@app_jobs set"])
    assert [(m, p) for m, p, _, _ in broker.writes] == [
        ("PUT", "/api/vhosts/app_jobs"), ("PUT", "/api/users/app"), ("PUT", "/api/permissions/app_jobs/app")]
    assert [b for m, p, b, _ in broker.writes][0] == {}
    assert broker.permissions[("app", "app_jobs")] == tuple(ALL)
    assert broker.users["app"]["tags"] == "management"


def test_reads_once_then_second_identical_run_writes_nothing(broker):
    run(full(broker))
    broker.requests.clear()
    result = run(full(broker))
    assert report(result) == (False, ["no changes"])
    assert broker.writes == []
    assert [(m, p) for m, p, _, _ in broker.requests] == [("GET", "/api/definitions")]


def test_basic_auth_is_sent(broker):
    run(payload(broker))
    token = base64.b64encode("admin:{}".format(ADMIN_PASSWORD).encode()).decode()
    assert {auth for _, _, _, auth in broker.requests} == {"Basic " + token}


def test_trailing_slash_and_path_prefix_in_url(broker):
    run(payload(broker, url=broker.url + "/"))
    assert broker.requests[0][1] == "/api/definitions"


def test_password_change(broker):
    run(full(broker))
    request = full(broker)
    request["users"]["app"]["password"] = "sentinel-other-pw-3"
    broker.requests.clear()
    result = run(request)
    assert report(result) == (True, ["user app: password changed"])
    assert [(m, p) for m, p, _, _ in broker.writes] == [("PUT", "/api/users/app")]
    assert broker.users["app"]["password_hash"] != sha256_hash("x")
    # the new hash verifies against the new password by the salt rule
    raw = base64.b64decode(broker.users["app"]["password_hash"])
    assert raw[4:] == hashlib.sha256(raw[:4] + b"sentinel-other-pw-3").digest()
    assert report(run(request)) == (False, ["no changes"])


def test_tags_only_change_keeps_the_stored_hash(broker):
    broker.vhosts.add("app_jobs")
    broker.users["app"] = {"password_hash": sha256_hash(PASSWORD), "hashing_algorithm": SHA256, "tags": ""}
    stored = broker.users["app"]["password_hash"]
    result = run(payload(broker, users=APP))
    assert report(result) == (True, ["user app: tags changed"])
    (_, _, body, _), = broker.writes
    assert body == {"password_hash": stored, "hashing_algorithm": SHA256, "tags": "management"}


@pytest.mark.parametrize("algorithm, hasher, label", [
    ("rabbit_password_hashing_sha512", sha512_hash, "rabbit_password_hashing_sha512"),
    ("some_future_algorithm", sha512_hash, "some_future_algorithm"),
])
def test_other_algorithms_are_rehashed_once(broker, algorithm, hasher, label):
    broker.users["app"] = {"password_hash": hasher(PASSWORD), "hashing_algorithm": algorithm, "tags": "management"}
    result = run(payload(broker, users=APP))
    assert report(result) == (True, ["user app: password rehashed ({} -> sha256)".format(label)])
    assert broker.users["app"]["hashing_algorithm"] == SHA256
    raw = base64.b64decode(broker.users["app"]["password_hash"])
    assert raw[4:] == hashlib.sha256(raw[:4] + PASSWORD.encode()).digest()
    broker.requests.clear()
    assert report(run(payload(broker, users=APP))) == (False, ["no changes"])
    assert broker.writes == []


def test_no_request_body_carries_a_plaintext_password(broker):
    run(full(broker))
    request = full(broker)
    request["users"]["app"]["password"] = "sentinel-other-pw-3"
    run(request)
    for _, _, body, _ in broker.writes:
        assert "password" not in (body or {})
        assert PASSWORD not in json.dumps(body) and "sentinel-other-pw-3" not in json.dumps(body)


def test_permission_change(broker):
    run(full(broker))
    request = full(broker)
    request["permissions"] = [perm("app", "app_jobs", ["^$", "^app\\.", ""])]
    broker.requests.clear()
    assert report(run(request)) == (True, ["permission app@app_jobs set"])
    (_, _, body, _), = broker.writes
    assert body == {"configure": "^$", "write": "^app\\.", "read": ""}


def test_undeclared_things_are_never_touched(broker):
    broker.vhosts.add("other")
    broker.users["other"] = {"password_hash": sha256_hash("x"), "hashing_algorithm": SHA256, "tags": "administrator"}
    broker.permissions[("other", "other")] = tuple(ALL)
    broker.permissions[("app", "other")] = tuple(ALL)
    run(full(broker))
    assert "other" in broker.vhosts and "other" in broker.users
    assert ("app", "other") in broker.permissions and ("other", "other") in broker.permissions


def test_absent_user_and_vhost_present_on_the_broker(broker):
    broker.vhosts.add("legacy")
    broker.users["old"] = {"password_hash": sha256_hash("x"), "hashing_algorithm": SHA256, "tags": ""}
    request = payload(broker, {"legacy": "absent"}, {"old": {"absent": True}})
    result = run(request)
    assert report(result) == (True, ["user old deleted", "vhost legacy deleted"])
    assert [(m, p) for m, p, _, _ in broker.writes] == [("DELETE", "/api/users/old"), ("DELETE", "/api/vhosts/legacy")]


def test_absent_user_and_vhost_missing_do_nothing(broker):
    request = payload(broker, {"legacy": "absent"}, {"old": {"absent": True}})
    assert report(run(request)) == (False, ["no changes"])
    assert broker.writes == []


def test_deletes_come_last(broker):
    broker.vhosts.add("legacy")
    broker.users["old"] = {"password_hash": sha256_hash("x"), "hashing_algorithm": SHA256, "tags": ""}
    request = payload(broker, {"legacy": "absent", "new": "present"}, dict(APP, old={"absent": True}),
                      [perm("app", "new")])
    run(request)
    assert [(m, p) for m, p, _, _ in broker.writes] == [
        ("PUT", "/api/vhosts/new"), ("PUT", "/api/users/app"), ("PUT", "/api/permissions/new/app"),
        ("DELETE", "/api/users/old"), ("DELETE", "/api/vhosts/legacy")]


def test_names_are_one_encoded_path_segment(broker):
    weird = "a b/c%d"
    request = payload(broker, {"/": "present", weird: "present"}, {weird: dict(APP["app"])},
                      [perm(weird, weird)])
    run(request)
    assert [p for _, p, _, _ in broker.writes] == [
        "/api/vhosts/a%20b%2Fc%25d", "/api/users/a%20b%2Fc%25d", "/api/permissions/a%20b%2Fc%25d/a%20b%2Fc%25d"]
    assert weird in broker.vhosts and weird in broker.users and (weird, weird) in broker.permissions
    request = payload(broker, {"/": "present"}, {}, [perm(weird, "/")])
    broker.users[weird] = broker.users[weird]
    run(request)
    assert broker.writes[-1][1] == "/api/permissions/%2F/a%20b%2Fc%25d"


def test_dry_run_reports_planned_changes_and_writes_nothing(broker):
    dry = run(full(broker), "--dry-run")
    assert broker.writes == []
    assert report(dry) == (True, ["would: vhost app_jobs created", "would: user app created",
                                  "would: permission app@app_jobs set"])
    changed, applied = report(run(full(broker)))
    assert changed is True and applied == [c.removeprefix("would: ") for c in report(dry)[1]]


def test_dry_run_on_a_converged_broker_is_clean(broker):
    run(full(broker))
    broker.requests.clear()
    assert report(run(full(broker), "--dry-run")) == (False, ["no changes"])


def test_a_failed_read_fails_before_any_write(broker):
    broker.fail[("GET", "/definitions")] = 500
    result = run(full(broker))
    assert result.returncode == 1
    assert broker.writes == []
    assert "HTTP 500" in result.stderr and "/definitions" in result.stderr
    assert json.loads(result.stdout)["changed"] is False


USER = {"name": "app", "password_hash": "", "hashing_algorithm": SHA256, "tags": ""}
GOOD = {"vhosts": [{"name": "/"}], "users": [USER],
        "permissions": [{"user": "app", "vhost": "/", "configure": "", "write": "", "read": ""}]}


def without(key, field=None):
    definitions = copy.deepcopy(GOOD)
    if field is None:
        del definitions[key]
    else:
        del definitions[key][0][field]
    return definitions


@pytest.mark.parametrize("definitions", [
    without("vhosts"), without("users"), without("permissions"),
    without("vhosts", "name"),
    without("users", "name"), without("users", "password_hash"), without("users", "hashing_algorithm"),
    without("users", "tags"),
    without("permissions", "user"), without("permissions", "vhost"), without("permissions", "configure"),
    without("permissions", "write"), without("permissions", "read"),
    dict(GOOD, vhosts={"name": "x"}), dict(GOOD, users=[1]), dict(GOOD, vhosts=[{"name": 3}]),
    dict(GOOD, users=[dict(USER, password_hash=None)]), dict(GOOD, users=[dict(USER, password_hash=5)]),
    dict(GOOD, users=[dict(USER, hashing_algorithm=None)]), dict(GOOD, users=[dict(USER, tags=5)]),
    dict(GOOD, users=[dict(USER, tags=[1])]),
    dict(GOOD, permissions=[{"user": "a", "vhost": "b", "configure": 1, "write": "", "read": ""}]),
    [], "text",
])
def test_a_malformed_definitions_reply_fails_before_any_write(broker, definitions):
    broker.raw_reply["/definitions"] = json.dumps(definitions).encode()
    result = run(full(broker))
    assert result.returncode == 1 and "/definitions" in result.stderr
    assert broker.writes == []


def test_not_json_fails_before_any_write(broker):
    broker.raw_reply["/definitions"] = b"not json"
    assert run(full(broker)).returncode == 1 and broker.writes == []


def test_an_empty_password_hash_is_a_mismatch_and_rewritten_once(broker):
    broker.users["app"] = {"password_hash": "", "hashing_algorithm": SHA256, "tags": "management"}
    assert report(run(payload(broker, users=APP))) == (True, ["user app: password changed"])
    assert report(run(payload(broker, users=APP))) == (False, ["no changes"])


def test_tags_as_a_comma_string_and_as_a_list(broker):
    users = {"app": {"absent": False, "password": PASSWORD, "tags": ["management", "monitoring"]}}
    for as_list in (False, True):
        broker.tags_as_list = as_list
        broker.users["app"] = {"password_hash": sha256_hash(PASSWORD), "hashing_algorithm": SHA256,
                               "tags": "monitoring,management"}
        assert report(run(payload(broker, users=users))) == (False, ["no changes"])


def test_every_run_makes_exactly_one_read(broker):
    for flags in ((), ("--dry-run",), ()):
        broker.requests.clear()
        run(full(broker), *flags)
        assert [(m, p) for m, p, _, _ in broker.requests if m == "GET"] == [("GET", "/api/definitions")]


def test_a_failed_write_stops_and_names_the_operation(broker):
    broker.fail[("PUT", "/users/app")] = 500
    result = run(full(broker))
    assert result.returncode == 1
    assert [(m, p) for m, p, _, _ in broker.writes] == [("PUT", "/api/vhosts/app_jobs"), ("PUT", "/api/users/app")]
    assert "user app created" in result.stderr and "/api/users/app" in result.stderr and "HTTP 500" in result.stderr
    out = json.loads(result.stdout)
    assert out["changed"] is True            # the vhost was created
    assert "vhost app_jobs created" in out["comment"] and "failed:" in out["comment"]
    assert "leaky body" not in result.stdout + result.stderr


def test_unreachable_broker_fails(broker):
    result = run(payload(broker, url="http://127.0.0.1:1"))
    assert result.returncode == 1 and json.loads(result.stdout)["changed"] is False


def test_a_redirect_is_not_followed(broker):
    # a 302 on a read is an error, not a second request with the credentials
    broker.fail[("GET", "/definitions")] = 302
    result = run(payload(broker))
    assert result.returncode == 1 and "HTTP 302" in result.stderr


@pytest.mark.parametrize("request_body", ["not json", "[]", json.dumps({"api": {}})])
def test_bad_stdin_fails(broker, request_body):
    result = subprocess.run([sys.executable, SCRIPT, "apply"], input=request_body, capture_output=True, text=True)
    assert result.returncode == 1 and json.loads(result.stdout)["changed"] is False


def test_hash_helpers_roundtrip():
    import importlib.util
    spec = importlib.util.spec_from_file_location("appsvc_rabbitmq", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.hash_matches(module.make_hash("pw"), "pw")
    assert not module.hash_matches(module.make_hash("pw"), "other")
    assert module.make_hash("pw", b"\x00\x00\x00\x00") == sha256_hash("pw", b"\x00\x00\x00\x00")
    assert not module.hash_matches("%%%", "pw") and not module.hash_matches("", "pw")
    assert module.make_hash("pw") != module.make_hash("pw")        # random salt
