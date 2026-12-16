"""Mocked-CLI tests for the 23rd Unity3dCoder tool ``unity3d.coder.navmesh_bake``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_NavMeshBake.cs`` script and writes the Unity
``-logFile`` plus the JSON result file (``<logFile>.result.json``).

A scene without a ``Ground`` GameObject must answer a clear error instead of
crashing — and Unity must not even be launched in that case.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

_THIS = Path(__file__).resolve()
EXT_DIR = _THIS.parents[1]
REPO_ROOT = _THIS.parents[3]

if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from agent_ai.tools.base import ToolValidationError  # noqa: E402

TOOLS_PATH = EXT_DIR / "tools" / "unity_tools.py"
SERVICE_PATH = EXT_DIR / "services" / "unity_service.py"

SCRIPT_NAME = "AetherTools_NavMeshBake.cs"
METHOD = "AetherTools_NavMeshBake.Bake"
TIMEOUT = 180
LOG_NAME = "unity_navmesh_bake.log"

SCENE_REL = "Assets/Scenes/SampleScene.unity"

GROUND_ID, GROUND_TRANSFORM = 100, 400


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _go_block(name, file_id=GROUND_ID, transform_id=GROUND_TRANSFORM) -> str:
    return (
        f"--- !u!1 &{file_id}\n"
        "GameObject:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_Name: {name}\n"
        "  m_TagString: Untagged\n"
        "  m_IsActive: 1\n"
        f"--- !u!4 &{transform_id}\n"
        "Transform:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {file_id}}}\n"
        "  m_LocalPosition: {x: 0, y: 0, z: 0}\n"
        "  m_Father: {fileID: 0}\n"
    )


def _scene_text(*blocks) -> str:
    header = "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n"
    return header + "".join(blocks)


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


@pytest.fixture(scope="module")
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_navmesh_bake_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_navmesh_bake_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    scene = _write(root / SCENE_REL, _scene_text(_go_block("Ground")))
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "scene": scene, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.NavMeshBakeTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + writes log/result JSON."""

    def __init__(
        self,
        workspace,
        *,
        result=None,
        log_text="",
        raises=None,
        returncode=0,
    ) -> None:
        self.root = Path(workspace["root"])
        self.result = result
        self.log_text = log_text
        self.raises = raises
        self.returncode = returncode
        self.commands = []
        self.timeouts = []
        self.script_existed = []
        self.script_texts = []

    @staticmethod
    def _value_after(command, flag):
        return command[command.index(flag) + 1]

    def __call__(self, command, timeout):
        self.commands.append(list(command))
        self.timeouts.append(timeout)
        script = self.root / "Assets" / "Editor" / SCRIPT_NAME
        existed = script.is_file()
        self.script_existed.append(existed)
        self.script_texts.append(script.read_text(encoding="utf-8") if existed else "")
        if existed:
            _write(
                script.with_name(script.name + ".meta"),
                "fileFormatVersion: 2\nguid: " + "5" * 32 + "\n",
            )
        log_path = Path(self._value_after(command, "-logFile"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(self.log_text, encoding="utf-8")
        if self.raises is not None:
            raise self.raises
        if self.result is not None:
            result_path = log_path.with_name(log_path.name + ".result.json")
            result_path.write_text(json.dumps(self.result), encoding="utf-8")
        return subprocess.CompletedProcess(command, self.returncode, "", "")


def _ok_result(vertices=126, triangles=24):
    return {
        "status": "ok",
        "scene": SCENE_REL,
        "vertices": vertices,
        "triangles": triangles,
        "saved": True,
    }


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "scene_name": "SampleScene",
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.navmesh_bake"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in ("scene_name", "editor_path"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"scene_name"}


# ---------------------------------------------------------------------------
# generated C# script (NavMeshBuilder.BuildNavMesh + SaveScene)
# ---------------------------------------------------------------------------
def test_generated_script_bakes_navmesh(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_NavMeshBake" in script
    assert "public static void Bake()" in script
    assert 'private const string ScenePath = @"' + SCENE_REL + '";' in script
    assert 'private const string GroundName = @"Ground";' in script
    assert "UnityEditor.AI.NavMeshBuilder" in script
    assert "BuildNavMesh" in script
    assert "UnityEngine.AI.NavMesh" in script
    assert "CalculateTriangulation" in script
    assert 'Field("status", "NO_GROUND")' in script
    assert 'Field("status", "NAVMESH_MODULE_MISSING")' in script
    assert "EditorSceneManager.SaveScene(scene)" in script
    assert out["status"] == "ok", out


def test_generated_script_uses_reflection_for_the_navmesh_api(
    tool, workspace, tools_module, monkeypatch
):
    """The temporary script must compile even when the AI module is absent."""
    cli = FakeCli(workspace, result=_ok_result())
    _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert "using System.Reflection;" in script
    assert "private static MethodInfo FindStatic(string typeName, string methodName)" in script
    assert "private static int TriangulationLength(string fieldName)" in script
    assert "using UnityEngine.AI;" not in script


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        log_text="Unity batchmode log\nExiting batchmode.\n",
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)

    assert cli.script_existed == [True]
    command = cli.commands[0]
    assert command[0] == str(workspace["editor"])
    assert command[1:5] == ["-batchmode", "-nographics", "-quit", "-projectPath"]
    assert command[5] == str(workspace["root"])
    assert command[6] == "-executeMethod"
    assert command[7] == METHOD
    assert command[8] == "-logFile"
    assert command[9].replace("\\", "/").endswith(LOG_NAME)
    assert cli.timeouts == [TIMEOUT]

    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()

    assert out["status"] == "ok", out
    assert out["tool"] == "unity3d.coder.navmesh_bake"
    assert out["ground"] == "Ground"
    assert out["navmesh_vertices"] == 126
    assert out["navmesh_triangles"] == 24
    assert out["navmesh_data_created"] is True
    assert out["navmesh_verified"] is True
    assert out["saved"] is True
    assert out["unity_status"] == "ok"
    assert out["unity_launched"] is True


def test_scene_name_is_resolved_to_a_scene_path(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    assert out["scene"].replace("\\", "/").endswith(SCENE_REL)


def test_explicit_scene_path_is_accepted(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        scene_name=str(workspace["scene"]),
    )
    assert out["status"] == "ok", out


def test_temp_script_removed_when_cli_raises(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, raises=OSError("unity exploded"))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "gagal dijalankan" in out["reason"]
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()


# ---------------------------------------------------------------------------
# Ground guard (clear error, no crash, Unity not launched)
# ---------------------------------------------------------------------------
def test_scene_without_ground_returns_clear_error(tool, workspace, tools_module, monkeypatch):
    _write(workspace["scene"], _scene_text(_go_block("Kubus")))
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "NO_GROUND"
    assert "Ground" in out["reason"]
    assert cli.commands == []


def test_empty_scene_returns_clear_error(tool, workspace, tools_module, monkeypatch):
    _write(workspace["scene"], _scene_text())
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "NO_GROUND"
    assert cli.commands == []


def test_unknown_scene_name_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        scene_name="TidakAda",
    )
    assert out["status"] == "error"
    assert "tidak ditemukan di bawah Assets/" in out["reason"]
    assert cli.commands == []


def test_ambiguous_scene_name_is_rejected(tool, workspace, tools_module, monkeypatch):
    _write(
        workspace["root"] / "Assets" / "Scenes" / "Lama" / "SampleScene.unity",
        _scene_text(_go_block("Ground")),
    )
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "ambigu" in out["reason"]
    assert cli.commands == []


def test_blank_scene_name_raises_validation_error(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            scene_name="   ",
        )
    assert cli.commands == []


# ---------------------------------------------------------------------------
# verification + Unity statuses + CLI failures
# ---------------------------------------------------------------------------
def test_empty_navmesh_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(vertices=0, triangles=0))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi NavMesh gagal" in out["reason"]
    assert out["unity_status"] == "NAVMESH_EMPTY"


def test_unity_navmesh_empty_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result={
            "status": "NAVMESH_EMPTY",
            "scene": SCENE_REL,
            "vertices": 0,
            "triangles": 0,
            "saved": False,
        },
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "NAVMESH_EMPTY" in out["reason"]
    assert out["unity_status"] == "NAVMESH_EMPTY"


def test_unity_module_missing_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace, result={"status": "NAVMESH_MODULE_MISSING", "scene": SCENE_REL}
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "NAVMESH_MODULE_MISSING" in out["reason"]


def test_unity_error_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "ERROR", "reason": "boom"})
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "boom" in out["reason"]


def test_timeout_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace, raises=subprocess.TimeoutExpired(cmd=["Unity.exe"], timeout=TIMEOUT)
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "timeout" in out["reason"].lower()
    assert out["command"][7] == METHOD


def test_missing_result_json_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=None, log_text="some unity log\n")
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "tidak menulis file hasil JSON" in out["reason"]
    assert out["log_tail"] == ["some unity log"]


def test_missing_editor_path_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["tmp"] / "NoSuch" / "Unity.exe"),
    )
    assert out["status"] == "error"
    assert "editor_path tidak ditemukan" in out["reason"]
    assert cli.commands == []
