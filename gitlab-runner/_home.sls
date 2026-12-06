# Home of the system user gitlab-runner: ssh keys and the docker cleanup cron.
# Included by init.sls (single runner) and by runners.sls (system runners only, not userspace runners).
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
