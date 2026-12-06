# Plain Python, no Salt: the plan the blocks build and init.sls emits.
#
# A plan is an ordered list of state entries
#
#   {"state": "file.managed", "id": "appsvc_x_y", "kwargs": {...}}
#
# and a ref to a state is the tuple (module, id). Requisite kwargs hold lists
# of refs; the emitter in init.sls turns them into the {module: id} dicts Salt
# wants.

# Kwargs whose values are lists of refs.
REQUISITE_KEYS = ("require", "watch", "onchanges", "onchanges_any", "onfail",
                  "onfail_any", "prereq", "use", "listen", "require_any", "watch_any")


class Plan:
    """Ordered list of state entries; (module, id) unique."""

    def __init__(self):
        self.states = []
        self._seen = set()

    def add(self, state, state_id, **kwargs):
        """Append a state and return its ref, the tuple (module, id)."""
        module = state.split(".", 1)[0]
        if (module, state_id) in self._seen:
            raise ValueError("duplicate state {} {}".format(state, state_id))
        self._seen.add((module, state_id))
        self.states.append({"state": state, "id": state_id, "kwargs": kwargs})
        return (module, state_id)


def requisite_value(value):
    """A requisite kwarg with its refs as {module: id} dicts (anything that is
    not a ref passes through)."""
    return [{ref[0]: ref[1]} if isinstance(ref, tuple) else ref for ref in value]


def normalize(states):
    """The plan as [module, function, id, kwargs] lists with every requisite
    ref as {module: id} - for tests and the golden snapshots. Kwarg order is
    kept."""
    result = []
    for entry in states:
        module, function = entry["state"].split(".", 1)
        kwargs = {key: requisite_value(value) if key in REQUISITE_KEYS and value is not None else value
                  for key, value in entry["kwargs"].items()}
        result.append([module, function, entry["id"], kwargs])
    return result
