# Root-owned program files

Salt runs as root, and whoever owns a directory can replace anything in it. So
an instance with `svc` (root fetches and installs its program files) must keep
them in a **root-owned chain**: `install_dir` owned by root, and no directory
above it owned by the service user. The render fails otherwise:

```
appsvc: root must not run or write into paths the service user controls (...):
  shop: install_dir /opt/services/shop/a is owned by shop but holds program files that root installs
```

Fix, in the instance or its preset:

```yaml
install_dir: {name: /opt/services/mytype/{name}, user: root, group: root, mode: "755"}
user:
  manage: true
  home: {name: /opt/services/mytype, user: root, group: root, mode: "755"}   # when install_dir lies in the home
svc:
  data_dirs: ["{install_dir}/data"]     # what the service writes: service-owned
dirs:
  storage: "{install_dir}/big-data"     # or a non-recursive directory, for huge storage
```

Every bundled `svc` preset already does this (paths unchanged); `vmserver` and
`vlserver` declare their storage as the `dirs` entry `storage`. On an existing
host the first apply makes `install_dir` and the home root-owned (non-
recursive; nothing is re-downloaded or restarted for that). Programs the
service user could replace are never run by root: `svc.version_check` and the
venv helper run as that user. Instances without `svc` (sources, config) keep a
user-owned `install_dir`.

At apply time a guard state checks the whole chain of every directory root
writes into for `svc`: `install_dir` (or a `kind: file` target's directory), the
download cache (`cache_dir`) and `svc.move.dst`'s directory; it fails before the
download if any is not root-owned. A `svc.data_dirs` entry may not contain the
program files (`install_dir`, or the `kind: file` target): the render fails, since
its recursive ownership would hand them to the service user. Rationale: [ADR 0023](../decisions/0023-root-never-runs-user-controlled-files.md).
