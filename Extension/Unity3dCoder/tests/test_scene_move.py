"""Mocked-CLI tests for the 11th Unity3dCoder tool ``unity3d.coder.scene_move``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_Move.cs`` script, writes the Unity ``-logFile`` and
the JSON result file (``<logFile>.result.json``) the real batchmode run would
write, and rewrites the scene so the ``scene_parse`` verification can succeed.

Covered: temp script created in ``Assets/Editor/`` with the right C# entry
point (including ``using System.Reflection;``), CLI arguments (``-batchmode`` /
``-nographics`` / ``-quit`` / ``-projectPath`` / ``-executeMethod`` /
``-logFile``, 120s timeout), temp script + ``.meta`` removal (also when the CLI
raises), JSON result parsing, required ``position`` + optional ``rotation`` /
``scale``, rejection of an unknown GameObject (NOT_FOUND), NOT_FOUND / ERROR /
missing-result / license / timeout handling, ``Library/`` guard and path escape,
``scene_parse`` verification of the new position.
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

SCRIPT_NAME = "AetherTools_Move.cs"
METHOD = "AetherTools_Move.MoveGameObject"
MOVE_TIMEOUT = 120
LOG_NAME = "unity_move.log"

PLAYER = "Player"
PLAYER_FILE_ID = 100000
CAMERA = "Main Camera"
CAMERA_FILE_ID = 200000

_CLASS_IDS = {
    "Transform": 4,
    "Camera": 20,
    "MeshRenderer": 23,
    "MeshFilter": 33,
    "BoxCollider": 65,
}


def _scene_yaml_for(file_id: int, name: str, components, position=None) -> str:
    """Unity-like YAML documents for one GameObject + its components."""
    refs = "".join(
        f"  - component: {{fileID: {file_id + 1 + index}}}\n"
        for index, _ in enumerate(components)
    )
    text = (
        f"--- !u!1 &{file_id}\n"
        "GameObject:\n"
        "  m_ObjectHideFlags: 0\n"
        "  m_Component:\n"
        f"{refs}"
        f"  m_Name: {name}\n"
        "  m_IsActive: 1\n"
    )
    for index, key in enumerate(components):
        class_id = _CLASS_IDS.get(key, 114)
        text += (
            f"--- !u!{class_id} &{file_id + 1 + index}\n"
            f"{key}:\n"
            "  m_ObjectHideFlags: 0\n"
            f"  m_GameObject: {{fileID: {file_id}}}\n"
        )
        if key in ("Transform", "RectTransform") and position is not None:
            text += (
                "  m_LocalPosition: {{x: {}, y: {}, z: {}}}\n".format(*position)
            )
    return text


def _scene_text(player_position=(0, 0, 0), *, with_player=True) -> str:
    """Scene with ``Main Camera`` (+ ``Player`` unless ``with_player`` False)."""
    text = (
        "%YAML 1.1\n"
        "%TAG !u! tag:unity3d.com,2011:\n"
        + _scene_yaml_for(CAMERA_FILE_ID, CAMERA, ["Transform", "Camera"], (0, 1, -10))
    )
    if with_player:
        text += _scene_yaml_for(
            PLAYER_FILE_ID, PLAYER, ["Transform"], tuple(player_position)
        )
    return text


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
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_scene_move_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_scene_move_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    """Fake Unity project + fake Unity.exe; root is the injected workspace root."""
    root = tmp_path / "UnityProject"
    scene = _write(root / "Assets" / "Scenes" / "SampleScene.unity", _scene_text())
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "scene": scene, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.SceneMoveTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + inspects, never runs Unity."""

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
        if self.scene_after is not None:
            self.scene.write_text(self.scene_after, encoding="utf-8")
        return subprocess.CompletedProcess(command, self.returncode, "", "")


def _ok_result(name=PLAYER, position="1, 2, 3"):
    return {
        "status": "ok",
        "game_object": name,
        "moved": True,
        "position": position,
        "file_id": str(PLAYER_FILE_ID),
    }


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "scene_path": str(workspace["scene"]),
        "game_object": PLAYER,
        "position": {"x": 1, "y": 2, "z": 3},
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.scene_move"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in ("scene_path", "game_object", "position", "rotation", "scale", "editor_path"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"scene_path", "game_object", "position"}


# ---------------------------------------------------------------------------
# generated script (System.Reflection + entry point)
# ---------------------------------------------------------------------------
def test_move_script_uses_system_reflection(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(player_position=(1, 2, 3)),
    )
    _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script_text = cli.script_texts[0]
    assert script_text, "temporary script was never written"
    assert "using System.Reflection;" in script_text
    assert "using UnityEditor.SceneManagement;" in script_text


def test_generated_script_entry_point_and_fields(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(player_position=(1.5, -2, 3.25)),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        position={"x": 1.5, "y": -2, "z": 3.25},
    )
    script_text = cli.script_texts[0]
    assert "public static class AetherTools_Move" in script_text
    assert "public static void MoveGameObject()" in script_text
    assert f'private const string ObjectName = @"{PLAYER}";' in script_text
    assert "EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single)" in script_text
    assert "go.transform.position = Position;" in script_text
    assert "go.transform.eulerAngles = Rotation;" in script_text
    assert "go.transform.localScale = Scale;" in script_text
    assert 'BoolField("moved", true)' in script_text
    assert 'Field("status", "NOT_FOUND")' in script_text
    assert "EditorSceneManager.SaveScene(scene)" in script_text
    assert "new Vector3(1.5f, -2.0f, 3.25f)" in script_text
    assert "SampleScene.unity" in script_text
    assert out["status"] == "ok", out


# ---------------------------------------------------------------------------
# happy path: temp script + CLI command + cleanup + JSON parsing
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(player_position=(1, 2, 3)),
        log_text="Unity batchmode log\nExiting batchmode.\n",
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)

    # 1. temporary script really existed in Assets/Editor during the Unity run
    assert cli.script_existed == [True]

    # 2. the CLI command is exactly the documented batchmode invocation
    command = cli.commands[0]
    assert command[0] == str(workspace["editor"])
    assert command[1:5] == ["-batchmode", "-nographics", "-quit", "-projectPath"]
    assert command[5] == str(workspace["root"])
    assert command[6] == "-executeMethod"
    assert command[7] == METHOD
    assert command[8] == "-logFile"
    assert command[9].replace("\\", "/").endswith(LOG_NAME)
    assert cli.timeouts == [MOVE_TIMEOUT]

    # 3. temp script (+ .meta) and the created Assets/Editor folder are gone again
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()

    # 4. Unity JSON result is parsed and reported
    assert out["status"] == "ok", out
    assert out["tool"] == "unity3d.coder.scene_move"
    assert out["game_object"] == PLAYER
    assert out["moved"] is True
    assert out["position"] == {"x": 1.0, "y": 2.0, "z": 3.0}
    assert out["unity_status"] == "ok"
    assert out["unity_result"]["moved"] is True
    # 5. scene_parse verification (object still there, position updated)
    assert out["scene_parse_verified"] is True
    assert out["file_id"] == str(PLAYER_FILE_ID)
    assert out["command"] == command
    assert out["unity_launched"] is True
    assert out["log_tail"]


def test_optional_rotation_and_scale_not_applied_by_default(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(player_position=(1, 2, 3)),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script_text = cli.script_texts[0]
    assert "private static readonly bool HasRotation = false;" in script_text
    assert "private static readonly bool HasScale = false;" in script_text
    assert "if (HasRotation) { go.transform.eulerAngles = Rotation; }" in script_text
    assert "if (HasScale) { go.transform.localScale = Scale; }" in script_text
    assert out["status"] == "ok", out
    assert out["rotation_applied"] is False
    assert out["scale_applied"] is False


def test_rotation_and_scale_are_wired(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(player_position=(1, 2, 3)),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rotation={"x": 0, "y": 90, "z": 0},
        scale={"x": 2, "y": 2, "z": 2},
    )
    script_text = cli.script_texts[0]
    assert "private static readonly bool HasRotation = true;" in script_text
    assert "private static readonly bool HasScale = true;" in script_text
    assert "new Vector3(0.0f, 90.0f, 0.0f)" in script_text
    assert "new Vector3(2.0f, 2.0f, 2.0f)" in script_text
    assert out["status"] == "ok", out
    assert out["rotation"] == {"x": 0.0, "y": 90.0, "z": 0.0}
    assert out["scale"] == {"x": 2.0, "y": 2.0, "z": 2.0}
    assert out["rotation_applied"] is True
    assert out["scale_applied"] is True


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
# GameObject must exist (NOT_FOUND)
# ---------------------------------------------------------------------------
def test_unknown_gameobject_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result("Ghost"))
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        game_object="Ghost",
    )
    assert out["status"] == "error"
    assert "NOT_FOUND" in out["reason"]
    assert "Ghost" in out["reason"]
    assert out["unity_status"] == "NOT_FOUND"
    # Unity is never launched when the GameObject does not exist
    assert cli.commands == []
    assert not (workspace["root"] / "Assets" / "Editor").exists()


def test_unity_not_found_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "NOT_FOUND", "game_object": PLAYER})
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "NOT_FOUND" in out["reason"]
    assert out["unity_status"] == "NOT_FOUND"
    assert not (workspace["root"] / "Assets" / "Editor" / SCRIPT_NAME).exists()


def test_unity_error_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "ERROR", "reason": "boom"})
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "ERROR" in out["reason"]
    assert "boom" in out["reason"]


# ---------------------------------------------------------------------------
# position / CLI failures
# ---------------------------------------------------------------------------
def test_position_is_required(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        position=None,
    )
    assert out["status"] == "error"
    assert "position" in out["reason"]
    assert cli.commands == []


def test_non_numeric_position_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        position={"x": "abc", "y": 0, "z": 0},
    )
    assert out["status"] == "error"
    assert "position.x" in out["reason"]
    assert cli.commands == []


def test_timeout_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        raises=subprocess.TimeoutExpired(cmd=["Unity.exe"], timeout=MOVE_TIMEOUT),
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


def test_license_problem_hint(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=None,
        log_text="[Licensing::Module] No valid Unity Editor license found.\n",
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "lisensi" in out["reason"]


# ---------------------------------------------------------------------------
# scene_parse verification
# ---------------------------------------------------------------------------
def test_verification_fails_when_gameobject_disappears(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(with_player=False),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi scene_parse gagal" in out["reason"]
    assert "tidak ditemukan" in out["reason"]


def test_verification_detects_position_mismatch(
    tool, workspace, tools_module, monkeypatch
):
    # Unity claims success but the scene still has the old position
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(player_position=(0, 0, 0)),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi scene_parse gagal" in out["reason"]
    assert "tidak sama dengan yang diminta" in out["reason"]


# ---------------------------------------------------------------------------
# path guards
# ---------------------------------------------------------------------------
def test_library_guard_rejects_cache_dir(tool, workspace, tools_module, monkeypatch):
    cached = _write(
        workspace["root"] / "Library" / "Cache" / "Cached.unity", _scene_text()
    )
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        scene_path=str(cached),
    )
    assert out["status"] == "error"
    assert "library/" in out["reason"].lower()
    assert cli.commands == []


def test_non_unity_scene_rejected(tool, workspace, tools_module, monkeypatch):
    txt = _write(workspace["root"] / "Assets" / "Scenes" / "notes.txt", "not a scene")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        scene_path=str(txt),
    )
    assert out["status"] == "error"
    assert "bukan file .unity" in out["reason"]
    assert cli.commands == []


def test_missing_scene_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        scene_path=str(workspace["root"] / "Assets" / "Scenes" / "Ghost.unity"),
    )
    assert out["status"] == "error"
    assert "tidak ditemukan" in out["reason"]
    assert cli.commands == []


def test_path_escape_rejected(tool, workspace, tools_module, monkeypatch):
    outside = _write(workspace["tmp"].parent / "Outside.unity", _scene_text())
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            scene_path=str(outside),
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


def test_missing_game_object_raises_validation_error(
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
            game_object="   ",
        )
    assert cli.commands == []
