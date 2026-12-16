"""Behaviour tests for ``unity3d.coder.safe_edit`` (guarded literal edit).

A fake Unity project is created inside ``tmp_path`` and that folder is used as
the AETHER workspace root (``unity_tools._DEFAULT_ROOT`` monkeypatched), so the
real ``_resolve_within_root`` boundary helper still runs and nothing outside the
temporary folder is ever touched. No Unity Editor is started.

Covered: a successful single-occurrence replace, the refusal list (Library/,
*.csproj, missing old_text, duplicated old_text, dangerous patterns,
non-.cs, outside Assets/) and "no file is ever created or deleted".
"""

from __future__ import annotations

import importlib.util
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

SCRIPT_TEXT = """using UnityEngine;

public class PlayerController : MonoBehaviour
{
    private float speed = 5f;
    private float jump = 3f;

    void Update()
    {
        transform.Translate(Vector3.forward * speed * Time.deltaTime);
    }
}
"""


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    try:
        spec.loader.exec_module(module)  # type: ignore[attr-defined]
    except Exception:
        sys.modules.pop(mod_name, None)
        raise
    return module


@pytest.fixture(scope="module")
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_safe_edit_tools")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_safe_edit_service")


@pytest.fixture(scope="module")
def tools(tools_module, service):
    return {tool.name: tool for tool in tools_module.build_unity_tools(service)}


@pytest.fixture
def safe_edit(tools):
    return tools["unity3d.coder.safe_edit"]


@pytest.fixture
def workspace(tmp_path, tools_module, monkeypatch):
    """A fake Unity project inside ``tmp_path`` used as the workspace root."""
    # Root validasi di-INJECT (bukan lagi install dir lewat _DEFAULT_ROOT):
    # pemanggil (registry) menyuntikkan workspace root aktif ke tool Unity.
    monkeypatch.setattr(tools_module, "_INJECTED_ROOT", tmp_path)
    project = tmp_path / "FakeUnity"
    script = project / "Assets" / "Scripts" / "PlayerController.cs"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(SCRIPT_TEXT, encoding="utf-8")

    # Decoys that must never be edited.
    (project / "Library" / "ScriptAssemblies").mkdir(parents=True, exist_ok=True)
    (project / "Library" / "ScriptAssemblies" / "Junk.cs").write_text(
        SCRIPT_TEXT, encoding="utf-8"
    )
    (project / "Assets" / "Obj").mkdir(parents=True, exist_ok=True)
    (project / "Assets" / "Obj" / "Generated.cs").write_text(
        SCRIPT_TEXT, encoding="utf-8"
    )
    (project / "Assembly-CSharp.csproj").write_text(
        "<Project></Project>\n", encoding="utf-8"
    )
    (project / "MyGame.sln").write_text("Microsoft Visual Studio\n", encoding="utf-8")
    (project / "Assets" / "notes.txt").write_text("hello\n", encoding="utf-8")
    return project


def _snapshot(root: Path):
    return sorted(
        str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()
    )


# --------------------------------------------------------------------------- #
# success path
# --------------------------------------------------------------------------- #
def test_safe_edit_replaces_single_occurrence(safe_edit, workspace):
    script = workspace / "Assets" / "Scripts" / "PlayerController.cs"
    result = safe_edit.execute(
        file_path=str(script),
        edit_instruction="rename speed to moveSpeed",
        old_text="private float speed = 5f;",
        new_text="private float moveSpeed = 7f;",
    )

    assert result["status"] == "ok"
    assert result["path"] == "Assets/Scripts/PlayerController.cs"
    assert result["replaced"] == 1
    assert result["preview"]
    assert "moveSpeed = 7f" in result["preview"]

    content = script.read_text(encoding="utf-8")
    assert "private float moveSpeed = 7f;" in content
    assert "private float speed = 5f;" not in content
    # the rest of the file is untouched
    assert "transform.Translate(Vector3.forward * speed * Time.deltaTime);" in content


# --------------------------------------------------------------------------- #
# refusals — forbidden locations
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "relative",
    [
        "Library/ScriptAssemblies/Junk.cs",
        "Assets/Obj/Generated.cs",
        "Assembly-CSharp.csproj",
        "MyGame.sln",
        "Assets/notes.txt",
    ],
)
def test_safe_edit_denies_forbidden_targets(safe_edit, workspace, relative):
    target = workspace / Path(*relative.split("/"))
    before = target.read_bytes()
    result = safe_edit.execute(
        file_path=str(target),
        edit_instruction="touch it",
        old_text="using UnityEngine;",
        new_text="using UnityEngine; // edited",
    )
    assert result["status"] == "denied", f"{relative} seharusnya ditolak"
    assert result["reason"]
    assert target.read_bytes() == before


def test_safe_edit_denies_file_outside_assets(safe_edit, workspace):
    outside = workspace / "README.txt"
    outside.write_text("hello\n", encoding="utf-8")
    result = safe_edit.execute(
        file_path=str(outside),
        edit_instruction="touch it",
        old_text="hello",
        new_text="bye",
    )
    assert result["status"] == "denied"
    assert result["reason"]
    assert outside.read_text(encoding="utf-8") == "hello\n"


# --------------------------------------------------------------------------- #
# refusals — old_text / new_text rules
# --------------------------------------------------------------------------- #
def test_safe_edit_errors_when_old_text_is_missing(safe_edit, workspace):
    script = workspace / "Assets" / "Scripts" / "PlayerController.cs"
    result = safe_edit.execute(
        file_path=str(script),
        edit_instruction="rename nothing",
        old_text="private bool isDead = false;",
        new_text="private bool isDead = true;",
    )
    assert result["status"] == "error"
    assert result["reason"]
    assert script.read_text(encoding="utf-8") == SCRIPT_TEXT


def test_safe_edit_errors_when_old_text_is_not_unique(safe_edit, workspace):
    script = workspace / "Assets" / "Scripts" / "PlayerController.cs"
    result = safe_edit.execute(
        file_path=str(script),
        edit_instruction="rename float",
        old_text="private float ",
        new_text="private int ",
    )
    assert result["status"] == "error"
    assert "tidak unik" in result["reason"]
    assert script.read_text(encoding="utf-8") == SCRIPT_TEXT


@pytest.mark.parametrize(
    "pattern",
    [
        "using System.IO",
        "File.",
        "Directory.",
        "Process.",
        "Application.Quit",
        "EditorApplication",
    ],
)
def test_safe_edit_errors_on_dangerous_patterns(safe_edit, workspace, pattern):
    script = workspace / "Assets" / "Scripts" / "PlayerController.cs"
    # pattern in new_text
    result = safe_edit.execute(
        file_path=str(script),
        edit_instruction="inject dangerous api",
        old_text="void Update()",
        new_text=f"void Update() {{ {pattern}Start(); }}",
    )
    assert result["status"] == "error"
    assert pattern in result["reason"]
    assert script.read_text(encoding="utf-8") == SCRIPT_TEXT

    # pattern in old_text
    result = safe_edit.execute(
        file_path=str(script),
        edit_instruction="remove dangerous api",
        old_text=f"{pattern}Start();",
        new_text="Start();",
    )
    assert result["status"] == "error"
    assert pattern in result["reason"]
    assert script.read_text(encoding="utf-8") == SCRIPT_TEXT


# --------------------------------------------------------------------------- #
# never creates / never deletes
# --------------------------------------------------------------------------- #
def test_safe_edit_never_creates_a_file(safe_edit, workspace):
    missing = workspace / "Assets" / "Scripts" / "NewScript.cs"
    before = _snapshot(workspace)
    result = safe_edit.execute(
        file_path=str(missing),
        edit_instruction="create something",
        old_text="a",
        new_text="b",
    )
    assert result["status"] == "error"
    assert result["reason"]
    assert not missing.exists()
    assert _snapshot(workspace) == before


def test_safe_edit_never_deletes_a_file(safe_edit, workspace):
    script = workspace / "Assets" / "Scripts" / "PlayerController.cs"
    before = _snapshot(workspace)
    result = safe_edit.execute(
        file_path=str(script),
        edit_instruction="blank the field default",
        old_text="private float jump = 3f;",
        new_text="private float jump = 4f;",
    )
    assert result["status"] == "ok"
    assert script.is_file()
    assert _snapshot(workspace) == before
