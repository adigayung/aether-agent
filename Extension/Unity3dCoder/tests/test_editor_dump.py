"""Behaviour tests for ``unity3d.coder.editor_dump`` (guarded Editor dump).

``subprocess`` is mocked on the service module: the real Unity Editor is NEVER
launched, no real Unity project is touched and every artifact (dump JSON,
log) lives in a temp folder created by the service. The only project write is
the temporary ``Assets/Editor/AetherTools.cs`` script, which must be gone again
after the call.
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

TOOLS_PATH = EXT_DIR / "tools" / "unity_tools.py"
SERVICE_PATH = EXT_DIR / "services" / "unity_service.py"


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_dump_service")


@pytest.fixture(scope="module")
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_dump_tools")


@pytest.fixture
def workspace(tmp_path):
    project = tmp_path / "FakeUnity"
    (project / "Assets" / "Scripts").mkdir(parents=True)
    (project / "ProjectSettings").mkdir()
    return project


@pytest.fixture
def editor_exe(tmp_path):
    exe = tmp_path / "Unity.exe"
    exe.write_text("not a real editor", encoding="utf-8")
    return exe


def _output_path_from_script(script: Path) -> Path:
    """Read the dump JSON path baked into the temporary ``AetherTools.cs``."""
    text = script.read_text(encoding="utf-8")
    marker = 'OutputPath = @"'
    start = text.index(marker) + len(marker)
    end = text.index('"', start)
    return Path(text[start:end])


class _FakeProcess:
    """Stand-in for ``subprocess.Popen`` — writes the fake dump, never runs."""

    def __init__(self, command, project_root, dump, exit_code, timeout):
        self.command = list(command)
        self.exit_code = exit_code
        self.timeout = timeout
        self.killed = False
        self.script_path = project_root / "Assets" / "Editor" / "AetherTools.cs"
        # Was the temporary editor script on disk when Unity was "launched"?
        self.script_existed_at_launch = self.script_path.is_file()
        log_path = Path(self.command[self.command.index("-logFile") + 1])
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("Unity Editor version is 6000.0.23f1\n", encoding="utf-8")
        if dump is not None and self.script_existed_at_launch:
            output = _output_path_from_script(self.script_path)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(dump, encoding="utf-8")

    def wait(self, timeout=None):  # noqa: ARG002
        if self.timeout:
            raise subprocess.TimeoutExpired(self.command, 1)
        return self.exit_code

    def kill(self):
        self.killed = True


class _FakeSubprocess:
    """Mock for the ``subprocess`` module used by the service."""

    DEVNULL = subprocess.DEVNULL
    TimeoutExpired = subprocess.TimeoutExpired

    def __init__(self, dump=None, exit_code=0, timeout=False):
        self.commands = []
        self.processes = []
        self._dump = dump
        self._exit_code = exit_code
        self._timeout = timeout

    def Popen(self, command, **kwargs):  # noqa: N802 - mirrors the stdlib name
        command = list(command)
        self.commands.append(command)
        project_root = Path(command[command.index("-projectPath") + 1])
        process = _FakeProcess(
            command, project_root, self._dump, self._exit_code, self._timeout
        )
        self.processes.append(process)
        return process


SCENE_DUMP = json.dumps(
    {
        "scene": "Main",
        "kind": "scene",
        "items": [
            {"name": "Player", "path": "Player", "components": ["Transform", "PlayerController"]},
            {"name": "Main Camera", "path": "Main Camera", "components": ["Transform", "Camera"]},
        ],
    }
)


def test_invalid_dump_type_is_error_and_never_launches(
    service_module, workspace, editor_exe, monkeypatch
):
    fake = _FakeSubprocess()
    monkeypatch.setattr(service_module, "subprocess", fake)

    service = service_module.Unity3dCoderService(editor_path=str(editor_exe))
    result = service.editor_dump(str(workspace), "prefab")

    assert result["status"] == "error"
    assert result["reason"]
    assert "dump_type" in result["reason"]
    assert fake.commands == [], "Unity tidak boleh dijalankan untuk dump_type tidak valid"
    assert not (workspace / "Assets" / "Editor").exists()


def test_missing_editor_path_is_error_and_never_launches(
    service_module, workspace, monkeypatch
):
    fake = _FakeSubprocess()
    monkeypatch.setattr(service_module, "subprocess", fake)

    service = service_module.Unity3dCoderService(editor_path="")
    result = service.editor_dump(str(workspace), "scene")

    assert result["status"] == "error"
    assert "editor_path" in result["reason"]
    assert fake.commands == [], "Unity tidak boleh dijalankan tanpa editor_path"
    assert not (workspace / "Assets" / "Editor").exists()


def test_disabled_editor_dump_is_skipped_and_never_launches(
    service_module, workspace, editor_exe, monkeypatch
):
    fake = _FakeSubprocess()
    monkeypatch.setattr(service_module, "subprocess", fake)

    service = service_module.Unity3dCoderService(
        editor_path=str(editor_exe), editor_dump_enabled=False
    )
    result = service.editor_dump(str(workspace), "scene")

    assert result["status"] == "skipped"
    assert result["reason"]
    assert fake.commands == [], "Unity tidak boleh dijalankan saat dinonaktifkan"
    assert not (workspace / "Assets" / "Editor").exists()


def test_log_dump_reads_fake_editor_log_and_keeps_last_100_lines(
    service_module, workspace, editor_exe, monkeypatch
):
    fake = _FakeSubprocess()
    monkeypatch.setattr(service_module, "subprocess", fake)

    log_dir = workspace / "Logs"
    log_dir.mkdir(parents=True)
    log = log_dir / "Editor.log"
    lines = [f"log line {i:04d}" for i in range(250)]
    log.write_text("\n".join(lines), encoding="utf-8")

    service = service_module.Unity3dCoderService(editor_path=str(editor_exe))
    result = service.editor_dump(str(workspace), "log")

    assert result["status"] == "ok"
    assert result["dump_type"] == "log"
    assert len(result["lines"]) == 100, "log harus dipotong ke 100 baris terakhir"
    assert result["lines"][-1] == "log line 0249"
    assert result["lines"][0] == "log line 0150"
    assert result["truncated"] is True
    assert result["line_count"] == 250
    assert result["log_path"] == str(log)
    assert fake.commands == [], "dump_type 'log' tidak boleh menjalankan Unity"


def test_missing_editor_log_is_error_without_launching_unity(
    service_module, workspace, editor_exe, monkeypatch
):
    fake = _FakeSubprocess()
    monkeypatch.setattr(service_module, "subprocess", fake)
    # make sure no machine-local Editor.log leaks into this test
    monkeypatch.setenv("LOCALAPPDATA", str(workspace / "no-appdata"))

    service = service_module.Unity3dCoderService(editor_path=str(editor_exe))
    result = service.editor_dump(str(workspace), "log")

    assert result["status"] == "error"
    assert "Editor.log" in result["reason"]
    assert fake.commands == []


def test_scene_dump_creates_then_removes_the_editor_script(
    service_module, workspace, editor_exe, monkeypatch
):
    fake = _FakeSubprocess(dump=SCENE_DUMP, exit_code=0)
    monkeypatch.setattr(service_module, "subprocess", fake)

    service = service_module.Unity3dCoderService(editor_path=str(editor_exe))
    result = service.editor_dump(str(workspace), "scene")

    script_path = workspace / "Assets" / "Editor" / "AetherTools.cs"
    assert len(fake.commands) == 1
    command = fake.commands[0]
    assert command[0] == str(editor_exe)
    for flag in ("-batchmode", "-quit", "-nologo"):
        assert flag in command
    assert command[command.index("-projectPath") + 1] == str(workspace)
    assert command[command.index("-executeMethod") + 1] == "AetherTools.Dump"
    log_path = Path(command[command.index("-logFile") + 1])
    assert not log_path.is_relative_to(workspace)

    # the script existed while Unity ran, and is gone afterwards
    assert fake.processes[0].script_existed_at_launch is True
    assert not script_path.exists(), "AetherTools.cs harus dihapus setelah dump"
    assert not (workspace / "Assets" / "Editor").exists(), (
        "Assets/Editor yang dibuat tool harus dihapus lagi"
    )
    assert not list(workspace.rglob("AetherTools.cs*"))

    assert result["status"] == "ok"
    assert result["dump_type"] == "scene"
    assert [item["name"] for item in result["items"]] == ["Player", "Main Camera"]
    assert "PlayerController" in result["items"][0]["components"]
    assert result["item_count"] == 2
    assert result["log_path"] == str(log_path)
    assert json.dumps(result)  # payload is JSON-serialisable


def test_hierarchy_dump_is_capped_at_50_game_objects(
    service_module, workspace, editor_exe, monkeypatch
):
    big_dump = json.dumps(
        {
            "scene": "Main",
            "kind": "hierarchy",
            "items": [
                {"name": f"Go{i}", "path": f"Go{i}", "components": ["Transform"]}
                for i in range(80)
            ],
        }
    )
    fake = _FakeSubprocess(dump=big_dump, exit_code=0)
    monkeypatch.setattr(service_module, "subprocess", fake)

    service = service_module.Unity3dCoderService(editor_path=str(editor_exe))
    result = service.editor_dump(str(workspace), "hierarchy")

    assert result["status"] == "ok"
    assert len(result["items"]) == 50, "hierarchy harus dipotong maksimal 50 GameObject"
    assert result["truncated"] is True
    assert not (workspace / "Assets" / "Editor" / "AetherTools.cs").exists()


def test_timeout_kills_process_and_removes_the_editor_script(
    service_module, workspace, editor_exe, monkeypatch
):
    fake = _FakeSubprocess(dump=SCENE_DUMP, timeout=True)
    monkeypatch.setattr(service_module, "subprocess", fake)

    service = service_module.Unity3dCoderService(
        editor_path=str(editor_exe), compile_timeout=1
    )
    result = service.editor_dump(str(workspace), "scene")

    assert result["status"] == "timeout"
    assert result["reason"]
    assert len(fake.processes) == 1
    assert fake.processes[0].killed is True, "proses Unity harus di-kill saat timeout"
    assert not (workspace / "Assets" / "Editor" / "AetherTools.cs").exists()
    assert not (workspace / "Assets" / "Editor").exists()


def test_tool_layer_keeps_approval_and_passes_dump_type(
    service_module, tools_module, workspace, editor_exe, monkeypatch
):
    fake = _FakeSubprocess(dump=SCENE_DUMP, exit_code=0)
    monkeypatch.setattr(service_module, "subprocess", fake)
    # Root validasi di-INJECT ke tool (bukan _DEFAULT_ROOT / install dir).
    monkeypatch.setattr(tools_module, "_INJECTED_ROOT", workspace.parent)

    service = service_module.Unity3dCoderService(editor_path=str(editor_exe))
    tools = {tool.name: tool for tool in tools_module.build_unity_tools(service)}
    tool = tools["unity3d.coder.editor_dump"]

    assert tool.action_class.name == "COMMAND_EXECUTION"
    assert tool.approval_mode.name == "REQUIRE_APPROVAL"

    result = tool.execute(
        project_root=str(workspace),
        dump_type="scene",
        editor_path=str(editor_exe),
    )
    assert result["status"] == "ok"
    assert len(fake.commands) == 1

    bad = tool.execute(project_root=str(workspace), dump_type="nope")
    assert bad["status"] == "error"
    assert len(fake.commands) == 1, "dump_type tidak valid tidak boleh menambah launch"
