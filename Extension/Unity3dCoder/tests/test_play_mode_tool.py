"""Partial mocked-runner tests for the NEW Unity3dCoder tool ``unity3d.coder.play_mode``.

Unity is NEVER launched here: ``play_mode_tools._run_play_unity`` is
monkeypatched by a fake that records the command, inspects the temporary
PlayMode test package (``Assets/AetherPlayModeTemp/``), writes the JSON result
file and the screenshot the way the generated C# test would. Only the play_mode
tool is exercised (no full pytest run).

Yang dibuktikan:
* tool contract (nama, schema, requires_approval, tanpa -nographics);
* CLI: ``-batchmode -runTests -testPlatform PlayMode -testResults ... -logFile``
  TANPA ``-quit`` dan TANPA ``-nographics``, saat Unity belum selesai;
* script C# + asmdef PlayMode sementara ada saat Unity jalan, dihapus lagi
  sesudahnya (termasuk saat error/timeout), ``Temp/UnityLockfile`` sisa juga;
* durasi/timeout absurd, scene hilang, suffix salah -> ditolak SEBELUM Unity;
* status ``ok`` (bersih) vs ``played_with_errors`` (ada error / object hilang);
* error + stack trace + object checks + screenshot dilaporkan apa adanya;
* timeout -> status error dengan TIMEOUT jelas + proses dimatikan.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_THIS = Path(__file__).resolve()
EXT_DIR = _THIS.parents[1]
REPO_ROOT = _THIS.parents[3]

if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

TOOLS_PATH = EXT_DIR / "tools" / "play_mode_tools.py"
SCENE_TOOLS_PATH = EXT_DIR / "tools" / "scene_tools.py"
SERVICE_PATH = EXT_DIR / "services" / "unity_service.py"

ASMDEF_NAME = "AetherPlayModeTemp.asmdef"
SCRIPT_NAME = "AetherPlayModeTempRunner.cs"


def _scene_text() -> str:
    return (
        "%YAML 1.1\n"
        "%TAG !u! tag:unity3d.com,2011:\n"
        "--- !u!1 &100\n"
        "GameObject:\n"
        "  m_ObjectHideFlags: 0\n"
        "  m_Name: Main Camera\n"
        "  m_TagString: MainCamera\n"
        "  m_IsActive: 1\n"
        "--- !u!20 &200\n"
        "Camera:\n"
        "  m_ObjectHideFlags: 0\n"
        "  m_GameObject: {fileID: 100}\n"
        "  field of view: 60\n"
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
def scene_tools_module():
    existing = sys.modules.get("scene_tools")
    if existing is not None:
        return existing
    return _load_module(SCENE_TOOLS_PATH, "scene_tools")


@pytest.fixture(scope="module")
def tools_module(scene_tools_module):
    return _load_module(TOOLS_PATH, "_unity3d_coder_play_mode_tools")


@pytest.fixture(scope="module")
def service():
    module = _load_module(SERVICE_PATH, "_unity3d_coder_play_mode_service")
    return module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    scene = _write(root / "Assets" / "Scenes" / "SampleScene.unity", _scene_text())
    (root / "ProjectSettings").mkdir(parents=True, exist_ok=True)
    (root / "Temp").mkdir(parents=True, exist_ok=True)
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "scene": scene, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.PlayModeTool(service, root=workspace["root"])


def _ok_result(**overrides):
    result = {
        "status": "ok",
        "scene": "Assets/Scenes/SampleScene.unity",
        "played_seconds": 5.02,
        "frames": 301,
        "duration_seconds": 5.0,
        "error_count": 0,
        "errors": [],
        "screenshot_path": "",
        "screenshot_written": False,
        "screenshot_bytes": 0,
        "object_checks": [],
        "missing_objects": [],
        "inactive_objects": [],
        "message": "",
    }
    result.update(overrides)
    return result


class FakeRunner:
    """Stand-in for ``_run_play_unity`` — records + inspects, never runs Unity."""

    def __init__(self, workspace, *, result=None, timed_out=False, screenshot_bytes=0,
                 log_text="", leftover_lockfile=False, raises=None):
        self.root = Path(workspace["root"])
        self.result = result
        self.timed_out = timed_out
        self.screenshot_bytes = screenshot_bytes
        self.log_text = log_text
        self.leftover_lockfile = leftover_lockfile
        self.raises = raises
        self.commands = []
        self.timeouts = []
        self.asmdef_exists = []
        self.script_texts = []
        self.temp_dir_cleaned_before_return = []

    @staticmethod
    def _value_after(command, flag):
        return command[command.index(flag) + 1]

    def __call__(self, command, timeout):
        import subprocess

        self.commands.append(list(command))
        self.timeouts.append(timeout)
        package = self.root / "Assets" / "AetherPlayModeTemp"
        self.asmdef_exists.append((package / ASMDEF_NAME).is_file())
        script = package / SCRIPT_NAME
        self.script_texts.append(script.read_text(encoding="utf-8") if script.is_file() else "")
        log_path = Path(self._value_after(command, "-logFile"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(self.log_text, encoding="utf-8")
        if self.leftover_lockfile:
            (self.root / "Temp" / "UnityLockfile").write_text("stale lock", encoding="utf-8")
        if self.raises is not None:
            raise self.raises
        if self.timed_out:
            return {"returncode": None, "stdout": "", "stderr": "", "timed_out": True}
        result = dict(self.result) if isinstance(self.result, dict) else self.result
        if result is not None:
            # Emulate the C# test writing the screenshot it reported.
            shot = str(result.get("screenshot_path") or "")
            if shot and self.screenshot_bytes:
                out = Path(shot)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(b"\x89PNG" + b"0" * max(0, self.screenshot_bytes - 4))
                result["screenshot_bytes"] = out.stat().st_size
            result_path = self._result_path_from_script(self.script_texts[-1])
            if result_path:
                Path(result_path).write_text(json.dumps(result), encoding="utf-8")
        return {"returncode": 0, "stdout": "", "stderr": "", "timed_out": False}

    @staticmethod
    def _result_path_from_script(script_text: str) -> str:
        marker = 'private const string ResultPath = @"'
        for line in script_text.splitlines():
            line = line.strip()
            if line.startswith(marker) and line.endswith('";'):
                return line[len(marker):-2]
        return ""


def _run(tool, workspace, runner, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_play_unity", runner, raising=True)
    arguments = {
        "scene_path": str(workspace["scene"]),
        "duration_seconds": 5,
        "timeout_seconds": 120,
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.play_mode"
    assert tool.requires_approval is True
    assert tool.nographics is False
    schema = tool.input_schema
    for key in (
        "scene_path",
        "duration_seconds",
        "timeout_seconds",
        "screenshot_path",
        "check_objects",
        "editor_path",
    ):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"scene_path", "duration_seconds", "timeout_seconds"}


def test_registered_through_same_path_as_other_tools():
    sys.path.insert(0, str(EXT_DIR / "tools"))
    import unity_tools

    assert hasattr(unity_tools, "build_play_mode_tool")
    assert hasattr(unity_tools, "PlayModeTool")
    assert unity_tools.PlayModeTool.name == "unity3d.coder.play_mode"
    source = (EXT_DIR / "extension.py").read_text(encoding="utf-8")
    assert '"build_play_mode_tool"' in source


# ---------------------------------------------------------------------------
# pre-flight validation (Unity must NOT run)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("bad", ["abc", None, True, -1, 0, 0.01, 10000, float("nan")])
def test_bad_duration_rejected_before_unity(tool, workspace, monkeypatch, tools_module, bad):
    runner = FakeRunner(workspace, result=_ok_result())
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module,
               duration_seconds=bad)
    assert out["status"] == "error"
    assert "duration_seconds" in out["reason"]
    assert "Unity TIDAK dijalankan" in out["reason"]
    assert runner.commands == []


@pytest.mark.parametrize("bad", ["abc", None, True, 5, 1, 999999, float("inf")])
def test_bad_timeout_rejected_before_unity(tool, workspace, monkeypatch, tools_module, bad):
    runner = FakeRunner(workspace, result=_ok_result())
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module,
               duration_seconds=5, timeout_seconds=bad)
    assert out["status"] == "error"
    assert "timeout_seconds" in out["reason"]
    assert "Unity TIDAK dijalankan" in out["reason"]
    assert runner.commands == []


def test_timeout_not_greater_than_duration_rejected(tool, workspace, monkeypatch, tools_module):
    runner = FakeRunner(workspace, result=_ok_result())
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module,
               duration_seconds=30, timeout_seconds=20)
    assert out["status"] == "error"
    assert "LEBIH BESAR" in out["reason"]
    assert runner.commands == []


def test_missing_scene_rejected_before_unity(tool, workspace, monkeypatch, tools_module):
    runner = FakeRunner(workspace, result=_ok_result())
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module,
               scene_path=str(workspace["root"] / "Assets" / "Scenes" / "Nope.unity"))
    assert out["status"] == "error"
    assert "Nope.unity" in out["reason"]
    assert runner.commands == []


def test_non_unity_scene_rejected(tool, workspace, monkeypatch, tools_module):
    other = _write(workspace["root"] / "Assets" / "notes.txt", "x")
    runner = FakeRunner(workspace, result=_ok_result())
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module,
               scene_path=str(other))
    assert out["status"] == "error"
    assert ".unity" in out["reason"]
    assert runner.commands == []


def test_non_png_screenshot_rejected(tool, workspace, monkeypatch, tools_module):
    runner = FakeRunner(workspace, result=_ok_result())
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module,
               screenshot_path=str(workspace["root"] / "Assets" / "shot.jpg"))
    assert out["status"] == "error"
    assert ".png" in out["reason"]
    assert runner.commands == []


def test_bad_check_objects_rejected(tool, workspace, monkeypatch, tools_module):
    runner = FakeRunner(workspace, result=_ok_result())
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module,
               check_objects={"Main Camera": True})
    assert out["status"] == "error"
    assert "check_objects" in out["reason"]
    assert runner.commands == []


def test_unknown_argument_rejected(tool, workspace, monkeypatch, tools_module):
    runner = FakeRunner(workspace, result=_ok_result())
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module,
               bogus=1)
    assert out["status"] == "error"
    assert "bogus" in out["reason"]
    assert runner.commands == []


def test_editor_missing_rejected(tool, workspace, monkeypatch, tools_module):
    runner = FakeRunner(workspace, result=_ok_result())
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module,
               editor_path=str(workspace["tmp"] / "missing" / "Unity.exe"))
    assert out["status"] == "error"
    assert "editor_path" in out["reason"]
    assert runner.commands == []


# ---------------------------------------------------------------------------
# CLI + generated PlayMode test package
# ---------------------------------------------------------------------------
def test_cli_shape_and_mode_flags(tool, workspace, monkeypatch, tools_module):
    runner = FakeRunner(workspace, result=_ok_result())
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    command = runner.commands[0]
    assert "-batchmode" in command
    assert "-runTests" in command
    assert "-testPlatform" in command
    assert command[command.index("-testPlatform") + 1] == "PlayMode"
    assert "-testResults" in command
    assert "-logFile" in command
    assert "-projectPath" in command
    assert "-nographics" not in command
    assert "-quit" not in command
    assert runner.timeouts == [120]
    assert runner.asmdef_exists == [True]


def test_generated_script_is_a_playmode_test_without_save(tool, workspace, monkeypatch,
                                                          tools_module):
    runner = FakeRunner(workspace, result=_ok_result())
    _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module)
    script = runner.script_texts[0]
    assert "[UnityTest]" in script
    assert "LoadSceneInPlayMode" in script
    assert "logMessageReceived" in script
    assert "LogAssert.ignoreFailingMessages" in script
    assert "LogType.Error" in script and "LogType.Exception" in script
    assert "stackTrace" in script
    assert "activeInHierarchy" in script
    assert "RenderTexture" in script and "ReadPixels" in script
    assert "EncodeToPNG" in script
    for forbidden in ("SaveScene", "MarkSceneDirty", "SaveAssets"):
        assert forbidden not in script, forbidden


def test_temp_package_and_lockfile_are_removed_after_success(tool, workspace, monkeypatch,
                                                             tools_module):
    runner = FakeRunner(workspace, result=_ok_result(), leftover_lockfile=True)
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    assert not (workspace["root"] / "Assets" / "AetherPlayModeTemp").exists()
    assert not (workspace["root"] / "Temp" / "UnityLockfile").exists()
    assert out["temp_assembly_removed"] is True
    assert out["lockfile_removed"] is True


def test_scene_is_not_modified(tool, workspace, monkeypatch, tools_module):
    before = hashlib.sha256(workspace["scene"].read_bytes()).hexdigest()
    runner = FakeRunner(workspace, result=_ok_result())
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module)
    after = hashlib.sha256(workspace["scene"].read_bytes()).hexdigest()
    assert out["status"] == "ok"
    assert before == after
    assert out["scene_unchanged"] is True
    assert out["scene_saved"] is False


# ---------------------------------------------------------------------------
# report content + status distinction
# ---------------------------------------------------------------------------
def test_clean_play_reports_frames_duration_and_no_errors(tool, workspace, monkeypatch,
                                                          tools_module):
    runner = FakeRunner(workspace, result=_ok_result())
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok"
    assert out["success"] is True
    assert out["had_errors"] is False
    assert out["played_seconds"] == 5.02
    assert out["frames"] == 301
    assert out["error_count"] == 0
    assert out["errors"] == []


def test_errors_make_status_played_with_errors(tool, workspace, monkeypatch, tools_module):
    errors = [
        {
            "message": "NullReferenceException%3A%20Object%20reference%20not%20set",
            "stack_trace": "AetherPlayModeTempRunner%3ALine%2042%0AUnityEngine.Debug%3ALogError",
            "type": "Exception",
        },
        {"message": "Boom%21", "stack_trace": "at%20Foo.Bar%28%29", "type": "Error"},
    ]
    runner = FakeRunner(
        workspace, result=_ok_result(error_count=2, errors=errors)
    )
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "played_with_errors"
    assert out["success"] is False
    assert out["had_errors"] is True
    assert out["error_count"] == 2
    # URL-escaped C# payloads are decoded for the report.
    assert [e["message"] for e in out["errors"]] == [
        "NullReferenceException: Object reference not set",
        "Boom!",
    ]
    assert out["errors"][0]["stack_trace"].splitlines()[0] == "AetherPlayModeTempRunner:Line 42"
    assert out["errors"][0]["type"] == "Exception"
    assert "TAPI" in out["message"]


def test_missing_object_reported_by_name(tool, workspace, monkeypatch, tools_module):
    result = _ok_result(
        object_checks=[
            {"name": "Main%20Camera", "found": True, "active": True, "matches": 1},
            {"name": "Ghost", "found": False, "active": False, "matches": 0},
        ],
        missing_objects=["Ghost"],
        inactive_objects=[],
    )
    runner = FakeRunner(workspace, result=result)
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module,
               check_objects=["Main Camera", "Ghost"])
    assert out["status"] == "played_with_errors"
    assert out["missing_objects"] == ["Ghost"]
    assert "Ghost" in out["message"]
    assert out["object_checks"][0]["name"] == "Main Camera"
    assert out["object_checks"][1]["found"] is False


def test_inactive_object_reported(tool, workspace, monkeypatch, tools_module):
    result = _ok_result(
        object_checks=[{"name": "Player", "found": True, "active": False, "matches": 1}],
        missing_objects=[],
        inactive_objects=["Player"],
    )
    runner = FakeRunner(workspace, result=result)
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module,
               check_objects=["Player"])
    assert out["status"] == "played_with_errors"
    assert out["inactive_objects"] == ["Player"]
    assert "Player" in out["message"]


def test_screenshot_path_reported_and_verified(tool, workspace, monkeypatch, tools_module):
    shot = workspace["root"] / "Assets" / "Screenshots" / "play_end.png"
    result = _ok_result(screenshot_path=shot.as_posix(), screenshot_written=True,
                        screenshot_bytes=64)
    runner = FakeRunner(workspace, result=result, screenshot_bytes=64)
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module,
               screenshot_path=str(shot))
    assert out["status"] == "ok", out
    assert out["screenshot_path"] == shot.resolve().as_posix()
    assert out["screenshot_bytes"] == 64
    assert shot.is_file()


def test_missing_screenshot_after_run_fails_verification(tool, workspace, monkeypatch,
                                                         tools_module):
    shot = workspace["root"] / "Assets" / "Screenshots" / "never.png"
    result = _ok_result(screenshot_path=shot.as_posix(), screenshot_written=True,
                        screenshot_bytes=64)
    runner = FakeRunner(workspace, result=result, screenshot_bytes=0)
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module,
               screenshot_path=str(shot))
    assert out["status"] == "error"
    assert "screenshot tidak ditemukan" in out["reason"]


# ---------------------------------------------------------------------------
# timeout
# ---------------------------------------------------------------------------
def test_timeout_reports_clearly_and_cleans_up(tool, workspace, monkeypatch, tools_module):
    runner = FakeRunner(workspace, timed_out=True, leftover_lockfile=True)
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module,
               duration_seconds=5, timeout_seconds=30)
    assert out["status"] == "error"
    assert "TIMEOUT" in out["reason"]
    assert "DIMATIKAN" in out["reason"]
    assert out["unity_status"] == "TIMEOUT"
    assert out["timeout_seconds"] == 30
    assert out["killed"] is True
    assert not (workspace["root"] / "Assets" / "AetherPlayModeTemp").exists()
    assert not (workspace["root"] / "Temp" / "UnityLockfile").exists()


def test_kill_process_tree_uses_taskkill(monkeypatch):
    """_kill_process_tree must call taskkill /F /T /PID <pid> (Windows tree kill)."""
    sys.path.insert(0, str(EXT_DIR / "tools"))
    import play_mode_tools

    calls = []

    class FakeCompleted:
        returncode = 0

    def fake_run(command, **kwargs):
        calls.append(list(command))
        return FakeCompleted()

    monkeypatch.setattr(play_mode_tools.subprocess, "run", fake_run)

    class FakeProcess:
        pid = 4242

        def kill(self):  # pragma: no cover - should not be needed when taskkill works
            calls.append(["kill"])

    play_mode_tools._kill_process_tree(FakeProcess())
    assert calls == [["taskkill", "/F", "/T", "/PID", "4242"]]


def test_cli_error_reports_error(tool, workspace, monkeypatch, tools_module):
    runner = FakeRunner(workspace, raises=RuntimeError("boom-launch"))
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "boom-launch" in out["reason"]
    assert not (workspace["root"] / "Assets" / "AetherPlayModeTemp").exists()


def test_no_result_json_reports_error(tool, workspace, monkeypatch, tools_module):
    runner = FakeRunner(workspace, result=None)
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "hasil JSON" in out["reason"]


def test_unity_error_status_is_surfaced(tool, workspace, monkeypatch, tools_module):
    result = _ok_result(status="SCENE_LOAD_FAILED", message="LoadSceneInPlayMode null")
    runner = FakeRunner(workspace, result=result)
    out = _run(tool, workspace, runner, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "SCENE_LOAD_FAILED" in out["reason"]
    assert "LoadSceneInPlayMode null" in out["reason"]
