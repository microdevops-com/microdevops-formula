import pytest

from appsvc_blocks.venv import VENV_INLINE_REQUIREMENTS_NAME, python_venv, venv_requirement_paths
from appsvc_lib.plan import Plan


def test_venv_requirement_paths_inline_only():
    paths = venv_requirement_paths({"requirements": ["redis>=4.2"]}, "/opt/services/redis_check")
    assert paths == ["/opt/services/redis_check/" + VENV_INLINE_REQUIREMENTS_NAME]


def test_venv_requirement_paths_files_only():
    paths = venv_requirement_paths({"requirements_files": ["/opt/app/requirements.txt"]}, "/opt/app")
    assert paths == ["/opt/app/requirements.txt"]


def test_venv_requirement_paths_inline_before_files():
    paths = venv_requirement_paths(
        {"requirements": ["redis>=4.2"], "requirements_files": ["/opt/app/requirements.txt"]},
        "/opt/app")
    assert paths == [
        "/opt/app/" + VENV_INLINE_REQUIREMENTS_NAME,
        "/opt/app/requirements.txt",
    ]


def test_venv_requirement_paths_raises_when_both_empty():
    with pytest.raises(ValueError, match="nothing to install"):
        venv_requirement_paths({}, "/opt/app")


def test_venv_requirement_paths_strips_trailing_slash_on_install_dir():
    paths = venv_requirement_paths({"requirements": ["redis>=4.2"]}, "/opt/app/")
    assert paths == ["/opt/app/" + VENV_INLINE_REQUIREMENTS_NAME]


def _venv_state(user):
    plan = Plan()
    settings = {"install_dir": "/opt/app", "user": user,
                "venv": {"manage": True, "dir": "/opt/app/venv", "requirements": ["x"], "pkgs": []}}
    python_venv(plan, ["app"], settings)
    (state,) = [e for e in plan.states if e["id"] == "app_venv"]
    return state["kwargs"]


def test_venv_helper_runs_as_the_instance_user():
    assert _venv_state({"name": "app"})["runas"] == "app"


def test_venv_helper_has_no_runas_for_root():
    assert "runas" not in _venv_state({"name": "root"})
    assert "runas" not in _venv_state({})


@pytest.mark.parametrize("bad", [
    {"requirements": "PyYAML"},
    {"requirements_files": "/opt/app/requirements.txt"},
    {"requirements": ["x"], "pkgs": "python3-venv"},
    {"requirements": ["x"], "dir": ""},
    {"requirements": ["x"], "python": None},
    {"requirements": ["x"], "pip_args": ["--no-cache-dir"]},
])
def test_venv_rejects_wrong_field_types(bad):
    settings = {"install_dir": "/opt/app", "user": {"name": "root"},
                "venv": dict({"manage": True, "dir": "/opt/app/venv"}, **bad)}
    with pytest.raises(ValueError):
        python_venv(Plan(), ["app"], settings)
