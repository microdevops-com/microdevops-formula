# Block autoload of the kernel modules needed by local privilege escalation bugs:
# CVE-2025-39964, CVE-2026-31431 (Copy Fail): algif_aead, algif_skcipher, algif_hash
# CVE-2026-43284, CVE-2026-46300 (Dirty Frag): esp4, esp6
# CVE-2026-43500 (Dirty Frag): rxrpc
# CVE-2026-53266 (ebtables SNAT): ebt_snat
#
# Not a fix, a fixed kernel is. No reboot is needed for the block.
# Hosts with IPsec need esp4 and esp6: add pillar/modprobe/ipsec.sls after this one.
modprobe:
  blocked:
    mdo-cve-kernel:
      algif_aead: True
      algif_skcipher: True
      algif_hash: True
      esp4: True
      esp6: True
      rxrpc: True
      ebt_snat: True
