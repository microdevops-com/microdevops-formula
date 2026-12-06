#!pyobjects
# vim: set ft=python:

# The Salt edge of appsvc: reads pillar and grains in, emits states out. All
# the logic between - merging, expanding, checking, dispatching blocks - is
# plain Python that never touches Salt: lib/build.py:build_plan returns the
# ordered state list (see lib/plan.py), emit() below hands it to pyobjects.
# This is the only file that knows Salt.

import logging
import salt.utils.files as saltfls
from salt.fileclient import get_file_client
from salt.utils.data import traverse_dict_and_list
from salt.utils.pyobjects import StateFactory

from salt://appsvc/lib/build.py import build_plan
from salt://appsvc/lib/core.py import PILLAR_MISSING
from salt://appsvc/lib/plan.py import REQUISITE_KEYS, requisite_value

log = logging.getLogger(__name__)


saltenv = config("saltenv")
if saltenv is None:
    saltenv = "base"


def get_salt_file(name, missing_ok=False):
    """Contents of a salt:// file. A missing file raises ImportError, unless
    `missing_ok`, which returns None instead (for optional files such as a
    preset that exists only as a pillar override). Uses salt.fileclient
    directly: it works under salt-ssh, __salt__["cp.get_file_str"] does not."""
    with get_file_client(__opts__) as client:
        state_file = client.cache_file(name, saltenv)
        if not state_file:
            if missing_ok:
                return None
            raise ImportError(f"Could not find the file '{name}'")
        with saltfls.fopen(state_file) as f:
            return f.read()


def pillar_lookup(path):
    """The value at a `:`-separated pillar path, or PILLAR_MISSING."""
    return traverse_dict_and_list(__pillar__, path, PILLAR_MISSING)


def emit(states):
    """Hand the plan to pyobjects. Every factory is built explicitly
    (StateFactory(module)), not taken from pyobjects' injected globals: those
    exist only for state modules that load on the *rendering* host, and under
    salt-ssh that is the master/container, which may lack the binary a module's
    __virtual__ needs (crontab, git). The target still runs the real
    state; render does not depend on the master.

    Requisite refs, (module, id) tuples in the plan, become the {module: id}
    dicts pyobjects' own StateRequisite objects render to. Everything else
    passes through untouched, in the plan's kwarg order."""
    factories = {}
    for entry in states:
        module, function = entry["state"].split(".", 1)
        factory = factories.get(module)
        if factory is None:
            factory = factories[module] = StateFactory(module)
        kwargs = {}
        for key, value in entry["kwargs"].items():
            if key in REQUISITE_KEYS and value is not None:
                value = requisite_value(value)
            kwargs[key] = value
        getattr(factory, function)(entry["id"], **kwargs)


emit(build_plan({
    # The renderer's pillar mapping, not pillar.get: Salt 3008's pillar.get
    # masks values when called from Pyobjects.
    "appsvc": traverse_dict_and_list(__pillar__, "appsvc", {}),
    "pillar_lookup": pillar_lookup,
    "grains": {"id": grains("id"), "osarch": grains("osarch"), "kernel": grains("kernel"),
               "cpuarch": grains("cpuarch")},
    "load_file": get_salt_file,
    "log": log,
}))
