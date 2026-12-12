#!{{ grains['pythonexecutable'] }}
# Rendered by Salt as a Jinja template (blocks/script.py): no Jinja syntax
# beyond the shebang - see tests/test_scripts.py.
"""appsvc-rabbitmq: vhosts, users and permissions of one RabbitMQ broker, for
the appsvc `rabbitmq` block.

Run by the appsvc formula straight from salt:// (blocks/rabbitmq.py, Salt
`cmd.script` in `stateful` mode); nothing is installed on the host.

    appsvc-rabbitmq apply [--dry-run]       (JSON on stdin)

Stdout is Salt stateful output, one JSON object and nothing else:
    {"changed": true|false, "comment": "..."}
Step logs go to stderr. Exit codes: 0 ok, 1 error. Passwords, hashes, the
Authorization header and response bodies are never printed.

stdin is the declared state of one endpoint:
    {"api": {"url": "http://127.0.0.1:15672", "user": "...", "password": "..."},
     "vhosts": {"app_jobs": "present", "legacy": "absent"},
     "users": {"app": {"absent": false, "password": "...", "tags": ["management"]},
               "old": {"absent": true} },
     "permissions": [{"user": "app", "vhost": "app_jobs",
                      "configure": ".*", "write": ".*", "read": ".*"}]}

The broker is read once, with GET /api/definitions (vhosts, users with their
password hashes, permissions); a failed or malformed read fails the run before any write. The declared state is
diffed against it and only the needed calls are made, in this order: create
vhosts, create or update users, put permissions, delete absent users, delete
absent vhosts. Anything not declared is left alone, permissions included.

Passwords are always written as SHA-256 hashes (`password_hash` =
base64(salt + sha256(salt + password)), 4 random salt bytes), never as a
plaintext `password`. An existing user's password is compared by recomputing
the stored SHA-256 hash with its salt; any other stored algorithm is rewritten
once as SHA-256. A tags-only change sends the stored hash back unchanged.
Standard library only.

RabbitMQ 4 hides `password_hash` from /api/users, so the broker is read from
/api/definitions instead (one call, 3.x and 4.x alike). There is no login
fallback: the stored hash is always recomputed.
"""

import argparse
import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

SHA256 = "rabbit_password_hashing_sha256"
TIMEOUT = 30


class Failure(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would resend the credentials to wherever it points."""

    def redirect_request(self, *args, **kwargs):
        return None


def stateful(changed, comment):
    return json.dumps({"changed": bool(changed), "comment": comment})


def log(message):
    print(message, file=sys.stderr, flush=True)


def seg(name):
    """A name as one URL path segment ("/" becomes %2F)."""
    return urllib.parse.quote(name, safe="")


def make_hash(password, salt=None):
    salt = os.urandom(4) if salt is None else salt
    return base64.b64encode(salt + hashlib.sha256(salt + password.encode()).digest()).decode()


def hash_matches(stored, password):
    """True when the stored SHA-256 hash (base64 of salt + digest) is `password`'s."""
    try:
        raw = base64.b64decode(stored, validate=True)
    except (ValueError, TypeError):
        return False
    if len(raw) <= 4:
        return False
    return raw[4:] == hashlib.sha256(raw[:4] + password.encode()).digest()


def tag_set(value):
    if isinstance(value, str):
        return {tag.strip() for tag in value.split(",") if tag.strip()}
    return set(value)


class Api:
    def __init__(self, url, user, password):
        self.base = url.rstrip("/")
        token = base64.b64encode("{}:{}".format(user, password).encode()).decode()
        self.headers = {"Authorization": "Basic " + token, "Accept": "application/json"}
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def call(self, method, path, body=None):
        """The decoded JSON of a response (None when it has no body). Raises
        Failure with the HTTP status; the response body is not kept."""
        data = None
        headers = dict(self.headers)
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base + "/api" + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=TIMEOUT) as response:
                raw = response.read()
        except urllib.error.HTTPError as err:
            raise Failure("HTTP {}".format(err.code))
        except (urllib.error.URLError, OSError) as err:
            raise Failure("no answer ({})".format(getattr(err, "reason", None) or type(err).__name__))
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise Failure("the answer is not JSON")


def read_broker(api):
    """(vhost names, users by name, permissions by (user, vhost)), from one
    GET /api/definitions. Every key and field used is required."""
    try:
        definitions = api.call("GET", "/definitions")
    except Failure as err:
        raise Failure("reading /definitions: {}".format(err))

    def entries(key, fields):
        items = definitions.get(key) if isinstance(definitions, dict) else None
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise Failure("reading /definitions: {} is missing or not a list of objects".format(key))
        for item in items:
            missing = [field for field in fields if field not in item]
            if missing:
                raise Failure("reading /definitions: a {} entry lacks {}".format(key, ", ".join(missing)))
        return items

    vhosts = set()
    for item in entries("vhosts", ("name",)):
        if not isinstance(item["name"], str):
            raise Failure("reading /definitions: a vhost name is not a string")
        vhosts.add(item["name"])
    users = {}
    for item in entries("users", ("name", "password_hash", "hashing_algorithm", "tags")):
        tags = item["tags"]
        if not all(isinstance(item[key], str) for key in ("name", "password_hash", "hashing_algorithm")) or \
                not (isinstance(tags, str) or (isinstance(tags, list) and all(isinstance(tag, str) for tag in tags))):
            raise Failure("reading /definitions: a user entry has the wrong types")
        users[item["name"]] = {"hash": item["password_hash"], "algorithm": item["hashing_algorithm"],
                               "tags": tag_set(tags)}
    permissions = {}
    for item in entries("permissions", ("user", "vhost", "configure", "write", "read")):
        if not all(isinstance(item[key], str) for key in ("user", "vhost", "configure", "write", "read")):
            raise Failure("reading /definitions: a permission entry has the wrong types")
        permissions[(item["user"], item["vhost"])] = (item["configure"], item["write"], item["read"])
    return vhosts, users, permissions


def read_request():
    """The declared state on stdin, validated."""
    try:
        request = json.load(sys.stdin)
    except ValueError:
        raise Failure("stdin is not valid JSON")
    keys = {"api", "vhosts", "users", "permissions"}
    if not isinstance(request, dict) or set(request) != keys:
        raise Failure("stdin must be an object with {}".format(", ".join(sorted(keys))))
    api = request["api"]
    if not isinstance(api, dict) or set(api) != {"url", "user", "password"} or \
            not all(isinstance(value, str) and value for value in api.values()):
        raise Failure("api needs non-empty strings: url, user, password")
    if not isinstance(request["vhosts"], dict) or \
            not all(isinstance(n, str) and s in ("present", "absent") for n, s in request["vhosts"].items()):
        raise Failure("vhosts must map names to present or absent")
    if not isinstance(request["users"], dict):
        raise Failure("users must be an object")
    for name, user in request["users"].items():
        if not isinstance(user, dict) or not isinstance(user.get("absent"), bool):
            raise Failure("user {}: absent must be a boolean".format(name))
        if not user["absent"] and (not isinstance(user.get("password"), str) or not user["password"]
                                   or not isinstance(user.get("tags"), list)
                                   or not all(isinstance(tag, str) for tag in user["tags"])):
            raise Failure("user {}: needs a password and a list of tags".format(name))
    if not isinstance(request["permissions"], list) or not all(
            isinstance(p, dict) and all(isinstance(p.get(k), str) for k in ("user", "vhost", "configure", "write", "read"))
            for p in request["permissions"]):
        raise Failure("permissions must be a list of {user, vhost, configure, write, read}")
    return request


def plan_operations(request, vhosts, users, permissions):
    """[(comment, method, path, body)] in execution order."""
    creates, user_ops, grants, user_deletes, vhost_deletes = [], [], [], [], []
    for name, state in sorted(request["vhosts"].items()):
        if state == "present" and name not in vhosts:
            creates.append(("vhost {} created".format(name), "PUT", "/vhosts/" + seg(name), {}))
        elif state == "absent" and name in vhosts:
            vhost_deletes.append(("vhost {} deleted".format(name), "DELETE", "/vhosts/" + seg(name), None))
    for name, user in sorted(request["users"].items()):
        stored = users.get(name)
        if user["absent"]:
            if stored is not None:
                user_deletes.append(("user {} deleted".format(name), "DELETE", "/users/" + seg(name), None))
            continue
        tags = sorted(set(user["tags"]))
        body = {"hashing_algorithm": SHA256, "tags": ",".join(tags)}
        if stored is None:
            body["password_hash"] = make_hash(user["password"])
            user_ops.append(("user {} created".format(name), "PUT", "/users/" + seg(name), body))
            continue
        notes = []
        if stored["algorithm"] == SHA256:
            if hash_matches(stored["hash"], user["password"]):
                # a tags-only change sends the stored hash back unchanged
                body["password_hash"] = stored["hash"]
            else:
                body["password_hash"] = make_hash(user["password"])
                notes.append("user {}: password changed".format(name))
        else:
            body["password_hash"] = make_hash(user["password"])
            notes.append("user {}: password rehashed ({} -> sha256)".format(name, stored["algorithm"] or "unknown"))
        if stored["tags"] != set(tags):
            notes.append("user {}: tags changed".format(name))
        if notes:
            # one PUT, one entry per change in the report
            user_ops.append((notes, "PUT", "/users/" + seg(name), body))
    for item in sorted(request["permissions"], key=lambda p: (p["user"], p["vhost"])):
        wanted = (item["configure"], item["write"], item["read"])
        if permissions.get((item["user"], item["vhost"])) != wanted:
            grants.append(("permission {}@{} set".format(item["user"], item["vhost"]), "PUT",
                           "/permissions/{}/{}".format(seg(item["vhost"]), seg(item["user"])),
                           {"configure": wanted[0], "write": wanted[1], "read": wanted[2]}))
    return creates + user_ops + grants + user_deletes + vhost_deletes


def main(argv=None):
    parser = argparse.ArgumentParser(prog="appsvc-rabbitmq", description=" ".join(__doc__.split("\n\n")[0].split()))
    commands = parser.add_subparsers(dest="command", required=True)
    apply = commands.add_parser("apply")
    apply.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    done = []

    def fail(message):
        print(message, file=sys.stderr)
        print(stateful(bool(done), "; ".join(done + ["failed: " + message])))
        return 1

    try:
        request = read_request()
        api = Api(request["api"]["url"], request["api"]["user"], request["api"]["password"])
        vhosts, users, permissions = read_broker(api)
        operations = plan_operations(request, vhosts, users, permissions)
    except Failure as err:
        return fail(str(err))
    for comment, method, path, body in operations:
        comments = comment if isinstance(comment, list) else [comment]
        if args.dry_run:
            done.extend("would: " + c for c in comments)
            continue
        log("+ {} /api{}".format(method, path))
        try:
            api.call(method, path, body)
        except Failure as err:
            return fail("{} ({} /api{}): {}".format("; ".join(comments), method, path, err))
        done.extend(comments)
    print(stateful(bool(done), "; ".join(done) or "no changes"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
