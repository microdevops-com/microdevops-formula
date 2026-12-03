{% if pillar["gitlab-runner"] is defined and "runners" in pillar["gitlab-runner"] %}
{% include "gitlab-runner/runners.sls" with context %}

{% elif pillar["gitlab-runner"] is defined %}
gitlab-runner_repo:
  pkgrepo.managed:
    - humanname: Gitlab Runner Repository
    - name: deb https://packages.gitlab.com/runner/gitlab-runner/{{ grains['os']|lower }}/ {{ grains["oscodename"] }} main
    - file: /etc/apt/sources.list.d/gitlab-runner.list
    - key_url: https://packages.gitlab.com/gpg.key
    - clean_file: True

# The following signatures were invalid: EXPKEYSIG 3F01618A51312F3F GitLab B.V. (package repository signing key) <packages@gitlab.com>
# even with previous state -> some bug workaround
gitlab-runner_repo_key_hack:
  cmd.run:
    - name: "curl -s https://packages.gitlab.com/gpg.key | sudo apt-key add -"

gitlab-runner_pkg:
  pkg.latest:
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

  {%- if "keys" in pillar["gitlab-runner"] %}
gitlab-runner_ssh_dir:
  file.directory:
    - name: /home/gitlab-runner/.ssh
    - user: gitlab-runner
    - group: gitlab-runner
    - mode: 0700

    {%- for key_name, key_params in pillar["gitlab-runner"]["keys"].items() %}
gitlab-runner_ssh_key_priv_{{ loop.index }}:
  file.managed:
    - name: /home/gitlab-runner/.ssh/{{ key_name }}
    - user: gitlab-runner
    - group: gitlab-runner
    - mode: 0600
    - contents: {{ key_params["priv"] | yaml_encode }}

gitlab-runner_ssh_key_pub_{{ loop.index }}:
  file.managed:
    - name: /home/gitlab-runner/.ssh/{{ key_name }}.pub
    - user: gitlab-runner
    - group: gitlab-runner
    - mode: 0644
    - contents: {{ key_params["pub"] | yaml_encode }}

    {%- endfor %}

  {%- endif %}

  {%- if "docker_clean_cron" in pillar["gitlab-runner"] %}
# Put clean script in gitlab-runner home
gitlab-runner_docker_clean_script:
  file.managed:
    - name: /home/gitlab-runner/docker-clean.sh
    - user: gitlab-runner
    - group: gitlab-runner
    - mode: 0755
    - contents: |
        #!/bin/bash
        set -euo pipefail
        
        # Docker cleanup script that removes everything except BuildKit cache (--mount=type=cache)
        # When run with the --full flag, it also removes BuildKit cache.
        
        FULL=0
        if [[ "${1:-}" == "--full" ]]; then
            FULL=1
        fi
        
        echo "[1/6] Stopping all running containers..."
        docker ps -q | xargs -r docker stop
        
        echo "[2/6] Removing stopped containers..."
        docker container prune -f
        
        echo "[3/6] Cleaning up unused networks..."
        docker network prune -f
        
        echo "[4/6] Cleaning up unused images..."
        docker image prune -f
        docker image prune -f -a
        
        echo "[5/6] Cleaning up unused volumes..."
        docker volume prune -f
        
        
        if [[ $FULL -eq 1 ]]; then
            echo "[6/7] FULL mode: cleaning ALL Buildx cache (including RUN --mount=type=cache)..."
            # Removes all build cache for the default builder, including exec.cachemount
            docker buildx prune -af
        else
            echo "[6/7] Cleaning Buildx cache except RUN --mount=type=cache (type=exec.cachemount)..."
            # Remove all build cache records whose type is NOT exec.cachemount
            docker buildx prune -f --filter "type!=exec.cachemount"
        fi
        
        echo "[7/7] Current Buildx cache usage:"
        docker buildx du || echo "buildx du failed (builder not configured?)"
        
        
        echo "Cleanup complete."


# Add cron job
gitlab-runner_docker_clean_cron:
  cron.present:
    - identifier: docker-clean
    - user: gitlab-runner
    - minute: {{ pillar["gitlab-runner"]["docker_clean_cron"]["minute"] }}
    - hour: {{ pillar["gitlab-runner"]["docker_clean_cron"]["hour"] }}
    - name: /home/gitlab-runner/docker-clean.sh

  {%- endif %}

{% endif %}
