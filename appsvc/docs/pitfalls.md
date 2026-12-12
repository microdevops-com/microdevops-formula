# Pitfalls

Traps that pass every pytest run and break only under real Salt (or another
environment the tests don't model). Each entry: the rule, why, how it was
found. Read the entries for the area you touch; add one when a bug teaches a
new rule.

## Render (pyobjects)

### No identity across `salt://` imports

**Rule:** never compare by identity (`is`, `isinstance`, dict key by object)
an object that two `salt://` files each import. Pass it across instead: the
module that compares owns the object and hands it to whoever must return it
(`pillar_lookup(path, missing)` gets core's `PILLAR_MISSING` as an argument).
Values compared by equality (strings, numbers, tuples) are safe.

**Why:** pyobjects has no module cache. Every `from salt://x.py import y`
executes `x.py` again in fresh globals (`process_template` in
`salt/renderers/pyobjects.py`). `init.sls` importing `lib/core.py` and
`lib/build.py` importing `lib/core.py` get two different `object()`s, two
different classes of the same name. pytest imports through Python's module
cache, so there the two are one object and the bug is invisible.

**Found:** `when_pillar` with a missing key passed under Salt (the edge's
sentinel was not core's, and `object()` is truthy) while the Python plan
correctly skipped the instance. `tests/test_emit.py` now renders gated
instances through real Salt.
