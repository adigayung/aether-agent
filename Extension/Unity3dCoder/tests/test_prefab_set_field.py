"""Mocked-CLI tests for the 16th Unity3dCoder tool ``unity3d.coder.prefab_set_field``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_PrefabSetField.cs`` script, writes the Unity
``-logFile`` and the JSON result file (``<logFile>.result.json``), and rewrites
the ``.prefab`` the way ``PrefabUtility.SaveAsPrefabAsset`` would. The tool
itself only READS the prefab YAML (never edits it by hand) — the edit happens
inside Unity through ``PrefabUtility`` and is asserted on the script text.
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

SCRIPT_NAME = "AetherTools_PrefabSetField.cs"
METHOD = "AetherTools_PrefabSetField.SetField"
TIMEOUT = 120
LOG_NAME = "unity_prefab_set_field.log"

PREFAB_NAME = "Player"
PREFAB_FILE_ID = 100
FIELD = "speed"


def _prefab_text(*, speed: str = "5") -> str:
    """Minimal Unity-like prefab YAML with one serialized ``speed`` field."""
    return (
        "%YAML 1.1\n"
        "%TAG !u! tag:unity3d.com,2011:\n"
        f"--- !u!1 &{PREFAB_FILE_ID}\n"
        "GameObject:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_Name: {PREFAB_NAME}\n"
        "  m_TagString: Untagged\n"
        "  m_IsActive: 1\n"
        "--- !u!114 &114000\n"
        "MonoBehaviour:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {PREFAB_FILE_ID}}}\n"
        "  m_Name: PlayerMove\n"
        "  m_EditorClassIdentifier: \n"
        f"  {FIELD}: {speed}\n"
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
    return _load_module(TOOLS_PATH, "_unity3d_coder_prefab_set_field_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_prefab_set_field_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    prefab = _write(root / "Assets" / "Prefabs" / "Player.prefab", _prefab_text())
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "prefab": prefab, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.PrefabSetFieldTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + inspects, never runs Unity."""

    def __init__(
        self,
        workspace,
        *,
        result=None,
        prefab_after=None,
        log_text="",
        raises=None,
        returncode=0,
    ) -> None:
        self.root = Path(workspace["root"])
        self.prefab = Path(workspace["prefab"])
        self.result = result
        self.prefab_after = prefab_after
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
                "fileFormatVersion: 2\nguid: " + "a" * 32 + "\n",
            )
        log_path = Path(self._value_after(command, "-logFile"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(self.log_text, encoding="utf-8")
        if self.raises is not None:
            raise self.raises
        if self.result is not None:
            result_path = log_path.with_name(log_path.name + ".result.json")
            result_path.write_text(json.dumps(self.result), encoding="utf-8")
        if self.prefab_after is not None:
            self.prefab.write_text(self.prefab_after, encoding="utf-8")
        return subprocess.CompletedProcess(command, self.returncode, "", "")


def _ok_result(field=FIELD, value="8", component="PlayerMove"):
    return {
        "status": "ok",
        "prefab": "Assets/Prefabs/Player.prefab",
        "game_object": PREFAB_NAME,
        "component": component,
        "field": field,
        "value": value,
    }


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "prefab_path": str(workspace["prefab"]),
        "field": FIELD,
        "value": 8,
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.prefab_set_field"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in ("prefab_path", "field", "value", "game_object", "component", "editor_path"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"prefab_path", "field", "value"}


# ---------------------------------------------------------------------------
# generated C# script (PrefabUtility, NOT manual YAML editing)
# ---------------------------------------------------------------------------
def test_generated_script_uses_prefab_utility(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(), prefab_after=_prefab_text(speed="8"))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_PrefabSetField" in script
    assert "public static void SetField()" in script
    assert 'private const string PrefabPath = @"Assets/Prefabs/Player.prefab";' in script
    assert f'private const string FieldName = @"{FIELD}";' in script
    assert 'private const string ValueText = @"8";' in script
    assert "PrefabUtility.LoadPrefabContents(PrefabPath)" in script
    assert "PrefabUtility.SaveAsPrefabAsset(root, PrefabPath)" in script
    assert "PrefabUtility.UnloadPrefabContents(root)" in script
    assert "new SerializedObject(component)" in script
    assert "FindProperty(FieldName)" in script
    assert "ApplyModifiedPropertiesWithoutUndo()" in script
    assert 'Field("status", "FIELD_NOT_FOUND")' in script
    # the tool never writes the prefab YAML itself from Python
    assert "File.WriteAllText(ResultPath" in script
    assert out["status"] == "ok", out


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        prefab_after=_prefab_text(speed="8"),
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
    assert out["tool"] == "unity3d.coder.prefab_set_field"
    assert out["field"] == FIELD
    assert out["value"] == "8"
    assert out["field_set"] is True
    assert out["component"] == "PlayerMove"
    assert out["game_object"] == PREFAB_NAME
    assert out["unity_status"] == "ok"
    assert out["prefab_verified"] is True
    assert out["command"] == command
    assert out["unity_launched"] is True
    assert out["log_tail"]


def test_string_value_is_supported(tool, workspace, tools_module, monkeypatch):
    result = _ok_result(field="label", value="hero")
    cli = FakeCli(workspace, result=result, prefab_after=_prefab_text(speed="8"))
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        field="label",
        value="hero",
    )
    assert out["status"] == "error"  # 'label' is not in the fake prefab -> verify fails
    assert "Verifikasi prefab gagal" in out["reason"]
    assert cli.script_texts[0].count('private const string ValueText = @"hero";') == 1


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
def test_invalid_field_name_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        field="speed: 99\n  hacked",
    )
    assert out["status"] == "error"
    assert "nama field sederhana" in out["reason"]
    assert cli.commands == []


def test_missing_value_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        value=None,
    )
    assert out["status"] == "error"
    assert "value" in out["reason"]
    assert cli.commands == []


def test_blank_field_raises_validation_error(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            field="   ",
        )
    assert cli.commands == []


# ---------------------------------------------------------------------------
# Unity statuses
# ---------------------------------------------------------------------------
def test_unity_field_not_found_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result={
            "status": "FIELD_NOT_FOUND",
            "prefab": "Assets/Prefabs/Player.prefab",
            "game_object": PREFAB_NAME,
            "component": "PlayerMove",
            "field": FIELD,
        },
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "FIELD_NOT_FOUND" in out["reason"]
    assert out["unity_status"] == "FIELD_NOT_FOUND"


def test_unity_unsupported_type_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result={
            "status": "UNSUPPORTED_TYPE",
            "prefab": "Assets/Prefabs/Player.prefab",
            "field": FIELD,
            "type": "PlayerMove:ObjectReference",
        },
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "UNSUPPORTED_TYPE" in out["reason"]
    assert out["unity_status"] == "UNSUPPORTED_TYPE"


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
# read-only prefab verification
# ---------------------------------------------------------------------------
def test_verification_fails_when_value_unchanged(
    tool, workspace, tools_module, monkeypatch
):
    # Unity claims success but the prefab still stores speed: 5
    cli = FakeCli(workspace, result=_ok_result(), prefab_after=_prefab_text(speed="5"))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi prefab gagal" in out["reason"]
    assert "5" in out["reason"]


def test_prefab_file_is_not_modified_on_error(tool, workspace, tools_module, monkeypatch):
    before = workspace["prefab"].read_text(encoding="utf-8")
    cli = FakeCli(workspace, result={"status": "FIELD_NOT_FOUND", "field": FIELD})
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert workspace["prefab"].read_text(encoding="utf-8") == before


# ---------------------------------------------------------------------------
# path guards
# ---------------------------------------------------------------------------
def test_non_prefab_file_rejected(tool, workspace, tools_module, monkeypatch):
    scene = _write(workspace["root"] / "Assets" / "Scenes" / "SampleScene.unity", "x: 1\n")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        prefab_path=str(scene),
    )
    assert out["status"] == "error"
    assert "bukan file .prefab" in out["reason"]
    assert cli.commands == []


def test_library_guard_rejects_cache_dir(tool, workspace, tools_module, monkeypatch):
    cached = _write(workspace["root"] / "Library" / "Cache" / "Cached.prefab", _prefab_text())
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        prefab_path=str(cached),
    )
    assert out["status"] == "error"
    assert "library/" in out["reason"].lower()
    assert cli.commands == []


def test_missing_prefab_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        prefab_path=str(workspace["root"] / "Assets" / "Prefabs" / "Ghost.prefab"),
    )
    assert out["status"] == "error"
    assert "tidak ditemukan" in out["reason"]
    assert cli.commands == []


def test_path_escape_rejected(tool, workspace, tools_module, monkeypatch):
    outside = _write(workspace["tmp"].parent / "Outside.prefab", _prefab_text())
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            prefab_path=str(outside),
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
