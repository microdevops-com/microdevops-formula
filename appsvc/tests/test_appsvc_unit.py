"""files/scripts/appsvc_unit/appsvc_unit.py against stub systemctl / loginctl."""

import getpass
import json
import os
import shlex
import subprocess
import sys

import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "files", "scripts", "appsvc_unit", "appsvc_unit.py")
UNIT = "appsvc_x.service"
USER = getpass.getuser()

STUB = r'''#!{python}
import json, os, sys
base = os.environ["STUB_DIR"]
argv = sys.argv[1:]
with open(os.path.join(base, "log"), "a") as f:
    f.write(json.dumps([os.path.basename(sys.argv[0])] + argv) + "\n")
state = json.load(open(os.path.join(base, "state.json")))
if os.path.basename(sys.argv[0]) == "loginctl":
    if "loginctl" in state.get("fail", []):
        sys.exit(1)
    open(os.path.join(os.environ["APPSVC_UNIT_LINGER_DIR"], argv[1]), "w").close()
    sys.exit(0)
args = [a for a in argv if not a.startswith("--user") and not a.startswith("--machine")]
verb = args[0]
if verb == "--version":
    print("systemd %d (%d.1-1)" % (state["version"], state["version"]))
    sys.exit(0)
if verb in state.get("fail", []):
    print("Job for x.service failed.\nSee 'systemctl status x.service' for details.", file=sys.stderr)
    sys.exit(1)
if verb == "show":
    u = dict({"SubState": "running", "Result": "success", "NRestarts": "0", "Type": "simple",
              "FragmentPath": ""},
             **state["unit"])
    for k in args[args.index("-p") + 1].split(","):
        print("%s=%s" % (k, u[k]))
    if state.get("after_show"):             # the unit changes between two queries
        state["unit"].update(state.pop("after_show"))
        json.dump(state, open(os.path.join(base, "state.json"), "w"))
elif verb in ("restart", "start"):
    # what the unit looks like once started: healthy unless the test says otherwise
    state["unit"].update(state.get("after_start") or {"ActiveState": "active", "SubState": "running"})
    json.dump(state, open(os.path.join(base, "state.json"), "w"))
elif verb == "status":
    print("* x.service - stub status")
    sys.exit(3)
elif verb == "daemon-reload":
    if state.get("reload_fixes"):
        state["unit"]["LoadState"] = "loaded"
        state["unit"]["NeedDaemonReload"] = "no"
        json.dump(state, open(os.path.join(base, "state.json"), "w"))
elif verb == "is-active":
    sys.exit(0 if state.get("manager", True) else 3)
sys.exit(0)
'''

MUTATING = ("daemon-reload", "enable", "reenable", "restart", "start", "stop", "disable")


class Env:
    def __init__(self, tmp_path):
        self.base = tmp_path / "stub"
        self.bin = tmp_path / "bin"
        self.run = tmp_path / "run"
        self.linger = tmp_path / "linger"
        for d in (self.base, self.bin, self.run, self.linger):
            d.mkdir()
        for name in ("systemctl", "loginctl"):
            (self.bin / name).write_text(STUB.replace("{python}", sys.executable))
            (self.bin / name).chmod(0o755)
        self.state()

    def state(self, load="loaded", active="active", ufs="enabled", reload="no", version=252,
              fail=(), reload_fixes=False, after_start=None, after_show=None, manager=True, **unit):
        (self.base / "state.json").write_text(json.dumps({
            "version": version, "manager": manager, "fail": list(fail), "reload_fixes": reload_fixes,
            "after_start": after_start, "after_show": after_show,
            "unit": dict({"LoadState": load, "ActiveState": active, "UnitFileState": ufs,
                          "NeedDaemonReload": reload}, **unit)}))

    def marker(self, user=None):
        sub = "user/" + user if user else "system"
        return self.run / sub / (UNIT + ".restart")

    def set_marker(self, user=None):
        path = self.marker(user)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")

    def call(self, *args):
        env = dict(os.environ, PATH="{}:{}".format(self.bin, os.environ["PATH"]), STUB_DIR=str(self.base),
                   APPSVC_UNIT_RUN_DIR=str(self.run), APPSVC_UNIT_LINGER_DIR=str(self.linger))
        args = list(args)
        if "reconcile" in args and "--settle" not in args:
            args += ["--settle", "0"]           # the stub settles at once; don't sleep 5s per test
        return subprocess.run([sys.executable, SCRIPT] + args, capture_output=True, text=True, env=env)

    def calls(self):
        log = self.base / "log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def mutating(self):
        return [c for c in self.calls()
                if c[0] == "loginctl" or any(v in MUTATING for v in c[1:] if not v.startswith("-"))
                and c[1:2] != ["--version"]]

    def verbs(self, health=False):
        """systemctl verbs in order; the health check's own reads (show of
        the health properties, status) only with health=True."""
        verbs = []
        for c in self.calls():
            if c[0] != "systemctl":
                continue
            args = [a for a in c[1:] if not a.startswith("--user") and not a.startswith("--machine")]
            if not health and (args[0] == "status" or (args[0] == "show" and "SubState" in args[2])):
                continue
            verbs.append(args[0])
        return verbs


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def result(proc):
    """(changed, comment) parsed like Salt's cmd._reinterpreted_state: the
    whole stdout must be one JSON object."""
    fields = json.loads(proc.stdout)
    assert set(fields) == {"changed", "comment"} and isinstance(fields["changed"], bool)
    return fields["changed"], fields["comment"]


def test_mark_creates_marker_once(env):
    proc = env.call("mark", UNIT)
    assert proc.returncode == 0 and result(proc) == (True, "restart pending")
    assert env.marker().exists() and oct(env.marker().stat().st_mode & 0o777) == "0o644"
    proc = env.call("mark", UNIT)
    assert proc.returncode == 0 and result(proc)[0] is False


def test_mark_dry_run_writes_nothing(env):
    proc = env.call("--dry-run", "mark", UNIT)
    assert result(proc) == (True, "would mark restart pending")
    assert not env.marker().exists()


def test_reconcile_fresh_unit(env):
    env.state(load="not-found", active="inactive", ufs="", reload_fixes=True)
    # after daemon-reload the stub reports a disabled, inactive unit
    state = json.loads((env.base / "state.json").read_text())
    state["unit"]["UnitFileState"] = "disabled"
    (env.base / "state.json").write_text(json.dumps(state))
    proc = env.call("reconcile", UNIT)
    assert proc.returncode == 0, proc.stderr
    assert result(proc)[0] is True
    assert [v for v in env.verbs() if v in MUTATING] == ["daemon-reload", "enable", "start"]


def test_reconcile_idle_unit_does_nothing(env):
    proc = env.call("reconcile", UNIT)
    assert proc.returncode == 0
    assert result(proc) == (False, "enabled, active")
    assert env.mutating() == []


def test_reconcile_marker_reenables_restarts_and_clears(env):
    env.set_marker()
    proc = env.call("reconcile", UNIT)
    assert proc.returncode == 0 and result(proc)[0] is True
    assert [v for v in env.verbs() if v in MUTATING] == ["reenable", "restart"]
    assert not env.marker().exists()


def test_reconcile_failed_restart_keeps_marker(env):
    env.state(fail=["restart"])
    env.set_marker()
    proc = env.call("reconcile", UNIT)
    assert proc.returncode == 1
    changed, comment = result(proc)
    assert changed is True and comment.startswith("reenable appsvc_x.service; failed: systemctl restart")
    assert env.marker().exists()


def test_reconcile_inactive_without_marker_only_starts(env):
    env.state(active="inactive")
    proc = env.call("reconcile", UNIT)
    assert proc.returncode == 0
    assert [v for v in env.verbs() if v in MUTATING] == ["start"]


def test_reconcile_static_unit_is_not_enabled(env):
    env.state(ufs="static", active="inactive")
    env.set_marker()
    proc = env.call("reconcile", UNIT)
    assert proc.returncode == 0
    assert [v for v in env.verbs() if v in MUTATING] == ["restart"]


def test_reconcile_masked_fails(env):
    env.state(ufs="masked")
    proc = env.call("reconcile", UNIT)
    assert proc.returncode == 1 and "masked" in proc.stderr
    assert result(proc)[1].startswith("failed:") and env.mutating() == []


def test_failure_comment_survives_equals_and_newlines(env):
    env.state(fail=["restart"])
    env.set_marker("%s" % USER)
    proc = env.call("--user", USER, "reconcile", UNIT)
    assert proc.returncode == 1
    comment = result(proc)[1]  # kept verbatim, still one JSON object
    assert "--machine=" in comment and "\n" in comment


def test_reconcile_still_not_found_after_reload_fails(env):
    env.state(load="not-found", ufs="")
    proc = env.call("reconcile", UNIT)
    assert proc.returncode == 1 and "unit file missing" in proc.stderr


@pytest.mark.parametrize("state,marker,expect", [
    (dict(load="not-found", ufs="", active="inactive"), False, ["would daemon-reload", "would enable", "would start"]),
    (dict(), True, ["would reenable", "would restart"]),
    (dict(active="inactive"), False, ["would start"]),
    (dict(), False, ["enabled, active"]),
])
def test_reconcile_dry_run(env, state, marker, expect):
    env.state(**state)
    if marker:
        env.set_marker()
    proc = env.call("--dry-run", "reconcile", UNIT)
    assert proc.returncode == 0, proc.stderr
    comment = result(proc)[1]
    for text in expect:
        assert text in comment
    assert env.mutating() == []
    assert env.marker().exists() == marker


def test_user_unit_too_old_systemd(env):
    env.state(version=247)
    proc = env.call("--user", USER, "reconcile", UNIT)
    assert proc.returncode == 2
    assert "247" in proc.stderr and "247" in result(proc)[1]


def test_user_unit_prefix_and_linger(env):
    proc = env.call("--user", USER, "reconcile", UNIT)
    assert proc.returncode == 0, proc.stderr
    systemctl = [c for c in env.calls() if c[0] == "systemctl" and c[1:2] != ["--version"]
                 and c[1] != "is-active"]
    assert systemctl and all(c[1:3] == ["--user", "--machine={}@".format(USER)] for c in systemctl)
    assert ["loginctl", "enable-linger", USER] in env.calls()
    assert (env.linger / USER).exists() and "linger" in result(proc)[1]


def test_user_unit_linger_already_on(env):
    (env.linger / USER).write_text("")
    env.call("--user", USER, "reconcile", UNIT)
    assert not any(c[0] == "loginctl" for c in env.calls())


def test_user_unit_dry_run_does_not_enable_linger(env):
    proc = env.call("--dry-run", "--user", USER, "reconcile", UNIT)
    assert proc.returncode == 0, proc.stderr
    assert "would enable linger" in result(proc)[1]
    assert not any(c[0] == "loginctl" for c in env.calls()) and not (env.linger / USER).exists()
    assert env.mutating() == []


def test_user_marker_lives_under_user_dir(env):
    env.call("--user", USER, "mark", UNIT)
    assert env.marker(USER).exists()


def test_user_unknown_user_fails(env):
    proc = env.call("--user", "no_such_user_zz", "reconcile", UNIT)
    assert proc.returncode == 1 and "does not exist" in proc.stderr


def test_user_dry_run_before_the_user_exists(env):
    # test=True on a fresh host: the account comes from an earlier state of the
    # same run, which a dry run doesn't apply - report, don't fail.
    env.state()
    proc = env.call("--user", "no_such_user_zz", "--dry-run", "reconcile", UNIT)
    assert proc.returncode == 0, proc.stderr
    changed, comment = result(proc)
    assert changed and "does not exist yet" in comment and env.mutating() == []
    proc = env.call("--user", "no_such_user_zz", "--dry-run", "delete", UNIT, "--path", "/nonexistent")
    assert proc.returncode == 0 and result(proc)[0] is False


@pytest.mark.parametrize("args", [["mark", "bad name.service"], ["mark", "x.timer"],
                                  ["--user", "Bad", "mark", UNIT]])
def test_bad_arguments_exit_1(env, args):
    proc = env.call(*args)
    assert proc.returncode == 1 and result(proc)[1].startswith("failed:")


def test_delete_missing_path_is_no_change(env, tmp_path):
    env.state(load="not-found", ufs="", active="inactive")
    proc = env.call("delete", UNIT, "--path", str(tmp_path / "nope.service"))
    assert proc.returncode == 0 and result(proc)[0] is False
    assert env.mutating() == []


def test_delete_after_a_failed_daemon_reload_finishes_it(env, tmp_path):
    # The file went, the daemon-reload didn't happen; the manager
    # still has the unit loaded from this path (and running).
    path = tmp_path / UNIT
    env.state(reload="yes", FragmentPath=str(path))
    env.set_marker()
    proc = env.call("delete", UNIT, "--path", str(path))
    assert proc.returncode == 0 and result(proc)[0] is True, proc.stdout
    assert [v for v in env.verbs() if v in MUTATING] == ["stop", "daemon-reload"]
    assert not env.marker().exists()


def test_delete_absent_file_removes_a_left_marker(env, tmp_path):
    env.state(load="not-found", ufs="", active="inactive")
    env.set_marker()
    proc = env.call("delete", UNIT, "--path", str(tmp_path / UNIT))
    assert proc.returncode == 0 and result(proc)[0] is True
    assert not env.marker().exists() and env.mutating() == []


def test_delete_absent_file_removes_dangling_links(env, tmp_path):
    path, link = user_unit_tree(tmp_path)
    path.unlink()                               # removed without a disable
    env.state(load="not-found", ufs="", active="inactive")
    proc = env.call("--user", USER, "delete", UNIT, "--path", str(path))
    assert proc.returncode == 0 and result(proc)[0] is True, proc.stdout
    assert not os.path.lexists(link) and os.path.lexists(link.parent / "other.service")


def test_delete_leaves_a_same_named_unit_from_another_file_alone(env, tmp_path):
    env.state(FragmentPath="/lib/systemd/system/" + UNIT)
    proc = env.call("delete", UNIT, "--path", str(tmp_path / UNIT))
    assert proc.returncode == 0 and result(proc)[0] is False
    assert "left alone" in result(proc)[1] and env.mutating() == []


def test_delete_existing_path(env, tmp_path):
    path = tmp_path / UNIT
    path.write_text("[Service]\n")
    env.set_marker()
    proc = env.call("delete", UNIT, "--path", str(path))
    assert proc.returncode == 0 and result(proc)[0] is True
    assert not path.exists() and not env.marker().exists()
    assert [v for v in env.verbs() if v in MUTATING] == ["disable", "daemon-reload"]
    assert ["systemctl", "disable", "--now", UNIT] in env.calls()


def test_delete_not_loaded_skips_disable(env, tmp_path):
    env.state(load="not-found", ufs="")
    path = tmp_path / UNIT
    path.write_text("x")
    proc = env.call("delete", UNIT, "--path", str(path))
    assert proc.returncode == 0
    assert [v for v in env.verbs() if v in MUTATING] == ["daemon-reload"]


def test_delete_dry_run(env, tmp_path):
    path = tmp_path / UNIT
    path.write_text("x")
    proc = env.call("--dry-run", "delete", UNIT, "--path", str(path))
    assert proc.returncode == 0 and "would disable --now" in result(proc)[1]
    assert path.exists() and env.mutating() == []


def user_unit_tree(tmp_path):
    """A user unit dir with the unit, its WantedBy= link and an unrelated link."""
    unit_dir = tmp_path / "user"
    path = unit_dir / UNIT
    (unit_dir / "default.target.wants").mkdir(parents=True)
    path.write_text("x")
    (unit_dir / "default.target.wants" / UNIT).symlink_to(path)
    (unit_dir / "default.target.wants" / "other.service").symlink_to(unit_dir / "other.service")
    return path, unit_dir / "default.target.wants" / UNIT


def test_delete_user_unit_without_linger_but_running_manager_disables(env, tmp_path):
    # linger off, yet a login session keeps the manager (and the unit) running
    path, link = user_unit_tree(tmp_path)
    env.set_marker(USER)
    proc = env.call("--user", USER, "delete", UNIT, "--path", str(path))
    assert proc.returncode == 0, proc.stderr
    assert [v for v in env.verbs() if v in MUTATING] == ["disable", "daemon-reload"]
    assert not path.exists() and not env.marker(USER).exists()
    assert not any(c[0] == "loginctl" for c in env.calls())


@pytest.mark.parametrize("linger", [False, True])
def test_delete_user_unit_with_manager_down_removes_offline(env, tmp_path, linger):
    if linger:
        (env.linger / USER).write_text("")
    env.state(manager=False)
    path, link = user_unit_tree(tmp_path)
    env.set_marker(USER)
    proc = env.call("--user", USER, "delete", UNIT, "--path", str(path))
    assert proc.returncode == 0, proc.stderr
    changed, comment = result(proc)
    assert changed is True and "removed offline" in comment and str(link) in comment
    assert not path.exists() and not os.path.lexists(link) and not env.marker(USER).exists()
    assert os.path.lexists(link.parent / "other.service")
    assert env.mutating() == [] and not any("--user" in c for c in env.calls())  # user manager untouched


def test_delete_user_unit_with_manager_down_dry_run(env, tmp_path):
    env.state(manager=False)
    path, link = user_unit_tree(tmp_path)
    proc = env.call("--user", USER, "--dry-run", "delete", UNIT, "--path", str(path))
    assert proc.returncode == 0, proc.stderr
    assert "would remove offline" in result(proc)[1] and str(link) in result(proc)[1]
    assert path.exists() and os.path.lexists(link) and env.mutating() == []


def test_status_is_read_only(env):
    proc = env.call("--user", USER, "status", UNIT)
    assert proc.returncode == 0
    assert "ActiveState=active" in proc.stdout and "systemd_version=252" in proc.stdout
    assert "linger=no" in proc.stdout and "restart_marker=none" in proc.stdout
    assert "user_manager=active" in proc.stdout
    assert env.mutating() == []


def test_trailing_dry_run_flag_as_salt_test_name_passes_it(env):
    # blocks/script.py appends --dry-run after the command's own arguments.
    env.state(load="not-found", ufs="")
    proc = env.call("reconcile", UNIT, "--dry-run")
    assert proc.returncode == 0 and result(proc)[1].startswith("would ") and env.mutating() == []


# ── health after reconcile ────────────────────────────────────────────────────

CRASH_LOOP = {"ActiveState": "activating", "SubState": "auto-restart", "Result": "exit-code"}


def test_restart_into_crash_loop_fails_with_status(env):
    env.state(after_start=CRASH_LOOP)
    env.set_marker()
    proc = env.call("reconcile", UNIT)
    changed, comment = result(proc)
    assert proc.returncode == 1 and changed
    assert comment.startswith("reenable appsvc_x.service; restart appsvc_x.service; "
                              "failed: appsvc_x.service is unhealthy: crash loop: exited (result: exit-code)")
    assert "stub status" in comment
    assert env.verbs() == ["show", "reenable", "restart"]
    assert env.marker().exists()                # the requested restart is still pending


def test_restart_that_fails_to_settle_is_retried_until_healthy(env):
    env.state(after_start=CRASH_LOOP)
    env.set_marker()
    assert env.call("reconcile", UNIT).returncode == 1
    # second apply, nothing changed: the restart is retried, not just checked
    proc = env.call("reconcile", UNIT)
    assert proc.returncode == 1 and "restart appsvc_x.service" in result(proc)[1]
    assert env.verbs().count("restart") == 2 and env.marker().exists()
    # fixed: the next restart settles healthy, and only then the marker goes
    env.state(after_start={"ActiveState": "active", "SubState": "running"})
    proc = env.call("reconcile", UNIT)
    assert proc.returncode == 0 and result(proc)[0] is True
    assert not env.marker().exists()


@pytest.mark.parametrize("after, problem", [
    ({"ActiveState": "failed", "Result": "exit-code"}, "failed (result: exit-code)"),
    ({"ActiveState": "inactive", "SubState": "dead", "Result": "exit-code"},
     "exited after start (result: exit-code)"),
    ({"ActiveState": "inactive", "SubState": "dead", "Result": "success"}, "exited after start"),
    ({"ActiveState": "active", "NRestarts": "2"}, "restarted 2 time(s) since started"),
    ({"ActiveState": "activating", "SubState": "start"}, "still activating after 0s"),
])
def test_start_of_inactive_unit_checks_health(env, after, problem):
    env.state(active="inactive", after_start=after)
    proc = env.call("reconcile", UNIT)
    assert proc.returncode == 1
    assert problem in result(proc)[1]


def test_oneshot_that_exited_successfully_is_healthy(env):
    env.state(active="inactive", Type="oneshot",
              after_start={"ActiveState": "inactive", "SubState": "dead", "Result": "success"})
    proc = env.call("reconcile", UNIT)
    assert proc.returncode == 0
    assert result(proc) == (True, "start appsvc_x.service; healthy after 0s")


def test_healthy_restart_comment(env):
    env.set_marker()
    proc = env.call("reconcile", UNIT)
    assert result(proc) == (True, "reenable appsvc_x.service; restart appsvc_x.service; healthy after 0s")


def test_settle_watches_the_unit_for_that_long(env):
    import time
    env.state(active="inactive")
    started = time.monotonic()
    proc = env.call("reconcile", UNIT, "--settle", "1")
    assert proc.returncode == 0 and time.monotonic() - started >= 1
    assert env.verbs(health=True).count("show") >= 3        # polled, not one look


def test_crash_loop_without_marker_fails_without_acting(env):
    env.state(**CRASH_LOOP)
    proc = env.call("reconcile", UNIT)
    assert proc.returncode == 1
    assert result(proc) == (False, result(proc)[1])
    assert "crash loop" in result(proc)[1]
    assert env.mutating() == []


def test_failed_unit_without_marker_is_started_and_checked(env):
    env.state(active="failed", Result="exit-code")
    proc = env.call("reconcile", UNIT)
    assert proc.returncode == 0
    assert result(proc) == (True, "start appsvc_x.service; healthy after 0s")


def test_running_unit_with_past_restarts_is_healthy(env):
    env.state(NRestarts="7")                    # restarted long ago, running now: not ours to judge
    proc = env.call("reconcile", UNIT)
    assert result(proc) == (False, "enabled, active")


@pytest.mark.parametrize("after, problem", [
    ({"ActiveState": "inactive", "SubState": "dead", "Result": "success"},
     "stopped since the first check (inactive, result: success)"),
    ({"ActiveState": "failed", "SubState": "failed", "Result": "exit-code"}, "failed (result: exit-code)"),
])
def test_unit_that_stops_between_the_checks_is_unhealthy(env, after, problem):
    # Active at the first query, so not started; the health query
    # sees it gone. A clean exit must not read as healthy.
    env.state(after_show=after)
    proc = env.call("reconcile", UNIT)
    assert proc.returncode == 1
    assert problem in result(proc)[1]
    assert env.mutating() == []


def test_dry_run_skips_health(env):
    env.state(**CRASH_LOOP)
    env.set_marker()
    proc = env.call("--dry-run", "reconcile", UNIT)
    assert proc.returncode == 0
    assert env.verbs(health=True) == ["show"]


@pytest.mark.parametrize("value", ["-1", "301"])
def test_settle_out_of_range_fails(env, value):
    proc = env.call("reconcile", UNIT, "--settle", value)
    assert proc.returncode == 1 and "--settle must be 0..300" in result(proc)[1]
