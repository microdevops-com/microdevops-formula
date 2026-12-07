# vim: set ft=python:

import hashlib
import shlex

from salt://appsvc/blocks/script.py import activate_staged, run_script, staged_path
from salt://appsvc/lib/web.py import acme_cert_base, vhost_log_dirs

# SHA-512-crypt ($6$), pure Python (ADR 0024). nginx hands any hash it does not
# implement itself to the system crypt(), which knows $6$.
_B64 = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_PERM = ((0, 21, 42), (22, 43, 1), (44, 2, 23), (3, 24, 45), (25, 46, 4), (47, 5, 26),
         (6, 27, 48), (28, 49, 7), (50, 8, 29), (9, 30, 51), (31, 52, 10), (53, 11, 32),
         (12, 33, 54), (34, 55, 13), (56, 14, 35), (15, 36, 57), (37, 58, 16), (59, 17, 38),
         (18, 39, 60), (40, 61, 19), (62, 20, 41))


def _b64(value, n):
    out = ""
    for _ in range(n):
        out += _B64[value & 0x3f]
        value >>= 6
    return out


def sha512_crypt(password, salt, rounds=5000):
    """crypt(3) SHA-512 ($6$), per Drepper's spec. salt: up to 16 chars of _B64."""
    p, s = password.encode(), salt[:16].encode()
    b = hashlib.sha512(p + s + p).digest()
    a = hashlib.sha512(p + s)
    a.update((b * (len(p) // 64 + 1))[:len(p)])
    i = len(p)
    while i:
        a.update(b if i & 1 else p)
        i >>= 1
    a = a.digest()
    dp = hashlib.sha512(p * len(p)).digest()
    pb = (dp * (len(p) // 64 + 1))[:len(p)]
    ds = hashlib.sha512(s * (16 + a[0])).digest()
    sb = (ds * (len(s) // 64 + 1))[:len(s)]
    for r in range(rounds):
        c = hashlib.sha512()
        c.update(pb if r & 1 else a)
        if r % 3:
            c.update(sb)
        if r % 7:
            c.update(pb)
        c.update(a if r & 1 else pb)
        a = c.digest()
    out = "".join(_b64((a[x] << 16) | (a[y] << 8) | a[z], 4) for x, y, z in _PERM)
    out += _b64(a[63], 2)
    prefix = "$6$" if rounds == 5000 else "$6$rounds={}$".format(rounds)
    return prefix + salt[:16] + "$" + out


def htpasswd_salt(htpasswd_file, username):
    """Deterministic per (file, user) salt: same input, same hash, so the file
    only changes when a password or the user list changes. Never derive it from
    the password: the salt is stored in clear text."""
    digest = hashlib.sha256("{}:{}".format(htpasswd_file, username).encode()).digest()
    return "".join(_B64[b & 0x3f] for b in digest[:16])


def htpasswd_contents(htpasswd_file, auth_basic):
    """Full file contents for one vhost: one `user:$6$...` line per entry,
    in pillar order."""
    return "".join("{}:{}\n".format(a["username"],
                                    sha512_crypt(a["password"], htpasswd_salt(htpasswd_file, a["username"])))
                   for a in auth_basic)


NGINX_RESERVED_CONTEXT = ("vhost_name", "domain", "names", "ssl_cert", "ssl_key",
                          "access_log", "error_log", "htpasswd_file", "php_fpm_sockets")


# The account's acme.sh wrapper, written by the acme formula (ADR 0028).
ACME_LOCAL = "/opt/acme/{}/home/acme_local.sh"
NGINX_RELOAD = "nginx -s reload"

# What files/nginx/vhost.jinja reads, and all it gets: the state's kwargs show
# up in state.show_sls and job returns, so the vhost mapping (auth_basic holds
# plaintext passwords) must not be passed whole.
BUILTIN_TEMPLATE_FIELDS = ("name", "upstream", "tls", "domain", "ssl_cert", "ssl_key",
                           "htpasswd_file", "access_log", "error_log")


def nginx_template_context(vhost, php_sockets=None):
    """The jinja `context` for a vhost's custom template: vhost_name, domain,
    names, ssl_cert, ssl_key (empty strings without TLS), access_log, error_log,
    htpasswd_file ("" without auth_basic), php_fpm_sockets ({pool_key: socket}),
    with `vars` merged on top. A `vars` key shadowing a reserved name raises."""
    clash = sorted(k for k in vhost["vars"] if k in NGINX_RESERVED_CONTEXT)
    if clash:
        raise ValueError("nginx.vhosts:{}: `vars` key(s) {} collide with reserved template "
                         "variables ({})".format(vhost["key"], ", ".join(clash),
                                                 ", ".join(NGINX_RESERVED_CONTEXT)))
    context = {
        "vhost_name": vhost["name"],
        "domain": vhost["domain"],
        "names": vhost["names"],
        "ssl_cert": vhost["ssl_cert"] or "",
        "ssl_key": vhost["ssl_key"] or "",
        "access_log": vhost["access_log"],
        "error_log": vhost["error_log"],
        "htpasswd_file": vhost["htpasswd_file"] or "",
        "php_fpm_sockets": dict(php_sockets or {}),
    }
    context.update(vhost["vars"])
    return context


# nginx vhosts, one server group per `nginx.vhosts.<key>`: a built-in
# reverse-proxy template (`upstream`) or a custom jinja `template`, optional TLS
# via ACME DNS issuance or operator-supplied certs, optional HTTP basic auth.
# Driven by `settings["nginx"]`:
#
#   nginx:
#     manage: true
#     vhosts:
#       app:
#         # name: "<instance>_<key>"   default; file, upstream, ACME, log name
#         names: [app.example.com]
#         acme_account: example_com    # OR ssl_cert + ssl_key, OR neither
#         upstream: "127.0.0.1:9000"   # OR template: salt://... (+ vars: {...})
#         auth_basic:
#           - {username: admin, password: "..."}


def nginx_vhost(plan, prefix, vhosts, php_sockets, log_refs=None):
    """Render vhosts to the staging dir, then activate each one: live file,
    sites-enabled link, `nginx -t`, reload, rollback on failure (ADR 0025).
    `log_refs`: {dir: ref} from blocks/dirs.py:log_dirs; a vhost requires the
    directories of its own logs."""
    if not vhosts:
        return
    sid = "_".join(prefix + ["nginx"])
    auth_dir = sid + "_htpasswd_dir"
    if any(v["auth_basic"] for v in vhosts):
        plan.add("file.directory", auth_dir, name="/etc/nginx/htpasswd")

    for vhost in vhosts:
        vid = "{}_{}".format(sid, vhost["key"])
        vhost_path = "/etc/nginx/sites-available/{}.conf".format(vhost["name"])
        enabled_path = "/etc/nginx/sites-enabled/{}.conf".format(vhost["name"])

        vhost_requires = [log_refs[d] for d in vhost_log_dirs(vhost)] if log_refs is not None else []
        if vhost["auth_basic"]:
            # The file holds exactly the listed users. nginx reads it on every
            # request, so no reload: not in `changed`.
            plan.add("file.managed", vid + "_htpasswd",
                     name=vhost["htpasswd_file"],
                     contents=htpasswd_contents(vhost["htpasswd_file"], vhost["auth_basic"]),
                     user="root", group="www-data", mode="0640",
                     show_changes=False,
                     require=[("file", auth_dir)])
            vhost_requires.append(("file", vid + "_htpasswd"))
        else:
            # auth_basic dropped: remove the file this block would have made.
            # Standalone: a failed removal must not block the site.
            plan.add("file.absent", vid + "_htpasswd",
                     name="/etc/nginx/htpasswd/{}".format(vhost["name"]))

        if vhost["acme_account"]:
            # appsvc-acme issues through the account's acme_local.sh, installs
            # to our paths and stores the reload command for renewals (ADR 0028).
            parts = ["--acme-local", ACME_LOCAL.format(vhost["acme_account"]),
                     "--cert-base", acme_cert_base(vhost["name"], vhost["names"][0]),
                     "--reload", NGINX_RELOAD]
            for domain in vhost["names"]:
                parts += ["--domain", domain]
            run_script(plan, vid + "_acme", "appsvc_acme/appsvc_acme.py",
                       " ".join(shlex.quote(p) for p in parts))
            # The vhost names the cert files: never enable it before they
            # exist, or a failed issuance leaves a site that breaks the next
            # `nginx -t` for every vhost on the host.
            vhost_requires.append(("cmd", vid + "_acme"))

        if vhost["template"]:
            source = vhost["template"]
            context = nginx_template_context(vhost, php_sockets)
        else:
            source = "salt://appsvc/files/nginx/vhost.jinja"
            context = {"vhost": {key: vhost[key] for key in BUILTIN_TEMPLATE_FIELDS}}

        # Rendered to the staging path only: nothing reads it. The helper puts
        # it live, runs `nginx -t`, reloads, and rolls back on failure (ADR 0025).
        plan.add("file.managed", vid + "_vhost",
                 name=staged_path(vhost_path),
                 source=source,
                 template="jinja",
                 context=context,
                 user="root", group="root", mode="644", makedirs=True)

        activate_staged(plan, vid + "_activate", vhost_path, "nginx -t", NGINX_RELOAD,
                        link=enabled_path,
                        require=[("file", vid + "_vhost")] + vhost_requires)
