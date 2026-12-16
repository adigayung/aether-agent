"""Mocked-CLI tests for the 9th Unity3dCoder tool ``unity3d.coder.scene_detach``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_Detach.cs`` script and writes the JSON result file
(``<logFile>.result.json``) the real batchmode run would write.

Covered: temp script created in ``Assets/Editor/`` with the right C# entry
point (``DetachComponent``), CLI arguments (``-batchmode`` / ``-nographics`` /
``-quit`` / ``-projectPath`` / ``-executeMethod`` / ``-logFile``, 120s timeout),
temp script + ``.meta`` removed again (also when the CLI raises), JSON result
parsing, NOT_FOUND / NOT_ATTACHED (info, not an error) / missing-result
handling, ``scene_parse`` verification (MonoBehaviour with the script GUID must
be gone), ``Library/``-style guards and path escape, ``script_class`` lookup.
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

#: GUID of the script attached to "Player" in the fixture scene.
GUID_CONTROLLER = "11112222333344445555666677778888"
#: GUID of a script that is NOT attached to "Player".
GUID_OTHER = "aaaabbbbccccddddeeeeffff00001111"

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


def _strip_monobehaviour(scene_text: str, guid: str) -> str:
    """Drop the YAML document of the MonoBehaviour pointing at ``guid``."""
    documents = scene_text.split("--- ")
    kept = [doc for doc in documents if not ("MonoBehaviour" in doc and guid in doc)]
    return "--- ".join(kept)


@pytest.fixture(scope="module")
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_scene_detach_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_scene_detach_service")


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
    # the script that IS attached to "Player" (guid in the scene)
    _write(
        root / "Assets" / "Scripts" / "PlayerController.cs",
        SCRIPT_TEXT.replace("PlayerMove", "PlayerController"),
    )
    _write(
        root / "Assets" / "Scripts" / "PlayerController.cs.meta",
        META_TEMPLATE.format(guid=GUID_CONTROLLER),
    )
    # a script that is NOT attached anywhere
    _write(root / "Assets" / "Scripts" / "PlayerMove.cs", SCRIPT_TEXT)
    _write(
        root / "Assets" / "Scripts" / "PlayerMove.cs.meta",
        META_TEMPLATE.format(guid=GUID_OTHER),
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
        guid: str = GUID_CONTROLLER,
        raise_error: Exception | None = None,
        write_result: bool = True,
        touch_meta: bool = True,
    ) -> None:
        self.status = status
        self.scene = scene
        self.guid = guid
        self.raise_error = raise_error
        self.write_result = write_result
        self.touch_meta = touch_meta
        self.commands: list[list[str]] = []
        self.timeout: int | None = None
        self.script_existed_at_run = False
        self.meta_existed_at_run = False
        self.script_source = ""

    def __call__(self, command, timeout):
        self.commands.append(list(command))
        self.timeout = timeout
        project = Path(command[command.index("-projectPath") + 1])
        editor_dir = project / "Assets" / "Editor"
        script_file = editor_dir / "AetherTools_Detach.cs"
        self.script_existed_at_run = script_file.is_file()
        if self.script_existed_at_run:
            self.script_source = script_file.read_text(encoding="utf-8")
        if self.touch_meta:
            meta = script_file.with_name("AetherTools_Detach.cs.meta")
            meta.write_text(
                META_TEMPLATE.format(guid="00000000000000000000000000000001"),
                encoding="utf-8",
            )
            self.meta_existed_at_run = meta.is_file()
        if self.raise_error is not None:
            raise self.raise_error

        log_path = Path(command[command.index("-logFile") + 1])
        log_path.write_text("Unity batchmode log line\n", encoding="utf-8")
        if self.write_result:
            result_path = log_path.with_name(log_path.name + ".result.json")
            payload = {
                "status": self.status,
                "game_object": "Player",
                "script": "PlayerController",
            }
            if self.status == "ERROR":
                payload["reason"] = "boom"
            result_path.write_text(json.dumps(payload), encoding="utf-8")
        if self.status == "ok" and self.scene is not None:
            self.scene.write_text(
                _strip_monobehaviour(self.scene.read_text(encoding="utf-8"), self.guid),
                encoding="utf-8",
            )
        return subprocess.CompletedProcess(command, 0, stdout="unity done", stderr="")


def _arguments(workspace, **overrides):
    arguments = {
        "scene_path": "Assets/Scenes/SampleScene.unity",
        "game_object": "Player",
        "script_path": "Assets/Scripts/PlayerController.cs",
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return arguments


def _detach(tools_module, monkeypatch, fake, service, workspace, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", fake)
    tool = tools_module.SceneDetachTool(service, root=workspace["root"])
    return tool.execute(**_arguments(workspace, **overrides))


def _editor_dir(workspace) -> Path:
    return workspace["root"] / "Assets" / "Editor"


def test_happy_path_creates_temp_script_runs_cli_and_cleans_up(
    tools_module, monkeypatch, service, workspace
):
    fake = FakeUnityCli(scene=workspace["scene"])
    result = _detach(tools_module, monkeypatch, fake, service, workspace)

    assert result["status"] == "ok", result
    assert result["tool"] == "unity3d.coder.scene_detach"
    assert result["guid"] == GUID_CONTROLLER
    assert result["script_class"] == "PlayerController"
    assert result["detached"] is True
    assert result["unity_status"] == "ok"
    assert result["scene_parse_verified"] is True
    assert result["unity_launched"] is True

    # 1. temp script existed inside Assets/Editor during the run
    assert fake.script_existed_at_run is True
    assert fake.meta_existed_at_run is True
    for needle in (
        "public static class AetherTools_Detach",
        "public static void DetachComponent()",
        "EditorSceneManager.OpenScene",
        "GameObject.Find",
        "GetComponent",
        "DestroyImmediate(component)",
        "EditorSceneManager.SaveScene",
        "AssetDatabase.SaveAssets",
        "NOT_FOUND",
        "NOT_ATTACHED",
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
    assert (
        command[command.index("-executeMethod") + 1]
        == "AetherTools_Detach.DetachComponent"
    )
    log_arg = command[command.index("-logFile") + 1]
    assert log_arg.endswith(".log") and str(workspace["root"]) not in log_arg
    assert fake.timeout == 120
    assert result["command"] == command

    # 3. temp script + .meta removed again, incl. the Assets/Editor folder we made
    assert not (_editor_dir(workspace) / "AetherTools_Detach.cs").exists()
    assert not (_editor_dir(workspace) / "AetherTools_Detach.cs.meta").exists()
    assert not _editor_dir(workspace).exists()

    # 4. JSON result parsed and scene_parse verification really passed
    assert result["unity_result"]["status"] == "ok"
    assert GUID_CONTROLLER not in workspace["scene"].read_text(encoding="utf-8")


def test_temp_script_removed_when_cli_raises(tools_module, monkeypatch, service, workspace):
    fake = FakeUnityCli(raise_error=RuntimeError("unity hang"))
    result = _detach(tools_module, monkeypatch, fake, service, workspace)

    assert result["status"] == "error"
    assert "Unity CLI gagal dijalankan" in result["reason"]
    assert "unity hang" in result["reason"]
    assert not (_editor_dir(workspace) / "AetherTools_Detach.cs").exists()
    assert not (_editor_dir(workspace) / "AetherTools_Detach.cs.meta").exists()
    assert not _editor_dir(workspace).exists()


def test_not_attached_is_informational_not_an_error(
    tools_module, monkeypatch, service, workspace
):
    # PlayerMove (GUID_OTHER) is NOT attached to "Player" in the fixture scene
    fake = FakeUnityCli(status="NOT_ATTACHED", guid=GUID_OTHER)
    result = _detach(
        tools_module,
        monkeypatch,
        fake,
        service,
        workspace,
        script_path="Assets/Scripts/PlayerMove.cs",
    )

    assert result["status"] == "ok", result
    assert result["detached"] is False
    assert result["unity_status"] == "NOT_ATTACHED"
    assert "tidak terpasang" in result["note"]
    assert result["guid"] == GUID_OTHER
    assert result["scene_parse_verified"] is True
    assert not (_editor_dir(workspace) / "AetherTools_Detach.cs").exists()
    # the unrelated (still attached) PlayerController is untouched
    assert GUID_CONTROLLER in workspace["scene"].read_text(encoding="utf-8")


def test_game_object_not_found_is_reported(tools_module, monkeypatch, service, workspace):
    fake = FakeUnityCli(status="NOT_FOUND")
    result = _detach(tools_module, monkeypatch, fake, service, workspace)

    assert result["status"] == "error", result
    assert "NOT_FOUND" in result["reason"]
    assert "Player" in result["reason"]
    assert result["unity_status"] == "NOT_FOUND"
    assert result["unity_result"]["status"] == "NOT_FOUND"
    assert not (_editor_dir(workspace) / "AetherTools_Detach.cs").exists()


def test_unity_error_status_is_reported(tools_module, monkeypatch, service, workspace):
    fake = FakeUnityCli(status="ERROR")
    result = _detach(tools_module, monkeypatch, fake, service, workspace)

    assert result["status"] == "error"
    assert "boom" in result["reason"]
    assert result["unity_status"] == "ERROR"
    assert not (_editor_dir(workspace) / "AetherTools_Detach.cs").exists()


def test_missing_result_json_is_reported(tools_module, monkeypatch, service, workspace):
    fake = FakeUnityCli(write_result=False)
    result = _detach(tools_module, monkeypatch, fake, service, workspace)

    assert result["status"] == "error"
    assert "JSON" in result["reason"]
    assert result["log_tail"]  # the Unity log is still surfaced


def test_scene_parse_verification_requires_monobehaviour_gone(
    tools_module, monkeypatch, service, workspace
):
    fake = FakeUnityCli()  # says ok but the scene is left untouched
    result = _detach(tools_module, monkeypatch, fake, service, workspace)

    assert result["status"] == "error"
    assert "scene_parse" in result["reason"]
    assert GUID_CONTROLLER in result["reason"]


def test_script_class_lookup(tools_module, monkeypatch, service, workspace):
    fake = FakeUnityCli(scene=workspace["scene"])
    arguments = _arguments(workspace)
    arguments.pop("script_path")
    arguments["script_class"] = "PlayerController"
    monkeypatch.setattr(tools_module, "_run_unity_cli", fake)
    tool = tools_module.SceneDetachTool(service, root=workspace["root"])
    result = tool.execute(**arguments)

    assert result["status"] == "ok", result
    assert result["script_class"] == "PlayerController"
    assert result["script"].endswith("Assets/Scripts/PlayerController.cs")
    assert result["guid"] == GUID_CONTROLLER

    missing = tool.execute(
        **{
            **_arguments(workspace),
            "script_class": "Ghost",
            "script_path": None,
        }
    )
    assert missing["status"] == "error"
    assert "Ghost" in missing["reason"]

    neither = tool.execute(
        **{**_arguments(workspace), "script_path": None}
    )
    assert neither["status"] == "error"
    assert "script_path" in neither["reason"]


def test_library_guard_and_path_escape(tools_module, service, workspace):
    tool = tools_module.SceneDetachTool(service, root=workspace["root"])

    guarded = tool.execute(**_arguments(workspace, scene_path="Library/Scene.unity"))
    assert guarded["status"] == "error"
    assert "library" in guarded["reason"].lower()

    guarded_script = tool.execute(
        **_arguments(workspace, script_path="Temp/PlayerController.cs")
    )
    assert guarded_script["status"] == "error"
    assert "temp" in guarded_script["reason"].lower()

    for folder in ("Build", "Obj"):
        denied = tool.execute(
            **_arguments(workspace, script_path=f"{folder}/PlayerController.cs")
        )
        assert denied["status"] == "error"
        assert folder.lower() in denied["reason"].lower()

    with pytest.raises(ToolValidationError):
        tool.execute(**_arguments(workspace, scene_path="../outside/Evil.unity"))
    with pytest.raises(ToolValidationError):
        tool.execute(**_arguments(workspace, script_path="../../evil.cs"))


def test_input_validation_without_launching_unity(tools_module, service, workspace):
    tool = tools_module.SceneDetachTool(service, root=workspace["root"])

    no_meta = tool.execute(**_arguments(workspace, script_path="Assets/Scripts/NoMeta.cs"))
    assert no_meta["status"] == "error"
    assert ".meta" in no_meta["reason"]

    not_unity = tool.execute(
        **_arguments(workspace, scene_path="Assets/Scripts/PlayerController.cs")
    )
    assert not_unity["status"] == "error"
    assert ".unity" in not_unity["reason"]

    not_cs = tool.execute(
        **_arguments(workspace, script_path="Assets/Scenes/SampleScene.unity")
    )
    assert not_cs["status"] == "error"
    assert ".cs" in not_cs["reason"]

    missing_scene = tool.execute(**_arguments(workspace, scene_path="Assets/Scenes/Nope.unity"))
    assert missing_scene["status"] == "error"
    assert "tidak ditemukan" in missing_scene["reason"]

    missing_editor = tool.execute(**_arguments(workspace, editor_path="C:/Nope/Unity.exe"))
    assert missing_editor["status"] == "error"
    assert "editor_path" in missing_editor["reason"]

    not_unity_exe = tool.execute(
        **_arguments(
            workspace,
            editor_path=str(workspace["root"] / "Assets" / "Scripts" / "PlayerController.cs"),
        )
    )
    assert not_unity_exe["status"] == "error"
    assert "Unity.exe" in not_unity_exe["reason"]

    with pytest.raises(ToolValidationError):
        tool.execute(**_arguments(workspace, game_object="  "))


def test_detach_script_mengandung_using_System_Reflection(
    tools_module, monkeypatch, service, workspace
):
    """Regresi: template C# wajib punya ``using System.Reflection;``.

    Tanpa using itu ``Assembly`` (dipakai saat me-resolve nama class script)
    tidak bisa di-compile, Unity gagal compile, script editor sementara tidak
    menulis file hasil JSON -> scene_detach gagal.
    """
    # 1. langsung pada template
    assert "using System.Reflection;" in tools_module._DETACH_SCRIPT_TEMPLATE
    assert "Assembly" in tools_module._DETACH_SCRIPT_TEMPLATE

    # 2. dan pada script C# yang benar-benar di-generate untuk Unity
    fake = FakeUnityCli(scene=workspace["scene"])
    result = _detach(tools_module, monkeypatch, fake, service, workspace)
    assert result["status"] == "ok", result
    assert "using System.Reflection;" in fake.script_source
    # the using must sit in the header block (before the class declaration)
    header = fake.script_source.split("public static class")[0]
    assert "using System.Reflection;" in header
