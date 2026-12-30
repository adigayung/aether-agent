"""Mocked-CLI tests for the batch-2 Unity3dCoder tool ``unity3d.coder.scene_new``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_NewScene.cs`` script, writes the Unity ``-logFile``
and the JSON result file (``<logFile>.result.json``), and (on success) creates
the new scene + its ``.meta`` so the ``scene_parse`` verification can run.

Covered: tool contract, temp script content (NewSceneSetup.DefaultGameObjects),
CLI command shape, temp script + .meta cleanup (also when the CLI raises), an
existing scene is NEVER overwritten, ALREADY_EXISTS from Unity, missing result
JSON, timeout, license hint, ``Library/`` + non-.unity + outside-Assets guards,
path escape, missing editor, and the ``scene_parse`` verification (Main Camera
+ Directional Light).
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

SCRIPT_NAME = "AetherTools_NewScene.cs"
METHOD = "AetherTools_NewScene.CreateNewScene"
TIMEOUT = 120
LOG_NAME = "unity_new_scene.log"

#: YAML a real Unity ``DefaultGameObjects`` scene contains (file ids differ in
#: the real editor; only the object names matter for scene_parse).
NEW_SCENE_TEXT = (
    "%YAML 1.1\n"
    "%TAG !u! tag:unity3d.com,2011:\n"
    "--- !u!1 &300000\n"
    "GameObject:\n"
    "  m_ObjectHideFlags: 0\n"
    "  m_Component:\n"
    "  - component: {fileID: 300001}\n"
    "  - component: {fileID: 300002}\n"
    "  m_Name: Main Camera\n"
    "  m_IsActive: 1\n"
    "--- !u!4 &300001\n"
    "Transform:\n"
    "  m_ObjectHideFlags: 0\n"
    "  m_GameObject: {fileID: 300000}\n"
    "  m_LocalPosition: {x: 0, y: 1, z: -10}\n"
    "  m_Father: {fileID: 0}\n"
    "--- !u!20 &300002\n"
    "Camera:\n"
    "  m_ObjectHideFlags: 0\n"
    "  m_GameObject: {fileID: 300000}\n"
    "--- !u!1 &300010\n"
    "GameObject:\n"
    "  m_ObjectHideFlags: 0\n"
    "  m_Component:\n"
    "  - component: {fileID: 300011}\n"
    "  - component: {fileID: 300012}\n"
    "  m_Name: Directional Light\n"
    "  m_IsActive: 1\n"
    "--- !u!4 &300011\n"
    "Transform:\n"
    "  m_ObjectHideFlags: 0\n"
    "  m_GameObject: {fileID: 300010}\n"
    "  m_LocalPosition: {x: 0, y: 3, z: 0}\n"
    "  m_Father: {fileID: 0}\n"
    "--- !u!108 &300012\n"
    "Light:\n"
    "  m_ObjectHideFlags: 0\n"
    "  m_GameObject: {fileID: 300010}\n"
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
    return _load_module(TOOLS_PATH, "_unity3d_coder_scene_new_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_scene_new_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    (root / "Assets" / "Scenes").mkdir(parents=True)
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {
        "root": root,
        "new_scene": root / "Assets" / "Scenes" / "Level2.unity",
        "editor": editor,
        "tmp": tmp_path,
    }


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.SceneNewTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + inspects, never runs Unity."""

    def __init__(
        self,
        workspace,
        *,
        result=None,
        create_scene=True,
        scene_text=NEW_SCENE_TEXT,
        write_meta=True,
        log_text="",
        raises=None,
        returncode=0,
    ) -> None:
        self.root = Path(workspace["root"])
        self.new_scene = Path(workspace["new_scene"])
        self.result = result
        self.create_scene = create_scene
        self.scene_text = scene_text
        self.write_meta = write_meta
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
        if existed and self.write_meta:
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
        if self.create_scene:
            self.new_scene.parent.mkdir(parents=True, exist_ok=True)
            self.new_scene.write_text(self.scene_text, encoding="utf-8")
            if self.write_meta:
                _write(
                    self.new_scene.with_name(self.new_scene.name + ".meta"),
                    "fileFormatVersion: 2\nguid: " + "c" * 32 + "\n",
                )
        return subprocess.CompletedProcess(command, self.returncode, "", "")


def _ok_result(scene="Assets/Scenes/Level2.unity"):
    return {
        "status": "ok",
        "scene": scene,
        "scene_name": "Level2",
        "saved": True,
        "file_exists": True,
        "meta_exists": True,
    }


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "scene_path": str(workspace["new_scene"]),
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.scene_new"
    assert tool.requires_approval is True
    schema = tool.input_schema
    assert "scene_path" in schema["properties"]
    assert "editor_path" in schema["properties"]
    assert set(schema["required"]) == {"scene_path"}


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        log_text="Unity batchmode log\nExiting batchmode.\n",
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)

    # 1. the temporary editor script really existed during the Unity run
    assert cli.script_existed == [True]
    script_text = cli.script_texts[0]
    assert "public static class AetherTools_NewScene" in script_text
    assert "public static void CreateNewScene()" in script_text
    # default Unity scene -> Main Camera + Directional Light
    assert "EditorSceneManager.NewScene(NewSceneSetup.DefaultGameObjects" in script_text
    assert "EditorSceneManager.SaveScene(scene, normalized)" in script_text
    assert "AssetDatabase.Refresh()" in script_text
    # never overwrite an existing scene
    assert 'Field("status", "ALREADY_EXISTS")' in script_text
    assert 'private const string NewScenePath = @"Assets/Scenes/Level2.unity";' in script_text

    # 2. the CLI command is the documented batchmode invocation
    command = cli.commands[0]
    assert command[0] == str(workspace["editor"])
    assert command[1:5] == ["-batchmode", "-nographics", "-quit", "-projectPath"]
    assert command[5] == str(workspace["root"])
    assert command[6] == "-executeMethod"
    assert command[7] == METHOD
    assert command[8] == "-logFile"
    assert command[9].replace("\\", "/").endswith(LOG_NAME)
    assert cli.timeouts == [TIMEOUT]

    # 3. temp script (+ .meta) and the created Assets/Editor folder are gone
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()

    # 4. report
    assert out["status"] == "ok", out
    assert out["tool"] == "unity3d.coder.scene_new"
    assert out["scene_path"] == "Assets/Scenes/Level2.unity"
    assert out["scene_name"] == "Level2"
    assert out["created"] is True
    assert out["meta_created"] is True
    assert out["unity_status"] == "ok"
    assert out["scene_parse_verified"] is True
    assert out["objects"] == ["Main Camera", "Directional Light"]
    assert out["unity_launched"] is True
    assert out["log_tail"]


def test_temp_script_removed_when_cli_raises(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, raises=OSError("unity exploded"), create_scene=False)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "gagal dijalankan" in out["reason"]
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not editor_dir.exists()


# ---------------------------------------------------------------------------
# never overwrite an existing scene
# ---------------------------------------------------------------------------
def test_existing_scene_is_never_overwritten(tool, workspace, tools_module, monkeypatch):
    scene = _write(workspace["new_scene"], NEW_SCENE_TEXT)
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "ALREADY_EXISTS"
    assert "ALREADY_EXISTS" in out["reason"]
    assert "tidak ditimpa" in out["reason"]
    assert cli.commands == []  # Unity not launched
    assert scene.read_text(encoding="utf-8") == NEW_SCENE_TEXT  # untouched
    assert not (workspace["root"] / "Assets" / "Editor").exists()


def test_leftover_meta_without_scene_is_rejected(tool, workspace, tools_module, monkeypatch):
    _write(
        workspace["new_scene"].with_name(workspace["new_scene"].name + ".meta"),
        "fileFormatVersion: 2\nguid: " + "d" * 32 + "\n",
    )
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "meta" in out["reason"].lower()
    assert cli.commands == []


def test_already_exists_status_from_unity(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result={"status": "ALREADY_EXISTS", "scene": "Assets/Scenes/Level2.unity"},
        create_scene=False,
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "ALREADY_EXISTS"
    assert "ALREADY_EXISTS" in out["reason"]


def test_not_in_assets_status_from_unity(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result={"status": "NOT_IN_ASSETS", "scene": "Scenes/Level2.unity"},
        create_scene=False,
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "NOT_IN_ASSETS"


def test_unity_error_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace, result={"status": "ERROR", "reason": "boom"}, create_scene=False
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "boom" in out["reason"]


def test_unknown_status_from_unity(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "WHATEVER"}, create_scene=False)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "WHATEVER" in out["reason"]


# ---------------------------------------------------------------------------
# CLI failures
# ---------------------------------------------------------------------------
def test_timeout_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        raises=subprocess.TimeoutExpired(cmd=["Unity.exe"], timeout=TIMEOUT),
        create_scene=False,
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "timeout" in out["reason"].lower()
    assert out["command"][7] == METHOD


def test_missing_result_json_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=None, log_text="some unity log\n", create_scene=False)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "tidak menulis file hasil JSON" in out["reason"]
    assert out["log_tail"] == ["some unity log"]


def test_license_problem_hint(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=None,
        log_text="[Licensing::Module] No valid Unity Editor license found.\n",
        create_scene=False,
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "lisensi" in out["reason"]


# ---------------------------------------------------------------------------
# scene_parse verification
# ---------------------------------------------------------------------------
def test_verification_fails_when_scene_file_missing(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), create_scene=False)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi scene baru gagal" in out["reason"]
    assert "tidak ada" in out["reason"]


def test_verification_fails_when_meta_missing(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), write_meta=False)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi scene baru gagal" in out["reason"]
    assert ".meta" in out["reason"]


def test_verification_fails_when_default_objects_missing(
    tool, workspace, tools_module, monkeypatch
):
    # Unity saved a scene but WITHOUT the Directional Light
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_text=NEW_SCENE_TEXT.replace("m_Name: Directional Light", "m_Name: Empty"),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi scene baru gagal" in out["reason"]
    assert "Directional Light" in out["reason"]


# ---------------------------------------------------------------------------
# path guards
# ---------------------------------------------------------------------------
def test_library_guard_rejects_cache_dir(tool, workspace, tools_module, monkeypatch):
    cached = workspace["root"] / "Library" / "Cache" / "Cached.unity"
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
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        scene_path=str(workspace["root"] / "Assets" / "Scenes" / "notes.txt"),
    )
    assert out["status"] == "error"
    assert "bukan file .unity" in out["reason"]
    assert cli.commands == []


def test_scene_outside_assets_rejected(tool, workspace, tools_module, monkeypatch):
    outside_assets = workspace["root"] / "Level2.unity"
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        scene_path=str(outside_assets),
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "NOT_IN_ASSETS"
    assert "Assets/" in out["reason"]
    assert cli.commands == []


def test_path_escape_rejected(tool, workspace, tools_module, monkeypatch):
    outside = _write(workspace["tmp"].parent / "Outside.unity", NEW_SCENE_TEXT)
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


def test_non_unity_editor_rejected(tool, workspace, tools_module, monkeypatch):
    other = _write(workspace["tmp"] / "Unity" / "UnityEditor.exe", "stub")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(other),
    )
    assert out["status"] == "error"
    assert "Unity.exe" in out["reason"]
    assert cli.commands == []


def test_blank_scene_path_raises_validation_error(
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
            scene_path="   ",
        )
    assert cli.commands == []
