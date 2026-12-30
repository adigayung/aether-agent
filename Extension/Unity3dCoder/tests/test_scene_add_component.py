"""Mocked-CLI tests for the 15th Unity3dCoder tool ``unity3d.coder.scene_add_component``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_AddComponent.cs`` script, writes the Unity
``-logFile`` and the JSON result file (``<logFile>.result.json``), and rewrites
the scene so the ``scene_parse`` verification (the component list of the
GameObject really contains the requested component) can succeed.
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

SCRIPT_NAME = "AetherTools_AddComponent.cs"
METHOD = "AetherTools_AddComponent.AddComponent"
TIMEOUT = 120
LOG_NAME = "unity_add_component.log"

PLAYER = "Player"
PLAYER_FILE_ID = 100000
COMPONENT = "Rigidbody"

_CLASS_IDS = {
    "Transform": 4,
    "Rigidbody": 54,
    "BoxCollider": 65,
    "SphereCollider": 135,
    "CapsuleCollider": 136,
    "AudioSource": 82,
}


def _scene_text(components=("Transform",)) -> str:
    """GameObject ``Player`` with exactly the given component documents."""
    refs = "".join(
        f"  - component: {{fileID: {PLAYER_FILE_ID + 1 + index}}}\n"
        for index, _ in enumerate(components)
    )
    text = (
        "%YAML 1.1\n"
        "%TAG !u! tag:unity3d.com,2011:\n"
        f"--- !u!1 &{PLAYER_FILE_ID}\n"
        "GameObject:\n"
        "  m_ObjectHideFlags: 0\n"
        "  m_Component:\n"
        f"{refs}"
        f"  m_Name: {PLAYER}\n"
        "  m_TagString: Untagged\n"
        "  m_IsActive: 1\n"
    )
    for index, key in enumerate(components):
        class_id = _CLASS_IDS.get(key, 114)
        text += (
            f"--- !u!{class_id} &{PLAYER_FILE_ID + 1 + index}\n"
            f"{key}:\n"
            "  m_ObjectHideFlags: 0\n"
            f"  m_GameObject: {{fileID: {PLAYER_FILE_ID}}}\n"
        )
        if key == "Transform":
            text += (
                "  m_LocalPosition: {x: 0, y: 0, z: 0}\n"
                "  m_Father: {fileID: 0}\n"
            )
    return text


def _scene_text_with_monobehaviour(script_name: str, script_guid="a" * 32) -> str:
    """Scene ``Player`` yang punya MonoBehaviour script custom (guid != 0).

    scene_parse memberi label komponen ``MonoBehaviour`` untuk dokumen
    MonoBehaviour tanpa ``m_Name``, jadi verifikasi komponen custom harus
    menerima label itu.
    """
    return _scene_text(("Transform",)) + (
        f"--- !u!114 &{PLAYER_FILE_ID + 50}\n"
        "MonoBehaviour:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {PLAYER_FILE_ID}}}\n"
        f"  m_Script: {{fileID: 11500000, guid: {script_guid}, type: 3}}\n"
        f"  m_Name: {script_name}\n"
    )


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
    return _load_module(TOOLS_PATH, "_unity3d_coder_add_component_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_add_component_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    scene = _write(root / "Assets" / "Scenes" / "SampleScene.unity", _scene_text())
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "scene": scene, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.SceneAddComponentTool(service, root=workspace["root"])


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
                "fileFormatVersion: 2\nguid: " + "f" * 32 + "\n",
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


def _ok_result(component=COMPONENT):
    return {
        "status": "ok",
        "game_object": PLAYER,
        "component": component,
        "added": True,
        "saved": True,
        "file_id": str(PLAYER_FILE_ID),
    }


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "scene_path": str(workspace["scene"]),
        "game_object": PLAYER,
        "component": COMPONENT,
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.scene_add_component"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in ("scene_path", "game_object", "component", "editor_path"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"scene_path", "game_object", "component"}
    assert set(tools_module_components()) == {
        "Rigidbody",
        "BoxCollider",
        "SphereCollider",
        "CapsuleCollider",
        "AudioSource",
    }


def tools_module_components():
    """Whitelist exposed by the tool module (helper for test_tool_contract)."""
    module = sys.modules["_unity3d_coder_add_component_tools"]
    return list(module.ADDABLE_COMPONENTS)


# ---------------------------------------------------------------------------
# generated C# script (AddComponent via typeof + ALREADY_EXISTS guard)
# ---------------------------------------------------------------------------
def test_generated_script_uses_add_component(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(("Transform", "Rigidbody")),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_AddComponent" in script
    assert "public static void AddComponent()" in script
    assert f'private const string ObjectName = @"{PLAYER}";' in script
    assert f'private const string ComponentName = @"{COMPONENT}";' in script
    assert 'if (name == "Rigidbody") { return typeof(Rigidbody); }' in script
    assert 'if (name == "BoxCollider") { return typeof(BoxCollider); }' in script
    assert 'if (name == "SphereCollider") { return typeof(SphereCollider); }' in script
    assert 'if (name == "CapsuleCollider") { return typeof(CapsuleCollider); }' in script
    assert 'if (name == "AudioSource") { return typeof(AudioSource); }' in script
    assert "go.GetComponent(type) != null" in script
    assert 'Field("status", "ALREADY_EXISTS")' in script
    assert "go.AddComponent(type)" in script
    assert "EditorSceneManager.SaveScene(scene)" in script
    assert out["status"] == "ok", out


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(("Transform", "Rigidbody")),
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
    assert out["tool"] == "unity3d.coder.scene_add_component"
    assert out["game_object"] == PLAYER
    assert out["component"] == COMPONENT
    assert out["added"] is True
    assert out["file_id"] == str(PLAYER_FILE_ID)
    assert out["unity_status"] == "ok"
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
# pre-flight checks
# ---------------------------------------------------------------------------
def test_invalid_component_name_is_rejected(tool, workspace, tools_module, monkeypatch):
    """Batch 2: nama komponen custom (class MonoBehaviour) sekarang BOLEH.

    Yang ditolak pre-flight tinggal nama yang BUKAN identifier C#/dotted
    (mis. mengandung spasi atau tanda baca) — Unity tidak dijalankan.
    """
    cli = FakeCli(workspace, result=_ok_result("Nav Mesh Agent"))
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        component="Nav Mesh Agent",
    )
    assert out["status"] == "error"
    assert "tidak valid" in out["reason"]
    assert out["unity_status"] == "UNKNOWN_TYPE"
    assert cli.commands == []


# ---------------------------------------------------------------------------
# Batch 2: custom MonoBehaviour (bukan component bawaan Unity)
# ---------------------------------------------------------------------------
def test_generated_script_can_resolve_custom_monobehaviour(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result("GameManager"),
        scene_after=_scene_text_with_monobehaviour("GameManager"),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        component="GameManager",
    )
    script = cli.script_texts[0]
    # built-in whitelist dipertahankan, tapi ada fallback ke type custom
    assert 'return FindCustomComponentType(name);' in script
    assert "candidate.FullName == name" in script
    assert "candidate.Name == name" in script
    assert "typeof(Component).IsAssignableFrom(candidate)" in script
    assert out["status"] == "ok", out
    assert out["component"] == "GameManager"


def test_namespaced_component_name_is_accepted(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result("GameNS.GameManager"),
        scene_after=_scene_text_with_monobehaviour("GameManager"),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        component="GameNS.GameManager",
    )
    assert out["status"] == "ok", out
    assert out["component"] == "GameNS.GameManager"
    script = cli.script_texts[0]
    assert 'private const string ComponentName = @"GameNS.GameManager";' in script
    assert "candidate.FullName == name" in script


def test_unknown_custom_class_is_a_clear_error(tool, workspace, tools_module, monkeypatch):
    """Class tidak ada / script belum ter-compile -> pesan jelas sebut nama class."""
    cli = FakeCli(
        workspace,
        result={
            "status": "UNKNOWN_TYPE",
            "game_object": PLAYER,
            "component": "GhostManager",
        },
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        component="GhostManager",
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "UNKNOWN_TYPE"
    assert "GhostManager" in out["reason"]
    assert "ter-compile" in out["reason"]


def test_add_failed_status_is_reported_not_silently_ok(
    tool, workspace, tools_module, monkeypatch
):
    """Unity melaporkan ADD_FAILED -> tool TIDAK pernah mengembalikan status ok."""
    cli = FakeCli(
        workspace,
        result={
            "status": "ADD_FAILED",
            "reason": "AddComponent('GameManager') mengembalikan null",
            "game_object": PLAYER,
            "component": "GameManager",
        },
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        component="GameManager",
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "ADD_FAILED"
    assert "ADD_FAILED" in out["reason"]
    assert "GameManager" in out["reason"]


def test_custom_component_missing_after_add_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    """Unity bilang ok tapi scene tidak berubah -> verifikasi scene_parse gagal."""
    cli = FakeCli(workspace, result=_ok_result("GameManager"), scene_after=_scene_text())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        component="GameManager",
    )
    assert out["status"] == "error"
    assert "Verifikasi scene_parse gagal" in out["reason"]
    assert "GameManager" in out["reason"]


def test_unknown_gameobject_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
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
    assert out["unity_status"] == "NOT_FOUND"
    assert cli.commands == []


def test_existing_component_is_rejected_before_unity(
    tool, workspace, tools_module, monkeypatch
):
    _write(workspace["scene"], _scene_text(("Transform", "Rigidbody")))
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "ALREADY_EXISTS" in out["reason"]
    assert "Rigidbody" in out["reason"]
    assert out["unity_status"] == "ALREADY_EXISTS"
    assert cli.commands == []
    assert not (workspace["root"] / "Assets" / "Editor").exists()


def test_blank_component_raises_validation_error(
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
            component="  ",
        )
    assert cli.commands == []


# ---------------------------------------------------------------------------
# Unity statuses
# ---------------------------------------------------------------------------
def test_unity_already_exists_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result={
            "status": "ALREADY_EXISTS",
            "game_object": PLAYER,
            "component": COMPONENT,
        },
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "ALREADY_EXISTS" in out["reason"]
    assert out["unity_status"] == "ALREADY_EXISTS"


def test_unity_unknown_type_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result={
            "status": "UNKNOWN_TYPE",
            "game_object": PLAYER,
            "component": COMPONENT,
        },
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "UNKNOWN_TYPE" in out["reason"]
    assert out["unity_status"] == "UNKNOWN_TYPE"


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
        raises=subprocess.TimeoutExpired(cmd=["Unity.exe"], timeout=TIMEOUT),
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
# scene_parse verification (component list)
# ---------------------------------------------------------------------------
def test_verification_fails_when_component_missing(
    tool, workspace, tools_module, monkeypatch
):
    # Unity claims success but the scene still has only the Transform
    cli = FakeCli(workspace, result=_ok_result(), scene_after=_scene_text(("Transform",)))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi scene_parse gagal" in out["reason"]
    assert "Rigidbody" in out["reason"]


# ---------------------------------------------------------------------------
# path guards
# ---------------------------------------------------------------------------
def test_library_guard_rejects_cache_dir(tool, workspace, tools_module, monkeypatch):
    cached = _write(workspace["root"] / "Library" / "Cache" / "Cached.unity", _scene_text())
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
