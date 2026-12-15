#!{{ grains['pythonexecutable'] }}
# Rendered by Salt as a Jinja template (blocks/script.py): no Jinja syntax
# beyond the shebang - see tests/test_scripts.py.
"""appsvc-acme: issue one vhost's certificate with acme.sh and install it to appsvc's paths.

Run by the appsvc formula straight from salt:// (blocks/nginx_vhost.py, via
blocks/script.py: Salt `cmd.script` in `stateful` mode); nothing is installed
on the host. ADR 0028.

    appsvc-acme --acme-local PATH --cert-base BASE --reload CMD --domain D [--domain D]... [--dry-run]

PATH is the account's acme_local.sh from the acme formula (acme.sh with the
account's home, config, vars and args). The certificate is installed to
BASE_cert.cer, BASE_key.key, BASE_ca.cer and BASE_fullchain.cer; the first
--domain is the certificate's main domain. CMD is stored as acme.sh's
reload command, so the nightly `acme.sh --cron` renewal runs it too.

Needs acme.sh 3.1.8 or newer (`--version`); an older one fails the state.
Every call works on the ECC record: --issue gets --keylength ec-384, --info
and --install-cert get --ecc. An RSA record of the main domain fails the state
with how to remove it: without --ecc acme.sh picks the RSA record, so with both
there are two certificates where one is expected.

0. `acme_local.sh --version` and `--info -d D` with and without --ecc: the
   checks above.
1. `acme_local.sh --issue` with the domains, the four paths and CMD. acme.sh
   decides: exit 0 issued (installed, CMD run) - a change; exit 2 not due and
   the domains unchanged - step 2; anything else fails.
2. `acme_local.sh --info -d D`: if the stored install paths or reload command
   differ from ours, or a file is missing (a cert issued under other paths, or
   before appsvc passed a reload command), `--install-cert` once - a change.
   Otherwise no change.

--dry-run runs only the checks of step 0 and `--info`, and predicts: no cert yet, domains changed or
renewal due -> would issue; install settings differ -> would install;
otherwise no change. (acme.sh can also renew early on its CA's ARI hint; a
dry run doesn't see that.)

Stdout is Salt stateful output, one JSON object and nothing else:
    {"changed": true|false, "comment": "..."}
acme.sh's own output goes to stderr, without nginx's `[warn]` lines (the
reload command's deprecation warnings would bury the rest). Exit codes: 0 ok, 1 error.
Standard library only.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time

TRIM = 2000
RENEW_SKIP = 2          # acme.sh: not due, domains unchanged
# One key type in every call: without a key length acme.sh's --info and
# --install-cert pick the RSA record when one exists, while --issue defaults
# to ECC. Ours come last, so they also win over a --keylength in the account's args.
# ec-384: acme.sh 3.1.8 refuses ec-256 without --force (Let's Encrypt's advice).
ISSUE_KEY = ["--keylength", "ec-384"]
SELECT_KEY = ["--ecc"]
MIN_VERSION = (3, 1, 8)
VERSION_LINE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)\s*$", re.M)
DOMAIN_CONF_LINE = re.compile(r"^DOMAIN_CONF=(.*)$", re.M)
WARN = " [warn] "       # nginx, from the reload command: "2026/12/07 13:20:55 [warn] 185762#185762: ..."
SUFFIXES = (("Le_RealCertPath", "cert-file", "_cert.cer"),
            ("Le_RealKeyPath", "key-file", "_key.key"),
            ("Le_RealCACertPath", "ca-file", "_ca.cer"),
            ("Le_RealFullChainPath", "fullchain-file", "_fullchain.cer"))
INFO_LINE = re.compile(r"^(Le_\w+)=(.*)$")


class Failure(Exception):
    pass


def log(message):
    print(message, file=sys.stderr, flush=True)


def run(argv):
    log("+ " + " ".join(argv))
    result = subprocess.run(argv, capture_output=True)
    output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
    output = "\n".join(line for line in output.splitlines() if WARN not in line)
    log(output.rstrip())
    return result.returncode, output


def trim(output):
    output = output.strip()
    return "..." + output[-TRIM:] if len(output) > TRIM else output or "no output"


def wanted(cert_base, reload_cmd):
    """{conf key: value} appsvc wants stored for the cert."""
    values = {key: cert_base + suffix for key, _, suffix in SUFFIXES}
    values["Le_ReloadCmd"] = reload_cmd
    return values


def install_args(cert_base, reload_cmd):
    args = []
    for _, flag, suffix in SUFFIXES:
        args += ["--" + flag, cert_base + suffix]
    return args + ["--reloadcmd", reload_cmd]


def read_info(acme_local, domain, select):
    """(DOMAIN_CONF path, stored domain conf as {key: value}) of the record
    acme.sh picks with `select` (SELECT_KEY or none); the conf is empty when
    acme.sh has no cert there."""
    code, output = run([acme_local, "--info", "-d", domain] + select)
    if code:
        raise Failure("acme.sh --info failed (exit {}): {}".format(code, trim(output)))
    path = DOMAIN_CONF_LINE.search(output)
    conf = dict(m.groups() for m in map(INFO_LINE.match, output.splitlines()) if m)
    return (path.group(1).strip() if path else ""), (conf if conf.get("Le_Domain") else {})


def info(acme_local, domain):
    """The stored ECC domain conf (see read_info)."""
    return read_info(acme_local, domain, SELECT_KEY)[1]


def check_version(acme_local):
    code, output = run([acme_local, "--version"])
    if code:
        raise Failure("acme.sh --version failed (exit {}): {}".format(code, trim(output)))
    found = VERSION_LINE.search(output)
    if not found:
        raise Failure("acme.sh --version printed no version: {}".format(trim(output)))
    if tuple(map(int, found.groups())) < MIN_VERSION:
        raise Failure("acme.sh {} is older than {}: upgrade your acme (apply the acme state; "
                      "its `rev` must give 3.1.8 or newer)".format(
                          found.group(0).strip(), "v" + ".".join(map(str, MIN_VERSION))))


def check_no_rsa(acme_local, domain):
    """Fail when acme.sh holds an RSA record for `domain`: without --ecc acme.sh
    picks it over the ECC one, so the two certificates would be mixed up."""
    rsa_path, rsa_conf = read_info(acme_local, domain, [])
    ecc_path, _ = read_info(acme_local, domain, SELECT_KEY)
    if rsa_conf and rsa_path != ecc_path:
        raise Failure("acme.sh has an RSA certificate for {d} ({conf}); appsvc uses only ECC ones and "
                      "acme.sh picks the RSA one wherever no key type is given. Remove it: "
                      "{local} --remove -d {d} (then delete {dir} if you like)".format(
                          d=domain, conf=rsa_path, local=acme_local, dir=os.path.dirname(rsa_path)))


def check(acme_local, domain):
    check_version(acme_local)
    check_no_rsa(acme_local, domain)


def install_drift(conf, cert_base, reload_cmd):
    """Why the stored install settings or files are not what appsvc wants
    (a list of reasons; empty when they are)."""
    reasons = ["{} is {!r}, not {!r}".format(key, conf.get(key, ""), value)
               for key, value in sorted(wanted(cert_base, reload_cmd).items()) if conf.get(key, "") != value]
    reasons += ["{} is missing".format(cert_base + suffix)
                for _, _, suffix in SUFFIXES if not os.path.exists(cert_base + suffix)]
    return reasons


def stored_domains(conf):
    alt = conf.get("Le_Alt", "")
    return sorted(set([conf["Le_Domain"]] + ([d for d in alt.split(",") if d] if alt not in ("", "no") else [])))


def dry_run(acme_local, cert_base, reload_cmd, domains):
    if not os.path.exists(acme_local):
        return True, "would issue for {} ({} not there yet)".format(domains[0], acme_local)
    check(acme_local, domains[0])
    conf = info(acme_local, domains[0])
    if not conf:
        return True, "would issue a certificate for {}".format(", ".join(domains))
    wanted = sorted(set(domains))
    if stored_domains(conf) != wanted:
        return True, "would reissue: domains are {}, not {}".format(
            ", ".join(stored_domains(conf)), ", ".join(wanted))
    renew = conf.get("Le_NextRenewTime", "")
    if not renew.isdigit() or time.time() >= int(renew):
        return True, "would renew (next renewal time {})".format(conf.get("Le_NextRenewTimeStr", "unknown"))
    drift = install_drift(conf, cert_base, reload_cmd)
    if drift:
        return True, "would install the certificate: {}".format("; ".join(drift))
    return False, "certificate for {} is up to date, next renewal {}".format(
        domains[0], conf.get("Le_NextRenewTimeStr", "unknown"))


def apply(acme_local, cert_base, reload_cmd, domains):
    if not os.path.exists(acme_local):
        raise Failure("{} is missing: apply the acme state for this account first".format(acme_local))
    check(acme_local, domains[0])
    domain_args = []
    for domain in domains:
        domain_args += ["-d", domain]
    code, output = run([acme_local, "--issue"] + domain_args + ISSUE_KEY + install_args(cert_base, reload_cmd))
    if code == 0:
        return True, "issued a certificate for {}".format(", ".join(domains))
    if code != RENEW_SKIP:
        raise Failure("acme.sh --issue failed (exit {}): {}".format(code, trim(output)))
    conf = info(acme_local, domains[0])
    if not conf:
        raise Failure("acme.sh skipped issuing for {} but --info shows no certificate".format(domains[0]))
    drift = install_drift(conf, cert_base, reload_cmd)
    if not drift:
        return False, "certificate for {} is up to date, next renewal {}".format(
            domains[0], conf.get("Le_NextRenewTimeStr", "unknown"))
    code, output = run([acme_local, "--install-cert", "-d", domains[0]] + SELECT_KEY + install_args(cert_base, reload_cmd))
    if code:
        raise Failure("acme.sh --install-cert failed (exit {}): {}".format(code, trim(output)))
    return True, "installed the certificate for {}: {}".format(domains[0], "; ".join(drift))


def stateful(changed, comment):
    return json.dumps({"changed": bool(changed), "comment": comment})


def main(argv=None):
    parser = argparse.ArgumentParser(prog="appsvc-acme", description=" ".join(__doc__.split("\n\n")[0].split()))
    parser.add_argument("--acme-local", required=True)
    parser.add_argument("--cert-base", required=True)
    parser.add_argument("--reload", required=True, dest="reload_cmd")
    parser.add_argument("--domain", required=True, action="append", dest="domains")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.dry_run:
            changed, comment = dry_run(args.acme_local, args.cert_base, args.reload_cmd, args.domains)
        else:
            changed, comment = apply(args.acme_local, args.cert_base, args.reload_cmd, args.domains)
    except Exception as err:     # Failure, OSError, anything: Salt gets its JSON line
        if not isinstance(err, (Failure, OSError)):
            err = "{}: {}".format(type(err).__name__, err)
        print(str(err), file=sys.stderr)
        print(stateful(False, "failed: " + str(err)))
        return 1
    print(stateful(changed, comment))
    return 0


if __name__ == "__main__":
    sys.exit(main())
