# Rootless Docker for selected users: each user runs its own dockerd as a systemd user service (linger).
# Without docker-ce:version (no system daemon wanted) the system docker/containerd units are masked,
# so nobody gets root through group docker. See pillar.example.
{%- if pillar["docker-ce"] is defined and "rootless" in pillar["docker-ce"] %}
  {%- set docker_ce = pillar["docker-ce"] %}
  {%- set rootless = docker_ce["rootless"] %}
  {%- set system_daemon = "version" in docker_ce %}
  {%- set crun_bin = "/usr/local/lib/crun/crun" %}
  {%- set pkgs = ["uidmap", "dbus-user-session", "slirp4netns"] %}

  {%- if not system_daemon %}
docker-ce_rootless_mask_system_units:
  file.symlink:
    - names:
      - /etc/systemd/system/docker.service
      - /etc/systemd/system/docker.socket
      - /etc/systemd/system/containerd.service
    - target: /dev/null

{% include "docker-ce/_repo.sls" %}

# Without recommends: docker-ce recommends the apparmor package, which must not appear inside LXD/LXC containers
docker-ce_rootless_pkgs:
  pkg.installed:
    - refresh: True
    - install_recommends: False
    - pkgs:
      - docker-ce
      - docker-ce-cli
      - containerd.io
      - docker-buildx-plugin
      - docker-compose-plugin
      - docker-ce-rootless-extras
    {%- for pkg in pkgs %}
      - {{ pkg }}
    {%- endfor %}
    - require:
      - file: docker-ce_rootless_mask_system_units
      - file: docker-ce_repo
      - cmd: docker-ce_repo
  {%- else %}
# docker-ce-rootless-extras follows the docker-ce version, like docker-ce_pkg in docker-ce.sls
docker-ce_rootless_extras:
    {%- if docker_ce["version"] == "latest" %}
  pkg.latest:
    - pkgs:
      - docker-ce-rootless-extras
    {%- else %}
  pkg.installed:
    - pkgs:
      - docker-ce-rootless-extras: '{{ docker_ce["version"] }}*'
    {%- endif %}
    - require:
      - pkg: docker-ce_pkg

docker-ce_rootless_pkgs:
  pkg.installed:
    - pkgs: {{ pkgs }}
    - require:
      - pkg: docker-ce_rootless_extras
  {%- endif %}

# DOCKER_HOST for login shells of every rootless user, only where the user's own rootless socket exists
docker-ce_rootless_profile:
  file.managed:
    - name: /etc/profile.d/docker-rootless.sh
    - user: root
    - group: root
    - mode: 644
    - contents: |
        if [ -S "/run/user/$(id -u)/docker.sock" ]; then
          export DOCKER_HOST="unix:///run/user/$(id -u)/docker.sock"
        fi

  {%- if "crun" in rootless %}
# Optional crun runtime, e.g. where runc can not start containers (runc 1.3+ under the AppArmor profile of LXD 4.0).
# Off the default PATH, so it never shadows a distro crun
    {%- set arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(grains["cpuarch"], grains["osarch"]) %}
docker-ce_rootless_crun:
  file.managed:
    - name: {{ crun_bin }}
    - source: {{ rootless["crun"].get("source", "https://github.com/containers/crun/releases/download/" ~ rootless["crun"]["version"] ~ "/crun-" ~ rootless["crun"]["version"] ~ "-linux-" ~ arch) }}
    - source_hash: {{ rootless["crun"]["source_hash"] }}
    - user: root
    - group: root
    - mode: 755
    - makedirs: True
  {%- endif %}

  {%- for user, opts in rootless.get("users", {}).items() %}
    {%- set opts = opts or {} %}
    {%- set uinfo = salt["user.info"](user) %}
    {%- if not uinfo %}
docker-ce_rootless_{{ user }}_missing:
  test.fail_without_changes:
    - name: user {{ user }} does not exist, create it before its rootless Docker
    {%- else %}
      {%- set home = uinfo["home"] %}
      {%- set uid = uinfo["uid"] %}
      {%- set group = salt["user.primary_group"](user) %}
      {%- set user_env = [{"XDG_RUNTIME_DIR": "/run/user/" ~ uid}, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/" ~ uid ~ "/bus"}, {"HOME": home}] %}
      {%- set has_daemon_json = "daemon_json" in opts or "crun" in rootless %}
docker-ce_rootless_{{ user }}_subids:
  test.fail_without_changes:
    - name: user {{ user }} has no range in /etc/subuid or /etc/subgid (useradd adds one on current distros, or append "{{ user }}:<start>:65536" by hand)
    - unless: grep -q '^{{ user }}:' /etc/subuid && grep -q '^{{ user }}:' /etc/subgid

docker-ce_rootless_{{ user }}_linger:
  cmd.run:
    - name: loginctl enable-linger {{ user }} && systemctl start user@{{ uid }}.service
    - unless: test -f /var/lib/systemd/linger/{{ user }} && systemctl is-active -q user@{{ uid }}.service

      {%- if has_daemon_json %}
        {%- if "daemon_json" in opts %}
          {%- set daemon_json = opts["daemon_json"] %}
        {%- else %}
          {%- set daemon_json = '{\n  "runtimes": { "crun": { "path": "' ~ crun_bin ~ '" } },\n  "default-runtime": "crun"\n}\n' %}
        {%- endif %}
# Written before the install, so the first dockerd start already uses it
docker-ce_rootless_{{ user }}_daemon_json:
  file.managed:
    - name: {{ home }}/.config/docker/daemon.json
    - user: {{ user }}
    - group: {{ group }}
    - mode: 644
    - makedirs: True
    - contents: {{ daemon_json | yaml_encode }}
      {%- endif %}

docker-ce_rootless_{{ user }}_install:
  cmd.run:
    - name: dockerd-rootless-setuptool.sh install
    - runas: {{ user }}
    - cwd: {{ home }}
    - env: {{ user_env }}
    - creates: {{ home }}/.config/systemd/user/docker.service
    - require:
      - docker-ce_rootless_pkgs
      - test: docker-ce_rootless_{{ user }}_subids
      - cmd: docker-ce_rootless_{{ user }}_linger
      {%- if has_daemon_json %}
      - file: docker-ce_rootless_{{ user }}_daemon_json
      {%- endif %}
      {%- if "crun" in rootless %}
      - file: docker-ce_rootless_crun
      {%- endif %}

      {%- if has_daemon_json %}

docker-ce_rootless_{{ user }}_restart:
  cmd.run:
    - name: systemctl --user restart docker.service
    - runas: {{ user }}
    - env: {{ user_env }}
    - onchanges:
      - file: docker-ce_rootless_{{ user }}_daemon_json
        {%- if "crun" in rootless %}
      - file: docker-ce_rootless_crun
        {%- endif %}
    - require:
      - cmd: docker-ce_rootless_{{ user }}_install
      {%- endif %}
    {%- endif %}
  {%- endfor %}
{%- endif %}
