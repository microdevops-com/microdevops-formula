# 0003. Wholesale list-merge, with one exception

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: `lib/core.py` (`merge`, `merge_args`, `merge_settings`)

`merge` replaces lists wholesale
(append/index/key-merge strategies are ambiguous and formula-specific;
"more-specific layer wins" is predictable). The exception is **`svc.args`**:
`merge_args` (tested) merges by flag name so an instance can override just
`httpListenAddr` without restating the preset's other flags.
`merge_settings` applies the same rule to bundled presets, preset overrides,
and instance overrides. An explicitly empty value clears inherited args. Mapping entries render as
`{args_prefix}key=value`, with `args_prefix` defaulting to `-`; string entries
inside an args list are passed through as literal tokens for value-less flags.
A top-level raw string `svc.args` is also passed through unchanged, but
replaces the previous layer wholesale. Deliberately **not**
generalized into `merge` — structured args' "ordered list of single-key
mappings" shape is what makes by-name merging well-defined, and that shape
isn't universal (cf. `nginx.vhosts.<key>.auth_basic`). `merge_args` also
falls back to wholesale replace when a layer is a top-level string or repeats
a flag (e.g. multiple `remoteWrite.url`) rather than guess.
