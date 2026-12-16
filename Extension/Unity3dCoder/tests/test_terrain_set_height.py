"""Mocked-CLI tests for the 26th Unity3dCoder tool ``unity3d.coder.terrain_set_height``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_TerrainSetHeight.cs`` script and writes the Unity
``-logFile`` + the JSON result file (``<logFile>.result.json``) that mirrors
what the C# script would read back from ``TerrainData.GetHeights()``.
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

SCRIPT_NAME = "AetherTools_TerrainSetHeight.cs"
METHOD = "AetherTools_TerrainSetHeight.SetHeight"
TIMEOUT = 180
LOG_NAME = "unity_terrain_set_height.log"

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
        f"--- !u!1 &{go_id}\n"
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
    return _load_module(TOOLS_PATH, "_unity3d_coder_terrain_height_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_terrain_height_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    scene = _write(
        root / SCENE_REL,
        _scene_text(_go_block("Ground"), _terrain_go_block(TERRAIN_NAME)),
    )
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "scene": scene, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.TerrainSetHeightTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + writes log/result JSON."""

    def __init__(
        self, workspace, *, result=None, log_text="", raises=None, returncode=0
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
                "fileFormatVersion: 2\nguid: " + "8" * 32 + "\n",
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


def _ok_result(**overrides):
    base = {
        "status": "ok",
        "terrain_name": TERRAIN_NAME,
        "mode": "raise",
        "terrain_data": "Assets/Terrain/Terrain_Pulau.asset",
        "heightmap_resolution": 513,
        "changed": 4200,
        "inside_count": 4200,
        "center_sample_x": 50.0,
        "center_sample_z": 50.0,
        "center_distance": 0.0,
        "center_before": 0.0,
        "center_after": 5.0,
        "expected_center_delta": 5.0,
        "inside_min_after": 0.0,
        "inside_max_after": 5.0,
        "edge_before": 0.0,
        "edge_after": 0.0,
        "edge_distance": 70.71,
        "edge_outside": True,
        "saved": True,
    }
    base.update(overrides)
    return base


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "terrain_name": TERRAIN_NAME,
        "mode": "raise",
        "center_x": 50,
        "center_z": 50,
        "radius": 20,
        "strength": 5,
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.terrain_set_height"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in (
        "terrain_name",
        "mode",
        "center_x",
        "center_z",
        "radius",
        "strength",
        "target_height",
    ):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {
        "terrain_name",
        "mode",
        "center_x",
        "center_z",
        "radius",
    }
    for mode in ("raise", "lower", "flatten", "smooth", "custom"):
        assert mode in tool.description


# ---------------------------------------------------------------------------
# generated C# script
# ---------------------------------------------------------------------------
def test_generated_script_uses_get_and_set_heights(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_TerrainSetHeight" in script
    assert "public static void SetHeight()" in script
    assert "data.GetHeights(0, 0, res, res)" in script
    assert "data.SetHeights(0, 0, heights)" in script
    assert 'ModeName == "raise"' in script or "world + Strength * t" in script
    assert 'ModeName == "lower"' in script
    assert 'ModeName == "flatten"' in script
    assert 'ModeName == "smooth"' in script
    assert 'ModeName == "custom"' in script
    assert "1f - (dist / Radius)" in script
    assert "NeighborAverage(original, i, j, res, maxY)" in script
    assert "EditorSceneManager.SaveScene(scene)" in script
    assert "if (dist > Radius) { continue; }" in script
    assert out["status"] == "ok", out


def test_generated_script_embeds_mode_and_parameters(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result())
    _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        mode="flatten",
        center_x=50,
        center_z=50,
        radius=10,
        target_height=3,
    )
    script = cli.script_texts[0]
    assert 'private const string ModeName = @"flatten";' in script
    assert 'private const string TerrainName = @"' + TERRAIN_NAME + '";' in script
    assert 'private const string ScenePath = @"' + SCENE_REL + '";' in script
    assert "private const float CenterX = 50.0f;" in script
    assert "private const float CenterZ = 50.0f;" in script
    assert "private const float Radius = 10.0f;" in script
    assert "private const float TargetHeight = 3.0f;" in script


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), log_text="Unity batchmode log\n")
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)

    assert cli.script_existed == [True]
    command = cli.commands[0]
    assert command[1:5] == ["-batchmode", "-nographics", "-quit", "-projectPath"]
    assert command[6] == "-executeMethod"
    assert command[7] == METHOD
    assert command[9].replace("\\", "/").endswith(LOG_NAME)
    assert cli.timeouts == [TIMEOUT]

    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()

    assert out["status"] == "ok", out
    assert out["tool"] == "unity3d.coder.terrain_set_height"
    assert out["terrain_name"] == TERRAIN_NAME
    assert out["mode"] == "raise"
    assert out["center_delta"] == 5.0
    assert out["edge_before"] == 0.0
    assert out["edge_after"] == 0.0
    assert out["changed_cells"] == 4200
    assert out["scene_verified"] is True
    assert out["unity_status"] == "ok"
    assert out["unity_launched"] is True


def test_raise_example_50_50_radius_20_strength_5(tool, workspace, tools_module, monkeypatch):
    """raise tengah (50,50) radius 20 strength 5 -> tengah naik 5, pinggir tetap."""
    cli = FakeCli(workspace, result=_ok_result(mode="raise"))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)

    script = cli.script_texts[0]
    assert 'private const string ModeName = @"raise";' in script
    assert "private const float Strength = 5.0f;" in script
    assert "private const float Radius = 20.0f;" in script

    assert out["status"] == "ok", out
    assert out["center_before"] == 0.0
    assert out["center_after"] == 5.0
    assert out["center_delta"] == 5.0
    assert out["expected_center_delta"] == 5.0
    assert out["edge_after"] == out["edge_before"]


def test_flatten_sets_inside_radius_to_target(tool, workspace, tools_module, monkeypatch):
    """flatten tengah (50,50) radius 10 target 3 -> dalam radius jadi 3 semua."""
    cli = FakeCli(
        workspace,
        result=_ok_result(
            mode="flatten",
            center_before=0.0,
            center_after=3.0,
            expected_center_delta=3.0,
            inside_min_after=3.0,
            inside_max_after=3.0,
        ),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        mode="flatten",
        center_x=50,
        center_z=50,
        radius=10,
        target_height=3,
    )
    assert out["status"] == "ok", out
    assert out["mode"] == "flatten"
    assert out["target_height"] == 3.0
    assert out["center_after"] == 3.0
    assert out["edge_after"] == out["edge_before"]


def test_lower_decreases_height(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(
            mode="lower",
            center_before=6.0,
            center_after=1.0,
            expected_center_delta=-5.0,
            inside_min_after=1.0,
            inside_max_after=6.0,
        ),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        mode="lower",
    )
    assert out["status"] == "ok", out
    assert out["mode"] == "lower"
    assert out["center_delta"] == -5.0


def test_smooth_blurs_neighbours(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(
            mode="smooth",
            center_before=4.0,
            center_after=2.5,
            expected_center_delta=-1.5,
            inside_min_after=1.0,
            inside_max_after=4.0,
        ),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        mode="smooth",
        strength=None,
    )
    assert out["status"] == "ok", out
    assert out["mode"] == "smooth"
    assert out["center_after"] == 2.5


def test_custom_profile_uses_target_plus_strength(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result(
            mode="custom",
            center_before=0.0,
            center_after=3.0,
            expected_center_delta=3.0,
            inside_min_after=1.0,
            inside_max_after=3.0,
        ),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        mode="custom",
        strength=2,
        target_height=1,
    )
    assert out["status"] == "ok", out
    assert out["mode"] == "custom"
    assert out["center_after"] == 3.0


# ---------------------------------------------------------------------------
# verification failures
# ---------------------------------------------------------------------------
def test_center_delta_mismatch_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(center_after=2.0, expected_center_delta=5.0))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi terrain_set_height gagal" in out["reason"]
    assert "tengah" in out["reason"]


def test_edge_changed_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(edge_after=0.5))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "pinggir" in out["reason"]


def test_edge_inside_radius_is_ignored(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(edge_after=1.5, edge_outside=False))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    assert out["edge_outside"] is False


def test_flatten_inside_variation_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result(
            mode="flatten",
            center_before=0.0,
            center_after=3.0,
            expected_center_delta=3.0,
            inside_min_after=1.0,
            inside_max_after=3.0,
        ),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        mode="flatten",
        radius=10,
        target_height=3,
    )
    assert out["status"] == "error"
    assert "flatten" in out["reason"]


def test_no_changed_cells_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(changed=0))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "tidak ada titik yang berubah" in out["reason"]


# ---------------------------------------------------------------------------
# guards
# ---------------------------------------------------------------------------
def test_terrain_not_found_returns_clear_error(
    tool, workspace, tools_module, monkeypatch
):
    _write(workspace["scene"], _scene_text(_go_block("Ground")))
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "NOT_FOUND"
    assert TERRAIN_NAME in out["reason"]
    assert cli.commands == []


def test_invalid_mode_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        mode="explode",
    )
    assert out["status"] == "error"
    assert "mode" in out["reason"]
    assert cli.commands == []


def test_flatten_requires_target_height(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        mode="flatten",
        target_height=None,
    )
    assert out["status"] == "error"
    assert "target_height" in out["reason"]
    assert cli.commands == []


def test_raise_requires_strength(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        strength=None,
    )
    assert out["status"] == "error"
    assert "strength" in out["reason"]
    assert cli.commands == []


def test_non_positive_radius_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        radius=0,
    )
    assert out["status"] == "error"
    assert "radius" in out["reason"]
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
            terrain_name="  ",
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


def test_timeout_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace, raises=subprocess.TimeoutExpired(cmd=["Unity.exe"], timeout=TIMEOUT)
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "timeout" in out["reason"].lower()


def test_unity_error_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "ERROR", "reason": "boom"})
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "boom" in out["reason"]


def test_unity_not_found_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result={"status": "NOT_FOUND", "terrain_name": TERRAIN_NAME})
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "NOT_FOUND"
