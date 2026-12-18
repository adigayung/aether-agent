"""Regression tests: Unity tidak boleh dijalankan dengan -projectPath = folder AETHER.

Insiden: mock pada test Unity3dCoder gagal terpasang, lalu Unity Editor asli
dijalankan dengan ``-projectPath J:\\AETHER_DI_EDIT\\aether-agent``. Unity
menulis ``Library/``, ``Packages/``, ``ProjectSettings/``, ``UserSettings/`` dan
``Logs/`` ke dalam repo AETHER.

Yang diuji:
* ``scene_tools._assert_unity_project_path`` menolak command yang menunjuk repo AETHER;
* ``_unity_launch_block_reason`` menerima project Unity user biasa;
* ``_run_unity_cli`` berhenti sebelum ``subprocess.run`` bila projectPath = AETHER;
* ``conftest.py`` menggagalkan test yang mencoba memanggil Unity.exe asli.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_THIS = Path(__file__).resolve()
EXT_DIR = _THIS.parents[1]
REPO_ROOT = _THIS.parents[3]

if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

SCENE_TOOLS_PATH = EXT_DIR / "tools" / "scene_tools.py"


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


@pytest.fixture(scope="module")
def scene_module():
    existing = sys.modules.get("scene_tools")
    if existing is not None:
        return existing
    return _load_module(SCENE_TOOLS_PATH, "scene_tools")


def _unity_command(project_path: Path) -> list:
    return [
        r"C:\Program Files\Unity\Hub\Editor\2022.3.20f1\Editor\Unity.exe",
        "-batchmode",
        "-nographics",
        "-quit",
        "-projectPath",
        str(project_path),
        "-executeMethod",
        "AetherTools_X.Run",
        "-logFile",
        str(project_path / "unity.log"),
    ]


def test_block_reason_rejects_aether_repo_root(scene_module):
    reason = scene_module._unity_launch_block_reason(REPO_ROOT)
    assert "AETHER" in reason
    assert "Unity TIDAK dijalankan" in reason


def test_block_reason_accepts_real_unity_project(scene_module, tmp_path):
    project = tmp_path / "My project"
    (project / "Assets").mkdir(parents=True)
    (project / "ProjectSettings").mkdir()
    (project / "ProjectSettings" / "ProjectVersion.txt").write_text(
        "m_EditorVersion: 2022.3.20f1\n", encoding="utf-8"
    )
    assert scene_module._unity_launch_block_reason(project) == ""


def test_assert_unity_project_path_blocks_aether_root(scene_module):
    with pytest.raises(RuntimeError) as info:
        scene_module._assert_unity_project_path(_unity_command(REPO_ROOT))
    assert "AETHER" in str(info.value)


def test_assert_unity_project_path_allows_user_project(scene_module, tmp_path):
    project = tmp_path / "My project"
    project.mkdir()
    scene_module._assert_unity_project_path(_unity_command(project))


def test_run_unity_cli_does_not_spawn_for_aether_root(scene_module, monkeypatch):
    calls = []

    def _fake_run(command, **kwargs):  # pragma: no cover - must not be called
        calls.append(command)
        raise AssertionError("subprocess.run harusnya TIDAK dipanggil")

    monkeypatch.setattr("subprocess.run", _fake_run)
    with pytest.raises(RuntimeError):
        scene_module._run_unity_cli(_unity_command(REPO_ROOT), 60)
    assert calls == []


def test_conftest_guard_blocks_real_unity_launch(scene_module, tmp_path):
    """conftest autouse fixture harus menghentikan pemanggilan Unity.exe asli."""
    import subprocess

    with pytest.raises(AssertionError) as info:
        subprocess.run(_unity_command(tmp_path))
    assert "Unity" in str(info.value)
