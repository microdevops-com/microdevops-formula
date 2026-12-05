"""files/scripts/appsvc_activate/appsvc_activate.py against tmp paths and shell commands."""

import json
import os
import shlex
import subprocess
import sys

import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "files", "scripts", "appsvc_activate", "appsvc_activate.py")


class Env:
    def __init__(self, tmp_path):
        self.root = tmp_path
        self.staged = tmp_path / "staged" / "x.conf"
        self.live = tmp_path / "avail" / "x.conf"
        self.link = tmp_path / "enabled" / "x.conf"
        self.marker = tmp_path / "ran"
        self.staged.parent.mkdir()
        self.live.parent.mkdir()
        self.link.parent.mkdir()

    def stage(self, text):
        self.staged.write_text(text)

    def mark(self, name, code=0):
        """A command that appends `name` to the marker file and exits `code`."""
        return "echo {} >> {}; echo out-{}; echo err-{} >&2; exit {}".format(
            name, shlex.quote(str(self.marker)), name, name, code)

    def ran(self):
        return self.marker.read_text().split() if self.marker.exists() else []

    def call(self, test="true", reload="true", link=True, *extra):
        cmd = [sys.executable, SCRIPT, "--staged", str(self.staged), "--live", str(self.live),
               "--test", test, "--reload", reload]
        if link:
            cmd += ["--link", str(self.link)]
        return subprocess.run(cmd + list(extra), capture_output=True, text=True)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def result(proc):
    fields = json.loads(proc.stdout)
    assert set(fields) == {"changed", "comment"} and isinstance(fields["changed"], bool)
    return fields["changed"], fields["comment"]


def test_new_file_and_link_activated(env):
    env.stage("new\n")
    proc = env.call(env.mark("t"), env.mark("r"))
    changed, comment = result(proc)
    assert proc.returncode == 0 and changed and "activated" in comment
    assert env.live.read_text() == "new\n"
    assert env.link.is_symlink() and os.readlink(env.link) == str(env.live)
    assert env.ran() == ["t", "r"]
    assert oct(env.live.stat().st_mode & 0o777) == "0o644"


def test_second_run_is_a_noop(env):
    env.stage("new\n")
    env.call()
    proc = env.call(env.mark("t"), env.mark("r"))
    assert proc.returncode == 0 and result(proc)[0] is False
    assert env.ran() == []


def test_changed_staged_file_reactivates_without_link_rework(env):
    env.stage("one\n")
    env.call()
    env.stage("two\n")
    proc = env.call(env.mark("t"), env.mark("r"))
    assert result(proc)[0] is True and env.live.read_text() == "two\n"
    assert env.ran() == ["t", "r"]


def test_no_link_option(env):
    env.stage("pool\n")
    proc = env.call(link=False)
    assert proc.returncode == 0 and result(proc)[0] is True
    assert not env.link.exists()
    assert result(env.call(link=False))[0] is False


def test_missing_link_alone_is_activated(env):
    env.stage("v\n")
    env.live.write_text("v\n")
    proc = env.call(env.mark("t"), env.mark("r"))
    assert result(proc)[0] is True and env.link.is_symlink()
    assert env.ran() == ["t", "r"]


def test_test_fails_restores_and_retries(env):
    env.live.write_text("old\n")
    env.stage("bad\n")
    for _ in range(2):
        proc = env.call(env.mark("t", 1), env.mark("r"))
        changed, comment = result(proc)
        assert proc.returncode == 1 and not changed
        assert "old config restored" in comment and "out-t" in comment and "err-t" in comment
        assert env.live.read_text() == "old\n"
        assert not env.link.exists()
    assert env.ran() == ["t", "t"]          # retried, reload never ran


def test_absent_live_removed_after_failed_test(env):
    env.stage("bad\n")
    proc = env.call("false")
    assert proc.returncode == 1
    assert not env.live.exists() and not env.link.exists()


def test_reload_fails_restores_too(env):
    env.live.write_text("old\n")
    env.stage("new\n")
    proc = env.call(env.mark("t"), env.mark("r", 1))
    assert proc.returncode == 1 and "reload failed" in result(proc)[1]
    assert env.live.read_text() == "old\n" and not env.link.exists()
    assert env.ran() == ["t", "r"]          # no reload after the restore


def test_preexisting_link_survives_a_failed_run(env):
    env.live.write_text("old\n")
    env.link.symlink_to(env.live)
    env.stage("bad\n")
    assert env.call("false").returncode == 1
    assert env.link.is_symlink() and env.live.read_text() == "old\n"


def test_link_path_is_a_regular_file_fails_untouched(env):
    env.link.write_text("hand made\n")
    env.live.write_text("old\n")
    env.stage("new\n")
    proc = env.call(env.mark("t"), env.mark("r"))
    assert proc.returncode == 1 and not result(proc)[0]
    assert env.link.read_text() == "hand made\n" and env.live.read_text() == "old\n"
    assert env.ran() == []


def test_missing_staged_file_fails(env):
    proc = env.call()
    assert proc.returncode == 1 and "missing" in result(proc)[1]


def test_dry_run_touches_and_runs_nothing(env):
    env.live.write_text("old\n")
    env.stage("new\n")
    proc = env.call(env.mark("t"), env.mark("r"), True, "--dry-run")
    changed, comment = result(proc)
    assert proc.returncode == 0 and changed and comment.startswith("would activate")
    assert env.live.read_text() == "old\n" and not env.link.exists() and env.ran() == []


def test_dry_run_up_to_date_and_unrendered(env):
    env.stage("v\n")
    env.call()
    assert result(env.call("true", "true", True, "--dry-run")) == (False, "{} is up to date".format(env.live))
    env.staged.unlink()
    changed, comment = result(env.call("true", "true", True, "--dry-run"))
    assert changed is True and "not rendered" in comment
