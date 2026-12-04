{% if pillar["docker-ce"] is defined %}
  {%- set docker_ce = pillar["docker-ce"] %}
{% endif %}

{% if docker_ce is defined and "version" in docker_ce %}
docker-ce_config_dir:
  file.directory:
    - name: /etc/docker
    - mode: 700

docker-ce_config_file:
  file.managed:
    - name: /etc/docker/daemon.json
    - contents: {{ docker_ce.get("daemon_json","") | yaml_encode }}

{% include "docker-ce/_repo.sls" %}

docker-ce_pkg:
  {%- if docker_ce["version"] == "latest" %}
  pkg.latest:
    - refresh: True
    - pkgs:
      - python3-docker
    {%- if "buildx" in docker_ce and docker_ce["buildx"] %}
      - docker-buildx-plugin
    {%- endif %}
    {%- if "compose-plugin" in docker_ce and docker_ce["compose-plugin"] %}
      - docker-compose-plugin
    {%- endif %}
      - docker-ce
      - docker-ce-cli
  {%- else %}
  pkg.installed:
    - refresh: True
    - pkgs:
      - python3-docker
    {%- if "buildx" in docker_ce and docker_ce["buildx"] %}
      - docker-buildx-plugin
    {%- endif %}
    {%- if "compose-plugin" in docker_ce and docker_ce["compose-plugin"] %}
      - docker-compose-plugin
    {%- endif %}
      - docker-ce: '{{ docker_ce["version"] }}*'
      - docker-ce-cli: '{{ docker_ce["version"] }}*'
  {%- endif %}

docker-ce_service:
  service.running:
    - name: docker

docker-ce_restart:
  cmd.run:
    - name: systemctl restart docker
    - onchanges:
      - file: /etc/docker/daemon.json
{%- endif %}
