# 0016. Ownership of fetched files

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: `blocks/fetch.py`

The fetch block extracts archives as root,
manages downloaded files as root, and assigns writable `svc.data_dirs` to
the configured user and group. Directory ownership and mode also matter
because they control who can replace entries within a directory.

Why `svc.data_dirs` exists (from TODO.md item 13): archives are extracted as
root with `--no-same-owner`, so everything an archive ships is root-owned, and a
service that writes into shipped dirs (Grafana's `data/`) can't. `data_dirs`
are chowned to the service user (`recurse`) after extraction. They are kept
apart from the root-owned program files on purpose, so a compromised service
can't rewrite its own binary, and they are **not** in the `changed` restart
list: an ownership fixup isn't a new-binary event.

Correction (2026-12-05): the claim above that a compromised service can't rewrite its own binary was not true while install_dir and its parent were owned by the service user; see [ADR 0023](0023-root-never-runs-user-controlled-files.md).
