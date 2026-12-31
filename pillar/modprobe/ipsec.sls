# For hosts with IPsec, include after cve_2026_kernel_lpe: tunnels need esp4 and esp6.
# CVE-2026-43284 and CVE-2026-46300 stay open there until the kernel is updated.
modprobe:
  blocked:
    mdo-cve-kernel:
      esp4: False
      esp6: False
