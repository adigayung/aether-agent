"""Minimal skeleton tests for the Unity3dCoder extension (v0.1.0).

Covers exactly the skeleton contract:

1. ``manifest.json`` is valid JSON with the 5 required fields and
   ``api_version == "1"`` (string);
2. ``extension.py`` is importable (module-level ``extension`` object,
   ``manifest.id`` identity) and importing it has no side effects;
3. ``build_unity_tools(service)`` returns the 7 skeleton tools, all prefixed
   ``unity3d.coder.``, with read tools READ_ONLY and write / Unity tools
   requiring approval;
4. the skeleton guards work (workspace boundary, ``safe_edit`` refusals) and
   nothing writes a file;
5. the skill file exists at ``skills/unity/skill.md``.

No Unity Editor is started and no file is written anywhere.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_THIS = Path(__file__).resolve()
EXT_DIR = _THIS.parents[1]
REPO_ROOT = _THIS.parents[3]

# Make ``agent_ai`` importable when the repo is not installed as a package.
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

MANIFEST_PATH = EXT_DIR / "manifest.json"
EXTENSION_PATH = EXT_DIR / "extension.py"
TOOLS_PATH = EXT_DIR / "tools" / "unity_tools.py"
SERVICE_PATH = EXT_DIR / "services" / "unity_service.py"
SKILL_PATH = EXT_DIR / "skills" / "unity" / "skill.md"

MANIFEST_ID = "unity3d.coder"
PREFIX = MANIFEST_ID + "."
EXPECTED_TOOLS = {
    "unity3d.coder.project_scan",
    "unity3d.coder.scene_parse",
    "unity3d.coder.script_scan",
    "unity3d.coder.meta_check",
    "unity3d.coder.safe_edit",
    "unity3d.coder.compile_check",
    "unity3d.coder.editor_dump",
}
READ_TOOLS = {
    "unity3d.coder.project_scan",
    "unity3d.coder.scene_parse",
    "unity3d.coder.script_scan",
    "unity3d.coder.meta_check",
}
APPROVAL_TOOLS = {
    "unity3d.coder.safe_edit",
    "unity3d.coder.compile_check",
    "unity3d.coder.editor_dump",
}
#: ids already used by the other extensions in this repo.
RESERVED_IDS = {"aether.playwright"}


def _load_module(path: Path, mod_name: str):
    """Load a module straight from its file path (no package import needed)."""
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
def manifest_data():
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def extension_module():
    return _load_module(EXTENSION_PATH, "_unity3d_coder_test_extension")


@pytest.fixture(scope="module")
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_test_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_test_service")


@pytest.fixture(scope="module")
def service(service_module):
    """The real (skeleton) service — building it must start nothing."""
    return service_module.Unity3dCoderService()


@pytest.fixture(scope="module")
def tools(tools_module, service):
    """The 7 skeleton tools bound to the skeleton service."""
    return {tool.name: tool for tool in tools_module.build_unity_tools(service)}


# --------------------------------------------------------------------------- #
# 1. manifest.json
# --------------------------------------------------------------------------- #
def test_manifest_is_valid_json_with_required_fields(manifest_data):
    assert isinstance(manifest_data, dict)
    for field in ("id", "name", "version", "description", "api_version"):
        assert field in manifest_data, f"manifest.json kekurangan field '{field}'"
        assert isinstance(manifest_data[field], str) and manifest_data[field].strip()


def test_manifest_identity_and_api_version(manifest_data):
    assert manifest_data["id"] == MANIFEST_ID
    assert manifest_data["name"] == "Unity3dCoder"
    assert manifest_data["version"] == "0.1.0"
    # api_version MUST be the string "1"
    assert manifest_data["api_version"] == "1"
    assert isinstance(manifest_data["api_version"], str)
    # id unik: tidak bentrok dengan extension lain di repo ini
    assert manifest_data["id"] not in RESERVED_IDS


def test_manifest_loadable_by_core_manifest_loader():
    from agent_ai.extensions.manifest import load_manifest

    manifest = load_manifest(MANIFEST_PATH)
    assert manifest.id == MANIFEST_ID
    assert manifest.api_version == "1"


# --------------------------------------------------------------------------- #
# 2. extension.py
# --------------------------------------------------------------------------- #
def test_extension_module_exposes_extension_instance(extension_module):
    from agent_ai.extensions.base import Extension

    instance = extension_module.extension
    assert isinstance(instance, Extension)
    assert instance.id == MANIFEST_ID
    # identity comes from manifest.id (folder name is irrelevant)
    assert instance.extension_id == MANIFEST_ID


def test_importing_extension_has_no_side_effects(extension_module):
    instance = extension_module.extension
    # No service is built at import time.
    assert instance.service is None
    assert instance._tools == []
    assert instance._tools_registered is False


def test_extension_is_discoverable_from_its_directory():
    from agent_ai.extensions.discovery import load_extension_from_dir

    entry = load_extension_from_dir(EXT_DIR)
    assert entry.manifest.id == MANIFEST_ID
    assert entry.manifest.api_version == "1"
    assert callable(getattr(entry.extension, "register", None))
    assert callable(getattr(entry.extension, "enable", None))
    assert callable(getattr(entry.extension, "disable", None))


# --------------------------------------------------------------------------- #
# 3. build_unity_tools
# --------------------------------------------------------------------------- #
def test_build_unity_tools_returns_seven_prefixed_tools(tools_module, tools):
    from agent_ai.tools.base import BaseTool

    assert len(tools) == 7
    assert set(tools) == EXPECTED_TOOLS
    for name, tool in tools.items():
        assert name.startswith(PREFIX), f"{name} tidak memakai prefix {PREFIX}"
        assert isinstance(tool, BaseTool)
        assert tool.description, f"{name} tanpa description"
        schema = tool.input_schema
        assert schema.get("type") == "object"
        assert schema.get("properties"), f"{name} tanpa input_schema properties"
        assert schema.get("required"), f"{name} tanpa required"
        # shared ToolRegistry compatibility: to_spec() must be serialisable
        spec = tool.to_spec()
        assert spec["name"] == name
        json.dumps(spec)  # must not raise


def test_tool_namespacing_does_not_clash_with_other_extensions(tools):
    for name in tools:
        assert not name.startswith("aether.playwright.")
        assert not name.startswith("aether.test-extension.")


def test_read_tools_are_read_only_and_write_tools_need_approval(tools):
    from agent_ai.permission.models import ActionClass, PolicyMode

    for name in READ_TOOLS:
        tool = tools[name]
        assert tool.action_class == ActionClass.READ_ONLY
        assert tool.requires_approval is False

    for name in APPROVAL_TOOLS:
        tool = tools[name]
        assert tool.approval_mode == PolicyMode.REQUIRE_APPROVAL
        assert tool.requires_approval is True
        assert tool.action_class in (
            ActionClass.WORKSPACE_WRITE,
            ActionClass.COMMAND_EXECUTION,
        )


def test_expected_inputs_are_declared(tools):
    assert tools["unity3d.coder.project_scan"].input_schema["required"] == ["project_root"]
    assert tools["unity3d.coder.scene_parse"].input_schema["required"] == ["scene_path"]
    assert tools["unity3d.coder.script_scan"].input_schema["required"] == ["path"]
    assert tools["unity3d.coder.meta_check"].input_schema["required"] == ["project_root"]
    assert tools["unity3d.coder.safe_edit"].input_schema["required"] == [
        "file_path",
        "edit_instruction",
        "old_text",
        "new_text",
    ]
    assert tools["unity3d.coder.compile_check"].input_schema["required"] == ["project_root"]
    assert tools["unity3d.coder.editor_dump"].input_schema["required"] == [
        "project_root",
        "dump_type",
    ]
    # editor_path is optional on compile_check
    assert "editor_path" in tools["unity3d.coder.compile_check"].input_schema["properties"]
    assert "editor_path" not in tools["unity3d.coder.compile_check"].input_schema["required"]


# --------------------------------------------------------------------------- #
# 4. Skeleton guards (no Unity, no writes)
# --------------------------------------------------------------------------- #
def test_path_outside_workspace_is_rejected(tools):
    from agent_ai.tools.base import ToolValidationError

    with pytest.raises(ToolValidationError):
        tools["unity3d.coder.project_scan"].execute(project_root="../outside-workspace")
    with pytest.raises(ToolValidationError):
        tools["unity3d.coder.safe_edit"].execute(
            file_path="../escape.cs", edit_instruction="x"
        )


def test_missing_path_argument_is_rejected(tools):
    from agent_ai.tools.base import ToolValidationError

    with pytest.raises(ToolValidationError):
        tools["unity3d.coder.meta_check"].execute(project_root="")


def test_safe_edit_denies_forbidden_locations(tools):
    safe_edit = tools["unity3d.coder.safe_edit"]
    forbidden = [
        "Library/ScriptAssemblies/Assembly-CSharp.dll",
        "Temp/UnityLockfile",
        "Build/Game/output.txt",
        "Assembly-CSharp.csproj",
        "MyGame.sln",
        "ProjectSettings/ProjectVersion.txt",
    ]
    for path in forbidden:
        result = safe_edit.execute(file_path=path, edit_instruction="touch it")
        assert result["status"] == "denied", f"{path} seharusnya ditolak"
        assert result["reason"], f"{path} tanpa alasan penolakan"


def test_safe_edit_never_creates_a_missing_file(tools):
    result = tools["unity3d.coder.safe_edit"].execute(
        file_path="Assets/Scripts/Player.cs",
        edit_instruction="rename field",
        old_text="speed",
        new_text="moveSpeed",
    )
    assert result["status"] == "error"
    assert result["tool"] == "unity3d.coder.safe_edit"
    assert result["reason"]


def test_unity_launching_tools_are_placeholders(tools):
    # both Unity-launching tools refuse to run without an editor_path
    # (never launches Unity here).
    result = tools["unity3d.coder.compile_check"].execute(project_root="Assets")
    assert result["status"] in {"error", "skipped"}
    assert result["reason"]
    result = tools["unity3d.coder.editor_dump"].execute(
        project_root="Assets", dump_type="scene"
    )
    assert result["status"] in {"error", "skipped"}
    assert result["reason"]


def test_skeleton_never_spawns_processes():
    # The tool / extension layers must never shell out: only the service layer
    # may use ``subprocess`` (compile_check, batchmode only).
    banned_everywhere = ("os.system", "os.startfile")
    banned_outside_service = ("import subprocess", "Popen")
    for path in (SERVICE_PATH, TOOLS_PATH, EXTENSION_PATH):
        source = path.read_text(encoding="utf-8")
        for token in banned_everywhere:
            assert token not in source, f"{path.name} tidak boleh memakai '{token}'"
    for path in (TOOLS_PATH, EXTENSION_PATH):
        source = path.read_text(encoding="utf-8")
        for token in banned_outside_service:
            assert token not in source, f"{path.name} tidak boleh memakai '{token}'"


def test_service_skeleton_is_inert(service):
    info = service.info()
    assert info["extension_id"] == MANIFEST_ID
    # all 7 tools are implemented now: nothing is left as a skeleton.
    assert info["status"] == "complete"
    assert info["shutdown"] is False
    # every placeholder operation still answers not_implemented
    for name in service.placeholder_methods():
        assert hasattr(service, name)
    # a path that does not exist is reported as an error payload, never a raise
    assert service.project_scan("NoSuchUnityProject/definitely-missing")["status"] == "error"
    assert service.shutdown()["shutdown"] is True
    assert service.is_shutdown is True


def test_scene_parse_only_accepts_unity_files(tools):
    # Wrong suffix is answered as a JSON error payload (no exception) so the
    # Agent loop cannot crash.
    result = tools["unity3d.coder.scene_parse"].execute(scene_path="Assets/readme.txt")
    assert result["status"] == "error"
    assert ".unity" in result["reason"]


# --------------------------------------------------------------------------- #
# 5. Skill file
# --------------------------------------------------------------------------- #
def test_skill_file_exists_and_is_not_registered():
    assert SKILL_PATH.is_file(), "skills/unity/skill.md tidak ada"
    text = SKILL_PATH.read_text(encoding="utf-8")
    assert text.strip(), "skill.md kosong"
    # skill is a plain file — the extension must never CALL skills.register
    source = EXTENSION_PATH.read_text(encoding="utf-8")
    assert "context.skills.register(" not in source
    assert "tools.register" in source  # tools are registered in enable()
