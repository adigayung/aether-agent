"""Mocked-CLI tests for the 18th Unity3dCoder tool ``unity3d.coder.prefab_create_from_fbx``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_PrefabFromFbx.cs`` script, writes the Unity
``-logFile`` plus the JSON result file (``<logFile>.result.json``) and creates
the ``.prefab`` the way ``PrefabUtility.SaveAsPrefabAsset`` would. The tool
itself NEVER writes prefab YAML from Python.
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

SCRIPT_NAME = "AetherTools_PrefabFromFbx.cs"
METHOD = "AetherTools_PrefabFromFbx.CreatePrefab"
TIMEOUT = 120
LOG_NAME = "unity_prefab_from_fbx.log"

FBX_REL = "Assets/Models/Musuh.fbx"
PREFAB_REL = "Assets/Prefabs/Musuh.prefab"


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
    return _load_module(TOOLS_PATH, "_unity3d_coder_prefab_from_fbx_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_prefab_from_fbx_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    fbx = _write(root / FBX_REL, "fake fbx asset\n")
    _write(root / FBX_REL.replace(".fbx", ".fbx.meta"), "fileFormatVersion: 2\nguid: " + "d" * 32 + "\n")
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "fbx": fbx, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.PrefabCreateFromFbxTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + simulates SaveAsPrefabAsset."""

    def __init__(
        self,
        workspace,
        *,
        result=None,
        write_prefab=True,
        write_meta=True,
        log_text="",
        raises=None,
        returncode=0,
    ) -> None:
        self.root = Path(workspace["root"])
        self.prefab = self.root / PREFAB_REL
        self.result = result
        self.write_prefab = write_prefab
        self.write_meta = write_meta
        self.log_text = log_text
        self.raises = raises
        self.returncode = returncode
        self.commands = []
        self.timeouts = []
        self.script_existed = []
        self.script_texts = []
        self.prefab_existed_before = None

    @staticmethod
    def _value_after(command, flag):
        return command[command.index(flag) + 1]

    def __call__(self, command, timeout):
        self.commands.append(list(command))
        self.timeouts.append(timeout)
        self.prefab_existed_before = self.prefab.is_file()
        script = self.root / "Assets" / "Editor" / SCRIPT_NAME
        existed = script.is_file()
        self.script_existed.append(existed)
        self.script_texts.append(script.read_text(encoding="utf-8") if existed else "")
        if existed:
            _write(
                script.with_name(script.name + ".meta"),
                "fileFormatVersion: 2\nguid: " + "e" * 32 + "\n",
            )
        log_path = Path(self._value_after(command, "-logFile"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(self.log_text, encoding="utf-8")
        if self.raises is not None:
            raise self.raises
        if self.write_prefab:
            _write(self.prefab, "%YAML 1.1\n--- !u!1 &100\nGameObject:\n  m_Name: Musuh\n")
            if self.write_meta:
                _write(
                    self.prefab.with_name(self.prefab.name + ".meta"),
                    "fileFormatVersion: 2\nguid: " + "f" * 32 + "\n",
                )
        if self.result is not None:
            result_path = log_path.with_name(log_path.name + ".result.json")
            result_path.write_text(json.dumps(self.result), encoding="utf-8")
        return subprocess.CompletedProcess(command, self.returncode, "", "")


def _ok_result():
    return {
        "status": "ok",
        "fbx": FBX_REL,
        "prefab": PREFAB_REL,
        "name": "Musuh",
        "prefab_exists": True,
        "meta_exists": True,
    }


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "fbx_path": str(workspace["fbx"]),
        "prefab_path": str(workspace["root"] / PREFAB_REL),
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.prefab_create_from_fbx"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in ("fbx_path", "prefab_path", "editor_path"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"fbx_path", "prefab_path"}


# ---------------------------------------------------------------------------
# generated C# script (LoadAssetAtPath + SaveAsPrefabAsset, no manual YAML)
# ---------------------------------------------------------------------------
def test_generated_script_uses_prefab_utility(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_PrefabFromFbx" in script
    assert "public static void CreatePrefab()" in script
    assert 'private const string FbxPath = @"' + FBX_REL + '";' in script
    assert 'private const string PrefabPath = @"' + PREFAB_REL + '";' in script
    assert "AssetDatabase.LoadAssetAtPath<GameObject>(FbxPath)" in script
    assert "PrefabUtility.SaveAsPrefabAsset(model, normalized)" in script
    assert 'Field("status", "FBX_NOT_FOUND")' in script
    assert "File.WriteAllText(ResultPath" in script
    assert out["status"] == "ok", out


def test_prefab_is_not_written_from_python(tool, workspace, tools_module, monkeypatch):
    """The .prefab must not exist before Unity runs (no hand-made YAML)."""
    cli = FakeCli(workspace, result=_ok_result())
    _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert cli.prefab_existed_before is False
    prefab = workspace["root"] / PREFAB_REL
    assert prefab.is_file()
    assert "PrefabUtility.SaveAsPrefabAsset" in cli.script_texts[0]


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), log_text="Unity batchmode log\nQuitting.\n")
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
    assert out["tool"] == "unity3d.coder.prefab_create_from_fbx"
    assert out["asset_path"] == PREFAB_REL
    assert out["prefab_name"] == "Musuh"
    assert out["game_object"] == "Musuh"
    assert out["prefab_created"] is True
    assert out["meta_created"] is True
    assert out["prefab_verified"] is True
    assert out["unity_status"] == "ok"
    assert out["unity_launched"] is True


def test_prefab_and_meta_exist_after_success(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    prefab = workspace["root"] / PREFAB_REL
    assert prefab.is_file()
    assert prefab.with_name(prefab.name + ".meta").is_file()
    assert out["status"] == "ok", out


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
def test_missing_fbx_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        fbx_path=str(workspace["root"] / "Assets" / "Models" / "Hilang.fbx"),
    )
    assert out["status"] == "error"
    assert "tidak ditemukan" in out["reason"]
    assert cli.commands == []


def test_non_model_suffix_is_rejected(tool, workspace, tools_module, monkeypatch):
    text = _write(workspace["root"] / "Assets" / "Models" / "catatan.txt", "bukan model\n")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        fbx_path=str(text),
    )
    assert out["status"] == "error"
    assert "model 3D" in out["reason"]
    assert cli.commands == []


def test_prefab_path_outside_assets_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        prefab_path=str(workspace["root"] / "ProjectSettings" / "Musuh.prefab"),
    )
    assert out["status"] == "error"
    assert "Assets/" in out["reason"]
    assert out["unity_status"] == "DEST_NOT_IN_ASSETS"
    assert cli.commands == []


def test_prefab_in_library_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        prefab_path=str(workspace["root"] / "Library" / "Musuh.prefab"),
    )
    assert out["status"] == "error"
    assert "library/" in out["reason"].lower()
    assert cli.commands == []


def test_non_prefab_suffix_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        prefab_path=str(workspace["root"] / "Assets" / "Prefabs" / "Musuh.asset"),
    )
    assert out["status"] == "error"
    assert "bukan file .prefab" in out["reason"]
    assert cli.commands == []


def test_blank_fbx_path_raises_validation_error(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            fbx_path="",
        )
    assert cli.commands == []


def test_prefab_path_escape_is_rejected(tool, workspace, tools_module, monkeypatch):
    outside = workspace["tmp"].parent / "Outside.prefab"
    outside.write_text("x: 1\n", encoding="utf-8")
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


# ---------------------------------------------------------------------------
# verification + Unity statuses + CLI failures
# ---------------------------------------------------------------------------
def test_missing_prefab_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), write_prefab=False)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi prefab gagal" in out["reason"]


def test_missing_meta_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), write_meta=False)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi prefab gagal" in out["reason"]
    assert ".meta" in out["reason"]


def test_unity_fbx_not_found_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result={"status": "FBX_NOT_FOUND", "fbx": FBX_REL},
        write_prefab=False,
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "FBX_NOT_FOUND" in out["reason"]
    assert out["unity_status"] == "FBX_NOT_FOUND"


def test_unity_save_failed_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result={"status": "SAVE_FAILED", "prefab": PREFAB_REL},
        write_prefab=False,
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "SAVE_FAILED" in out["reason"]


def test_timeout_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace, raises=subprocess.TimeoutExpired(cmd=["Unity.exe"], timeout=TIMEOUT)
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "timeout" in out["reason"].lower()
    assert out["command"][7] == METHOD


def test_missing_result_json_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=None, log_text="some unity log\n", write_prefab=False)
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
