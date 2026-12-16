"""Mocked-CLI tests for the 28th Unity3dCoder tool ``unity3d.coder.terrain_place_tree``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_TerrainPlaceTree.cs`` script and writes the Unity
``-logFile`` + the JSON result file (``<logFile>.result.json``) that mirrors the
``TerrainData.treeInstances`` read-back of the C# script.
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

SCRIPT_NAME = "AetherTools_TerrainPlaceTree.cs"
METHOD = "AetherTools_TerrainPlaceTree.PlaceTree"
TIMEOUT = 180
LOG_NAME = "unity_terrain_place_tree.log"

SCENE_REL = "Assets/Scenes/SampleScene.unity"
TERRAIN_NAME = "Terrain_Pulau"
PREFAB_REL = "Assets/Prefabs/Pohon.prefab"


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
    return _load_module(TOOLS_PATH, "_unity3d_coder_terrain_tree_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_terrain_tree_service")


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
    _write(root / PREFAB_REL, "%YAML 1.1\n--- !u!1 &1\nGameObject:\n  m_Name: Pohon\n")
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "scene": scene, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.TerrainPlaceTreeTool(service, root=workspace["root"])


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
                "fileFormatVersion: 2\nguid: " + "6" * 32 + "\n",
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
        "tree_prefab": PREFAB_REL,
        "terrain_data": "Assets/Terrain/Terrain_Pulau.asset",
        "prototype_index": 0,
        "requested": 50,
        "before_count": 0,
        "after_count": 50,
        "added": 50,
        "min_height": 2.15,
        "max_height": 6.95,
        "min_pair_distance": 3.42,
        "saved": True,
    }
    base.update(overrides)
    return base


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "terrain_name": TERRAIN_NAME,
        "tree_prefab_path": PREFAB_REL,
        "count": 50,
        "height_min": 2,
        "height_max": 7,
        "min_distance": 3,
        "seed": 123,
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.terrain_place_tree"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in (
        "terrain_name",
        "tree_prefab_path",
        "count",
        "height_min",
        "height_max",
        "min_distance",
        "seed",
    ):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {
        "terrain_name",
        "tree_prefab_path",
        "count",
        "height_min",
        "height_max",
        "min_distance",
    }


# ---------------------------------------------------------------------------
# generated C# script
# ---------------------------------------------------------------------------
def test_generated_script_places_trees(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_TerrainPlaceTree" in script
    assert "public static void PlaceTree()" in script
    assert 'private const string ScenePath = @"' + SCENE_REL + '";' in script
    assert 'private const string TerrainName = @"' + TERRAIN_NAME + '";' in script
    assert 'private const string PrefabPath = @"' + PREFAB_REL + '";' in script
    assert "data.treePrototypes" in script
    assert "data.RefreshPrototypes()" in script
    assert "new TreePrototype { prefab = prefab }" in script
    assert "new System.Random(SeedValue)" in script
    assert "data.GetInterpolatedHeight(u, v)" in script
    assert "data.AddTreeInstance(instance)" in script
    assert "data.treeInstances" in script
    assert "if (height < HeightMinValue || height > HeightMaxValue) { continue; }" in script
    assert "if (Mathf.Sqrt(ox * ox + oz * oz) <= MinDistanceValue)" in script
    assert "EditorSceneManager.SaveScene(scene)" in script
    assert out["status"] == "ok", out


def test_generated_script_embeds_scatter_parameters(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result())
    _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert "private const int CountValue = 50;" in script
    assert "private const float HeightMinValue = 2.0f;" in script
    assert "private const float HeightMaxValue = 7.0f;" in script
    assert "private const float MinDistanceValue = 3.0f;" in script
    assert "private const int SeedValue = 123;" in script


# ---------------------------------------------------------------------------
# happy path (Pohon di Rumput + Pohon di pinggir pantai)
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
    assert out["tool"] == "unity3d.coder.terrain_place_tree"
    assert out["terrain_name"] == TERRAIN_NAME
    assert out["tree_prefab"] == PREFAB_REL
    assert out["requested"] == 50
    assert out["added"] == 50
    assert out["placement_complete"] is True
    assert out["min_height_seen"] == 2.15
    assert out["max_height_seen"] == 6.95
    assert out["min_pair_distance"] == 3.42
    assert out["seed"] == 123
    assert out["scene_verified"] is True
    assert out["unity_status"] == "ok"


def test_pohon_di_rumput_example(tool, workspace, tools_module, monkeypatch):
    """height_min 2, height_max 7, count 50, min_distance 3 -> 50 pohon, nggak numpuk."""
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    assert out["added"] == 50
    assert 2 <= out["min_height_seen"] <= out["max_height_seen"] <= 7
    assert out["min_pair_distance"] > 3


def test_pohon_di_pinggir_pantai_example(tool, workspace, tools_module, monkeypatch):
    """height_min 0, height_max 2, count 20 -> 20 pohon di pasir."""
    cli = FakeCli(
        workspace,
        result=_ok_result(
            requested=20,
            after_count=20,
            added=20,
            min_height=0.05,
            max_height=1.95,
            min_pair_distance=3.05,
        ),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        count=20,
        height_min=0,
        height_max=2,
    )
    script = cli.script_texts[0]
    assert "private const int CountValue = 20;" in script
    assert "private const float HeightMinValue = 0.0f;" in script
    assert "private const float HeightMaxValue = 2.0f;" in script
    assert out["status"] == "ok", out
    assert out["added"] == 20
    assert 0 <= out["min_height_seen"] <= out["max_height_seen"] <= 2


def test_partial_placement_is_accepted(tool, workspace, tools_module, monkeypatch):
    """Banyak yang nabrak -> jumlah pohon mendekati count tapi tetap ok."""
    cli = FakeCli(
        workspace,
        result=_ok_result(after_count=43, added=43, min_pair_distance=3.01),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    assert out["added"] == 43
    assert out["requested"] == 50
    assert out["placement_complete"] is False


def test_existing_trees_are_counted_in_before_count(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(before_count=12, after_count=62, added=50))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    assert out["before_count"] == 12
    assert out["after_count"] == 62
    assert out["added"] == 50


def test_seed_defaults_to_zero_when_omitted(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        seed=None,
    )
    assert "private const int SeedValue = 0;" in cli.script_texts[0]
    assert out["status"] == "ok", out
    assert out["seed"] == 0


# ---------------------------------------------------------------------------
# verification failures
# ---------------------------------------------------------------------------
def test_zero_placed_trees_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result(after_count=0, added=0, min_height=0.0, max_height=0.0),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi terrain_place_tree gagal" in out["reason"]
    assert "tidak ada pohon" in out["reason"]


def test_added_more_than_count_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(after_count=51, added=51))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "melebihi count" in out["reason"]


def test_tree_instance_count_mismatch_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(before_count=0, after_count=60, added=50))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "treeInstances bertambah" in out["reason"]


def test_tree_below_height_min_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(min_height=1.4))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "height_min" in out["reason"]


def test_tree_above_height_max_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(max_height=8.2))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "height_max" in out["reason"]


def test_trees_too_close_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(min_pair_distance=2.5))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "min_distance" in out["reason"]


def test_single_tree_skips_pair_distance_check(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result(
            requested=1,
            after_count=1,
            added=1,
            min_pair_distance=0.0,
        ),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        count=1,
    )
    assert out["status"] == "ok", out
    assert out["added"] == 1


# ---------------------------------------------------------------------------
# argument / path guards
# ---------------------------------------------------------------------------
def test_missing_prefab_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        tree_prefab_path="Assets/Prefabs/TidakAda.prefab",
    )
    assert out["status"] == "error"
    assert "tidak ditemukan" in out["reason"]
    assert cli.commands == []


def test_non_prefab_file_is_rejected(tool, workspace, tools_module, monkeypatch):
    _write(workspace["root"] / "Assets" / "Models" / "Pohon.fbx", "fbx bytes")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        tree_prefab_path="Assets/Models/Pohon.fbx",
    )
    assert out["status"] == "error"
    assert ".prefab" in out["reason"]
    assert cli.commands == []


def test_prefab_outside_assets_is_rejected(tool, workspace, tools_module, monkeypatch):
    _write(workspace["root"] / "docs" / "Pohon.prefab", "fake prefab")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        tree_prefab_path="docs/Pohon.prefab",
    )
    assert out["status"] == "error"
    assert "Assets/" in out["reason"]
    assert cli.commands == []


def test_non_positive_count_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        count=0,
    )
    assert out["status"] == "error"
    assert "count" in out["reason"]
    assert cli.commands == []


def test_height_min_greater_than_height_max_is_rejected(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        height_min=7,
        height_max=2,
    )
    assert out["status"] == "error"
    assert "height_max" in out["reason"]
    assert cli.commands == []


def test_negative_min_distance_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        min_distance=-1,
    )
    assert out["status"] == "error"
    assert "min_distance" in out["reason"]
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
            terrain_name="   ",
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
# Unity statuses / CLI failures
# ---------------------------------------------------------------------------
def test_unity_prefab_not_found_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace, result={"status": "PREFAB_NOT_FOUND", "tree_prefab": PREFAB_REL}
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "PREFAB_NOT_FOUND"
    assert PREFAB_REL in out["reason"]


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


def test_temp_script_removed_when_cli_raises(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, raises=OSError("unity exploded"))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "gagal dijalankan" in out["reason"]
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()
