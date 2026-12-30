"""Mocked-CLI tests for the batch-2 Unity3dCoder tool ``unity3d.coder.script_create``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_CreateScript.cs`` script, writes the Unity
``-logFile`` and the JSON result file (``<logFile>.result.json``), and (on
success) creates the new ``.cs`` + its ``.meta`` so the on-disk verification
can run.

Covered: tool contract, class name follows file name, generated MonoBehaviour
body is valid, Unity refresh/import (AssetDatabase.Refresh), CLI command shape,
temp script + .meta cleanup (also when the CLI raises), an existing script is
NEVER overwritten, ALREADY_EXISTS from Unity, missing result JSON, timeout,
license hint, ``Library/`` + non-.cs + outside-Assets guards, path escape,
missing editor, invalid class name, and the on-disk verification.
Also regression tests for the Batch-2 smoke bug: the generated script must use
REAL newlines (no literal ``\n``) and a Unity log with compiler errors must make
the tool answer error instead of ok.
"""

from __future__ import annotations

import importlib.util
import json
import re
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

SCRIPT_NAME = "AetherTools_CreateScript.cs"
METHOD = "AetherTools_CreateScript.CreateScript"
TIMEOUT = 120
LOG_NAME = "unity_create_script.log"

#: The body the C# template writes for ``Assets/Scripts/GameManager.cs``.
GENERATED_BODY = (
    "using UnityEngine;\n"
    "\n"
    "public class GameManager : MonoBehaviour\n"
    "{\n"
    '    // TODO: isi logic di sini.\n'
    "    private void Start()\n"
    "    {\n"
    "    }\n"
    "\n"
    "    private void Update()\n"
    "    {\n"
    "    }\n"
    "}\n"
)


_CSHARP_LITERAL_RE = re.compile(r'"((?:[^"\\]|\\.)*)"|\bClassName\b')
_BODY_APPEND_RE = re.compile(r"body\.Append\((.*?)\);\n")


def _decode_csharp_literal(text: str) -> str:
    """Nilai runtime dari satu string literal C# (``\\n`` -> newline, dst.)."""
    return (
        text.replace("\\\\", "\x00")
        .replace('\\"', '"')
        .replace("\\n", "\n")
        .replace("\\r", "\r")
        .replace("\\t", "\t")
        .replace("\x00", "\\")
    )


def _rendered_script_body(script_text: str, class_name: str) -> str:
    """Simulasikan isi script yang ditulis C# (``body.Append(...)``) ke disk."""
    chunks = []
    for match in _BODY_APPEND_RE.finditer(script_text):
        expression = match.group(1)
        parts = []
        for token in _CSHARP_LITERAL_RE.finditer(expression):
            if token.group(0) == "ClassName":
                parts.append(class_name)
            else:
                parts.append(_decode_csharp_literal(token.group(1)))
        chunks.append("".join(parts))
    return "".join(chunks)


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
    return _load_module(TOOLS_PATH, "_unity3d_coder_script_create_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_script_create_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    (root / "Assets" / "Scripts").mkdir(parents=True)
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {
        "root": root,
        "new_script": root / "Assets" / "Scripts" / "GameManager.cs",
        "editor": editor,
        "tmp": tmp_path,
    }


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.ScriptCreateTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + inspects, never runs Unity."""

    def __init__(
        self,
        workspace,
        *,
        result=None,
        create_file=True,
        file_text=GENERATED_BODY,
        write_meta=True,
        log_text="",
        raises=None,
        returncode=0,
    ) -> None:
        self.root = Path(workspace["root"])
        self.new_script = Path(workspace["new_script"])
        self.result = result
        self.create_file = create_file
        self.file_text = file_text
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
                "fileFormatVersion: 2\nguid: " + "e" * 32 + "\n",
            )
        log_path = Path(self._value_after(command, "-logFile"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(self.log_text, encoding="utf-8")
        if self.raises is not None:
            raise self.raises
        if self.result is not None:
            result_path = log_path.with_name(log_path.name + ".result.json")
            result_path.write_text(json.dumps(self.result), encoding="utf-8")
        if self.create_file:
            self.new_script.parent.mkdir(parents=True, exist_ok=True)
            self.new_script.write_text(self.file_text, encoding="utf-8")
            if self.write_meta:
                _write(
                    self.new_script.with_name(self.new_script.name + ".meta"),
                    "fileFormatVersion: 2\nguid: " + "f" * 32 + "\n",
                )
        return subprocess.CompletedProcess(command, self.returncode, "", "")


def _ok_result(script="Assets/Scripts/GameManager.cs"):
    return {
        "status": "ok",
        "script": script,
        "class_name": "GameManager",
        "file_exists": True,
        "meta_exists": True,
    }


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "script_path": str(workspace["new_script"]),
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.script_create"
    assert tool.requires_approval is True
    schema = tool.input_schema
    assert "script_path" in schema["properties"]
    assert "editor_path" in schema["properties"]
    assert set(schema["required"]) == {"script_path"}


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
    assert "public static class AetherTools_CreateScript" in script_text
    assert "public static void CreateScript()" in script_text
    assert "File.WriteAllText(ScriptPath" in script_text
    assert 'Field("status", "ALREADY_EXISTS")' in script_text
    # Unity must refresh so the new script is known/compiled
    assert "AssetDatabase.ImportAsset(normalized, ImportAssetOptions.ForceUpdate)" in script_text
    assert "AssetDatabase.Refresh()" in script_text
    # the class name follows the file name
    assert 'private const string ScriptPath = @"Assets/Scripts/GameManager.cs";' in script_text
    assert 'private const string ClassName = @"GameManager";' in script_text
    assert 'public class " + ClassName + " : MonoBehaviour' in script_text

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
    assert out["tool"] == "unity3d.coder.script_create"
    assert out["script_path"] == "Assets/Scripts/GameManager.cs"
    assert out["class_name"] == "GameManager"
    assert out["created"] is True
    assert out["meta_created"] is True
    assert out["unity_refreshed"] is True
    assert out["unity_status"] == "ok"
    assert out["verified"] is True
    assert out["unity_launched"] is True
    assert out["log_tail"]


def test_temp_script_removed_when_cli_raises(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, raises=OSError("unity exploded"), create_file=False)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "gagal dijalankan" in out["reason"]
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not editor_dir.exists()


# ---------------------------------------------------------------------------
# regression: Batch-2 smoke bug (literal \n + compile error reported as ok)
# ---------------------------------------------------------------------------
def test_generated_script_body_uses_real_newlines(tool, workspace, tools_module, monkeypatch):
    """C# template harus menulis newline ASLI, bukan escape '\\n' literal (CS1056)."""
    cli = FakeCli(workspace, result=_ok_result())
    _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)

    script_text = cli.script_texts[0]
    rendered = _rendered_script_body(script_text, "GameManager")

    # isi yang benar-benar ditulis ke disk = GENERATED_BODY
    assert rendered == GENERATED_BODY
    # newline asli ada, escape '\n' literal tidak ada
    assert "\n" in rendered
    assert "\\n" not in rendered
    assert rendered.count("\n") == GENERATED_BODY.count("\n")
    # baris pertama utuh, bukan satu baris raksasa
    assert rendered.splitlines()[0] == "using UnityEngine;"
    assert rendered.splitlines()[2] == "public class GameManager : MonoBehaviour"


def test_verification_fails_on_literal_backslash_n(tool, workspace, tools_module, monkeypatch):
    """Script hasil generate yang berisi '\\n' literal harus gagal verifikasi."""
    one_line = (
        "using UnityEngine;\\n\\npublic class GameManager : MonoBehaviour\\n{\\n"
        "    private void Start()\\n    {\\n    }\\n}\\n"
    )
    cli = FakeCli(workspace, result=_ok_result(), file_text=one_line)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi script baru gagal" in out["reason"]
    assert "\\n" in out["reason"]


def test_compile_error_in_unity_log_is_error_not_ok(tool, workspace, tools_module, monkeypatch):
    """Compiler error di log Unity => hasil tool error (bukan ok) dan pesannya menyebut errornya."""
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        log_text=(
            "Unity Editor version is 6000.0.23f1\n"
            "Assets/Scripts/GameManager.cs(2,7): error CS1056: Unexpected character '\\'\n"
            "Asset import worker finished.\n"
            "Exiting batchmode.\n"
        ),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "CS1056" in out["reason"]
    assert "compile" in out["reason"].lower()
    assert out["compile_errors"]
    assert any("CS1056" in item for item in out["compile_errors"])
    # status Unity sendiri tetap ok, tapi tool TIDAK boleh melaporkan ok
    assert out["unity_status"] == "ok"


def test_compile_error_is_found_even_when_far_from_log_tail(
    tool, workspace, tools_module, monkeypatch
):
    """Error compile di awal log tetap terdeteksi walau ada banyak baris sesudahnya."""
    log_text = (
        "Assets/Scripts/GameManager.cs(2,7): error CS1056: Unexpected character '\\'\n"
        + "\n".join(f"importing asset {i}" for i in range(60))
        + "\nExiting batchmode.\n"
    )
    cli = FakeCli(workspace, result=_ok_result(), log_text=log_text)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "CS1056" in out["reason"]


# ---------------------------------------------------------------------------
# never overwrite an existing script
# ---------------------------------------------------------------------------
def test_existing_script_is_never_overwritten(tool, workspace, tools_module, monkeypatch):
    existing = "// original script\npublic class GameManager : MonoBehaviour {}\n"
    scene = _write(workspace["new_script"], existing)
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "ALREADY_EXISTS"
    assert "ALREADY_EXISTS" in out["reason"]
    assert "tidak ditimpa" in out["reason"]
    assert cli.commands == []  # Unity not launched
    assert scene.read_text(encoding="utf-8") == existing  # untouched
    assert not (workspace["root"] / "Assets" / "Editor").exists()


def test_leftover_meta_without_script_is_rejected(tool, workspace, tools_module, monkeypatch):
    _write(
        workspace["new_script"].with_name(workspace["new_script"].name + ".meta"),
        "fileFormatVersion: 2\nguid: " + "1" * 32 + "\n",
    )
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "meta" in out["reason"].lower()
    assert cli.commands == []


def test_already_exists_status_from_unity(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result={"status": "ALREADY_EXISTS", "script": "Assets/Scripts/GameManager.cs"},
        create_file=False,
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "ALREADY_EXISTS"
    assert "ALREADY_EXISTS" in out["reason"]


def test_not_in_assets_status_from_unity(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result={"status": "NOT_IN_ASSETS", "script": "Scripts/GameManager.cs"},
        create_file=False,
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "NOT_IN_ASSETS"


def test_unity_error_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace, result={"status": "ERROR", "reason": "boom"}, create_file=False
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "boom" in out["reason"]


def test_unknown_status_from_unity(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "WHATEVER"}, create_file=False)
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
        create_file=False,
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "timeout" in out["reason"].lower()
    assert out["command"][7] == METHOD


def test_missing_result_json_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=None, log_text="some unity log\n", create_file=False)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "tidak menulis file hasil JSON" in out["reason"]
    assert out["log_tail"] == ["some unity log"]


def test_license_problem_hint(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=None,
        log_text="[Licensing::Module] No valid Unity Editor license found.\n",
        create_file=False,
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "lisensi" in out["reason"]


# ---------------------------------------------------------------------------
# on-disk verification
# ---------------------------------------------------------------------------
def test_verification_fails_when_file_missing(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), create_file=False)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi script baru gagal" in out["reason"]
    assert "tidak ada" in out["reason"]


def test_verification_fails_when_meta_missing(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), write_meta=False)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi script baru gagal" in out["reason"]
    assert ".meta" in out["reason"]


def test_verification_fails_when_class_name_does_not_match_file(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        file_text="using UnityEngine;\npublic class WrongName : MonoBehaviour {}\n",
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi script baru gagal" in out["reason"]
    assert "class GameManager" in out["reason"]


# ---------------------------------------------------------------------------
# path guards
# ---------------------------------------------------------------------------
def test_library_guard_rejects_cache_dir(tool, workspace, tools_module, monkeypatch):
    cached = workspace["root"] / "Library" / "ScriptAssemblies" / "Foo.cs"
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        script_path=str(cached),
    )
    assert out["status"] == "error"
    assert "library/" in out["reason"].lower()
    assert cli.commands == []


def test_non_cs_script_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        script_path=str(workspace["root"] / "Assets" / "Scripts" / "notes.txt"),
    )
    assert out["status"] == "error"
    assert "bukan file .cs" in out["reason"]
    assert cli.commands == []


def test_script_outside_assets_rejected(tool, workspace, tools_module, monkeypatch):
    outside_assets = workspace["root"] / "GameManager.cs"
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        script_path=str(outside_assets),
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "NOT_IN_ASSETS"
    assert "Assets/" in out["reason"]
    assert cli.commands == []


def test_invalid_class_name_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        script_path=str(workspace["root"] / "Assets" / "Scripts" / "my script.cs"),
    )
    assert out["status"] == "error"
    assert "nama class" in out["reason"].lower()
    assert cli.commands == []


def test_path_escape_rejected(tool, workspace, tools_module, monkeypatch):
    outside = _write(workspace["tmp"].parent / "Outside.cs", "// evil\n")
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            script_path=str(outside),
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


def test_blank_script_path_raises_validation_error(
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
            script_path="   ",
        )
    assert cli.commands == []
