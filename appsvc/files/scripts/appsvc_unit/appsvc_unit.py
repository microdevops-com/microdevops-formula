#!{{ grains['pythonexecutable'] }}
# Rendered by Salt as a Jinja template (blocks/script.py): no Jinja syntax
# beyond the shebang - see tests/test_scripts.py.
"""appsvc-unit: activate one systemd .service unit (system or user scope).

Run by the appsvc formula straight from salt:// (blocks/systemd_unit.py,
Salt `cmd.script` in `stateful` mode); nothing is installed on the host. Salt only orders the calls; all
logic is here.

    appsvc-unit [--user USER] [--dry-run] mark      UNIT
    appsvc-unit [--user USER] [--dry-run] reconcile UNIT [--settle SECONDS]
    appsvc-unit [--user USER] [--dry-run] delete    UNIT --path PATH
    appsvc-unit [--user USER]             status    UNIT

Stdout is Salt stateful output, one JSON object and nothing else:
    {"changed": true|false, "comment": "..."}
(JSON, not the `changed=yes comment=...` line form: Salt splits that form on
every "=" and takes only the last line, so a multi-line systemctl error or a
"--machine=u@" in a comment would fail the parse.) Step logs go to stderr. Exit codes: 0 ok, 1 error, 2 unsupported systemd.

`reconcile` fails unless the unit ends up healthy. After its own restart/start
it watches the unit for --settle seconds (default 5): `failed`, a pending
auto-restart (`activating`/`auto-restart`, Restart= after a crash) or any
restart since ours fails at once; at the end it must be `active` (a oneshot
may have exited successfully). `systemctl start` returns as soon as a
Type=simple process is forked, so without this a service that dies on start
reads as a success. Without its own restart/start, a unit found waiting to
auto-restart (crash loop) fails too. The failure comment carries `systemctl
status`. The restart marker is removed only once the unit settled healthy, so
a restart that fails or doesn't settle is retried by the next reconcile.

`delete` of a user unit goes through the user manager when it runs
(`user@<uid>.service` active; linger is irrelevant, a login session keeps it
up), and removes the file, marker and *.wants/*.requires links offline when
it doesn't.
Standard library only.
"""

import argparse
import glob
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
HEALTH_PROPS = ("ActiveState", "SubState", "Result", "NRestarts", "Type")
POLL = 0.5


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

    def query(self, names=PROPS):
        out = self.systemctl("show", "-p", ",".join(names), self.unit).stdout
        props = dict.fromkeys(names, "")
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
        self.uid = uid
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

    def user_manager_active(self, uid):
        # System scope: needs no user bus, works whether or not linger is on.
        return subprocess.run(["systemctl", "is-active", "--quiet", "user@{}.service".format(uid)],
                              capture_output=True, text=True).returncode == 0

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

    # -- health --------------------------------------------------------------
    @staticmethod
    def problem(props, started):
        """Why the unit is unhealthy, or None. `started`: we just (re)started
        it, so NRestarts (reset by a manual start) must still be 0 and it must
        not have stopped."""
        active, sub, result = props["ActiveState"], props["SubState"], props["Result"] or "?"
        if active == "failed":
            return "failed (result: {})".format(result)
        if sub == "auto-restart":
            return "crash loop: exited (result: {}), waiting to auto-restart".format(result)
        if started and props["NRestarts"] not in ("", "0"):
            return "restarted {} time(s) since started (result: {})".format(props["NRestarts"], result)
        if started and active in ("inactive", "deactivating") and \
                not (props["Type"] == "oneshot" and result == "success"):
            return "exited after start (result: {})".format(result)
        if not started and active not in LIVE_STATES:
            # It was live a moment ago (or we'd have started it): it stopped
            # since, cleanly or not. A oneshot without RemainAfterExit= ends
            # here too; systemd.units rejects those at render.
            return "stopped since the first check ({}, result: {})".format(active, result)
        return None

    def unhealthy(self, problem):
        status = self.systemctl("status", "--no-pager", "--lines=10", "--full", self.unit,
                                expect=range(0, 5)).stdout.strip()
        return Failure("{} is unhealthy: {}{}".format(self.unit, problem, "\n" + status if status else ""))

    def check_started(self, settle):
        """Watch the unit we just restarted/started for `settle` seconds."""
        deadline = time.monotonic() + settle
        while True:
            props = self.query(HEALTH_PROPS)
            problem = self.problem(props, started=True)
            if problem:
                raise self.unhealthy(problem)
            if time.monotonic() >= deadline:
                break
            time.sleep(POLL)
        if props["ActiveState"] not in ("active", "reloading") and \
                not (props["Type"] == "oneshot" and props["Result"] == "success"):
            raise self.unhealthy("still {} after {:g}s".format(props["ActiveState"], settle))
        self.did("healthy after {:g}s".format(settle), changed=False)

    def reconcile(self, settle=5.0):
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
        started = False
        if marker_exists:
            self.act("restart", self.unit)
            started = True
        elif props["ActiveState"] not in LIVE_STATES:
            self.act("start", self.unit)
            started = True
        if self.dry_run:
            pass
        elif started:
            self.check_started(settle)
            # Only now: a restart whose unit fails to settle stays pending,
            # and the next reconcile restarts it again.
            if marker_exists:
                try:
                    os.remove(self.marker())
                except FileNotFoundError:
                    pass
        else:
            props = dict(props, **self.query(HEALTH_PROPS))
            problem = self.problem(props, started=False)
            if problem:
                raise self.unhealthy(problem)
        if not self.changed:
            self.did("{}, {}".format(state or "enabled", props["ActiveState"]), changed=False)

    def enablement_links(self, path):
        """Symlinks `enable` made for this unit next to its file (WantedBy=,
        RequiredBy=); a running manager removes them itself on disable."""
        unit_dir = os.path.dirname(path)
        found = []
        for kind in ("*.wants", "*.requires"):
            found += [p for p in glob.glob(os.path.join(unit_dir, kind, self.unit)) if os.path.islink(p)]
        return sorted(found)

    def delete(self, path):
        """Each leftover on its own, so a run cut off half-way (file removed,
        daemon-reload failed) is finished by the next one: the unit file, the
        restart marker, enablement links, and a manager that still has the
        unit loaded from this path. A unit of the same name loaded from
        another file (a package's) is not ours and is left alone."""
        online = True
        if self.user:
            if self.preflight(enable_linger=False) is None:  # dry run, no such user: nothing of theirs to delete
                self.did("user {} does not exist".format(self.user), changed=False)
                return
            # Linger only says whether the manager outlives logins; a session
            # can keep it running with linger off, and it can be down with
            # linger on. Act on whether it actually runs.
            online = self.user_manager_active(self.uid)
        exists = os.path.exists(path)
        links = self.enablement_links(path)
        if online:
            # A running manager removes the links itself on disable; only
            # dangling ones (the file went without a disable) are left to us.
            links = [link for link in links if not os.path.exists(link)] if not exists else []
        marker = [self.marker()] if os.path.exists(self.marker()) else []
        loaded = False
        if online:
            props = self.query(PROPS + ("FragmentPath",))
            ours = props["FragmentPath"] in ("", path)
            loaded = props["LoadState"] != "not-found" and ours
            if props["LoadState"] != "not-found" and not ours:
                self.did("{} is loaded from {}, not {}: left alone".format(
                    self.unit, props["FragmentPath"], path), changed=False)
        if not (exists or loaded or links or marker):
            self.did("{} absent".format(path), changed=False)
            return
        if loaded:
            if exists:
                self.act("disable", "--now", self.unit)
            elif props["ActiveState"] not in ("inactive", "failed"):
                self.act("stop", self.unit)     # its file is gone: disable has nothing to read
        files = ([path] if exists else []) + marker + links
        if self.dry_run:
            if online:
                if files:
                    self.did("would remove " + ", ".join(files))
                if exists or loaded:
                    self.did("would daemon-reload")
            else:
                self.did("user manager not running: would remove offline {}".format(", ".join(files)))
            return
        for target in files:
            try:
                os.remove(target)
            except FileNotFoundError:
                pass
        if online:
            if files:
                self.did("removed " + ", ".join(files))
            if exists or loaded:
                self.systemctl("daemon-reload")
                self.did("daemon-reload")
        else:
            self.did("user manager not running: removed offline {}".format(", ".join(files)))

    def status(self):
        lines = []
        if self.user:
            lines.append("systemd_version={}".format(self.systemd_version()))
            lines.append("linger={}".format("yes" if os.path.exists(os.path.join(linger_dir(), self.user)) else "no"))
            try:
                uid = pwd.getpwnam(self.user).pw_uid
            except KeyError:
                lines.append("user_manager=no such user")
            else:
                lines.append("user_manager={}".format("active" if self.user_manager_active(uid) else "inactive"))
        props = self.query()
        lines += ["{}={}".format(k, props[k]) for k in PROPS]
        lines.append("restart_marker={}".format("pending" if os.path.exists(self.marker()) else "none"))
        return lines


def stateful(changed, comment):
    return json.dumps({"changed": bool(changed), "comment": comment})


def main(argv=None):
    parser = argparse.ArgumentParser(prog="appsvc-unit", description=" ".join(__doc__.split("\n\n")[0].split()))
    parser.add_argument("--user")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("command", choices=("mark", "reconcile", "delete", "status"))
    parser.add_argument("unit")
    parser.add_argument("--path")
    parser.add_argument("--settle", type=float, default=5.0,
                        help="reconcile: seconds to watch a unit after restarting/starting it")
    args = parser.parse_args(argv)

    def fail(message, code=1, changed=False, done=()):
        print(message, file=sys.stderr)
        print(stateful(changed, "; ".join(list(done) + ["failed: " + message])))
        return code

    if not UNIT_RE.fullmatch(args.unit):
        return fail("invalid unit name {!r}".format(args.unit))
    if args.user is not None and not USER_RE.fullmatch(args.user):
        return fail("invalid user name {!r}".format(args.user))
    if args.command == "delete" and not args.path:
        return fail("delete needs --path")
    if not 0 <= args.settle <= 300:
        return fail("--settle must be 0..300 seconds, got {:g}".format(args.settle))
    unit = Unit(args.unit, args.user, args.dry_run)
    try:
        if args.command == "status":
            print("\n".join(unit.status()))
            return 0
        if args.command == "mark":
            unit.mark()
        elif args.command == "reconcile":
            unit.reconcile(args.settle)
        else:
            unit.delete(args.path)
    except Failure as err:
        return fail(str(err), err.code, unit.changed, unit.comments)
    except OSError as err:
        return fail(str(err), 1, unit.changed, unit.comments)
    print(stateful(unit.changed, "; ".join(unit.comments)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
