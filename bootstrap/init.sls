include:
{% if grains["oscodename"] in ["bionic", "focal", "bullseye", "jammy", "bookworm", "noble", "trixie"] %}
  - .{{ grains["oscodename"] }}
{% elif grains["osfinger"] == "CentOS Linux-7" %}
  - .centos7
{% endif %}
  - .root_password_hash
  - .pkgs
  - .files
  - .cron
  - .salt-ssh_cleaner
  - .tz
  - .hostname_in_hosts
  - .locale
  - .auto-upgrades
  - .service
  - .sshd_prohibit_password
{% if grains["oscodename"] in ["bookworm"] %}
  - .fail2ban
{% endif %}
