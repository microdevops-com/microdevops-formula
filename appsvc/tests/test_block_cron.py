from collections import OrderedDict

import pytest

from appsvc_blocks.cron import (
    CRON_SPECIALS,
    cron_identifier,
    cron_schedule_kwargs,
    normalize_cron,
)


def test_cron_identifier():
    assert cron_identifier("crm", "session_clean") == "appsvc_crm_session_clean"


def test_cron_schedule_kwargs_five_fields_and_special():
    assert cron_schedule_kwargs("0 * * * *") == {
        "minute": "0", "hour": "*", "daymonth": "*", "month": "*", "dayweek": "*"}
    assert cron_schedule_kwargs("*/5  1-3 * * 1,2") == {
        "minute": "*/5", "hour": "1-3", "daymonth": "*", "month": "*", "dayweek": "1,2"}
    assert cron_schedule_kwargs("@daily") == {"special": "@daily"}
    assert cron_schedule_kwargs("@reboot") == {"special": "@reboot"}


@pytest.mark.parametrize("schedule", ["daily", "* * * *", "* * * * * *", "", "@bogus", "@daily x", None])
def test_cron_schedule_kwargs_raises(schedule):
    with pytest.raises(ValueError, match="cron schedule"):
        cron_schedule_kwargs(schedule)


def test_normalize_cron_present_defaults_and_options():
    result = normalize_cron(OrderedDict([
        ("clean", {"schedule": "0 * * * *", "cmd": "find x", "user": "root"}),
        ("job", {"schedule": "@daily", "cmd": "run", "comment": "hi", "disabled": True}),
    ]), "crm", "releaser")
    assert [(k, f) for k, f, _ in result] == [("clean", "present"), ("job", "present")]
    assert result[0][2] == {"name": "find x", "user": "root", "identifier": "appsvc_crm_clean",
                            "minute": "0", "hour": "*", "daymonth": "*", "month": "*", "dayweek": "*"}
    assert result[1][2] == {"name": "run", "user": "releaser", "identifier": "appsvc_crm_job",
                            "special": "@daily", "comment": "hi", "commented": True}


def test_normalize_cron_absent_needs_no_cmd_or_schedule():
    result = normalize_cron({"old": {"absent": True}, "old2": {"absent": True, "cmd": "x"}}, "crm", "u")
    for key, cmd in (("old", None), ("old2", "x")):
        variants = [kwargs for state_key, fn, kwargs in result if fn == "absent"
                    and kwargs["identifier"] == "appsvc_crm_" + key]
        assert {variant.get("special") for variant in variants} == {None, *CRON_SPECIALS}
        assert all(variant.get("name") == cmd and variant["user"] == "u" for variant in variants)


def test_normalize_cron_absent_uses_explicit_schedule():
    result = normalize_cron({"old": {"absent": True, "schedule": "@daily"}}, "crm", "u")
    assert result == [("old", "absent", {"user": "u", "identifier": "appsvc_crm_old", "special": "@daily"})]


@pytest.mark.parametrize("cron,match", [
    ({"a": {"schedule": "@daily"}}, "cmd"),
    ({"a": {"cmd": "x"}}, "schedule"),
    ({"a": {"cmd": "x", "schedule": "@daily", "when": 1}}, "when"),
    ({"a": {"cmd": "x", "schedule": "nope"}}, "cron schedule"),
    ({"bad key": {"cmd": "x", "schedule": "@daily"}}, "invalid key"),
    ({"a": "x"}, "mapping"),
    (["x"], "keyed map"),
])
def test_normalize_cron_raises(cron, match):
    with pytest.raises(ValueError, match=match):
        normalize_cron(cron, "crm", "u")


def test_normalize_cron_empty():
    assert normalize_cron(None, "crm", "u") == []
