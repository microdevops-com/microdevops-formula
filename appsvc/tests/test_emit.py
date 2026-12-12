"""edge.py:emit through real Salt: `state.show_low_sls appsvc` in a Salt
container must give, chunk for chunk, the plan build_plan makes from the same
pillar - same order, ids, functions and kwargs, with every (module, id)
requisite turned into Salt's {module: id}. The golden snapshots stop at the
plan; this is the check that the emitter hands it to pyobjects intact.

Needs docker and an image with salt-call:
APPSVC_SALT_IMAGE=<image> just test (or .venv/bin/python -m pytest tests).
Skipped without it. The container runs with no network; the pillar below
needs none (pinned source, no release lookup).
"""

import json
import os
import shutil
import subprocess

import pytest
import yaml

from appsvc_lib.plan import REQUISITE_KEYS
from test_build import ROOT, _build

IMAGE = os.environ.get("APPSVC_SALT_IMAGE")

pytestmark = pytest.mark.skipif(
    not IMAGE or not shutil.which("docker"),
    reason="set APPSVC_SALT_IMAGE to a docker image with salt-call to render the Salt edge")

# One instance touching the emitter's cases: file/cmd factories, cmd.script,
# onlyif lists, requisite lists incl. systemd's onchanges_any, multi-line
# contents (unit file, htpasswd), and the log dir id with a "/" in it.
APPSVC = {"instances": {"tool": {
    "install_dir": "/opt/tool",
    "svc": {"source": "https://example.com/tool",
            "source_hash": "sha256=" + "0" * 64},
    "systemd": {"units": {"main": {"Service": {"ExecStart": "/opt/tool/tool"}}}},
    "cron": {"gc": {"schedule": "@daily", "cmd": "true"}},
    "nginx": {"manage": True, "vhosts": {"web": {
        "names": ["tool.example.com"], "upstream": "127.0.0.1:9000",
        "auth_basic": [{"username": "admin", "password": "change-me"}]}}},
}}}
# when_pillar through the real lookup: only the instance whose key is present
# and true applies (a missing key once passed under Salt, not in pytest).
GATED = {"cron": {"gc": {"schedule": "@daily", "cmd": "true"}}, "install_dir": None}
for _name, _path in (("gmissing", "gate:absent"), ("goff", "gate:off"), ("gon", "gate:on")):
    APPSVC["instances"][_name] = dict(GATED, when_pillar=_path)
PILLAR = {"gate": {"off": False, "on": True}}

MINION = """\
root_dir: /tmp/saltroot
file_client: local
file_roots: {base: [/srv/states]}
pillar_roots: {base: [/srv/pillar]}
log_level: warning
"""

LOW_KEYS = ("state", "fun", "__id__", "__sls__", "__env__", "order")


def _show_low_sls(tmp_path, sls="appsvc", appsvc=None, pillar=None):
    result = _salt_call(tmp_path, ["state.show_low_sls", sls], appsvc, pillar)
    out = result.stdout
    assert result.returncode == 0 and "{" in out, result.stderr[-2000:] + out[-2000:]
    low = json.loads(out[out.index("{"):])["local"]
    assert isinstance(low, list), low          # a render error comes back as a list of strings
    return low


def _salt_call(tmp_path, args, appsvc=None, pillar=None):
    pillar_dir = tmp_path / "pillar"
    pillar_dir.mkdir(exist_ok=True)
    (tmp_path / "minion").write_text(MINION)
    (pillar_dir / "top.sls").write_text("base: {'*': [appsvc]}\n")
    data = dict(PILLAR if pillar is None else pillar,
                appsvc=APPSVC if appsvc is None else appsvc)
    (pillar_dir / "appsvc.sls").write_text(yaml.safe_dump(data, sort_keys=False))
    result = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "--entrypoint", "",
         "-v", "{}:/etc/salt/minion:ro".format(tmp_path / "minion"),
         "-v", "{}:/srv/pillar:ro".format(pillar_dir),
         "-v", "{}:/srv/states/appsvc:ro".format(os.path.realpath(ROOT)),
         IMAGE, "salt-call", "--local", "--out=json", *args],
        capture_output=True, text=True, timeout=300)
    return result


def _expected_chunk(entry):
    """The low chunk Salt should make of one plan entry (without LOW_KEYS)."""
    chunk = {}
    for key, value in entry["kwargs"].items():
        if key in REQUISITE_KEYS and value is not None:
            value = [{module: state_id} for module, state_id in value]
        chunk[key] = value
    chunk.setdefault("name", entry["id"])
    return chunk


def test_emit_hands_the_plan_to_salt_unchanged(tmp_path):
    low = _show_low_sls(tmp_path)
    plan = _build(APPSVC, pillar=PILLAR)

    assert [(c["state"], c["fun"], c["__id__"]) for c in low] == \
        [tuple(e["state"].split(".", 1)) + (e["id"],) for e in plan]
    orders = [c["order"] for c in low]
    assert orders == sorted(orders) and len(set(orders)) == len(orders)
    for chunk, entry in zip(low, plan):
        got = {k: v for k, v in chunk.items() if k not in LOW_KEYS}
        assert got == _expected_chunk(entry), entry["id"]

    # The cases this fixture exists for are really in it.
    by_id = {c["__id__"]: c for c in low}
    assert by_id["appsvc_tool_systemd_main_mark"]["onchanges_any"][0] == \
        {"file": "appsvc_tool_systemd_main_unit"}
    assert by_id["appsvc_tool_nginx_web_htpasswd"]["contents"].startswith("admin:$6$")
    assert "change-me" not in json.dumps(low)    # basic-auth passwords leave only hashed
    assert {c["state"] for c in low} >= {"file", "cmd", "cron"}
    gated = {name for name in ("gmissing", "goff", "gon")
             if any(c["__id__"].startswith("appsvc_{}_".format(name)) for c in low)}
    assert gated == {"gon"}


def test_stage_sls_entrypoints_and_multi_sls_apply(tmp_path):
    ep = {"api_url": "http://mq.internal:15672", "api_user": "admin", "api_password": "secret"}
    staged = {"instances": {
        "boot": {"install_dir": None, "stage": "bootstrap",
                 "cron": {"gc": {"schedule": "@daily", "cmd": "true"}},
                 "rabbitmq": {"defaults": ep, "vhosts": {"/boot": {}}}},
        "db": {"install_dir": None, "stage": "infra",
               "cron": {"gc": {"schedule": "@daily", "cmd": "true"}}},
        "vm": {"preset": "vmagent", "svc": {"version": "v1.100.0"}},
        "shop": {"install_dir": None,
                 "cron": {"gc": {"schedule": "@daily", "cmd": "true"}},
                 "rabbitmq": {"defaults": ep, "vhosts": {"/shop": {}}}},
    }}
    for stage in ("bootstrap", "infra", "monitoring", "app"):
        low = _show_low_sls(tmp_path, sls="appsvc." + stage, appsvc=staged, pillar={})
        plan = _build(staged, pillar={}, stage=stage)
        assert [(c["state"], c["fun"], c["__id__"]) for c in low] == \
            [tuple(e["state"].split(".", 1)) + (e["id"],) for e in plan]

    # Applying two stage SLS files in one Salt run with a shared RabbitMQ broker
    # succeeds without duplicate state IDs.
    combined = _show_low_sls(tmp_path, sls="appsvc.bootstrap,appsvc.app", appsvc=staged, pillar={})
    ids = [c["__id__"] for c in combined]
    assert len(ids) == len(set(ids))
    assert "appsvc_rabbitmq_bootstrap_mq.internal_15672" in ids
    assert "appsvc_rabbitmq_app_mq.internal_15672" in ids
    assert "appsvc_boot_cron_gc" in ids and "appsvc_shop_cron_gc" in ids
    assert not any(i.startswith("appsvc_vm_") or i.startswith("appsvc_db_") for i in ids)


def test_empty_stage_apply_exits_zero(tmp_path):
    # Salt exits non-zero for an SLS with no states; the stage's no-op keeps an
    # empty stage from looking failed (ADR 0031).
    staged = {"instances": {"shop": {"install_dir": None,
                                     "cron": {"gc": {"schedule": "@daily", "cmd": "true"}}}}}
    result = _salt_call(tmp_path, ["--retcode-passthrough", "state.apply", "appsvc.infra", "test=True"],
                        appsvc=staged, pillar={})
    assert result.returncode == 0, result.stderr[-2000:] + result.stdout[-2000:]
    assert "appsvc_stage_infra_empty" in result.stdout
