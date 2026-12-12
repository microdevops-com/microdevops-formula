#!{{ grains['pythonexecutable'] }}
# Rendered by Salt as a Jinja template (blocks/script.py): no Jinja syntax
# beyond the shebang - see tests/test_scripts.py.
"""appsvc-venv: keep one Python venv matching a declared requirement set.

    python3 appsvc_venv.py ensure --dir DIR --python PY --stamp FILE
                                  --requirement PATH [--requirement PATH ...]
                                  [--pip-args="ARGS"] [--upgrade-pip]
                                  [--no-recreate-on-change] [--dry-run]

The venv is current when DIR/bin/python reports the same version as PY, runs
on the same base interpreter (resolved path: two builds of one release are
told apart; asked live, not stamped) and the stamp FILE holds the digest of the inputs: `PY -V`, the pip args, the
upgrade-pip flag and the sha256 of every requirements file in order, then of
the local files they include with -r/-c (recursively). Anything
else rebuilds it: the stamp is removed first, written last, so a failed build
is retried on the next run. recreate_on_change (default) rebuilds with
`venv --clear`, so packages dropped from the requirements don't linger;
--no-recreate-on-change reuses a venv whose interpreter still matches and lets
pip update it in place.

The digest follows the per-file format from the earlier shell guard
(`{ PY -V; printf '%s\\n' ARGS FLAG; sha256sum -- FILES; } | sha256sum`), so
matching per-file stamps can be reused.

Stdout is Salt stateful output, one JSON object and nothing else:
    {"changed": true|false, "comment": "..."}
Step logs and pip's output go to stderr. Exit codes: 0 ok, 1 error.
Standard library only.
"""

import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys


class Failure(Exception):
    pass


def log(message):
    print(message, file=sys.stderr, flush=True)


def run(cmd, check=True):
    log("+ " + " ".join(shlex.quote(c) for c in cmd))
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if result.stdout:
        sys.stderr.write(result.stdout)
    if check and result.returncode:
        tail = result.stdout.strip().splitlines()[-1:] if result.stdout else []
        raise Failure("{} exited {}{}".format(cmd[0] if len(cmd) == 1 else " ".join(cmd[:3]),
                                             result.returncode, ": " + tail[0] if tail else ""))
    return result


def version(python):
    """`python -V` output (stdout and stderr, as the shell's 2>&1), or None
    when it can't run."""
    try:
        result = subprocess.run([python, "-V"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except OSError:
        return None
    return result.stdout if result.returncode == 0 else None


# The interpreter a python really runs: for a venv's, the base it was created
# from (sys._base_executable; on 3.9/3.10 the venv binary is a symlink to the
# base, so realpath of sys.executable lands there too).
BASE_CODE = "import os, sys; print(os.path.realpath(getattr(sys, '_base_executable', None) or sys.executable))"


def base_interpreter(python):
    """Resolved path of the base interpreter behind `python`, or None when it
    can't run. Two builds of one release print the same `-V`, not this."""
    try:
        result = subprocess.run([python, "-c", BASE_CODE], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return result.stdout.decode().strip() or None


def _sha256sum_line(path):
    """One line of GNU `sha256sum -- path`, escaping included. Only backslash
    and newline are escaped; GNU also escapes a carriage return, so a
    requirements path containing CR would differ and rebuild the venv once."""
    with open(path, "rb") as handle:
        digest = hashlib.sha256(handle.read()).hexdigest()
    if "\\" in path or "\n" in path:
        return "\\{}  {}\n".format(digest, path.replace("\\", "\\\\").replace("\n", "\\n"))
    return "{}  {}\n".format(digest, path)


INCLUDE_OPTIONS = ("-r", "--requirement", "-c", "--constraint")


def _logical_lines(text):
    """pip's view of a requirements file: `\\`-continued lines joined,
    comments (`#` at the start or after whitespace) dropped."""
    lines, pending = [], ""
    for line in text.splitlines():
        if line.endswith("\\"):
            pending += line[:-1]
            continue
        lines.append(pending + line)
        pending = ""
    if pending:
        lines.append(pending)
    result = []
    for line in lines:
        cut = len(line)
        for index, char in enumerate(line):
            if char == "#" and (index == 0 or line[index - 1].isspace()):
                cut = index
                break
        result.append(line[:cut].strip())
    return result


def _included(path):
    """Paths of the local files `path` pulls in with -r/-c (and the long
    forms), relative to its directory as pip resolves them. URLs are skipped:
    their content is no more tracked than an unpinned package's. An include
    with an environment variable can't be followed, so it fails rather than
    leave the digest silently blind to it."""
    with open(path) as handle:
        text = handle.read()
    found = []
    for line in _logical_lines(text):
        target = None
        for option in INCLUDE_OPTIONS:
            if line == option or line.startswith(option + " ") or line.startswith(option + "\t"):
                target = line[len(option):].strip()
            elif option.startswith("--") and line.startswith(option + "="):
                target = line[len(option) + 1:].strip()
            elif not option.startswith("--") and line.startswith(option) and len(line) > 2:
                target = line[2:].strip()
            if target is not None:
                break
        if not target:
            continue
        if "://" in target:
            continue
        if "$" in target:
            raise Failure("{}: include {!r} uses an environment variable; list the file "
                          "in requirements_files instead".format(path, target))
        found.append(os.path.normpath(os.path.join(os.path.dirname(path), target)))
    return found


def requirement_files(requirements):
    """The listed files in order, then every local file they include
    (-r/-c, recursively, each once). Raises FileNotFoundError naming a
    missing one."""
    ordered, seen = [], set()
    queue = list(requirements)
    while queue:
        path = queue.pop(0)
        if path in seen:
            continue
        seen.add(path)
        ordered.append(path)
        queue += _included(path)
    return ordered


def digest(python_version, pip_args, upgrade_pip, requirements):
    """Hex digest of the install inputs, included requirements and
    constraints files too. Raises FileNotFoundError naming a missing
    requirements file."""
    data = bytearray(python_version)
    data += "{}\n{}\n".format(pip_args, int(bool(upgrade_pip))).encode()
    for path in requirement_files(requirements):
        data += _sha256sum_line(path).encode()
    return hashlib.sha256(bytes(data)).hexdigest()


def read_stamp(path):
    try:
        with open(path) as handle:
            return handle.read().strip()
    except OSError:
        return None


def ensure(args):
    try:
        pip_args = shlex.split(args.pip_args)
    except ValueError as err:
        raise Failure("invalid venv.pip_args: {}".format(err)) from err

    venv_python = os.path.join(args.dir, "bin", "python")
    pip = os.path.join(args.dir, "bin", "pip")

    wanted = version(args.python)
    if wanted is None:
        if args.dry_run:
            return True, "would build or rebuild once interpreter {} is runnable".format(args.python)
        raise Failure("interpreter {} not runnable".format(args.python))
    have = version(venv_python) if os.access(venv_python, os.X_OK) else None
    # Same release is not enough: switching venv.python between two builds of
    # it must rebuild too. Asked live from the venv, so no stamp migration.
    wanted_base = base_interpreter(args.python)
    have_base = base_interpreter(venv_python) if have is not None else None
    interpreter_ok = have == wanted and have_base == wanted_base

    try:
        current = digest(wanted, args.pip_args, args.upgrade_pip, args.requirement)
        missing = None
    except FileNotFoundError as exc:
        current, missing = None, exc.filename
    stamp = read_stamp(args.stamp)

    if missing is None and interpreter_ok and stamp == current:
        return False, "up to date"

    if have is None:
        reason = "new venv"
    elif have != wanted:
        reason = "interpreter {} -> {}".format(have.decode().strip(), wanted.decode().strip())
    elif not interpreter_ok:
        reason = "interpreter {} -> {}".format(have_base, wanted_base)
    elif missing is not None:
        reason = "requirements file {} not present".format(missing)
    elif stamp is None:
        reason = "no stamp (previous build incomplete)"
    else:
        reason = "requirements or pip options changed"

    if args.dry_run:
        # A requirements file shipped in an archive appears only once the
        # (also dry-run) fetch has really run, so a missing one is reported.
        return True, "would rebuild: " + reason
    if missing is not None:
        raise Failure("requirements file {} does not exist".format(missing))

    args.started = True  # from here on a failure has changed the venv
    if os.path.exists(args.stamp):
        os.remove(args.stamp)
    if args.recreate_on_change or not interpreter_ok:
        run([args.python, "-m", "venv", "--clear", args.dir])
    if args.upgrade_pip:
        run([pip, "install", "--require-virtualenv", "-U", "pip"])
    install = [pip, "install", "--require-virtualenv"] + pip_args
    for path in args.requirement:
        install += ["-r", path]
    run(install)
    with open(args.stamp, "w") as handle:
        handle.write(current + "\n")
    return True, "rebuilt: " + reason


def stateful(changed, comment):
    return json.dumps({"changed": bool(changed), "comment": comment})


def main(argv=None):
    parser = argparse.ArgumentParser(prog="appsvc_venv.py", description=" ".join(__doc__.split("\n\n")[0].split()))
    parser.add_argument("command", choices=("ensure",))
    parser.add_argument("--dir", required=True)
    parser.add_argument("--python", required=True)
    parser.add_argument("--stamp", required=True)
    parser.add_argument("--requirement", action="append", required=True)
    parser.add_argument("--pip-args", default="")
    parser.add_argument("--upgrade-pip", action="store_true")
    parser.add_argument("--no-recreate-on-change", dest="recreate_on_change", action="store_false")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    args.started = False

    for what, path in [("--dir", args.dir), ("--stamp", args.stamp)] + [
            ("--requirement", p) for p in args.requirement]:
        if not os.path.isabs(path):
            print(stateful(False, "failed: {} must be absolute, got {!r}".format(what, path)))
            return 1
    try:
        changed, comment = ensure(args)
    except (Failure, OSError) as err:
        print(str(err), file=sys.stderr)
        print(stateful(args.started, "failed: {}".format(err)))
        return 1
    print(stateful(changed, comment))
    return 0


if __name__ == "__main__":
    sys.exit(main())
