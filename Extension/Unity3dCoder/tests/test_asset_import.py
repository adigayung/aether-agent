"""Mocked-CLI tests for the 17th Unity3dCoder tool ``unity3d.coder.asset_import``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_ImportAsset.cs`` script, writes the Unity
``-logFile`` plus the JSON result file (``<logFile>.result.json``) and copies
the source file into ``Assets/`` the way ``File.Copy`` + ``AssetDatabase``
would (creating the ``.meta`` as well).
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

SCRIPT_NAME = "AetherTools_ImportAsset.cs"
METHOD = "AetherTools_ImportAsset.ImportAsset"
TIMEOUT = 120
LOG_NAME = "unity_asset_import.log"

DEST_REL = "Assets/Models/Musuh.fbx"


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
    return _load_module(TOOLS_PATH, "_unity3d_coder_asset_import_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_asset_import_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    (root / "Assets").mkdir(parents=True, exist_ok=True)
    _write(root / "ProjectSettings" / "ProjectVersion.txt", "m_EditorVersion: 2021.3.0f1\n")
    source = tmp_path / "FBX" / "Musuh.fbx"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"fake fbx payload")
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "source": source, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.AssetImportTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + simulates the copy."""

    def __init__(
        self,
        workspace,
        *,
        result=None,
        copy=True,
        write_meta=True,
        log_text="",
        raises=None,
        returncode=0,
    ) -> None:
        self.root = Path(workspace["root"])
        self.source = Path(workspace["source"])
        self.dest = self.root / DEST_REL
        self.result = result
        self.copy = copy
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
        if existed:
            _write(
                script.with_name(script.name + ".meta"),
                "fileFormatVersion: 2\nguid: " + "b" * 32 + "\n",
            )
        log_path = Path(self._value_after(command, "-logFile"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(self.log_text, encoding="utf-8")
        if self.raises is not None:
            raise self.raises
        if self.copy:
            self.dest.parent.mkdir(parents=True, exist_ok=True)
            self.dest.write_bytes(self.source.read_bytes())
            if self.write_meta:
                _write(
                    self.dest.with_name(self.dest.name + ".meta"),
                    "fileFormatVersion: 2\nguid: " + "c" * 32 + "\n",
                )
        if self.result is not None:
            result_path = log_path.with_name(log_path.name + ".result.json")
            result_path.write_text(json.dumps(self.result), encoding="utf-8")
        return subprocess.CompletedProcess(command, self.returncode, "", "")


def _ok_result():
    return {
        "status": "ok",
        "source": "D:/FBX/Musuh.fbx",
        "dest": DEST_REL,
        "file_exists": True,
        "meta_exists": True,
    }


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "source_path": str(workspace["source"]),
        "dest_path": str(workspace["root"] / DEST_REL),
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.asset_import"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in ("source_path", "dest_path", "editor_path"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"source_path", "dest_path"}


# ---------------------------------------------------------------------------
# generated C# script (copy + AssetDatabase.ImportAsset + Refresh)
# ---------------------------------------------------------------------------
def test_generated_script_uses_import_asset(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_ImportAsset" in script
    assert "public static void ImportAsset()" in script
    assert 'private const string SourcePath = @"' + workspace["source"].as_posix() + '";' in script
    assert 'private const string DestPath = @"' + DEST_REL + '";' in script
    assert "File.Copy(SourcePath, DestPath, true)" in script
    assert "AssetDatabase.ImportAsset(normalized, ImportAssetOptions.ForceUpdate)" in script
    assert "AssetDatabase.Refresh()" in script
    assert 'Field("status", "SOURCE_NOT_FOUND")' in script
    assert 'Field("status", "DEST_NOT_IN_ASSETS")' in script
    assert out["status"] == "ok", out


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        log_text="Unity batchmode log\nAssetDatabase.ImportAsset\nExiting batchmode.\n",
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
    assert out["tool"] == "unity3d.coder.asset_import"
    assert out["asset_path"] == DEST_REL
    assert out["meta_created"] is True
    assert out["imported"] is True
    assert out["import_verified"] is True
    assert out["unity_status"] == "ok"
    assert out["command"] == command
    assert out["unity_launched"] is True
    assert out["log_tail"]


def test_dest_file_and_meta_are_created_on_disk(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    dest = workspace["root"] / DEST_REL
    assert dest.is_file()
    assert dest.with_name(dest.name + ".meta").is_file()
    assert dest.read_bytes() == workspace["source"].read_bytes()
    assert out["status"] == "ok", out


def test_png_and_wav_sources_are_imported_too(tool, workspace, tools_module, monkeypatch):
    for suffix, dest_rel in ((".png", "Assets/Tex/Kayu.png"), (".wav", "Assets/Sfx/Musik.wav")):
        source = workspace["tmp"] / "In" / ("Sumber" + suffix)
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(b"payload" + suffix.encode())
        cli = FakeCli(workspace, result=_ok_result())
        cli.dest = workspace["root"] / dest_rel
        cli.source = source
        out = _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            source_path=str(source),
            dest_path=str(workspace["root"] / dest_rel),
        )
        assert out["status"] == "ok", out
        assert out["asset_path"] == dest_rel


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
# pre-flight checks (source)
# ---------------------------------------------------------------------------
def test_missing_source_file_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        source_path=str(workspace["tmp"] / "FBX" / "Hilang.fbx"),
    )
    assert out["status"] == "error"
    assert "tidak ditemukan" in out["reason"]
    assert out["unity_status"] == "SOURCE_NOT_FOUND"
    assert cli.commands == []


def test_relative_source_path_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        source_path="FBX/Musuh.fbx",
    )
    assert out["status"] == "error"
    assert "path absolut" in out["reason"]
    assert cli.commands == []


def test_source_without_suffix_is_rejected(tool, workspace, tools_module, monkeypatch):
    plain = workspace["tmp"] / "FBX" / "Musuh"
    plain.write_bytes(b"no suffix")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        source_path=str(plain),
    )
    assert out["status"] == "error"
    assert "ekstensi" in out["reason"]
    assert cli.commands == []


def test_blank_source_path_raises_validation_error(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            source_path="   ",
        )
    assert cli.commands == []


# ---------------------------------------------------------------------------
# pre-flight checks (dest)
# ---------------------------------------------------------------------------
def test_dest_outside_assets_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        dest_path=str(workspace["root"] / "ProjectSettings" / "Musuh.fbx"),
    )
    assert out["status"] == "error"
    assert "Assets/" in out["reason"]
    assert out["unity_status"] == "DEST_NOT_IN_ASSETS"
    assert cli.commands == []


def test_dest_inside_library_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        dest_path=str(workspace["root"] / "Library" / "Musuh.fbx"),
    )
    assert out["status"] == "error"
    assert "library/" in out["reason"].lower()
    assert cli.commands == []


def test_dest_without_suffix_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        dest_path=str(workspace["root"] / "Assets" / "Models" / "Musuh"),
    )
    assert out["status"] == "error"
    assert "ekstensi" in out["reason"]
    assert cli.commands == []


def test_dest_path_escape_is_rejected(tool, workspace, tools_module, monkeypatch):
    outside = workspace["tmp"].parent / "Outside.fbx"
    outside.write_bytes(b"outside")
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            dest_path=str(outside),
        )
    assert cli.commands == []


# ---------------------------------------------------------------------------
# verification + Unity statuses + CLI failures
# ---------------------------------------------------------------------------
def test_missing_meta_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), write_meta=False)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi import gagal" in out["reason"]
    assert ".meta" in out["reason"]


def test_missing_dest_file_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), copy=False)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi import gagal" in out["reason"]


def test_unity_error_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "ERROR", "reason": "disk penuh"})
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "ERROR" in out["reason"]
    assert "disk penuh" in out["reason"]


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


def test_open_unity_editor_hint(tool, workspace, tools_module, monkeypatch):
    """The CLI fails with HandleProjectAlreadyOpen when the Editor is still open."""
    cli = FakeCli(
        workspace,
        result=None,
        log_text=(
            "Aborting batchmode due to failure:\n"
            "It looks like another Unity instance is running with this project open.\n"
        ),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "masih terbuka" in out["reason"]


def test_license_problem_hint(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=None,
        log_text="[Licensing::Module] No valid Unity Editor license found.\n",
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "lisensi" in out["reason"]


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
