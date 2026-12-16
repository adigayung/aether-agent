"""Mocked-CLI tests for the 12th Unity3dCoder tool ``unity3d.coder.scene_delete``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_Delete.cs`` script, writes the Unity ``-logFile``
and the JSON result file (``<logFile>.result.json``) the real batchmode run
would write, and rewrites the scene so the ``scene_parse`` verification (the
GameObject is gone) can succeed.

Covered: temp script created in ``Assets/Editor/`` with the right C# entry
point (including ``using System.Reflection;``), ``DestroyImmediate`` +
``SaveScene``, CLI arguments (``-batchmode`` / ``-nographics`` / ``-quit`` /
``-projectPath`` / ``-executeMethod`` / ``-logFile``, 120s timeout), temp script
+ ``.meta`` removal (also when the CLI raises), JSON result parsing, rejection
of an unknown GameObject (NOT_FOUND), NOT_FOUND / ERROR / missing-result /
license / timeout handling, ``Library/`` guard and path escape, ``scene_parse``
verification that the GameObject no longer exists.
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

SCRIPT_NAME = "AetherTools_Delete.cs"
METHOD = "AetherTools_Delete.DeleteGameObject"
DELETE_TIMEOUT = 120
LOG_NAME = "unity_delete.log"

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


def _scene_yaml_for(file_id: int, name: str, components) -> str:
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
            "  m_LocalPosition: {x: 0, y: 0, z: 0}\n"
        )
    return text


def _scene_text(*, with_player=True) -> str:
    """Scene with ``Main Camera`` (+ ``Player`` unless ``with_player`` False)."""
    text = (
        "%YAML 1.1\n"
        "%TAG !u! tag:unity3d.com,2011:\n"
        + _scene_yaml_for(CAMERA_FILE_ID, CAMERA, ["Transform", "Camera"])
    )
    if with_player:
        text += _scene_yaml_for(PLAYER_FILE_ID, PLAYER, ["Transform"])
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
    return _load_module(TOOLS_PATH, "_unity3d_coder_scene_delete_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_scene_delete_service")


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
    return tools_module.SceneDeleteTool(service, root=workspace["root"])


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
                "fileFormatVersion: 2\nguid: " + "c" * 32 + "\n",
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


def _ok_result(name=PLAYER):
    return {
        "status": "ok",
        "game_object": name,
        "deleted": True,
        "file_id": str(PLAYER_FILE_ID),
    }


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "scene_path": str(workspace["scene"]),
        "game_object": PLAYER,
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.scene_delete"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in ("scene_path", "game_object", "editor_path"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"scene_path", "game_object"}


# ---------------------------------------------------------------------------
# generated script (System.Reflection + entry point + DestroyImmediate)
# ---------------------------------------------------------------------------
def test_delete_script_uses_system_reflection(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), scene_after=_scene_text(with_player=False))
    _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script_text = cli.script_texts[0]
    assert script_text, "temporary script was never written"
    assert "using System.Reflection;" in script_text
    assert "using UnityEditor.SceneManagement;" in script_text


def test_generated_script_destroys_and_saves(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), scene_after=_scene_text(with_player=False))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script_text = cli.script_texts[0]
    assert "public static class AetherTools_Delete" in script_text
    assert "public static void DeleteGameObject()" in script_text
    assert f'private const string ObjectName = @"{PLAYER}";' in script_text
    assert "EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single)" in script_text
    assert "GameObject go = GameObject.Find(ObjectName);" in script_text
    assert "UnityEngine.Object.DestroyImmediate(go);" in script_text
    assert "EditorSceneManager.SaveScene(scene)" in script_text
    assert 'BoolField("deleted", true)' in script_text
    assert 'Field("status", "NOT_FOUND")' in script_text
    assert "SampleScene.unity" in script_text
    assert out["status"] == "ok", out


# ---------------------------------------------------------------------------
# happy path: temp script + CLI command + cleanup + JSON parsing
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(with_player=False),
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
    assert cli.timeouts == [DELETE_TIMEOUT]

    # 3. temp script (+ .meta) and the created Assets/Editor folder are gone again
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()

    # 4. Unity JSON result is parsed and reported
    assert out["status"] == "ok", out
    assert out["tool"] == "unity3d.coder.scene_delete"
    assert out["game_object"] == PLAYER
    assert out["deleted"] is True
    assert out["file_id"] == str(PLAYER_FILE_ID)
    assert out["unity_status"] == "ok"
    assert out["unity_result"]["deleted"] is True
    # 5. scene_parse verification: the GameObject is really gone
    assert out["scene_parse_verified"] is True
    assert out["command"] == command
    assert out["unity_launched"] is True
    assert out["log_tail"]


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
# CLI failures
# ---------------------------------------------------------------------------
def test_timeout_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        raises=subprocess.TimeoutExpired(cmd=["Unity.exe"], timeout=DELETE_TIMEOUT),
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
def test_verification_fails_when_gameobject_still_present(
    tool, workspace, tools_module, monkeypatch
):
    # Unity claims success but the scene is unchanged
    cli = FakeCli(workspace, result=_ok_result(), scene_after=_scene_text())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi scene_parse gagal" in out["reason"]
    assert "masih ada" in out["reason"]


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
