# Hosts without rsyslog have no /var/log/auth.log, so the stock sshd jail
# (backend = auto) fails to start; read the journal instead
bootstrap_fail2ban_pkgs:
  pkg.installed:
    - pkgs:
      - fail2ban
      - python3-systemd

bootstrap_fail2ban_sshd_backend:
  file.managed:
    - name: /etc/fail2ban/jail.d/sshd-backend-systemd.conf
    - mode: 0644
    - contents: |
        [sshd]
        backend = systemd
    - require:
      - pkg: bootstrap_fail2ban_pkgs

bootstrap_fail2ban_service:
  service.running:
    - name: fail2ban
    - enable: True
    - watch:
      - file: bootstrap_fail2ban_sshd_backend
