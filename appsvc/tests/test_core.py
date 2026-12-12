from collections import OrderedDict

import pytest

from appsvc_lib.core import (
    DEFAULT_STAGE,
    STAGES,
    minion_gate,
    pillar_gate,
    resolve_pillar_refs,
    append_at_path,
    check_dir_isolation,
    check_install_dir_set,
    check_no_install_dir_used,
    check_stage,
    check_svc_root_owned,
    check_map_key,
    collect_scrape_jobs,
    deep_format,
    dir_perms,
    expand,
    join_args,
    lift_dir_specs,
    merge,
    merge_args,
    merge_settings,
    check_layer_keys,
    check_vars,
    parse_filter,
    select_instances,
    sources_containing,
    selected_blocks,
    split_dir_perms,
    user_home,
)


# ── substitute ────────────────────────────────────────────────────────────────

def test_deep_format_recurses_into_nested_structures():
    value = {
        "name": "{instance}-server",
        "args": ["--listen={addr}", "--name={instance}"],
        "nested": {"path": "{install_dir}/bin/{instance}"},
        "untouched": 42,
    }
    result = deep_format(value, {"instance": "vl_main", "addr": "0.0.0.0:9428", "install_dir": "/opt/vl_main"})
    assert result == {
        "name": "vl_main-server",
        "args": ["--listen=0.0.0.0:9428", "--name=vl_main"],
        "nested": {"path": "/opt/vl_main/bin/vl_main"},
        "untouched": 42,
    }
    assert value["name"] == "{instance}-server"  # original untouched


def test_deep_format_leaves_unknown_placeholders_intact():
    result = deep_format({"path": "{install_dir}/{unknown}"}, {"install_dir": "/opt/app"})
    assert result == {"path": "/opt/app/{unknown}"}


def test_expand_folds_install_dir_and_vars_not_other_top_level_keys():
    mapping = {
        "install_dir": "/opt/services/{name}",
        "vars": {"conf": "{prefix}/config.yml", "prefix": "{install_dir}/etc"},
        "exec": "{install_dir}/bin --config={conf}",
        "args": "-x",
        "user": {"shell": "{args} {exec} {user}"},
    }
    result = expand(mapping, scope={"name": "vl"})
    assert result["install_dir"] == "/opt/services/vl"
    assert result["vars"] == {"conf": "/opt/services/vl/etc/config.yml", "prefix": "/opt/services/vl/etc"}
    assert result["exec"] == "/opt/services/vl/bin --config=/opt/services/vl/etc/config.yml"
    # exec/args/user are settings, not placeholders: left literal
    assert result["user"]["shell"] == "{args} {exec} {user}"


def test_expand_does_not_mutate_input():
    mapping = {"install_dir": "/opt/{name}", "name": "vl"}
    expand(mapping)
    assert mapping == {"install_dir": "/opt/{name}", "name": "vl"}


def test_expand_resolves_data_dirs_list_through_install_dir():
    settings = {
        "install_dir": "/opt/services/grafana/{name}",
        "svc": {"data_dirs": ["{install_dir}/data", "{install_dir}/plugins"]},
    }
    result = expand(settings, {"name": "g1"})
    assert result["svc"]["data_dirs"] == [
        "/opt/services/grafana/g1/data",
        "/opt/services/grafana/g1/plugins",
    ]


RESERVED = ("name", "install_dir", "file")


def test_check_vars_accepts_scalars():
    check_vars({"dev": "helium", "port": 8080, "ratio": 0.5, "path": "{install_dir}/x"}, RESERVED)
    check_vars(None, RESERVED)
    check_vars({}, RESERVED)


@pytest.mark.parametrize("variables, match", [
    ({"install_dir": "/x"}, r"vars.install_dir: \{install_dir\} is a reserved placeholder"),
    ({"file": "x"}, r"vars.file: .*reserved"),
    ({"flag": True}, r"vars.flag: must be a string or a number"),
    ({"l": [1]}, r"vars.l: must be a string or a number"),
    ({"d": {"a": 1}}, r"vars.d: must be a string or a number"),
    ({"bad name": "x"}, r"invalid name"),
    ({"1x": "x"}, r"invalid name"),
    ({"dc\n": "x"}, r"invalid name"),
    ("x", r"vars must be a mapping"),
])
def test_check_vars_rejects(variables, match):
    with pytest.raises(ValueError, match=match):
        check_vars(variables, RESERVED)


def test_expand_rejects_multiplying_self_cycle_before_formatting(monkeypatch):
    def unexpected_format(*args):
        pytest.fail("attempted substitution before detecting the self-cycle")

    monkeypatch.setattr("appsvc_lib.core._format", unexpected_format)
    with pytest.raises(ValueError, match=r"placeholder cycle: x -> x$"):
        expand({"vars": {"prefix": "/srv", "x": "{x}{x}"}})


def test_expand_reports_only_the_cycle_in_a_chain():
    variables = {"prefix": "{a}", "a": "{b}/x", "b": "{a}/y"}
    with pytest.raises(ValueError, match=r"placeholder cycle: a -> b -> a$"):
        expand({"vars": variables})


def test_expand_detects_cycle_through_install_dir():
    with pytest.raises(ValueError, match=r"placeholder cycle: install_dir -> base -> install_dir$"):
        expand({"install_dir": "{base}/app", "vars": {"base": "{install_dir}"}})


def test_expand_detects_cycle_when_late_placeholder_becomes_available():
    first = expand({"vars": {"path": "{home}"}, "user": {"home": "{path}/app"}})
    assert first["vars"]["path"] == "{home}"
    with pytest.raises(ValueError, match=r"placeholder cycle: home -> home$"):
        expand(first, {"home": first["user"]["home"]})


def test_expand_resolves_long_chain_and_preserves_late_and_literal_placeholders():
    variables = {"v%d" % i: "{v%d}" % (i + 1) for i in range(1500)}
    variables.update(v1500="{home}/{port}", port=80, literal="${literal} {{literal}} {unknown}")
    first = expand({"vars": variables, "command": "{v0} {literal}"})
    assert first["command"] == "{home}/80 ${literal} {{literal}} {unknown}"
    second = expand(first, {"home": "/srv"})
    assert second["command"] == "/srv/80 ${literal} {{literal}} {unknown}"
    assert second["vars"]["port"] == 80


def test_vars_layers_merge_and_the_instance_wins():
    merged = merge_settings({"vars": {"dc": "eu", "dev": "base"}}, {"vars": {"dev": "preset"}},
                            {"vars": {"dev": "helium"}})
    assert merged["vars"] == {"dc": "eu", "dev": "helium"}


# ── merge ─────────────────────────────────────────────────────────────────────

def test_merge_overrides_scalars_left_to_right():
    assert merge({"version": "v1.0"}, {"version": "v2.0"}, {"version": "v3.0"}) == {"version": "v3.0"}


def test_merge_recurses_into_nested_dicts():
    defaults = {"fetch": {"version_resolver": "github", "tar": {"args": "--strip-components=1"}}, "user": {"name": "root"}}
    preset = {"fetch": {"source": "https://example.com/{name}.tar.gz"}}
    instance = {"fetch": {"version": "v1.9.0"}, "install_dir": "/opt/services/main"}
    result = merge(defaults, preset, instance)
    assert result == {
        "fetch": {
            "version_resolver": "github",
            "tar": {"args": "--strip-components=1"},
            "source": "https://example.com/{name}.tar.gz",
            "version": "v1.9.0",
        },
        "user": {"name": "root"},
        "install_dir": "/opt/services/main",
    }


def test_merge_replaces_lists_wholesale():
    assert merge({"args": ["--a"]}, {"args": ["--b", "--c"]}) == {"args": ["--b", "--c"]}


def test_merge_ignores_falsy_layers():
    assert merge({"a": 1}, {}, None, {"b": 2}) == {"a": 1, "b": 2}


def test_merge_does_not_mutate_inputs():
    defaults = {"fetch": {"tar": {"args": "x"}}}
    instance = {"fetch": {"version": "v1"}}
    result = merge(defaults, instance)
    result["fetch"]["tar"]["args"] = "mutated"
    assert defaults["fetch"]["tar"]["args"] == "x"


# ── scrape collection ────────────────────────────────────────────────────────

def test_collect_scrape_jobs_matches_literal_and_glob_targets():
    instances = OrderedDict([
        ("node", {"scrape": {"vmagent": "metrics", "config": [{"job_name": "node"}]}}),
        ("app", {"scrape": {"vmagent": ["vm-*"], "config": [{"job_name": "app"}]}}),
        ("skip", {"scrape": {"vmagent": ["other"], "config": [{"job_name": "skip"}]}}),
    ])
    assert collect_scrape_jobs(instances, "metrics") == [{"job_name": "node"}]
    assert collect_scrape_jobs(instances, "vm-main") == [{"job_name": "app"}]


def test_collect_scrape_jobs_includes_consumer_own_stanza():
    instances = OrderedDict([
        ("metrics", {"scrape": {"vmagent": ["metrics"], "config": [{"job_name": "vmagent"}]}}),
    ])
    assert collect_scrape_jobs(instances, "metrics") == [{"job_name": "vmagent"}]


def test_collect_scrape_jobs_accepts_scalar_vmagent():
    instances = {"node": {"scrape": {"vmagent": "metrics", "config": [{"job_name": "node"}]}}}
    assert collect_scrape_jobs(instances, "metrics") == [{"job_name": "node"}]


def test_collect_scrape_jobs_requires_vmagent_when_scrape_present():
    with pytest.raises(ValueError, match="'scrape' requires 'vmagent'"):
        collect_scrape_jobs({"bad": {"scrape": {"config": [{"job_name": "bad"}]}}}, "metrics")


def test_collect_scrape_jobs_matching_nothing_is_empty():
    instances = {"node": {"scrape": {"vmagent": ["other"], "config": [{"job_name": "node"}]}}}
    assert collect_scrape_jobs(instances, "metrics") == []


def test_append_at_path_creates_missing_nodes_and_appends():
    container = {}
    result = append_at_path(container, "config:promscrape.yml:contents:scrape_configs", [{"job_name": "node"}])
    assert result == {
        "config": {
            "promscrape.yml": {
                "contents": {
                    "scrape_configs": [{"job_name": "node"}],
                },
            },
        },
    }
    assert result is container


def test_append_at_path_preserves_existing_list_entries():
    container = {"config": {"promscrape.yml": {"contents": {"scrape_configs": [{"job_name": "base"}]}}}}
    append_at_path(container, "config:promscrape.yml:contents:scrape_configs", [{"job_name": "node"}])
    assert container["config"]["promscrape.yml"]["contents"]["scrape_configs"] == [
        {"job_name": "base"},
        {"job_name": "node"},
    ]


def test_append_at_path_unique_key_rejects_duplicates():
    container = {"config": {"promscrape.yml": {"contents": {"scrape_configs": [{"job_name": "node"}]}}}}
    with pytest.raises(ValueError, match="duplicate job_name='node'"):
        append_at_path(
            container,
            "config:promscrape.yml:contents:scrape_configs",
            [{"job_name": "node"}],
            unique_key="job_name",
        )


# ── filter ────────────────────────────────────────────────────────────────────

def test_parse_filter_parses_clauses_and_globs():
    assert parse_filter("name: vm* *gra*; preset: exporter*") == {
        "name": ["vm*", "*gra*"],
        "preset": ["exporter*"],
    }


def test_parse_filter_block_names_are_exact_and_validated():
    assert parse_filter("name: mt-argon; block: cron nginx") == {
        "name": ["mt-argon"], "block": ["cron", "nginx"]}
    with pytest.raises(ValueError, match="block cronn unknown"):
        parse_filter("block: cronn")
    with pytest.raises(ValueError, match="block cr\\* unknown"):
        parse_filter("block: cr*")


def test_selected_blocks_and_block_only_filter_selects_every_instance():
    assert selected_blocks({}) is None
    assert selected_blocks({"name": ["a"]}) is None
    assert selected_blocks(parse_filter("block: cron cron nginx")) == {"cron", "nginx"}
    instances = {"a": {}, "b": {"preset": "vmagent"}}
    assert select_instances(instances, parse_filter("block: cron")) == {"a", "b"}
    assert select_instances(instances, parse_filter("name: a; block: cron")) == {"a"}


def test_parse_filter_empty_and_whitespace_mean_no_filter():
    assert parse_filter("") == {}
    assert parse_filter("   ;  ") == {}
    assert parse_filter(None) == {}


def test_parse_filter_repeated_key_unions_globs():
    assert parse_filter("name: vm*; name: *gra*") == {"name": ["vm*", "*gra*"]}


def test_parse_filter_splits_only_on_first_colon():
    # a stray colon in the glob portion must not break parsing
    assert parse_filter("name: a:b *c") == {"name": ["a:b", "*c"]}


def test_parse_filter_rejects_unknown_key():
    with pytest.raises(ValueError, match="unknown"):
        parse_filter("preset: exp*; namee: vm*")


def test_parse_filter_rejects_clause_without_colon():
    with pytest.raises(ValueError, match="not '<key>"):
        parse_filter("vm*")


def test_parse_filter_rejects_key_with_no_globs():
    with pytest.raises(ValueError, match="no globs"):
        parse_filter("name: ; preset: exp*")


def _merged_fixture():
    return OrderedDict([
        ("vm_main", {"preset": "vmserver"}),
        ("vm_logs", {"preset": "vlserver"}),
        ("grafana_eu", {"preset": "grafana"}),
        ("node1", {"preset": "node_exporter"}),
        ("custom", {}),  # preset-less instance
    ])


def test_select_instances_no_filter_selects_all():
    merged = _merged_fixture()
    assert select_instances(merged, {}) == set(merged)


def test_select_instances_by_name_glob():
    assert select_instances(_merged_fixture(), {"name": ["vm_*"]}) == {"vm_main", "vm_logs"}


def test_select_instances_by_preset_glob():
    assert select_instances(_merged_fixture(), {"preset": ["node_*"]}) == {"node1"}


def test_select_instances_unions_name_and_preset():
    selected = select_instances(_merged_fixture(),
                                {"name": ["*gra*"], "preset": ["vmserver"]})
    assert selected == {"grafana_eu", "vm_main"}


def test_select_instances_presetless_only_matched_by_name():
    # 'custom' has no preset, so a preset glob can't reach it; a name glob can
    assert select_instances(_merged_fixture(), {"preset": ["*"]}) == {
        "vm_main", "vm_logs", "grafana_eu", "node1"}
    assert "custom" in select_instances(_merged_fixture(), {"name": ["custom"]})


def test_select_instances_no_match_is_empty():
    assert select_instances(_merged_fixture(), {"name": ["nope*"]}) == set()


def test_check_stage_and_layer_keys():
    assert check_stage(None) == DEFAULT_STAGE == "app"
    for stage in STAGES:
        assert check_stage(stage) == stage
    for bad, match in (
        ("ops", "unknown stage 'ops'"),
        ("mon*", "unknown stage"),
        (123, "unknown stage"),
        (True, "unknown stage"),
        ("{pillar:x:stage}", "without \\{pillar:...\\}"),
        ("{name}", "never expanded"),
    ):
        with pytest.raises(ValueError, match=match):
            check_stage(bad)
    check_layer_keys({"a": {"stage": "bootstrap"}, "b": {"stage": None}},
                     {"p": {"stage": "monitoring"}})
    with pytest.raises(ValueError, match=r"appsvc:instances:a: stage: unknown stage 'nope'"):
        check_layer_keys({"a": {"stage": "nope"}}, {})
    with pytest.raises(ValueError, match=r"appsvc:presets:p: stage: unknown stage 'nope'"):
        check_layer_keys({}, {"p": {"stage": "nope"}})


def test_parse_filter_stage_clause():
    assert parse_filter("stage: bootstrap monitoring; name: vm*") == {
        "stage": ["bootstrap", "monitoring"],
        "name": ["vm*"],
    }
    with pytest.raises(ValueError, match="stage ops unknown"):
        parse_filter("stage: ops")
    with pytest.raises(ValueError, match="stage mon\\* unknown"):
        parse_filter("stage: mon*")
    with pytest.raises(ValueError, match="no globs"):
        parse_filter("stage: ")


def test_select_instances_stage_and_boolean_semantics():
    instances = OrderedDict([
        ("boot1", {"stage": "bootstrap"}),
        ("infra1", {"stage": "infra", "preset": "db"}),
        ("vm_main", {"stage": "monitoring", "preset": "vmserver"}),
        ("node1", {"stage": "monitoring", "preset": "exporter_node"}),
        ("shop", {"preset": "shop"}),          # omitted stage -> app
        ("blog", {"stage": None}),             # null stage -> app
    ])
    # stage alone
    assert select_instances(instances, parse_filter("stage: app")) == {"shop", "blog"}
    assert select_instances(instances, parse_filter("stage: bootstrap infra")) == {"boot1", "infra1"}
    # stage AND (name OR preset)
    assert select_instances(instances, parse_filter("stage: monitoring; name: vm*")) == {"vm_main"}
    assert select_instances(instances, parse_filter("stage: monitoring; name: boot*; preset: exporter_*")) == {"node1"}
    assert select_instances(instances, parse_filter("stage: app; name: vm*")) == set()
    # external effective stages override raw dict (preset-inherited stage)
    raw = {"vm": {"preset": "vmagent"}, "shop": {}}
    assert select_instances(raw, parse_filter("stage: monitoring"),
                            stages={"vm": "monitoring", "shop": "app"}) == {"vm"}
    assert select_instances(raw, parse_filter("stage: app"),
                            stages={"vm": "monitoring", "shop": "app"}) == {"shop"}


def test_join_args_from_mapping():
    assert join_args({"httpListenAddr": "0.0.0.0:8428", "retentionPeriod": 1}) in (
        "-httpListenAddr=0.0.0.0:8428 -retentionPeriod=1",
        "-retentionPeriod=1 -httpListenAddr=0.0.0.0:8428",
    )


def test_join_args_from_ordered_list_preserves_order_and_repeats():
    args = [{"remoteWrite.url": "https://a.example.com/write"}, {"remoteWrite.url": "https://b.example.com/write"}]
    assert join_args(args) == "-remoteWrite.url=https://a.example.com/write -remoteWrite.url=https://b.example.com/write"


def test_join_args_from_ordered_list_keeps_raw_string_tokens():
    args = [{"httpListenAddr": "127.0.0.1:8428"}, "--livereload"]
    assert join_args(args) == "-httpListenAddr=127.0.0.1:8428 --livereload"


def test_join_args_supports_long_flag_prefix():
    assert join_args([{"web.listen-address": "127.0.0.1:9100"}, "--collector.systemd"], "--") == (
        "--web.listen-address=127.0.0.1:9100 --collector.systemd"
    )


def test_join_args_returns_raw_string_unchanged():
    assert join_args("--web.listen-address=127.0.0.1:9100 --collector.systemd") == (
        "--web.listen-address=127.0.0.1:9100 --collector.systemd"
    )


def test_join_args_renders_null_value_as_bare_flag():
    # YAML `- foobar:` / `- baz:` parse to {"foobar": None} / {"baz": None}.
    assert join_args([{"foobar": None}, {"baz": None}], "--") == "--foobar --baz"
    # only an explicit null -> bare flag; "" and 0 keep their =value
    assert join_args([{"a": None}, {"b": ""}, {"c": 0}]) == "-a -b= -c=0"


def test_merge_args_overrides_one_flag_and_keeps_the_rest_in_order():
    preset = [{"httpListenAddr": "127.0.0.1:9428"}, {"storageDataPath": "/data"}, {"retentionPeriod": "1"}]
    instance = [{"httpListenAddr": "127.0.0.1:9429"}]
    assert merge_args(preset, instance) == [
        {"httpListenAddr": "127.0.0.1:9429"},
        {"storageDataPath": "/data"},
        {"retentionPeriod": "1"},
    ]


def test_merge_args_appends_new_flags_in_first_seen_order():
    preset = [{"httpListenAddr": "127.0.0.1:9428"}]
    instance = [{"retentionPeriod": "30d"}, {"httpListenAddr": "127.0.0.1:9429"}]
    assert merge_args(preset, instance) == [
        {"httpListenAddr": "127.0.0.1:9429"},
        {"retentionPeriod": "30d"},
    ]


def test_merge_args_preserves_raw_string_tokens_inside_lists():
    preset = [{"httpListenAddr": "127.0.0.1:9428"}, {"storageDataPath": "/data"}]
    instance = [{"httpListenAddr": "127.0.0.1:9429"}, "--livereload"]
    assert merge_args(preset, instance) == [
        {"httpListenAddr": "127.0.0.1:9429"},
        {"storageDataPath": "/data"},
        "--livereload",
    ]


def test_merge_args_keeps_raw_string_tokens_in_first_seen_order():
    preset = ["--preset-flag", {"httpListenAddr": "127.0.0.1:9428"}]
    instance = [{"retentionPeriod": "30d"}, "--instance-flag"]
    assert merge_args(preset, instance) == [
        "--preset-flag",
        {"httpListenAddr": "127.0.0.1:9428"},
        {"retentionPeriod": "30d"},
        "--instance-flag",
    ]


def test_merge_args_accepts_plain_mapping_layers_too():
    assert merge_args({"httpListenAddr": "127.0.0.1:9428", "retentionPeriod": "1"}, {"retentionPeriod": "30d"}) == [
        {"httpListenAddr": "127.0.0.1:9428"},
        {"retentionPeriod": "30d"},
    ]


def test_merge_args_passes_through_a_single_layer_untouched():
    layer = [{"remoteWrite.url": "https://a.example.com/write"}, {"remoteWrite.url": "https://b.example.com/write"}]
    assert merge_args(None, layer) == layer
    assert merge_args(layer, None) == layer


def test_merge_args_falls_back_to_wholesale_replace_when_a_layer_repeats_a_flag():
    preset = [{"remoteWrite.url": "https://a.example.com/write"}, {"remoteWrite.url": "https://b.example.com/write"}]
    instance = [{"httpListenAddr": "127.0.0.1:9429"}]
    assert merge_args(preset, instance) == instance
    assert merge_args(instance, preset) == preset


def test_merge_args_falls_back_to_wholesale_replace_for_raw_string_layer():
    preset = [{"httpListenAddr": "127.0.0.1:9428"}]
    instance = "-httpListenAddr=127.0.0.1:9429 -retentionPeriod=30d"
    assert merge_args(preset, instance) == instance
    assert merge_args(instance, preset) == preset


def test_merge_args_returns_empty_list_for_no_layers():
    assert merge_args() == []
    assert merge_args(None, None) == []


# ── home ─────────────────────────────────────────────────────────────────────

def test_user_home_root_default_and_empty_user():
    assert user_home({"name": "root"}) == "/root"
    assert user_home({}) == "/root"
    assert user_home(None) == "/root"


def test_user_home_named_user_default():
    assert user_home({"name": "releaser"}) == "/home/releaser"


def test_user_home_explicit_home_wins():
    assert user_home({"name": "releaser", "home": "/var/www/.releaser"}) == "/var/www/.releaser"
    assert user_home({"name": "root", "home": "/srv/root"}) == "/srv/root"


def test_expand_resolves_home_in_install_dir_and_dependent_values():
    # Mirrors init.sls: phase 1 leaves {home} untouched (not in scope yet),
    # phase 2 adds home + install_dir and resolves both chains.
    settings = {"install_dir": "{home}/app", "config": {"p": "{install_dir}/x"},
                "sources": {"b": {"target": "{home}/backend"}}}
    phase1 = expand(settings, {"name": "crm"})
    assert phase1["install_dir"] == "{home}/app"
    scope = {"name": "crm", "install_dir": phase1["install_dir"],
             "home": user_home({"name": "releaser", "home": "/var/www/.releaser"})}
    phase2 = expand(phase1, scope)
    assert phase2["install_dir"] == "/var/www/.releaser/app"
    assert phase2["config"]["p"] == "/var/www/.releaser/app/x"
    assert phase2["sources"]["b"]["target"] == "/var/www/.releaser/backend"


# ── sources ──────────────────────────────────────────────────────────────────

def test_check_map_key_accepts_and_rejects():
    assert check_map_key("x", "back-end_1.v2") == "back-end_1.v2"
    for bad in ("", "a b", "a/b", "a:b", None, 5):
        with pytest.raises(ValueError, match="invalid key"):
            check_map_key("x", bad)


def test_env_sh_placeholder_not_shadowed_by_shell_env_settings():
    # The override key is `shell_env`, so an instance that sets it still gets the
    # resolved path for "{env_sh}" (a same-named settings key would be folded into
    # expand's scope and render the dict's repr).
    settings = {"shell_env": {"profile": False}, "cmd": ". {env_sh} && composer install"}
    out = expand(settings, {"env_sh": "/home/helium/.appsvc/crm.sh"})
    assert out["cmd"] == ". /home/helium/.appsvc/crm.sh && composer install"


# ── home / install_dir permissions ───────────────────────────────────────────

def _site(user="helium", home=None, install_dir="/var/www/helium/app", groups=None, manage=True):
    settings = {"install_dir": install_dir,
                "user": {"manage": manage, "name": user, "group": user}}
    if home is not None:
        settings["user"]["home"] = home
    if groups is not None:
        settings["user"]["groups"] = groups
    return split_dir_perms(settings)


LOCK = {"group": "www-data", "mode": "750"}


def test_split_dir_perms_strings_unchanged():
    settings = _site(home="/var/www/helium")
    assert settings["install_dir"] == "/var/www/helium/app"
    assert settings["user"]["home"] == "/var/www/helium"
    assert settings["_dir_perms"] == {"install_dir": {}, "home": {}}
    assert dir_perms(settings) == {"install_dir": {"name": "/var/www/helium/app",
                                                   "user": "helium", "group": "helium"}}


def test_split_dir_perms_dicts():
    settings = _site(home=dict(LOCK, name="/var/www/helium", mode="2750"),
                     install_dir={"name": "/var/www/helium/app", "user": "root", "mode": "0755"})
    assert settings["install_dir"] == "/var/www/helium/app"
    assert settings["user"]["home"] == "/var/www/helium"
    assert dir_perms(settings) == {
        "home": {"name": "/var/www/helium", "user": "helium", "group": "www-data", "mode": "2750"},
        "install_dir": {"name": "/var/www/helium/app", "user": "root", "group": "helium", "mode": "0755"},
    }


def test_home_without_name_keeps_default_path():
    settings = _site(home=dict(LOCK))
    assert "home" not in settings["user"]
    assert dir_perms(settings)["home"]["name"] == "/home/helium"


def test_install_dir_is_home_shares_home_perms():
    settings = _site(home=dict(LOCK, name="/var/www/helium"), install_dir="/var/www/helium/")
    perms = dir_perms(settings)
    assert perms["install_dir"] == dict(perms["home"])
    clash = _site(home=dict(LOCK, name="/var/www/helium"),
                  install_dir={"name": "/var/www/helium", "mode": "755"})
    with pytest.raises(ValueError, match="install_dir is user.home.*mode"):
        dir_perms(clash)


@pytest.mark.parametrize("install_dir, error", [
    ({"group": "www-data"}, "needs `name`"),
    ({"name": "/x", "mode": 750}, "quoted octal"),
    ({"name": "/x", "mode": "rwx"}, "quoted octal"),
    ({"name": "/x", "mode": "8750"}, "quoted octal"),
    ({"name": "/x", "mode": "27500"}, "quoted octal"),
    ({"name": "/x", "recurse": True}, "unknown key"),
    (["/x"], "path string or a mapping"),
])
def test_split_dir_perms_rejects(install_dir, error):
    with pytest.raises(ValueError, match=error):
        _site(install_dir=install_dir)


def test_home_perms_need_managed_user():
    with pytest.raises(ValueError, match="user.manage"):
        _site(home=dict(LOCK), manage=False)
    with pytest.raises(ValueError, match="unknown key"):
        _site(home={"name": "/x", "owner": "root"})


def test_check_dir_isolation():
    a = _site("a", home=dict(LOCK, name="/var/www/a"))
    b = _site("b", home=dict(LOCK, name="/var/www/b"))
    check_dir_isolation({"a": a, "b": b})
    # b in www-data could read a's home (including setgid 4-digit dir modes)
    b_in = _site("b", home=dict(LOCK, name="/var/www/b"), groups=["www-data"])
    with pytest.raises(ValueError, match="b: user b is in group www-data, which guards a home"):
        check_dir_isolation({"a": a, "b": b_in})
    a_sgid = _site("a", home=dict(LOCK, name="/var/www/a", mode="2750"))
    with pytest.raises(ValueError, match="b: user b is in group www-data, which guards a home"):
        check_dir_isolation({"a": a_sgid, "b": b_in})
    # an unmanaged user's groups are not seen; o+x is not a lock
    check_dir_isolation({"a": _site("a", home={"group": "www-data", "mode": "755"}), "b": b_in})
    # the lock owner in its own guard group is fine (nobody else to protect)
    check_dir_isolation({"a": _site("a", home=dict(LOCK), groups=["www-data"])})


def test_check_dir_isolation_primary_group():
    a = _site("a", install_dir=dict(LOCK, name="/var/www/a"))
    c = split_dir_perms({"user": {"manage": True, "name": "c", "group": "www-data"}})
    with pytest.raises(ValueError, match="c: user c is in group www-data, which guards a install_dir"):
        check_dir_isolation({"a": a, "c": c})


def test_check_dir_isolation_gid():
    a = _site("a", install_dir=dict(LOCK, name="/var/www/a"))
    c = split_dir_perms({"user": {"manage": True, "name": "c", "gid": "www-data"}})
    with pytest.raises(ValueError, match="c: user c is in group www-data, which guards a install_dir"):
        check_dir_isolation({"a": a, "c": c})
    for gid in (33, "33"):
        numeric = split_dir_perms({"user": {"manage": True, "name": "c", "gid": gid}})
        with pytest.raises(ValueError, match="c: user.gid .* must be a group name"):
            check_dir_isolation({"c": numeric})


def test_check_dir_isolation_shared_primary_group():
    # Two users whose own group is www-data: each one's lock guards the other.
    a = split_dir_perms({"user": {"manage": True, "name": "a", "group": "www-data"},
                         "install_dir": {"name": "/var/www/a", "mode": "750"}})
    b = split_dir_perms({"user": {"manage": True, "name": "b", "group": "www-data"},
                         "install_dir": {"name": "/var/www/b", "mode": "750"}})
    with pytest.raises(ValueError, match="a: user a is in group www-data, which guards b install_dir"):
        check_dir_isolation({"a": a, "b": b})
    # Alone, an owner in its own lock group is fine.
    check_dir_isolation({"a": a})
    own = split_dir_perms({"user": {"manage": True, "name": "s"},
                           "install_dir": {"name": "/var/www/s", "mode": "750"}})
    check_dir_isolation({"s": own, "a": a})
    # A root-owned lock in the instance user's group is meant for that user...
    svc = split_dir_perms({"user": {"manage": True, "name": "svc"},
                           "install_dir": {"name": "/opt/svc", "user": "root", "mode": "750"}})
    check_dir_isolation({"svc": svc})
    # ...but not for another user in that group.
    other = split_dir_perms({"user": {"manage": True, "name": "o", "groups": ["svc"]}})
    with pytest.raises(ValueError, match="o: user o is in group svc, which guards svc install_dir"):
        check_dir_isolation({"svc": svc, "o": other})


def _svc_site(install_dir, home=None, user="svc", manage=True, svc=None):
    settings = _site(user, home=home, install_dir=install_dir, manage=manage)
    settings["svc"] = {"source": "https://x/a.tar.gz"} if svc is None else svc
    return settings


ROOT = {"user": "root", "group": "root"}


def test_home_user_key_sets_the_home_owner():
    settings = _site(home={"name": "/opt/services/t", "user": "root", "group": "root", "mode": "755"})
    assert dir_perms(settings)["home"] == {"name": "/opt/services/t", "user": "root",
                                           "group": "root", "mode": "755"}
    # and stays the instance user's when not given
    assert dir_perms(_site(home=dict(LOCK)))["home"]["user"] == "helium"


def test_svc_root_owned_rejects_user_owned_install_dir():
    with pytest.raises(ValueError, match=r"(?s)0023.*a: install_dir /opt/a is owned by svc.*user: root"):
        check_svc_root_owned({"a": _svc_site("/opt/a")})


def test_svc_root_owned_rejects_install_dir_in_user_owned_home():
    for home in ({"name": "/opt/services/t", "group": "g"}, {"name": "/opt/services/t", "mode": "755"}):
        with pytest.raises(ValueError, match="a: install_dir /opt/services/t/a is inside the home /opt/services/t"):
            check_svc_root_owned({"a": _svc_site({"name": "/opt/services/t/a", **ROOT}, home=home)})
    # install_dir == the home
    with pytest.raises(ValueError, match="a: install_dir /opt/a is owned by svc"):
        check_svc_root_owned({"a": _svc_site("/opt/a", home={"name": "/opt/a", "group": "g"})})
    # the default home /home/<user> of a managed user
    with pytest.raises(ValueError, match="inside the home /home/svc"):
        check_svc_root_owned({"a": _svc_site({"name": "/home/svc/app", **ROOT})})


def test_svc_root_owned_accepts_root_chain_and_other_shapes():
    ok = _svc_site({"name": "/opt/services/t/a", **ROOT},
                   home={"name": "/opt/services/t", **ROOT, "mode": "755"})
    check_svc_root_owned({"a": ok})
    check_svc_root_owned({"a": _svc_site("/opt/a", user="root", manage=False)})       # root instance
    check_svc_root_owned({"a": _svc_site("/opt/a", svc={})})                           # no svc: app-style
    check_svc_root_owned({"a": _svc_site({"name": "/var/www/a", **ROOT}, manage=False, home="/opt/other")})
    outside = _svc_site({"name": "/opt/x/a", **ROOT}, home={"name": "/opt/services/t", "group": "g"})
    check_svc_root_owned({"a": outside})                                               # home elsewhere


def test_svc_root_owned_names_every_instance():
    with pytest.raises(ValueError) as err:
        check_svc_root_owned({"a": _svc_site("/opt/a"), "b": _svc_site("/opt/b")})
    assert "a: install_dir" in str(err.value) and "b: install_dir" in str(err.value)


def _layered(*layers):
    return split_dir_perms(merge(*(lift_dir_specs(layer) for layer in layers)))


def test_dir_specs_merge_across_layers():
    defaults = {"install_dir": "/opt/services/{type}/{name}",
                "user": {"manage": False, "name": "root", "group": "root"}}
    preset = {"user": {"manage": True, "home": {"group": "www-data", "mode": "755"}}}
    # the preset's perms survive the instance's plain path
    settings = _layered(defaults, preset, {"user": {"name": "a", "home": "/var/www/{name}"}})
    assert settings["user"]["home"] == "/var/www/{name}"
    assert settings["_dir_perms"]["home"] == {"group": "www-data", "mode": "755"}
    # an instance {mode} keeps the default path; mode: null resets to unmanaged
    settings = _layered(defaults, {"install_dir": {"mode": "750"}})
    assert settings["install_dir"] == "/opt/services/{type}/{name}"
    assert settings["_dir_perms"]["install_dir"] == {"mode": "750"}
    settings = _layered(defaults, preset, {"user": {"home": {"mode": None}}})
    assert settings["_dir_perms"]["home"] == {"group": "www-data"}
    assert "home" not in settings["user"]    # no name in any layer: default home


def test_lift_dir_specs_leaves_input_alone():
    layer = {"install_dir": "/x", "user": {"home": "/h"}}
    assert lift_dir_specs(layer) == {"install_dir": {"name": "/x"}, "user": {"home": {"name": "/h"}}}
    assert layer == {"install_dir": "/x", "user": {"home": "/h"}}
    assert lift_dir_specs({}) == {} and lift_dir_specs(None) is None


# ── install_dir is required ──────────────────────────────────────────────────

def test_check_install_dir_set():
    check_install_dir_set({"install_dir": "/x"}, "a")
    check_install_dir_set({"install_dir": None}, "a")    # explicit null = none
    with pytest.raises(ValueError, match=r"a: install_dir is not set.*0.2-install-dir"):
        check_install_dir_set({"user": {}}, "a")


def test_check_no_install_dir_used():
    settings = {"systemd": {"defaults": {"Service": {"WorkingDirectory": "{install_dir}"}}},
                "venv": {"manage": False, "dir": "{install_dir}/venv"},
                "cron": {"x": {"cmd": "true"}}}
    check_no_install_dir_used(settings, "a", [])          # inert defaults only
    units = [{"key": "main", "delete": False,
              "sections": {"Service": {"WorkingDirectory": "{install_dir}", "ExecStart": "/bin/x"}}},
             {"key": "old", "delete": True, "sections": {"Service": {"WorkingDirectory": "{install_dir}"}}}]
    with pytest.raises(ValueError, match=r"systemd.units.main.Service.WorkingDirectory still uses"):
        check_no_install_dir_used(settings, "a", units)
    bad = dict(settings, venv={"manage": True}, dirs={"logs": {"name": "{install_dir}/log"}},
               commands={"c": {"cmd": ["cd {install_dir}"]}})
    with pytest.raises(ValueError, match=r"venv.manage, dirs.logs.name, commands.c.cmd.0 still use "):
        check_no_install_dir_used(bad, "a", [])


def test_null_install_dir_checks_consumers_of_vars():
    settings = {"vars": {"app_bin": "{install_dir}/bin"}, "cron": {"check": {"cmd": "/bin/true"}}}
    check_no_install_dir_used(expand(settings), "crononly", [])

    settings["cron"]["check"]["cmd"] = "{app_bin}/check"
    with pytest.raises(ValueError, match=r"install_dir is null but cron\.check\.cmd still uses"):
        check_no_install_dir_used(expand(settings), "crononly", [])


def test_expansion_preserves_shell_and_literal_braces():
    command = 'echo "${name:-fallback}" "${name}"; echo {"value": "{name}"} {{ name }} {'
    expected = 'echo "${name:-fallback}" "${name}"; echo {"value": "demo"} {{ name }} {'
    assert expand({"command": command}, {"name": "demo"})["command"] == expected


def test_settings_merge_args_across_layers_and_allow_clearing():
    bundled = {"svc": {"args": [{"one": 1}, {"two": 2}]}}
    override = {"svc": {"args": {"two": 3}}}
    instance = {"svc": {"args": {"three": 4}}}
    assert merge_settings(bundled, override, instance)["svc"]["args"] == [
        {"one": 1}, {"two": 3}, {"three": 4},
    ]
    for clear in (None, "", [], {}):
        settings = merge_settings(bundled, override, {"svc": {"args": clear}})
        assert join_args(settings["svc"]["args"]) == ""


def test_check_layer_keys_passes_effective_keys():
    check_layer_keys({"a": {"preset": "grafana", "cache_dir": "/c", "vars": {"name_x": 1}}, "b": None},
                     {"grafana": {"install_dir": "/x"}})
    check_layer_keys(None, None)


def test_check_layer_keys_lists_every_ignored_key():
    with pytest.raises(ValueError) as exc:
        check_layer_keys({"grafana": {"preset": "grafana", "name": "g2", "resolve_cache_ttl": 0}},
                         {"mine": {"preset": "vmagent", "name": "x"}})
    lines = str(exc.value).splitlines()
    assert lines[0] == "appsvc: invalid settings in pillar layers:"
    assert [line.split(": ")[0] for line in lines[1:]] == [
        "  - appsvc:instances:grafana", "  - appsvc:instances:grafana",
        "  - appsvc:presets:mine", "  - appsvc:presets:mine"]
    assert "grafana: name: the instance key is the name" in lines[1]
    assert "grafana: resolve_cache_ttl: not configurable per instance" in lines[2]
    assert "mine: name: the instance key is the name" in lines[3]
    assert "mine: preset: presets don't chain" in lines[4]


def test_check_layer_keys_rejects_pillar_references_in_selectors():
    instances = {
        "dynamic_preset": {"preset": "{pillar:monitoring:preset}"},
        "dynamic_gate": {"when_pillar": "{pillar:features:gate}"},
    }
    presets = {"shared": {"when_pillar": ["features:enabled", "features:{pillar:features:gate}"]}}
    with pytest.raises(ValueError) as exc:
        check_layer_keys(instances, presets)
    paths = [line.split(": use a literal value")[0].strip() for line in str(exc.value).splitlines()[1:]]
    assert paths == [
        "- appsvc:instances:dynamic_preset: preset",
        "- appsvc:instances:dynamic_gate: when_pillar",
        "- appsvc:presets:shared: when_pillar",
    ]


def test_first_placeholder():
    from appsvc_lib.core import first_placeholder
    assert first_placeholder("{home}/x/{tag}") == "{home}"
    assert first_placeholder("${HOME} {{literal}}") is None
    assert first_placeholder(None) is None and first_placeholder(3) is None


# ── pillar references / when_pillar ───────────────────────────────────────────

PILLAR = {"rabbitmq": {"admin": {"name": "root", "password": "p@ss{w}rd ${X} {{y}}"},
                       "management_port": 15672, "plugins": ["rabbitmq_management"],
                       "off": False, "empty": ""},
          "tricky": "a{name}b"}


def _lookup(path, missing):
    value = PILLAR
    for key in path.split(":"):
        if not isinstance(value, dict) or key not in value:
            return missing
        value = value[key]
    return value


def test_pillar_refs_resolve_anywhere_and_keep_whole_value_type():
    settings = {"vars": {"user": "{pillar:rabbitmq:admin:name}",
                         "port": "{pillar:rabbitmq:management_port}"},
                "config": {"c": {"contents": {"url": "http://127.0.0.1:{pillar:rabbitmq:management_port}/api",
                                              "list": ["{pillar:rabbitmq:admin:name}", 1]}}},
                "untouched": "{name} ${pillar:x} {{pillar:x}}"}
    result = resolve_pillar_refs(settings, _lookup)
    assert result["vars"] == {"user": "root", "port": 15672}
    assert result["config"]["c"]["contents"] == {"url": "http://127.0.0.1:15672/api", "list": ["root", 1]}
    assert result["untouched"] == settings["untouched"]
    assert settings["vars"]["user"] == "{pillar:rabbitmq:admin:name}"     # input not mutated


def test_pillar_value_stays_literal_through_expansion():
    # Shell variables, doubled braces and stray braces pass through every later pass.
    PILLAR["literal"] = "p@ss ${X} {{y}} {not-closed"
    try:
        settings = resolve_pillar_refs({"vars": {"pw": "{pillar:literal}"}, "x": "{pw}"}, _lookup)
        assert expand(settings, {"name": "n"})["x"] == "p@ss ${X} {{y}} {not-closed"
    finally:
        del PILLAR["literal"]


@pytest.mark.parametrize("ref, match", [
    ("{pillar:rabbitmq:nope}", r"vars.v: \{pillar:rabbitmq:nope\} is not in pillar \(to skip the instance "
                               r"without it: when_pillar: rabbitmq:nope\)"),
    ("x{pillar:nope}", r"vars.v: \{pillar:nope\} is not in pillar"),
    ("{pillar:rabbitmq:admin}", r"vars.v: \{pillar:rabbitmq:admin\} must be a string or a number, got 'dict'"),
    ("{pillar:rabbitmq:plugins}", r"must be a string or a number, got 'list'"),
    ("{pillar:rabbitmq:off}", r"must be a string or a number, got 'bool'"),
    ("{pillar:tricky}", r"vars.v: \{pillar:tricky\} holds \{name\}, which appsvc would expand"),
    ("{pillar:rabbitmq:admin:password}", r"holds \{w\}"),
])
def test_pillar_refs_reject(ref, match):
    with pytest.raises(ValueError, match=match):
        resolve_pillar_refs({"vars": {"v": ref}}, _lookup)


@pytest.mark.parametrize("when, expected", [
    (None, None),
    ("rabbitmq", None),
    (["rabbitmq:admin:name", "rabbitmq:management_port"], None),
    ("rabbitmq:nope", "rabbitmq:nope"),
    (["rabbitmq", "rabbitmq:empty"], "rabbitmq:empty"),
    ("rabbitmq:off", "rabbitmq:off"),
])
def test_pillar_gate(when, expected):
    assert pillar_gate(when, _lookup) == expected


@pytest.mark.parametrize("when", ["", [], [""], [1], {"a": 1}, True])
def test_pillar_gate_rejects_bad_shape(when):
    with pytest.raises(ValueError, match="when_pillar must be a pillar path or a list of them"):
        pillar_gate(when, _lookup)


# ── only_on_minion ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value, minion, expected", [
    (None, "web1", True),
    ("web1", "web1", True),
    ("web1", "web2", False),
    ("web1", "Web1", False),                   # case-sensitive
    ("web*", "web1", False),                   # no globs
    ("web1.example.com", "web1", False),       # exact, not a prefix
    (["web1", "web2"], "web2", True),
    (["web1", "web2"], "web3", False),
    (["web1"], "web1", True),
    ("web1", None, False),
])
def test_minion_gate(value, minion, expected):
    assert minion_gate(value, minion) is expected


@pytest.mark.parametrize("value", ["", [], [""], [1], ["a", None], ["a", ""], 5, True, False, {"a": 1}, ("a",)])
def test_minion_gate_rejects_bad_shape(value):
    with pytest.raises(ValueError, match="only_on_minion must be a minion id or a list of them, got"):
        minion_gate(value, "web1")


def test_check_layer_keys_rejects_references_and_placeholders_in_only_on_minion():
    instances = {
        "ref": {"only_on_minion": "{pillar:hosts:web}"},
        "ref_list": {"only_on_minion": ["web1", "{pillar:hosts:web}"]},
        "placeholder": {"only_on_minion": "{grain_id}"},
        "placeholder_list": {"only_on_minion": ["{name}.example.com"]},
        "fine": {"only_on_minion": ["web1.example.com", "web2"]},
        "dollar": {"only_on_minion": "${HOME}"},
    }
    presets = {"shared": {"only_on_minion": "{name}"}}
    with pytest.raises(ValueError) as exc:
        check_layer_keys(instances, presets)
    lines = str(exc.value).splitlines()[1:]
    assert [line.split(": only_on_minion")[0].strip() for line in lines] == [
        "- appsvc:instances:ref", "- appsvc:instances:ref_list", "- appsvc:instances:placeholder",
        "- appsvc:instances:placeholder_list", "- appsvc:presets:shared"]
    assert "use a literal minion id" in lines[0] and "{grain_id} is never expanded" in lines[2]
    assert "use a literal minion id" in lines[2]


# ── source containment ────────────────────────────────────────────────────────

SRC = {"back": {"git": "g", "target": "/var/www/app/back"},
       "front": {"git": "g", "target": "/var/www/app/front/"}}


def test_sources_containing_boundaries_and_equal_path():
    assert sources_containing("/var/www/app/back/.env", SRC) == ["back"]
    assert sources_containing("/var/www/app/back", SRC) == ["back"]
    assert sources_containing("/var/www/app/backend/.env", SRC) == []
    assert sources_containing("/var/www/app/front/x/y", SRC) == ["front"]
    assert sources_containing("/var/www/app", SRC) == []


def test_sources_containing_trailing_slash_sorted_and_empty():
    assert sources_containing("/var/www/app/front/", SRC) == ["front"]
    nested = {"z": {"target": "/a"}, "b": {"target": "/a/b"}}
    assert sources_containing("/a/b/c", nested) == ["b", "z"]
    assert sources_containing("/a/b", None) == [] and sources_containing("/a/b", {}) == []


def test_sources_containing_normalizes_dot_segments_and_slashes():
    assert sources_containing("/var/www/app/front/../back/.env", SRC) == ["back"]
    assert sources_containing("//var/www//app/./back/x", SRC) == ["back"]
    assert sources_containing("/var/www/app/back/../log", SRC) == []
    dotted = {"back": {"git": "g", "target": "/var/www/app/x/../back/"}}
    assert sources_containing("/var/www/app/back/.env", dotted) == ["back"]


@pytest.mark.parametrize("path, sources, where", [
    ("var/www/app/back/.env", SRC, "path"),
    ("~/app/.env", SRC, "path"),
    ("/var/www/app/back/.env", {"back": {"git": "g", "target": "app/back"}}, r"sources:back: `target`"),
    ("/var/www/app/back/.env", {"back": {"git": "g"}}, r"sources:back: `target`"),
])
def test_sources_containing_rejects_relative_paths(path, sources, where):
    with pytest.raises(ValueError, match=where + ".*absolute path after expansion"):
        sources_containing(path, sources)


def test_source_containment_normalizes_dot_segments():
    sources = {"app": {"target": "/srv/app"}}
    assert sources_containing("//srv/./app/config/../settings", sources) == ["app"]
    assert sources_containing("/srv/app/../other", sources) == []


@pytest.mark.parametrize("value", ["example\n", "exa\nmple", "\n", "example\r\n"])
def test_whole_string_validators_reject_line_breaks_in_core(value):
    from appsvc_lib.core import _dir_spec, is_safe_key

    assert is_safe_key("example") and not is_safe_key(value)
    with pytest.raises(ValueError, match="invalid key"):
        check_map_key("x", value)
    assert _dir_spec({"name": "/a", "mode": "750"}, "d", ("name", "mode"))[1] == {"mode": "750"}
    with pytest.raises(ValueError, match="quoted octal"):
        _dir_spec({"name": "/a", "mode": "750" + value[-1]}, "d", ("name", "mode"))
    with pytest.raises(ValueError, match="quoted octal"):
        _dir_spec({"name": "/a", "mode": "7\n50"}, "d", ("name", "mode"))


@pytest.mark.parametrize("install_dir", ["/home//svc/app", "/opt/../home/svc/app", "/home/svc/./app"])
def test_check_svc_root_owned_normalizes_paths(install_dir):
    with pytest.raises(ValueError, match="inside the home"):
        check_svc_root_owned({"a": _svc_site({"name": install_dir, "user": "root", "group": "root"})})


def test_dir_perms_normalizes_home_and_install_dir_equality():
    clash = _site(home={"name": "/var/www/helium", **LOCK},
                  install_dir={"name": "//var/www/./helium/", "mode": "755"})
    with pytest.raises(ValueError, match="install_dir is user.home.*mode"):
        dir_perms(clash)


def test_merge_args_fallback_does_not_alias_input():
    repeated = [{"remoteWrite.url": "a"}, {"remoteWrite.url": "b"}]
    merged = merge_args([{"httpListenAddr": ":1"}], repeated)
    merged[0]["remoteWrite.url"] = "mutated"
    assert repeated[0]["remoteWrite.url"] == "a"


def test_pillar_refs_allow_whole_value_bool_outside_vars():
    result = resolve_pillar_refs(
        {"logrotate": {"manage": "{pillar:rabbitmq:off}"}}, _lookup)
    assert result["logrotate"]["manage"] is False
    with pytest.raises(ValueError, match=r"must be a string or a number, got 'bool'"):
        resolve_pillar_refs({"config": {"c": {"contents": "x={pillar:rabbitmq:off}"}}}, _lookup)
    with pytest.raises(ValueError, match=r"must be a string or a number, got 'bool'"):
        resolve_pillar_refs({"vars": {"v": "{pillar:rabbitmq:off}"}}, _lookup)


def test_args_helpers_reject_bad_entry_types():
    with pytest.raises(ValueError, match="svc.args entry"):
        merge_args([{"a": 1}], [123])
    with pytest.raises(ValueError, match="svc.args entry"):
        join_args([123])
    with pytest.raises(ValueError, match="svc.args must be"):
        join_args(123)
