"""The bundled presets' svc.version_check, run in bash against real version
output: a guard that matches the wrong release skips the extraction (a
downgrade to 1.2.3 over 1.2.30 would silently keep 1.2.30)."""

import os
import subprocess

import pytest
import yaml

from appsvc_lib.release import version_regex

PRESETS = os.path.join(os.path.dirname(__file__), "..", "presets")

# Captured from the installed binaries (2026-12), except vlserver/vlagent:
# VictoriaMetrics' shared build format, no host runs them yet.
OUTPUTS = {
    "exporter_mysqld": ("v0.21.0", "mysqld_exporter, version 0.21.0 (branch: HEAD, revision: "
                                   "8feed91b970d346a15c12f164957c8f9a0e3291e)\n  build user: root@c198b0be0503"),
    "exporter_node": ("v1.13.1", "node_exporter, version 1.13.1 (branch: HEAD, revision: "
                                 "0192dd896337e6eeb5935024cd5d8aec431caf3a)\n  build user: root@d3f5950ebf9a"),
    "exporter_redis": ("v1.99.0", 'time="2026-12-05T17:52:07+02:00" level=info msg="Redis Metrics Exporter '
                                  'v1.99.0    build date: 2026-11-24-04:53:38    sha1: be1ea15b0c57af5d905edd33f'
                                  '4cd452e829bc5c0    Go: go1.27.4    GOOS: linux    GOARCH: amd64"'),
    "vmagent": ("v1.157.0", "vmagent-20261120-184852-tags-v1.157.0-0-g1cc50e8a51"),
    "vmauth": ("v1.157.0", "vmauth-20261120-184852-tags-v1.157.0-0-g1cc50e8a51"),
    "vmserver": ("v1.157.0", "victoria-metrics-20261120-184852-tags-v1.157.0-0-g1cc50e8a51"),
    "vlserver": ("v1.40.0", "victoria-logs-20261120-184852-tags-v1.40.0-0-g1cc50e8a51"),
    "vlagent": ("v1.40.0", "vlagent-20261120-184852-tags-v1.40.0-0-g1cc50e8a51"),
    "grafana": ("12.4.5", "grafana version 12.4.5"),
}


def _check(preset):
    with open(os.path.join(PRESETS, preset + ".yaml")) as f:
        return yaml.safe_load(f)["svc"]["version_check"]


def _neighbours(tag):
    """Other releases whose text sits inside `tag`'s: an unanchored regex for
    any of them matches the binary that reports `tag`."""
    prefix = "v" if tag.startswith("v") else ""
    version = tag[len(prefix):]
    parts = version.split(".")
    found = {".".join(parts[:-1]), ".".join(parts[1:])}      # 1.13.1 -> 1.13, 13.1
    if len(parts[-1]) > 1:
        found.add(version[:-1])                              # 1.2.30 -> 1.2.3
    if len(parts[0]) > 1:
        found.add(version[1:])                               # 12.4.5 -> 2.4.5
    return sorted(prefix + v for v in found if v.count(".") >= 1)


def _run(check, tag, output):
    scope = {"binary": "fake", "tag": tag, "tag_vstrip": tag.lstrip("v"),
             "tag_re": version_regex(tag), "tag_vstrip_re": version_regex(tag.lstrip("v"))}
    command = 'fake() { printf "%s\\n" "$OUTPUT"; }; ' + check.format(**scope)
    return subprocess.run(["bash", "-c", command], env=dict(os.environ, OUTPUT=output)).returncode == 0


def test_every_preset_with_a_version_check_is_covered():
    have = {f[:-5] for f in os.listdir(PRESETS) if f.endswith(".yaml")
            and "version_check" in (yaml.safe_load(open(os.path.join(PRESETS, f))).get("svc") or {})}
    assert have == set(OUTPUTS)


@pytest.mark.parametrize("preset", sorted(OUTPUTS))
def test_version_check_matches_its_own_release(preset):
    tag, output = OUTPUTS[preset]
    assert _run(_check(preset), tag, output)


@pytest.mark.parametrize("preset", sorted(OUTPUTS))
def test_version_check_rejects_neighbouring_releases(preset):
    # The binary reports `tag`; the requested release is another one.
    tag, output = OUTPUTS[preset]
    others = _neighbours(tag)
    assert others
    for other in others:
        assert not _run(_check(preset), other, output), other


@pytest.mark.parametrize("preset", sorted(OUTPUTS))
def test_version_check_dots_are_dots(preset):
    tag, output = OUTPUTS[preset]
    version = tag.lstrip("v")
    assert not _run(_check(preset), tag, output.replace(version, version.replace(".", "x")))


@pytest.mark.parametrize("wanted,reported,match", [
    ("1.2.3", "version 1.2.3 (branch", True),
    ("1.2.3", "tags-v1.2.3-0-g1", True),
    ("1.2.3", "1.2.3", True),
    ("1.2.3", "version 1.2.30", False),
    ("1.2.30", "version 1.2.3", False),
    ("1.2.3", "version 11.2.3", False),
    ("1.2.3", "version 1.2.3.4", False),
    ("1.2.3", "version 1x2x3", False),
    ("v1.2.3", "v1.2.3", True),
    ("v1.2.3", "1.2.3", False),
    ("1.2.3-rc.1", "version 1.2.3-rc.1 (", True),
    ("1.2.3-rc.1", "version 1.2.3-rc.10", False),
])
def test_version_regex(wanted, reported, match):
    command = '[[ $REPORTED =~ {} ]]'.format(version_regex(wanted))
    assert (subprocess.run(["bash", "-c", command], env=dict(os.environ, REPORTED=reported)).returncode == 0) is match
