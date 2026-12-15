"""files/scripts/appsvc_acme/appsvc_acme.py against a fake acme_local.sh."""

import json
import os
import subprocess
import sys
import time

import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "files", "scripts", "appsvc_acme", "appsvc_acme.py")
RELOAD = "nginx -s reload"
SUFFIXES = {"Le_RealCertPath": "_cert.cer", "Le_RealKeyPath": "_key.key",
            "Le_RealCACertPath": "_ca.cer", "Le_RealFullChainPath": "_fullchain.cer"}
FLAGS = {"--cert-file": "Le_RealCertPath", "--key-file": "Le_RealKeyPath",
         "--ca-file": "Le_RealCACertPath", "--fullchain-file": "Le_RealFullChainPath",
         "--reloadcmd": "Le_ReloadCmd"}

# A stand-in for acme.sh behind acme_local.sh: the stored domain conf is a
# JSON file, exit codes come from files, every call is logged.
FAKE = r'''#!{python}
import json, os, sys
state = {state!r}
args = sys.argv[1:]
with open(os.path.join(state, "calls"), "a") as f:
    f.write(json.dumps(args) + "\n")
conf_path = os.path.join(state, "conf.json")
# Like acme.sh's _initpath: without a key length, an RSA record wins.
rsa_path = os.path.join(state, "conf_rsa.json")
rsa = "--ecc" not in args and "--keylength" not in args and os.path.exists(rsa_path)
if rsa:
    conf_path = rsa_path
conf = json.load(open(conf_path)) if os.path.exists(conf_path) else None
def rc(name):
    path = os.path.join(state, name)
    return int(open(path).read()) if os.path.exists(path) else 0
flags = {flags!r}
def install(conf):
    for flag, key in flags.items():
        conf[key] = args[args.index(flag) + 1]
    for flag in flags:
        if flag != "--reloadcmd":
            open(args[args.index(flag) + 1], "w").write("pem")
    json.dump(conf, open(conf_path, "w"))
if args[0] == "--version":
    print("https://github.com/acmesh-official/acme.sh")
    version = os.path.join(state, "version")
    print(open(version).read() if os.path.exists(version) else "v3.1.8")
    sys.exit(rc("version_rc"))
if args[0] == "--info":
    print("DOMAIN_CONF=/somewhere/{{0}}{{1}}/{{0}}.conf".format(args[2], "" if rsa else "_ecc"))
    if conf is None:
        print("cat: /somewhere: No such file or directory")
    else:
        for key, value in conf.items():
            print("{{}}={{}}".format(key, value))
    sys.exit(rc("info_rc"))
if args[0] == "--issue":
    print("issue log line")
    code = rc("issue_rc")
    if code == 0:
        domains = [args[i + 1] for i, a in enumerate(args) if a == "-d"]
        install({{"Le_Domain": domains[0], "Le_Alt": ",".join(domains[1:]) or "no",
                 "Le_NextRenewTime": "9999999999", "Le_NextRenewTimeStr": "later"}})
    sys.exit(code)
if args[0] == "--install-cert":
    print("install log line")
    print("2026/12/07 13:49:39 [warn] 1#1: protocol options redefined")
    code = rc("install_rc")
    if code == 0:
        install(conf)
    sys.exit(code)
sys.exit(99)
'''


class Env:
    def __init__(self, tmp_path):
        self.state = tmp_path / "state"
        self.state.mkdir()
        self.certs = tmp_path / "cert"
        self.certs.mkdir()
        self.base = str(self.certs / "app_a.example.com")
        self.local = tmp_path / "acme_local.sh"
        self.local.write_text(FAKE.format(python=sys.executable, state=str(self.state), flags=FLAGS))
        self.local.chmod(0o755)

    def set(self, name, value):
        (self.state / name).write_text(str(value))

    def stored(self, domain="a.example.com", alt="no", renew=None, base=None, reload=RELOAD, files=True):
        """A cert acme.sh already has, installed to `base` (ours by default)."""
        base = base or self.base
        conf = {"Le_Domain": domain, "Le_Alt": alt,
                "Le_NextRenewTime": str(renew if renew is not None else int(time.time()) + 86400),
                "Le_NextRenewTimeStr": "tomorrow", "Le_ReloadCmd": reload}
        conf.update({key: base + suffix for key, suffix in SUFFIXES.items()})
        (self.state / "conf.json").write_text(json.dumps(conf))
        if files:
            for suffix in SUFFIXES.values():
                with open(base + suffix, "w") as f:
                    f.write("pem")

    def conf(self):
        return json.loads((self.state / "conf.json").read_text())

    def calls(self):
        path = self.state / "calls"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def call(self, *domains, dry_run=False, local=None):
        cmd = [sys.executable, SCRIPT, "--acme-local", str(local or self.local),
               "--cert-base", self.base, "--reload", RELOAD]
        for domain in domains or ("a.example.com",):
            cmd += ["--domain", domain]
        if dry_run:
            cmd.append("--dry-run")
        return subprocess.run(cmd, capture_output=True, text=True)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def result(proc):
    fields = json.loads(proc.stdout)
    assert set(fields) == {"changed", "comment"} and isinstance(fields["changed"], bool)
    return fields["changed"], fields["comment"]


def ours(env):
    args = []
    for flag, key in FLAGS.items():
        args += [flag, RELOAD if key == "Le_ReloadCmd" else env.base + SUFFIXES[key]]
    return args


# --- real runs ------------------------------------------------------------

def test_new_certificate_is_issued_with_our_paths_and_reload_command(env):
    proc = env.call("a.example.com", "b.example.com")
    assert proc.returncode == 0, proc.stderr
    assert result(proc) == (True, "issued a certificate for a.example.com, b.example.com")
    assert env.calls()[3:] == [["--issue", "-d", "a.example.com", "-d", "b.example.com",
                            "--keylength", "ec-384"] + ours(env)]
    assert "issue log line" in proc.stderr


def test_certificate_not_due_with_our_settings_is_no_change(env):
    env.stored()
    env.set("issue_rc", 2)
    proc = env.call()
    assert proc.returncode == 0, proc.stderr
    changed, comment = result(proc)
    assert not changed and comment == "certificate for a.example.com is up to date, next renewal tomorrow"
    assert env.calls() == [["--version"], ["--info", "-d", "a.example.com"],
                           ["--info", "-d", "a.example.com", "--ecc"], env.calls()[3],
                           ["--info", "-d", "a.example.com", "--ecc"]]
    assert env.calls()[3][0] == "--issue"


def test_certificate_installed_elsewhere_is_installed_to_our_paths(env, tmp_path):
    env.stored(base=str(tmp_path / "legacy"))
    env.set("issue_rc", 2)
    proc = env.call()
    assert proc.returncode == 0, proc.stderr
    changed, comment = result(proc)
    assert changed and comment.startswith("installed the certificate for a.example.com: Le_RealCACertPath is ")
    assert env.calls()[-1] == ["--install-cert", "-d", "a.example.com", "--ecc"] + ours(env)
    assert env.conf()["Le_RealFullChainPath"] == env.base + "_fullchain.cer"
    assert "install log line" in proc.stderr and "[warn]" not in proc.stderr
    assert os.path.exists(env.base + "_key.key")


RSA_FAILURE = ("failed: acme.sh has an RSA certificate for a.example.com "
               "(/somewhere/a.example.com/a.example.com.conf); appsvc uses only ECC ones and acme.sh "
               "picks the RSA one wherever no key type is given. Remove it: {} --remove -d "
               "a.example.com (then delete /somewhere/a.example.com if you like)")


@pytest.mark.parametrize("with_ecc", [True, False])
def test_an_rsa_record_of_the_main_domain_fails_with_how_to_remove_it(env, tmp_path, with_ecc):
    if with_ecc:
        env.stored()
    (env.state / "conf_rsa.json").write_text(json.dumps(
        {"Le_Domain": "a.example.com", "Le_Alt": "no", "Le_NextRenewTime": "9999999999",
         "Le_RealFullChainPath": str(tmp_path / "rsa_fullchain.cer"), "Le_ReloadCmd": ""}))
    env.set("issue_rc", 2)
    for dry_run in (False, True):
        proc = env.call(dry_run=dry_run)
        assert proc.returncode == 1
        assert result(proc) == (False, RSA_FAILURE.format(env.local))
    assert "--issue" not in [c[0] for c in env.calls()]


def test_a_removed_rsa_record_is_no_longer_in_the_way(env):
    # acme.sh --remove renames the conf: --info without --ecc then shows no record.
    env.stored()
    env.set("issue_rc", 2)
    assert result(env.call()) == (False, "certificate for a.example.com is up to date, next renewal tomorrow")


@pytest.mark.parametrize("version", ["v3.1.7", "v3.0.8", "v2.9.0"])
def test_acme_sh_older_than_3_1_8_fails_asking_to_upgrade(env, version):
    env.set("version", version)
    for dry_run in (False, True):
        proc = env.call(dry_run=dry_run)
        assert proc.returncode == 1
        assert result(proc) == (False, "failed: acme.sh {} is older than v3.1.8: upgrade your acme "
                                       "(apply the acme state; its `rev` must give 3.1.8 or newer)".format(version))
    assert [c[0] for c in env.calls()] == ["--version", "--version"]


@pytest.mark.parametrize("version", ["v3.1.8", "v3.1.10", "v3.2.0", "v4.0.0"])
def test_acme_sh_3_1_8_and_newer_pass(env, version):
    env.set("version", version)
    assert env.call().returncode == 0


def test_unreadable_acme_sh_version_fails(env):
    env.set("version", "something else")
    proc = env.call()
    assert proc.returncode == 1
    assert result(proc)[1].startswith("failed: acme.sh --version printed no version: ")


def test_certificate_without_reload_command_gets_one(env):
    env.stored(reload="")
    env.set("issue_rc", 2)
    changed, comment = result(env.call())
    assert changed and comment == ("installed the certificate for a.example.com: "
                                   "Le_ReloadCmd is '', not 'nginx -s reload'")
    assert env.conf()["Le_ReloadCmd"] == RELOAD


def test_missing_file_with_our_settings_is_reinstalled(env):
    env.stored()
    os.remove(env.base + "_key.key")
    env.set("issue_rc", 2)
    changed, comment = result(env.call())
    assert changed and comment.endswith(": {}_key.key is missing".format(env.base))
    assert env.calls()[-1][0] == "--install-cert"


def test_second_run_after_an_install_is_no_change(env, tmp_path):
    env.stored(base=str(tmp_path / "legacy"), reload="")
    env.set("issue_rc", 2)
    assert result(env.call())[0]
    assert not result(env.call())[0]


def test_issue_failure_fails_with_acme_output(env):
    env.set("issue_rc", 1)
    proc = env.call()
    assert proc.returncode == 1
    changed, comment = result(proc)
    assert not changed and comment == "failed: acme.sh --issue failed (exit 1): issue log line"


def test_install_failure_fails(env, tmp_path):
    env.stored(base=str(tmp_path / "legacy"))
    env.set("issue_rc", 2)
    env.set("install_rc", 1)
    proc = env.call()
    assert proc.returncode == 1
    assert result(proc)[1] == "failed: acme.sh --install-cert failed (exit 1): install log line"


def test_skip_without_a_stored_certificate_fails(env):
    env.set("issue_rc", 2)
    proc = env.call()
    assert proc.returncode == 1
    assert result(proc)[1] == "failed: acme.sh skipped issuing for a.example.com but --info shows no certificate"


def test_info_failure_fails(env):
    env.stored()
    env.set("issue_rc", 2)
    env.set("info_rc", 3)
    proc = env.call()
    assert proc.returncode == 1
    assert result(proc)[1].startswith("failed: acme.sh --info failed (exit 3): DOMAIN_CONF=")


def test_missing_acme_local_fails(env, tmp_path):
    proc = env.call(local=tmp_path / "nope.sh")
    assert proc.returncode == 1
    assert result(proc)[1] == ("failed: {} is missing: apply the acme state for this account "
                               "first".format(tmp_path / "nope.sh"))


# --- dry runs: only --info ------------------------------------------------

def dry(env, *domains, **kwargs):
    proc = env.call(*domains, dry_run=True, **kwargs)
    assert proc.returncode == 0, proc.stderr
    assert all(c[0] in ("--version", "--info") for c in env.calls())
    return result(proc)


def test_dry_run_without_a_certificate_would_issue(env):
    assert dry(env, "a.example.com", "b.example.com") == (
        True, "would issue a certificate for a.example.com, b.example.com")


def test_dry_run_without_acme_local_would_issue(env, tmp_path):
    changed, comment = dry(env, local=tmp_path / "nope.sh")
    assert changed and "not there yet" in comment


def test_dry_run_up_to_date(env):
    env.stored()
    assert dry(env) == (False, "certificate for a.example.com is up to date, next renewal tomorrow")


def test_dry_run_compares_domains_as_a_set_like_acme_sh(env):
    env.stored(alt="b.example.com")
    assert dry(env, "a.example.com", "b.example.com")[0] is False
    assert dry(env, "a.example.com", "b.example.com", "a.example.com")[0] is False


def test_dry_run_changed_domains_would_reissue(env):
    env.stored(alt="b.example.com")
    assert dry(env, "a.example.com", "c.example.com") == (
        True, "would reissue: domains are a.example.com, b.example.com, not a.example.com, c.example.com")


def test_dry_run_due_certificate_would_renew(env):
    env.stored(renew=int(time.time()) - 1)
    assert dry(env) == (True, "would renew (next renewal time tomorrow)")


def test_dry_run_other_install_settings_would_install(env):
    env.stored(reload="")
    assert dry(env) == (True, "would install the certificate: Le_ReloadCmd is '', not 'nginx -s reload'")
