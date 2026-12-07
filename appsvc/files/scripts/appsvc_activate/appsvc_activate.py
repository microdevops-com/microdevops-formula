#!{{ grains['pythonexecutable'] }}
# Rendered by Salt as a Jinja template (blocks/script.py): no Jinja syntax
# beyond the shebang - see tests/test_scripts.py.
"""appsvc-activate: put one staged config file live, test it, roll back on failure.

Run by the appsvc formula straight from salt:// (blocks/nginx_vhost.py,
blocks/php_fpm.py, via blocks/script.py: Salt `cmd.script` in `stateful`
mode); nothing is installed on the host. ADR 0025.

    appsvc-activate --staged S --live L [--link E] --test CMD --reload CMD [--dry-run]

Up to date (live bytes == staged bytes, and --link, if given, is a symlink to
L): `changed: false`, no test, no reload. Otherwise --test runs once on the
current config first (the pre-check), then the staged bytes are written to L
atomically (644 root:root), the link is created if missing, then --test and
--reload run via /bin/sh -c. A failing pre-check does not stop the run (the
new config may be what fixes it) but is reported: a later test failure says
the config already failed before this change, with both outputs, and a
passing one says the change fixed it. If the test or reload fails, or
anything else goes wrong once L may have been written (an exception
included), the old bytes are put back (L is removed if it was absent), a link
created by this run is removed, and the run fails; nothing is reloaded after
a restore, the daemon still runs the old config. The next run finds live != staged and tries again.
If the restore itself fails, the error says so: L may then hold the untested
config, and the next run would take it as up to date.
Command output is decoded as UTF-8 with replacement: any bytes are fine.
nginx's `[warn]` lines are dropped from it (a host's deprecation warnings
would otherwise fill the trimmed output and hide the error).

Stdout is Salt stateful output, one JSON object and nothing else:
    {"changed": true|false, "comment": "..."}
Step logs go to stderr. Exit codes: 0 ok, 1 error.
Standard library only.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile

TRIM = 2000
WARN = " [warn] "     # nginx: "2026/12/07 13:20:55 [warn] 185762#185762: ..."


class Failure(Exception):
    pass


def log(message):
    print(message, file=sys.stderr, flush=True)


def read(path):
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        return None


def link_ok(link, live):
    return os.path.islink(link) and os.readlink(link) == live


def write_atomic(path, data):
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o755, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".appsvc-activate.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(tmp, 0o644)
        try:
            os.chown(tmp, 0, 0)
        except PermissionError:
            if os.geteuid() == 0:
                raise
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass
        raise


def run(command):
    log("+ " + command)
    result = subprocess.run(["/bin/sh", "-c", command], capture_output=True)
    output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
    output = "\n".join(line for line in output.splitlines() if WARN not in line).strip()
    if len(output) > TRIM:
        output = "..." + output[-TRIM:]
    return result.returncode, output


def activate(staged, live, link, test, reload_cmd, dry_run):
    """Returns (changed, comment); raises Failure."""
    new = read(staged)
    old = read(live)
    if link and os.path.lexists(link) and not link_ok(link, live):
        raise Failure("{} exists and is not a symlink to {}; nothing touched".format(link, live))
    if dry_run:
        if new is not None and old == new and (not link or link_ok(link, live)):
            return False, "{} is up to date".format(live)
        return True, "would activate {}{}".format(live, " (staged file not rendered yet)" if new is None else "")
    if new is None:
        raise Failure("staged file {} is missing".format(staged))
    link_present = bool(link) and link_ok(link, live)
    if old == new and (not link or link_present):
        return False, "{} is up to date".format(live)

    # The pre-check: whether the config already fails the test before this
    # run touches anything, so a failure below is attributed correctly.
    pre_code, pre_output = run(test)

    created_link = False

    def restore():
        if old is None:
            try:
                os.remove(live)
            except FileNotFoundError:
                pass
        else:
            write_atomic(live, old)
        if created_link:
            try:
                os.remove(link)
            except FileNotFoundError:
                pass

    # From the first write on, every way out but success restores: a failed
    # command, and equally an exception, or the next run would find live ==
    # staged and skip the test.
    try:
        if old != new:
            write_atomic(live, new)
        if link and not link_present:
            os.makedirs(os.path.dirname(link), mode=0o755, exist_ok=True)
            os.symlink(live, link)
            created_link = True
        for what, command in (("test", test), ("reload", reload_cmd)):
            code, output = run(command)
            if code and what == "test" and pre_code:
                raise Failure("test failed (exit {}), and the config already failed it before this "
                              "change (exit {})".format(code, pre_code),
                              "before: {} | with this change: {}".format(pre_output or "no output",
                                                                         output or "no output"))
            if code:
                raise Failure("{} failed (exit {})".format(what, code), output or "no output")
    except BaseException as err:
        if isinstance(err, Failure):
            reason, detail = err.args
        else:
            reason, detail = "activation failed", "{}: {}".format(type(err).__name__, err)
        try:
            restore()
        except Exception as restore_err:
            raise Failure("{} for {}, and restoring the old config failed too ({}): {} may hold "
                          "the untested config, which the next run takes as up to date - fix it "
                          "by hand: {}".format(reason, live, restore_err, live, detail)) from err
        if not isinstance(err, Exception):
            raise       # KeyboardInterrupt & co. stay what they are, after the restore
        raise Failure("{} for {}, old config restored: {}".format(reason, live, detail)) from err
    fixed = "; it fixes a test failure that was there before (exit {}): {}".format(
        pre_code, pre_output or "no output") if pre_code else ""
    return True, "activated {}{}{}".format(live, " and linked " + link if created_link else "", fixed)


def stateful(changed, comment):
    return json.dumps({"changed": bool(changed), "comment": comment})


def main(argv=None):
    parser = argparse.ArgumentParser(prog="appsvc-activate", description=__doc__.split("\n")[1])
    parser.add_argument("--staged", required=True)
    parser.add_argument("--live", required=True)
    parser.add_argument("--link")
    parser.add_argument("--test", required=True)
    parser.add_argument("--reload", required=True, dest="reload_cmd")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        changed, comment = activate(args.staged, args.live, args.link, args.test, args.reload_cmd, args.dry_run)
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
