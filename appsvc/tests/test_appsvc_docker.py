"""files/scripts/appsvc_docker/appsvc_docker.py against a stub `docker`."""

import base64
import json
import os
import stat
import subprocess
import sys

import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "files", "scripts", "appsvc_docker", "appsvc_docker.py")
REGISTRY = "registry.example.com:5001"
PASSWORD = "s3cret-pw-value"
LOGIN = {"registry": REGISTRY, "username": "salt", "password": PASSWORD}
IMAGE = REGISTRY + "/shop/app:master"

STUB = r'''#!{python}
import json, os, sys
base = os.environ["STUB_DIR"]
argv = sys.argv[1:]
with open(os.path.join(base, "log"), "a") as f:
    f.write(json.dumps(argv) + "\n")
path = os.path.join(base, "state.json")
state = json.load(open(path))
def save():
    json.dump(state, open(path, "w"))
if argv[:2] == ["image", "inspect"]:
    if state.get("daemon_down"):
        print("Cannot connect to the Docker daemon at unix:///var/run/docker.sock. "
              "Is the docker daemon running?", file=sys.stderr)
        sys.exit(1)
    image = state["images"].get(argv[2])
    if image is None:
        print("Error: No such image: " + argv[2], file=sys.stderr)
        sys.exit(1)
    print(json.dumps([{"Id": image}]))
elif argv[:2] == ["container", "inspect"]:
    if state.get("daemon_down"):
        print("Cannot connect to the Docker daemon at unix:///var/run/docker.sock. "
              "Is the docker daemon running?", file=sys.stderr)
        sys.exit(1)
    if argv[2] not in state["containers"]:
        print("Error response from daemon: No such container: " + argv[2], file=sys.stderr)
        sys.exit(1)
elif argv[0] == "--config" and argv[2] == "pull":
    image = argv[3]
    if image in state.get("fail_pull", []):
        print("Error response from daemon: pull access denied for " + image, file=sys.stderr)
        sys.exit(1)
    state["images"][image] = state["pull_to"].get(image, "sha256:" + "ab" * 32)
    save()
elif argv[0] == "stop":
    if argv[-1] in state.get("fail_stop", []):
        print("Error: cannot stop " + argv[-1], file=sys.stderr)
        sys.exit(1)
elif argv[0] == "rm":
    state["containers"].remove(argv[-1])
    save()
elif argv[0] == "rename":
    if argv[1] in state.get("fail_rename", []):
        print("Error: cannot rename " + argv[1], file=sys.stderr)
        sys.exit(1)
    state["containers"][state["containers"].index(argv[1])] = argv[2]
    save()
elif argv[0] == "start":
    pass
else:
    sys.exit(99)
'''


class Env:
    def __init__(self, tmp_path):
        self.base = tmp_path / "stub"
        self.bin = tmp_path / "bin"
        self.state_dir = tmp_path / "state"
        self.config = tmp_path / "cfg" / "shared"
        for d in (self.base, self.bin):
            d.mkdir()
        (self.bin / "docker").write_text(STUB.replace("{python}", sys.executable))
        (self.bin / "docker").chmod(0o755)
        self.state()

    def state(self, images=None, containers=(), pull_to=None, **extra):
        (self.base / "state.json").write_text(json.dumps(dict(
            images=images or {}, containers=list(containers), pull_to=pull_to or {}, **extra)))

    def read_state(self):
        return json.loads((self.base / "state.json").read_text())

    def call(self, *args, stdin=None, path=None):
        env = dict(os.environ, PATH=path if path is not None else "{}:{}".format(self.bin, os.environ["PATH"]),
                   STUB_DIR=str(self.base), APPSVC_DOCKER_STATE_DIR=str(self.state_dir))
        return subprocess.run([sys.executable, SCRIPT] + list(args), capture_output=True, text=True, env=env,
                              input=stdin if stdin is not None else "")

    def pull(self, images, login=LOGIN, *flags):
        request = {"registry_login": login, "images": [{"image": i, "pull": p} for i, p in images]}
        return self.call("pull", "--config", str(self.config), *flags, stdin=json.dumps(request))

    def calls(self):
        log = self.base / "log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def marker(self, name):
        return self.state_dir / (name + ".replace")


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def result(proc):
    """The one stateful JSON object on stdout."""
    assert proc.stdout.count("\n") == 1, proc.stdout
    return json.loads(proc.stdout)


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def no_secret(proc):
    assert PASSWORD not in proc.stdout and PASSWORD not in proc.stderr
    assert base64.b64encode(("salt:" + PASSWORD).encode()).decode() not in proc.stdout + proc.stderr


# ── credentials ───────────────────────────────────────────────────────────────

def test_credentials_are_written_once_with_tight_modes(env):
    proc = env.pull([])
    assert proc.returncode == 0
    assert result(proc) == {"changed": True, "comment": "credentials updated for " + REGISTRY}
    written = json.loads((env.config / "config.json").read_text())
    token = base64.b64encode(("salt:" + PASSWORD).encode()).decode()
    assert written == {"auths": {REGISTRY: {"auth": token}}}
    assert mode(env.config) == 0o700 and mode(env.config / "config.json") == 0o600
    assert not (env.config / "config.json.tmp").exists()
    again = env.pull([])
    assert result(again) == {"changed": False, "comment": "credentials for {} unchanged".format(REGISTRY)}
    no_secret(proc)
    no_secret(again)
    assert env.calls() == []                         # no `docker login`, no docker call at all


def test_equal_credentials_with_loose_modes_are_fixed(env):
    env.pull([])
    path = env.config / "config.json"
    os.chmod(path, 0o644)
    os.chmod(env.config, 0o755)
    proc = env.pull([])
    out = result(proc)
    assert out["changed"] is True and out["comment"].startswith("fixed mode of ")
    assert str(path) in out["comment"] and str(env.config) in out["comment"]
    assert mode(env.config) == 0o700 and mode(path) == 0o600
    assert result(env.pull([]))["changed"] is False
    no_secret(proc)


def test_dry_run_reports_loose_credential_modes_without_fixing(env):
    env.pull([])
    path = env.config / "config.json"
    os.chmod(path, 0o644)
    proc = env.pull([], LOGIN, "--dry-run")
    out = result(proc)
    assert out["changed"] is True and out["comment"] == "would fix mode of {}".format(path)
    assert mode(path) == 0o644


def test_credentials_use_a_unique_temp_file_and_leave_none_behind(env, tmp_path):
    env.pull([])
    env.pull([], dict(LOGIN, password="new-" + PASSWORD))
    assert sorted(item.name for item in env.config.iterdir()) == ["config.json"]
    assert not (env.config / "config.json.tmp").exists()
    # a stale file at the old fixed name is neither used nor touched
    (env.config / "config.json.tmp").write_text("other deploy")
    env.pull([], dict(LOGIN, password="third-" + PASSWORD))
    assert (env.config / "config.json.tmp").read_text() == "other deploy"
    assert "third-" + PASSWORD not in (env.config / "config.json.tmp").read_text()


def test_rotated_credentials_rewrite_and_a_login_removal_clears_auths(env):
    env.pull([])
    proc = env.pull([], dict(LOGIN, password="new-" + PASSWORD))
    assert result(proc)["changed"] is True
    assert "new-" + PASSWORD not in proc.stdout + proc.stderr
    proc = env.pull([], None)
    assert result(proc) == {"changed": True, "comment": "credentials updated (none: anonymous pulls)"}
    assert json.loads((env.config / "config.json").read_text()) == {"auths": {}}
    assert result(env.pull([], None))["changed"] is False


def test_an_existing_wider_file_is_tightened_to_auths_only(env):
    env.config.mkdir(parents=True)
    token = base64.b64encode(("salt:" + PASSWORD).encode()).decode()
    (env.config / "config.json").write_text(json.dumps({"auths": {REGISTRY: {"auth": token}}, "x": 1}))
    assert result(env.pull([]))["changed"] is True
    assert json.loads((env.config / "config.json").read_text()) == {"auths": {REGISTRY: {"auth": token}}}


@pytest.mark.parametrize("key", ["credsStore", "credHelpers"])
def test_credential_helpers_in_the_file_fail_and_the_file_stays(env, key):
    env.config.mkdir(parents=True)
    original = json.dumps({"auths": {}, key: "pass" if key == "credsStore" else {REGISTRY: "pass"}})
    (env.config / "config.json").write_text(original)
    proc = env.pull([(IMAGE, "missing")])
    assert proc.returncode == 1
    out = result(proc)
    assert out["changed"] is False and key in out["comment"] and out["comment"].startswith("failed: ")
    assert (env.config / "config.json").read_text() == original
    assert env.calls() == []                         # nothing pulled with an unknown credential store
    no_secret(proc)


def test_a_broken_config_file_fails(env):
    env.config.mkdir(parents=True)
    (env.config / "config.json").write_text("{not json")
    proc = env.pull([])
    assert proc.returncode == 1 and "not valid JSON" in result(proc)["comment"]


def test_dry_run_reports_credentials_without_writing(env):
    proc = env.pull([], LOGIN, "--dry-run")
    assert result(proc) == {"changed": True, "comment": "would update credentials for " + REGISTRY}
    assert not env.config.exists()
    no_secret(proc)
    env.pull([])
    assert result(env.pull([], LOGIN, "--dry-run"))["changed"] is False


# ── images ────────────────────────────────────────────────────────────────────

def test_missing_image_is_pulled_once_with_the_config_dir(env):
    proc = env.pull([("postgres:16.4", "missing")])
    out = result(proc)
    assert proc.returncode == 0 and out["changed"] is True
    assert "pulled postgres:16.4 (sha256:" + "ab" * 6 + ")" in out["comment"]
    assert ["--config", str(env.config), "pull", "postgres:16.4"] in env.calls()
    again = result(env.pull([("postgres:16.4", "missing")]))
    assert again["changed"] is False and "postgres:16.4 present" in again["comment"]
    assert [c for c in env.calls() if "pull" in c].__len__() == 1


def test_always_pull_changes_only_when_the_id_behind_the_tag_moved(env):
    old, new = "sha256:" + "9f" * 32, "sha256:" + "ab" * 32
    env.state(images={IMAGE: old}, pull_to={IMAGE: new})
    out = result(env.pull([(IMAGE, "always")]))
    assert out["changed"] is True
    assert "{}: new image sha256:{} (was sha256:{})".format(IMAGE, "ab" * 6, "9f" * 6) in out["comment"]
    out = result(env.pull([(IMAGE, "always")]))
    assert out["changed"] is False and "unchanged sha256:" + "ab" * 6 in out["comment"]
    assert len([c for c in env.calls() if "pull" in c]) == 2             # pulled every time


def test_always_with_no_local_image_is_a_change(env):
    out = result(env.pull([(IMAGE, "always")]))
    assert out["changed"] is True and "(was none)" in out["comment"]


def test_dry_run_missing_is_exact_and_always_is_checked_on_a_real_run_only(env):
    env.state(images={"a:1": "sha256:" + "11" * 32})
    proc = env.pull([("a:1", "missing"), ("b:1", "missing"), (IMAGE, "always")], None, "--dry-run")
    out = result(proc)
    assert out["changed"] is True
    assert "a:1 present" in out["comment"] and "would pull b:1" in out["comment"]
    assert IMAGE + ": checked on a real run only" in out["comment"]
    assert not [c for c in env.calls() if "pull" in c]                  # nothing pulled
    env.pull([], None)
    only_always = result(env.pull([(IMAGE, "always")], None, "--dry-run"))
    assert only_always["changed"] is False


def test_failed_pull_exits_1_with_dockers_stderr_and_no_secret(env):
    env.state(fail_pull=[IMAGE])
    proc = env.pull([(IMAGE, "missing")])
    assert proc.returncode == 1
    out = result(proc)
    assert out["changed"] is True and "pull access denied" in out["comment"]      # credentials were written
    assert "pull access denied" in proc.stderr
    no_secret(proc)


def test_pull_needs_a_valid_request(env):
    for stdin, text in (("not json", "not valid JSON"),
                        ('{"images": []}', None),
                        ('{"images": "x"}', "images must be a list"),
                        ('{"images": [{"image": "a"}]}', "each image needs"),
                        ('{"images": [{"image": "a", "pull": "never"}]}', "each image needs"),
                        ('{"registry_login": {"registry": "r"}, "images": []}', "registry_login needs"),
                        ('{"images": [], "extra": 1}', "must be an object")):
        proc = env.call("pull", "--config", str(env.config), stdin=stdin)
        if text is None:
            assert proc.returncode == 0
        else:
            assert proc.returncode == 1 and text in result(proc)["comment"], stdin


def test_docker_missing_fails_loud(env, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    proc = env.call("pull", "--config", str(env.config),
                    stdin=json.dumps({"registry_login": None, "images": [{"image": "a:1", "pull": "missing"}]}),
                    path=str(empty))
    assert proc.returncode == 1 and "docker is not installed" in result(proc)["comment"]


# ── pending replacement ───────────────────────────────────────────────────────

def test_mark_creates_the_marker_once(env):
    proc = env.call("mark", "--container", "shop-app")
    assert result(proc) == {"changed": True, "comment": "replacement pending"}
    assert env.marker("shop-app").exists() and mode(env.marker("shop-app")) == 0o644
    assert result(env.call("mark", "--container", "shop-app")) == {
        "changed": False, "comment": "replacement already pending"}


def test_mark_dry_run_writes_nothing(env):
    assert result(env.call("mark", "--container", "shop-app", "--dry-run")) == {
        "changed": True, "comment": "would mark replacement pending"}
    assert not env.marker("shop-app").exists()


def test_replace_keeps_the_old_container_while_the_marker_exists_and_keeps_the_marker(env):
    env.state(containers=["shop-app"])
    assert result(env.call("replace", "--container", "shop-app", "--timeout", "2100")) == {
        "changed": False, "comment": "no replacement pending"}
    assert env.calls() == []
    env.call("mark", "--container", "shop-app")
    proc = env.call("replace", "--container", "shop-app", "--timeout", "2100")
    assert result(proc) == {"changed": True,
                            "comment": "stopped shop-app and kept it as shop-app.appsvc-old until its replacement runs"}
    assert ["stop", "-t", "2100", "shop-app"] in env.calls()
    assert ["rename", "shop-app", "shop-app.appsvc-old"] in env.calls()
    assert not [c for c in env.calls() if c[0] == "rm"]
    assert env.read_state()["containers"] == ["shop-app.appsvc-old"] and env.marker("shop-app").exists()
    # a rerun before Salt created the successor (an apply killed in between): nothing to do
    assert result(env.call("replace", "--container", "shop-app")) == {
        "changed": False, "comment": "shop-app.appsvc-old kept from an earlier run; shop-app is created afresh"}


def test_replace_without_a_container_does_nothing(env):
    env.call("mark", "--container", "shop-app")
    assert result(env.call("replace", "--container", "shop-app")) == {
        "changed": False, "comment": "no container shop-app to replace"}
    assert env.marker("shop-app").exists()


def test_replace_with_both_the_container_and_a_kept_one_fails(env):
    env.state(containers=["shop-app", "shop-app.appsvc-old"])
    env.call("mark", "--container", "shop-app")
    proc = env.call("replace", "--container", "shop-app")
    assert proc.returncode == 1
    assert "shop-app and shop-app.appsvc-old both exist" in result(proc)["comment"]
    assert env.read_state()["containers"] == ["shop-app", "shop-app.appsvc-old"]


def test_a_failed_rename_starts_the_old_container_again(env):
    env.state(containers=["shop-app"], fail_rename=["shop-app"])
    env.call("mark", "--container", "shop-app")
    proc = env.call("replace", "--container", "shop-app")
    assert proc.returncode == 1 and "cannot rename shop-app" in result(proc)["comment"]
    assert "shop-app started again" in result(proc)["comment"]
    assert env.calls()[-1] == ["start", "shop-app"] and env.read_state()["containers"] == ["shop-app"]


def test_restore_brings_the_old_container_back_and_keeps_the_marker(env):
    env.state(containers=["shop-app.appsvc-old", "shop-app"])     # the failed successor exists
    env.call("mark", "--container", "shop-app")
    assert result(env.call("restore", "--container", "shop-app", "--dry-run")) == {
        "changed": True, "comment": "would restore shop-app from shop-app.appsvc-old"}
    proc = env.call("restore", "--container", "shop-app")
    assert result(proc) == {"changed": True, "comment": "restored the old shop-app (its replacement failed); "
                                                        "the replacement stays pending"}
    assert [c for c in env.calls() if c[0] in ("rm", "rename", "start")] == [
        ["rm", "-f", "shop-app"], ["rename", "shop-app.appsvc-old", "shop-app"], ["start", "shop-app"]]
    assert env.read_state()["containers"] == ["shop-app"] and env.marker("shop-app").exists()
    assert result(env.call("restore", "--container", "shop-app")) == {
        "changed": False, "comment": "no shop-app.appsvc-old to restore"}


def test_restore_when_salt_created_nothing(env):
    env.state(containers=["shop-app.appsvc-old"])
    assert result(env.call("restore", "--container", "shop-app"))["changed"] is True
    assert not [c for c in env.calls() if c[0] == "rm"]
    assert env.read_state()["containers"] == ["shop-app"]


def test_clear_removes_the_kept_container_and_the_marker(env):
    env.state(containers=["shop-app", "shop-app.appsvc-old"])
    env.call("mark", "--container", "shop-app")
    assert result(env.call("clear", "--container", "shop-app", "--dry-run")) == {
        "changed": True, "comment": "would remove shop-app.appsvc-old; would clear the pending replacement"}
    assert env.read_state()["containers"] == ["shop-app", "shop-app.appsvc-old"]
    assert result(env.call("clear", "--container", "shop-app")) == {
        "changed": True, "comment": "removed shop-app.appsvc-old; replacement cleared"}
    assert env.read_state()["containers"] == ["shop-app"] and not env.marker("shop-app").exists()


def test_delete_also_removes_a_kept_container(env):
    env.state(containers=["shop-old", "shop-old.appsvc-old"])
    proc = env.call("delete", "--container", "shop-old")
    assert result(proc) == {"changed": True, "comment": "removed shop-old.appsvc-old; stopped and removed shop-old"}
    assert env.read_state()["containers"] == []


def test_replace_dry_run_says_would_replace(env):
    env.state(containers=["shop-app"])
    env.call("mark", "--container", "shop-app")
    assert result(env.call("replace", "--container", "shop-app", "--dry-run")) == {
        "changed": True, "comment": "would replace shop-app"}
    assert env.read_state()["containers"] == ["shop-app"]
    assert not [c for c in env.calls() if c[0] in ("stop", "rm")]


def test_a_failed_stop_fails_and_keeps_the_marker_and_container(env):
    env.state(containers=["shop-app"], fail_stop=["shop-app"])
    env.call("mark", "--container", "shop-app")
    proc = env.call("replace", "--container", "shop-app")
    assert proc.returncode == 1 and "cannot stop shop-app" in result(proc)["comment"]
    assert env.marker("shop-app").exists() and env.read_state()["containers"] == ["shop-app"]


def test_clear_removes_the_marker_once(env):
    env.call("mark", "--container", "shop-app")
    assert result(env.call("clear", "--container", "shop-app", "--dry-run"))["comment"] == \
        "would clear the pending replacement"
    assert env.marker("shop-app").exists()
    assert result(env.call("clear", "--container", "shop-app")) == {"changed": True, "comment": "replacement cleared"}
    assert result(env.call("clear", "--container", "shop-app")) == {
        "changed": False, "comment": "no replacement pending"}


def test_delete_removes_the_container_and_the_marker_either_way(env):
    env.state(containers=["shop-old"])
    env.call("mark", "--container", "shop-old")
    proc = env.call("delete", "--container", "shop-old", "--timeout", "30")
    assert result(proc) == {"changed": True, "comment": "stopped and removed shop-old; replacement cleared"}
    assert ["stop", "-t", "30", "shop-old"] in env.calls() and not env.marker("shop-old").exists()
    assert result(env.call("delete", "--container", "shop-old")) == {"changed": False, "comment": "no container shop-old"}
    env.call("mark", "--container", "shop-old")                      # a marker without a container
    assert result(env.call("delete", "--container", "shop-old", "--dry-run")) == {
        "changed": True, "comment": "no container shop-old; would clear the pending replacement"}
    assert env.marker("shop-old").exists()
    assert result(env.call("delete", "--container", "shop-old")) == {
        "changed": True, "comment": "no container shop-old; replacement cleared"}
    assert not env.marker("shop-old").exists()


def test_delete_dry_run_changes_nothing(env):
    env.state(containers=["shop-old"])
    env.call("mark", "--container", "shop-old")
    assert result(env.call("delete", "--container", "shop-old", "--dry-run")) == {
        "changed": True, "comment": "would remove shop-old; would clear the pending replacement"}
    assert env.read_state()["containers"] == ["shop-old"] and env.marker("shop-old").exists()


@pytest.mark.parametrize("name", ["-x", "a b", "a/b", "../x", "", "a;b"])
def test_container_names_are_validated(env, name):
    for command in ("mark", "replace", "restore", "clear", "delete"):
        proc = env.call(command, "--container=" + name)
        assert proc.returncode == 1 and "invalid container name" in result(proc)["comment"]
    assert not env.state_dir.exists() and env.calls() == []


def test_negative_timeout_is_refused(env):
    proc = env.call("delete", "--container", "a", "--timeout", "-1")
    assert proc.returncode == 1 and "--timeout must be >= 0" in result(proc)["comment"]


def test_without_timeout_docker_stop_uses_the_containers_own(env):
    # A container with stop_timeout: 2100 must not be killed after a fixed 10 s.
    env.state(containers=["shop-old"])
    proc = env.call("delete", "--container", "shop-old")
    assert proc.returncode == 0, proc.stderr
    assert ["stop", "shop-old"] in env.calls()


@pytest.mark.parametrize("command", ["delete", "clear", "replace", "restore"])
def test_an_unreachable_daemon_fails_and_keeps_the_marker(env, command):
    # A failed inspect is not "no container"; delete/clear must not
    # report success and drop the marker (or a kept container) on it.
    env.state(containers=["shop-app", "shop-app.appsvc-old"])
    env.call("mark", "--container", "shop-app")
    env.state(containers=["shop-app", "shop-app.appsvc-old"], daemon_down=True)
    proc = env.call(command, "--container", "shop-app")
    assert proc.returncode == 1 and "Cannot connect to the Docker daemon" in result(proc)["comment"]
    assert env.marker("shop-app").exists()
    assert not [c for c in env.calls() if c[0] in ("stop", "rm", "rename", "start")]


@pytest.mark.parametrize("flags", [(), ("--dry-run",)])
@pytest.mark.parametrize("mode", ["missing", "always"])
def test_pull_fails_when_daemon_is_unreachable(env, mode, flags):
    env.state(images={IMAGE: "sha256:" + "11" * 32}, daemon_down=True)
    proc = env.pull([(IMAGE, mode)], LOGIN, *flags)
    assert proc.returncode == 1 and "Cannot connect to the Docker daemon" in result(proc)["comment"]
    assert not [c for c in env.calls() if "pull" in c]


def test_the_replacement_marker_survives_a_reboot(monkeypatch):
    # Not /run: after a reboot docker restarts the old container and nothing
    # would mark the replacement again (ADR 0027 amendment).
    import importlib.util
    spec = importlib.util.spec_from_file_location("appsvc_docker_mod", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.delenv("APPSVC_DOCKER_STATE_DIR", raising=False)
    assert mod.state_dir() == "/var/lib/appsvc/docker"
