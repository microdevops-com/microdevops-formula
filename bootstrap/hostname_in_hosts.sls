{#
  Make the host's own name resolvable from /etc/hosts, without DNS.

  sudo on Debian/Ubuntu is built --with-fqdn and looks up the host's name on every run; without
  an /etc/hosts entry that goes to the upstream resolvers, and when they stall, sudo hangs with
  them (e.g. cmd_check_alert checks running `sudo -iu postgres psql ...` are killed on timeout).

  The name is added to 127.0.1.1, the Debian convention, keeping the names already on that line.
  Nothing is done when /etc/hosts already has the name on any address: some hosts map it to their
  real IP on purpose. Skipped with the freeipa formula, which keeps 127.0.1.1 empty.

  Can be applied alone: state.apply bootstrap.hostname_in_hosts
#}
{% if grains["os_family"] == "Debian" and pillar["freeipa"] is not defined %}
bootstrap_hostname_in_hosts:
  host.present:
    - ip: 127.0.1.1
    - names:
      - {{ grains["id"] }}
    - clean: False
    - unless: getent -s files hosts {{ grains["id"] }}

{% endif %}
