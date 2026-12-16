"""Mocked-CLI tests for the 8th Unity3dCoder tool ``unity3d.coder.scene_attach``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_Attach.cs`` script and writes the JSON result file
(``<logFile>.result.json``) the real batchmode run would write.

Covered: temp script created in ``Assets/Editor/`` with the right C# entry
point, CLI arguments (``-batchmode`` / ``-nographics`` / ``-quit`` /
``-projectPath`` / ``-executeMethod`` / ``-logFile``, timeout 120s), temp script
+ ``.meta`` removed again (also when the CLI raises), JSON result parsing,
NOT_FOUND / ALREADY_ATTACHED / TYPE_NOT_FOUND / FIELD_NOT_FOUND / missing-result
handling, ``scene_parse`` verification, ``Library/`` guard and path escape.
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

#: GUID of the script already attached to "Player" in the fixture scene.
GUID_CONTROLLER = "11112222333344445555666677778888"
#: GUID of the fresh script the tests attach.
GUID_PLAYERMOVE = "aaaabbbbccccddddeeeeffff00001111"
#: fileID of the "Player" GameObject in the fixture scene.
PLAYER_GO_FILE_ID = "963194225"

SCENE_TEXT = """%YAML 1.1
%TAG !u! tag:unity3d.com,2011:
--- !u!1 &963194225
GameObject:
  m_ObjectHideFlags: 0
  m_Component:
  - component: {fileID: 963194227}
  - component: {fileID: 963194228}
  m_Name: Player
  m_IsActive: 1
--- !u!4 &963194227
Transform:
  m_ObjectHideFlags: 0
  m_GameObject: {fileID: 963194225}
  m_LocalPosition: {x: 0, y: 1, z: 0}
--- !u!114 &963194228
MonoBehaviour:
  m_ObjectHideFlags: 0
  m_GameObject: {fileID: 963194225}
  m_Enabled: 1
  m_Script: {fileID: 11500000, guid: 11112222333344445555666677778888, type: 3}
  m_Name: PlayerController
"""

#: What a real Unity run would append after AddComponent + SaveScene.
ATTACHED_MONOBEHAVIOUR = """--- !u!114 &963194299
MonoBehaviour:
  m_ObjectHideFlags: 0
  m_GameObject: {fileID: 963194225}
  m_Enabled: 1
  m_Script: {fileID: 11500000, guid: aaaabbbbccccddddeeeeffff00001111, type: 3}
  m_Name: PlayerMove
  speed: 5
"""

SCRIPT_TEXT = """using UnityEngine;

public class PlayerMove : MonoBehaviour
{
    public float speed = 3f;
}
"""

META_TEMPLATE = "fileFormatVersion: 2\nguid: {guid}\n"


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
    return _load_module(TOOLS_PATH, "_unity3d_coder_scene_attach_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_scene_attach_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    """A fake Unity project; its root is the injected workspace root."""
    root = tmp_path / "UnityProject"
    scene = _write(root / "Assets" / "Scenes" / "SampleScene.unity", SCENE_TEXT)
    _write(
        root / "Assets" / "Scenes" / "SampleScene.unity.meta",
        META_TEMPLATE.format(guid="ffffffffffffffffffffffffffffffff"),
    )
    _write(root / "Assets" / "Scripts" / "PlayerMove.cs", SCRIPT_TEXT)
    _write(
        root / "Assets" / "Scripts" / "PlayerMove.cs.meta",
        META_TEMPLATE.format(guid=GUID_PLAYERMOVE),
    )
    _write(
        root / "Assets" / "Scripts" / "PlayerController.cs",
        SCRIPT_TEXT.replace("PlayerMove", "PlayerController"),
    )
    _write(
        root / "Assets" / "Scripts" / "PlayerController.cs.meta",
        META_TEMPLATE.format(guid=GUID_CONTROLLER),
    )
    # script without .meta → must be rejected
    _write(root / "Assets" / "Scripts" / "NoMeta.cs", SCRIPT_TEXT)
    # a stub Unity Editor executable OUTSIDE the workspace
    editor = _write(tmp_path / "UnityHub" / "Unity.exe", "stub")
    return {"root": root, "scene": scene, "editor": editor}


class FakeUnityCli:
    """Stand-in for ``unity_tools._run_unity_cli`` (Unity is never launched)."""

    def __init__(
        self,
        *,
        status: str = "ok",
        scene: Path | None = None,
        raise_error: Exception | None = None,
        write_result: bool = True,
    ) -> None:
        self.status = status
        self.scene = scene
        self.raise_error = raise_error
        self.write_result = write_result
        self.commands: list[list[str]] = []
        self.timeout: int | None = None
        self.script_existed_at_run = False
        self.script_source = ""

    def __call__(self, command, timeout):
        self.commands.append(list(command))
        self.timeout = timeout
        project = Path(command[command.index("-projectPath") + 1])
        script_file = project / "Assets" / "Editor" / "AetherTools_Attach.cs"
        self.script_existed_at_run = script_file.is_file()
        if self.script_existed_at_run:
            self.script_source = script_file.read_text(encoding="utf-8")
        if self.raise_error is not None:
            raise self.raise_error

        log_path = Path(command[command.index("-logFile") + 1])
        log_path.write_text("Unity batchmode log line\n", encoding="utf-8")
        if self.write_result:
            result_path = log_path.with_name(log_path.name + ".result.json")
            payload = {"status": self.status, "game_object": "Player", "script": "PlayerMove"}
            if self.status == "FIELD_NOT_FOUND":
                payload["fields"] = ["nope"]
            if self.status == "ERROR":
                payload["reason"] = "boom"
            result_path.write_text(json.dumps(payload), encoding="utf-8")
        if self.status == "ok" and self.scene is not None:
            self.scene.write_text(
                self.scene.read_text(encoding="utf-8") + ATTACHED_MONOBEHAVIOUR,
                encoding="utf-8",
            )
        return subprocess.CompletedProcess(command, 0, stdout="unity done", stderr="")


def _arguments(workspace, **overrides):
    arguments = {
        "scene_path": "Assets/Scenes/SampleScene.unity",
        "game_object": "Player",
        "script_path": "Assets/Scripts/PlayerMove.cs",
        "fields": {"speed": 5},
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return arguments


def _attach(tools_module, monkeypatch, fake, service, workspace, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", fake)
    tool = tools_module.SceneAttachTool(service, root=workspace["root"])
    return tool.execute(**_arguments(workspace, **overrides))


def _editor_dir(workspace) -> Path:
    return workspace["root"] / "Assets" / "Editor"


def test_happy_path_creates_temp_script_runs_cli_and_cleans_up(
    tools_module, monkeypatch, service, workspace
):
    fake = FakeUnityCli(scene=workspace["scene"])
    result = _attach(tools_module, monkeypatch, fake, service, workspace)

    assert result["status"] == "ok", result
    assert result["tool"] == "unity3d.coder.scene_attach"
    assert result["guid"] == GUID_PLAYERMOVE
    assert result["script_class"] == "PlayerMove"
    assert result["fields"] == {"speed": "5"}
    assert result["unity_status"] == "ok"
    assert result["scene_parse_verified"] is True
    assert result["unity_launched"] is True

    # 1. temp script existed inside Assets/Editor during the run
    assert fake.script_existed_at_run is True
    for needle in (
        "public static void AttachComponent()",
        "EditorSceneManager.OpenScene",
        "GameObject.Find",
        "GetComponent",
        "AddComponent",
        "SetField",
        "EditorSceneManager.SaveScene",
        "AssetDatabase.SaveAssets",
        "NOT_FOUND",
        "ALREADY_ATTACHED",
        "TYPE_NOT_FOUND",
        "FIELD_NOT_FOUND",
    ):
        assert needle in fake.script_source, needle

    # 2. Unity CLI command + timeout
    assert len(fake.commands) == 1
    command = fake.commands[0]
    assert command[0].lower().endswith("unity.exe")
    for flag in (
        "-batchmode",
        "-nographics",
        "-quit",
        "-projectPath",
        "-executeMethod",
        "-logFile",
    ):
        assert flag in command, flag
    assert command[command.index("-projectPath") + 1] == str(workspace["root"])
    assert command[command.index("-executeMethod") + 1] == "AetherTools_Attach.AttachComponent"
    log_arg = command[command.index("-logFile") + 1]
    assert log_arg.endswith(".log") and str(workspace["root"]) not in log_arg
    assert fake.timeout == 120
    assert result["command"] == command

    # 3. temp script + .meta removed again, incl. the Assets/Editor folder we made
    assert not (_editor_dir(workspace) / "AetherTools_Attach.cs").exists()
    assert not (_editor_dir(workspace) / "AetherTools_Attach.cs.meta").exists()
    assert not _editor_dir(workspace).exists()

    # 4. JSON result parsed and scene_parse verification really passed
    assert result["unity_result"]["status"] == "ok"
    assert GUID_PLAYERMOVE in workspace["scene"].read_text(encoding="utf-8")


def test_temp_script_removed_when_cli_raises(tools_module, monkeypatch, service, workspace):
    fake = FakeUnityCli(raise_error=RuntimeError("unity hang"))
    result = _attach(tools_module, monkeypatch, fake, service, workspace)

    assert result["status"] == "error"
    assert "Unity CLI gagal dijalankan" in result["reason"]
    assert "unity hang" in result["reason"]
    assert not (_editor_dir(workspace) / "AetherTools_Attach.cs").exists()
    assert not _editor_dir(workspace).exists()


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("NOT_FOUND", "NOT_FOUND"),
        ("ALREADY_ATTACHED", "ALREADY_ATTACHED"),
        ("TYPE_NOT_FOUND", "TYPE_NOT_FOUND"),
        ("FIELD_NOT_FOUND", "FIELD_NOT_FOUND"),
        ("ERROR", "boom"),
    ],
)
def test_unity_error_statuses_are_reported(
    tools_module, monkeypatch, service, workspace, status, expected
):
    fake = FakeUnityCli(status=status)
    result = _attach(tools_module, monkeypatch, fake, service, workspace)

    assert result["status"] == "error", result
    assert expected in result["reason"]
    assert result["unity_status"] == status
    assert result["unity_result"]["status"] == status
    # the temporary script is cleaned up on every status
    assert not (_editor_dir(workspace) / "AetherTools_Attach.cs").exists()


def test_missing_result_json_is_reported(tools_module, monkeypatch, service, workspace):
    fake = FakeUnityCli(write_result=False)
    result = _attach(tools_module, monkeypatch, fake, service, workspace)

    assert result["status"] == "error"
    assert "JSON" in result["reason"]
    assert result["log_tail"]  # the Unity log is still surfaced


def test_scene_parse_verification_requires_monobehaviour(
    tools_module, monkeypatch, service, workspace
):
    fake = FakeUnityCli()  # says ok but the scene is left untouched
    result = _attach(tools_module, monkeypatch, fake, service, workspace)

    assert result["status"] == "error"
    assert "scene_parse" in result["reason"]
    assert GUID_PLAYERMOVE in result["reason"]


def test_library_guard_and_path_escape(tools_module, service, workspace):
    tool = tools_module.SceneAttachTool(service, root=workspace["root"])

    guarded = tool.execute(**_arguments(workspace, scene_path="Library/Scene.unity"))
    assert guarded["status"] == "error"
    assert "library" in guarded["reason"].lower()

    guarded_script = tool.execute(**_arguments(workspace, script_path="Temp/PlayerMove.cs"))
    assert guarded_script["status"] == "error"
    assert "temp" in guarded_script["reason"].lower()

    with pytest.raises(ToolValidationError):
        tool.execute(**_arguments(workspace, scene_path="../outside/Evil.unity"))
    with pytest.raises(ToolValidationError):
        tool.execute(**_arguments(workspace, script_path="../../evil.cs"))


def test_input_validation_without_launching_unity(tools_module, service, workspace):
    tool = tools_module.SceneAttachTool(service, root=workspace["root"])

    no_meta = tool.execute(**_arguments(workspace, script_path="Assets/Scripts/NoMeta.cs"))
    assert no_meta["status"] == "error"
    assert ".meta" in no_meta["reason"]

    not_unity = tool.execute(**_arguments(workspace, scene_path="Assets/Scripts/PlayerMove.cs"))
    assert not_unity["status"] == "error"
    assert ".unity" in not_unity["reason"]

    not_cs = tool.execute(**_arguments(workspace, script_path="Assets/Scenes/SampleScene.unity"))
    assert not_cs["status"] == "error"
    assert ".cs" in not_cs["reason"]

    missing_scene = tool.execute(**_arguments(workspace, scene_path="Assets/Scenes/Nope.unity"))
    assert missing_scene["status"] == "error"
    assert "tidak ditemukan" in missing_scene["reason"]

    missing_editor = tool.execute(**_arguments(workspace, editor_path="C:/Nope/Unity.exe"))
    assert missing_editor["status"] == "error"
    assert "editor_path" in missing_editor["reason"]

    not_unity_exe = tool.execute(
        **_arguments(workspace, editor_path=str(workspace["root"] / "Assets" / "Scripts" / "PlayerMove.cs"))
    )
    assert not_unity_exe["status"] == "error"
    assert "Unity.exe" in not_unity_exe["reason"]

    bad_field_name = tool.execute(**_arguments(workspace, fields={"not a field": 1}))
    assert bad_field_name["status"] == "error"
    assert "tidak valid" in bad_field_name["reason"]
