#!{{ grains['pythonexecutable'] }}
# Rendered by Salt as a Jinja template (blocks/script.sls): no Jinja syntax
# beyond the shebang - see tests/test_scripts.py.
"""appsvc-unit: activate one systemd .service unit (system or user scope).

Run by the appsvc formula straight from salt:// (blocks/systemd_unit.sls,
Salt `cmd.script` in `stateful` mode); nothing is installed on the host. Salt only orders the calls; all
logic is here.

    appsvc-unit [--user USER] [--dry-run] mark      UNIT
    appsvc-unit [--user USER] [--dry-run] reconcile UNIT
    appsvc-unit [--user USER] [--dry-run] delete    UNIT --path PATH
    appsvc-unit [--user USER]             status    UNIT

Stdout is Salt stateful output, one JSON object and nothing else:
    {"changed": true|false, "comment": "..."}
(JSON, not the `changed=yes comment=...` line form: Salt splits that form on
every "=" and takes only the last line, so a multi-line systemctl error or a
"--machine=u@" in a comment would fail the parse.) Step logs go to stderr. Exit codes: 0 ok, 1 error, 2 unsupported systemd.
Standard library only.
"""

import argparse
import json
import os
import pwd
import re
import shlex
import subprocess
import sys
import time

UNIT_RE = re.compile(r"^[A-Za-z0-9:_.-]+\.service$")
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]*\$?$")
MIN_USER_SYSTEMD = 248
STATIC_STATES = ("static", "indirect", "generated", "transient")
LIVE_STATES = ("active", "activating", "reloading")
PROPS = ("LoadState", "ActiveState", "UnitFileState", "NeedDaemonReload")


class Failure(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


def run_dir():
    return os.environ.get("APPSVC_UNIT_RUN_DIR", "/run/appsvc")


def linger_dir():
    return os.environ.get("APPSVC_UNIT_LINGER_DIR", "/var/lib/systemd/linger")


def log(message):
    print(message, file=sys.stderr, flush=True)


class Unit:
    def __init__(self, unit, user, dry_run):
        self.unit, self.user, self.dry_run = unit, user, dry_run
        self.changed = False
        self.comments = []

    # -- helpers -------------------------------------------------------------
    @property
    def prefix(self):
        return ["systemctl", "--user", "--machine={}@".format(self.user)] if self.user else ["systemctl"]

    def marker(self):
        sub = os.path.join("user", self.user) if self.user else "system"
        return os.path.join(run_dir(), sub, self.unit + ".restart")

    def systemctl(self, *args, expect=(0,)):
        cmd = self.prefix + list(args)
        log("+ " + " ".join(shlex.quote(c) for c in cmd))
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode not in expect:
            raise Failure("{} exited {}: {}".format(" ".join(cmd), result.returncode, result.stderr.strip()))
        return result

    def query(self):
        out = self.systemctl("show", "-p", ",".join(PROPS), self.unit).stdout
        props = dict.fromkeys(PROPS, "")
        for line in out.splitlines():
            key, sep, value = line.partition("=")
            if sep and key in props:
                props[key] = value.strip()
        return props

    def did(self, comment, changed=True):
        self.comments.append(comment)
        self.changed = self.changed or changed

    def act(self, verb, *args):
        """Run a mutating systemctl verb, or only record it under --dry-run."""
        if self.dry_run:
            self.did("would " + " ".join((verb,) + args))
        else:
            self.systemctl(verb, *args)
            self.did(" ".join((verb,) + args))

    # -- user preflight ------------------------------------------------------
    def systemd_version(self):
        out = subprocess.run(["systemctl", "--version"], capture_output=True, text=True).stdout
        match = re.match(r"systemd\s+(\d+)", out)
        if not match:
            raise Failure("cannot parse `systemctl --version` output: {!r}".format(out[:80]))
        return int(match.group(1))

    def preflight(self, enable_linger):
        version = self.systemd_version()
        if version < MIN_USER_SYSTEMD:
            raise Failure("user units need systemd >= {} (--machine=<user>@), this host has {}; "
                          "upgrade the OS (Debian 11 and Ubuntu 20.04 are EOL)".format(MIN_USER_SYSTEMD, version),
                          code=2)
        try:
            uid = pwd.getpwnam(self.user).pw_uid
        except KeyError:
            if self.dry_run:
                # test=True: the account usually comes from an earlier state of
                # the same run, which a dry run doesn't apply either.
                return None
            raise Failure("user {} does not exist".format(self.user))
        lingering = os.path.exists(os.path.join(linger_dir(), self.user))
        if not lingering and enable_linger:
            if self.dry_run:
                self.did("would enable linger for " + self.user)
            else:
                log("+ loginctl enable-linger " + self.user)
                result = subprocess.run(["loginctl", "enable-linger", self.user], capture_output=True, text=True)
                if result.returncode:
                    raise Failure("loginctl enable-linger {} exited {}: {}".format(
                        self.user, result.returncode, result.stderr.strip()))
                self.did("enabled linger for " + self.user)
                self.wait_user_manager(uid)
        return lingering

    def wait_user_manager(self, uid):
        deadline = time.monotonic() + 15
        while True:
            result = subprocess.run(["systemctl", "is-active", "user@{}.service".format(uid)],
                                    capture_output=True, text=True)
            if result.returncode == 0:
                return
            if time.monotonic() >= deadline:
                raise Failure("user@{}.service did not become active within 15s".format(uid))
            time.sleep(0.5)

    # -- commands ------------------------------------------------------------
    def mark(self):
        marker = self.marker()
        if os.path.exists(marker):
            self.did("restart already pending", changed=False)
        elif self.dry_run:
            self.did("would mark restart pending")
        else:
            os.makedirs(os.path.dirname(marker), mode=0o755, exist_ok=True)
            with open(marker, "a"):
                pass
            os.chmod(marker, 0o644)
            self.did("restart pending")

    def reconcile(self):
        if self.user and self.preflight(enable_linger=True) is None and self.dry_run:
            self.did("user {} does not exist yet: would enable linger, then daemon-reload, enable "
                     "and start {}".format(self.user, self.unit))
            return
        props = self.query()
        if props["NeedDaemonReload"] == "yes" or props["LoadState"] == "not-found":
            self.act("daemon-reload")
            if not self.dry_run:
                props = self.query()
                if props["LoadState"] == "not-found":
                    raise Failure("{} still not-found after daemon-reload: unit file missing?".format(self.unit))
        marker_exists = os.path.exists(self.marker())
        state = props["UnitFileState"]
        if state == "masked":
            raise Failure("{} is masked; unmask by hand".format(self.unit))
        if state in STATIC_STATES:
            pass
        elif state == "enabled":
            if marker_exists:
                self.act("reenable", self.unit)
        else:
            self.act("enable", self.unit)
        if marker_exists:
            self.act("restart", self.unit)
            if not self.dry_run:
                try:
                    os.remove(self.marker())
                except FileNotFoundError:
                    pass
        elif props["ActiveState"] not in LIVE_STATES:
            self.act("start", self.unit)
        if not self.changed:
            self.did("{}, {}".format(state or "enabled", props["ActiveState"]), changed=False)

    def delete(self, path):
        if self.user:
            lingering = self.preflight(enable_linger=False)
            if lingering is None:  # dry run, no such user: nothing of theirs to delete
                self.did("user {} does not exist".format(self.user), changed=False)
                return
        else:
            lingering = True
        if not os.path.exists(path):
            self.did("{} absent".format(path), changed=False)
            return
        if not lingering:
            self.did("linger is off, user manager not running: skipped disable", changed=False)
        elif self.query()["LoadState"] != "not-found":
            self.act("disable", "--now", self.unit)
        if self.dry_run:
            self.did("would remove {} and {}".format(path, self.marker()))
            self.did("would daemon-reload", changed=True)
            return
        for target in (path, self.marker()):
            try:
                os.remove(target)
            except FileNotFoundError:
                pass
        self.did("removed " + path)
        if lingering:
            self.systemctl("daemon-reload")
            self.did("daemon-reload")

    def status(self):
        lines = []
        if self.user:
            lines.append("systemd_version={}".format(self.systemd_version()))
            lines.append("linger={}".format("yes" if os.path.exists(os.path.join(linger_dir(), self.user)) else "no"))
        props = self.query()
        lines += ["{}={}".format(k, props[k]) for k in PROPS]
        lines.append("restart_marker={}".format("pending" if os.path.exists(self.marker()) else "none"))
        return lines


def stateful(changed, comment):
    return json.dumps({"changed": bool(changed), "comment": comment})


def main(argv=None):
    parser = argparse.ArgumentParser(prog="appsvc-unit", description=__doc__.split("\n")[1])
    parser.add_argument("--user")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("command", choices=("mark", "reconcile", "delete", "status"))
    parser.add_argument("unit")
    parser.add_argument("--path")
    args = parser.parse_args(argv)

    def fail(message, code=1, changed=False):
        print(message, file=sys.stderr)
        print(stateful(changed, "failed: " + message))
        return code

    if not UNIT_RE.fullmatch(args.unit):
        return fail("invalid unit name {!r}".format(args.unit))
    if args.user is not None and not USER_RE.fullmatch(args.user):
        return fail("invalid user name {!r}".format(args.user))
    if args.command == "delete" and not args.path:
        return fail("delete needs --path")
    unit = Unit(args.unit, args.user, args.dry_run)
    try:
        if args.command == "status":
            print("\n".join(unit.status()))
            return 0
        if args.command == "mark":
            unit.mark()
        elif args.command == "reconcile":
            unit.reconcile()
        else:
            unit.delete(args.path)
    except Failure as err:
        return fail(str(err), err.code, unit.changed)
    except OSError as err:
        return fail(str(err), 1, unit.changed)
    print(stateful(unit.changed, "; ".join(unit.comments)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
