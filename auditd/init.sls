{% if pillar["auditd"] is defined and pillar["auditd"] is not none %}
  {%- if grains["os_family"] != "Debian" or grains["osarch"] != "amd64" %}
auditd_unsupported_os:
  test.show_notification:
    - text: auditd state supports only Debian and Ubuntu on amd64, skipped
  {%- elif grains.get("virtual", "") | lower in ["container", "lxc", "lxd", "docker", "systemd-nspawn", "openvzve"] %}
auditd_container_unsupported:
  test.show_notification:
    - text: auditd needs the host kernel audit subsystem and does not work in a container, skipped
  {%- else %}
    {%- set auditd = pillar["auditd"] %}
    {%- set laurel = auditd.get("laurel", {}) %}
    {%- set laurel_version = laurel.get("version", "0.8.2") %}
    {%- set laurel_hash = laurel.get("source_hash", "sha256=c9b495acf67e9941760b24308145b513b2ee2a0a5bfe0a5bd70d5133c27c6e6c") %}
    {%- set laurel_name = "laurel-" ~ laurel_version ~ "-x86_64-glibc" %}
    {%- set laurel_source = laurel.get("source", "https://github.com/threathunters-io/laurel/releases/download/v" ~ laurel_version ~ "/" ~ laurel_name ~ ".tar.gz") %}
    {#- the release archive keeps a top folder named like the file: <laurel_name>/bin/laurel #}
    {%- set laurel_bin = "/opt/laurel/" ~ laurel_version ~ "/" ~ laurel_name ~ "/bin/laurel" %}
    {#- Known cron jobs: cron starts a job as "/bin/sh -c <crontab line>" (or the crontab's SHELL), laurel matches that
        command line, labels the job and drops everything it starts. The start line stays in the log with the label
        (SYSCALL.LABELS), so "a known job ran" is one line, and a cron job WITHOUT a label is a job nobody declared:
        an alert can be built on that (spawned by cron, no label). Patterns are anchored to the whole line, and must
        come from pillar, never from the host's crontabs (a job added by an attacker would become known on the next
        apply). Path parts may not start with a dot, so "/opt/sysadmws/../tmp/x" is not known. A label matches any
        process with that command line, not only cron's: alert on a known_cron label whose parent is not cron
        (someone imitating a known job to hide what it starts). Defaults: our monitoring agent (/opt/sysadmws, every minute), the Debian/Ubuntu /etc/crontab run-parts
        lines, e2scrub, the docker-ce formula cleaner, the bootstrap salt-ssh cleaner (bootstrap/salt-ssh_cleaner.sls, current and pre-2023 '.root_*_salt' line).
        The defaults take any spaces or tabs after "-c": cron passes on what
        follows the user field minus one separator, and the stock Ubuntu /etc/crontab has "root    cd / && run-parts
        --report /etc/cron.hourly" (spaces, not a tab), so the job runs as "/bin/sh -c    cd / && ...". Trailing blanks on a line are kept too. drop_cron_argv
        replaces the defaults, [] turns them off; drop_cron_argv_extra adds the client's own jobs. #}
    {%- set laurel_drop_cron = laurel.get("drop_cron_argv", [
          "^/bin/sh -c[ \\t]+/opt/sysadmws(/[A-Za-z0-9_-][A-Za-z0-9_.-]*)+( --yaml [A-Za-z0-9_-][A-Za-z0-9_./-]*| [0-9]+)?( >> /opt/sysadmws(/[A-Za-z0-9_-][A-Za-z0-9_.-]*)+( 2>&1)?)?[ \\t]*$",
          "^/bin/sh -c[ \\t]+cd / && run-parts --report /etc/cron\\.hourly[ \\t]*$",
          "^/bin/sh -c[ \\t]+test -x /usr/sbin/anacron \\|\\| (\\( cd / && run-parts --report /etc/cron\\.(daily|weekly|monthly) \\)|\\{ cd / && run-parts --report /etc/cron\\.(daily|weekly|monthly); \\})[ \\t]*$",
          "^/bin/sh -c[ \\t]+test -e /run/systemd/system \\|\\| SERVICE_MODE=1 (/usr/lib/x86_64-linux-gnu/e2fsprogs/e2scrub_all_cron|/usr/libexec/e2fsprogs/e2scrub_all_cron|/sbin/e2scrub_all -A -r)[ \\t]*$",
          "^/bin/sh -c[ \\t]+\\$\\(which docker\\) image prune -a --force[ \\t]*$",
          "^/bin/sh -c[ \\t]+/usr/bin/find /var/tmp -name '\\.(\\*|root)_\\*_salt' -mtime \\+1 -exec rm -fr \\{\\} \\\\;[ \\t]*$",
        ]) + laurel.get("drop_cron_argv_extra", []) %}
    {#- Kernel records that do not come from our rules and carry no user action: NETFILTER_CFG (iptables tables
        rewritten by Docker and ufw; rule file changes are watched with key firewall, iptables run by a person is in
        user_commands), ANOM_PROMISCUOUS (veth of every container; tcpdump run by a person is in user_commands), BPF
        (programs loaded and unloaded, container runtimes do it for every container; auditd 2 does not know the
        type). LOGIN stays: it is the only record of a login uid change, and every command rule depends on it.
        [] keeps them all. #}
    {%- if grains["oscodename"] in ["bionic", "focal", "buster", "bullseye"] %}
      {%- set exclude_msgtypes = auditd.get("exclude_msgtypes", ["NETFILTER_CFG", "ANOM_PROMISCUOUS"]) %}
    {%- else %}
      {%- set exclude_msgtypes = auditd.get("exclude_msgtypes", ["BPF", "NETFILTER_CFG", "ANOM_PROMISCUOUS"]) %}
    {%- endif %}
    {#- auditd 2 (focal, bullseye and older) keeps plugins in audisp, auditd 3 in audit #}
    {%- if grains["oscodename"] in ["bionic", "focal", "buster", "bullseye"] %}
      {%- set plugins_dir = "/etc/audisp/plugins.d" %}
    {%- else %}
      {%- set plugins_dir = "/etc/audit/plugins.d" %}
    {%- endif %}

auditd_pkg:
  pkg.installed:
    - pkgs:
      - auditd
      - acl

auditd_laurel_user:
  user.present:
    - name: _laurel
    - system: True
    - home: /var/log/laurel
    - createhome: False
    - shell: /usr/sbin/nologin

auditd_laurel_log_dir:
  file.directory:
    - name: /var/log/laurel
    - user: _laurel
    - group: _laurel
    # laurel sets its directory to 755 on every start (no config option), 750 here only flapped on each apply.
    # The log files themselves are 640 _laurel:_laurel, so other users still cannot read them.
    - mode: 755
    - require:
      - user: auditd_laurel_user

auditd_laurel_archive:
  archive.extracted:
    - name: /opt/laurel/{{ laurel_version }}
    - source: {{ laurel_source }}
    - source_hash: {{ laurel_hash }}
    - enforce_toplevel: False
    - if_missing: {{ laurel_bin }}

auditd_laurel_binary:
  cmd.run:
    - name: install -m 755 -o root -g root {{ laurel_bin }} /usr/local/sbin/laurel
    - unless: cmp -s {{ laurel_bin }} /usr/local/sbin/laurel
    - require:
      - archive: auditd_laurel_archive

auditd_laurel_config:
  file.managed:
    - name: /etc/laurel/config.toml
    - source: salt://auditd/files/laurel.config.toml
    - template: jinja
    - makedirs: True
    - mode: 644
    - user: root
    - group: root
    - defaults:
        log_size: {{ laurel.get("log_size", 50000000) }}
        log_generations: {{ laurel.get("log_generations", 5) }}
        drop_cron_argv: {{ laurel_drop_cron | json }}

auditd_laurel_plugin:
  file.managed:
    - name: {{ plugins_dir }}/laurel.conf
    - source: salt://auditd/files/laurel.plugin.conf
    - makedirs: True
    - mode: 640
    - user: root
    - group: root
    - require:
      - pkg: auditd_pkg

auditd_rules:
  file.managed:
    - name: /etc/audit/rules.d/50-microdevops.rules
    - source: salt://auditd/files/microdevops.rules
    - template: jinja
    - defaults:
        watch_agent: {{ laurel_drop_cron | length > 0 }}
        track_forks: {{ laurel_drop_cron | length > 0 }}
        drop_cron_sessions: {{ auditd.get("drop_cron_sessions", True) }}
        exclude_msgtypes: {{ exclude_msgtypes | json }}
    - mode: 640
    - user: root
    - group: root
    - require:
      - pkg: auditd_pkg

auditd_rules_finalize:
  file.managed:
    - name: /etc/audit/rules.d/99-finalize.rules
    - mode: 640
    - user: root
    - group: root
    - contents: |
        # Managed by Salt. Lock the rules until reboot, must stay the last rule.
        {%- if auditd.get("immutable", True) %}
        -e 2
        {%- else %}
        -e 1
        {%- endif %}
    - require:
      - pkg: auditd_pkg

# Ubuntu's auditd.service has ProtectHome=true, and the unit loads the rules itself (ExecStartPost augenrules).
# /home is then invisible while rules load, so every "-w /home/<user>/.ssh/" watch fails with "No such file"
# after each auditd restart or reboot, and key changes of normal users are not logged. read-only keeps /home
# visible for path lookups and still forbids writes. Debian 13 has ProtectHome=no, the drop-in is harmless there.
auditd_unit_protect_home:
  file.managed:
    - name: /etc/systemd/system/auditd.service.d/microdevops.conf
    - makedirs: True
    - mode: 644
    - user: root
    - group: root
    - contents: |
        # Managed by Salt (auditd state). Keep /home visible so watches on users' .ssh load.
        [Service]
        ProtectHome=read-only
    - require:
      - pkg: auditd_pkg

auditd_unit_daemon_reload:
  cmd.run:
    - name: systemctl daemon-reload
    - onchanges:
      - file: auditd_unit_protect_home

auditd_service:
  service.running:
    - name: auditd
    - enable: True
    - require:
      - pkg: auditd_pkg
      - cmd: auditd_unit_daemon_reload

# systemctl restart auditd is refused by the unit (RefuseManualStop), the service command is the supported way.
# It reloads plugins. It does not touch rules locked with -e 2.
auditd_restart_for_plugin:
  cmd.run:
    - name: service auditd restart
    - onchanges:
      - cmd: auditd_laurel_binary
      - file: auditd_laurel_config
      - file: auditd_laurel_plugin
      - file: auditd_unit_protect_home
    - require:
      - service: auditd_service

# With -e 2 loaded rules cannot change until reboot: do not fail the state, say it clearly instead.
auditd_load_rules:
  cmd.run:
    - name: |
        if auditctl -s | grep -q '^enabled 2'; then
          echo "WARNING: audit rules are locked (enabled 2), the new rules apply after a reboot"
        else
          augenrules --load
        fi
    - onchanges:
      - file: auditd_rules
      - file: auditd_rules_finalize
    - require:
      - service: auditd_service
      - cmd: auditd_restart_for_plugin
  {%- endif %}
{% endif %}
