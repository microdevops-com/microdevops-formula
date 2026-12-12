from collections import OrderedDict

import pytest

from appsvc_lib.systemd import (
    check_unit_names,
    systemd_plan,
)


# ── systemd units ────────────────────────────────────────────────────────────

SD_DEFAULTS = {"name": "appsvc_crm_{unit}",
               "Unit": {"Description": "appsvc: crm ({unit_name})"},
               "Service": {"Type": "simple", "Restart": "on-failure"}}


def _sd(units, **extra):
    return dict({"defaults": SD_DEFAULTS, "units": units}, **extra)


def test_systemd_plan_names_and_merge_with_defaults():
    plan = systemd_plan(_sd({
        "main": {"name": "appsvc_crm", "Service": {"ExecStart": "/bin/main"}},
        "consumer": {"Service": {"ExecStart": "/bin/consume {unit}", "Restart": "always"}},
        "custom": {"name": "crm-worker.service", "Service": {"ExecStart": "/bin/w"}},
    }), "crm")
    assert [(u["key"], u["name"], u["path"]) for u in plan] == [
        ("main", "appsvc_crm", "/etc/systemd/system/appsvc_crm.service"),
        ("consumer", "appsvc_crm_consumer", "/etc/systemd/system/appsvc_crm_consumer.service"),
        ("custom", "crm-worker", "/etc/systemd/system/crm-worker.service")]
    consumer = plan[1]["sections"]
    assert consumer["Unit"] == {"Description": "appsvc: crm (appsvc_crm_consumer)"}
    assert consumer["Service"] == {"Type": "simple", "Restart": "always", "ExecStart": "/bin/consume consumer"}
    assert list(consumer) == ["Unit", "Service"]  # fixed section order, empty ones dropped


def test_systemd_plan_empty_or_unmanaged():
    assert systemd_plan(None, "crm") == []
    assert systemd_plan({"defaults": SD_DEFAULTS}, "crm") == []
    assert systemd_plan(_sd({"main": {}}, manage=False), "crm") == []


def test_systemd_plan_delete_needs_no_execstart():
    [unit] = systemd_plan(_sd({"old": {"delete": True}}), "crm")
    assert unit["delete"] is True and unit["name"] == "appsvc_crm_old"


@pytest.mark.parametrize("units,match", [
    ({"main": {}}, "ExecStart is missing"),
    ({"main": {"Service": {"ExecStart": "  "}}}, "ExecStart is missing"),
    ({"main": {"Service": {"ExecStart": []}}}, "ExecStart is missing"),
    ({"main": {"delete": "yes"}}, "`delete` must be true or false"),
    ({"main": {"bogus": 1, "Service": {"ExecStart": "x"}}}, "unknown key"),
    ({"a b": {"Service": {"ExecStart": "x"}}}, "invalid key"),
    ({"main": {"name": "x.timer", "Service": {"ExecStart": "x"}}}, "only .service"),
    ({"main": {"name": "a/b", "Service": {"ExecStart": "x"}}}, "invalid unit `name`"),
    ({"main": {"name": "app_{nope}", "Service": {"ExecStart": "x"}}}, "unresolved placeholder"),
    ({"main": {"name": "x@1", "Service": {"ExecStart": "x"}}}, "invalid unit `name`"),
    ({"main": {"name": "nginx", "delete": True}}, "distro service"),
    ({"main": {"name": "php8.3-fpm.service", "Service": {"ExecStart": "x"}}}, "distro service"),
    ({"main": {"Service": "x"}}, "Service must be a mapping"),
    ({"main": {"settle": -1, "Service": {"ExecStart": "x"}}}, "`settle` must be 0..300"),
    ({"main": {"settle": "5", "Service": {"ExecStart": "x"}}}, "`settle` must be 0..300"),
    ({"main": {"settle": True, "Service": {"ExecStart": "x"}}}, "`settle` must be 0..300"),
    ({"a": {"name": "same", "Service": {"ExecStart": "x"}},
      "b": {"name": "same.service", "delete": True}}, "both name unit same.service"),
    (["main"], "keyed map"),
    ({"main": {"Service": {"ExecStart": "x", "Type": "oneshot"}}}, "needs Service.RemainAfterExit"),
    ({"main": {"Service": {"ExecStart": "x", "Type": "oneshot", "RemainAfterExit": "no"}}},
     "needs Service.RemainAfterExit"),
])
def test_systemd_plan_fails_loud(units, match):
    with pytest.raises(ValueError, match=match):
        systemd_plan(_sd(units), "crm")


@pytest.mark.parametrize("remain", ["yes", True, "true", "on", "1"])
def test_oneshot_with_remain_after_exit_is_accepted(remain):
    # Without it the unit is inactive after its run and every
    # apply would start it again.
    [unit] = systemd_plan(_sd({"main": {"Service": {"ExecStart": "x", "Type": "oneshot",
                                                     "RemainAfterExit": remain}}}), "crm")
    assert unit["sections"]["Service"]["Type"] == "oneshot"


def test_systemd_plan_rejects_unknown_top_level_and_defaults_keys():
    with pytest.raises(ValueError, match="unknown key"):
        systemd_plan({"units": {}, "Service": {}}, "crm")
    with pytest.raises(ValueError, match="unknown key"):
        systemd_plan({"defaults": {"delete": True}, "units": {}}, "crm")
    with pytest.raises(ValueError, match="`name` must be a non-empty string"):
        systemd_plan({"units": {"main": {"Service": {"ExecStart": "x"}}}}, "crm")


def test_check_unit_names_across_instances():
    unit = lambda key, name: {"key": key, "name": name}
    check_unit_names({"a": [unit("main", "appsvc_a")], "b": [unit("main", "appsvc_b")], "c": []})
    with pytest.raises(ValueError, match=r"consumer.service <- a:consumer, b:worker"):
        check_unit_names({"a": [unit("consumer", "consumer")], "b": [unit("worker", "consumer")]})


# ── scope: user ───────────────────────────────────────────────────────────────

ALICE = {"name": "alice", "group": "alice"}
USER_UNIT = {"scope": "user", "Service": {"ExecStart": "/bin/x"}, "Install": {"WantedBy": "default.target"}}


def test_user_scope_plan_and_path():
    [unit] = systemd_plan(_sd({"main": USER_UNIT}), "crm", ALICE)
    assert (unit["scope"], unit["user"]) == ("user", "alice")
    assert unit["path"] == "/home/alice/.config/systemd/user/appsvc_crm_main.service"
    [unit] = systemd_plan(_sd({"main": USER_UNIT}), "crm", {"name": "alice", "home": "/srv/a"})
    assert unit["path"] == "/srv/a/.config/systemd/user/appsvc_crm_main.service"


def test_system_scope_is_default():
    [unit] = systemd_plan(_sd({"main": {"Service": {"ExecStart": "/bin/x"}}}), "crm", ALICE)
    assert (unit["scope"], unit["user"], unit["path"]) == (
        "system", None, "/etc/systemd/system/appsvc_crm_main.service")


def test_scope_from_defaults():
    plan = systemd_plan({"defaults": dict(SD_DEFAULTS, scope="user", Install={"WantedBy": "default.target"}),
                         "units": {"main": {"Service": {"ExecStart": "/bin/x"}}}}, "crm", ALICE)
    assert plan[0]["scope"] == "user"


def _user(**over):
    return dict(USER_UNIT, **over)


@pytest.mark.parametrize("unit,user,match", [
    (_user(scope="systemwide"), ALICE, "`scope` must be"),
    (_user(), {"name": "root"}, "non-root instance user"),
    (_user(), None, "non-root instance user"),
    (_user(Service={"ExecStart": "x", "User": "alice"}), ALICE, "Service.User is meaningless"),
    (_user(Service={"ExecStart": "x", "Group": "alice"}), ALICE, "Service.Group is meaningless"),
    (_user(Install={"WantedBy": "multi-user.target"}), ALICE, "default.target"),
    (_user(Install={"WantedBy": ["default.target", "multi-user.target"]}), ALICE, "default.target"),
])
def test_user_scope_rejections(unit, user, match):
    with pytest.raises(ValueError, match=match) as err:
        systemd_plan(_sd({"main": unit}), "crm", user)
    assert "systemd.units.main" in str(err.value)


def test_user_scope_skips_reserved_names():
    [unit] = systemd_plan(_sd({"main": _user(name="nginx")}), "crm", ALICE)
    assert unit["name"] == "nginx"


def test_check_unit_names_scopes_and_users():
    unit = lambda key, name, scope="system", user=None: {"key": key, "name": name, "scope": scope, "user": user}
    check_unit_names({"a": [unit("main", "appsvc_x")],
                      "b": [unit("main", "appsvc_x", "user", "alice")],
                      "c": [unit("main", "appsvc_x", "user", "bob")]})
    with pytest.raises(ValueError, match=r"user alice: appsvc_x.service <- b:main, c:main"):
        check_unit_names({"b": [unit("main", "appsvc_x", "user", "alice")],
                          "c": [unit("main", "appsvc_x", "user", "alice")]})


def test_settle_defaults_to_5_and_merges_like_other_keys():
    [unit] = systemd_plan(_sd({"main": {"Service": {"ExecStart": "x"}}}), "crm")
    assert unit["settle"] == 5 and "settle" not in unit["sections"]
    plan = systemd_plan(dict(_sd({"a": {"Service": {"ExecStart": "x"}},
                                  "b": {"settle": 30, "Service": {"ExecStart": "x"}}}),
                             defaults=dict(SD_DEFAULTS, settle=0)), "crm")
    assert [unit["settle"] for unit in plan] == [0, 30]


@pytest.mark.parametrize("value", [[], "", 0, False])
def test_falsy_wrong_types_are_not_an_empty_systemd(value):
    with pytest.raises(ValueError, match="systemd: must be a mapping"):
        systemd_plan(value, "crm")
    with pytest.raises(ValueError, match="systemd.units must be a keyed map"):
        systemd_plan({"units": value}, "crm")
    with pytest.raises(ValueError, match="systemd:defaults: must be a mapping"):
        systemd_plan({"defaults": value}, "crm")
    with pytest.raises(ValueError, match="systemd.units.main: must be a mapping"):
        systemd_plan({"units": {"main": value}}, "crm")


def test_null_systemd_sections_are_empty():
    assert systemd_plan({"defaults": None, "units": None}, "crm") == []


@pytest.mark.parametrize("name", ["example\n", "exa\nmple"])
def test_unit_name_rejects_line_breaks(name):
    with pytest.raises(ValueError, match="invalid unit `name`"):
        systemd_plan(_sd({"main": {"name": name, "Service": {"ExecStart": "/bin/x"}}}), "crm")


def test_delete_user_scope_unit_ignores_default_wanted_by_and_service_user():
    defaults = dict(SD_DEFAULTS, Service={"User": "app", "Group": "app"},
                    Install={"WantedBy": "multi-user.target"})
    [unit] = systemd_plan({"defaults": defaults, "units": {"old": {"scope": "user", "delete": True}}},
                          "crm", user={"name": "app"})
    assert unit["delete"] is True and unit["scope"] == "user"
    assert unit["path"] == "/home/app/.config/systemd/user/appsvc_crm_old.service"
