# Docker apt repo: keyring and list file. Included by docker-ce.sls and by rootless.sls (without system daemon).
docker-ce_repo_keyringdir:
  file.directory:
    - name: /etc/apt/keyrings
    - user: root
    - group: root

docker-ce_repo:
        {% if grains["os"] == "Debian" %}
{% set opts  = {"keyurl":"https://download.docker.com/linux/debian/gpg",
                "listfile":"/etc/apt/sources.list.d/docker-ce.list",
                "keyfile":"/etc/apt/keyrings/docker-ce.gpg"} %}
        {% else %}
{% set opts  = {"keyurl":"https://download.docker.com/linux/ubuntu/gpg",
                "listfile":"/etc/apt/sources.list.d/docker-ce.list",
                "keyfile":"/etc/apt/keyrings/docker-ce.gpg"} %}
        {% endif %}
  pkg.installed:
    - pkgs: [wget, gpg]
  cmd.run:
    - name: |
        {% if "keyid" in opts %}
        gpg --keyserver keyserver.ubuntu.com --recv-keys {{ opts["keyid"] }}
        gpg --batch --yes --no-tty --output {{ opts["keyfile"] }} --export {{ opts["keyid"] }}
        {% elif "keyurl" in opts %}
        wget -O /tmp/key.asc {{ opts["keyurl"] }}
        gpg --batch --yes --no-tty --dearmor --output {{ opts["keyfile"] }} /tmp/key.asc
        {% endif %}
    - creates: {{ opts["keyfile"] }}
  file.managed:
    - name: {{ opts["listfile"] }}
    - contents: |
        {% if grains["os"] == "Debian" %}
        deb [arch={{ grains["osarch"] }} signed-by={{ opts["keyfile"] }}] https://download.docker.com/linux/debian {{ grains['oscodename'] }} stable
        {% else %}
        deb [arch={{ grains["osarch"] }} signed-by={{ opts["keyfile"] }}] https://download.docker.com/linux/ubuntu {{ grains['oscodename'] }} stable
        {% endif %}
