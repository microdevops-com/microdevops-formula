# 0011. `config_file` is intentionally narrow

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: `blocks/config_file.py` (`render_config`)

— one or two managed files per
instance. `contents` renders through `render_config` as yaml/ini/json, or an
entry can use `source`+`template`. It is still not a replacement for
`_include/file_manager`; provisioning directories remain a separate
`config_dir` gap ([issue #2](https://github.com/vvrein/appsvc/issues/2)).
