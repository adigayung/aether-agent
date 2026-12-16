"""Unity3dCoder tool layer (v0.2.0).

Same shape as ``Extension/playwright/tools/playwright_tools.py``:

* every tool has a **namespaced** name (``unity3d.coder.<action>``) so it is a
  valid AETHER capability and can live in the shared ToolRegistry next to the
  Playwright / built-in tools without clashing;
* every tool exposes a JSON-schema-like ``input_schema``;
* every tool delegates to :class:`Unity3dCoderService` and returns plain dicts.

Implemented READ-ONLY tools (v0.2.0): ``project_scan``, ``scene_parse``,
``script_scan``, ``meta_check`` — they really scan the Unity project (nothing
is written, Unity is never launched). Still skeleton (answer
``{"status": "not_implemented", ...}``): ``safe_edit``, ``compile_check``,
``editor_dump``.

Hard guarantees:

* nothing here launches the Unity Editor, writes a file or creates a C# editor
  script;
* every incoming path goes through the EXISTING AETHER workspace boundary
  helper (``agent_ai.tools.filesystem._resolve_within_root``), so path
  traversal and symlink escape are rejected with ``ToolValidationError``;
* every other failure (wrong suffix, missing file, unparseable content) is
  returned as ``{"status": "error", "reason": ...}`` — never raised, so the
  Agent loop cannot crash;
* ``action_class`` / ``approval_mode`` are declared declaratively: read tools
  are ``ActionClass.READ_ONLY``, write / Unity-launching tools ask for approval
  (``PolicyMode.REQUIRE_APPROVAL``).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List

from agent_ai.permission.models import ActionClass, PolicyMode
from agent_ai.tools.base import BaseTool, ToolValidationError

try:  # workspace boundary helper yang sudah ada di AETHER core
    from agent_ai.tools.filesystem import _DEFAULT_ROOT, _resolve_within_root
except Exception:  # pragma: no cover - boundary helper tidak tersedia
    _DEFAULT_ROOT = None  # type: ignore[assignment]

    def _resolve_within_root(path: str, root: Path) -> Path:  # type: ignore[misc]
        raise ToolValidationError(
            "AETHER workspace boundary helper tidak tersedia; path ditolak."
        )

if TYPE_CHECKING:  # pragma: no cover - typing only, avoids runtime import
    from ..services.unity_service import Unity3dCoderService

#: Extension namespace every tool id must start with.
NAMESPACE = "unity3d.coder."

#: Directory names a Unity project must never be edited in (cache / temp / output).
_FORBIDDEN_DIR_PARTS = frozenset({"library", "temp", "build", "obj"})
#: Generated solution/project files — never edited by the extension.
_FORBIDDEN_SUFFIXES = (".csproj", ".sln")
#: Editor version stamp — only touched when the USER explicitly asks for it.
_FORBIDDEN_REL_PATHS = frozenset({"projectsettings/projectversion.txt"})


# ---------------------------------------------------------------------------
# Workspace boundary (reuses the existing AETHER helper)
# ---------------------------------------------------------------------------
def _workspace_root() -> Path:
    """The workspace root the built-in AETHER tools are bounded to."""
    return Path(_DEFAULT_ROOT) if _DEFAULT_ROOT is not None else Path.cwd()


def _require_path_argument(value: Any, *, tool: str, argument: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ToolValidationError(
            f"Tool '{tool}' membutuhkan argumen '{argument}' berupa path yang tidak kosong."
        )
    return value.strip()


def _resolve_in_workspace(value: Any, *, tool: str, argument: str) -> Path:
    """Resolve ``value`` inside the workspace boundary.

    Delegates to the existing AETHER helper, which rejects path traversal and
    symlink/junction escapes (``Path.resolve()`` follows links before the
    containment check).
    """
    raw = _require_path_argument(value, tool=tool, argument=argument)
    return _resolve_within_root(raw, _workspace_root())


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------
class _UnityTool(BaseTool):
    """Common base for Unity tools: holds the shared service instance."""

    #: Namespaced tool id; subclasses override.
    name: str = NAMESPACE + "tool"
    description: str = ""
    input_schema: Dict[str, Any] = {"type": "object", "properties": {}}

    #: Declarative impact class (read vs write/run) — same enum used by the
    #: AETHER permission layer.
    action_class: ActionClass = ActionClass.READ_ONLY
    #: Declarative approval requirement (write / Unity-launching tools ask).
    approval_mode: PolicyMode = PolicyMode.ALLOW

    def __init__(self, service: "Unity3dCoderService") -> None:
        self._service = service

    @property
    def service(self) -> "Unity3dCoderService":
        return self._service

    @property
    def requires_approval(self) -> bool:
        return self.approval_mode == PolicyMode.REQUIRE_APPROVAL


# ---------------------------------------------------------------------------
# 1. project_scan
# ---------------------------------------------------------------------------
class ProjectScanTool(_UnityTool):
    name = NAMESPACE + "project_scan"
    description = (
        "Read-only scan of a Unity project: unity_version (ProjectSettings/ProjectVersion.txt), "
        "folder layout (Assets/, Packages/, ProjectSettings/), Packages/manifest.json "
        "dependencies and every *.asmdef under Assets/ (relative path + assembly name). "
        "Library/, Temp/ and Build/ are never read. Writes nothing."
    )
    action_class = ActionClass.READ_ONLY
    input_schema = {
        "type": "object",
        "properties": {
            "project_root": {
                "type": "string",
                "description": "Path to the Unity project root (folder containing Assets/ and ProjectSettings/).",
            },
        },
        "required": ["project_root"],
    }

    def execute(self, **arguments: Any) -> Any:
        root = _resolve_in_workspace(
            arguments.get("project_root"), tool=self.name, argument="project_root"
        )
        return self._service.project_scan(str(root))


# ---------------------------------------------------------------------------
# 2. scene_parse
# ---------------------------------------------------------------------------
class SceneParseTool(_UnityTool):
    name = NAMESPACE + "scene_parse"
    description = (
        "Read-only parse of a Unity scene (.unity, YAML multi-document): GameObjects, their "
        "components (Transform / RectTransform / MonoBehaviour), MonoBehaviour script GUIDs, "
        "missing scripts (empty m_Script guid) and broken prefab references. GUIDs are only "
        "reported, never resolved. Writes nothing; a non-.unity file answers status 'error'."
    )
    action_class = ActionClass.READ_ONLY
    input_schema = {
        "type": "object",
        "properties": {
            "scene_path": {
                "type": "string",
                "description": "Path to a .unity scene file (e.g. Assets/Scenes/Main.unity).",
            },
        },
        "required": ["scene_path"],
    }

    def execute(self, **arguments: Any) -> Any:
        scene = _resolve_in_workspace(
            arguments.get("scene_path"), tool=self.name, argument="scene_path"
        )
        # Suffix / existence is validated by the service so the Agent receives a
        # JSON ``{"status": "error", "reason": ...}`` payload instead of an exception.
        return self._service.scene_parse(str(scene))


# ---------------------------------------------------------------------------
# 3. script_scan
# ---------------------------------------------------------------------------
class ScriptScanTool(_UnityTool):
    name = NAMESPACE + "script_scan"
    description = (
        "Read-only regex scan of C# scripts (one .cs file, or every *.cs under a folder — "
        "Library/, Temp/, Build/, Obj/ skipped): classes with their base class "
        "(MonoBehaviour / ScriptableObject / ...), [SerializeField] members, public fields, "
        "method names + first signature line, and the using namespaces. Writes nothing; a "
        "non-.cs file answers status 'error'."
    )
    action_class = ActionClass.READ_ONLY
    input_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "A .cs file or a folder that contains C# scripts.",
            },
        },
        "required": ["path"],
    }

    def execute(self, **arguments: Any) -> Any:
        target = _resolve_in_workspace(
            arguments.get("path"), tool=self.name, argument="path"
        )
        # Suffix / existence is validated by the service (JSON error payload,
        # never an exception), so a folder input still works.
        return self._service.script_scan(str(target))


# ---------------------------------------------------------------------------
# 4. meta_check
# ---------------------------------------------------------------------------
class MetaCheckTool(_UnityTool):
    name = NAMESPACE + "meta_check"
    description = (
        "Read-only check of Unity .meta files under Assets/: assets without a .meta "
        "(missing_meta), .meta files without a usable guid (invalid_meta) and GUIDs used by "
        "more than one asset (duplicate_guid). Only Assets/ is scanned, Library/, Temp/, "
        "Build/ and Obj/ are skipped. Writes nothing."
    )
    action_class = ActionClass.READ_ONLY
    input_schema = {
        "type": "object",
        "properties": {
            "project_root": {
                "type": "string",
                "description": "Path to the Unity project root.",
            },
        },
        "required": ["project_root"],
    }

    def execute(self, **arguments: Any) -> Any:
        root = _resolve_in_workspace(
            arguments.get("project_root"), tool=self.name, argument="project_root"
        )
        return self._service.meta_check(str(root))


# ---------------------------------------------------------------------------
# 5. safe_edit
# ---------------------------------------------------------------------------
class SafeEditTool(_UnityTool):
    name = NAMESPACE + "safe_edit"
    description = (
        "Guarded literal edit of a Unity .cs file inside Assets/. Replaces old_text "
        "(must occur exactly once) with new_text. REFUSES Library/, Temp/, Build/, Obj/, "
        "*.csproj, *.sln, ProjectSettings/ProjectVersion.txt, non-.cs files and anything "
        "outside Assets/. Dangerous APIs (System.IO, Process, Application.Quit, "
        "EditorApplication) are rejected. Never creates or deletes a file."
    )
    action_class = ActionClass.WORKSPACE_WRITE
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "Path of the .cs file to edit (must live inside Assets/).",
            },
            "edit_instruction": {
                "type": "string",
                "description": "What the edit should do (natural-language instruction).",
            },
            "old_text": {
                "type": "string",
                "description": "Exact text to replace; must occur exactly once in the file.",
            },
            "new_text": {
                "type": "string",
                "description": "Replacement text.",
            },
        },
        "required": ["file_path", "edit_instruction", "old_text", "new_text"],
    }

    @staticmethod
    def _forbidden_reason(target: Path) -> str:
        """Return the deny reason for ``target`` or '' when the edit is allowed."""
        root = _workspace_root()
        try:
            rel = target.resolve().relative_to(root.resolve())
        except Exception:
            rel = target
        parts = [part.lower() for part in rel.parts[:-1]]
        for part in parts:
            if part in _FORBIDDEN_DIR_PARTS:
                return (
                    f"'{part}/' adalah cache/temp/output Unity — tidak boleh diedit "
                    "(hanya Assets/ yang boleh diubah)."
                )
        name_lower = target.name.lower()
        for suffix in _FORBIDDEN_SUFFIXES:
            if name_lower.endswith(suffix):
                return (
                    f"'{suffix}' adalah file generated Unity — tidak boleh diedit."
                )
        rel_posix = "/".join(part.lower() for part in rel.parts)
        if rel_posix in _FORBIDDEN_REL_PATHS:
            return (
                "ProjectSettings/ProjectVersion.txt tidak boleh diedit "
                "kecuali user meminta secara eksplisit."
            )
        if not name_lower.endswith(".cs"):
            return (
                f"'{target.name}' bukan file .cs — safe_edit hanya mengedit file .cs."
            )
        if "assets" not in parts:
            return (
                "Hanya file .cs di dalam Assets/ yang boleh diedit; "
                f"'{target.name}' berada di luar Assets/."
            )
        return ""

    def execute(self, **arguments: Any) -> Any:
        target = _resolve_in_workspace(
            arguments.get("file_path"), tool=self.name, argument="file_path"
        )
        instruction = arguments.get("edit_instruction")
        old_text = arguments.get("old_text")
        new_text = arguments.get("new_text")
        reason = self._forbidden_reason(target)
        if reason:
            return {
                "status": "denied",
                "tool": self.name,
                "file_path": str(target),
                "reason": reason,
            }
        return self._service.safe_edit(
            str(target),
            str(instruction or ""),
            old_text if isinstance(old_text, str) else "",
            new_text if isinstance(new_text, str) else "",
        )


# ---------------------------------------------------------------------------
# 6. compile_check
# ---------------------------------------------------------------------------
class CompileCheckTool(_UnityTool):
    name = NAMESPACE + "compile_check"
    description = (
        "Run a guarded Unity compile check (batchmode + quit + nologo, log only in a temp "
        "folder, never writes into the project). Requires approval because it launches the "
        "Unity Editor. Returns compiled/errors/log_path."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "project_root": {
                "type": "string",
                "description": "Path to the Unity project root.",
            },
            "editor_path": {
                "type": "string",
                "description": "Optional Unity Editor executable path (defaults to the extension config).",
            },
        },
        "required": ["project_root"],
    }

    def execute(self, **arguments: Any) -> Any:
        root = _resolve_in_workspace(
            arguments.get("project_root"), tool=self.name, argument="project_root"
        )
        editor_path = arguments.get("editor_path")
        if editor_path is not None and str(editor_path).strip():
            # Editor path is outside the workspace: only string validation here,
            # it is not touched (nothing is executed in the skeleton).
            editor_path = str(editor_path).strip()
        else:
            editor_path = None
        return self._service.compile_check(str(root), editor_path)


# ---------------------------------------------------------------------------
# 7. editor_dump
# ---------------------------------------------------------------------------
class EditorDumpTool(_UnityTool):
    name = NAMESPACE + "editor_dump"
    description = (
        "Dump structured data from the Unity Editor: 'scene' / 'hierarchy' return the "
        "GameObjects of a scene with their components, 'log' returns the tail of the last "
        "Editor.log. Requires approval because scene/hierarchy drops a temporary "
        "Assets/Editor/AetherTools.cs script, runs Unity with -batchmode -quit -nologo "
        "-logFile and removes the script again afterwards. Output is truncated (max 50 "
        "GameObjects, 100 log lines, 20 errors)."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "project_root": {
                "type": "string",
                "description": "Path to the Unity project root.",
            },
            "dump_type": {
                "type": "string",
                "description": "What to dump: 'scene', 'hierarchy' or 'log'.",
            },
            "editor_path": {
                "type": "string",
                "description": "Optional Unity Editor executable path (defaults to the extension config).",
            },
            "scene_path": {
                "type": "string",
                "description": "Optional .unity scene (scene/hierarchy dumps only; defaults to the active scene).",
            },
        },
        "required": ["project_root", "dump_type"],
    }

    def execute(self, **arguments: Any) -> Any:
        root = _resolve_in_workspace(
            arguments.get("project_root"), tool=self.name, argument="project_root"
        )
        dump_type = arguments.get("dump_type")
        if not isinstance(dump_type, str) or not dump_type.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'dump_type' berupa string yang tidak kosong."
            )
        editor_path = arguments.get("editor_path")
        if editor_path is not None and str(editor_path).strip():
            # Editor path is outside the workspace: string validation only.
            editor_path = str(editor_path).strip()
        else:
            editor_path = None
        scene_path = arguments.get("scene_path")
        if scene_path is not None and str(scene_path).strip():
            scene_path = str(scene_path).strip()
        else:
            scene_path = None
        return self._service.editor_dump(
            str(root), dump_type.strip(), editor_path, scene_path
        )


#: Ordered list of tool classes exposed by this extension (4 read tools
#: implemented + 3 skeleton tools: safe_edit, compile_check, editor_dump).
TOOL_CLASSES: List[type] = [
    ProjectScanTool,
    SceneParseTool,
    ScriptScanTool,
    MetaCheckTool,
    SafeEditTool,
    CompileCheckTool,
    EditorDumpTool,
]


def build_unity_tools(service: "Unity3dCoderService") -> List[BaseTool]:
    """Instantiate every Unity tool bound to ``service``."""
    return [cls(service) for cls in TOOL_CLASSES]


__all__ = [
    "build_unity_tools",
    "TOOL_CLASSES",
    "NAMESPACE",
    "ProjectScanTool",
    "SceneParseTool",
    "ScriptScanTool",
    "MetaCheckTool",
    "SafeEditTool",
    "CompileCheckTool",
    "EditorDumpTool",
]
