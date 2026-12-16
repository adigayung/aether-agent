"""Mocked-CLI tests for the 19th Unity3dCoder tool ``unity3d.coder.prefab_instantiate``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_PrefabInstantiate.cs`` script, writes the Unity
``-logFile`` plus the JSON result file (``<logFile>.result.json``) and rewrites
the ``.unity`` scene the way ``PrefabUtility.InstantiatePrefab`` +
``EditorSceneManager.SaveScene`` would. Afterwards the tool re-reads the scene
with the read-only ``scene_parse`` service to verify the instance, its position
and its parent.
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

SCRIPT_NAME = "AetherTools_PrefabInstantiate.cs"
METHOD = "AetherTools_PrefabInstantiate.Instantiate"
TIMEOUT = 120
LOG_NAME = "unity_prefab_instantiate.log"

SCENE_REL = "Assets/Scenes/SampleScene.unity"
PREFAB_REL = "Assets/Prefabs/Musuh.prefab"

GROUND_ID, GROUND_TRANSFORM = 100, 400
PARENT_ID, PARENT_TRANSFORM = 200, 500
INSTANCE_ID, INSTANCE_TRANSFORM = 300, 600


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _go_block(name, file_id, transform_id, position=(0.0, 0.0, 0.0), father=0) -> str:
    x, y, z = position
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
        "  m_LocalRotation: {x: 0, y: 0, z: 0, w: 1}\n"
        f"  m_LocalPosition: {{x: {x}, y: {y}, z: {z}}}\n"
        f"  m_Father: {{fileID: {father}}}\n"
    )


def _scene_text(blocks) -> str:
    header = "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n"
    return header + "".join(blocks)


def _base_blocks():
    return [_go_block("Ground", GROUND_ID, GROUND_TRANSFORM)]


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


@pytest.fixture(scope="module")
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_prefab_instantiate_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_prefab_instantiate_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    scene = _write(root / SCENE_REL, _scene_text(_base_blocks()))
    prefab = _write(
        root / PREFAB_REL,
        "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n"
        "--- !u!1 &100000\nGameObject:\n"
        "  m_Name: Musuh\n",
    )
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "scene": scene, "prefab": prefab, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.PrefabInstantiateTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + simulates InstantiatePrefab."""

    def __init__(
        self,
        workspace,
        *,
        result=None,
        scene_after=None,
        log_text="",
        raises=None,
        returncode=0,
    ) -> None:
        self.root = Path(workspace["root"])
        self.scene = Path(workspace["scene"])
        self.result = result
        self.scene_after = scene_after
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
                "fileFormatVersion: 2\nguid: " + "1" * 32 + "\n",
            )
        log_path = Path(self._value_after(command, "-logFile"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(self.log_text, encoding="utf-8")
        if self.raises is not None:
            raise self.raises
        if self.scene_after is not None:
            self.scene.write_text(self.scene_after, encoding="utf-8")
        if self.result is not None:
            result_path = log_path.with_name(log_path.name + ".result.json")
            result_path.write_text(json.dumps(self.result), encoding="utf-8")
        return subprocess.CompletedProcess(command, self.returncode, "", "")


def _ok_result(name="Musuh", parent="", x=1.0, y=2.0, z=3.0):
    return {
        "status": "ok",
        "name": name,
        "prefab": PREFAB_REL,
        "parent": parent,
        "file_id": str(INSTANCE_ID),
        "saved": True,
        "x": x,
        "y": y,
        "z": z,
    }


def _scene_after_instance(name="Musuh", position=(1.0, 2.0, 3.0), father_transform=0):
    return _scene_text(
        _base_blocks()
        + [_go_block(name, INSTANCE_ID, INSTANCE_TRANSFORM, position, father_transform)]
    )


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "prefab_path": str(workspace["prefab"]),
        "scene_name": "SampleScene",
        "position": {"x": 1, "y": 2, "z": 3},
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.prefab_instantiate"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in ("prefab_path", "scene_name", "position", "parent", "new_name", "editor_path"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"prefab_path", "scene_name"}


# ---------------------------------------------------------------------------
# generated C# script (LoadAssetAtPath + InstantiatePrefab + SaveScene)
# ---------------------------------------------------------------------------
def test_generated_script_uses_instantiate_prefab(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), scene_after=_scene_after_instance())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_PrefabInstantiate" in script
    assert "public static void Instantiate()" in script
    assert 'private const string ScenePath = @"' + SCENE_REL + '";' in script
    assert 'private const string PrefabPath = @"' + PREFAB_REL + '";' in script
    assert "AssetDatabase.LoadAssetAtPath<GameObject>(PrefabPath)" in script
    assert "PrefabUtility.InstantiatePrefab(prefab) as GameObject" in script
    assert "instance.transform.position = new Vector3(1.0f, 2.0f, 3.0f)" in script
    assert "instance.transform.SetParent(parentGo.transform, true)" in script
    assert "EditorSceneManager.SaveScene(scene)" in script
    assert 'private const string ParentName = @"";' in script
    assert 'private const string NameOverride = @"";' in script
    assert out["status"] == "ok", out


def test_parent_and_new_name_are_embedded_in_the_script(
    tool, workspace, tools_module, monkeypatch
):
    _write(
        workspace["scene"],
        _scene_text(_base_blocks() + [_go_block("Induk", PARENT_ID, PARENT_TRANSFORM)]),
    )
    cli = FakeCli(
        workspace,
        result=_ok_result(name="MusuhBaru", parent="Induk"),
        scene_after=_scene_text(
            _base_blocks()
            + [
                _go_block("Induk", PARENT_ID, PARENT_TRANSFORM),
                _go_block(
                    "MusuhBaru",
                    INSTANCE_ID,
                    INSTANCE_TRANSFORM,
                    (1.0, 2.0, 3.0),
                    PARENT_TRANSFORM,
                ),
            ]
        ),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        parent="Induk",
        new_name="MusuhBaru",
    )
    script = cli.script_texts[0]
    assert 'private const string ParentName = @"Induk";' in script
    assert 'private const string NameOverride = @"MusuhBaru";' in script
    assert out["status"] == "ok", out


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_after_instance(),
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
    assert out["tool"] == "unity3d.coder.prefab_instantiate"
    assert out["game_object"] == "Musuh"
    assert out["position"] == [1.0, 2.0, 3.0]
    assert out["parent"] == ""
    assert out["parented"] is False
    assert out["instantiated"] is True
    assert out["scene_parse_verified"] is True
    assert out["unity_status"] == "ok"
    assert out["unity_launched"] is True


def test_scene_name_is_resolved_to_assets_scenes(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), scene_after=_scene_after_instance())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    assert out["scene"].replace("\\", "/").endswith(SCENE_REL)


def test_parent_is_verified_through_the_transform_father(
    tool, workspace, tools_module, monkeypatch
):
    _write(
        workspace["scene"],
        _scene_text(_base_blocks() + [_go_block("Induk", PARENT_ID, PARENT_TRANSFORM)]),
    )
    cli = FakeCli(
        workspace,
        result=_ok_result(parent="Induk"),
        scene_after=_scene_text(
            _base_blocks()
            + [
                _go_block("Induk", PARENT_ID, PARENT_TRANSFORM),
                _go_block(
                    "Musuh",
                    INSTANCE_ID,
                    INSTANCE_TRANSFORM,
                    (1.0, 2.0, 3.0),
                    PARENT_TRANSFORM,
                ),
            ]
        ),
    )
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module, parent="Induk"
    )
    assert out["status"] == "ok", out
    assert out["parented"] is True
    assert out["parent"] == "Induk"
    assert out["parent_file_id"] == str(PARENT_ID)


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
# verification (scene_parse / scene YAML read-only)
# ---------------------------------------------------------------------------
def test_position_mismatch_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_after_instance(position=(9.0, 9.0, 9.0)),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi scene_parse gagal" in out["reason"]
    assert "posisi" in out["reason"]


def test_missing_instance_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), scene_after=_scene_text(_base_blocks()))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi scene_parse gagal" in out["reason"]


def test_wrong_parent_fails_verification(tool, workspace, tools_module, monkeypatch):
    _write(
        workspace["scene"],
        _scene_text(_base_blocks() + [_go_block("Induk", PARENT_ID, PARENT_TRANSFORM)]),
    )
    cli = FakeCli(
        workspace,
        result=_ok_result(parent="Induk"),
        scene_after=_scene_text(
            _base_blocks()
            + [
                _go_block("Induk", PARENT_ID, PARENT_TRANSFORM),
                _go_block(
                    "Musuh", INSTANCE_ID, INSTANCE_TRANSFORM, (1.0, 2.0, 3.0), 0
                ),
            ]
        ),
    )
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module, parent="Induk"
    )
    assert out["status"] == "error"
    assert "Verifikasi scene_parse gagal" in out["reason"]
    assert "m_Father" in out["reason"]


# ---------------------------------------------------------------------------
# pre-flight checks
# ---------------------------------------------------------------------------
def test_missing_prefab_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        prefab_path=str(workspace["root"] / "Assets" / "Prefabs" / "Hilang.prefab"),
    )
    assert out["status"] == "error"
    assert "tidak ditemukan" in out["reason"]
    assert cli.commands == []


def test_non_prefab_suffix_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        prefab_path=str(workspace["scene"]),
    )
    assert out["status"] == "error"
    assert "bukan file .prefab" in out["reason"]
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


def test_existing_object_with_same_name_is_rejected(tool, workspace, tools_module, monkeypatch):
    _write(
        workspace["scene"],
        _scene_text(_base_blocks() + [_go_block("Musuh", INSTANCE_ID, INSTANCE_TRANSFORM)]),
    )
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "ALREADY_EXISTS"
    assert "sudah ada di scene" in out["reason"]
    assert cli.commands == []


def test_missing_parent_is_rejected_before_launching(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        parent="Induk",
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "PARENT_NOT_FOUND"
    assert "tidak ditemukan di scene" in out["reason"]
    assert cli.commands == []


def test_invalid_position_argument_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        position={"x": "bukan angka"},
    )
    assert out["status"] == "error"
    assert "position" in out["reason"]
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
            scene_name="  ",
        )
    assert cli.commands == []


# ---------------------------------------------------------------------------
# Unity statuses + CLI failures
# ---------------------------------------------------------------------------
def test_unity_prefab_not_found_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace, result={"status": "PREFAB_NOT_FOUND", "prefab": PREFAB_REL}
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "PREFAB_NOT_FOUND" in out["reason"]
    assert out["unity_status"] == "PREFAB_NOT_FOUND"


def test_unity_instantiate_failed_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace, result={"status": "INSTANTIATE_FAILED", "prefab": PREFAB_REL}
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "INSTANTIATE_FAILED" in out["reason"]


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
