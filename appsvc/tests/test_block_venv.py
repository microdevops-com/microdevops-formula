import pytest

from appsvc_blocks.venv import VENV_INLINE_REQUIREMENTS_NAME, venv_requirement_paths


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
