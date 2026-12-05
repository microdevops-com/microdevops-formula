# 0019. Fetch has two kinds: `archive` and `file`; `install_dir` is its own block

- Status: accepted (moved from TODO.md item 16 on 2026-12-05; decided 2026-08-20)
- Where: `blocks/fetch.py`, `blocks/dirs.py` (`install_dir`), `lib/release.py` (`fetch_kind`)

**Why:** appsvc assumed every install was "download a tarball and extract
it". That broke for the first Python daemon (a single plaintext script from a
URL or `salt://`) and for bare binaries: nothing to extract. It also broke for
a venv-only daemon with no `svc` block: nothing created its `install_dir`,
because that happened inside the fetch block, gated on `svc`.

**Decision:**

- `install_dir` creation is its own block, dispatched unconditionally (not
  gated on `svc`).
- The fetch block picks a **kind** with `fetch_kind`:
  - `archive`: download, cache, extract;
  - `file`: a bare script or binary managed with `file.managed`, no cache hop,
    no extract.
- `file.managed` hashes and compares content itself, a better idempotency
  primitive for this shape than a guarded extract `cmd.run` with a
  hand-written `unless`. `kind: file` needs no `version_check` /
  `version_stamp`.
- Archive-side additions:
  - `svc.version_stamp`: a generic idempotency stamp for binaries with no
    `--version`;
  - `svc.executable`: overrides the default chmod target (the first token of
    `exec`), needed once `exec` can start with a venv interpreter path.
- `{svc_target}`: a phase-2 placeholder, `""` without `svc.source`, so a venv
  `ExecStart` can reference the fetched script without repeating its path.

**Compatibility at the time:** every bundled preset declared `svc.tar`, so
they resolved to `archive` unchanged. A source without `tar` and with a
`.tar.gz` suffix resolves to `archive` by the suffix rule.
