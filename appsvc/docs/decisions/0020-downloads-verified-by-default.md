# 0020. Downloads are verified by default

- Status: accepted (moved from TODO.md item 3 on 2026-12-05; decided 2026-06-20)
- Where: `presets/*.yaml` (`svc.source_hash`), `blocks/fetch.py`

- Bundled presets ship a derivable `source_hash`. The VictoriaMetrics /
  VictoriaLogs presets, for example, point at the `_checksums.txt` published
  with each release. So integrity verification is the default, not opt-in.
- `skip_verify=True` is used **only** when a preset or instance declares no
  `source_hash`. It is kept for sources that publish no checksum file.
- A new bundled preset should declare `source_hash` whenever upstream
  publishes checksums.
