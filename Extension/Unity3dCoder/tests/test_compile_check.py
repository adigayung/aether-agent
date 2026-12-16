"""Behaviour tests for ``unity3d.coder.compile_check`` (guarded Unity launch).

Every test mocks ``subprocess`` on the service module: the real Unity Editor is
NEVER launched, no real Unity project is touched and the log is only written to
a temp folder created by the service.
"""

from __future__ import annotations

import importlib.util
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
    return _load_module(SERVICE_PATH, "_unity3d_coder_compile_service")


@pytest.fixture(scope="module")
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_compile_tools")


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


def _log_path_from(command):
    return Path(command[command.index("-logFile") + 1])


class _FakeProcess:
    """Stand-in for ``subprocess.Popen`` — writes the fake log, never runs."""

    def __init__(self, command, log_text=None, exit_code=0, timeout=False):
        self.command = list(command)
        self.exit_code = exit_code
        self.timeout = timeout
        self.killed = False
        if log_text is not None:
            log_path = _log_path_from(self.command)
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(log_text, encoding="utf-8")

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

    def __init__(self, log_text=None, exit_code=0, timeout=False):
        self.commands = []
        self.processes = []
        self._log_text = log_text
        self._exit_code = exit_code
        self._timeout = timeout

    def Popen(self, command, **kwargs):  # noqa: N802 - mirrors the stdlib name
        command = list(command)
        self.commands.append(command)
        process = _FakeProcess(command, self._log_text, self._exit_code, self._timeout)
        self.processes.append(process)
        return process


ERROR_LOG = "\n".join(
    ["Unity Editor version is 6000.0.23f1", "Refreshing native plugins"]
    + ["Assets/Scripts/Player.cs(12,5): error CS1002: ; expected"]
    + [
        f"Assets/Scripts/Gen{i}.cs({i},9): error CS0103: The name 'x{i}' does not exist"
        for i in range(1, 40)
    ]
)

CLEAN_LOG = "\n".join(
    [
        "Unity Editor version is 6000.0.23f1",
        "-batchmode -quit -nologo",
        "Compilation finished, 0 errors",
        "Exiting batchmode.",
    ]
)


def test_missing_editor_path_returns_error_and_never_launches(
    service_module, workspace, monkeypatch
):
    fake = _FakeSubprocess()
    monkeypatch.setattr(service_module, "subprocess", fake)

    service = service_module.Unity3dCoderService(editor_path="")
    result = service.compile_check(str(workspace))

    assert result["status"] == "error"
    assert result["reason"]
    assert "editor_path" in result["reason"]
    assert fake.commands == [], "Unity tidak boleh dijalankan tanpa editor_path"


def test_disabled_compile_check_returns_skipped_and_never_launches(
    service_module, workspace, editor_exe, monkeypatch
):
    fake = _FakeSubprocess()
    monkeypatch.setattr(service_module, "subprocess", fake)

    service = service_module.Unity3dCoderService(
        editor_path=str(editor_exe), compile_check_enabled=False
    )
    result = service.compile_check(str(workspace))

    assert result["status"] == "skipped"
    assert result["reason"]
    assert fake.commands == [], "Unity tidak boleh dijalankan saat dinonaktifkan"


def test_compile_errors_are_parsed_and_capped_at_20(
    service_module, workspace, editor_exe, monkeypatch
):
    fake = _FakeSubprocess(log_text=ERROR_LOG, exit_code=1)
    monkeypatch.setattr(service_module, "subprocess", fake)

    service = service_module.Unity3dCoderService(editor_path=str(editor_exe))
    result = service.compile_check(str(workspace))

    assert result["status"] == "ok"
    assert result["compiled"] is False
    assert len(result["errors"]) == 20, "errors harus dibatasi maksimal 20"
    first = result["errors"][0]
    assert first["file"] == "Assets/Scripts/Player.cs"
    assert first["line_number"] == "12"
    assert "CS1002" in first["line"]
    assert result["log_path"].endswith("compile_check.log")
    # the log lives in a temp folder, never inside the Unity project
    assert not Path(result["log_path"]).is_relative_to(workspace)


def test_clean_log_reports_compiled_true(
    service_module, workspace, editor_exe, monkeypatch
):
    fake = _FakeSubprocess(log_text=CLEAN_LOG, exit_code=0)
    monkeypatch.setattr(service_module, "subprocess", fake)

    service = service_module.Unity3dCoderService(editor_path=str(editor_exe))
    result = service.compile_check(str(workspace))

    assert result["status"] == "ok"
    assert result["compiled"] is True
    assert result["errors"] == []


def test_timeout_kills_process_and_returns_timeout(
    service_module, workspace, editor_exe, monkeypatch
):
    fake = _FakeSubprocess(timeout=True)
    monkeypatch.setattr(service_module, "subprocess", fake)

    service = service_module.Unity3dCoderService(
        editor_path=str(editor_exe), compile_timeout=1
    )
    result = service.compile_check(str(workspace))

    assert result["status"] == "timeout"
    assert result["compiled"] is False
    assert result["reason"]
    assert len(fake.processes) == 1
    assert fake.processes[0].killed is True, "proses Unity harus di-kill saat timeout"


def test_command_is_batchmode_and_logs_outside_the_project(
    service_module, workspace, editor_exe, monkeypatch
):
    fake = _FakeSubprocess(log_text=CLEAN_LOG, exit_code=0)
    monkeypatch.setattr(service_module, "subprocess", fake)

    service = service_module.Unity3dCoderService(editor_path=str(editor_exe))
    result = service.compile_check(str(workspace))

    assert len(fake.commands) == 1
    command = fake.commands[0]
    assert command[0] == str(editor_exe)
    for flag in ("-batchmode", "-quit", "-nologo"):
        assert flag in command
    assert command[command.index("-projectPath") + 1] == str(workspace)
    assert command[command.index("-executeMethod") + 1] == (
        "UnityEditor.Compilation.CompilationPipeline.RequestScriptCompilation"
    )
    log_path = Path(command[command.index("-logFile") + 1])
    assert log_path.parent != workspace
    assert not log_path.is_relative_to(workspace)
    assert not list(workspace.rglob("*error*"))
    assert result["log_path"] == str(log_path)


def test_tool_layer_passes_editor_path_and_keeps_approval(
    service_module, tools_module, workspace, editor_exe, monkeypatch
):
    fake = _FakeSubprocess(log_text=CLEAN_LOG, exit_code=0)
    monkeypatch.setattr(service_module, "subprocess", fake)
    # Root validasi di-INJECT ke tool (bukan _DEFAULT_ROOT / install dir).
    monkeypatch.setattr(tools_module, "_INJECTED_ROOT", workspace.parent)

    service = service_module.Unity3dCoderService(editor_path=str(editor_exe))
    tools = {tool.name: tool for tool in tools_module.build_unity_tools(service)}
    tool = tools["unity3d.coder.compile_check"]

    assert tool.action_class.name == "COMMAND_EXECUTION"
    assert tool.approval_mode.name == "REQUIRE_APPROVAL"

    result = tool.execute(project_root=str(workspace))
    assert result["status"] == "ok"
    assert result["compiled"] is True
    assert len(fake.commands) == 1
