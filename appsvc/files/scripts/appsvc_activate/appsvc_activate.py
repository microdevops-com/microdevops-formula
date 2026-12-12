#!{{ grains['pythonexecutable'] }}
# Rendered by Salt as a Jinja template (blocks/script.py): no Jinja syntax
# beyond the shebang - see tests/test_scripts.py.
"""appsvc-activate: put one staged config file live, test it, roll back on failure.

Run by the appsvc formula straight from salt:// (blocks/nginx_vhost.py,
blocks/php_fpm.py, via blocks/script.py: Salt `cmd.script` in `stateful`
mode); nothing is installed on the host. ADR 0025.

    appsvc-activate --staged S --live L [--link E] --test CMD --reload CMD [--dry-run]

Up to date (live bytes == staged bytes, --link, if given, is a symlink to L,
and the state record says this helper finished activating those bytes with
this --reload): `changed: false`, no test, no reload. The record
(/var/lib/appsvc/activate/<hash of L>.json, APPSVC_ACTIVATE_STATE_DIR in
tests) is written "pending" before the first write and "done" (sha256,
reload) after the reload. A pending record (the run was killed or the host
restarted mid-way) or a changed --reload (php pools' `reload: false` ->
true) makes live == staged run the test and reload again. No record at all
(the first run of this version) is recorded as done without reloading.
Otherwise --test runs once on the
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
config; its record stays pending, so the next run tests it again.
Command output is decoded as UTF-8 with replacement: any bytes are fine.
nginx's `[warn]` lines are dropped from it (a host's deprecation warnings
would otherwise fill the trimmed output and hide the error), except
"conflicting server name": nginx then serves only one of the two server
blocks, so a passing test's comment names them.

Stdout is Salt stateful output, one JSON object and nothing else:
    {"changed": true|false, "comment": "..."}
Step logs go to stderr. Exit codes: 0 ok, 1 error.
Standard library only.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile

TRIM = 2000
WARN = " [warn] "     # nginx: "2026/12/07 13:20:55 [warn] 185762#185762: ..."
CONFLICT = "conflicting server name"   # kept: nginx ignores one of the two blocks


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


def state_dir():
    return os.environ.get("APPSVC_ACTIVATE_STATE_DIR", "/var/lib/appsvc/activate")


def state_path(live):
    return os.path.join(state_dir(), hashlib.sha256(live.encode()).hexdigest()[:32] + ".json")


def read_state(live):
    """What the last run recorded for `live`: {"pending": true} from the
    first write until success, then {"live", "sha256", "reload"}. None when
    nothing was recorded yet; an unreadable record counts as pending."""
    data = read(state_path(live))
    if data is None:
        return None
    try:
        state = json.loads(data)
    except ValueError:
        return {"pending": True}
    return state if isinstance(state, dict) else {"pending": True}


def write_state(live, state):
    """Atomic and persistent (it must survive a host restart)."""
    path = state_path(live)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".state.")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(dict(state, live=live), handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass
        raise


def done_state(data, reload_cmd):
    return {"sha256": hashlib.sha256(data).hexdigest(), "reload": reload_cmd}


def unsettled(state, new, reload_cmd):
    """Why live == staged is not enough to call `live` up to date, or None."""
    if state.get("pending"):
        return "an earlier activation did not finish"
    if state.get("reload") != reload_cmd:
        return "the reload command changed since the last activation"
    if state.get("sha256") != hashlib.sha256(new).hexdigest():
        return "it was not activated by this helper"
    return None


def run(command):
    log("+ " + command)
    result = subprocess.run(["/bin/sh", "-c", command], capture_output=True)
    output = (result.stdout + result.stderr).decode("utf-8", errors="replace")
    output = "\n".join(line for line in output.splitlines()
                       if WARN not in line or CONFLICT in line).strip()
    if len(output) > TRIM:
        output = "..." + output[-TRIM:]
    return result.returncode, output


def activate(staged, live, link, test, reload_cmd, dry_run):
    """Returns (changed, comment); raises Failure."""
    new = read(staged)
    old = read(live)
    if link and os.path.lexists(link) and not link_ok(link, live):
        raise Failure("{} exists and is not a symlink to {}; nothing touched".format(link, live))
    state = read_state(live)
    settled = new is not None and old == new and (not link or link_ok(link, live))
    # Live bytes equal to the staged ones are up to date only when this helper
    # finished activating them with this reload command. With
    # no record yet (the first run of this helper version), they are taken as
    # they are: an upgrade must not reload every site and pool.
    why = unsettled(state, new, reload_cmd) if settled and state is not None else None
    if dry_run:
        if settled and why is None:
            return False, "{} is up to date".format(live)
        if why:
            return True, "would test and reload {}: {}".format(live, why)
        return True, "would activate {}{}".format(live, " (staged file not rendered yet)" if new is None else "")
    if new is None:
        raise Failure("staged file {} is missing".format(staged))
    link_present = bool(link) and link_ok(link, live)
    if settled and why is None:
        if state is None:
            write_state(live, done_state(new, reload_cmd))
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

    def restore_state():
        if state is None:
            try:
                os.remove(state_path(live))
            except FileNotFoundError:
                pass
        else:
            write_state(live, state)

    # Recorded before the first write: a run killed between the write and the
    # reload (or a host restart there) leaves it pending, so the next run
    # tests and reloads instead of finding live == staged.
    write_state(live, {"pending": True})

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
            if what == "test":
                conflicts = [line.strip() for line in output.splitlines() if CONFLICT in line]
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
        mutated = old != new or created_link
        if mutated:
            try:
                restore()
            except Exception as restore_err:
                raise Failure("{} for {}, and restoring the old config failed too ({}): {} may hold "
                              "the untested config, which the next run tests again - check it "
                              "by hand: {}".format(reason, live, restore_err, live, detail)) from err
            try:
                restore_state()
            except Exception:
                pass    # live is already restored; leaving pending only causes one extra retest
        if not isinstance(err, Exception):
            raise       # KeyboardInterrupt & co. stay what they are, after the restore
        if mutated:
            raise Failure("{} for {}, old config restored: {}".format(reason, live, detail)) from err
        raise Failure("{} for {} (live config remains unsettled): {}".format(reason, live, detail)) from err
    # Outside the try: a failure to record must not restore a config that is
    # live and reloaded. The pending record then makes the next run retest.
    write_state(live, done_state(new, reload_cmd))
    fixed = "; it fixes a test failure that was there before (exit {}): {}".format(
        pre_code, pre_output or "no output") if pre_code else ""
    if conflicts:
        fixed += "; WARNING, the test reports: " + " | ".join(conflicts)
    if why:
        return True, "tested and reloaded {} ({}){}".format(live, why, fixed)
    return True, "activated {}{}{}".format(live, " and linked " + link if created_link else "", fixed)


def stateful(changed, comment):
    return json.dumps({"changed": bool(changed), "comment": comment})


def main(argv=None):
    parser = argparse.ArgumentParser(prog="appsvc-activate", description=" ".join(__doc__.split("\n\n")[0].split()))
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
