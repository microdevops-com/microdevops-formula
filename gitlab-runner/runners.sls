# Several runners per host, system-wide and/or userspace (per-user, no root daemon).
# Used by init.sls when pillar gitlab-runner:runners is defined, see pillar.example.
{%- set gr = pillar["gitlab-runner"] %}
{%- set system_runners = {} %}
{%- set user_runners = {} %}
{%- for name, runner in gr["runners"].items() %}
  {%- if "user" in runner %}
    {%- do user_runners.setdefault(runner["user"], {}).update({name: runner}) %}
  {%- else %}
    {%- do system_runners.update({name: runner}) %}
  {%- endif %}
{%- endfor %}

{%- if system_runners %}
# System runners: the gitlab-runner package and its system service, all runners in /etc/gitlab-runner/config.toml
gitlab-runner_repo:
  pkgrepo.managed:
    - humanname: Gitlab Runner Repository
    - name: deb https://packages.gitlab.com/runner/gitlab-runner/{{ grains['os']|lower }}/ {{ grains["oscodename"] }} main
    - file: /etc/apt/sources.list.d/gitlab-runner.list
    - key_url: https://packages.gitlab.com/gpg.key
    - clean_file: True

gitlab-runner_pkg:
  pkg.latest:
    - refresh: True
    - pkgs:
      - gitlab-runner
      - jq
      - curl
    - require:
      - pkgrepo: gitlab-runner_repo

  {%- if system_runners.values() | selectattr("docker_group", "defined") | selectattr("docker_group") | list %}
gitlab-runner_add_docker:
  user.present:
    - name: gitlab-runner
    - groups:
      - docker
    - remove_groups: False
    - require:
      - pkg: gitlab-runner_pkg
  {%- endif %}

# https://docs.gitlab.com/runner/shells/index.html#shell-profile-loading
gitlab-runner_bash_issue_fix:
  file.absent:
    - name: /home/gitlab-runner/.bash_logout

  {%- for name, runner in system_runners.items() %}
# Registered once: to change register options, unregister the runner by hand and apply again
gitlab-runner_register_{{ loop.index }}:
  cmd.run:
    - name: |
        gitlab-runner register \
          --non-interactive \
          --url "{{ runner.get("url", gr.get("url")) }}" \
          --executor "{{ runner["executor"] }}" \
          {% if "register_opts" in runner %}{{ runner["register_opts"] }}{% endif %} \
          --name "{{ name }}"
    - env:
      - CI_SERVER_TOKEN: {{ runner["authentication_token"] | yaml_encode }}
    - unless: grep -qF 'name = "{{ name }}"' /etc/gitlab-runner/config.toml
    - require:
      - pkg: gitlab-runner_pkg
  {%- endfor %}

gitlab-runner_config_concurrency:
  file.replace:
    - name: /etc/gitlab-runner/config.toml
    - pattern: '^concurrent = .*'
    - repl: 'concurrent = {{ gr.get("concurrency", 1) }}'
    - prepend_if_not_found: True
    - backup: False

  {%- if "listen_address" in gr %}
gitlab-runner_config_listen_address:
  file.replace:
    - name: /etc/gitlab-runner/config.toml
    - pattern: '^listen_address = .*'
    - repl: "listen_address = '{{ gr["listen_address"] }}'"
    - prepend_if_not_found: True
    - backup: False
  {%- endif %}

gitlab-runner_service_restart:
  cmd.run:
    - name: gitlab-runner restart
    - onchanges:
      - file: gitlab-runner_config_concurrency
      {%- if "listen_address" in gr %}
      - file: gitlab-runner_config_listen_address
      {%- endif %}
      {%- for name in system_runners %}
      - cmd: gitlab-runner_register_{{ loop.index }}
      {%- endfor %}
{%- endif %}

{%- if user_runners %}
# Userspace runners: a pinned binary, no system service; each user runs its own
# "gitlab-runner run" as a systemd user service (linger) with ~/.gitlab-runner/config.toml
  {%- set binary = gr["binary"] %}
  {%- set arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(grains["cpuarch"], grains["osarch"]) %}
gitlab-runner_userspace_binary:
  file.managed:
    - name: /usr/local/bin/gitlab-runner
    - source: {{ binary.get("source", "https://gitlab-runner-downloads.s3.amazonaws.com/v" ~ binary["version"] ~ "/binaries/gitlab-runner-linux-" ~ arch) }}
    - source_hash: {{ binary["source_hash"] }}
    - user: root
    - group: root
    - mode: 755

  {%- for user, runners in user_runners.items() %}
    {%- set uinfo = salt["user.info"](user) %}
    {%- if not uinfo %}
gitlab-runner_user_{{ user }}_missing:
  test.fail_without_changes:
    - name: user {{ user }} does not exist, create it before its userspace runner
    {%- else %}
      {%- set home = uinfo["home"] %}
      {%- set uid = uinfo["uid"] %}
      {%- set group = salt["user.primary_group"](user) %}
      {%- set conf = home ~ "/.gitlab-runner/config.toml" %}
      {%- set unit_dir = home ~ "/.config/systemd/user" %}
      {%- set user_env = [{"XDG_RUNTIME_DIR": "/run/user/" ~ uid}, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/" ~ uid ~ "/bus"}] %}
gitlab-runner_user_{{ user }}_linger:
  cmd.run:
    - name: loginctl enable-linger {{ user }} && systemctl start user@{{ uid }}.service
    - unless: test -f /var/lib/systemd/linger/{{ user }} && systemctl is-active -q user@{{ uid }}.service

gitlab-runner_user_{{ user }}_bash_issue_fix:
  file.absent:
    - name: {{ home }}/.bash_logout

      {%- for name, runner in runners.items() %}
# Registered once: to change register options, unregister the runner by hand and apply again
gitlab-runner_user_{{ user }}_register_{{ loop.index }}:
  cmd.run:
    - name: |
        /usr/local/bin/gitlab-runner register \
          --non-interactive \
          --config "{{ conf }}" \
          --url "{{ runner.get("url", gr.get("url")) }}" \
          --executor "{{ runner["executor"] }}" \
          {% if "register_opts" in runner %}{{ runner["register_opts"] }}{% endif %} \
          --name "{{ name }}"
    - runas: {{ user }}
    - cwd: {{ home }}
    - env:
      - CI_SERVER_TOKEN: {{ runner["authentication_token"] | yaml_encode }}
    - unless: grep -qF 'name = "{{ name }}"' "{{ conf }}"
    - require:
      - file: gitlab-runner_userspace_binary
      {%- endfor %}

      {%- set concurrency = runners.values() | map(attribute="concurrency") | select("defined") | list %}
gitlab-runner_user_{{ user }}_concurrency:
  file.replace:
    - name: {{ conf }}
    - pattern: '^concurrent = .*'
    - repl: 'concurrent = {{ concurrency | max if concurrency else 1 }}'
    - prepend_if_not_found: True
    - backup: False
    - require:
      {%- for name in runners %}
      - cmd: gitlab-runner_user_{{ user }}_register_{{ loop.index }}
      {%- endfor %}

gitlab-runner_user_{{ user }}_unit:
  file.managed:
    - name: {{ unit_dir }}/gitlab-runner.service
    - user: {{ user }}
    - group: {{ group }}
    - mode: 644
    - makedirs: True
    - contents: |
        [Unit]
        Description=GitLab Runner (user {{ user }})
        After=docker.service

        [Service]
        ExecStart=/usr/local/bin/gitlab-runner run --working-directory %h --config %h/.gitlab-runner/config.toml
        Restart=always
        RestartSec=10

        [Install]
        WantedBy=default.target

gitlab-runner_user_{{ user }}_unit_enable:
  file.symlink:
    - name: {{ unit_dir }}/default.target.wants/gitlab-runner.service
    - target: {{ unit_dir }}/gitlab-runner.service
    - user: {{ user }}
    - group: {{ group }}
    - makedirs: True

gitlab-runner_user_{{ user }}_restart:
  cmd.run:
    - name: systemctl --user daemon-reload && systemctl --user restart gitlab-runner.service
    - runas: {{ user }}
    - env: {{ user_env }}
    - require:
      - cmd: gitlab-runner_user_{{ user }}_linger
    - onchanges:
      - file: gitlab-runner_userspace_binary
      - file: gitlab-runner_user_{{ user }}_concurrency
      - file: gitlab-runner_user_{{ user }}_unit
      {%- for name in runners %}
      - cmd: gitlab-runner_user_{{ user }}_register_{{ loop.index }}
      {%- endfor %}

gitlab-runner_user_{{ user }}_running:
  cmd.run:
    - name: systemctl --user daemon-reload && systemctl --user start gitlab-runner.service
    - runas: {{ user }}
    - env: {{ user_env }}
    - unless: systemctl --user is-active -q gitlab-runner.service
    - require:
      - cmd: gitlab-runner_user_{{ user }}_restart
    {%- endif %}
  {%- endfor %}
{%- endif %}
