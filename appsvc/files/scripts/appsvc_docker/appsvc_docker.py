#!{{ grains['pythonexecutable'] }}
# Rendered by Salt as a Jinja template (blocks/script.py): no Jinja syntax
# beyond the shebang - see tests/test_scripts.py.
"""appsvc-docker: registry credentials, image pulls and pending container
replacements for the appsvc `docker` block.

Run by the appsvc formula straight from salt:// (blocks/docker.py, Salt
`cmd.script` in `stateful` mode); nothing is installed on the host. Salt only
orders the calls; all logic is here.

    appsvc-docker pull    --config DIR [--dry-run]       (JSON on stdin)
    appsvc-docker mark    --container NAME [--dry-run]
    appsvc-docker replace --container NAME [--timeout SECONDS] [--dry-run]
    appsvc-docker restore --container NAME [--dry-run]
    appsvc-docker clear   --container NAME [--dry-run]
    appsvc-docker delete  --container NAME [--timeout SECONDS] [--dry-run]

Stdout is Salt stateful output, one JSON object and nothing else:
    {"changed": true|false, "comment": "..."}
Step logs go to stderr. Exit codes: 0 ok, 1 error.

`pull` takes on stdin
    {"registry_login": {"registry": "...", "username": "...", "password": "..."} | null,
     "images": [{"image": "...", "pull": "missing" | "always"}]}
It writes DIR/config.json itself (only `auths`, file 0600, directory 0700,
atomically; rewritten only when the content differs), so no password is on
argv or in a child process and no `docker login` runs: `docker login` would
hand the token to an installed credential helper, which keys it by registry
host only. A `credsStore` / `credHelpers` in that file fails the call. Then
each image: `missing` is pulled when absent, `always` is pulled and counts as a
change only when the image ID behind the tag moved. Under --dry-run `missing`
is exact and `always` says it is checked on a real run only.

`mark` records that a container must be recreated (a marker file under
APPSVC_DOCKER_STATE_DIR, default /var/lib/appsvc/docker: it must survive a
reboot, or a replacement cut off by one is forgotten). While the marker
exists, `replace` stops the container and renames it NAME.appsvc-old (the
old container is kept, not removed), and leaves the marker. Salt then
creates NAME afresh. `clear`, after that succeeded, removes NAME.appsvc-old
and the marker. `restore`, run only when Salt failed to create or start NAME
(a missing network, a port conflict, a bad option), removes the failed NAME,
renames NAME.appsvc-old back and starts it; the marker stays, so the next
apply retries. `delete` removes a container once.
Standard library only.
"""

import argparse
import base64
import json
import os
import re
import stat
import subprocess
import sys
import tempfile

NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
PULL_MODES = ("missing", "always")
LOGIN_FIELDS = ("registry", "username", "password")
HELPER_KEYS = ("credsStore", "credHelpers")
OLD = ".appsvc-old"     # suffix of a container kept during its replacement


class Failure(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


def state_dir():
    return os.environ.get("APPSVC_DOCKER_STATE_DIR", "/var/lib/appsvc/docker")


def log(message):
    print(message, file=sys.stderr, flush=True)


def short(image_id):
    """sha256:<12 hex> of an image ID, or 'none'."""
    if not image_id:
        return "none"
    prefix, _, digest = image_id.partition(":")
    return "{}:{}".format(prefix, digest[:12]) if digest else image_id[:19]


class Docker:
    def __init__(self, dry_run):
        self.dry_run = dry_run
        self.changed = False
        self.comments = []

    def did(self, comment, changed=True):
        self.comments.append(comment)
        self.changed = self.changed or changed

    def docker(self, *args, expect=(0,)):
        cmd = ["docker"] + list(args)
        log("+ " + " ".join(cmd))
        try:
            result = subprocess.run(cmd, capture_output=True, text=True)
        except FileNotFoundError:
            raise Failure("docker is not installed (appsvc does not install it)")
        if result.returncode not in expect:
            raise Failure("{} exited {}: {}".format(" ".join(cmd), result.returncode, result.stderr.strip()))
        return result

    # -- images --------------------------------------------------------------
    def image_id(self, image):
        """The ID behind `image` locally, or None when it is not there."""
        try:
            result = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True)
        except FileNotFoundError:
            raise Failure("docker is not installed (appsvc does not install it)")
        if result.returncode != 0:
            if "No such image" in result.stderr or "No such object" in result.stderr:
                return None
            raise Failure("docker image inspect {} failed (exit {}): {}".format(
                image, result.returncode, result.stderr.strip() or "no output"))
        try:
            return json.loads(result.stdout)[0]["Id"]
        except (ValueError, LookupError, TypeError):
            raise Failure("cannot parse `docker image inspect {}` output".format(image))

    def pull_image(self, config_dir, image):
        self.docker("--config", config_dir, "pull", image)

    # -- credentials ---------------------------------------------------------
    def credentials(self, config_dir, login):
        path = os.path.join(config_dir, "config.json")
        if login:
            token = base64.b64encode("{}:{}".format(login["username"], login["password"]).encode()).decode()
            wanted = dict(auths={login["registry"]: dict(auth=token)})
        else:
            wanted = dict(auths={})
        existing = None
        if os.path.exists(path):
            try:
                with open(path) as handle:
                    existing = json.load(handle)
            except ValueError:
                raise Failure("{} is not valid JSON".format(path))
            if not isinstance(existing, dict):
                raise Failure("{} is not a JSON object".format(path))
            found = [key for key in HELPER_KEYS if key in existing]
            if found:
                raise Failure("{} has {}: appsvc keeps registry credentials in the file itself "
                              "(a credential helper shares one slot per registry host); remove it"
                              .format(path, ", ".join(found)))
        what = "for " + login["registry"] if login else "(none: anonymous pulls)"
        if existing == wanted:
            # Equal contents do not prove the modes: the file holds secrets.
            loose = [item for item, want in ((config_dir, 0o700), (path, 0o600))
                     if stat.S_IMODE(os.stat(item).st_mode) != want]
            if not loose:
                self.did("credentials {} unchanged".format(what), changed=False)
            elif self.dry_run:
                self.did("would fix mode of {}".format(", ".join(loose)))
            else:
                for item in loose:
                    os.chmod(item, 0o700 if item == config_dir else 0o600)
                self.did("fixed mode of {}".format(", ".join(loose)))
            return
        if self.dry_run:
            self.did("would update credentials {}".format(what))
            return
        os.makedirs(config_dir, mode=0o700, exist_ok=True)
        os.chmod(config_dir, 0o700)
        # A unique temp file in the same directory: concurrent runs sharing it
        # can't truncate or rename each other's, and os.replace stays atomic.
        fd, tmp = tempfile.mkstemp(dir=config_dir, prefix=".config.json.")
        try:
            with os.fdopen(fd, "w") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(json.dumps(wanted, indent=2, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            raise
        self.did("credentials updated {}".format(what))

    def pull(self, config_dir, login, images):
        self.credentials(config_dir, login)
        for item in images:
            image, mode = item["image"], item["pull"]
            before = self.image_id(image)
            if mode == "missing":
                if before:
                    self.did("{} present".format(image), changed=False)
                elif self.dry_run:
                    self.did("would pull {}".format(image))
                else:
                    self.pull_image(config_dir, image)
                    self.did("pulled {} ({})".format(image, short(self.image_id(image))))
            elif self.dry_run:
                self.did("{}: checked on a real run only".format(image), changed=False)
            else:
                self.pull_image(config_dir, image)
                after = self.image_id(image)
                if after != before:
                    self.did("{}: new image {} (was {})".format(image, short(after), short(before)))
                else:
                    self.did("{}: unchanged {}".format(image, short(after)), changed=False)

    # -- pending replacement --------------------------------------------------
    def marker(self, name):
        return os.path.join(state_dir(), name + ".replace")

    def exists(self, name):
        """True/False only when docker answered; any other failure (daemon
        down, permission) raises, so no caller mistakes it for absence and
        drops a marker or a kept container."""
        try:
            result = subprocess.run(["docker", "container", "inspect", name], capture_output=True, text=True)
        except FileNotFoundError:
            raise Failure("docker is not installed (appsvc does not install it)")
        if result.returncode == 0:
            return True
        if "No such container" in result.stderr:
            return False
        raise Failure("docker container inspect {} failed (exit {}): {}".format(
            name, result.returncode, result.stderr.strip() or "no output"))

    def stop(self, name, timeout):
        # No --timeout: `docker stop` waits for the container's own StopTimeout.
        self.docker("stop", *(["-t", str(timeout)] if timeout is not None else []), name)

    def remove(self, name, timeout):
        self.stop(name, timeout)
        self.docker("rm", name)

    def mark(self, name):
        marker = self.marker(name)
        if os.path.exists(marker):
            self.did("replacement already pending", changed=False)
        elif self.dry_run:
            self.did("would mark replacement pending")
        else:
            os.makedirs(os.path.dirname(marker), mode=0o755, exist_ok=True)
            with open(marker, "a"):
                pass
            os.chmod(marker, 0o644)
            self.did("replacement pending")

    def replace(self, name, timeout):
        old = name + OLD
        if not os.path.exists(self.marker(name)):
            self.did("no replacement pending", changed=False)
            return
        current, kept = self.exists(name), self.exists(old)
        if current and kept:
            raise Failure("{} and {} both exist: an earlier replacement did not finish; remove the one "
                          "that should not run".format(name, old))
        if kept:
            self.did("{} kept from an earlier run; {} is created afresh".format(old, name), changed=False)
        elif not current:
            self.did("no container {} to replace".format(name), changed=False)
        elif self.dry_run:
            self.did("would replace {}".format(name))
        else:
            self.stop(name, timeout)
            try:
                self.docker("rename", name, old)
            except Failure as err:
                self.docker("start", name)
                raise Failure("{}; {} started again".format(err, name))
            self.did("stopped {} and kept it as {} until its replacement runs".format(name, old))

    def restore(self, name):
        old = name + OLD
        if not self.exists(old):
            self.did("no {} to restore".format(old), changed=False)
        elif self.dry_run:
            self.did("would restore {} from {}".format(name, old))
        else:
            if self.exists(name):
                self.docker("rm", "-f", name)
            self.docker("rename", old, name)
            self.docker("start", name)
            self.did("restored the old {} (its replacement failed); the replacement stays pending".format(name))

    def clear(self, name):
        old = name + OLD
        marker = self.marker(name)
        if self.exists(old):
            if self.dry_run:
                self.did("would remove {}".format(old))
            else:
                self.docker("rm", old)
                self.did("removed {}".format(old))
        if not os.path.exists(marker):
            self.did("no replacement pending", changed=False)
        elif self.dry_run:
            self.did("would clear the pending replacement")
        else:
            os.remove(marker)
            self.did("replacement cleared")

    def delete(self, name, timeout):
        marker = self.marker(name)
        old = name + OLD
        if self.exists(old):
            if self.dry_run:
                self.did("would remove {}".format(old))
            else:
                self.docker("rm", "-f", old)
                self.did("removed {}".format(old))
        if self.exists(name):
            if self.dry_run:
                self.did("would remove {}".format(name))
            else:
                self.remove(name, timeout)
                self.did("stopped and removed {}".format(name))
        else:
            self.did("no container {}".format(name), changed=False)
        if os.path.exists(marker):
            if self.dry_run:
                self.did("would clear the pending replacement")
            else:
                os.remove(marker)
                self.did("replacement cleared")


def stateful(changed, comment):
    return json.dumps({"changed": bool(changed), "comment": comment})


def read_request():
    """The `pull` request on stdin, validated: (login | None, images)."""
    try:
        request = json.load(sys.stdin)
    except ValueError:
        raise Failure("stdin is not valid JSON")
    if not isinstance(request, dict) or set(request) - {"registry_login", "images"}:
        raise Failure("stdin must be an object with registry_login and images")
    login = request.get("registry_login")
    if login is not None:
        if not isinstance(login, dict) or set(login) != set(LOGIN_FIELDS) or \
                not all(isinstance(login[f], str) and login[f] for f in LOGIN_FIELDS):
            raise Failure("registry_login needs non-empty strings: {}".format(", ".join(LOGIN_FIELDS)))
    images = request.get("images")
    if not isinstance(images, list):
        raise Failure("images must be a list")
    for item in images:
        if not isinstance(item, dict) or not isinstance(item.get("image"), str) or not item["image"] \
                or item.get("pull") not in PULL_MODES:
            raise Failure("each image needs `image` and `pull` ({})".format(" or ".join(PULL_MODES)))
    return login, images


def main(argv=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dry-run", action="store_true")
    parser = argparse.ArgumentParser(prog="appsvc-docker", description=" ".join(__doc__.split("\n\n")[0].split()))
    commands = parser.add_subparsers(dest="command", required=True)
    pull = commands.add_parser("pull", parents=[common])
    pull.add_argument("--config", required=True)
    for command in ("mark", "replace", "restore", "clear", "delete"):
        sub = commands.add_parser(command, parents=[common])
        sub.add_argument("--container", required=True)
        if command in ("replace", "delete"):
            sub.add_argument("--timeout", type=int, default=None)
    args = parser.parse_args(argv)

    def fail(message, code=1, changed=False, done=()):
        print(message, file=sys.stderr)
        print(stateful(changed, "; ".join(list(done) + ["failed: " + message])))
        return code

    if args.command != "pull" and not NAME_RE.fullmatch(args.container):
        return fail("invalid container name {!r}".format(args.container))
    if (getattr(args, "timeout", None) or 0) < 0:
        return fail("--timeout must be >= 0 seconds, got {}".format(args.timeout))
    docker = Docker(args.dry_run)
    try:
        if args.command == "pull":
            login, images = read_request()
            docker.pull(args.config, login, images)
        elif args.command == "mark":
            docker.mark(args.container)
        elif args.command == "replace":
            docker.replace(args.container, args.timeout)
        elif args.command == "restore":
            docker.restore(args.container)
        elif args.command == "clear":
            docker.clear(args.container)
        else:
            docker.delete(args.container, args.timeout)
    except Failure as err:
        return fail(str(err), err.code, docker.changed, docker.comments)
    except OSError as err:
        return fail(str(err), 1, docker.changed, docker.comments)
    print(stateful(docker.changed, "; ".join(docker.comments)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
