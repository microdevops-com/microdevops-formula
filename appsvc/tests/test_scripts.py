"""Helpers run via blocks/script.py (cmd.script, template=jinja): Salt renders
the whole file through Jinja to fill the shebang, so any other Jinja token in
the Python source would be rewritten on the host at apply time."""
import glob
import os
import re

import pytest

SCRIPTS = sorted(glob.glob(os.path.join(os.path.dirname(__file__), "..", "files", "scripts", "appsvc_*", "*.py")))
SHEBANG = "#!{{ grains['pythonexecutable'] }}\n"
JINJA_TOKEN = re.compile(r"\{\{|\{%|\{#|\}\}|%\}|#\}")


def test_helpers_found():
    assert {os.path.basename(path) for path in SCRIPTS} >= {"appsvc_unit.py", "appsvc_venv.py", "appsvc_activate.py", "appsvc_acme.py", "appsvc_rabbitmq.py"}


@pytest.mark.parametrize("path", SCRIPTS, ids=os.path.basename)
def test_helper_has_jinja_only_in_shebang(path):
    with open(path) as handle:
        lines = handle.readlines()
    assert lines[0] == SHEBANG
    found = [(number, line.rstrip()) for number, line in enumerate(lines[1:], 2) if JINJA_TOKEN.search(line)]
    assert not found, "Jinja syntax outside the shebang: {}".format(found)
