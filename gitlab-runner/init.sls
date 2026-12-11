{% if pillar["gitlab-runner"] is defined and "runners" in pillar["gitlab-runner"] %}
{% include "gitlab-runner/runners.sls" with context %}

{% elif pillar["gitlab-runner"] is defined %}
# Keyring + signed-by list file (no apt-key: removed in Debian 13). The armored key is re-fetched
# on every run, so a key rotated by GitLab (the old EXPKEYSIG problem) is picked up automatically.
gitlab-runner_repo_key:
  file.managed:
    - name: /etc/apt/keyrings/gitlab-runner.asc
    - source: https://packages.gitlab.com/runner/gitlab-runner/gpgkey
    - skip_verify: True
    - makedirs: True
    - mode: 644

gitlab-runner_repo:
  file.managed:
    - name: /etc/apt/sources.list.d/gitlab-runner.list
    - contents: |
        deb [signed-by=/etc/apt/keyrings/gitlab-runner.asc] https://packages.gitlab.com/runner/gitlab-runner/{{ grains['os']|lower }}/ {{ grains["oscodename"] }} main

gitlab-runner_pkg:
  pkg.latest:
    - require:
      - file: gitlab-runner_repo_key
      - file: gitlab-runner_repo
    - refresh: True
    - pkgs:
      - gitlab-runner
      - jq
      - curl

  {%- if "docker_group" in pillar["gitlab-runner"] and pillar["gitlab-runner"]["docker_group"] %}
gitlab-runner_add_docker:
  user.present:
    - name: gitlab-runner
    - groups:
      - docker

  {%- endif %}

# https://docs.gitlab.com/runner/shells/index.html#shell-profile-loading
gitlab-runner_bash_issue_fix:
  file.absent:
    - name: /home/gitlab-runner/.bash_logout

  # Old flow with registration token
  # https://docs.gitlab.com/runner/register/
  {%- if "registration_token" in pillar["gitlab-runner"]["gitlab"] %}
gitlab-runner_unregister:
  cmd.run:
    - name: |
        gitlab-runner unregister --name "{{ pillar["gitlab-runner"]["name"] }}" || true

gitlab-runner_register:
  cmd.run:
    - name: |
        gitlab-runner register \
          --non-interactive \
          --url "{{ pillar["gitlab-runner"]["gitlab"]["url"] }}" \
          --registration-token "{{ pillar["gitlab-runner"]["gitlab"]["registration_token"] }}" \
          --executor "{{ pillar["gitlab-runner"]["executor"] }}" \
          --tag-list "{{ pillar["gitlab-runner"]["tags"] }}" \
          {% if "register_opts" in pillar["gitlab-runner"] %}{{ pillar["gitlab-runner"]["register_opts"] }}{% endif %} \
          --name "{{ pillar["gitlab-runner"]["name"] }}" \

    {%- for project in pillar["gitlab-runner"]["projects"] %}
gitlab-runner_project_{{ loop.index }}:
  cmd.run:
    - name: |
        RUNNER_ID=$(curl --silent --header "PRIVATE-TOKEN: {{ pillar["gitlab-runner"]["gitlab"]["admin_token"] }}" "{{ pillar["gitlab-runner"]["gitlab"]["url"] }}/api/v4/runners/all?tag_list={{ pillar["gitlab-runner"]["tags"] }}" | jq '.[] | select(.description=="{{ pillar["gitlab-runner"]["name"] }}") | .id') \
          && curl --silent --request POST --header "PRIVATE-TOKEN: {{ pillar["gitlab-runner"]["gitlab"]["admin_token"] }}" \
          "{{ pillar["gitlab-runner"]["gitlab"]["url"] }}/api/v4/projects/{{ project | replace("/","%2F") }}/runners" --form "runner_id=${RUNNER_ID}"
    - shell: /bin/bash

    {%- endfor %}

  # New flow with authentication token
  # https://docs.gitlab.com/runner/register/
  {%- else %}
gitlab-runner_unregister:
  cmd.run:
    - name: |
        if gitlab-runner list 2>&1 | grep -q "{{ pillar["gitlab-runner"]["name"] }}"; then
          echo "Unregistering existing runner '{{ pillar["gitlab-runner"]["name"] }}'"
          gitlab-runner unregister --name "{{ pillar["gitlab-runner"]["name"] }}"
        else
          echo "Runner '{{ pillar["gitlab-runner"]["name"] }}' not found, skipping unregister"
        fi

gitlab-runner_register:
  cmd.run:
    - name: |
        gitlab-runner register \
          --non-interactive \
          --url "{{ pillar["gitlab-runner"]["gitlab"]["url"] }}" \
          --token "{{ pillar["gitlab-runner"]["gitlab"]["authentication_token"] }}" \
          --executor "{{ pillar["gitlab-runner"]["executor"] }}" \
          {% if "register_opts" in pillar["gitlab-runner"] %}{{ pillar["gitlab-runner"]["register_opts"] }}{% endif %} \
          --name "{{ pillar["gitlab-runner"]["name"] }}"

  {%- endif %}

# Ensure concurrent is set in config
gitlab-runner_config_concurrency:
  file.replace:
    - name: /etc/gitlab-runner/config.toml
    - pattern: '^concurrent = .*'
    - repl: 'concurrent = {{ pillar["gitlab-runner"]["concurrency"] }}'
    - prepend_if_not_found: True
    - backup: False

# Ensure listen_address if set in pillar
{%- if "listen_address" in pillar["gitlab-runner"] %}
gitlab-runner_config_listen_address:
  file.replace:
    - name: /etc/gitlab-runner/config.toml
    - pattern: '^listen_address = .*'
    - repl: "listen_address = '{{ pillar["gitlab-runner"]["listen_address"] }}'"
    - prepend_if_not_found: True
    - backup: False

{%- endif %}

# Issue gitlab-runner restart to apply changes in config
gitlab-runner_service_restart:
  cmd.run:
    - name: gitlab-runner restart
    - onchanges:
      - file: gitlab-runner_config_concurrency
      {%- if "listen_address" in pillar["gitlab-runner"] %}
      - file: gitlab-runner_config_listen_address
      {%- endif %}

  {% include "gitlab-runner/_home.sls" with context %}

{% endif %}
