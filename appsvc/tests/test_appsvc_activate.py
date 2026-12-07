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

    def fails_on(self, word, name="t"):
        """A test command like mark(name) that fails only while the live file
        holds `word`: the pre-check of the old config passes, the test of the
        new one fails (or the other way round)."""
        return "echo {n} >> {m}; echo out-{n}; echo err-{n} >&2; ! grep -q {w} {l}".format(
            n=name, m=shlex.quote(str(self.marker)), w=word, l=shlex.quote(str(self.live)))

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
    assert env.ran() == ["t", "t", "r"]        # pre-check, test, reload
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
    assert env.ran() == ["t", "t", "r"]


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
    assert env.ran() == ["t", "t", "r"]


def test_test_fails_restores_and_retries(env):
    env.live.write_text("old\n")
    env.stage("bad\n")
    for _ in range(2):
        proc = env.call(env.fails_on("bad"), env.mark("r"))
        changed, comment = result(proc)
        assert proc.returncode == 1 and not changed
        assert "old config restored" in comment and "out-t" in comment and "err-t" in comment
        assert "before this change" not in comment       # the pre-check passed
        assert env.live.read_text() == "old\n"
        assert not env.link.exists()
    assert env.ran() == ["t", "t", "t", "t"]   # retried, reload never ran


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
    assert env.ran() == ["t", "t", "r"]     # no reload after the restore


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


# ── output that is not UTF-8, exceptions after the live write ─────────────────

def test_non_utf8_output_of_a_passing_test_activates(env):
    env.live.write_text("old\n")
    env.stage("new\n")
    proc = env.call(r"printf 'ok \377\376\n'; " + env.mark("t"), env.mark("r"))
    assert proc.returncode == 0 and result(proc)[0] is True
    assert env.live.read_text() == "new\n" and env.ran() == ["t", "t", "r"]


def test_non_utf8_output_of_a_failing_test_restores_and_retries(env):
    # Before: decoding raised after the live write, nothing was restored, and
    # the next run said "up to date" without testing.
    env.live.write_text("old\n")
    env.stage("bad\n")
    for _ in range(2):
        proc = env.call(r"printf 'bad \377 byte\n' >&2; " + env.fails_on("bad"))
        changed, comment = result(proc)
        assert proc.returncode == 1 and not changed
        assert "test failed (exit 1)" in comment and "old config restored" in comment
        assert "bad � byte" in comment
        assert env.live.read_text() == "old\n" and not env.link.exists()
    assert env.ran() == ["t", "t", "t", "t"]


@pytest.fixture
def module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("appsvc_activate_mod", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _activate(mod, env):
    return mod.activate(str(env.staged), str(env.live), str(env.link), "true", "true", False)


def test_exception_after_the_live_write_restores(module, env, monkeypatch):
    env.live.write_text("old\n")
    env.stage("new\n")

    calls = []

    def boom(command):
        calls.append(command)
        if len(calls) == 2:                 # the test after the write, not the pre-check
            raise RuntimeError("unexpected")
        return 0, ""
    monkeypatch.setattr(module, "run", boom)
    with pytest.raises(module.Failure) as err:
        _activate(module, env)
    message = str(err.value)
    assert "old config restored" in message and "RuntimeError: unexpected" in message
    assert env.live.read_text() == "old\n" and not env.link.exists()
    monkeypatch.undo()
    assert _activate(module, env)[0] is True        # the next run activates, not "up to date"


def test_interrupt_after_the_live_write_restores_and_propagates(module, env, monkeypatch):
    env.stage("new\n")

    calls = []

    def interrupted(command):
        calls.append(command)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return 0, ""
    monkeypatch.setattr(module, "run", interrupted)
    with pytest.raises(KeyboardInterrupt):
        _activate(module, env)
    assert not env.live.exists() and not env.link.exists()


def test_failed_restore_says_the_live_file_is_untested(module, env, monkeypatch):
    env.live.write_text("old\n")
    env.stage("bad\n")
    real = module.write_atomic
    calls = []

    def second_write_fails(path, data):
        calls.append(data)
        if len(calls) == 2:
            raise OSError("disk full")
        real(path, data)
    monkeypatch.setattr(module, "write_atomic", second_write_fails)
    codes = iter([(0, ""), (1, "syntax error")])      # pre-check passes, test fails
    monkeypatch.setattr(module, "run", lambda command: next(codes))
    with pytest.raises(module.Failure) as err:
        _activate(module, env)
    message = str(err.value)
    assert "restoring the old config failed too (disk full)" in message
    assert "untested config" in message and "syntax error" in message
    assert "old config restored" not in message


# ── the pre-check: --test on the current config, before anything is touched ───

def test_pre_check_sees_the_old_config(env):
    env.live.write_text("old\n")
    env.stage("new\n")
    seen = env.root / "seen"
    proc = env.call("cat {} >> {}".format(shlex.quote(str(env.live)), shlex.quote(str(seen))))
    assert proc.returncode == 0 and result(proc)[0] is True
    assert seen.read_text() == "old\nnew\n"           # pre-check on old, test on new


def test_failure_that_was_there_before_is_attributed(env):
    # The host config already fails (here: a "bad" live file stands for any
    # broken config); the new one fails too. Restored, and the error says the
    # failure predates this change, with both outputs.
    env.live.write_text("bad old\n")
    env.stage("bad new\n")
    proc = env.call(env.fails_on("bad"), env.mark("r"))
    changed, comment = result(proc)
    assert proc.returncode == 1 and not changed
    assert "already failed it before this change (exit 1)" in comment
    assert "before: out-t" in comment and "with this change: out-t" in comment
    assert "old config restored" in comment
    assert env.live.read_text() == "bad old\n" and env.ran() == ["t", "t"]


def test_change_that_fixes_a_failing_config_is_activated(env):
    # The pre-check fails, the new config passes: activated and reloaded, and
    # the comment says it fixed a failure that was there before.
    env.live.write_text("bad old\n")
    env.stage("good\n")
    proc = env.call(env.fails_on("bad"), env.mark("r"))
    changed, comment = result(proc)
    assert proc.returncode == 0 and changed
    assert "it fixes a test failure that was there before (exit 1): out-t" in comment
    assert env.live.read_text() == "good\n" and env.ran() == ["t", "t", "r"]


def test_pre_check_alone_does_not_run_for_an_up_to_date_file(env):
    env.stage("v\n")
    env.call()
    proc = env.call("false")                            # would fail the pre-check
    assert proc.returncode == 0 and result(proc)[0] is False


def test_nginx_warn_lines_are_dropped_from_the_output(env):
    env.live.write_text("old\n")
    env.stage("bad\n")
    warn = "echo '2026/12/07 13:20:55 [warn] 1#1: listen ... http2 is deprecated' >&2; "
    proc = env.call(warn * 3 + "echo '2026/12/07 13:20:55 [emerg] 1#1: unknown directive' >&2; "
                    + env.fails_on("bad"))
    comment = result(proc)[1]
    assert proc.returncode == 1 and "[emerg] 1#1: unknown directive" in comment
    assert "[warn]" not in comment
