# How Python venvs are managed: `appsvc_venv`

With `venv.manage: true`, the `venv` block keeps a venv at `venv.dir`
(default `{install_dir}/venv`) matching `venv.requirements` and
`venv.requirements_files`. Every key: [`pillar.example`](../../pillar.example).

## When it rebuilds

The `<prefix>_venv` state runs the `appsvc_venv` script
(`files/scripts/appsvc_venv`, run from `salt://` by `cmd.script` like
`appsvc-unit`), which compares the venv's interpreter and a stamp inside
`venv.dir` with a sha256 digest of the inputs (interpreter version, pip
options and each requirements file, plus the local files those pull in with
`-r`/`-c`, recursively; an include through an environment variable fails) on
the minion at runtime. It reports no
change when current, otherwise rebuilds and says why (`new venv`, `interpreter
… -> …`, `requirements or pip options changed`, `no stamp`). The stamp is
removed first and written only after a successful install, so a failed run
retries; `test=True` previews the build and can defer the check until
`venv.python` is runnable. `venv.recreate_on_change` (default true) rebuilds
with `--clear` whenever the requirement set changes; false only forces a fresh
venv on a missing or different interpreter (another version, or another build
of the same version: the venv's base interpreter path is compared) and
otherwise reuses it. The helper runs as the instance user (`runas`; none for
root), never as root, so `venv.dir` must be writable by that user: with a
root-owned `install_dir` declare it in `dirs`. Use `svc.data_dirs` for
service-writable data.

## Which Python

The target helpers (`appsvc_venv`, `appsvc_unit`, `appsvc_activate`,
`appsvc_acme`, `appsvc_docker`, `appsvc_rabbitmq`) all run with the target's
Salt interpreter,
identified by the `pythonexecutable` grain. Salt renders its path into the
helpers' shebangs, so the path must be free of whitespace. To run a helper
from a checkout, invoke it with `python3`.

The application venv uses `venv.python`, default `/usr/bin/python3`: the OS
Python, which the default `venv.pkgs: [python3-venv]` completes. It is an
absolute path on purpose, so a salt-ssh roster `set_path` that puts a static
tooling Python first on `PATH` doesn't become the app's interpreter. To use
another interpreter, set `venv.python` to its path (a deadsnakes `python3.11`,
`{pyenv_root}/versions/<v>/bin/python`, ...), and `venv.pkgs: []` when that
interpreter already provides `venv` and `ensurepip`.
