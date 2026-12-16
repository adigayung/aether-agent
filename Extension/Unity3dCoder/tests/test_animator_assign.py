"""Mocked-CLI tests for the 22nd Unity3dCoder tool ``unity3d.coder.animator_assign``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_AnimatorAssign.cs`` script, writes the Unity
``-logFile`` plus the JSON result file (``<logFile>.result.json``) and rewrites
the ``.unity`` scene the way ``GetComponent<Animator>() ??
AddComponent<Animator>()`` + ``runtimeAnimatorController`` +
``EditorSceneManager.SaveScene`` would. Verification is read-only: the Animator
component through ``scene_parse``, the controller GUID inside the scene YAML
and the controller name Unity read back.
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

SCRIPT_NAME = "AetherTools_AnimatorAssign.cs"
METHOD = "AetherTools_AnimatorAssign.Assign"
TIMEOUT = 120
LOG_NAME = "unity_animator_assign.log"

SCENE_REL = "Assets/Scenes/SampleScene.unity"
CONTROLLER_REL = "Assets/Animators/Musuh.controller"
CONTROLLER_GUID = "c" * 32
EMPTY_GUID = "0" * 32

GO_ID, GO_TRANSFORM, ANIMATOR_ID = 100, 400, 9500


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _go_block(name="Musuh") -> str:
    return (
        f"--- !u!1 &{GO_ID}\n"
        "GameObject:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_Name: {name}\n"
        "  m_TagString: Untagged\n"
        "  m_IsActive: 1\n"
        f"--- !u!4 &{GO_TRANSFORM}\n"
        "Transform:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {GO_ID}}}\n"
        "  m_LocalPosition: {x: 0, y: 0, z: 0}\n"
        "  m_Father: {fileID: 0}\n"
    )


def _animator_block(guid, animator_id=ANIMATOR_ID) -> str:
    return (
        f"--- !u!95 &{animator_id}\n"
        "Animator:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {GO_ID}}}\n"
        "  m_Enabled: 1\n"
        f"  m_Controller: {{fileID: 9100000, guid: {guid}, type: 2}}\n"
    )


def _scene_text(name="Musuh", *, guid=None) -> str:
    header = "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n"
    body = _go_block(name)
    if guid is not None:
        body += _animator_block(guid)
    return header + body


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


@pytest.fixture(scope="module")
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_animator_assign_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_animator_assign_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    scene = _write(root / SCENE_REL, _scene_text())
    controller = _write(
        root / CONTROLLER_REL,
        "%YAML 1.1\n--- !u!91 &9100000\nAnimatorController:\n  m_Name: Musuh\n",
    )
    _write(
        root / (CONTROLLER_REL + ".meta"),
        "fileFormatVersion: 2\nguid: " + CONTROLLER_GUID + "\n",
    )
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {
        "root": root,
        "scene": scene,
        "controller": controller,
        "editor": editor,
        "tmp": tmp_path,
    }


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.AnimatorAssignTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + simulates the Animator."""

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
                "fileFormatVersion: 2\nguid: " + "4" * 32 + "\n",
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


def _ok_result(controller_name="Musuh", *, added=True):
    return {
        "status": "ok",
        "game_object": "Musuh",
        "controller": CONTROLLER_REL,
        "controller_name": controller_name,
        "file_id": str(GO_ID),
        "added": added,
        "saved": True,
    }


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "target": "Musuh",
        "controller_path": str(workspace["controller"]),
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.animator_assign"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in ("target", "controller_path", "scene_path", "editor_path"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"target", "controller_path"}


# ---------------------------------------------------------------------------
# generated C# script (runtimeAnimatorController, Animator added when missing)
# ---------------------------------------------------------------------------
def test_generated_script_assigns_runtime_controller(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace, result=_ok_result(), scene_after=_scene_text(guid=CONTROLLER_GUID)
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_AnimatorAssign" in script
    assert "public static void Assign()" in script
    assert 'private const string ScenePath = @"' + SCENE_REL + '";' in script
    assert 'private const string ObjectName = @"Musuh";' in script
    assert 'private const string ControllerPath = @"' + CONTROLLER_REL + '";' in script
    assert "AssetDatabase.LoadAssetAtPath<RuntimeAnimatorController>(ControllerPath)" in script
    assert "go.GetComponent<Animator>()" in script
    assert "go.AddComponent<Animator>()" in script
    assert "animator.runtimeAnimatorController = controller;" in script
    assert "animator.runtimeAnimatorController;" in script  # read-back
    assert 'Field("status", "CONTROLLER_NOT_FOUND")' in script
    assert "EditorSceneManager.SaveScene(scene)" in script
    assert out["status"] == "ok", out


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(guid=CONTROLLER_GUID),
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
    assert out["tool"] == "unity3d.coder.animator_assign"
    assert out["game_object"] == "Musuh"
    assert out["controller_name"] == "Musuh"
    assert out["animator_added"] is True
    assert out["assigned"] is True
    assert out["scene_verified"] is True
    assert out["unity_status"] == "ok"
    assert out["unity_launched"] is True


def test_default_scene_is_used_when_scene_path_is_omitted(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace, result=_ok_result(), scene_after=_scene_text(guid=CONTROLLER_GUID)
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    assert out["scene"].replace("\\", "/").endswith(SCENE_REL)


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
# pre-flight checks
# ---------------------------------------------------------------------------
def test_missing_controller_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        controller_path=str(workspace["root"] / "Assets" / "Animators" / "Hilang.controller"),
    )
    assert out["status"] == "error"
    assert "tidak ditemukan" in out["reason"]
    assert cli.commands == []


def test_non_controller_suffix_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        controller_path=str(workspace["scene"]),
    )
    assert out["status"] == "error"
    assert "bukan file .controller" in out["reason"]
    assert cli.commands == []


def test_controller_in_library_is_rejected(tool, workspace, tools_module, monkeypatch):
    cached = _write(workspace["root"] / "Library" / "Musuh.controller", "%YAML 1.1\n")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        controller_path=str(cached),
    )
    assert out["status"] == "error"
    assert "library/" in out["reason"].lower()
    assert cli.commands == []


def test_missing_target_game_object_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        target="TidakAda",
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "NOT_FOUND"
    assert cli.commands == []


def test_blank_target_raises_validation_error(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            target="   ",
        )
    assert cli.commands == []


def test_missing_default_scene_is_rejected(tool, workspace, tools_module, monkeypatch):
    workspace["scene"].unlink()
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "scene default" in out["reason"]
    assert cli.commands == []


# ---------------------------------------------------------------------------
# verification + Unity statuses + CLI failures
# ---------------------------------------------------------------------------
def test_wrong_controller_name_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(controller_name="Naga"),
        scene_after=_scene_text(guid=CONTROLLER_GUID),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi animator gagal" in out["reason"]
    assert "Naga" in out["reason"]


def test_missing_animator_component_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(), scene_after=_scene_text())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi animator gagal" in out["reason"]
    assert "Animator" in out["reason"]


def test_missing_controller_guid_in_scene_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace, result=_ok_result(), scene_after=_scene_text(guid=EMPTY_GUID)
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi animator gagal" in out["reason"]
    assert "GUID" in out["reason"]


def test_unity_controller_not_found_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace, result={"status": "CONTROLLER_NOT_FOUND", "controller": CONTROLLER_REL}
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "CONTROLLER_NOT_FOUND" in out["reason"]
    assert out["unity_status"] == "CONTROLLER_NOT_FOUND"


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
