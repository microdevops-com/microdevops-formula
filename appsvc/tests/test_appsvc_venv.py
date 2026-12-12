"""files/scripts/appsvc_venv/appsvc_venv.py, run as a subprocess against a stub
interpreter (fast: no real venv/pip)."""

import importlib.util
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = str(Path(__file__).resolve().parents[1] / "files/scripts/appsvc_venv/appsvc_venv.py")

# A stand-in for python3: `-V` prints the version from $STUB_VERSION, `-c`
# (the base-interpreter query) its own resolved path, and
# `-m venv [--clear] DIR` creates DIR/bin/{python,pip}, its python frozen at
# the version and base it was built with. pip logs its argv and
# fails when $STUB_PIP_FAIL is set.
STUB = r'''#!/bin/sh
if [ "$1" = "-V" ]; then echo "Python ${STUB_VERSION:-3.11.2}"; exit 0; fi
if [ "$1" = "-c" ]; then readlink -f "$0"; exit 0; fi
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
    shift 2
    [ "$1" = "--clear" ] && { shift; rm -rf "$1"; echo clear >> "$STUB_LOG"; }
    mkdir -p "$1/bin"
    # frozen like a real venv: the version and the base it was created from
    printf '#!/bin/sh\n[ "$1" = "-c" ] && { echo "%s"; exit 0; }\necho "Python %s"\n' \
        "$(readlink -f "$0")" "${STUB_VERSION:-3.11.2}" > "$1/bin/python"
    chmod 755 "$1/bin/python"
    printf '#!/bin/sh\necho "pip $*" >> "$STUB_LOG"\n[ -z "$STUB_PIP_FAIL" ]\n' > "$1/bin/pip"
    chmod 755 "$1/bin/pip"
    echo "venv $1" >> "$STUB_LOG"
    exit 0
fi
exit 2
'''


# The shell fingerprint the formula used before the script (lib/release.py
# venv_digest_command), frozen here: existing stamps must stay valid.
def old_shell_digest(paths, python, pip_args, upgrade_pip=False):
    return (
        "(set -o pipefail; {{ {python} -V 2>&1 && printf '%s\\n' {args} {upgrade} "
        "&& sha256sum -- {paths}; }} | sha256sum | cut -d' ' -f1)"
    ).format(python=shlex.quote(python), args=shlex.quote(pip_args),
             upgrade=int(bool(upgrade_pip)), paths=" ".join(map(shlex.quote, paths)))


class Env:
    def __init__(self, base):
        self.base = base
        self.python = base / "python3"
        self.python.write_text(STUB)
        self.python.chmod(0o755)
        self.log = base / "log"
        self.venv = base / "venv dir"
        self.stamp = self.venv / ".appsvc-requirements.sha256"
        self.req = base / "requirements.txt"
        self.req.write_text("redis>=4.2\n")
        self.extra = {}

    def call(self, *extra, **env):
        args = [sys.executable, SCRIPT, "ensure", "--dir", str(self.venv), "--python", str(self.python),
                "--stamp", str(self.stamp), "--requirement", str(self.req)] + list(extra)
        environ = {"PATH": "/usr/bin:/bin", "STUB_LOG": str(self.log), **self.extra, **env}
        return subprocess.run(args, capture_output=True, text=True, env=environ)

    def steps(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def reset_log(self):
        if self.log.exists():
            self.log.unlink()


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def result(proc):
    fields = json.loads(proc.stdout)   # Salt: the whole stdout is one JSON object
    assert set(fields) == {"changed", "comment"}
    return fields["changed"], fields["comment"]


def load_module():
    spec = importlib.util.spec_from_file_location("appsvc_venv_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("pip_args, upgrade", [("", False), ("--no-cache-dir --index-url 'x y'", True)])
def test_digest_matches_the_old_shell_digest(tmp_path, pip_args, upgrade):
    first, second = tmp_path / "first file", tmp_path / "b\\ack"
    first.write_text("ab")
    second.write_text("c\n")
    paths = [str(first), str(second)]
    shell = subprocess.check_output(["bash", "-c", old_shell_digest(paths, sys.executable, pip_args, upgrade)],
                                    text=True).strip()
    module = load_module()
    assert module.digest(module.version(sys.executable), pip_args, upgrade, paths) == shell


def test_new_venv_is_built_and_stamped(env):
    proc = env.call()
    assert proc.returncode == 0, proc.stderr
    assert result(proc) == (True, "rebuilt: new venv")
    assert env.steps()[0] == "clear" or env.steps()[0].startswith("venv ")
    assert "pip install --require-virtualenv -r {}".format(env.req) in env.steps()
    assert env.stamp.read_text().strip() == load_module().digest(
        b"Python 3.11.2\n", "", False, [str(env.req)])


def test_current_venv_does_nothing(env):
    env.call()
    env.reset_log()
    proc = env.call()
    assert result(proc) == (False, "up to date") and env.steps() == []


@pytest.mark.parametrize("change, reason", [
    (lambda e: e.req.write_text("redis>=5\n"), "requirements or pip options changed"),
    (lambda e: e.stamp.unlink(), "no stamp (previous build incomplete)"),
    (lambda e: e.extra.update(STUB_VERSION="3.12.1"), "interpreter Python 3.11.2 -> Python 3.12.1"),
])
def test_rebuild_reasons(env, change, reason):
    env.call()
    change(env)
    env.reset_log()
    proc = env.call()
    assert result(proc) == (True, "rebuilt: " + reason)
    assert env.steps()[0] == "clear"          # recreate_on_change: --clear


def test_pip_args_change_rebuilds(env):
    env.call()
    proc = env.call("--pip-args=--no-cache-dir")
    assert result(proc) == (True, "rebuilt: requirements or pip options changed")
    assert "pip install --require-virtualenv --no-cache-dir -r {}".format(env.req) in env.steps()


@pytest.mark.parametrize("flags", [(), ("--dry-run",)])
def test_malformed_pip_args_leave_existing_venv_intact(env, flags):
    assert env.call().returncode == 0
    stamp = env.stamp.read_bytes()
    marker = env.venv / "keep"
    marker.write_text("existing venv")
    env.reset_log()

    proc = env.call("--pip-args=--index-url 'unterminated", *flags)

    assert proc.returncode == 1
    assert result(proc) == (False, "failed: invalid venv.pip_args: No closing quotation")
    assert env.steps() == []
    assert env.stamp.read_bytes() == stamp
    assert marker.read_text() == "existing venv"


def test_no_recreate_on_change_reuses_a_matching_venv(env):
    env.call("--no-recreate-on-change")
    env.req.write_text("redis>=5\n")
    env.reset_log()
    proc = env.call("--no-recreate-on-change")
    assert result(proc)[0] is True
    assert not any(s == "clear" or s.startswith("venv ") for s in env.steps())
    # ... but not one built by another interpreter
    env.reset_log()
    proc = env.call("--no-recreate-on-change", STUB_VERSION="3.12.1")
    assert env.steps()[0] == "clear"


def test_upgrade_pip_runs_first(env):
    env.call("--upgrade-pip")
    pips = [s for s in env.steps() if s.startswith("pip ")]
    assert pips[0] == "pip install --require-virtualenv -U pip" and "-r" in pips[1]


def test_failed_install_leaves_no_stamp_and_retries(env):
    env.call()
    env.req.write_text("broken\n")
    proc = env.call(STUB_PIP_FAIL="1")
    assert proc.returncode == 1 and not env.stamp.exists()
    changed, comment = result(proc)
    assert changed is True and comment.startswith("failed: ")
    proc = env.call()                          # inputs unchanged, but no stamp
    assert result(proc) == (True, "rebuilt: no stamp (previous build incomplete)")


def test_missing_requirements_file(env):
    env.call()
    env.req.unlink()
    proc = env.call()
    assert proc.returncode == 1
    assert result(proc) == (False, "failed: requirements file {} does not exist".format(env.req))
    assert env.stamp.exists()                  # nothing was touched
    proc = env.call("--dry-run")               # e.g. shipped in an archive the dry run didn't fetch
    assert proc.returncode == 0
    assert result(proc) == (True, "would rebuild: requirements file {} not present".format(env.req))


@pytest.mark.parametrize("include", ["-r {}", "-r{}", "--requirement={}", "--constraint {}", "-c {}  # pinned"])
def test_a_change_in_an_included_file_rebuilds(env, include):
    # pip follows -r/-c, so the digest must too (relative to the
    # including file, recursively).
    (env.base / "sub").mkdir()
    nested = env.base / "sub" / "nested.txt"
    inner = env.base / "sub" / "inner.txt"
    nested.write_text("-c inner.txt\nflask\n")
    inner.write_text("flask==3.0\n")
    env.req.write_text("redis>=4.2\n" + include.format("sub/nested.txt") + "\n")
    env.call()
    assert result(env.call()) == (False, "up to date")
    inner.write_text("flask==3.1\n")
    assert result(env.call()) == (True, "rebuilt: requirements or pip options changed")


def test_included_files_are_followed_once_and_urls_skipped(tmp_path):
    module = load_module()
    top, other = tmp_path / "a.txt", tmp_path / "b.txt"
    top.write_text("-r b.txt\n-r https://example.com/r.txt\n-e .\n# -r ignored.txt\n")
    other.write_text("-r a.txt\nx==1 \\\n  --hash=sha256:00\n")
    assert module.requirement_files([str(top)]) == [str(top), str(other)]


def test_a_missing_included_file_fails_like_a_listed_one(env):
    env.req.write_text("-r gone.txt\n")
    proc = env.call()
    assert proc.returncode == 1
    assert result(proc) == (False, "failed: requirements file {} does not exist".format(env.base / "gone.txt"))


def test_an_include_with_a_variable_fails(env):
    env.req.write_text("-r ${HOME}/r.txt\n")
    proc = env.call()
    assert proc.returncode == 1 and "environment variable" in result(proc)[1]


def test_dry_run_touches_nothing(env):
    proc = env.call("--dry-run")
    assert result(proc) == (True, "would rebuild: new venv")
    assert env.steps() == [] and not env.venv.exists()
    env.call()
    env.req.write_text("redis>=5\n")
    env.reset_log()
    proc = env.call("--dry-run")
    assert result(proc) == (True, "would rebuild: requirements or pip options changed")
    assert env.steps() == [] and env.stamp.exists()


def test_missing_interpreter_defers_dry_run_and_fails_apply(env):
    python = str(env.base / "not-yet-installed")
    preview = env.call("--python", python, "--dry-run")
    assert preview.returncode == 0
    assert result(preview) == (True, "would build or rebuild once interpreter {} is runnable".format(python))

    apply = env.call("--python", python)
    assert apply.returncode == 1
    assert result(apply) == (False, "failed: interpreter {} not runnable".format(python))
    assert env.steps() == [] and not env.venv.exists()


def test_relative_paths_fail():
    proc = subprocess.run([sys.executable, SCRIPT, "ensure", "--dir", "venv", "--python", "python3",
                           "--stamp", "/x/s", "--requirement", "/x/r"], capture_output=True, text=True)
    assert proc.returncode == 1 and "--dir must be absolute" in result(proc)[1]


# --- base interpreter -----------------------------------------------------------

def test_other_build_of_the_same_release_rebuilds(env):
    assert env.call().returncode == 0
    other = env.base / "other-build" / "python3"         # same `-V`, another binary
    other.parent.mkdir()
    other.write_text(STUB)
    other.chmod(0o755)
    env.python = other
    env.reset_log()
    proc = env.call()
    assert proc.returncode == 0, proc.stderr
    changed, comment = result(proc)
    assert changed and str(env.base / "python3") in comment and str(other) in comment
    assert "clear" in env.steps()
    env.reset_log()
    assert result(env.call()) == (False, "up to date")


def test_same_base_through_a_symlink_is_up_to_date(env):
    assert env.call().returncode == 0
    link = env.base / "python3-link"
    link.symlink_to(env.python)
    env.python = link
    env.reset_log()
    assert result(env.call()) == (False, "up to date") and env.steps() == []


def test_base_query_on_a_real_venv(tmp_path):
    spec = importlib.util.spec_from_file_location("appsvc_venv", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    base = module.base_interpreter(sys.executable)
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(tmp_path / "v")], check=True)
    assert module.base_interpreter(str(tmp_path / "v" / "bin" / "python")) == base
    assert module.base_interpreter(str(tmp_path / "missing")) is None
