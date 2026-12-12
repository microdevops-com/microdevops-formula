"""lib/rabbitmq.py: validation of one instance's block and the cross-instance merge."""

import copy
import json

import pytest

from appsvc_lib.rabbitmq import (ENDPOINT_KEYS, _check_url, RABBITMQ_KEYS, USER_KEYS, VHOST_KEYS, endpoint_id,
                                 rabbitmq_endpoints, rabbitmq_plan)

URL = "http://127.0.0.1:15672"
PW = "sentinel-user-pw"
ADMIN_PW = "sentinel-admin-pw"
ALL = [".*", ".*", ".*"]
DEFAULTS = {"api_url": URL, "api_user": "admin", "api_password": ADMIN_PW}


def block(**kwargs):
    return dict({"defaults": dict(DEFAULTS)}, **kwargs)


APP = {"password": PW, "tags": ["management"], "vhosts": {"app_jobs": ALL}}


def plan(section, instance="shop"):
    return rabbitmq_plan(copy.deepcopy(section), instance)


def one(section, instance="shop"):
    endpoints = plan(section, instance)
    assert len(endpoints) == 1
    return endpoints[0]


def merged(plans, selected=None, blocks=None):
    plans = {name: plan(section, name) for name, section in plans.items()}
    return rabbitmq_endpoints(plans, set(selected if selected is not None else plans), blocks)


def error(section, **kwargs):
    with pytest.raises(ValueError) as exc:
        plan(section, **kwargs)
    assert PW not in str(exc.value) and ADMIN_PW not in str(exc.value)
    return str(exc.value)


# ── keys ──────────────────────────────────────────────────────────────────────

def test_key_tuples():
    assert RABBITMQ_KEYS == ("manage", "defaults", "users", "vhosts")
    assert ENDPOINT_KEYS == ("api_url", "api_user", "api_password")
    assert set(USER_KEYS) == {"password", "tags", "vhosts", "perms", "absent"} | set(ENDPOINT_KEYS)
    assert set(VHOST_KEYS) == {"absent"} | set(ENDPOINT_KEYS)


def test_no_block_or_no_entries_plan_nothing():
    assert plan(None) == [] and plan({}) == [] and plan({"manage": True}) == []
    assert plan({"users": {}, "vhosts": None}) == []


def test_manage_false_contributes_nothing_and_needs_no_credentials():
    assert plan({"manage": False, "users": {"app": dict(APP)}}) == []
    assert plan({"manage": False, "users": {"app": {"bogus": 1}}}) == []


@pytest.mark.parametrize("manage", ["yes", 1, None])
def test_manage_must_be_a_bool(manage):
    assert "`manage` must be true or false" in error({"manage": manage})


def test_block_must_be_a_mapping():
    assert "rabbitmq: must be a mapping" in error([])


@pytest.mark.parametrize("section, where", [
    ({"extra": 1}, "rabbitmq: unknown key"),
    (block(defaults={"api_url": URL, "password": "x"}), "rabbitmq:defaults: unknown key.*password"),
    (block(users={"app": dict(APP, bogus=1)}), "rabbitmq:users:app: unknown key.*bogus"),
    (block(vhosts={"v": {"tags": []}}), "rabbitmq:vhosts:v: unknown key.*tags"),
])
def test_unknown_keys_fail_everywhere(section, where):
    with pytest.raises(ValueError, match=where):
        plan(section)


@pytest.mark.parametrize("section, kind", [
    (block(users={1: dict(APP)}), "int"),
    (block(users={True: dict(APP)}), "bool"),
    (block(vhosts={2: None}), "int"),
    (block(users={"app": dict(APP, vhosts={3: ALL})}), "int"),
    (block(users={"app": dict(APP, perms={4: ALL})}), "int"),
])
def test_numeric_map_keys_say_to_quote(section, kind):
    message = error(section)
    assert "quote it" in message and kind in message


@pytest.mark.parametrize("section", [
    block(users={"": dict(APP)}),
    block(vhosts={"": None}),
    block(users={"app": dict(APP, vhosts={"": ALL})}),
    block(users={"app": dict(APP, vhosts=None, perms={"": ALL})}),
])
def test_empty_map_keys_fail(section):
    assert "non-empty string" in error(section)


# ── endpoints ─────────────────────────────────────────────────────────────────

def test_defaults_merge_under_each_entry_and_entry_wins():
    endpoints = plan(block(users={"app": dict(APP), "other": dict(APP, api_url="http://mq:15673", api_user="root")},
                           vhosts={"shared": None}))
    by_url = {e["url"]: e for e in endpoints}
    assert set(by_url) == {URL, "http://mq:15673"}
    assert (by_url[URL]["api_user"], by_url[URL]["api_password"]) == ("admin", ADMIN_PW)
    assert (by_url["http://mq:15673"]["api_user"], by_url["http://mq:15673"]["api_password"]) == ("root", ADMIN_PW)
    assert [v for v, _ in by_url[URL]["vhosts"]] == ["app_jobs", "shared"]


def test_a_users_vhosts_and_perms_use_the_users_endpoint():
    endpoints = plan(block(users={"app": dict(APP, api_url="http://mq:15673", perms={"p": ALL})}))
    assert len(endpoints) == 1 and endpoints[0]["url"] == "http://mq:15673"
    assert {v for v, _ in endpoints[0]["vhosts"]} == {"app_jobs"}
    assert {(u, v) for u, v, _ in endpoints[0]["grants"]} == {("app", "app_jobs"), ("app", "p")}


@pytest.mark.parametrize("key", ENDPOINT_KEYS)
@pytest.mark.parametrize("entry", ["users", "vhosts"])
def test_each_endpoint_field_is_required_after_the_merge(key, entry):
    defaults = {k: v for k, v in DEFAULTS.items() if k != key}
    entries = {"users": {"app": dict(APP)}, "vhosts": {"v": None}}
    message = error({"defaults": defaults, entry: entries[entry]})
    assert key in message and "rabbitmq:{}:".format(entry) in message


def test_endpoint_fields_are_required_for_absent_entries_too():
    assert "api_url is required" in error({"users": {"old": {"absent": True}}})
    assert "api_url is required" in error({"vhosts": {"legacy": {"absent": True}}})


@pytest.mark.parametrize("key", ENDPOINT_KEYS)
@pytest.mark.parametrize("value", ["", 5, None, ["x"]])
def test_endpoint_fields_must_be_non_empty_strings(key, value):
    section = block(vhosts={"v": {key: value}})
    with pytest.raises(ValueError, match=key):
        plan(section)


@pytest.mark.parametrize("url", [
    "mq:15672", "ftp://mq:15672", "http://mq", "https://mq", "http://mq:80", "http://:15672",
    "http://u:p@mq:15672", "http://u@mq:15672", "http://mq:15672?x=1", "http://mq:15672#f",
    "http://mq:15672/?", "http://mq: 15672", "http://mq:99999", "http://mq:0", "http://mq:abc",
])
def test_bad_api_urls_fail(url):
    # http://mq:80 is valid (explicit port): only the ones that lack one or are malformed fail
    if url == "http://mq:80":
        assert one(block(vhosts={"v": {"api_url": url}}))["id"] == "appsvc_rabbitmq_mq_80"
        return
    message = error(block(vhosts={"v": {"api_url": url}}))
    assert "api_url" in message and "rabbitmq:vhosts:v" in message


def test_explicit_default_port_is_accepted_and_a_path_is_kept():
    endpoint = one(block(vhosts={"v": {"api_url": "https://proxy.example.com:443/team-a"}}))
    assert endpoint["url"] == "https://proxy.example.com:443/team-a"
    assert endpoint["id"] == "appsvc_rabbitmq_proxy.example.com_443"


@pytest.mark.parametrize("url, state_id", [
    ("http://127.0.0.1:15672", "appsvc_rabbitmq_127.0.0.1_15672"),
    ("http://MQ.Example.com:15672", "appsvc_rabbitmq_mq.example.com_15672"),
    ("http://[::1]:15672", "appsvc_rabbitmq___1_15672"),
    ("https://mq_1:5671/x", "appsvc_rabbitmq_mq_1_5671"),
])
def test_endpoint_id(url, state_id):
    assert endpoint_id(url) == state_id
    assert one(block(vhosts={"v": {"api_url": url}}))["id"] == state_id


def test_one_endpoint_per_distinct_url_and_login():
    endpoints = plan(block(users={"a": dict(APP), "b": dict(APP, api_password="other")}))
    assert [e["api_password"] for e in endpoints] == [ADMIN_PW, "other"]


# ── users ─────────────────────────────────────────────────────────────────────

def test_present_user_is_planned_with_sorted_tag_set_and_grants():
    endpoint = one(block(users={"app": dict(APP, tags=["monitoring", "management", "management"],
                                            perms={"shared": ["^$", "^app\\.", ""]})},
                         vhosts={"shared": {}}))
    assert endpoint["users"] == [("app", {"absent": False, "password": PW, "tags": ["management", "monitoring"]})]
    assert endpoint["vhosts"] == [("app_jobs", "present"), ("shared", "present")]
    assert endpoint["grants"] == [("app", "app_jobs", tuple(ALL)), ("app", "shared", ("^$", "^app\\.", ""))]


def test_tags_default_to_empty():
    endpoint = one(block(users={"app": {"password": PW}}))
    assert endpoint["users"][0][1]["tags"] == []


@pytest.mark.parametrize("password", [None, "", 5, ["x"]])
def test_password_is_required_for_a_present_user(password):
    entry = {"password": password} if password is not None else {}
    assert "rabbitmq:users:app: password is required" in error(block(users={"app": entry}))


@pytest.mark.parametrize("tags", ["management", [""], [1], {"a": 1}, None])
def test_tags_must_be_a_list_of_non_empty_strings(tags):
    assert "rabbitmq:users:app: tags must be a list" in error(block(users={"app": dict(APP, tags=tags)}))


@pytest.mark.parametrize("absent", ["true", 1, None])
def test_absent_must_be_a_bool(absent):
    assert "`absent` must be true or false" in error(block(users={"app": {"absent": absent}}))
    assert "`absent` must be true or false" in error(block(vhosts={"v": {"absent": absent}}))


def test_absent_user_is_planned():
    assert one(block(users={"old": {"absent": True}}))["users"] == [("old", {"absent": True})]


def test_absent_false_is_a_present_user():
    assert one(block(users={"app": dict(APP, absent=False)}))["users"][0][1]["absent"] is False


@pytest.mark.parametrize("extra", [{"password": PW}, {"tags": []}, {"vhosts": {"v": ALL}}, {"perms": {"v": ALL}}])
def test_absent_user_with_account_fields_fails(extra):
    message = error(block(users={"old": dict(extra, absent=True)}))
    assert "rabbitmq:users:old" in message and "absent: true cannot be combined" in message


def test_absent_on_the_default_vhost_fails():
    assert "\"/\" cannot be absent" in error(block(vhosts={"/": {"absent": True}}))
    assert one(block(vhosts={"/": None}))["vhosts"] == [("/", "present")]


@pytest.mark.parametrize("triple", [
    [".*", ".*"], [".*", ".*", ".*", ".*"], ".*", None, {"configure": ".*"}, [".*", ".*", 1], [".*", None, ".*"], ("a",)])
@pytest.mark.parametrize("key", ["vhosts", "perms"])
def test_a_permission_is_exactly_three_strings(triple, key):
    entry = {"password": PW, key: {"v": triple}}
    message = error(block(users={"app": entry}, vhosts={"v": None}))
    assert "rabbitmq:users:app:{}:v".format(key) in message and "exactly three strings" in message


def test_empty_strings_are_valid_permissions():
    assert one(block(users={"app": dict(APP, vhosts={"v": ["", "", ""]})}))["grants"] == [("app", "v", ("", "", ""))]


def test_one_vhost_in_vhosts_and_perms_of_one_user_fails_even_when_equal():
    message = error(block(users={"app": dict(APP, perms={"app_jobs": ALL})}))
    assert "'app_jobs' in both vhosts and perms" in message


@pytest.mark.parametrize("entry", [{"password": PW}, {"absent": True}])
def test_a_user_named_like_its_api_user_fails(entry):
    message = error(block(users={"admin": entry}))
    assert "rabbitmq:users:admin" in message and "does not manage the login it uses" in message


def test_the_api_user_check_uses_the_effective_endpoint():
    assert one(block(users={"admin": dict(APP, api_user="root")}))["users"][0][0] == "admin"
    assert "login it uses" in error(block(users={"root": dict(APP, api_user="root")}))


@pytest.mark.parametrize("section", [block(users=[]), block(vhosts=[]), {"defaults": []}, block(users={"a": []})])
def test_sections_must_be_mappings(section):
    with pytest.raises(ValueError, match="must be a mapping"):
        plan(section)


def test_null_vhost_and_user_perms_sections_are_empty():
    endpoint = one(block(users={"app": dict(APP, vhosts=None, perms=None)}, vhosts={"v": None, "w": {}}))
    assert endpoint["vhosts"] == [("v", "present"), ("w", "present")]


# ── merge across instances ────────────────────────────────────────────────────

def shop(**kwargs):
    return block(users={"app": dict(APP)}, **kwargs)


def merge_error(plans, **kwargs):
    with pytest.raises(ValueError) as exc:
        merged(plans, **kwargs)
    message = str(exc.value)
    for secret in (PW, ADMIN_PW, "sentinel-other"):
        assert secret not in message
    return message


def test_identical_declarations_from_two_instances_are_fine():
    out = merged({"shop": shop(), "blog": shop()})
    assert [e["id"] for e in out] == ["appsvc_rabbitmq_127.0.0.1_15672"]
    payload = out[0]["payload"]
    assert payload["users"] == {"app": {"absent": False, "password": PW, "tags": ["management"]}}
    assert payload["vhosts"] == {"app_jobs": "present"}
    assert payload["permissions"] == [{"user": "app", "vhost": "app_jobs",
                                       "configure": ".*", "write": ".*", "read": ".*"}]
    assert payload["api"] == {"url": URL, "user": "admin", "password": ADMIN_PW}


def test_two_endpoints_make_two_payloads_sorted_by_state_id():
    out = merged({"shop": block(users={"a": dict(APP, api_url="http://zz:15672"), "b": dict(APP, api_url="http://aa:15672",
                                                                                      vhosts={"b_jobs": ALL})})})
    assert [e["id"] for e in out] == ["appsvc_rabbitmq_aa_15672", "appsvc_rabbitmq_zz_15672"]


def test_different_credentials_for_one_url_fail_naming_both_instances():
    message = merge_error({"shop": shop(), "blog": block(defaults=dict(DEFAULTS, api_password="sentinel-other"),
                                                         users={"x": dict(APP)})})
    assert "shop" in message and "blog" in message and "api_user or api_password" in message
    message = merge_error({"shop": shop(), "blog": block(defaults=dict(DEFAULTS, api_user="root"),
                                                         users={"x": dict(APP)})})
    assert "shop" in message and "blog" in message


def test_one_instance_with_two_logins_for_a_url_fails_too():
    section = block(users={"a": dict(APP), "b": dict(APP, api_password="sentinel-other")})
    assert "api_user or api_password differs" in merge_error({"shop": section})


@pytest.mark.parametrize("second", ["http://127.0.0.1:15672/", "http://127.0.0.1:15672/team-b"])
def test_two_urls_with_one_host_and_port_fail_naming_both_urls_and_instances(second):
    other = block(defaults=dict(DEFAULTS, api_url=second), users={"x": dict(APP)})
    message = merge_error({"shop": shop(), "blog": other})
    assert "share one host and port" in message and "shop" in message and "blog" in message
    assert second in message and "appsvc_rabbitmq_127.0.0.1_15672" in message


def test_the_same_host_port_with_another_url_in_one_instance_fails():
    section = block(users={"a": dict(APP), "b": dict(APP, api_url="http://127.0.0.1:15672/x")})
    assert "share one host and port" in merge_error({"shop": section})


def test_vhost_present_in_one_and_absent_in_another_fails():
    message = merge_error({"shop": shop(), "blog": block(vhosts={"app_jobs": {"absent": True}})})
    assert "vhost 'app_jobs'" in message and "present in instance shop" in message and "absent in instance blog" in message


def test_vhost_present_and_absent_in_one_instance_fails():
    section = block(users={"app": dict(APP)}, vhosts={"app_jobs": {"absent": True}})
    assert "vhost 'app_jobs' is present in instance shop and absent in instance shop" in merge_error({"shop": section})


def test_a_grant_on_an_absent_vhost_fails():
    section = block(users={"app": {"password": PW, "perms": {"gone": ALL}}}, vhosts={"gone": {"absent": True}})
    message = merge_error({"shop": section})
    assert "vhost 'gone'" in message and "no instance declares" in message


@pytest.mark.parametrize("change, what", [
    (lambda e: dict(e, password="sentinel-other"), "password"),
    (lambda e: dict(e, tags=["monitoring"]), "tags"),
])
def test_account_differences_fail_without_values(change, what):
    other = block(users={"app": change(dict(APP))})
    message = merge_error({"shop": shop(), "blog": other})
    assert "user 'app': {} differs between instances blog, shop".format(what) in message


def test_present_and_absent_account_fails():
    message = merge_error({"shop": shop(), "blog": block(users={"app": {"absent": True}})})
    assert "user 'app': absent differs between" in message


def test_tag_order_is_not_a_difference():
    other = block(users={"app": dict(APP, tags=["management"])})
    assert merged({"shop": shop(), "blog": other})


def test_one_account_with_different_grants_from_two_instances_is_fine():
    first = block(users={"app": {"password": PW, "tags": ["management"], "vhosts": {"one": ALL}}})
    second = block(users={"app": {"password": PW, "tags": ["management"], "vhosts": {"two": ["", "", ".*"]}}})
    out = merged({"shop": first, "blog": second})
    assert [p["vhost"] for p in out[0]["payload"]["permissions"]] == ["one", "two"]
    assert out[0]["payload"]["vhosts"] == {"one": "present", "two": "present"}
    assert list(out[0]["payload"]["users"]) == ["app"]


def test_two_triples_for_one_user_and_vhost_fail():
    other = block(users={"app": dict(APP, vhosts={"app_jobs": ["", "", ".*"]})})
    message = merge_error({"shop": shop(), "blog": other})
    assert "permission of user 'app' on vhost 'app_jobs' differs between instances blog, shop" in message


def test_a_grant_on_an_undeclared_vhost_fails():
    section = block(users={"rep": {"password": PW, "perms": {"nowhere": ALL}}})
    message = merge_error({"shop": section})
    assert "vhost 'nowhere'" in message and "instance shop" in message


def test_a_grant_may_use_a_vhost_declared_by_another_instance_or_the_top_level_or_slash():
    reporting = block(users={"rep": {"password": PW, "perms": {"app_jobs": ["^$", "^$", ".*"], "shared": ALL, "/": ALL}}})
    declarer = block(users={"app": dict(APP)}, vhosts={"shared": None, "/": {}})
    out = merged({"report": reporting, "shop": declarer})
    assert [(p["user"], p["vhost"]) for p in out[0]["payload"]["permissions"]] == [
        ("app", "app_jobs"), ("rep", "/"), ("rep", "app_jobs"), ("rep", "shared")]


def test_a_vhost_declared_on_another_endpoint_does_not_count():
    section = block(users={"rep": {"password": PW, "perms": {"v": ALL}}},
                    vhosts={"v": {"api_url": "http://other:15672"}})
    assert "vhost 'v'" in merge_error({"shop": section})


def test_grants_on_a_vhost_of_a_non_selected_instance_pass_but_the_vhost_is_not_in_the_payload():
    reporting = block(users={"rep": {"password": PW, "perms": {"app_jobs": ALL}}})
    out = merged({"report": reporting, "shop": shop()}, selected={"report"})
    payload = out[0]["payload"]
    assert payload["vhosts"] == {} and list(payload["users"]) == ["rep"]
    assert [p["vhost"] for p in payload["permissions"]] == ["app_jobs"]


def test_conflicts_with_a_non_selected_instance_still_fail():
    other = block(users={"app": dict(APP, password="sentinel-other")})
    with pytest.raises(ValueError, match="password differs"):
        merged({"shop": shop(), "blog": other}, selected={"shop"})


def test_only_selected_instances_reach_the_payload_and_empty_endpoints_are_dropped():
    blog = block(defaults=dict(DEFAULTS, api_url="http://other:15672"), users={"b": dict(APP, vhosts={"bj": ALL})})
    out = merged({"shop": shop(), "blog": blog}, selected={"shop"})
    assert [e["id"] for e in out] == ["appsvc_rabbitmq_127.0.0.1_15672"]
    assert merged({"shop": shop(), "blog": blog}, selected=set()) == []


@pytest.mark.parametrize("blocks, emitted", [(None, True), ({"rabbitmq"}, True), ({"cron", "rabbitmq"}, True),
                                             ({"docker"}, False), ({"cron"}, False), (set(), False)])
def test_nothing_is_emitted_unless_the_block_is_selected(blocks, emitted):
    assert bool(merged({"shop": shop()}, blocks=blocks)) is emitted


def test_conflicts_fail_even_when_the_block_is_filtered_out():
    other = block(users={"app": dict(APP, password="sentinel-other")})
    with pytest.raises(ValueError, match="password differs"):
        merged({"shop": shop(), "blog": other}, blocks={"docker"})


def test_payload_is_stable_under_reordered_pillar():
    forward = block(users={"a": dict(APP, vhosts={"x": ALL, "y": ALL}), "b": dict(APP, vhosts={"z": ALL})},
                    vhosts={"m": None, "n": {"absent": True}})
    backward = block(users={"b": dict(APP, vhosts={"z": ALL}), "a": dict(APP, vhosts={"y": ALL, "x": ALL})},
                     vhosts={"n": {"absent": True}, "m": None})
    first = merged({"shop": forward, "blog": backward})
    second = merged({"blog": backward, "shop": forward})
    third = merged({"blog": forward, "shop": backward})
    dump = lambda out: json.dumps(out, sort_keys=False)       # key order counts too
    assert dump(first) == dump(second) == dump(third)
    payload = first[0]["payload"]
    assert list(payload["users"]) == ["a", "b"] and list(payload["vhosts"]) == ["m", "n", "x", "y", "z"]
    assert [(p["user"], p["vhost"]) for p in payload["permissions"]] == [("a", "x"), ("a", "y"), ("b", "z")]


def test_api_url_errors_hide_credentials():
    # Render errors land in Salt's output.
    for url in ("http://u:s3cret@mq:15672", "http://u:s3cret@mq:x", "ftp://u:s3cret@mq:1"):
        with pytest.raises(ValueError) as exc:
            _check_url("rabbitmq", url)
        assert "s3cret" not in str(exc.value) and "***@mq" in str(exc.value)
