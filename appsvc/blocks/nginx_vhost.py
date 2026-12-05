# vim: set ft=python:
from salt://appsvc/lib/web.py import nginx_template_context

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


def nginx_vhost(plan, prefix, vhosts, php_sockets, require=None):
    """Render and enable vhosts, then reload nginx after their states change.
    `require`: the log directories (blocks/dirs.py:log_dirs)."""
    if not vhosts:
        return
    sid = "_".join(prefix + ["nginx"])
    auth_dir = sid + "_htpasswd_dir"
    if any(v["auth_basic"] for v in vhosts):
        plan.add("file.directory", auth_dir, name="/etc/nginx/htpasswd")

    changed = []
    for vhost in vhosts:
        vid = "{}_{}".format(sid, vhost["key"])
        vhost_path = "/etc/nginx/sites-available/{}.conf".format(vhost["name"])
        enabled_path = "/etc/nginx/sites-enabled/{}.conf".format(vhost["name"])

        vhost_requires = list(require or [])
        for auth in vhost["auth_basic"]:
            auth_id = vid + "_basic_auth_" + auth["username"]
            plan.add("webutil.user_exists", auth_id,
                     name=auth["username"], password=auth["password"],
                     htpasswd_file=vhost["htpasswd_file"],
                     force=True, require=[("file", auth_dir)])
            vhost_requires.append(("webutil", auth_id))

        if vhost["acme_account"]:
            plan.add("cmd.run", vid + "_acme",
                     name="/opt/acme/home/{}/verify_and_issue.sh {} {}".format(
                         vhost["acme_account"], vhost["name"], " ".join(vhost["names"])),
                     shell="/bin/bash",
                     success_retcodes=[2])
            # The vhost names the cert files: never enable it before they
            # exist, or a failed issuance leaves a site that breaks the next
            # `nginx -t` for every vhost on the host.
            vhost_requires.append(("cmd", vid + "_acme"))

        if vhost["template"]:
            source = vhost["template"]
            context = nginx_template_context(vhost, php_sockets)
        else:
            source = "salt://appsvc/files/nginx/vhost.jinja"
            context = {"vhost": vhost}

        plan.add("file.managed", vid + "_vhost",
                 name=vhost_path,
                 source=source,
                 template="jinja",
                 context=context,
                 require=vhost_requires)

        plan.add("file.symlink", vid + "_enabled", name=enabled_path, target=vhost_path,
                 require=[("file", vid + "_vhost")])

        changed += [("file", vid + "_vhost"), ("file", vid + "_enabled")]

    plan.add("cmd.run", sid + "_reload",
             name="nginx -t && nginx -s reload",
             onchanges=changed)
