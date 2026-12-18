"""Mocked-CLI tests for the READ-ONLY tool ``unity3d.coder.asset_inspect_fbx``.

Unity is NEVER launched: ``scene_tools._run_unity_cli`` is monkeypatched by a fake
that records the command, inspects the temporary
``Assets/Editor/AetherTools_InspectFbx.cs`` script and writes the JSON result.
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

TOOLS_DIR = EXT_DIR / "tools"
SCENE_TOOLS_PATH = TOOLS_DIR / "scene_tools.py"
INSPECT_PATH = TOOLS_DIR / "asset_inspect_tools.py"
SERVICE_PATH = EXT_DIR / "services" / "unity_service.py"

SCRIPT_NAME = "AetherTools_InspectFbx.cs"
METHOD = "AetherTools_InspectFbx.InspectFbx"
TIMEOUT = 180
LOG_NAME = "unity_asset_inspect_fbx.log"

ASSET_REL = "Assets/Models/Nathan.fbx"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


@pytest.fixture(scope="module")
def scene_module():
    """The SHARED ``scene_tools`` module (same object the tool imports).

    Patched on this module, ``_invoke_unity`` (defined in scene_tools) picks up
    the fake CLI instead of spawning a real Unity process.
    """
    existing = sys.modules.get("scene_tools")
    if existing is not None:
        return existing
    return _load_module(SCENE_TOOLS_PATH, "scene_tools")


@pytest.fixture(scope="module")
def inspect_module(scene_module):
    return _load_module(INSPECT_PATH, "_unity3d_coder_inspect_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_inspect_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    fbx = root / ASSET_REL
    fbx.parent.mkdir(parents=True, exist_ok=True)
    fbx.write_bytes(b"fake fbx payload")
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "fbx": fbx, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(inspect_module, service, workspace):
    return inspect_module.AssetInspectFbxTool(service, root=workspace["root"])


def _ok_result():
    return {
        "status": "ok",
        "asset": ASSET_REL,
        "file": "Nathan.fbx",
        "root": "Nathan",
        "hierarchy": {
            "name": "Nathan",
            "children": [{"name": "Body", "children": []}],
        },
        "meshes": [
            {"name": "Nathan_Body", "vertex_count": 12345, "triangle_count": 4321}
        ],
        "materials": ["Nathan_Body"],
        "animations": [{"name": "Walk", "duration": 1.0, "fps": 30.0}],
        "bones": ["Hips", "Spine", "Head"],
        "bone_count": 3,
        "rig": "Humanoid",
        "scale_factor": 1.0,
        "bounds": {
            "center": {"x": 0.0, "y": 0.9, "z": 0.0},
            "size": {"x": 0.5, "y": 1.8, "z": 0.3},
            "min": {"x": -0.25, "y": 0.0, "z": -0.15},
            "max": {"x": 0.25, "y": 1.8, "z": 0.15},
        },
        "size": {"width": 0.5, "height": 1.8, "depth": 0.3},
        "has_bounds": True,
    }


class FakeCli:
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
                "fileFormatVersion: 2\nguid: " + "b" * 32 + "\n",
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


def _run(tool, workspace, cli, *, monkeypatch, scene_module, **overrides):
    monkeypatch.setattr(scene_module, "_run_unity_cli", cli)
    arguments = {
        "asset_path": str(workspace["root"] / ASSET_REL),
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.asset_inspect_fbx"
    schema = tool.input_schema
    for key in ("asset_path", "editor_path"):
        assert key in schema["properties"], key
    assert schema["required"] == ["asset_path"]


# ---------------------------------------------------------------------------
# generated script is READ-ONLY
# ---------------------------------------------------------------------------
def test_generated_script_is_read_only(tool, workspace, scene_module, inspect_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module
    )
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_InspectFbx" in script
    assert "public static void InspectFbx()" in script
    assert 'private const string AssetPath = @"' + ASSET_REL + '";' in script
    # never writes: no scene save, no import setting change, no prefab, no reimport
    for forbidden in (
        "SaveScene",
        "SaveAndReimport",
        "ImportAsset",
        "SaveAsPrefabAsset",
        "CreatePrefab",
        "mi.globalScale =",
        "mi.animationType =",
        "PreprocessPrefab",
        "SetDirty",
        "EditorSceneManager",
    ):
        assert forbidden not in script, forbidden
    # it does read the model
    assert "AssetImporter.GetAtPath(AssetPath) as ModelImporter" in script
    assert "AssetDatabase.LoadAllAssetsAtPath(AssetPath)" in script
    assert "vertexCount" in script
    assert out["status"] == "ok", out


def test_report_has_all_requested_sections(tool, workspace, scene_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module)
    assert out["status"] == "ok", out
    assert out["tool"] == "unity3d.coder.asset_inspect_fbx"
    assert out["file"] == "Nathan.fbx"
    assert out["root"] == "Nathan"
    assert out["hierarchy"]["name"] == "Nathan"
    assert out["meshes"][0]["vertex_count"] == 12345
    assert out["meshes"][0]["triangle_count"] == 4321
    assert out["materials"] == ["Nathan_Body"]
    assert out["animations"][0] == {"name": "Walk", "duration": 1.0, "fps": 30.0}
    assert out["bones"] == ["Hips", "Spine", "Head"]
    assert out["bone_count"] == 3
    assert out["rig"] == "Humanoid"
    assert out["scale_factor"] == 1.0
    assert out["size"] == {"width": 0.5, "height": 1.8, "depth": 0.3}
    assert out["bounds"]["size"] == {"x": 0.5, "y": 1.8, "z": 0.3}
    assert out["has_bounds"] is True
    assert out["read_only"] is True
    assert out["unity_status"] == "ok"
    assert out["unity_launched"] is True


def test_temp_script_and_cli_command(tool, workspace, scene_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), log_text="Unity log line\n")
    _run(tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module)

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


def test_rig_names_and_size_fallbacks(tool, workspace, scene_module, monkeypatch):
    for rig in ("None", "Generic", "Humanoid"):
        result = _ok_result()
        result["rig"] = rig
        result["size"] = {}
        result["has_bounds"] = False
        cli = FakeCli(workspace, result=result)
        out = _run(tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module)
        assert out["status"] == "ok", out
        assert out["rig"] == rig
        assert out["size"] == {}


def test_bones_fallback_from_hierarchy_when_no_skinned_mesh(tool, workspace, scene_module, monkeypatch):
    """FBX without a mesh (skeleton + animation only) still reports its bones."""
    result = _ok_result()
    result["bones"] = ["root", "hip", "spine"]
    result["bone_count"] = 3
    result["bones_source"] = "hierarchy"
    result["has_bounds"] = False
    cli = FakeCli(workspace, result=result)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module)
    assert out["status"] == "ok", out
    assert out["bones"] == ["root", "hip", "spine"]
    assert out["bones_source"] == "hierarchy"


# ---------------------------------------------------------------------------
# pre-flight checks
# ---------------------------------------------------------------------------
def test_non_fbx_is_rejected(tool, workspace, scene_module, monkeypatch):
    other = workspace["root"] / "Assets" / "Models" / "Nathan.png"
    other.write_bytes(b"png")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module,
        asset_path=str(other),
    )
    assert out["status"] == "error"
    assert ".fbx" in out["reason"]
    assert cli.commands == []


def test_missing_fbx_is_rejected(tool, workspace, scene_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module,
        asset_path=str(workspace["root"] / "Assets" / "Models" / "Hilang.fbx"),
    )
    assert out["status"] == "error"
    assert "tidak ditemukan" in out["reason"]
    assert cli.commands == []


def test_asset_outside_assets_is_rejected(tool, workspace, scene_module, monkeypatch):
    other = workspace["root"] / "FBX" / "Nathan.fbx"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_bytes(b"x")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module,
        asset_path=str(other),
    )
    assert out["status"] == "error"
    assert "Assets/" in out["reason"]
    assert cli.commands == []


def test_asset_in_library_is_rejected(tool, workspace, scene_module, monkeypatch):
    other = workspace["root"] / "Library" / "Nathan.fbx"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_bytes(b"x")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module,
        asset_path=str(other),
    )
    assert out["status"] == "error"
    assert "library/" in out["reason"].lower()
    assert cli.commands == []


def test_blank_asset_path_raises_validation_error(tool, workspace, scene_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module,
            asset_path="   ",
        )
    assert cli.commands == []


# ---------------------------------------------------------------------------
# Unity statuses + CLI failures
# ---------------------------------------------------------------------------
def test_fbx_not_found_status(tool, workspace, scene_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "FBX_NOT_FOUND", "asset": ASSET_REL})
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "FBX_NOT_FOUND"
    assert "FBX_NOT_FOUND" in out["reason"]


def test_importer_mismatch_status(tool, workspace, scene_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result={"status": "IMPORTER_MISMATCH", "importer": "TextureImporter"},
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "IMPORTER_MISMATCH"
    assert "TextureImporter" in out["reason"]


def test_unity_error_status(tool, workspace, scene_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "ERROR", "reason": "boom"})
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module)
    assert out["status"] == "error"
    assert "boom" in out["reason"]


def test_missing_result_json_is_reported(tool, workspace, scene_module, monkeypatch):
    cli = FakeCli(workspace, result=None, log_text="some unity log\n")
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module)
    assert out["status"] == "error"
    assert "tidak menulis file hasil JSON" in out["reason"]
    assert out["log_tail"] == ["some unity log"]


def test_timeout_is_reported(tool, workspace, scene_module, monkeypatch):
    cli = FakeCli(
        workspace,
        raises=subprocess.TimeoutExpired(cmd=["Unity.exe"], timeout=TIMEOUT),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module)
    assert out["status"] == "error"
    assert "timeout" in out["reason"].lower()


def test_temp_script_removed_when_cli_raises(tool, workspace, scene_module, monkeypatch):
    cli = FakeCli(workspace, raises=OSError("unity exploded"))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module)
    assert out["status"] == "error"
    assert "gagal dijalankan" in out["reason"]
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not editor_dir.exists()


def test_missing_editor_path_rejected(tool, workspace, scene_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, scene_module=scene_module,
        editor_path=str(workspace["tmp"] / "NoSuch" / "Unity.exe"),
    )
    assert out["status"] == "error"
    assert "editor_path tidak ditemukan" in out["reason"]
    assert cli.commands == []
