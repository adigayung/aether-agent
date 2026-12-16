"""Mocked-CLI tests for the 25th Unity3dCoder tool ``unity3d.coder.terrain_create``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_TerrainCreate.cs`` script, writes the Unity
``-logFile`` + the JSON result file (``<logFile>.result.json``) and — to mimic
``EditorSceneManager.SaveScene`` — rewrites the scene with the new Terrain
GameObject.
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

SCRIPT_NAME = "AetherTools_TerrainCreate.cs"
METHOD = "AetherTools_TerrainCreate.CreateTerrain"
TIMEOUT = 120
LOG_NAME = "unity_terrain_create.log"

SCENE_REL = "Assets/Scenes/SampleScene.unity"
TERRAIN_NAME = "Terrain_Pulau"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _scene_text(*blocks) -> str:
    header = "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n"
    return header + "".join(blocks)


def _go_block(name: str, file_id: int = 100, transform_id: int = 101) -> str:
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


def _terrain_go_block(
    name: str,
    go_id: int = 2000,
    transform_id: int = 2001,
    terrain_id: int = 2002,
    collider_id: int = 2003,
) -> str:
    return (
        _go_block("Ground")
        + f"--- !u!1 &{go_id}\n"
        "GameObject:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_Name: {name}\n"
        "  m_TagString: Untagged\n"
        "  m_IsActive: 1\n"
        f"--- !u!4 &{transform_id}\n"
        "Transform:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {go_id}}}\n"
        "  m_LocalPosition: {x: 0, y: 0, z: 0}\n"
        "  m_Father: {fileID: 0}\n"
        f"--- !u!218 &{terrain_id}\n"
        "Terrain:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {go_id}}}\n"
        "  m_Enabled: 1\n"
        f"--- !u!154 &{collider_id}\n"
        "TerrainCollider:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {go_id}}}\n"
        "  m_Enabled: 1\n"
    )


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


@pytest.fixture(scope="module")
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_terrain_create_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_terrain_create_service")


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
    return tools_module.TerrainCreateTool(service, root=workspace["root"])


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
        scene_after=None,
    ) -> None:
        self.root = Path(workspace["root"])
        self.scene = Path(workspace["scene"])
        self.result = result
        self.log_text = log_text
        self.raises = raises
        self.returncode = returncode
        self.scene_after = scene_after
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
                "fileFormatVersion: 2\nguid: " + "7" * 32 + "\n",
            )
        log_path = Path(self._value_after(command, "-logFile"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(self.log_text, encoding="utf-8")
        if self.raises is not None:
            raise self.raises
        if self.result is not None:
            result_path = log_path.with_name(log_path.name + ".result.json")
            result_path.write_text(json.dumps(self.result), encoding="utf-8")
        if self.scene_after is not None:
            self.scene.write_text(self.scene_after, encoding="utf-8")
        return subprocess.CompletedProcess(command, self.returncode, "", "")


def _ok_result(
    terrain_name: str = TERRAIN_NAME,
    width: float = 100.0,
    depth: float = 100.0,
    height: float = 10.0,
    created: bool = True,
    asset: str | None = None,
):
    return {
        "status": "ok",
        "terrain_name": terrain_name,
        "terrain_data": asset if asset is not None else f"Assets/Terrain/{terrain_name}.asset",
        "file_id": "2000",
        "terrain_data_created": created,
        "saved": True,
        "width": width,
        "depth": depth,
        "height": height,
        "heightmap_resolution": 513,
    }


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "scene_name": "SampleScene",
        "terrain_name": TERRAIN_NAME,
        "width": 100,
        "length": 100,
        "height_max": 10,
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.terrain_create"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in ("scene_name", "terrain_name", "width", "length", "height_max"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {
        "scene_name",
        "terrain_name",
        "width",
        "length",
        "height_max",
    }


# ---------------------------------------------------------------------------
# generated C# script
# ---------------------------------------------------------------------------
def test_generated_script_creates_terrain(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(_terrain_go_block(TERRAIN_NAME)),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_TerrainCreate" in script
    assert "public static void CreateTerrain()" in script
    assert 'private const string ScenePath = @"' + SCENE_REL + '";' in script
    assert 'private const string TerrainName = @"' + TERRAIN_NAME + '";' in script
    assert "TerrainData" in script
    assert "new Vector3(WidthValue, HeightMaxValue, LengthValue)" in script
    assert "data.size = " in script
    assert "Terrain.CreateTerrainGameObject(data)" in script
    assert "TerrainCollider" in script
    assert "GameObject.Find(TerrainName)" in script
    assert 'Field("status", "ALREADY_EXISTS")' in script
    assert "EditorSceneManager.SaveScene(scene)" in script
    assert out["status"] == "ok", out


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        log_text="Unity batchmode log\nExiting batchmode.\n",
        scene_after=_scene_text(_terrain_go_block(TERRAIN_NAME)),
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
    assert out["tool"] == "unity3d.coder.terrain_create"
    assert out["terrain_name"] == TERRAIN_NAME
    assert out["terrain_data"].endswith("Terrain_Pulau.asset")
    assert out["width"] == 100.0
    assert out["length"] == 100.0
    assert out["height_max"] == 10.0
    assert out["terrain_data_created"] is True
    assert out["saved"] is True
    assert out["scene_verified"] is True
    assert out["unity_status"] == "ok"
    assert out["unity_launched"] is True
    assert out["file_id"] == "2000"


def test_scene_name_is_resolved_to_a_scene_path(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(_terrain_go_block(TERRAIN_NAME)),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    assert out["scene"].replace("\\", "/").endswith(SCENE_REL)


def test_explicit_scene_path_is_accepted(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(_terrain_go_block(TERRAIN_NAME)),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        scene_name=str(workspace["scene"]),
    )
    assert out["status"] == "ok", out


# ---------------------------------------------------------------------------
# ALREADY_EXISTS (pre-check + Unity status)
# ---------------------------------------------------------------------------
def test_existing_terrain_returns_already_exists(tool, workspace, tools_module, monkeypatch):
    _write(workspace["scene"], _scene_text(_terrain_go_block(TERRAIN_NAME)))
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "ALREADY_EXISTS"
    assert "ALREADY_EXISTS" in out["reason"]
    assert cli.commands == []


def test_unity_already_exists_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result={"status": "ALREADY_EXISTS", "terrain_name": TERRAIN_NAME},
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "ALREADY_EXISTS"
    assert TERRAIN_NAME in out["reason"]


# ---------------------------------------------------------------------------
# verification
# ---------------------------------------------------------------------------
def test_size_mismatch_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(width=50.0, depth=50.0, height=3.0),
        scene_after=_scene_text(_terrain_go_block(TERRAIN_NAME)),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi terrain gagal" in out["reason"]
    assert "size.width" in out["reason"]


def test_missing_terrain_data_asset_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result(created=False, asset="Terrain_Pulau"),
        scene_after=_scene_text(_terrain_go_block(TERRAIN_NAME)),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi terrain gagal" in out["reason"]
    assert "TerrainData" in out["reason"]


def test_scene_without_saved_terrain_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    # Unity claims ok but the scene was never updated with the Terrain object.
    cli = FakeCli(workspace, result=_ok_result(), scene_after=None)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi terrain gagal" in out["reason"]
    assert TERRAIN_NAME in out["reason"]


# ---------------------------------------------------------------------------
# argument / path guards
# ---------------------------------------------------------------------------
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


def test_non_positive_width_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        width=0,
    )
    assert out["status"] == "error"
    assert "width" in out["reason"]
    assert cli.commands == []


def test_blank_terrain_name_raises_validation_error(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            terrain_name="   ",
        )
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


# ---------------------------------------------------------------------------
# CLI failures
# ---------------------------------------------------------------------------
def test_temp_script_removed_when_cli_raises(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, raises=OSError("unity exploded"))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "gagal dijalankan" in out["reason"]
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()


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


def test_unity_error_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "ERROR", "reason": "boom"})
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "boom" in out["reason"]
