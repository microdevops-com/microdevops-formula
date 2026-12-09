# vim: set ft=python:

import json

from salt://appsvc/blocks/script.py import run_script

# One state per management API endpoint (lib/rabbitmq.py:rabbitmq_endpoints
# merges the declarations of every instance). An independent block: no
# requisite goes in or out, build_plan emits it before every instance. The
# helper (files/scripts/appsvc_rabbitmq) reads the broker once and makes only
# the calls that are needed. The declared state, passwords included, travels on
# stdin only: nothing secret is in the arguments, the state ID or the output.

SCRIPT = "appsvc_rabbitmq/appsvc_rabbitmq.py"


def rabbitmq(plan, endpoints):
    """Add one cmd.script state per endpoint of `endpoints` (the list
    rabbitmq_endpoints returns, already sorted) and return their refs."""
    refs = []
    for endpoint in endpoints:
        run_script(plan, endpoint["id"], SCRIPT, "apply",
                   stdin=json.dumps(endpoint["payload"], sort_keys=True), stdin_raw_newlines=True,
                   output_loglevel="quiet")
        refs.append(("cmd", endpoint["id"]))
    return refs
