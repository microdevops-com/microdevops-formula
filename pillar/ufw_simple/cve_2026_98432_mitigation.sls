# CVE-2026-98432 for hosts on ufw_simple, details in pillar/ufw/cve_2026_98432_mitigation.sls.
# LXC/Incus: apply to the host first, guests with their own public IP need this pillar too.
# Remove later by setting the key to False, then drop the include once a fixed kernel runs.
ufw_simple:
  cve_2026_98432_mitigation: True
