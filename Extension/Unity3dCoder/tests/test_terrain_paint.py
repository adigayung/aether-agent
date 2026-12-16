"""Mocked-CLI tests for the 27th Unity3dCoder tool ``unity3d.coder.terrain_paint``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_TerrainPaint.cs`` script and writes the Unity
``-logFile`` + the JSON result file (``<logFile>.result.json``) that mirrors the
alphamap read-back of the C# script.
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

SCRIPT_NAME = "AetherTools_TerrainPaint.cs"
METHOD = "AetherTools_TerrainPaint.Paint"
TIMEOUT = 180
LOG_NAME = "unity_terrain_paint.log"

SCENE_REL = "Assets/Scenes/SampleScene.unity"
TERRAIN_NAME = "Terrain_Pulau"

PASIR = "Assets/Textures/Pasir.png"
RUMPUT = "Assets/Textures/Rumput.png"
BATU = "Assets/Textures/Batu.png"
TANAH = "Assets/Textures/Tanah.png"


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
    return _load_module(TOOLS_PATH, "_unity3d_coder_terrain_paint_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_terrain_paint_service")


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
    for texture in (PASIR, RUMPUT, BATU, TANAH):
        _write(root / texture, "fake png bytes")
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "scene": scene, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.TerrainPaintTool(service, root=workspace["root"])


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
                "fileFormatVersion: 2\nguid: " + "9" * 32 + "\n",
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


def _ok_result(
    layer_count: int = 3,
    layer_cells=None,
    total_cells: int = 262144,
    unmatched: int = 0,
    mismatches: int = 0,
):
    return {
        "status": "ok",
        "terrain_name": TERRAIN_NAME,
        "terrain_data": "Assets/Terrain/Terrain_Pulau.asset",
        "layer_count": layer_count,
        "alphamap_resolution": 512,
        "total_cells": total_cells,
        "verified_cells": total_cells - unmatched,
        "unmatched_cells": unmatched,
        "mismatches": mismatches,
        "layer_cells": layer_cells if layer_cells is not None else [65536, 131072, 65536],
        "saved": True,
    }


ISLAND_PATHS = [PASIR, RUMPUT, BATU]
ISLAND_MAP = [
    {"min_height": 0, "max_height": 2, "texture_index": 0},
    {"min_height": 2, "max_height": 7, "texture_index": 1},
    {"min_height": 7.1, "max_height": 10, "texture_index": 2},
]

DARATAN_PATHS = [TANAH, RUMPUT, BATU]
DARATAN_MAP = [
    {"min_height": 0, "max_height": 1, "texture_index": 0},
    {"min_height": 1, "max_height": 5, "texture_index": 1},
    {"min_height": 5.1, "max_height": 10, "texture_index": 2},
]


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "terrain_name": TERRAIN_NAME,
        "texture_map": ISLAND_MAP,
        "texture_paths": ISLAND_PATHS,
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.terrain_paint"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in ("terrain_name", "texture_map", "texture_paths"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"terrain_name", "texture_map", "texture_paths"}


# ---------------------------------------------------------------------------
# generated C# script
# ---------------------------------------------------------------------------
def test_generated_script_paints_alphamaps(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_TerrainPaint" in script
    assert "public static void Paint()" in script
    assert 'private const string ScenePath = @"' + SCENE_REL + '";' in script
    assert 'private const string TerrainName = @"' + TERRAIN_NAME + '";' in script
    assert "data.GetAlphamaps(0, 0, aRes, aRes)" in script
    assert "data.SetAlphamaps(0, 0, alpha)" in script
    assert "data.terrainLayers = layers;" in script
    assert "data.GetInterpolatedHeight(u, v)" in script
    assert "private static int WinnerFor(float height)" in script
    assert "TerrainLayer" in script
    assert "EditorSceneManager.SaveScene(scene)" in script
    assert out["status"] == "ok", out


def test_generated_script_embeds_ranges_and_textures(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result())
    _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert "RangeMin = new float[] { 0.0f, 2.0f, 7.1f }" in script
    assert "RangeMax = new float[] { 2.0f, 7.0f, 10.0f }" in script
    assert "RangeLayer = new int[] { 0, 1, 2 }" in script
    assert '"' + PASIR + '"' in script
    assert '"' + RUMPUT + '"' in script
    assert '"' + BATU + '"' in script


def test_overlap_rule_prefers_highest_max_height(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result())
    _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert "float bestMax = float.MinValue;" in script
    assert "if (RangeMax[k] >= bestMax)" in script
    assert "winner = RangeLayer[k];" in script


# ---------------------------------------------------------------------------
# happy path (Pulau + Daratan examples)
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
    assert out["tool"] == "unity3d.coder.terrain_paint"
    assert out["layer_count"] == 3
    assert out["texture_paths"] == ISLAND_PATHS
    assert out["mismatches"] == 0
    assert out["layer_cells"] == [65536, 131072, 65536]
    assert out["scene_verified"] is True
    assert out["unity_status"] == "ok"


def test_pulau_example_three_layers(tool, workspace, tools_module, monkeypatch):
    """Pulau: > 7 = Batu, 2-7 = Rumput, < 2 = Pasir."""
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    assert [item["texture_index"] for item in out["texture_map"]] == [0, 1, 2]
    assert out["texture_map"][2]["min_height"] == 7.1
    assert out["layer_count"] == 3


def test_daratan_example_three_layers(tool, workspace, tools_module, monkeypatch):
    """Daratan: > 5 = Batu, 1-5 = Rumput, < 1 = Tanah."""
    cli = FakeCli(
        workspace,
        result=_ok_result(layer_count=3, layer_cells=[1000, 2000, 500], total_cells=3500),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        texture_map=DARATAN_MAP,
        texture_paths=DARATAN_PATHS,
    )
    script = cli.script_texts[0]
    assert "RangeMin = new float[] { 0.0f, 1.0f, 5.1f }" in script
    assert "RangeMax = new float[] { 1.0f, 5.0f, 10.0f }" in script
    assert '"' + TANAH + '"' in script
    assert out["status"] == "ok", out
    assert out["layer_cells"] == [1000, 2000, 500]


def test_texture_map_string_form_is_parsed(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        texture_map=["0-2->0", "2 - 7 -> 1", "7.1..10 => 2"],
    )
    script = cli.script_texts[0]
    assert "RangeMin = new float[] { 0.0f, 2.0f, 7.1f }" in script
    assert "RangeMax = new float[] { 2.0f, 7.0f, 10.0f }" in script
    assert out["status"] == "ok", out
    assert out["texture_map"][1] == {
        "min_height": 2.0,
        "max_height": 7.0,
        "texture_index": 1,
    }


# ---------------------------------------------------------------------------
# verification failures
# ---------------------------------------------------------------------------
def test_mismatches_fail_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(mismatches=17))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi terrain_paint gagal" in out["reason"]
    assert "17" in out["reason"]


def test_layer_count_mismatch_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(layer_count=2, layer_cells=[1024, 2048]))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "jumlah layer" in out["reason"]


def test_layer_cells_wrong_length_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(layer_cells=[1024]))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "layer_cells" in out["reason"]


def test_layer_cells_sum_mismatch_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(layer_cells=[1, 2, 3], total_cells=262144))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "total_cells" in out["reason"]


def test_unmatched_cells_are_counted(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(
            layer_cells=[60000, 130000, 60000], total_cells=262144, unmatched=12144
        ),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    assert out["unmatched_cells"] == 12144


# ---------------------------------------------------------------------------
# argument / path guards
# ---------------------------------------------------------------------------
def test_invalid_texture_map_entry_is_rejected(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        texture_map=["bukan range"],
    )
    assert out["status"] == "error"
    assert "texture_map[0]" in out["reason"]
    assert cli.commands == []


def test_texture_index_out_of_range_is_rejected(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        texture_map=[{"min_height": 0, "max_height": 10, "texture_index": 5}],
    )
    assert out["status"] == "error"
    assert "texture_index" in out["reason"]
    assert cli.commands == []


def test_max_smaller_than_min_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        texture_map=[{"min_height": 8, "max_height": 2, "texture_index": 1}],
    )
    assert out["status"] == "error"
    assert "max_height" in out["reason"]
    assert cli.commands == []


def test_missing_texture_file_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        texture_paths=[PASIR, "Assets/Textures/Hilang.png", BATU],
    )
    assert out["status"] == "error"
    assert "Hilang.png" in out["reason"]
    assert cli.commands == []


def test_texture_outside_assets_is_rejected(tool, workspace, tools_module, monkeypatch):
    _write(workspace["root"] / "docs" / "Rumput.png", "fake")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        texture_paths=["docs/Rumput.png", RUMPUT, BATU],
    )
    assert out["status"] == "error"
    assert "Assets/" in out["reason"]
    assert cli.commands == []


def test_empty_texture_paths_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        texture_paths=[],
    )
    assert out["status"] == "error"
    assert "texture_paths" in out["reason"]
    assert cli.commands == []


def test_terrain_not_found_returns_clear_error(
    tool, workspace, tools_module, monkeypatch
):
    _write(workspace["scene"], _scene_text(_go_block("Ground")))
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "NOT_FOUND"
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


def test_unity_texture_not_found_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result={"status": "TEXTURE_NOT_FOUND", "texture_path": BATU},
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "TEXTURE_NOT_FOUND"
    assert BATU in out["reason"]


def test_timeout_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace, raises=subprocess.TimeoutExpired(cmd=["Unity.exe"], timeout=TIMEOUT)
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "timeout" in out["reason"].lower()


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
