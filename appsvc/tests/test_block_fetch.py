import re
import pytest

from appsvc_blocks.fetch import archive_path, chain_check_command, chain_guard, fetch_kind, fetch_source, run_as_user, tar_extract_command
from appsvc_lib.plan import Plan


def test_archive_path_joins_cache_dir_kind_instance_and_url_basename():
    source = "https://github.com/VictoriaMetrics/VictoriaMetrics/releases/download/v1.101.0/victoria-metrics-linux-amd64-v1.101.0.tar.gz"
    path = archive_path("/var/cache/salt/appsvc/", "vmserver", "vm1", source)
    assert path == "/var/cache/salt/appsvc/vmserver/vm1/victoria-metrics-linux-amd64-v1.101.0.tar.gz"
    # query/fragment stripped: a signed URL caches under the plain name
    assert archive_path("/var/cache/salt/appsvc/", "vmserver", "vm1", source + "?auth=token#x") == path
    with pytest.raises(ValueError, match="filename"):
        archive_path("/var/cache/salt/appsvc", "vmserver", "vm1", "https://example.com/")


def test_same_basename_from_two_instances_never_shares_a_cache_file():
    plan = Plan()
    for name, url in (("a", "https://one.example/v1/release.tar.gz"),
                      ("b", "https://two.example/v2/release.tar.gz")):
        fetch_source(plan, ["appsvc", name], {"type": "t", "install_dir": "/opt/" + name,
                                              "user": {"name": "root"},
                                              "svc": {"source": url, "executable": False}})
    archives = sorted(e["kwargs"]["name"] for e in plan.states if e["state"] == "file.managed")
    assert archives == ["/var/cache/salt/appsvc/t/a/release.tar.gz",
                        "/var/cache/salt/appsvc/t/b/release.tar.gz"]


def test_tar_extract_command_includes_optional_args_and_unpack():
    assert tar_extract_command("/cache/a.tar.gz", "/opt/app") == (
        "tar --no-same-owner --directory /opt/app --extract --file /cache/a.tar.gz"
    )
    assert tar_extract_command("/cache/a.tar.gz", "/opt/app", args="--strip-components=1", unpack="binary") == (
        "tar --strip-components=1 --no-same-owner --directory /opt/app --extract --file /cache/a.tar.gz binary"
    )


def test_fetch_kind_recognizes_archive_suffixes():
    for suffix in (".tar.gz", ".tgz", ".tar"):
        assert fetch_kind({"source": "https://x/app" + suffix}) == "archive"


def test_fetch_kind_defaults_to_file_for_scripts_and_extensionless_and_randomized_names():
    assert fetch_kind({"source": "https://x/redis_check.py"}) == "file"
    assert fetch_kind({"source": "https://x/my_binary"}) == "file"
    assert fetch_kind({"source": "https://x/redis_check.kgqGOxiz.py"}) == "file"


def test_fetch_kind_explicit_kind_wins_over_tar_and_suffix():
    assert fetch_kind({"kind": "file", "tar": {}, "source": "https://x/app.tar.gz"}) == "file"
    assert fetch_kind({"kind": "archive", "source": "https://x/script.py"}) == "archive"


def test_fetch_kind_invalid_explicit_kind_raises():
    with pytest.raises(ValueError, match="svc.kind"):
        fetch_kind({"kind": "zip"})


def test_fetch_kind_tar_present_wins_over_non_archive_suffix():
    assert fetch_kind({"tar": {}, "source": "https://x/redis_check.py"}) == "archive"


def test_fetch_kind_unsupported_suffix_raises_naming_it():
    with pytest.raises(ValueError, match=r"\.zip"):
        fetch_kind({"source": "https://x/app.zip"})


def test_fetch_kind_bare_gz_raises_but_tar_gz_does_not():
    with pytest.raises(ValueError, match=r"\.gz"):
        fetch_kind({"source": "https://x/app.gz"})
    assert fetch_kind({"source": "https://x/app.tar.gz"}) == "archive"


def test_fetch_kind_query_string_stripped_before_suffix_check():
    assert fetch_kind({"source": "https://x/y/app.tar.gz?token=1"}) == "archive"


def _extract_unless(user, svc):
    plan = Plan()
    settings = {"type": "t", "install_dir": "/opt/t", "user": user,
                "svc": dict({"source": "https://x/a.tar.gz", "tar": {}, "exec": "/opt/t/a"}, **svc)}
    fetch_source(plan, ["t"], settings)
    (extract,) = [e for e in plan.states if e["id"] == "t_extract"]
    return extract["kwargs"].get("unless")


def test_run_as_user_wraps_for_non_root_only():
    assert run_as_user("true", "vm") == "runuser -u vm -- /bin/bash -c true"
    assert run_as_user("echo 'a b'", "vm") == "runuser -u vm -- /bin/bash -c 'echo '\"'\"'a b'\"'\"''"
    assert run_as_user("true", "root") == "true"
    assert run_as_user("true", None) == "true"


def test_version_check_runs_as_the_instance_user():
    check = "[[ $({binary} --version) =~ 1 ]]"
    assert _extract_unless({"name": "vm"}, {"version_check": check}) == [
        "runuser -u vm -- /bin/bash -c '[[ $(/opt/t/a --version) =~ 1 ]]'"]


def test_wrapped_version_check_sets_a_neutral_cwd():
    # runuser keeps salt-ssh's root-only cwd; the service user can't enter it
    plan = Plan()
    fetch_source(plan, ["t"], {"type": "t", "install_dir": "/opt/t", "user": {"name": "vm"},
                               "svc": {"source": "https://x/a.tar.gz", "tar": {}, "exec": "/opt/t/a",
                                       "version_check": "true"}})
    (extract,) = [e for e in plan.states if e["id"] == "t_extract"]
    assert extract["kwargs"]["cwd"] == "/"
    assert "cwd" not in _plan_extract_kwargs("root")


def _plan_extract_kwargs(user):
    plan = Plan()
    fetch_source(plan, ["t"], {"type": "t", "install_dir": "/opt/t", "user": {"name": user},
                               "svc": {"source": "https://x/a.tar.gz", "tar": {}, "exec": "/opt/t/a",
                                       "version_check": "true"}})
    return [e for e in plan.states if e["id"] == "t_extract"][0]["kwargs"]


def test_version_check_unwrapped_for_root_instance():
    check = "[[ $({binary} --version) =~ 1 ]]"
    assert _extract_unless({"name": "root"}, {"version_check": check}) == ["[[ $(/opt/t/a --version) =~ 1 ]]"]
    assert _extract_unless({}, {"version_check": check}) == ["[[ $(/opt/t/a --version) =~ 1 ]]"]


def test_version_stamp_check_stays_root_and_unwrapped():
    (check,) = _extract_unless({"name": "vm"}, {"version_stamp": True, "version": "v1"})
    assert not check.startswith("runuser") and "/opt/t/.appsvc_version" in check


def _plan(svc, require=(), install_dir="/opt/t"):
    plan = Plan()
    settings = {"type": "t", "install_dir": install_dir, "user": {"name": "root"},
                "svc": dict({"source": "https://x/a.tar.gz", "tar": {}, "exec": "/opt/t/a",
                             "move": {"src": "/opt/t/a", "dst": "/opt/t/b"}}, **svc)}
    fetch_source(plan, ["t"], settings, require=require)
    return {e["id"]: e["kwargs"] for e in plan.states}


def test_archive_guard_gates_extract_move_and_executable():
    states = _plan({}, require=[("file", "t_install_dir")])
    guard = states["t_root_chain"]
    assert guard["require"] == [("file", "t_install_dir")]
    # The download's cache dir and the move target are root writes too
    assert guard["onlyif"] == [chain_check_command(["/opt/t", "/var/cache/salt/appsvc/t/t"])]
    assert guard["shell"] == "/bin/bash" and guard["name"].endswith("exit 1")
    assert states["t_archive"]["require"] == [("cmd", "t_root_chain")]
    assert ("cmd", "t_root_chain") in states["t_extract"]["require"]
    # move and the executable follow the extract, which waits for the guard
    assert states["t_move"]["require"] == [("cmd", "t_extract")]
    assert states["t_executable_exists"]["require"] == [("file", "t_move")]


def test_archive_guard_gates_move_without_extract():
    states = _plan({"tar": None})
    assert ("cmd", "t_root_chain") in states["t_move"]["require"]


def test_file_kind_guard_gates_file_managed_on_target_dir():
    plan = Plan()
    fetch_source(plan, ["t"], {"type": "t", "install_dir": "/opt/t", "user": {"name": "root"},
                               "svc": {"kind": "file", "source": "salt://x/a.py", "target": "/opt/t/bin/a.py"}})
    states = {e["id"]: e["kwargs"] for e in plan.states}
    assert states["t_root_chain"]["onlyif"] == [chain_check_command(["/opt/t/bin"])]
    assert states["t_file"]["require"] == [("cmd", "t_root_chain")]


def test_chain_check_only_stats_and_quotes_paths():
    command = chain_check_command(["/opt/it's here"])
    assert command.endswith("bash '/opt/it'\"'\"'s here'")
    for forbidden in ("--version", "exec ", "source "):
        assert forbidden not in command


def test_chain_guard_has_no_require_without_preparation():
    plan = Plan()
    chain_guard(plan, "x", ["/opt/x"])
    assert "require" not in plan.states[0]["kwargs"]


def _chain_bad(*paths):
    import subprocess
    return subprocess.run(chain_check_command(list(paths)), shell=True).returncode == 0


def test_chain_check_runs_for_real():
    assert not _chain_bad("/usr/bin")                 # root-owned, not writable
    assert not _chain_bad("/usr/lib/appsvc-missing/x")  # missing parts are skipped
    assert _chain_bad("/tmp/appsvc-missing/x")        # world-writable ancestor
    assert _chain_bad("relative/path")
    assert _chain_bad("/usr/bin", "/tmp")


def test_guard_is_never_returned_as_a_restart_trigger():
    plan = Plan()
    refs, _ = fetch_source(plan, ["t"], {"type": "t", "install_dir": "/opt/t", "user": {"name": "root"},
                                      "svc": {"source": "https://x/a.tar.gz", "executable": False}})
    assert ("cmd", "t_root_chain") not in refs and refs == [("file", "t_archive")]


def test_archive_guard_covers_a_move_target_outside_install_dir():
    states = _plan({"move": {"src": "/opt/t/a", "dst": "/usr/local/bin/a"}})
    assert states["t_root_chain"]["onlyif"] == [
        chain_check_command(["/opt/t", "/var/cache/salt/appsvc/t/t", "/usr/local/bin"])]


@pytest.mark.parametrize("data_dir", ["/opt/t", "/opt", "/opt/t/"])
def test_data_dirs_must_not_contain_the_program_files(data_dir):
    # Recursive ownership would hand install_dir to the service user.
    with pytest.raises(ValueError, match="svc.data_dirs: .* contains the root-owned program files at /opt/t"):
        _plan({"data_dirs": [data_dir]})
    _plan({"data_dirs": ["/opt/t/data"]})


def test_data_dirs_must_not_contain_a_file_kind_target():
    with pytest.raises(ValueError, match="contains the root-owned program files at /opt/t/bin/a.py"):
        fetch_source(Plan(), ["t"], {"type": "t", "install_dir": "/opt/t", "user": {"name": "root"},
                                     "svc": {"kind": "file", "source": "salt://x/a.py",
                                             "target": "/opt/t/bin/a.py", "data_dirs": ["/opt/t/bin"]}})


@pytest.mark.parametrize("svc, words", [
    ({"exec": "/home/t/venv/bin/python /opt/t/a"}, "(exec's first word)"),
    ({"executable": "/usr/local/bin/a"}, "is outside install_dir"),
    ({"executable": "bin/a"}, "is outside install_dir"),
    ({"executable": "/opt/t/../x"}, "is outside install_dir"),
])
def test_executable_outside_install_dir_fails_the_render(svc, words):
    # Root sets the owner and mode of `executable`.
    with pytest.raises(ValueError, match=r"svc.executable .*{}.*set svc.executable: false".format(re.escape(words))):
        _plan(svc)


def test_executable_false_or_inside_install_dir_renders():
    states = _plan({"exec": "/home/t/venv/bin/python /opt/t/a", "executable": False})
    assert "t_executable" not in states
    assert _plan({"executable": "/opt/t/b"})["t_executable"]["name"] == "/opt/t/b"


@pytest.mark.parametrize("extra", [{"mode": "750"}, {"target": "/opt/t/bin"}])
def test_archive_rejects_file_only_keys(extra):
    with pytest.raises(ValueError, match=r"only applies to kind: file"):
        _plan(extra)


def test_archive_rejects_missing_source_and_incomplete_move():
    with pytest.raises(ValueError, match="svc.source is empty"):
        fetch_source(Plan(), ["t"], {"type": "t", "install_dir": "/opt/t", "user": {"name": "root"},
                                     "svc": {"tar": {}}})
    with pytest.raises(ValueError, match="svc.move.dst"):
        _plan({"move": {"src": "/opt/t/a"}})
    with pytest.raises(ValueError, match="svc.move.src"):
        _plan({"move": {"dst": "/opt/t/b"}})
