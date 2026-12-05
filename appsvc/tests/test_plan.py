import pytest

from appsvc_lib.plan import Plan, normalize, requisite_value


def test_add_returns_the_ref_and_keeps_order_and_kwarg_order():
    plan = Plan()
    assert plan.add("file.managed", "b", name="/b", mode="644") == ("file", "b")
    plan.add("cmd.run", "a", name="true", require=[("file", "b")])
    assert [(s["state"], s["id"]) for s in plan.states] == [("file.managed", "b"), ("cmd.run", "a")]
    assert list(plan.states[0]["kwargs"]) == ["name", "mode"]


def test_duplicate_id_is_per_module():
    plan = Plan()
    plan.add("file.managed", "x")
    plan.add("cmd.run", "x")            # same id, other module: fine
    with pytest.raises(ValueError, match="duplicate state file.directory x"):
        plan.add("file.directory", "x")


def test_normalize_turns_refs_into_dicts_in_requisites_only():
    plan = Plan()
    plan.add("file.managed", "f", name="/f")
    plan.add("cmd.run", "c", name="true", require=[("file", "f")], onchanges_any=[("file", "f")],
             unless=["a", "b"], env={"K": "v"})
    assert normalize(plan.states) == [
        ["file", "managed", "f", {"name": "/f"}],
        ["cmd", "run", "c", {"name": "true", "require": [{"file": "f"}], "onchanges_any": [{"file": "f"}],
                             "unless": ["a", "b"], "env": {"K": "v"}}]]
    assert list(normalize(plan.states)[1][3]) == ["name", "require", "onchanges_any", "unless", "env"]


def test_requisite_value_passes_non_refs_through():
    assert requisite_value([("git", "x"), {"cmd": "y"}]) == [{"git": "x"}, {"cmd": "y"}]
