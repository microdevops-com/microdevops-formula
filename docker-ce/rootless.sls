# Rootless Docker for selected users: each user runs its own dockerd as a systemd user service (linger).
# Without docker-ce:version (no system daemon wanted) the system docker/containerd units are masked,
# so nobody gets root through group docker. See pillar.example.
{%- if pillar["docker-ce"] is defined and "rootless" in pillar["docker-ce"] %}
  {%- set docker_ce = pillar["docker-ce"] %}
  {%- set rootless = docker_ce["rootless"] %}
  {%- set system_daemon = "version" in docker_ce %}
  {%- set pkgs = ["docker-ce-rootless-extras", "uidmap", "dbus-user-session", "slirp4netns"] %}

  {%- if not system_daemon %}
docker-ce_rootless_mask_system_units:
  file.symlink:
    - names:
      - /etc/systemd/system/docker.service
      - /etc/systemd/system/docker.socket
      - /etc/systemd/system/containerd.service
    - target: /dev/null

docker-ce_rootless_repo:
    {%- set distro = "debian" if grains["os"] == "Debian" else "ubuntu" %}
  cmd.run:
    - name: |
        set -e
        install -d -m 755 /etc/apt/keyrings
        curl -fsSL https://download.docker.com/linux/{{ distro }}/gpg | gpg --batch --yes --no-tty --dearmor -o /etc/apt/keyrings/docker-ce.gpg
    - creates: /etc/apt/keyrings/docker-ce.gpg
  file.managed:
    - name: /etc/apt/sources.list.d/docker-ce.list
    - contents: |
        deb [arch={{ grains["osarch"] }} signed-by=/etc/apt/keyrings/docker-ce.gpg] https://download.docker.com/linux/{{ distro }} {{ grains["oscodename"] }} stable

# Without recommends: docker-ce recommends the apparmor package, which must not appear inside LXD/LXC containers
docker-ce_rootless_pkgs:
  cmd.run:
    - name: apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin {{ pkgs | join(" ") }}
    - unless: dpkg -s docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin {{ pkgs | join(" ") }} >/dev/null 2>&1
    - require:
      - file: docker-ce_rootless_mask_system_units
      - file: docker-ce_rootless_repo
      - cmd: docker-ce_rootless_repo
  {%- else %}
docker-ce_rootless_pkgs:
  pkg.installed:
    - pkgs: {{ pkgs }}
    - require:
      - pkg: docker-ce_pkg
  {%- endif %}

  {%- if "crun" in rootless %}
# Optional crun runtime, e.g. where runc can not start containers (runc 1.3+ under the AppArmor profile of LXD 4.0)
    {%- set arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(grains["cpuarch"], grains["osarch"]) %}
docker-ce_rootless_crun:
  file.managed:
    - name: /usr/local/bin/crun
    - source: {{ rootless["crun"].get("source", "https://github.com/containers/crun/releases/download/" ~ rootless["crun"]["version"] ~ "/crun-" ~ rootless["crun"]["version"] ~ "-linux-" ~ arch) }}
    - source_hash: {{ rootless["crun"]["source_hash"] }}
    - user: root
    - group: root
    - mode: 755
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
docker-ce_rootless_{{ user }}_subids:
  test.fail_without_changes:
    - name: user {{ user }} has no range in /etc/subuid or /etc/subgid (useradd adds one on current distros, or append "{{ user }}:<start>:65536" by hand)
    - unless: grep -q '^{{ user }}:' /etc/subuid && grep -q '^{{ user }}:' /etc/subgid

docker-ce_rootless_{{ user }}_linger:
  cmd.run:
    - name: loginctl enable-linger {{ user }} && systemctl start user@{{ uid }}.service
    - unless: test -f /var/lib/systemd/linger/{{ user }} && systemctl is-active -q user@{{ uid }}.service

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

      {%- if "daemon_json" in opts or "crun" in rootless %}
        {%- if "daemon_json" in opts %}
          {%- set daemon_json = opts["daemon_json"] %}
        {%- else %}
          {%- set daemon_json = '{\n  "runtimes": { "crun": { "path": "/usr/local/bin/crun" } },\n  "default-runtime": "crun"\n}\n' %}
        {%- endif %}
docker-ce_rootless_{{ user }}_daemon_json:
  file.managed:
    - name: {{ home }}/.config/docker/daemon.json
    - user: {{ user }}
    - group: {{ group }}
    - mode: 644
    - makedirs: True
    - contents: {{ daemon_json | yaml_encode }}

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

docker-ce_rootless_{{ user }}_docker_host:
  file.append:
    - name: {{ home }}/.bashrc
    - text: export DOCKER_HOST=unix:///run/user/{{ uid }}/docker.sock
    {%- endif %}
  {%- endfor %}
{%- endif %}
