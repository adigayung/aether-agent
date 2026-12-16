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

Workspace root: the root every path guard validates against is the one INJECTED
by the caller (``build_unity_tools(service, root=...)`` / ``tool.with_root(root)``
from ``agent_ai.tools.registry.build_registry(root=...)``). Only when nothing is
injected the tools fall back to the AETHER default root (backward compatible).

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

import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from agent_ai.permission.models import ActionClass, PolicyMode
from agent_ai.tools.base import BaseTool, ToolValidationError

try:  # workspace boundary helper yang sudah ada di AETHER core
    from agent_ai.tools.filesystem import _resolve_within_root
except Exception:  # pragma: no cover - boundary helper tidak tersedia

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
# Workspace boundary (root di-INJECT pemanggil + helper AETHER core)
# ---------------------------------------------------------------------------
#: Root yang di-inject pemanggil (registry / extension) sebagai batas validasi.
#: ``None`` = belum ada injeksi -> fallback ke default root AETHER (perilaku
#: lama). Tidak pernah dipakai sebagai nilai tetap install dir bila root sudah
#: di-inject.
_INJECTED_ROOT: "Path | None" = None


def set_injected_root(root: "Path | str | None") -> None:
    """Inject the workspace root every Unity path guard must stay inside of."""
    global _INJECTED_ROOT
    _INJECTED_ROOT = Path(root) if root is not None else None


def _default_root() -> "Path | None":
    """Lazy fallback: default root AETHER — hanya dipakai bila belum ada inject."""
    try:
        from agent_ai.tools.filesystem import _DEFAULT_ROOT as _root
    except Exception:  # pragma: no cover - boundary helper tidak tersedia
        return None
    return Path(_root) if _root is not None else None


def _workspace_root() -> Path:
    """Root validasi: root hasil inject, atau default AETHER bila belum ada."""
    if _INJECTED_ROOT is not None:
        return Path(_INJECTED_ROOT)
    default = _default_root()
    return default if default is not None else Path.cwd()


def _require_path_argument(value: Any, *, tool: str, argument: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ToolValidationError(
            f"Tool '{tool}' membutuhkan argumen '{argument}' berupa path yang tidak kosong."
        )
    return value.strip()


def _resolve_in_workspace(
    value: Any,
    *,
    tool: str,
    argument: str,
    root: "Path | str | None" = None,
) -> Path:
    """Resolve ``value`` inside the workspace boundary.

    Delegates to the existing AETHER helper, which rejects path traversal and
    symlink/junction escapes (``Path.resolve()`` follows links before the
    containment check). ``root`` (root yang di-inject) mengalahkan fallback
    default root.
    """
    raw = _require_path_argument(value, tool=tool, argument=argument)
    base = Path(root) if root is not None else _workspace_root()
    return _resolve_within_root(raw, base)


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

    def __init__(
        self, service: "Unity3dCoderService", root: "Path | str | None" = None
    ) -> None:
        self._service = service
        #: Workspace root yang di-inject (None -> fallback default root AETHER).
        self._root: "Path | None" = Path(root) if root is not None else None

    @property
    def service(self) -> "Unity3dCoderService":
        return self._service

    @property
    def bound_root(self) -> Path:
        """Root yang benar-benar dipakai guard tool ini."""
        return Path(self._root) if self._root is not None else _workspace_root()

    def _resolve(self, value: Any, *, argument: str) -> Path:
        return _resolve_in_workspace(
            value, tool=self.name, argument=argument, root=self._root
        )

    def with_root(self, root: "Path | str | None") -> "_UnityTool":
        """Return a copy of this tool bound to ``root`` (per-task workspace)."""
        return type(self)(self._service, root)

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
        root = self._resolve(arguments.get("project_root"), argument="project_root")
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
        scene = self._resolve(arguments.get("scene_path"), argument="scene_path")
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
        target = self._resolve(arguments.get("path"), argument="path")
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
        root = self._resolve(arguments.get("project_root"), argument="project_root")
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

    def _forbidden_reason(self, target: Path) -> str:
        """Return the deny reason for ``target`` or '' when the edit is allowed."""
        root = self.bound_root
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
        target = self._resolve(arguments.get("file_path"), argument="file_path")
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
        root = self._resolve(arguments.get("project_root"), argument="project_root")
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
        root = self._resolve(arguments.get("project_root"), argument="project_root")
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


# ---------------------------------------------------------------------------
# 8. scene_attach (WRITE: tempel .cs lewat Unity batchmode CLI)
# ---------------------------------------------------------------------------
#: ``guid: <hex>`` line inside a ``.meta`` file (read-only input).
_META_GUID_RE = re.compile(r"^[ \t]*guid:[ \t]*([0-9a-fA-F]+)[ \t]*$", re.MULTILINE)
#: Field name that may be passed to the generated C# field assignment.
_FIELD_NAME_RE = re.compile(r"^[A-Za-z_]\w*$")
#: Temporary C# Editor script dropped into ``Assets/Editor/`` (removed again).
_ATTACH_SCRIPT_NAME = "AetherTools_Attach.cs"
#: Unity ``-executeMethod`` entry point of the temporary script.
_ATTACH_METHOD = "AetherTools_Attach.AttachComponent"
#: Unity batchmode timeout in seconds.
_ATTACH_TIMEOUT = 120
#: Suffix appended to the ``-logFile`` path to derive the JSON result path.
_ATTACH_RESULT_SUFFIX = ".result.json"


def _run_unity_cli(command: List[str], timeout: int) -> Any:
    """Jalankan Unity batchmode CLI (thin wrapper supaya test bisa mock)."""
    import subprocess

    return subprocess.run(command, capture_output=True, text=True, timeout=timeout)


#: Temporary C# Editor script dropped into ``Assets/Editor/`` for one attach run.
#: Placeholders: ``__RESULT__`` (JSON hasil), ``__SCENE__``, ``__OBJECT__``,
#: ``__CLASS__``, ``__FIELD_NAMES__``, ``__FIELD_PAIRS__``.
_ATTACH_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.scene_attach (deleted again).
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_Attach
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string ObjectName = @"__OBJECT__";
    private const string ClassName = @"__CLASS__";
    private static readonly string Quote = ((char)34).ToString();
    private static readonly string[] FieldNames = new string[] { __FIELD_NAMES__ };
    private static readonly string[] AttachFields = new string[] { __FIELD_PAIRS__ };

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string JsonArray(IEnumerable<string> values)
    {
        var parts = new List<string>();
        foreach (string value in values) { parts.Add(Quote + value + Quote); }
        return "[" + string.Join(", ", parts.ToArray()) + "]";
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static Type FindType(string name)
    {
        Type direct = Type.GetType(name + ", Assembly-CSharp");
        if (direct != null) { return direct; }
        foreach (Assembly assembly in AppDomain.CurrentDomain.GetAssemblies())
        {
            Type candidate = assembly.GetType(name, false);
            if (candidate != null && typeof(Component).IsAssignableFrom(candidate)) { return candidate; }
        }
        return null;
    }

    private static bool SetField(Component component, string name, string raw)
    {
        FieldInfo field = component.GetType().GetField(
            name, BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic);
        if (field == null) { return false; }
        Type type = field.FieldType;
        object value;
        if (type == typeof(float)) { value = float.Parse(raw, CultureInfo.InvariantCulture); }
        else if (type == typeof(int)) { value = int.Parse(raw, CultureInfo.InvariantCulture); }
        else if (type == typeof(double)) { value = double.Parse(raw, CultureInfo.InvariantCulture); }
        else if (type == typeof(bool)) { value = raw == "1" || raw.Equals("true", StringComparison.OrdinalIgnoreCase); }
        else if (type == typeof(string)) { value = raw; }
        else { value = Convert.ChangeType(raw, type, CultureInfo.InvariantCulture); }
        field.SetValue(component, value);
        return true;
    }

    public static void AttachComponent()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            var go = GameObject.Find(ObjectName);
            if (go == null)
            {
                WriteResult(Payload(Field("status", "NOT_FOUND"), Field("game_object", Esc(ObjectName))));
                return;
            }

            Type type = FindType(ClassName);
            if (type == null)
            {
                WriteResult(Payload(Field("status", "TYPE_NOT_FOUND"), Field("script", Esc(ClassName))));
                return;
            }

            if (go.GetComponent(type) != null)
            {
                WriteResult(Payload(
                    Field("status", "ALREADY_ATTACHED"),
                    Field("game_object", Esc(ObjectName)),
                    Field("script", Esc(ClassName))));
                return;
            }

            Component component = go.AddComponent(type);
            if (component == null)
            {
                WriteResult(Payload(Field("status", "TYPE_NOT_FOUND"), Field("script", Esc(ClassName))));
                return;
            }

            var missing = new List<string>();
            for (int i = 0; i + 1 < AttachFields.Length; i += 2)
            {
                if (!SetField(component, AttachFields[i], AttachFields[i + 1])) { missing.Add(AttachFields[i]); }
            }
            if (missing.Count > 0)
            {
                WriteResult(Payload(Field("status", "FIELD_NOT_FOUND"), Quote + "fields" + Quote + ": " + JsonArray(missing)));
                return;
            }

            EditorSceneManager.MarkSceneDirty(scene);
            EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();
            WriteResult(Payload(
                Field("status", "ok"),
                Field("game_object", Esc(ObjectName)),
                Field("script", Esc(ClassName)),
                Field("scene", Esc(ScenePath)),
                Quote + "fields" + Quote + ": " + JsonArray(FieldNames)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _verbatim(text: Any) -> str:
    """Escape a value for a C# verbatim string literal (``@"..."``)."""
    quote = chr(34)
    return str(text).replace(quote, quote + quote).replace("\r", " ").replace("\n", " ")


def _cs_literal(text: Any) -> str:
    """C# string literal for a generated field name / value."""
    backslash = chr(92)
    quote = chr(34)
    body = str(text).replace(backslash, backslash + backslash).replace(quote, backslash + quote)
    body = body.replace("\r", " ").replace("\n", " ")
    return quote + body + quote


def _build_attach_script(
    result_path: str,
    scene_arg: str,
    go_name: str,
    class_name: str,
    fields: Dict[str, str],
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_Attach.cs``."""
    names: List[str] = []
    pairs: List[str] = []
    for key in sorted(fields, key=str):
        names.append(_cs_literal(key))
        pairs.append(_cs_literal(key))
        pairs.append(_cs_literal(fields[key]))
    return (
        _ATTACH_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__OBJECT__", _verbatim(go_name))
        .replace("__CLASS__", _verbatim(class_name))
        .replace("__FIELD_NAMES__", ", ".join(names))
        .replace("__FIELD_PAIRS__", ", ".join(pairs))
    )


class SceneAttachTool(_UnityTool):
    name = NAMESPACE + "scene_attach"
    description = (
        "Attach an existing C# script to a GameObject in a Unity scene by driving the "
        "installed Unity Editor from the command line: a temporary "
        "Assets/Editor/AetherTools_Attach.cs script is written, Unity runs in batchmode "
        "(-batchmode -nographics -quit -projectPath <workspace> -executeMethod "
        "AetherTools_Attach.AttachComponent -logFile <temp log>, 120s timeout) and the "
        "script plus its .meta are removed again afterwards. Unity's JSON result is parsed "
        "and returned. Refuses Library/, Temp/, Build/, Obj/, paths outside the workspace, "
        "non-.unity scenes, a non-.cs script, a script without .meta (the GUID is read from "
        "the read-only .meta) and a missing / non-Unity.exe editor_path. Optional 'fields' "
        "({speed: 5}) are set through reflection; unknown fields are reported "
        "(FIELD_NOT_FOUND). Other Unity statuses: NOT_FOUND (GameObject missing), "
        "ALREADY_ATTACHED (never duplicated), TYPE_NOT_FOUND (class not compiled yet), "
        "ERROR. Afterwards the scene is re-read with scene_parse to verify the GameObject "
        "really owns a MonoBehaviour pointing at the script GUID."
    )
    action_class = ActionClass.WORKSPACE_WRITE
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "scene_path": {
                "type": "string",
                "description": "Path of the .unity scene to edit (e.g. Assets/Scenes/SampleScene.unity).",
            },
            "game_object": {
                "type": "string",
                "description": "Exact m_Name of the target GameObject (e.g. Player).",
            },
            "script_path": {
                "type": "string",
                "description": "Path of the .cs script to attach (e.g. Assets/Scripts/PlayerMove.cs).",
            },
            "fields": {
                "type": "object",
                "description": "Optional serialized field values, e.g. {\"speed\": 5}. May be empty.",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["scene_path", "game_object", "script_path"],
    }

    # -- helpers ---------------------------------------------------------
    def _error(self, reason: str, **extra: Any) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "status": "error",
            "tool": self.name,
            "reason": reason,
        }
        payload.update(extra)
        return payload

    def _deny_reason(self, target: Path) -> str:
        """Return the deny reason for ``target`` or '' when it may be used."""
        root = self.bound_root
        try:
            rel = target.resolve().relative_to(root.resolve())
        except Exception:
            rel = target
        parts = [part.lower() for part in rel.parts[:-1]]
        for part in parts:
            if part in _FORBIDDEN_DIR_PARTS:
                return (
                    f"'{part}/' adalah cache/temp/output Unity — scene_attach tidak boleh "
                    "menyentuhnya (hanya file di bawah Assets/)."
                )
        return ""

    @staticmethod
    def _script_guid(script: Path) -> str:
        """GUID from the script's read-only ``.meta`` ('' when unavailable)."""
        meta = script.with_name(script.name + ".meta")
        try:
            if not meta.is_file():
                return ""
            text = meta.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return ""
        match = _META_GUID_RE.search(text)
        if not match:
            return ""
        guid = match.group(1).strip()
        return "" if guid in ("", "0") else guid

    @staticmethod
    def _result_path_for(log_path: Path) -> Path:
        """Path file hasil JSON: nama log + '.result.json' (deterministik)."""
        return log_path.with_name(log_path.name + _ATTACH_RESULT_SUFFIX)

    @staticmethod
    def _read_result(result_path: Path) -> Optional[Dict[str, Any]]:
        """Parse the JSON result written by the generated C# script (or None)."""
        try:
            if not result_path.is_file():
                return None
            parsed = json.loads(result_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 - dilaporkan sebagai "tidak ada hasil"
            return None
        return parsed if isinstance(parsed, dict) else None

    @staticmethod
    def _log_tail(log_path: Path, limit: int = 20) -> List[str]:
        """Last ``limit`` lines of the Unity ``-logFile`` ([] when missing)."""
        try:
            if not log_path.is_file():
                return []
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:  # noqa: BLE001 - best effort
            return []
        return [line[:300] for line in lines[-limit:]]

    @staticmethod
    def _status_reason(
        status: str,
        result: Dict[str, Any],
        go_name: str,
        script_name: str,
        fields: Dict[str, str],
    ) -> str:
        """Alasan yang jelas untuk setiap status Unity yang bukan 'ok'."""
        if status == "NOT_FOUND":
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene yang dibuka Unity "
                "(status Unity: NOT_FOUND)."
            )
        if status == "ALREADY_ATTACHED":
            return (
                f"Script '{script_name}' sudah terpasang di GameObject '{go_name}' — "
                "tidak diduplikasi (status Unity: ALREADY_ATTACHED)."
            )
        if status == "TYPE_NOT_FOUND":
            return (
                f"Type '{Path(script_name).stem}' tidak ada di assembly Unity "
                "(status Unity: TYPE_NOT_FOUND) — pastikan script .cs sudah ter-compile."
            )
        if status == "FIELD_NOT_FOUND":
            missing = result.get("fields") or sorted(fields)
            return (
                f"Field {missing} tidak ada di script '{script_name}' "
                "(status Unity: FIELD_NOT_FOUND)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    def _verify_attached_via_scene_parse(
        self, scene: Path, go_name: str, script_guid: str
    ) -> str:
        """Verifikasi lewat ``scene_parse``: '' berarti GameObject punya MonoBehaviour."""
        try:
            parsed = self._service.scene_parse(str(scene))
        except Exception as exc:  # noqa: BLE001 - dilaporkan, tidak di-raise
            return f"scene_parse gagal dipanggil: {type(exc).__name__}: {exc}"
        if not isinstance(parsed, dict) or parsed.get("status") != "ok":
            reason = parsed.get("reason") if isinstance(parsed, dict) else parsed
            return f"scene_parse tidak mengembalikan status ok ({reason})."
        wanted = script_guid.lower()
        matches = [
            item
            for item in parsed.get("monobehaviours") or []
            if str(item.get("game_object", "")) == go_name
            and str(item.get("guid", "")).lower() == wanted
        ]
        if not matches:
            return (
                f"tidak ada MonoBehaviour dengan guid {script_guid} pada GameObject "
                f"'{go_name}' menurut scene_parse."
            )
        return ""

    @staticmethod
    def _cleanup_script(script_file: Path, editor_dir: Path, created_dir: bool) -> None:
        """Hapus ``AetherTools_Attach.cs`` (+ ``.meta``) dan folder yang kita bikin."""
        meta = script_file.with_name(script_file.name + ".meta")
        for path in (script_file, meta):
            try:
                if path.is_file():
                    path.unlink()
            except Exception:  # pragma: no cover - best effort
                pass
        if not created_dir:
            return
        dir_meta = editor_dir.with_name(editor_dir.name + ".meta")
        try:
            if dir_meta.is_file():
                dir_meta.unlink()
        except Exception:  # pragma: no cover - best effort
            pass
        try:
            if editor_dir.is_dir() and not any(editor_dir.iterdir()):
                editor_dir.rmdir()
        except Exception:  # pragma: no cover - best effort
            pass

    @staticmethod
    def _cleanup_temp(temp_dir: Path) -> None:
        """Hapus folder temp (log Unity + file hasil JSON)."""
        try:
            shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception:  # pragma: no cover - best effort
            pass

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        # 1. validasi path (root INJECT / bound_root, bukan _DEFAULT_ROOT)
        scene = self._resolve(arguments.get("scene_path"), argument="scene_path")
        script = self._resolve(arguments.get("script_path"), argument="script_path")
        go_name = arguments.get("game_object")
        if not isinstance(go_name, str) or not go_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'game_object' berupa string yang tidak kosong."
            )
        go_name = go_name.strip()
        raw_fields = arguments.get("fields") or {}
        if not isinstance(raw_fields, dict):
            return self._error(
                "Argumen 'fields' harus berupa object/dict (mis. {\"speed\": 5}).",
                scene=scene.as_posix(),
                game_object=go_name,
                script=script.as_posix(),
            )
        fields: Dict[str, str] = {}
        for key, value in raw_fields.items():
            name_key = str(key)
            if not _FIELD_NAME_RE.match(name_key):
                return self._error(
                    f"Nama field '{name_key}' tidak valid (harus identifier C#).",
                    scene=scene.as_posix(),
                    game_object=go_name,
                    script=script.as_posix(),
                )
            if isinstance(value, bool):
                fields[name_key] = "1" if value else "0"
            elif value is None:
                fields[name_key] = ""
            else:
                fields[name_key] = str(value).strip()

        context = {
            "scene": scene.as_posix(),
            "game_object": go_name,
            "script": script.as_posix(),
        }
        for target in (scene, script):
            reason = self._deny_reason(target)
            if reason:
                return self._error(reason, **context)

        # 2. cek scene .unity, script .cs, editor_path Unity.exe
        if scene.suffix.lower() != ".unity":
            return self._error(
                f"File '{scene.name}' bukan file .unity — scene_attach hanya menerima scene .unity.",
                **context,
            )
        if not scene.is_file():
            return self._error(f"File scene tidak ditemukan: {scene.as_posix()}", **context)
        if script.suffix.lower() != ".cs":
            return self._error(
                f"File '{script.name}' bukan file .cs — scene_attach hanya menempelkan script .cs.",
                **context,
            )
        if not script.is_file():
            return self._error(f"File script tidak ditemukan: {script.as_posix()}", **context)

        editor_raw = arguments.get("editor_path")
        editor_text = str(editor_raw).strip() if editor_raw is not None else ""
        if not editor_text:
            try:
                editor_text = str(self._service.editor_path or "").strip()
            except Exception:  # pragma: no cover - defensif
                editor_text = ""
        if not editor_text:
            return self._error(
                "editor_path wajib diisi dengan lokasi Unity.exe; Unity tidak dijalankan.",
                **context,
            )
        editor = Path(editor_text)
        if not editor.is_file():
            return self._error(
                f"editor_path tidak ditemukan: {editor_text} (butuh Unity.exe).", **context
            )
        if editor.name.lower() != "unity.exe":
            return self._error(
                f"editor_path harus menunjuk ke Unity.exe (dapat: '{editor.name}').",
                **context,
            )

        # 3. .meta script (read-only) → guid
        guid = self._script_guid(script)
        if not guid:
            return self._error(
                f"script belum punya .meta / guid (script: {script.as_posix()}) — "
                "buka Unity dulu biar .meta kebikin.",
                **context,
            )

        # 4. file sementara Assets/Editor/AetherTools_Attach.cs + log + hasil JSON
        class_name = script.stem
        root = self.bound_root
        try:
            scene_arg = scene.resolve().relative_to(root.resolve()).as_posix()
        except Exception:
            scene_arg = scene.resolve().as_posix()

        temp_dir = Path(tempfile.mkdtemp(prefix="aether_scene_attach_"))
        log_path = temp_dir / "unity_attach.log"
        result_path = self._result_path_for(log_path)

        editor_dir = root / "Assets" / "Editor"
        created_dir = not editor_dir.exists()
        try:
            editor_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            self._cleanup_temp(temp_dir)
            return self._error(
                f"Gagal membuat folder Assets/Editor: {type(exc).__name__}: {exc}", **context
            )
        script_file = editor_dir / _ATTACH_SCRIPT_NAME
        try:
            script_file.write_text(
                _build_attach_script(str(result_path), scene_arg, go_name, class_name, fields),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            self._cleanup_script(script_file, editor_dir, created_dir)
            self._cleanup_temp(temp_dir)
            return self._error(
                f"Gagal menulis script sementara: {type(exc).__name__}: {exc}", **context
            )

        # 5. Unity CLI batchmode (script sementara + .meta WAJIB dihapus lagi)
        command = [
            str(editor),
            "-batchmode",
            "-nographics",
            "-quit",
            "-projectPath",
            str(root),
            "-executeMethod",
            _ATTACH_METHOD,
            "-logFile",
            str(log_path),
        ]
        returncode: Any = None
        try:
            try:
                completed = _run_unity_cli(command, _ATTACH_TIMEOUT)
                returncode = getattr(completed, "returncode", None)
            except Exception as exc:  # noqa: BLE001
                return self._error(
                    f"Unity CLI gagal dijalankan: {type(exc).__name__}: {exc}",
                    command=command,
                    **context,
                )
            result = self._read_result(result_path)
            log_tail = self._log_tail(log_path)
        finally:
            self._cleanup_script(script_file, editor_dir, created_dir)
            self._cleanup_temp(temp_dir)

        # 6. hasil JSON dari Unity
        if not isinstance(result, dict):
            return self._error(
                "Unity tidak menulis file hasil JSON (lihat log_tail).",
                command=command,
                returncode=returncode,
                log_tail=log_tail,
                **context,
            )
        status = str(result.get("status") or "")
        if status != "ok":
            return self._error(
                self._status_reason(status, result, go_name, script.name, fields),
                unity_status=status,
                unity_result=result,
                command=command,
                returncode=returncode,
                log_tail=log_tail,
                **context,
            )

        # 7. verifikasi lewat scene_parse: GameObject punya MonoBehaviour → guid script
        failure = self._verify_attached_via_scene_parse(scene, go_name, guid)
        if failure:
            return self._error(
                f"Verifikasi scene_parse gagal: {failure}",
                unity_status=status,
                unity_result=result,
                log_tail=log_tail,
                **context,
            )

        # 8. output
        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "game_object": go_name,
            "script": script.as_posix(),
            "script_class": class_name,
            "guid": guid,
            "fields": fields,
            "unity_status": status,
            "unity_result": result,
            "scene_parse_verified": True,
            "command": command,
            "returncode": returncode,
            "log_tail": log_tail,
            "unity_launched": True,
        }


# ---------------------------------------------------------------------------
# 9. scene_detach (WRITE: lepas .cs dari GameObject lewat Unity batchmode CLI)
# ---------------------------------------------------------------------------
#: Temporary C# Editor script dropped into ``Assets/Editor/`` (removed again).
_DETACH_SCRIPT_NAME = "AetherTools_Detach.cs"
#: Unity ``-executeMethod`` entry point of the temporary script.
_DETACH_METHOD = "AetherTools_Detach.DetachComponent"
#: Unity batchmode timeout in seconds.
_DETACH_TIMEOUT = 120
#: Suffix appended to the ``-logFile`` path to derive the JSON result path.
_DETACH_RESULT_SUFFIX = ".result.json"


#: Temporary C# Editor script dropped into ``Assets/Editor/`` for one detach run.
#: Placeholders: ``__RESULT__`` (JSON hasil), ``__SCENE__``, ``__OBJECT__``,
#: ``__CLASS__``.
_DETACH_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.scene_detach (deleted again).
using System;
using System.IO;
using System.Reflection;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_Detach
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string ObjectName = @"__OBJECT__";
    private const string ClassName = @"__CLASS__";
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static Type FindType(string name)
    {
        Type direct = Type.GetType(name + ", Assembly-CSharp");
        if (direct != null) { return direct; }
        foreach (Assembly assembly in AppDomain.CurrentDomain.GetAssemblies())
        {
            Type candidate = assembly.GetType(name, false);
            if (candidate != null && typeof(Component).IsAssignableFrom(candidate)) { return candidate; }
        }
        return null;
    }

    public static void DetachComponent()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            var go = GameObject.Find(ObjectName);
            if (go == null)
            {
                WriteResult(Payload(Field("status", "NOT_FOUND"), Field("game_object", Esc(ObjectName))));
                return;
            }

            Type type = FindType(ClassName);
            if (type == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_ATTACHED"),
                    Field("game_object", Esc(ObjectName)),
                    Field("script", Esc(ClassName))));
                return;
            }

            Component component = go.GetComponent(type);
            if (component == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_ATTACHED"),
                    Field("game_object", Esc(ObjectName)),
                    Field("script", Esc(ClassName))));
                return;
            }

            UnityEngine.Object.DestroyImmediate(component);
            EditorSceneManager.MarkSceneDirty(scene);
            EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();
            WriteResult(Payload(
                Field("status", "ok"),
                Field("game_object", Esc(ObjectName)),
                Field("script", Esc(ClassName)),
                Field("scene", Esc(ScenePath))));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_detach_script(
    result_path: str,
    scene_arg: str,
    go_name: str,
    class_name: str,
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_Detach.cs``."""
    return (
        _DETACH_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__OBJECT__", _verbatim(go_name))
        .replace("__CLASS__", _verbatim(class_name))
    )


class SceneDetachTool(_UnityTool):
    name = NAMESPACE + "scene_detach"
    description = (
        "Detach (remove) an existing C# script component from a GameObject in a Unity scene "
        "by driving the installed Unity Editor from the command line: a temporary "
        "Assets/Editor/AetherTools_Detach.cs script is written, Unity runs in batchmode "
        "(-batchmode -nographics -quit -projectPath <workspace> -executeMethod "
        "AetherTools_Detach.DetachComponent -logFile <temp log>, 120s timeout) and the "
        "temporary script plus its .meta are removed again in a finally block. Unity's JSON "
        "result is parsed and returned. Refuses Library/, Temp/, Build/, Obj/, paths outside "
        "the workspace, non-.unity scenes, a non-.cs script, a script without .meta (the GUID "
        "is read from the read-only .meta) and a missing / non-Unity.exe editor_path. Pass "
        "either 'script_path' (Assets/Scripts/PlayerMove.cs) or 'script_class' (PlayerMove, "
        "resolved inside Assets/). Unity statuses: ok (component removed + scene saved), "
        "NOT_ATTACHED (script was not on the GameObject — informational, nothing removed), "
        "NOT_FOUND (GameObject missing), ERROR. Afterwards the scene is re-read with "
        "scene_parse to verify the GameObject no longer owns a MonoBehaviour pointing at the "
        "script GUID."
    )
    action_class = ActionClass.WORKSPACE_WRITE
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "scene_path": {
                "type": "string",
                "description": "Path of the .unity scene to edit (e.g. Assets/Scenes/SampleScene.unity).",
            },
            "game_object": {
                "type": "string",
                "description": "Exact m_Name of the target GameObject (e.g. Player).",
            },
            "script_path": {
                "type": "string",
                "description": "Path of the .cs script to detach (e.g. Assets/Scripts/PlayerMove.cs).",
            },
            "script_class": {
                "type": "string",
                "description": "Class name of the script to detach when script_path is not given (e.g. PlayerMove).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["scene_path", "game_object"],
    }

    # -- helpers ---------------------------------------------------------
    def _error(self, reason: str, **extra: Any) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "status": "error",
            "tool": self.name,
            "reason": reason,
        }
        payload.update(extra)
        return payload

    def _deny_reason(self, target: Path) -> str:
        """Return the deny reason for ``target`` or '' when it may be used."""
        root = self.bound_root
        try:
            rel = target.resolve().relative_to(root.resolve())
        except Exception:
            rel = target
        parts = [part.lower() for part in rel.parts[:-1]]
        for part in parts:
            if part in _FORBIDDEN_DIR_PARTS:
                return (
                    f"'{part}/' adalah cache/temp/output Unity — scene_detach tidak boleh "
                    "menyentuhnya (hanya file di bawah Assets/)."
                )
        return ""

    def _find_script_by_class(self, class_name: str) -> "Path | None":
        """Cari ``Assets/**/<class_name>.cs`` (cache folder Unity di-skip)."""
        root = self.bound_root
        assets = root / "Assets"
        if not assets.is_dir():
            return None
        try:
            candidates = sorted(assets.rglob(f"{class_name}.cs"))
        except Exception:  # noqa: BLE001 - best effort
            return None
        for candidate in candidates:
            try:
                rel = candidate.relative_to(root)
            except Exception:
                continue
            parts = [part.lower() for part in rel.parts[:-1]]
            if any(part in _FORBIDDEN_DIR_PARTS for part in parts):
                continue
            return candidate
        return None

    @staticmethod
    def _script_guid(script: Path) -> str:
        """GUID from the script's read-only ``.meta`` ('' when unavailable)."""
        meta = script.with_name(script.name + ".meta")
        try:
            if not meta.is_file():
                return ""
            text = meta.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return ""
        match = _META_GUID_RE.search(text)
        if not match:
            return ""
        guid = match.group(1).strip()
        return "" if guid in ("", "0") else guid

    @staticmethod
    def _result_path_for(log_path: Path) -> Path:
        """Path file hasil JSON: nama log + '.result.json' (deterministik)."""
        return log_path.with_name(log_path.name + _DETACH_RESULT_SUFFIX)

    @staticmethod
    def _read_result(result_path: Path) -> Optional[Dict[str, Any]]:
        """Parse the JSON result written by the generated C# script (or None)."""
        try:
            if not result_path.is_file():
                return None
            parsed = json.loads(result_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 - dilaporkan sebagai "tidak ada hasil"
            return None
        return parsed if isinstance(parsed, dict) else None

    @staticmethod
    def _log_tail(log_path: Path, limit: int = 20) -> List[str]:
        """Last ``limit`` lines of the Unity ``-logFile`` ([] when missing)."""
        try:
            if not log_path.is_file():
                return []
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:  # noqa: BLE001 - best effort
            return []
        return [line[:300] for line in lines[-limit:]]

    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any], go_name: str, script_name: str) -> str:
        """Alasan yang jelas untuk setiap status Unity yang bukan 'ok'."""
        if status == "NOT_FOUND":
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene yang dibuka Unity "
                "(status Unity: NOT_FOUND)."
            )
        if status == "NOT_ATTACHED":
            return (
                f"Script '{script_name}' tidak terpasang di GameObject '{go_name}' — "
                "tidak ada yang dilepas (status Unity: NOT_ATTACHED)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    def _verify_detached_via_scene_parse(self, scene: Path, go_name: str, script_guid: str) -> str:
        """Verifikasi lewat ``scene_parse``: '' berarti GameObject TIDAK punya MonoBehaviour guid itu."""
        try:
            parsed = self._service.scene_parse(str(scene))
        except Exception as exc:  # noqa: BLE001 - dilaporkan, tidak di-raise
            return f"scene_parse gagal dipanggil: {type(exc).__name__}: {exc}"
        if not isinstance(parsed, dict) or parsed.get("status") != "ok":
            reason = parsed.get("reason") if isinstance(parsed, dict) else parsed
            return f"scene_parse tidak mengembalikan status ok ({reason})."
        wanted = script_guid.lower()
        leftovers = [
            item
            for item in parsed.get("monobehaviours") or []
            if str(item.get("game_object", "")) == go_name
            and str(item.get("guid", "")).lower() == wanted
        ]
        if leftovers:
            return (
                f"GameObject '{go_name}' masih punya MonoBehaviour dengan guid {script_guid} "
                "menurut scene_parse."
            )
        return ""

    @staticmethod
    def _cleanup_script(script_file: Path, editor_dir: Path, created_dir: bool) -> None:
        """Hapus ``AetherTools_Detach.cs`` (+ ``.meta``) dan folder yang kita bikin."""
        meta = script_file.with_name(script_file.name + ".meta")
        for path in (script_file, meta):
            try:
                if path.is_file():
                    path.unlink()
            except Exception:  # pragma: no cover - best effort
                pass
        if not created_dir:
            return
        dir_meta = editor_dir.with_name(editor_dir.name + ".meta")
        try:
            if dir_meta.is_file():
                dir_meta.unlink()
        except Exception:  # pragma: no cover - best effort
            pass
        try:
            if editor_dir.is_dir() and not any(editor_dir.iterdir()):
                editor_dir.rmdir()
        except Exception:  # pragma: no cover - best effort
            pass

    @staticmethod
    def _cleanup_temp(temp_dir: Path) -> None:
        """Hapus folder temp (log Unity + file hasil JSON)."""
        try:
            shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception:  # pragma: no cover - best effort
            pass

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        go_name = arguments.get("game_object")
        if not isinstance(go_name, str) or not go_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'game_object' berupa string yang tidak kosong."
            )
        go_name = go_name.strip()

        # 1. validasi path (root INJECT / bound_root, bukan _DEFAULT_ROOT)
        scene = self._resolve(arguments.get("scene_path"), argument="scene_path")
        raw_script = arguments.get("script_path")
        raw_class = arguments.get("script_class")
        class_hint = str(raw_class).strip() if isinstance(raw_class, str) else ""

        context: Dict[str, Any] = {"scene": scene.as_posix(), "game_object": go_name}
        script: Optional[Path] = None
        if isinstance(raw_script, str) and raw_script.strip():
            script = self._resolve(raw_script, argument="script_path")
        elif class_hint:
            if not _FIELD_NAME_RE.match(class_hint):
                return self._error(
                    f"Nama script_class '{class_hint}' tidak valid (harus identifier C#).", **context
                )
            script = self._find_script_by_class(class_hint)
            if script is None:
                return self._error(
                    f"script_class '{class_hint}' tidak ditemukan di bawah Assets/ "
                    f"(cari {class_hint}.cs).",
                    **context,
                )
        else:
            return self._error(
                "scene_detach butuh argumen 'script_path' atau 'script_class'.", **context
            )
        context["script"] = script.as_posix()

        for target in (scene, script):
            reason = self._deny_reason(target)
            if reason:
                return self._error(reason, **context)

        # 2. cek scene .unity, script .cs, editor_path Unity.exe
        if scene.suffix.lower() != ".unity":
            return self._error(
                f"File '{scene.name}' bukan file .unity — scene_detach hanya menerima scene .unity.",
                **context,
            )
        if not scene.is_file():
            return self._error(f"File scene tidak ditemukan: {scene.as_posix()}", **context)
        if script.suffix.lower() != ".cs":
            return self._error(
                f"File '{script.name}' bukan file .cs — scene_detach hanya melepas script .cs.",
                **context,
            )
        if not script.is_file():
            return self._error(f"File script tidak ditemukan: {script.as_posix()}", **context)

        editor_raw = arguments.get("editor_path")
        editor_text = str(editor_raw).strip() if editor_raw is not None else ""
        if not editor_text:
            try:
                editor_text = str(self._service.editor_path or "").strip()
            except Exception:  # pragma: no cover - defensif
                editor_text = ""
        if not editor_text:
            return self._error(
                "editor_path wajib diisi dengan lokasi Unity.exe; Unity tidak dijalankan.",
                **context,
            )
        editor = Path(editor_text)
        if not editor.is_file():
            return self._error(
                f"editor_path tidak ditemukan: {editor_text} (butuh Unity.exe).", **context
            )
        if editor.name.lower() != "unity.exe":
            return self._error(
                f"editor_path harus menunjuk ke Unity.exe (dapat: '{editor.name}').", **context
            )

        # 3. .meta script (read-only) → guid
        guid = self._script_guid(script)
        if not guid:
            return self._error(
                f"script belum punya .meta / guid (script: {script.as_posix()}) — "
                "buka Unity dulu biar .meta kebikin.",
                **context,
            )

        # 4. file sementara Assets/Editor/AetherTools_Detach.cs + log + hasil JSON
        class_name = class_hint or script.stem
        if not _FIELD_NAME_RE.match(class_name):
            class_name = script.stem
        root = self.bound_root
        try:
            scene_arg = scene.resolve().relative_to(root.resolve()).as_posix()
        except Exception:
            scene_arg = scene.resolve().as_posix()

        temp_dir = Path(tempfile.mkdtemp(prefix="aether_scene_detach_"))
        log_path = temp_dir / "unity_detach.log"
        result_path = self._result_path_for(log_path)

        editor_dir = root / "Assets" / "Editor"
        created_dir = not editor_dir.exists()
        try:
            editor_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            self._cleanup_temp(temp_dir)
            return self._error(
                f"Gagal membuat folder Assets/Editor: {type(exc).__name__}: {exc}", **context
            )
        script_file = editor_dir / _DETACH_SCRIPT_NAME
        try:
            script_file.write_text(
                _build_detach_script(str(result_path), scene_arg, go_name, class_name),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            self._cleanup_script(script_file, editor_dir, created_dir)
            self._cleanup_temp(temp_dir)
            return self._error(
                f"Gagal menulis script sementara: {type(exc).__name__}: {exc}", **context
            )

        # 5. Unity CLI batchmode (script sementara + .meta WAJIB dihapus lagi)
        command = [
            str(editor),
            "-batchmode",
            "-nographics",
            "-quit",
            "-projectPath",
            str(root),
            "-executeMethod",
            _DETACH_METHOD,
            "-logFile",
            str(log_path),
        ]
        returncode: Any = None
        try:
            try:
                completed = _run_unity_cli(command, _DETACH_TIMEOUT)
                returncode = getattr(completed, "returncode", None)
            except Exception as exc:  # noqa: BLE001
                return self._error(
                    f"Unity CLI gagal dijalankan: {type(exc).__name__}: {exc}",
                    command=command,
                    **context,
                )
            result = self._read_result(result_path)
            log_tail = self._log_tail(log_path)
        finally:
            self._cleanup_script(script_file, editor_dir, created_dir)
            self._cleanup_temp(temp_dir)

        # 6. hasil JSON dari Unity
        if not isinstance(result, dict):
            return self._error(
                "Unity tidak menulis file hasil JSON (lihat log_tail).",
                command=command,
                returncode=returncode,
                log_tail=log_tail,
                **context,
            )
        status = str(result.get("status") or "")
        if status not in ("ok", "NOT_ATTACHED"):
            return self._error(
                self._status_reason(status, result, go_name, script.name),
                unity_status=status,
                unity_result=result,
                command=command,
                returncode=returncode,
                log_tail=log_tail,
                **context,
            )

        # 7. verifikasi lewat scene_parse: GameObject TIDAK punya MonoBehaviour → guid script
        failure = self._verify_detached_via_scene_parse(scene, go_name, guid)
        if failure:
            return self._error(
                f"Verifikasi scene_parse gagal: {failure}",
                unity_status=status,
                unity_result=result,
                log_tail=log_tail,
                **context,
            )

        # 8. output (NOT_ATTACHED = info, bukan error)
        payload: Dict[str, Any] = {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "game_object": go_name,
            "script": script.as_posix(),
            "script_class": class_name,
            "guid": guid,
            "detached": status == "ok",
            "unity_status": status,
            "unity_result": result,
            "scene_parse_verified": True,
            "command": command,
            "returncode": returncode,
            "log_tail": log_tail,
            "unity_launched": True,
        }
        if status == "NOT_ATTACHED":
            payload["note"] = (
                f"Script '{script.name}' tidak terpasang di GameObject '{go_name}' — "
                "tidak ada yang diubah (informasi saja)."
            )
        return payload


# ---------------------------------------------------------------------------
# 10. scene_create (WRITE: bikin GameObject baru lewat Unity batchmode CLI)
# ---------------------------------------------------------------------------
#: Temporary C# Editor script dropped into ``Assets/Editor/`` (removed again).
_CREATE_SCRIPT_NAME = "AetherTools_Create.cs"
#: Unity ``-executeMethod`` entry point of the temporary script.
_CREATE_METHOD = "AetherTools_Create.CreateGameObject"
#: Unity batchmode timeout in seconds.
_CREATE_TIMEOUT = 120
#: Suffix appended to the ``-logFile`` path to derive the JSON result path.
_CREATE_RESULT_SUFFIX = ".result.json"

#: ``object_type`` yang didukung (key lowercase -> nama kanonik).
_CREATE_OBJECT_TYPES: Dict[str, str] = {
    "empty": "Empty",
    "cube": "Cube",
    "sphere": "Sphere",
    "capsule": "Capsule",
    "cylinder": "Cylinder",
    "plane": "Plane",
    "light": "Light",
    "camera": "Camera",
}

#: Komponen yang WAJIB dilaporkan ``scene_parse`` untuk tiap object_type.
_CREATE_EXPECTED_COMPONENTS: Dict[str, "tuple[str, ...]"] = {
    "Empty": ("Transform",),
    "Cube": ("Transform", "MeshRenderer", "BoxCollider"),
    "Sphere": ("Transform", "MeshRenderer", "SphereCollider"),
    "Capsule": ("Transform", "MeshRenderer", "CapsuleCollider"),
    "Cylinder": ("Transform", "MeshRenderer", "CapsuleCollider"),
    "Plane": ("Transform", "MeshRenderer", "MeshCollider"),
    "Light": ("Transform", "Light"),
    "Camera": ("Transform", "Camera"),
}

#: Temporary C# Editor script dropped into ``Assets/Editor/`` for one create run.
#: Placeholders: ``__RESULT__`` (JSON hasil), ``__SCENE__``, ``__OBJECT__``,
#: ``__TYPE__``, ``__PARENT__``, ``__POSITION__``, ``__ROTATION__``, ``__SCALE__``.
_CREATE_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.scene_create (deleted again).
using System;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_Create
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string ObjectName = @"__OBJECT__";
    private const string ObjectType = @"__TYPE__";
    private const string ParentName = @"__PARENT__";
    private static readonly Vector3 Position = new Vector3(__POSITION__);
    private static readonly Vector3 Rotation = new Vector3(__ROTATION__);
    private static readonly Vector3 Scale = new Vector3(__SCALE__);
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string Number(float value)
    {
        return value.ToString("0.######", CultureInfo.InvariantCulture);
    }

    private static string Vec3Json(Vector3 value)
    {
        return "{" + Quote + "x" + Quote + ": " + Number(value.x)
            + ", " + Quote + "y" + Quote + ": " + Number(value.y)
            + ", " + Quote + "z" + Quote + ": " + Number(value.z) + "}";
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static string ObjectFileId(GameObject go)
    {
        try
        {
            string raw = GlobalObjectId.GetGlobalObjectIdSlow(go).ToString();
            string[] bits = raw.Split('-');
            if (bits.Length >= 2) { return bits[bits.Length - 2]; }
        }
        catch (Exception) { }
        return "";
    }

    public static void CreateGameObject()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);

            GameObject parentGo = null;
            if (ParentName.Length > 0)
            {
                parentGo = GameObject.Find(ParentName);
                if (parentGo == null)
                {
                    WriteResult(Payload(
                        Field("status", "PARENT_NOT_FOUND"),
                        Field("game_object", Esc(ObjectName)),
                        Field("parent", Esc(ParentName))));
                    return;
                }
            }

            if (GameObject.Find(ObjectName) != null)
            {
                WriteResult(Payload(
                    Field("status", "ALREADY_EXISTS"),
                    Field("game_object", Esc(ObjectName))));
                return;
            }

            GameObject go = null;
            switch (ObjectType)
            {
                case "Empty": go = new GameObject(ObjectName); break;
                case "Cube": go = GameObject.CreatePrimitive(PrimitiveType.Cube); break;
                case "Sphere": go = GameObject.CreatePrimitive(PrimitiveType.Sphere); break;
                case "Capsule": go = GameObject.CreatePrimitive(PrimitiveType.Capsule); break;
                case "Cylinder": go = GameObject.CreatePrimitive(PrimitiveType.Cylinder); break;
                case "Plane": go = GameObject.CreatePrimitive(PrimitiveType.Plane); break;
                case "Light":
                    go = new GameObject(ObjectName);
                    go.AddComponent<Light>();
                    break;
                case "Camera":
                    go = new GameObject(ObjectName);
                    go.AddComponent<Camera>();
                    break;
                default:
                    WriteResult(Payload(
                        Field("status", "UNKNOWN_TYPE"),
                        Field("object_type", Esc(ObjectType))));
                    return;
            }

            go.name = ObjectName;
            if (parentGo != null) { go.transform.SetParent(parentGo.transform, false); }
            go.transform.position = Position;
            go.transform.eulerAngles = Rotation;
            go.transform.localScale = Scale;

            EditorSceneManager.MarkSceneDirty(scene);
            EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            WriteResult(Payload(
                Field("status", "ok"),
                Field("game_object", Esc(ObjectName)),
                Field("object_type", Esc(ObjectType)),
                Quote + "position" + Quote + ": " + Vec3Json(Position),
                Quote + "rotation" + Quote + ": " + Vec3Json(Rotation),
                Quote + "scale" + Quote + ": " + Vec3Json(Scale),
                Field("parent", Esc(ParentName)),
                Field("file_id", ObjectFileId(go))));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _cs_float(value: Any) -> str:
    """C# ``float`` literal for a finite number (invariant, ``f`` suffix)."""
    number = float(value)
    text = repr(number)
    if "e" in text or "E" in text or "inf" in text or "nan" in text:
        text = f"{number:.6f}"
    return text + "f"


def _vector_literal(values: "tuple[float, float, float]") -> str:
    """``x, y, z`` C# float literals for ``new Vector3(...)``."""
    return ", ".join(_cs_float(item) for item in values)


def _parse_vector(
    value: Any, *, key: str, default: float
) -> "tuple[tuple[float, float, float], str]":
    """Validasi argumen opsional ``{x, y, z}`` -> ``((x, y, z), '')``."""
    base = (float(default), float(default), float(default))
    if value is None:
        return base, ""
    if not isinstance(value, dict):
        return base, f"Argumen '{key}' harus berupa object {{\"x\": 0, \"y\": 0, \"z\": 0}}."
    parsed: List[float] = []
    for axis, fallback in zip(("x", "y", "z"), base):
        raw = value.get(axis, fallback)
        if raw is None:
            raw = fallback
        if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
            return base, f"Nilai '{key}.{axis}' harus berupa angka (dapat: {raw!r})."
        try:
            number = float(raw)
        except Exception:  # noqa: BLE001 - dilaporkan sebagai validasi argumen
            return base, f"Nilai '{key}.{axis}' bukan angka yang valid (dapat: {raw!r})."
        if number != number or number in (float("inf"), float("-inf")):
            return base, f"Nilai '{key}.{axis}' harus angka finite (dapat: {raw!r})."
        parsed.append(number)
    return (parsed[0], parsed[1], parsed[2]), ""


def _build_create_script(
    result_path: str,
    scene_arg: str,
    go_name: str,
    object_type: str,
    position: "tuple[float, float, float]",
    rotation: "tuple[float, float, float]",
    scale: "tuple[float, float, float]",
    parent_name: str,
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_Create.cs``."""
    return (
        _CREATE_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__OBJECT__", _verbatim(go_name))
        .replace("__TYPE__", _verbatim(object_type))
        .replace("__PARENT__", _verbatim(parent_name))
        .replace("__POSITION__", _vector_literal(position))
        .replace("__ROTATION__", _vector_literal(rotation))
        .replace("__SCALE__", _vector_literal(scale))
    )


class SceneCreateTool(_UnityTool):
    name = NAMESPACE + "scene_create"
    description = (
        "Create a new GameObject in a Unity scene by driving the installed Unity Editor "
        "from the command line: a temporary Assets/Editor/AetherTools_Create.cs script is "
        "written, Unity runs in batchmode (-batchmode -nographics -quit -projectPath "
        "<workspace> -executeMethod AetherTools_Create.CreateGameObject -logFile <temp log>, "
        "120s timeout) and the script plus its .meta are removed again afterwards. "
        "object_type: Empty, Cube, Sphere, Capsule, Cylinder, Plane, Light, Camera. "
        "Optional position / rotation (eulerAngles) / scale ({x, y, z}) and an optional "
        "parent (name of an existing GameObject). Refuses a GameObject name that already "
        "exists (never duplicated), Library/, Temp/, Build/, Obj/, paths outside the "
        "workspace, non-.unity scenes and a missing / non-Unity.exe editor_path. Unity "
        "statuses: ok, PARENT_NOT_FOUND, ALREADY_EXISTS, UNKNOWN_TYPE, ERROR. Afterwards "
        "the scene is re-read with scene_parse to verify the GameObject exists with the "
        "components its object_type implies."
    )
    action_class = ActionClass.WORKSPACE_WRITE
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "scene_path": {
                "type": "string",
                "description": "Path of the .unity scene to edit (e.g. Assets/Scenes/SampleScene.unity).",
            },
            "game_object": {
                "type": "string",
                "description": "Name of the NEW GameObject (e.g. GameManager). Rejected when it already exists.",
            },
            "object_type": {
                "type": "string",
                "description": "Empty | Cube | Sphere | Capsule | Cylinder | Plane | Light | Camera.",
            },
            "position": {
                "type": "object",
                "description": "Optional world position {x, y, z} (default 0, 0, 0).",
            },
            "rotation": {
                "type": "object",
                "description": "Optional euler rotation {x, y, z} in degrees (default 0, 0, 0).",
            },
            "scale": {
                "type": "object",
                "description": "Optional local scale {x, y, z} (default 1, 1, 1).",
            },
            "parent": {
                "type": "string",
                "description": "Optional name of an existing parent GameObject. May be empty.",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["scene_path", "game_object", "object_type"],
    }

    # -- helpers ---------------------------------------------------------
    def _error(self, reason: str, **extra: Any) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "status": "error",
            "tool": self.name,
            "reason": reason,
        }
        payload.update(extra)
        return payload

    def _deny_reason(self, target: Path) -> str:
        """Return the deny reason for ``target`` or '' when it may be used."""
        root = self.bound_root
        try:
            rel = target.resolve().relative_to(root.resolve())
        except Exception:
            rel = target
        parts = [part.lower() for part in rel.parts[:-1]]
        for part in parts:
            if part in _FORBIDDEN_DIR_PARTS:
                return (
                    f"'{part}/' adalah cache/temp/output Unity — scene_create tidak boleh "
                    "menyentuhnya (hanya file di bawah Assets/)."
                )
        return ""

    @staticmethod
    def _result_path_for(log_path: Path) -> Path:
        """Path file hasil JSON: nama log + '.result.json' (deterministik)."""
        return log_path.with_name(log_path.name + _CREATE_RESULT_SUFFIX)

    @staticmethod
    def _read_result(result_path: Path) -> Optional[Dict[str, Any]]:
        """Parse the JSON result written by the generated C# script (or None)."""
        try:
            if not result_path.is_file():
                return None
            parsed = json.loads(result_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 - dilaporkan sebagai "tidak ada hasil"
            return None
        return parsed if isinstance(parsed, dict) else None

    @staticmethod
    def _log_tail(log_path: Path, limit: int = 20) -> List[str]:
        """Last ``limit`` lines of the Unity ``-logFile`` ([] when missing)."""
        try:
            if not log_path.is_file():
                return []
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:  # noqa: BLE001 - best effort
            return []
        return [line[:300] for line in lines[-limit:]]

    @staticmethod
    def _license_hint(log_tail: List[str]) -> str:
        """Hint lisensi bila log Unity menyebut masalah licensing."""
        blob = " ".join(log_tail).lower()
        if "license" in blob or "licensing" in blob:
            return " Log Unity menyebut masalah lisensi (lihat log_tail)."
        return ""

    @staticmethod
    def _status_reason(
        status: str,
        result: Dict[str, Any],
        go_name: str,
        parent_name: str,
        object_type: str,
    ) -> str:
        """Alasan yang jelas untuk setiap status Unity yang bukan 'ok'."""
        if status == "PARENT_NOT_FOUND":
            parent = parent_name or str(result.get("parent") or "?")
            return (
                f"GameObject parent '{parent}' tidak ditemukan di scene "
                "(status Unity: PARENT_NOT_FOUND) — buat parent-nya dulu atau kosongkan 'parent'."
            )
        if status == "ALREADY_EXISTS":
            return (
                f"GameObject '{go_name}' sudah ada di scene — tidak diduplikasi "
                "(status Unity: ALREADY_EXISTS)."
            )
        if status == "UNKNOWN_TYPE":
            kind = str(result.get("object_type") or object_type)
            return (
                f"object_type '{kind}' tidak dikenal oleh Unity "
                "(status Unity: UNKNOWN_TYPE)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    def _scene_objects(self, scene: Path) -> "tuple[Optional[List[Dict[str, Any]]], str]":
        """``game_objects`` dari ``scene_parse`` (atau None + alasan kegagalan)."""
        try:
            parsed = self._service.scene_parse(str(scene))
        except Exception as exc:  # noqa: BLE001 - dilaporkan, tidak di-raise
            return None, f"scene_parse gagal dipanggil: {type(exc).__name__}: {exc}"
        if not isinstance(parsed, dict) or parsed.get("status") != "ok":
            reason = parsed.get("reason") if isinstance(parsed, dict) else parsed
            return None, f"scene_parse tidak mengembalikan status ok ({reason})."
        objects = parsed.get("game_objects")
        if not isinstance(objects, list):
            return None, "scene_parse tidak mengembalikan daftar game_objects."
        return [item for item in objects if isinstance(item, dict)], ""

    def _verify_created_via_scene_parse(
        self, scene: Path, go_name: str, object_type: str
    ) -> "tuple[str, str, List[str]]":
        """Verifikasi lewat ``scene_parse``: '' berarti GameObject baru valid."""
        objects, failure = self._scene_objects(scene)
        if objects is None:
            return f"scene_parse gagal verifikasi: {failure}", "", []
        matches = [
            item for item in objects if str(item.get("name", "")).strip() == go_name
        ]
        if not matches:
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene setelah Unity selesai "
                "(scene_parse).",
                "",
                [],
            )
        if len(matches) > 1:
            return (
                f"scene_parse menemukan {len(matches)} GameObject bernama '{go_name}' "
                "(duplikat).",
                "",
                [],
            )
        item = matches[0]
        components = [str(name) for name in (item.get("components") or [])]
        missing = [
            expected
            for expected in _CREATE_EXPECTED_COMPONENTS.get(object_type, ())
            if expected not in components
        ]
        if missing:
            return (
                f"komponen {missing} tidak ada pada GameObject '{go_name}' "
                f"(komponen terdeteksi: {components}).",
                "",
                components,
            )
        if object_type == "Empty":
            extra = [
                name
                for name in components
                if name.lower() not in ("transform", "recttransform")
            ]
            if extra:
                return (
                    f"GameObject Empty '{go_name}' seharusnya hanya punya Transform, "
                    f"tapi scene_parse melihat {extra}.",
                    "",
                    components,
                )
        return "", str(item.get("file_id") or ""), components

    @staticmethod
    def _cleanup_script(script_file: Path, editor_dir: Path, created_dir: bool) -> None:
        """Hapus ``AetherTools_Create.cs`` (+ ``.meta``) dan folder yang kita bikin."""
        meta = script_file.with_name(script_file.name + ".meta")
        for path in (script_file, meta):
            try:
                if path.is_file():
                    path.unlink()
            except Exception:  # pragma: no cover - best effort
                pass
        if not created_dir:
            return
        dir_meta = editor_dir.with_name(editor_dir.name + ".meta")
        try:
            if dir_meta.is_file():
                dir_meta.unlink()
        except Exception:  # pragma: no cover - best effort
            pass
        try:
            if editor_dir.is_dir() and not any(editor_dir.iterdir()):
                editor_dir.rmdir()
        except Exception:  # pragma: no cover - best effort
            pass

    @staticmethod
    def _cleanup_temp(temp_dir: Path) -> None:
        """Hapus folder temp (log Unity + file hasil JSON)."""
        try:
            shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception:  # pragma: no cover - best effort
            pass

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        # 1. validasi path + argumen (root INJECT / bound_root, bukan _DEFAULT_ROOT)
        scene = self._resolve(arguments.get("scene_path"), argument="scene_path")
        go_name = arguments.get("game_object")
        if not isinstance(go_name, str) or not go_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'game_object' berupa string yang tidak kosong."
            )
        go_name = go_name.strip()
        raw_type = arguments.get("object_type")
        if not isinstance(raw_type, str) or not raw_type.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'object_type' "
                "(Empty|Cube|Sphere|Capsule|Cylinder|Plane|Light|Camera)."
            )
        object_type = _CREATE_OBJECT_TYPES.get(raw_type.strip().lower())
        if object_type is None:
            return self._error(
                f"object_type '{raw_type.strip()}' tidak dikenal — pilih salah satu: "
                + ", ".join(sorted(_CREATE_OBJECT_TYPES.values(), key=str))
                + ".",
                scene=scene.as_posix(),
                game_object=go_name,
            )

        parent_raw = arguments.get("parent")
        parent_name = ""
        if isinstance(parent_raw, str):
            parent_name = parent_raw.strip()
        elif parent_raw is not None:
            return self._error(
                "Argumen 'parent' harus berupa string nama GameObject (boleh kosong).",
                scene=scene.as_posix(),
                game_object=go_name,
            )

        vectors: Dict[str, "tuple[float, float, float]"] = {}
        for key, default in (("position", 0.0), ("rotation", 0.0), ("scale", 1.0)):
            parsed, failure = _parse_vector(arguments.get(key), key=key, default=default)
            if failure:
                return self._error(
                    failure, scene=scene.as_posix(), game_object=go_name, object_type=object_type
                )
            vectors[key] = parsed

        context = {
            "scene": scene.as_posix(),
            "game_object": go_name,
            "object_type": object_type,
        }

        reason = self._deny_reason(scene)
        if reason:
            return self._error(reason, **context)

        # 2. cek scene .unity + editor_path Unity.exe
        if scene.suffix.lower() != ".unity":
            return self._error(
                f"File '{scene.name}' bukan file .unity — scene_create hanya menerima scene .unity.",
                **context,
            )
        if not scene.is_file():
            return self._error(f"File scene tidak ditemukan: {scene.as_posix()}", **context)

        editor_raw = arguments.get("editor_path")
        editor_text = str(editor_raw).strip() if editor_raw is not None else ""
        if not editor_text:
            try:
                editor_text = str(self._service.editor_path or "").strip()
            except Exception:  # pragma: no cover - defensif
                editor_text = ""
        if not editor_text:
            return self._error(
                "editor_path wajib diisi dengan lokasi Unity.exe; Unity tidak dijalankan.",
                **context,
            )
        editor = Path(editor_text)
        if not editor.is_file():
            return self._error(
                f"editor_path tidak ditemukan: {editor_text} (butuh Unity.exe).", **context
            )
        if editor.name.lower() != "unity.exe":
            return self._error(
                f"editor_path harus menunjuk ke Unity.exe (dapat: '{editor.name}').",
                **context,
            )

        # 3. tolak GameObject duplikat (dicek lewat scene_parse, read-only)
        objects, failure = self._scene_objects(scene)
        if objects is None:
            return self._error(
                f"Tidak bisa memeriksa GameObject duplikat: {failure}", **context
            )
        for item in objects:
            if str(item.get("name", "")).strip() == go_name:
                return self._error(
                    f"GameObject '{go_name}' sudah ada, pakai nama lain.", **context
                )

        # 4. file sementara Assets/Editor/AetherTools_Create.cs + log + hasil JSON
        root = self.bound_root
        try:
            scene_arg = scene.resolve().relative_to(root.resolve()).as_posix()
        except Exception:
            scene_arg = scene.resolve().as_posix()

        temp_dir = Path(tempfile.mkdtemp(prefix="aether_scene_create_"))
        log_path = temp_dir / "unity_create.log"
        result_path = self._result_path_for(log_path)

        editor_dir = root / "Assets" / "Editor"
        created_dir = not editor_dir.exists()
        try:
            editor_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            self._cleanup_temp(temp_dir)
            return self._error(
                f"Gagal membuat folder Assets/Editor: {type(exc).__name__}: {exc}", **context
            )
        script_file = editor_dir / _CREATE_SCRIPT_NAME
        try:
            script_file.write_text(
                _build_create_script(
                    str(result_path),
                    scene_arg,
                    go_name,
                    object_type,
                    vectors["position"],
                    vectors["rotation"],
                    vectors["scale"],
                    parent_name,
                ),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            self._cleanup_script(script_file, editor_dir, created_dir)
            self._cleanup_temp(temp_dir)
            return self._error(
                f"Gagal menulis script sementara: {type(exc).__name__}: {exc}", **context
            )

        # 5. Unity CLI batchmode (script sementara + .meta WAJIB dihapus lagi)
        command = [
            str(editor),
            "-batchmode",
            "-nographics",
            "-quit",
            "-projectPath",
            str(root),
            "-executeMethod",
            _CREATE_METHOD,
            "-logFile",
            str(log_path),
        ]
        returncode: Any = None
        result: Optional[Dict[str, Any]] = None
        log_tail: List[str] = []
        cli_error = ""
        try:
            try:
                completed = _run_unity_cli(command, _CREATE_TIMEOUT)
                returncode = getattr(completed, "returncode", None)
            except Exception as exc:  # noqa: BLE001 - dilaporkan sebagai error tool
                if type(exc).__name__ == "TimeoutExpired":
                    cli_error = (
                        f"Unity CLI timeout setelah {_CREATE_TIMEOUT} detik (lihat log_tail)."
                    )
                else:
                    cli_error = f"Unity CLI gagal dijalankan: {type(exc).__name__}: {exc}"
            result = self._read_result(result_path)
            log_tail = self._log_tail(log_path)
        finally:
            self._cleanup_script(script_file, editor_dir, created_dir)
            self._cleanup_temp(temp_dir)

        # 6. hasil JSON dari Unity
        if cli_error:
            return self._error(
                cli_error + self._license_hint(log_tail),
                command=command,
                returncode=returncode,
                log_tail=log_tail,
                **context,
            )
        if not isinstance(result, dict):
            return self._error(
                "Unity tidak menulis file hasil JSON (lihat log_tail)."
                + self._license_hint(log_tail),
                command=command,
                returncode=returncode,
                log_tail=log_tail,
                **context,
            )
        status = str(result.get("status") or "")
        if status != "ok":
            return self._error(
                self._status_reason(status, result, go_name, parent_name, object_type)
                + self._license_hint(log_tail),
                unity_status=status,
                unity_result=result,
                command=command,
                returncode=returncode,
                log_tail=log_tail,
                **context,
            )

        # 7. verifikasi lewat scene_parse: GameObject ada + komponen sesuai object_type
        failure, file_id, components = self._verify_created_via_scene_parse(
            scene, go_name, object_type
        )
        if failure:
            return self._error(
                f"Verifikasi scene_parse gagal: {failure}",
                unity_status=status,
                unity_result=result,
                log_tail=log_tail,
                **context,
            )

        # 8. output
        position, rotation, scale = vectors["position"], vectors["rotation"], vectors["scale"]
        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "game_object": go_name,
            "object_type": object_type,
            "position": {"x": position[0], "y": position[1], "z": position[2]},
            "rotation": {"x": rotation[0], "y": rotation[1], "z": rotation[2]},
            "scale": {"x": scale[0], "y": scale[1], "z": scale[2]},
            "parent": parent_name,
            "file_id": file_id or str(result.get("file_id") or ""),
            "components": components,
            "unity_status": status,
            "unity_result": result,
            "scene_parse_verified": True,
            "command": command,
            "returncode": returncode,
            "log_tail": log_tail,
            "unity_launched": True,
        }


# ---------------------------------------------------------------------------
# 11. scene_move (WRITE: pindah / rotasi / scale GameObject lewat Unity CLI)
# ---------------------------------------------------------------------------
#: Temporary C# Editor script dropped into ``Assets/Editor/`` (removed again).
_MOVE_SCRIPT_NAME = "AetherTools_Move.cs"
#: Unity ``-executeMethod`` entry point of the temporary move script.
_MOVE_METHOD = "AetherTools_Move.MoveGameObject"
#: Unity batchmode timeout in seconds.
_MOVE_TIMEOUT = 120
#: Suffix appended to the ``-logFile`` path to derive the JSON result path.
_MOVE_RESULT_SUFFIX = ".result.json"

#: Temporary C# Editor script for one move run. Placeholders: ``__RESULT__``,
#: ``__SCENE__``, ``__OBJECT__``, ``__POSITION__``, ``__ROTATION__``,
#: ``__SCALE__``, ``__FLAG_ROTATION__``, ``__FLAG_SCALE__``.
_MOVE_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.scene_move (deleted again).
using System;
using System.Globalization;
using System.IO;
using System.Reflection;   // kept: reflection-based fallback lookups must compile
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_Move
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string ObjectName = @"__OBJECT__";
    private static readonly Vector3 Position = new Vector3(__POSITION__);
    private static readonly Vector3 Rotation = new Vector3(__ROTATION__);
    private static readonly Vector3 Scale = new Vector3(__SCALE__);
    private static readonly bool HasRotation = __FLAG_ROTATION__;
    private static readonly bool HasScale = __FLAG_SCALE__;
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string Number(float value)
    {
        return value.ToString("0.######", CultureInfo.InvariantCulture);
    }

    private static string Vec3Json(Vector3 value)
    {
        return "{" + Quote + "x" + Quote + ": " + Number(value.x)
            + ", " + Quote + "y" + Quote + ": " + Number(value.y)
            + ", " + Quote + "z" + Quote + ": " + Number(value.z) + "}";
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static string ObjectFileId(GameObject go)
    {
        try
        {
            string raw = GlobalObjectId.GetGlobalObjectIdSlow(go).ToString();
            string[] bits = raw.Split('-');
            if (bits.Length >= 2) { return bits[bits.Length - 2]; }
        }
        catch (Exception) { }
        return "";
    }

    public static void MoveGameObject()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject go = GameObject.Find(ObjectName);
            if (go == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("game_object", Esc(ObjectName))));
                return;
            }

            go.transform.position = Position;
            if (HasRotation) { go.transform.eulerAngles = Rotation; }
            if (HasScale) { go.transform.localScale = Scale; }

            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            WriteResult(Payload(
                Field("status", "ok"),
                Field("game_object", Esc(ObjectName)),
                BoolField("moved", true),
                Quote + "position" + Quote + ": " + Vec3Json(go.transform.position),
                Quote + "rotation" + Quote + ": " + Vec3Json(go.transform.eulerAngles),
                Quote + "scale" + Quote + ": " + Vec3Json(go.transform.localScale),
                BoolField("saved", saved),
                Field("file_id", ObjectFileId(go))));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''

#: Split a Unity scene YAML into documents, capturing each document's anchor id.
_SCENE_DOC_RE = re.compile(r"^--- !u!\d+ &(-?\d+)[^\n]*\n", re.M)
#: ``m_GameObject: {fileID: N}`` reference inside a component document.
_SCENE_GO_REF_RE = re.compile(r"m_GameObject:\s*\{\s*fileID:\s*(-?\d+)")
#: ``m_LocalPosition: {x: 0, y: 0, z: 0}`` of a Transform / RectTransform.
_SCENE_LOCAL_POSITION_RE = re.compile(
    r"m_LocalPosition:\s*\{\s*x:\s*(-?[\d.eE+\-]+)\s*,\s*y:\s*(-?[\d.eE+\-]+)\s*,"
    r"\s*z:\s*(-?[\d.eE+\-]+)"
)


def _vectors_close(
    left: "tuple[float, float, float]",
    right: "tuple[float, float, float]",
    tolerance: float = 1e-3,
) -> bool:
    """True when two ``(x, y, z)`` triples agree within ``tolerance``."""
    return all(abs(a - b) <= tolerance for a, b in zip(left, right))


def _build_move_script(
    result_path: str,
    scene_arg: str,
    go_name: str,
    position: "tuple[float, float, float]",
    rotation: "tuple[float, float, float]",
    scale: "tuple[float, float, float]",
    has_rotation: bool,
    has_scale: bool,
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_Move.cs``."""
    return (
        _MOVE_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__OBJECT__", _verbatim(go_name))
        .replace("__POSITION__", _vector_literal(position))
        .replace("__ROTATION__", _vector_literal(rotation))
        .replace("__SCALE__", _vector_literal(scale))
        .replace("__FLAG_ROTATION__", "true" if has_rotation else "false")
        .replace("__FLAG_SCALE__", "true" if has_scale else "false")
    )


class SceneMoveTool(_UnityTool):
    name = NAMESPACE + "scene_move"
    description = (
        "Move an existing GameObject in a Unity scene by driving the installed Unity Editor "
        "from the command line: a temporary Assets/Editor/AetherTools_Move.cs script is "
        "written, Unity runs in batchmode (-batchmode -nographics -quit -projectPath "
        "<workspace> -executeMethod AetherTools_Move.MoveGameObject -logFile <temp log>, "
        "120s timeout) and the script plus its .meta are removed again afterwards. "
        "position {x, y, z} is required (numbers); rotation (eulerAngles) and scale are "
        "optional and only applied when given. Refuses Library/, Temp/, Build/, Obj/, "
        "paths outside the workspace, non-.unity scenes, a missing / non-Unity.exe "
        "editor_path and a GameObject that does not exist in the scene (NOT_FOUND). Unity "
        "statuses: ok, NOT_FOUND, ERROR. Afterwards the scene is re-read with scene_parse "
        "to verify the GameObject still exists and its position matches."
    )
    action_class = ActionClass.WORKSPACE_WRITE
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "scene_path": {
                "type": "string",
                "description": "Path of the .unity scene to edit (e.g. Assets/Scenes/SampleScene.unity).",
            },
            "game_object": {
                "type": "string",
                "description": "Exact m_Name of the target GameObject (e.g. Player).",
            },
            "position": {
                "type": "object",
                "description": "World position {x, y, z} (required, numbers only).",
            },
            "rotation": {
                "type": "object",
                "description": "Optional euler rotation {x, y, z} in degrees (not touched when absent).",
            },
            "scale": {
                "type": "object",
                "description": "Optional local scale {x, y, z} (not touched when absent).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["scene_path", "game_object", "position"],
    }

    # -- helpers ---------------------------------------------------------
    def _error(self, reason: str, **extra: Any) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "status": "error",
            "tool": self.name,
            "reason": reason,
        }
        payload.update(extra)
        return payload

    def _deny_reason(self, target: Path) -> str:
        """Return the deny reason for ``target`` or '' when it may be used."""
        root = self.bound_root
        try:
            rel = target.resolve().relative_to(root.resolve())
        except Exception:
            rel = target
        parts = [part.lower() for part in rel.parts[:-1]]
        for part in parts:
            if part in _FORBIDDEN_DIR_PARTS:
                return (
                    f"'{part}/' adalah cache/temp/output Unity — scene_move tidak boleh "
                    "menyentuhnya (hanya file di bawah Assets/)."
                )
        return ""

    @staticmethod
    def _result_path_for(log_path: Path) -> Path:
        """Path file hasil JSON: nama log + '.result.json' (deterministik)."""
        return log_path.with_name(log_path.name + _MOVE_RESULT_SUFFIX)

    @staticmethod
    def _read_result(result_path: Path) -> Optional[Dict[str, Any]]:
        """Parse the JSON result written by the generated C# script (or None)."""
        try:
            if not result_path.is_file():
                return None
            parsed = json.loads(result_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 - dilaporkan sebagai "tidak ada hasil"
            return None
        return parsed if isinstance(parsed, dict) else None

    @staticmethod
    def _log_tail(log_path: Path, limit: int = 20) -> List[str]:
        """Last ``limit`` lines of the Unity ``-logFile`` ([] when missing)."""
        try:
            if not log_path.is_file():
                return []
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:  # noqa: BLE001 - best effort
            return []
        return [line[:300] for line in lines[-limit:]]

    @staticmethod
    def _license_hint(log_tail: List[str]) -> str:
        """Hint lisensi bila log Unity menyebut masalah licensing."""
        blob = " ".join(log_tail).lower()
        if "license" in blob or "licensing" in blob:
            return " Log Unity menyebut masalah lisensi (lihat log_tail)."
        return ""

    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any], go_name: str) -> str:
        """Alasan yang jelas untuk setiap status Unity yang bukan 'ok'."""
        if status == "NOT_FOUND":
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene "
                "(status Unity: NOT_FOUND)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    def _scene_objects(self, scene: Path) -> "tuple[Optional[List[Dict[str, Any]]], str]":
        """``game_objects`` dari ``scene_parse`` (atau None + alasan kegagalan)."""
        try:
            parsed = self._service.scene_parse(str(scene))
        except Exception as exc:  # noqa: BLE001 - dilaporkan, tidak di-raise
            return None, f"scene_parse gagal dipanggil: {type(exc).__name__}: {exc}"
        if not isinstance(parsed, dict) or parsed.get("status") != "ok":
            reason = parsed.get("reason") if isinstance(parsed, dict) else parsed
            return None, f"scene_parse tidak mengembalikan status ok ({reason})."
        objects = parsed.get("game_objects")
        if not isinstance(objects, list):
            return None, "scene_parse tidak mengembalikan daftar game_objects."
        return [item for item in objects if isinstance(item, dict)], ""

    def _matches(
        self, scene: Path, go_name: str
    ) -> "tuple[Optional[List[Dict[str, Any]]], str]":
        """Seluruh GameObject di ``scene`` yang namanya ``go_name``."""
        objects, failure = self._scene_objects(scene)
        if objects is None:
            return None, failure
        return [
            item for item in objects if str(item.get("name", "")).strip() == go_name
        ], ""

    @staticmethod
    def _scene_local_position(
        scene: Path, file_id: str
    ) -> "tuple[Optional[tuple[float, float, float]], str]":
        """``m_LocalPosition`` milik Transform GameObject ``file_id`` (None = tidak tahu)."""
        if not file_id:
            return None, ""
        try:
            text = scene.read_text(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - best effort
            return None, ""
        docs = list(_SCENE_DOC_RE.finditer(text))
        for index, match in enumerate(docs):
            start = match.end()
            end = docs[index + 1].start() if index + 1 < len(docs) else len(text)
            body = text[start:end]
            lines = [line.strip() for line in body.splitlines() if line.strip()]
            if not lines or lines[0] not in ("Transform:", "RectTransform:"):
                continue
            ref = _SCENE_GO_REF_RE.search(body)
            if ref is None or ref.group(1) != file_id:
                continue
            position = _SCENE_LOCAL_POSITION_RE.search(body)
            if position is None:
                return None, ""
            try:
                return (
                    float(position.group(1)),
                    float(position.group(2)),
                    float(position.group(3)),
                ), ""
            except Exception:  # noqa: BLE001 - nilai tidak bisa dibaca
                return None, ""
        return None, ""

    def _verify_moved_via_scene_parse(
        self, scene: Path, go_name: str, expected: "tuple[float, float, float]"
    ) -> "tuple[str, str]":
        """Verifikasi lewat ``scene_parse``: '' berarti GameObject + posisi valid."""
        matches, failure = self._matches(scene, go_name)
        if matches is None:
            return f"scene_parse gagal verifikasi: {failure}", ""
        if not matches:
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene setelah Unity selesai "
                "(scene_parse).",
                "",
            )
        if len(matches) > 1:
            return (
                f"scene_parse menemukan {len(matches)} GameObject bernama '{go_name}' "
                "(duplikat).",
                "",
            )
        item = matches[0]
        file_id = str(item.get("file_id") or "")
        position, note = self._scene_local_position(scene, file_id)
        if note:
            return note, file_id
        if position is not None and not _vectors_close(position, expected):
            return (
                f"posisi '{go_name}' di scene ({position[0]}, {position[1]}, "
                f"{position[2]}) tidak sama dengan yang diminta ({expected[0]}, "
                f"{expected[1]}, {expected[2]}).",
                file_id,
            )
        return "", file_id

    @staticmethod
    def _cleanup_script(script_file: Path, editor_dir: Path, created_dir: bool) -> None:
        """Hapus ``AetherTools_Move.cs`` (+ ``.meta``) dan folder yang kita bikin."""
        meta = script_file.with_name(script_file.name + ".meta")
        for path in (script_file, meta):
            try:
                if path.is_file():
                    path.unlink()
            except Exception:  # pragma: no cover - best effort
                pass
        if not created_dir:
            return
        dir_meta = editor_dir.with_name(editor_dir.name + ".meta")
        try:
            if dir_meta.is_file():
                dir_meta.unlink()
        except Exception:  # pragma: no cover - best effort
            pass
        try:
            if editor_dir.is_dir() and not any(editor_dir.iterdir()):
                editor_dir.rmdir()
        except Exception:  # pragma: no cover - best effort
            pass

    @staticmethod
    def _cleanup_temp(temp_dir: Path) -> None:
        """Hapus folder temp (log Unity + file hasil JSON)."""
        try:
            shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception:  # pragma: no cover - best effort
            pass

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        # 1. validasi path + argumen (root INJECT / bound_root, bukan _DEFAULT_ROOT)
        scene = self._resolve(arguments.get("scene_path"), argument="scene_path")
        go_name = arguments.get("game_object")
        if not isinstance(go_name, str) or not go_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'game_object' berupa string yang tidak kosong."
            )
        go_name = go_name.strip()

        raw_position = arguments.get("position")
        if raw_position is None:
            return self._error(
                "Argumen 'position' wajib diisi dengan object {\"x\": 0, \"y\": 0, \"z\": 0}.",
                scene=scene.as_posix(),
                game_object=go_name,
            )
        position, failure = _parse_vector(raw_position, key="position", default=0.0)
        if failure:
            return self._error(
                failure, scene=scene.as_posix(), game_object=go_name
            )

        has_rotation = arguments.get("rotation") is not None
        rotation, failure = _parse_vector(
            arguments.get("rotation"), key="rotation", default=0.0
        )
        if failure:
            return self._error(failure, scene=scene.as_posix(), game_object=go_name)
        has_scale = arguments.get("scale") is not None
        scale, failure = _parse_vector(arguments.get("scale"), key="scale", default=1.0)
        if failure:
            return self._error(failure, scene=scene.as_posix(), game_object=go_name)

        context = {"scene": scene.as_posix(), "game_object": go_name}

        reason = self._deny_reason(scene)
        if reason:
            return self._error(reason, **context)

        # 2. cek scene .unity + editor_path Unity.exe
        if scene.suffix.lower() != ".unity":
            return self._error(
                f"File '{scene.name}' bukan file .unity — scene_move hanya menerima scene .unity.",
                **context,
            )
        if not scene.is_file():
            return self._error(f"File scene tidak ditemukan: {scene.as_posix()}", **context)

        editor_raw = arguments.get("editor_path")
        editor_text = str(editor_raw).strip() if editor_raw is not None else ""
        if not editor_text:
            try:
                editor_text = str(self._service.editor_path or "").strip()
            except Exception:  # pragma: no cover - defensif
                editor_text = ""
        if not editor_text:
            return self._error(
                "editor_path wajib diisi dengan lokasi Unity.exe; Unity tidak dijalankan.",
                **context,
            )
        editor = Path(editor_text)
        if not editor.is_file():
            return self._error(
                f"editor_path tidak ditemukan: {editor_text} (butuh Unity.exe).", **context
            )
        if editor.name.lower() != "unity.exe":
            return self._error(
                f"editor_path harus menunjuk ke Unity.exe (dapat: '{editor.name}').",
                **context,
            )

        # 3. GameObject WAJIB ada (dicek lewat scene_parse, read-only)
        matches, failure = self._matches(scene, go_name)
        if matches is None:
            return self._error(
                f"Tidak bisa memeriksa GameObject '{go_name}': {failure}", **context
            )
        if not matches:
            return self._error(
                f"GameObject '{go_name}' tidak ditemukan di scene "
                "(status: NOT_FOUND) — tidak ada yang dipindah.",
                unity_status="NOT_FOUND",
                **context,
            )

        # 4. file sementara Assets/Editor/AetherTools_Move.cs + log + hasil JSON
        root = self.bound_root
        try:
            scene_arg = scene.resolve().relative_to(root.resolve()).as_posix()
        except Exception:
            scene_arg = scene.resolve().as_posix()

        temp_dir = Path(tempfile.mkdtemp(prefix="aether_scene_move_"))
        log_path = temp_dir / "unity_move.log"
        result_path = self._result_path_for(log_path)

        editor_dir = root / "Assets" / "Editor"
        created_dir = not editor_dir.exists()
        try:
            editor_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            self._cleanup_temp(temp_dir)
            return self._error(
                f"Gagal membuat folder Assets/Editor: {type(exc).__name__}: {exc}", **context
            )
        script_file = editor_dir / _MOVE_SCRIPT_NAME
        try:
            script_file.write_text(
                _build_move_script(
                    str(result_path),
                    scene_arg,
                    go_name,
                    position,
                    rotation,
                    scale,
                    has_rotation,
                    has_scale,
                ),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            self._cleanup_script(script_file, editor_dir, created_dir)
            self._cleanup_temp(temp_dir)
            return self._error(
                f"Gagal menulis script sementara: {type(exc).__name__}: {exc}", **context
            )

        # 5. Unity CLI batchmode (script sementara + .meta WAJIB dihapus lagi)
        command = [
            str(editor),
            "-batchmode",
            "-nographics",
            "-quit",
            "-projectPath",
            str(root),
            "-executeMethod",
            _MOVE_METHOD,
            "-logFile",
            str(log_path),
        ]
        returncode: Any = None
        result: Optional[Dict[str, Any]] = None
        log_tail: List[str] = []
        cli_error = ""
        try:
            try:
                completed = _run_unity_cli(command, _MOVE_TIMEOUT)
                returncode = getattr(completed, "returncode", None)
            except Exception as exc:  # noqa: BLE001 - dilaporkan sebagai error tool
                if type(exc).__name__ == "TimeoutExpired":
                    cli_error = (
                        f"Unity CLI timeout setelah {_MOVE_TIMEOUT} detik (lihat log_tail)."
                    )
                else:
                    cli_error = f"Unity CLI gagal dijalankan: {type(exc).__name__}: {exc}"
            result = self._read_result(result_path)
            log_tail = self._log_tail(log_path)
        finally:
            self._cleanup_script(script_file, editor_dir, created_dir)
            self._cleanup_temp(temp_dir)

        # 6. hasil JSON dari Unity
        if cli_error:
            return self._error(
                cli_error + self._license_hint(log_tail),
                command=command,
                returncode=returncode,
                log_tail=log_tail,
                **context,
            )
        if not isinstance(result, dict):
            return self._error(
                "Unity tidak menulis file hasil JSON (lihat log_tail)."
                + self._license_hint(log_tail),
                command=command,
                returncode=returncode,
                log_tail=log_tail,
                **context,
            )
        status = str(result.get("status") or "")
        if status != "ok":
            return self._error(
                self._status_reason(status, result, go_name)
                + self._license_hint(log_tail),
                unity_status=status,
                unity_result=result,
                command=command,
                returncode=returncode,
                log_tail=log_tail,
                **context,
            )

        # 7. verifikasi lewat scene_parse: GameObject ada + posisi baru sesuai
        failure, file_id = self._verify_moved_via_scene_parse(scene, go_name, position)
        if failure:
            return self._error(
                f"Verifikasi scene_parse gagal: {failure}",
                unity_status=status,
                unity_result=result,
                log_tail=log_tail,
                **context,
            )

        # 8. output
        payload: Dict[str, Any] = {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "game_object": go_name,
            "position": {"x": position[0], "y": position[1], "z": position[2]},
            "rotation": {"x": rotation[0], "y": rotation[1], "z": rotation[2]},
            "scale": {"x": scale[0], "y": scale[1], "z": scale[2]},
            "rotation_applied": has_rotation,
            "scale_applied": has_scale,
            "file_id": file_id or str(result.get("file_id") or ""),
            "moved": True,
            "unity_status": status,
            "unity_result": result,
            "scene_parse_verified": True,
            "command": command,
            "returncode": returncode,
            "log_tail": log_tail,
            "unity_launched": True,
        }
        return payload


# ---------------------------------------------------------------------------
# 12. scene_delete (WRITE: hapus GameObject lewat Unity batchmode CLI)
# ---------------------------------------------------------------------------
#: Temporary C# Editor script dropped into ``Assets/Editor/`` (removed again).
_DELETE_SCRIPT_NAME = "AetherTools_Delete.cs"
#: Unity ``-executeMethod`` entry point of the temporary delete script.
_DELETE_METHOD = "AetherTools_Delete.DeleteGameObject"
#: Unity batchmode timeout in seconds.
_DELETE_TIMEOUT = 120
#: Suffix appended to the ``-logFile`` path to derive the JSON result path.
_DELETE_RESULT_SUFFIX = ".result.json"

#: Temporary C# Editor script for one delete run. Placeholders: ``__RESULT__``,
#: ``__SCENE__``, ``__OBJECT__``.
_DELETE_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.scene_delete (deleted again).
using System;
using System.Globalization;
using System.IO;
using System.Reflection;   // kept: reflection-based fallback lookups must compile
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_Delete
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string ObjectName = @"__OBJECT__";
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static string ObjectFileId(GameObject go)
    {
        try
        {
            string raw = GlobalObjectId.GetGlobalObjectIdSlow(go).ToString();
            string[] bits = raw.Split('-');
            if (bits.Length >= 2) { return bits[bits.Length - 2]; }
        }
        catch (Exception) { }
        return "";
    }

    public static void DeleteGameObject()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject go = GameObject.Find(ObjectName);
            if (go == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("game_object", Esc(ObjectName))));
                return;
            }

            string fileId = ObjectFileId(go);
            UnityEngine.Object.DestroyImmediate(go);

            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            WriteResult(Payload(
                Field("status", "ok"),
                Field("game_object", Esc(ObjectName)),
                BoolField("deleted", true),
                BoolField("saved", saved),
                Field("file_id", fileId)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_delete_script(result_path: str, scene_arg: str, go_name: str) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_Delete.cs``."""
    return (
        _DELETE_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__OBJECT__", _verbatim(go_name))
    )


class SceneDeleteTool(_UnityTool):
    name = NAMESPACE + "scene_delete"
    description = (
        "Delete a GameObject from a Unity scene by driving the installed Unity Editor from "
        "the command line: a temporary Assets/Editor/AetherTools_Delete.cs script is "
        "written, Unity runs in batchmode (-batchmode -nographics -quit -projectPath "
        "<workspace> -executeMethod AetherTools_Delete.DeleteGameObject -logFile <temp log>, "
        "120s timeout), DestroyImmediate + SaveScene and the script plus its .meta are "
        "removed again afterwards. Refuses Library/, Temp/, Build/, Obj/, paths outside the "
        "workspace, non-.unity scenes, a missing / non-Unity.exe editor_path and a "
        "GameObject that does not exist in the scene (NOT_FOUND). Unity statuses: ok, "
        "NOT_FOUND, ERROR. Afterwards the scene is re-read with scene_parse to verify the "
        "GameObject is really gone."
    )
    action_class = ActionClass.WORKSPACE_WRITE
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "scene_path": {
                "type": "string",
                "description": "Path of the .unity scene to edit (e.g. Assets/Scenes/SampleScene.unity).",
            },
            "game_object": {
                "type": "string",
                "description": "Exact m_Name of the GameObject to delete (e.g. Player).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["scene_path", "game_object"],
    }

    # -- helpers ---------------------------------------------------------
    def _error(self, reason: str, **extra: Any) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "status": "error",
            "tool": self.name,
            "reason": reason,
        }
        payload.update(extra)
        return payload

    def _deny_reason(self, target: Path) -> str:
        """Return the deny reason for ``target`` or '' when it may be used."""
        root = self.bound_root
        try:
            rel = target.resolve().relative_to(root.resolve())
        except Exception:
            rel = target
        parts = [part.lower() for part in rel.parts[:-1]]
        for part in parts:
            if part in _FORBIDDEN_DIR_PARTS:
                return (
                    f"'{part}/' adalah cache/temp/output Unity — scene_delete tidak boleh "
                    "menyentuhnya (hanya file di bawah Assets/)."
                )
        return ""

    @staticmethod
    def _result_path_for(log_path: Path) -> Path:
        """Path file hasil JSON: nama log + '.result.json' (deterministik)."""
        return log_path.with_name(log_path.name + _DELETE_RESULT_SUFFIX)

    @staticmethod
    def _read_result(result_path: Path) -> Optional[Dict[str, Any]]:
        """Parse the JSON result written by the generated C# script (or None)."""
        try:
            if not result_path.is_file():
                return None
            parsed = json.loads(result_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 - dilaporkan sebagai "tidak ada hasil"
            return None
        return parsed if isinstance(parsed, dict) else None

    @staticmethod
    def _log_tail(log_path: Path, limit: int = 20) -> List[str]:
        """Last ``limit`` lines of the Unity ``-logFile`` ([] when missing)."""
        try:
            if not log_path.is_file():
                return []
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:  # noqa: BLE001 - best effort
            return []
        return [line[:300] for line in lines[-limit:]]

    @staticmethod
    def _license_hint(log_tail: List[str]) -> str:
        """Hint lisensi bila log Unity menyebut masalah licensing."""
        blob = " ".join(log_tail).lower()
        if "license" in blob or "licensing" in blob:
            return " Log Unity menyebut masalah lisensi (lihat log_tail)."
        return ""

    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any], go_name: str) -> str:
        """Alasan yang jelas untuk setiap status Unity yang bukan 'ok'."""
        if status == "NOT_FOUND":
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene "
                "(status Unity: NOT_FOUND)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    def _scene_objects(self, scene: Path) -> "tuple[Optional[List[Dict[str, Any]]], str]":
        """``game_objects`` dari ``scene_parse`` (atau None + alasan kegagalan)."""
        try:
            parsed = self._service.scene_parse(str(scene))
        except Exception as exc:  # noqa: BLE001 - dilaporkan, tidak di-raise
            return None, f"scene_parse gagal dipanggil: {type(exc).__name__}: {exc}"
        if not isinstance(parsed, dict) or parsed.get("status") != "ok":
            reason = parsed.get("reason") if isinstance(parsed, dict) else parsed
            return None, f"scene_parse tidak mengembalikan status ok ({reason})."
        objects = parsed.get("game_objects")
        if not isinstance(objects, list):
            return None, "scene_parse tidak mengembalikan daftar game_objects."
        return [item for item in objects if isinstance(item, dict)], ""

    def _matches(
        self, scene: Path, go_name: str
    ) -> "tuple[Optional[List[Dict[str, Any]]], str]":
        """Seluruh GameObject di ``scene`` yang namanya ``go_name``."""
        objects, failure = self._scene_objects(scene)
        if objects is None:
            return None, failure
        return [
            item for item in objects if str(item.get("name", "")).strip() == go_name
        ], ""

    def _verify_deleted_via_scene_parse(self, scene: Path, go_name: str) -> str:
        """Verifikasi lewat ``scene_parse``: '' berarti GameObject sudah tidak ada."""
        matches, failure = self._matches(scene, go_name)
        if matches is None:
            return f"scene_parse gagal verifikasi: {failure}"
        if matches:
            return (
                f"GameObject '{go_name}' masih ada di scene setelah Unity selesai "
                f"({len(matches)} objek, scene_parse)."
            )
        return ""

    @staticmethod
    def _cleanup_script(script_file: Path, editor_dir: Path, created_dir: bool) -> None:
        """Hapus ``AetherTools_Delete.cs`` (+ ``.meta``) dan folder yang kita bikin."""
        meta = script_file.with_name(script_file.name + ".meta")
        for path in (script_file, meta):
            try:
                if path.is_file():
                    path.unlink()
            except Exception:  # pragma: no cover - best effort
                pass
        if not created_dir:
            return
        dir_meta = editor_dir.with_name(editor_dir.name + ".meta")
        try:
            if dir_meta.is_file():
                dir_meta.unlink()
        except Exception:  # pragma: no cover - best effort
            pass
        try:
            if editor_dir.is_dir() and not any(editor_dir.iterdir()):
                editor_dir.rmdir()
        except Exception:  # pragma: no cover - best effort
            pass

    @staticmethod
    def _cleanup_temp(temp_dir: Path) -> None:
        """Hapus folder temp (log Unity + file hasil JSON)."""
        try:
            shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception:  # pragma: no cover - best effort
            pass

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        # 1. validasi path + argumen (root INJECT / bound_root, bukan _DEFAULT_ROOT)
        scene = self._resolve(arguments.get("scene_path"), argument="scene_path")
        go_name = arguments.get("game_object")
        if not isinstance(go_name, str) or not go_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'game_object' berupa string yang tidak kosong."
            )
        go_name = go_name.strip()

        context = {"scene": scene.as_posix(), "game_object": go_name}

        reason = self._deny_reason(scene)
        if reason:
            return self._error(reason, **context)

        # 2. cek scene .unity + editor_path Unity.exe
        if scene.suffix.lower() != ".unity":
            return self._error(
                f"File '{scene.name}' bukan file .unity — scene_delete hanya menerima scene .unity.",
                **context,
            )
        if not scene.is_file():
            return self._error(f"File scene tidak ditemukan: {scene.as_posix()}", **context)

        editor_raw = arguments.get("editor_path")
        editor_text = str(editor_raw).strip() if editor_raw is not None else ""
        if not editor_text:
            try:
                editor_text = str(self._service.editor_path or "").strip()
            except Exception:  # pragma: no cover - defensif
                editor_text = ""
        if not editor_text:
            return self._error(
                "editor_path wajib diisi dengan lokasi Unity.exe; Unity tidak dijalankan.",
                **context,
            )
        editor = Path(editor_text)
        if not editor.is_file():
            return self._error(
                f"editor_path tidak ditemukan: {editor_text} (butuh Unity.exe).", **context
            )
        if editor.name.lower() != "unity.exe":
            return self._error(
                f"editor_path harus menunjuk ke Unity.exe (dapat: '{editor.name}').",
                **context,
            )

        # 3. GameObject WAJIB ada (dicek lewat scene_parse, read-only)
        matches, failure = self._matches(scene, go_name)
        if matches is None:
            return self._error(
                f"Tidak bisa memeriksa GameObject '{go_name}': {failure}", **context
            )
        if not matches:
            return self._error(
                f"GameObject '{go_name}' tidak ditemukan di scene "
                "(status: NOT_FOUND) — tidak ada yang dihapus.",
                unity_status="NOT_FOUND",
                **context,
            )

        # 4. file sementara Assets/Editor/AetherTools_Delete.cs + log + hasil JSON
        root = self.bound_root
        try:
            scene_arg = scene.resolve().relative_to(root.resolve()).as_posix()
        except Exception:
            scene_arg = scene.resolve().as_posix()

        temp_dir = Path(tempfile.mkdtemp(prefix="aether_scene_delete_"))
        log_path = temp_dir / "unity_delete.log"
        result_path = self._result_path_for(log_path)

        editor_dir = root / "Assets" / "Editor"
        created_dir = not editor_dir.exists()
        try:
            editor_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            self._cleanup_temp(temp_dir)
            return self._error(
                f"Gagal membuat folder Assets/Editor: {type(exc).__name__}: {exc}", **context
            )
        script_file = editor_dir / _DELETE_SCRIPT_NAME
        try:
            script_file.write_text(
                _build_delete_script(str(result_path), scene_arg, go_name),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            self._cleanup_script(script_file, editor_dir, created_dir)
            self._cleanup_temp(temp_dir)
            return self._error(
                f"Gagal menulis script sementara: {type(exc).__name__}: {exc}", **context
            )

        # 5. Unity CLI batchmode (script sementara + .meta WAJIB dihapus lagi)
        command = [
            str(editor),
            "-batchmode",
            "-nographics",
            "-quit",
            "-projectPath",
            str(root),
            "-executeMethod",
            _DELETE_METHOD,
            "-logFile",
            str(log_path),
        ]
        returncode: Any = None
        result: Optional[Dict[str, Any]] = None
        log_tail: List[str] = []
        cli_error = ""
        try:
            try:
                completed = _run_unity_cli(command, _DELETE_TIMEOUT)
                returncode = getattr(completed, "returncode", None)
            except Exception as exc:  # noqa: BLE001 - dilaporkan sebagai error tool
                if type(exc).__name__ == "TimeoutExpired":
                    cli_error = (
                        f"Unity CLI timeout setelah {_DELETE_TIMEOUT} detik (lihat log_tail)."
                    )
                else:
                    cli_error = f"Unity CLI gagal dijalankan: {type(exc).__name__}: {exc}"
            result = self._read_result(result_path)
            log_tail = self._log_tail(log_path)
        finally:
            self._cleanup_script(script_file, editor_dir, created_dir)
            self._cleanup_temp(temp_dir)

        # 6. hasil JSON dari Unity
        if cli_error:
            return self._error(
                cli_error + self._license_hint(log_tail),
                command=command,
                returncode=returncode,
                log_tail=log_tail,
                **context,
            )
        if not isinstance(result, dict):
            return self._error(
                "Unity tidak menulis file hasil JSON (lihat log_tail)."
                + self._license_hint(log_tail),
                command=command,
                returncode=returncode,
                log_tail=log_tail,
                **context,
            )
        status = str(result.get("status") or "")
        if status != "ok":
            return self._error(
                self._status_reason(status, result, go_name)
                + self._license_hint(log_tail),
                unity_status=status,
                unity_result=result,
                command=command,
                returncode=returncode,
                log_tail=log_tail,
                **context,
            )

        # 7. verifikasi lewat scene_parse: GameObject sudah tidak ada
        failure = self._verify_deleted_via_scene_parse(scene, go_name)
        if failure:
            return self._error(
                f"Verifikasi scene_parse gagal: {failure}",
                unity_status=status,
                unity_result=result,
                log_tail=log_tail,
                **context,
            )

        # 8. output
        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "game_object": go_name,
            "deleted": True,
            "file_id": str(result.get("file_id") or ""),
            "unity_status": status,
            "unity_result": result,
            "scene_parse_verified": True,
            "command": command,
            "returncode": returncode,
            "log_tail": log_tail,
            "unity_launched": True,
        }


# ---------------------------------------------------------------------------
# 13-16. Extra write tools (ADDITIVE): ``scene_set_parent``, ``scene_set_tag``,
#        ``scene_add_component``, ``prefab_set_field``.
#
# Semua kode di bawah ini BARU: 12 tool lama (termasuk helper-nya) tidak
# diubah sama sekali. Plumbing bersama (script sementara + Unity batchmode CLI
# + pembersihan + parsing hasil JSON) diambil alih oleh base class baru
# ``_UnityCliWriteTool``.
# ---------------------------------------------------------------------------
#: ``m_Father: {fileID: N}`` di dalam dokumen Transform / RectTransform.
_SCENE_FATHER_RE = re.compile(r"m_Father:\s*\{\s*fileID:\s*(-?\d+)")
#: ``m_TagString: <tag>`` di dalam dokumen GameObject.
_SCENE_TAG_RE = re.compile(r"^\s*m_TagString:\s*(\S+)\s*$", re.M)

#: Komponen bawaan Unity yang boleh ditambahkan lewat ``scene_add_component``.
ADDABLE_COMPONENTS = (
    "Rigidbody",
    "BoxCollider",
    "SphereCollider",
    "CapsuleCollider",
    "AudioSource",
)


def _scene_transform_ref(asset: Path, go_file_id: str) -> "tuple[str, str]":
    """``(anchor id, m_Father fileID)`` milik Transform GameObject ``go_file_id``."""
    if not go_file_id:
        return "", ""
    try:
        text = asset.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - best effort
        return "", ""
    docs = list(_SCENE_DOC_RE.finditer(text))
    for index, match in enumerate(docs):
        start = match.end()
        end = docs[index + 1].start() if index + 1 < len(docs) else len(text)
        body = text[start:end]
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        if not lines or lines[0] not in ("Transform:", "RectTransform:"):
            continue
        ref = _SCENE_GO_REF_RE.search(body)
        if ref is None or ref.group(1) != go_file_id:
            continue
        father = _SCENE_FATHER_RE.search(body)
        return str(match.group(1)), (father.group(1) if father else "")
    return "", ""


def _scene_go_tag(asset: Path, go_file_id: str) -> str:
    """``m_TagString`` dokumen GameObject ``go_file_id`` ('' bila tidak terbaca)."""
    if not go_file_id:
        return ""
    try:
        text = asset.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - best effort
        return ""
    docs = list(_SCENE_DOC_RE.finditer(text))
    for index, match in enumerate(docs):
        if str(match.group(1)) != go_file_id:
            continue
        start = match.end()
        end = docs[index + 1].start() if index + 1 < len(docs) else len(text)
        body = text[start:end]
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        if not lines or lines[0] != "GameObject:":
            continue
        tag = _SCENE_TAG_RE.search(body)
        return tag.group(1).strip() if tag else ""
    return ""


def _prefab_field_values(text: str, field: str) -> List[str]:
    """Semua nilai YAML mentah untuk key ``field`` di sebuah ``.prefab``."""
    pattern = re.compile(r"^\s*" + re.escape(field) + r":\s*(.+?)\s*$", re.M)
    return [match.group(1).strip() for match in pattern.finditer(text)]


def _value_matches(candidates: List[str], expected: str) -> bool:
    """True bila salah satu nilai YAML cocok dengan ``expected`` (angka / teks)."""
    for candidate in candidates:
        if candidate == expected:
            return True
        try:
            if float(candidate) == float(expected):
                return True
        except Exception:  # noqa: BLE001 - bukan angka
            continue
    return False


def _scalar_text(value: Any) -> "tuple[str, str]":
    """Normalisasi argumen skalar (angka / bool / string) menjadi teks C#.

    Returns ``(text, failure)`` — ``failure`` kosong bila nilainya valid.
    """
    if value is None:
        return "", "argumen 'value' wajib diisi (angka, boolean, atau string)."
    if isinstance(value, bool):
        return ("true" if value else "false"), ""
    if isinstance(value, (int, float)):
        return str(value), ""
    if isinstance(value, str) and value.strip():
        return value.strip(), ""
    return "", "argumen 'value' harus berupa angka, boolean, atau string yang tidak kosong."


class _UnityCliWriteTool(_UnityTool):
    """Plumbing bersama 4 tool write baru (temp script + Unity batchmode CLI).

    Sengaja kelas BARU (additive) supaya ``SceneAttachTool`` .. ``SceneDeleteTool``
    tidak tersentuh. Pola yang dipakai sama dengan tool ke-8..ke-12: script
    sementara di ``Assets/Editor/``, Unity batchmode, lalu script + ``.meta`` +
    folder temp dibersihkan lagi.
    """

    action_class: ActionClass = ActionClass.WORKSPACE_WRITE
    approval_mode: PolicyMode = PolicyMode.REQUIRE_APPROVAL

    #: Konstanta per tool (di-override subclass).
    script_name: str = ""
    execute_method: str = ""
    cli_timeout: int = 120
    log_name: str = "unity_cli.log"
    temp_prefix: str = "aether_unity_cli_"
    result_suffix: str = ".result.json"
    asset_suffix: str = ".unity"

    # -- errors / guards -------------------------------------------------
    def _error(self, reason: str, **extra: Any) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "status": "error",
            "tool": self.name,
            "reason": reason,
        }
        payload.update(extra)
        return payload

    @property
    def _short_name(self) -> str:
        return self.name.rsplit(".", 1)[-1]

    def _deny_reason(self, target: Path) -> str:
        """Return the deny reason for ``target`` or '' when it may be used."""
        root = self.bound_root
        try:
            rel = target.resolve().relative_to(root.resolve())
        except Exception:
            rel = target
        for part in [p.lower() for p in rel.parts[:-1]]:
            if part in _FORBIDDEN_DIR_PARTS:
                return (
                    f"'{part}/' adalah cache/temp/output Unity — {self._short_name} tidak "
                    "boleh menyentuhnya (hanya file di bawah Assets/)."
                )
        return ""

    def _check_asset(self, asset: Path, context: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Guard path (cache/temp + suffix + keberadaan file)."""
        reason = self._deny_reason(asset)
        if reason:
            return self._error(reason, **context)
        if asset.suffix.lower() != self.asset_suffix:
            return self._error(
                f"File '{asset.name}' bukan file {self.asset_suffix} — "
                f"{self._short_name} hanya menerima file {self.asset_suffix}.",
                **context,
            )
        if not asset.is_file():
            return self._error(f"File tidak ditemukan: {asset.as_posix()}", **context)
        return None

    def _resolve_editor(
        self, arguments: Dict[str, Any], context: Dict[str, Any]
    ) -> "tuple[Optional[Path], Optional[Dict[str, Any]]]":
        """Resolve ``editor_path`` (argumen atau config service) ke Unity.exe."""
        editor_raw = arguments.get("editor_path")
        editor_text = str(editor_raw).strip() if editor_raw is not None else ""
        if not editor_text:
            try:
                editor_text = str(self._service.editor_path or "").strip()
            except Exception:  # pragma: no cover - defensif
                editor_text = ""
        if not editor_text:
            return None, self._error(
                "editor_path wajib diisi dengan lokasi Unity.exe; Unity tidak dijalankan.",
                **context,
            )
        editor = Path(editor_text)
        if not editor.is_file():
            return None, self._error(
                f"editor_path tidak ditemukan: {editor_text} (butuh Unity.exe).", **context
            )
        if editor.name.lower() != "unity.exe":
            return None, self._error(
                f"editor_path harus menunjuk ke Unity.exe (dapat: '{editor.name}').", **context
            )
        return editor, None

    # -- shared plumbing -------------------------------------------------
    @staticmethod
    def _result_path_for(log_path: Path) -> Path:
        """Path file hasil JSON: nama log + '.result.json' (deterministik)."""
        return log_path.with_name(log_path.name + ".result.json")

    @staticmethod
    def _read_result(result_path: Path) -> Optional[Dict[str, Any]]:
        """Parse the JSON result written by the generated C# script (or None)."""
        try:
            if not result_path.is_file():
                return None
            parsed = json.loads(result_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 - dilaporkan sebagai "tidak ada hasil"
            return None
        return parsed if isinstance(parsed, dict) else None

    @staticmethod
    def _log_tail(log_path: Path, limit: int = 20) -> List[str]:
        """Last ``limit`` lines of the Unity ``-logFile`` ([] when missing)."""
        try:
            if not log_path.is_file():
                return []
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:  # noqa: BLE001 - best effort
            return []
        return [line[:300] for line in lines[-limit:]]

    @staticmethod
    def _license_hint(log_tail: List[str]) -> str:
        """Hint lisensi bila log Unity menyebut masalah licensing."""
        blob = " ".join(log_tail).lower()
        if "license" in blob or "licensing" in blob:
            return " Log Unity menyebut masalah lisensi (lihat log_tail)."
        return ""

    @staticmethod
    def _cleanup_script(script_file: Path, editor_dir: Path, created_dir: bool) -> None:
        """Hapus script sementara (+ ``.meta``) dan folder yang kita bikin."""
        meta = script_file.with_name(script_file.name + ".meta")
        for path in (script_file, meta):
            try:
                if path.is_file():
                    path.unlink()
            except Exception:  # pragma: no cover - best effort
                pass
        if not created_dir:
            return
        dir_meta = editor_dir.with_name(editor_dir.name + ".meta")
        try:
            if dir_meta.is_file():
                dir_meta.unlink()
        except Exception:  # pragma: no cover - best effort
            pass
        try:
            if editor_dir.is_dir() and not any(editor_dir.iterdir()):
                editor_dir.rmdir()
        except Exception:  # pragma: no cover - best effort
            pass

    @staticmethod
    def _cleanup_temp(temp_dir: Path) -> None:
        """Hapus folder temp (log Unity + file hasil JSON)."""
        try:
            shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception:  # pragma: no cover - best effort
            pass

    def _asset_arg(self, asset: Path) -> str:
        """Path aset relatif terhadap root project (argumen untuk script C#)."""
        root = self.bound_root
        try:
            return asset.resolve().relative_to(root.resolve()).as_posix()
        except Exception:
            return asset.resolve().as_posix()

    def _scene_objects(self, scene: Path) -> "tuple[Optional[List[Dict[str, Any]]], str]":
        """``game_objects`` dari ``scene_parse`` (atau None + alasan kegagalan)."""
        try:
            parsed = self._service.scene_parse(str(scene))
        except Exception as exc:  # noqa: BLE001 - dilaporkan, tidak di-raise
            return None, f"scene_parse gagal dipanggil: {type(exc).__name__}: {exc}"
        if not isinstance(parsed, dict) or parsed.get("status") != "ok":
            reason = parsed.get("reason") if isinstance(parsed, dict) else parsed
            return None, f"scene_parse tidak mengembalikan status ok ({reason})."
        objects = parsed.get("game_objects")
        if not isinstance(objects, list):
            return None, "scene_parse tidak mengembalikan daftar game_objects."
        return [item for item in objects if isinstance(item, dict)], ""

    def _matches(
        self, scene: Path, go_name: str
    ) -> "tuple[Optional[List[Dict[str, Any]]], str]":
        """Seluruh GameObject di ``scene`` yang namanya ``go_name``."""
        objects, failure = self._scene_objects(scene)
        if objects is None:
            return None, failure
        return [item for item in objects if str(item.get("name", "")).strip() == go_name], ""

    def _invoke_unity(
        self, *, editor: Path, script_builder: Any
    ) -> Dict[str, Any]:
        """Tulis script sementara, jalankan Unity batchmode, bersihkan lagi."""
        root = self.bound_root
        temp_dir = Path(tempfile.mkdtemp(prefix=self.temp_prefix))
        log_path = temp_dir / self.log_name
        result_path = self._result_path_for(log_path)

        editor_dir = root / "Assets" / "Editor"
        created_dir = not editor_dir.exists()
        try:
            editor_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001
            self._cleanup_temp(temp_dir)
            return {
                "setup_error": (
                    f"Gagal membuat folder Assets/Editor: {type(exc).__name__}: {exc}"
                )
            }

        script_file = editor_dir / self.script_name
        try:
            script_file.write_text(script_builder(result_path), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            self._cleanup_script(script_file, editor_dir, created_dir)
            self._cleanup_temp(temp_dir)
            return {
                "setup_error": (
                    f"Gagal menulis script sementara: {type(exc).__name__}: {exc}"
                )
            }

        command = [
            str(editor),
            "-batchmode",
            "-nographics",
            "-quit",
            "-projectPath",
            str(root),
            "-executeMethod",
            self.execute_method,
            "-logFile",
            str(log_path),
        ]
        returncode: Any = None
        result: Optional[Dict[str, Any]] = None
        log_tail: List[str] = []
        cli_error = ""
        try:
            try:
                completed = _run_unity_cli(command, self.cli_timeout)
                returncode = getattr(completed, "returncode", None)
            except Exception as exc:  # noqa: BLE001 - dilaporkan sebagai error tool
                if type(exc).__name__ == "TimeoutExpired":
                    cli_error = (
                        f"Unity CLI timeout setelah {self.cli_timeout} detik "
                        "(lihat log_tail)."
                    )
                else:
                    cli_error = (
                        f"Unity CLI gagal dijalankan: {type(exc).__name__}: {exc}"
                    )
            result = self._read_result(result_path)
            log_tail = self._log_tail(log_path)
        finally:
            self._cleanup_script(script_file, editor_dir, created_dir)
            self._cleanup_temp(temp_dir)

        return {
            "setup_error": "",
            "command": command,
            "returncode": returncode,
            "result": result,
            "log_tail": log_tail,
            "cli_error": cli_error,
        }

    def _outcome(
        self, run: Dict[str, Any], *, context: Dict[str, Any], status_reason: Any
    ) -> "tuple[str, Optional[Dict[str, Any]]]":
        """Terjemahkan hasil CLI/JSON Unity menjadi (status, payload error)."""
        log_tail = run.get("log_tail") or []
        hint = self._license_hint(log_tail)
        if run.get("cli_error"):
            return "", self._error(
                run["cli_error"] + hint,
                command=run["command"],
                returncode=run["returncode"],
                log_tail=log_tail,
                **context,
            )
        result = run.get("result")
        if not isinstance(result, dict):
            return "", self._error(
                "Unity tidak menulis file hasil JSON (lihat log_tail)." + hint,
                command=run["command"],
                returncode=run["returncode"],
                log_tail=log_tail,
                **context,
            )
        status = str(result.get("status") or "")
        if status != "ok":
            return status, self._error(
                status_reason(status, result) + hint,
                unity_status=status,
                unity_result=result,
                command=run["command"],
                returncode=run["returncode"],
                log_tail=log_tail,
                **context,
            )
        return status, None


# ---------------------------------------------------------------------------
# 13. scene_set_parent (WRITE: pindah 1 GameObject ke dalam parent lewat CLI)
# ---------------------------------------------------------------------------
#: Temporary C# Editor script dropped into ``Assets/Editor/`` (removed again).
_SET_PARENT_SCRIPT_NAME = "AetherTools_SetParent.cs"
#: Unity ``-executeMethod`` entry point of the temporary set-parent script.
_SET_PARENT_METHOD = "AetherTools_SetParent.SetParent"
#: Unity batchmode timeout in seconds.
_SET_PARENT_TIMEOUT = 120

#: Temporary C# Editor script for one set-parent run. Placeholders:
#: ``__RESULT__``, ``__SCENE__``, ``__OBJECT__``, ``__PARENT__``.
_SET_PARENT_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.scene_set_parent (deleted again).
using System;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_SetParent
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string ObjectName = @"__OBJECT__";
    private const string ParentName = @"__PARENT__";
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static string ObjectFileId(GameObject go)
    {
        try
        {
            string raw = GlobalObjectId.GetGlobalObjectIdSlow(go).ToString();
            string[] bits = raw.Split('-');
            if (bits.Length >= 2) { return bits[bits.Length - 2]; }
        }
        catch (Exception) { }
        return "";
    }

    public static void SetParent()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject go = GameObject.Find(ObjectName);
            if (go == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("game_object", Esc(ObjectName))));
                return;
            }

            GameObject parent = GameObject.Find(ParentName);
            if (parent == null)
            {
                WriteResult(Payload(
                    Field("status", "PARENT_NOT_FOUND"),
                    Field("game_object", Esc(ObjectName)),
                    Field("parent", Esc(ParentName))));
                return;
            }

            if (go == parent)
            {
                WriteResult(Payload(
                    Field("status", "SAME_OBJECT"),
                    Field("game_object", Esc(ObjectName)),
                    Field("parent", Esc(ParentName))));
                return;
            }

            if (parent.transform.IsChildOf(go.transform))
            {
                WriteResult(Payload(
                    Field("status", "CYCLE"),
                    Field("game_object", Esc(ObjectName)),
                    Field("parent", Esc(ParentName))));
                return;
            }

            string fileId = ObjectFileId(go);
            go.transform.SetParent(parent.transform, true);

            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            WriteResult(Payload(
                Field("status", "ok"),
                Field("game_object", Esc(ObjectName)),
                Field("parent", Esc(ParentName)),
                BoolField("saved", saved),
                Field("file_id", fileId)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_set_parent_script(
    result_path: str, scene_arg: str, go_name: str, parent_name: str
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_SetParent.cs``."""
    return (
        _SET_PARENT_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__OBJECT__", _verbatim(go_name))
        .replace("__PARENT__", _verbatim(parent_name))
    )


class SceneSetParentTool(_UnityCliWriteTool):
    name = NAMESPACE + "scene_set_parent"
    description = (
        "Move one GameObject under another GameObject in a Unity scene by driving the installed "
        "Unity Editor from the command line: a temporary Assets/Editor/AetherTools_SetParent.cs "
        "script is written (transform.SetParent(parent, true) + SaveScene), Unity runs in "
        "batchmode (-batchmode -nographics -quit -projectPath <workspace> -executeMethod "
        "AetherTools_SetParent.SetParent -logFile <temp log>, 120s timeout) and the script plus "
        "its .meta are removed again afterwards. Args: scene_path (.unity), game_object (exact "
        "m_Name), parent (exact m_Name of the new parent), editor_path (Unity.exe). Refuses "
        "Library/, Temp/, Build/, Obj/, paths outside the workspace, non-.unity scenes and a "
        "missing / non-Unity.exe editor_path. Unity statuses: ok, NOT_FOUND, PARENT_NOT_FOUND, "
        "SAME_OBJECT, CYCLE, ERROR. Afterwards the scene is re-read with scene_parse to verify "
        "the Transform m_Father really points at the parent Transform."
    )
    script_name = _SET_PARENT_SCRIPT_NAME
    execute_method = _SET_PARENT_METHOD
    cli_timeout = _SET_PARENT_TIMEOUT
    log_name = "unity_set_parent.log"
    temp_prefix = "aether_scene_set_parent_"
    asset_suffix = ".unity"
    input_schema = {
        "type": "object",
        "properties": {
            "scene_path": {
                "type": "string",
                "description": "Path of the .unity scene to edit (e.g. Assets/Scenes/SampleScene.unity).",
            },
            "game_object": {
                "type": "string",
                "description": "Exact m_Name of the GameObject to move (e.g. Player).",
            },
            "parent": {
                "type": "string",
                "description": "Exact m_Name of the new parent GameObject (e.g. Vehicles).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["scene_path", "game_object", "parent"],
    }

    @staticmethod
    def _status_reason(
        status: str, result: Dict[str, Any], go_name: str, parent_name: str
    ) -> str:
        if status == "NOT_FOUND":
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene (status Unity: NOT_FOUND)."
            )
        if status == "PARENT_NOT_FOUND":
            parent = str(result.get("parent") or parent_name)
            return (
                f"GameObject parent '{parent}' tidak ditemukan di scene "
                "(status Unity: PARENT_NOT_FOUND)."
            )
        if status == "SAME_OBJECT":
            return (
                f"GameObject '{go_name}' tidak bisa dijadikan parent dirinya sendiri "
                "(status Unity: SAME_OBJECT)."
            )
        if status == "CYCLE":
            return (
                f"Parent '{parent_name}' adalah turunan dari '{go_name}' — SetParent akan "
                "membuat siklus hierarki (status Unity: CYCLE)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    def _verify(
        self, scene: Path, go_name: str, parent_name: str
    ) -> "tuple[str, str, str]":
        """Verifikasi ``scene_parse``: '' berarti m_Father menunjuk Transform parent."""
        matches, failure = self._matches(scene, go_name)
        if matches is None:
            return f"scene_parse gagal verifikasi: {failure}", "", ""
        if not matches:
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene setelah Unity selesai "
                "(scene_parse).",
                "",
                "",
            )
        if len(matches) > 1:
            return (
                f"scene_parse menemukan {len(matches)} GameObject bernama '{go_name}' "
                "(duplikat).",
                "",
                "",
            )
        parents, failure = self._matches(scene, parent_name)
        if parents is None:
            return f"scene_parse gagal verifikasi parent: {failure}", "", ""
        if not parents:
            return (
                f"GameObject parent '{parent_name}' tidak ditemukan di scene setelah Unity "
                "selesai (scene_parse).",
                "",
                "",
            )
        if len(parents) > 1:
            return (
                f"scene_parse menemukan {len(parents)} GameObject bernama '{parent_name}' "
                "(duplikat).",
                "",
                "",
            )
        go_id = str(matches[0].get("file_id") or "")
        parent_id = str(parents[0].get("file_id") or "")
        _, father = _scene_transform_ref(scene, go_id)
        parent_transform, _ = _scene_transform_ref(scene, parent_id)
        if not parent_transform:
            return (
                f"Transform parent '{parent_name}' tidak ditemukan di scene (scene_parse).",
                go_id,
                parent_id,
            )
        if father != parent_transform:
            return (
                f"m_Father Transform '{go_name}' menunjuk fileID '{father or '?'}', bukan "
                f"Transform '{parent_name}' ({parent_transform}).",
                go_id,
                parent_id,
            )
        return "", go_id, parent_id

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        scene = self._resolve(arguments.get("scene_path"), argument="scene_path")
        go_name = arguments.get("game_object")
        if not isinstance(go_name, str) or not go_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'game_object' berupa string yang tidak kosong."
            )
        go_name = go_name.strip()
        parent_name = arguments.get("parent")
        if not isinstance(parent_name, str) or not parent_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'parent' berupa string yang tidak kosong."
            )
        parent_name = parent_name.strip()

        context: Dict[str, Any] = {
            "scene": scene.as_posix(),
            "game_object": go_name,
            "parent": parent_name,
        }

        failure_payload = self._check_asset(scene, context)
        if failure_payload is not None:
            return failure_payload
        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        if parent_name == go_name:
            return self._error(
                f"GameObject '{go_name}' tidak bisa dijadikan parent dirinya sendiri "
                "(status: SAME_OBJECT).",
                unity_status="SAME_OBJECT",
                **context,
            )

        # GameObject + parent WAJIB ada (dicek lewat scene_parse, read-only)
        matches, failure = self._matches(scene, go_name)
        if matches is None:
            return self._error(
                f"Tidak bisa memeriksa GameObject '{go_name}': {failure}", **context
            )
        if not matches:
            return self._error(
                f"GameObject '{go_name}' tidak ditemukan di scene "
                "(status: NOT_FOUND) — tidak ada yang dipindah.",
                unity_status="NOT_FOUND",
                **context,
            )
        parents, failure = self._matches(scene, parent_name)
        if parents is None:
            return self._error(
                f"Tidak bisa memeriksa parent '{parent_name}': {failure}", **context
            )
        if not parents:
            return self._error(
                f"GameObject parent '{parent_name}' tidak ditemukan di scene "
                "(status: PARENT_NOT_FOUND) — tidak ada yang dipindah.",
                unity_status="PARENT_NOT_FOUND",
                **context,
            )

        scene_arg = self._asset_arg(scene)
        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_set_parent_script(
                str(result_path), scene_arg, go_name, parent_name
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(st, res, go_name, parent_name),
        )
        if error_payload is not None:
            return error_payload

        failure, go_id, parent_id = self._verify(scene, go_name, parent_name)
        if failure:
            return self._error(
                f"Verifikasi scene_parse gagal: {failure}",
                unity_status=status,
                unity_result=run.get("result"),
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "game_object": go_name,
            "parent": parent_name,
            "file_id": go_id or str((run.get("result") or {}).get("file_id") or ""),
            "parent_file_id": parent_id,
            "parented": True,
            "unity_status": status,
            "unity_result": run.get("result"),
            "scene_parse_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


# ---------------------------------------------------------------------------
# 14. scene_set_tag (WRITE: pasang tag (harus ada di TagManager) lewat CLI)
# ---------------------------------------------------------------------------
_SET_TAG_SCRIPT_NAME = "AetherTools_SetTag.cs"
_SET_TAG_METHOD = "AetherTools_SetTag.SetTag"
_SET_TAG_TIMEOUT = 120

_SET_TAG_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.scene_set_tag (deleted again).
using System;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_SetTag
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string ObjectName = @"__OBJECT__";
    private const string TagName = @"__TAG__";
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static string ObjectFileId(GameObject go)
    {
        try
        {
            string raw = GlobalObjectId.GetGlobalObjectIdSlow(go).ToString();
            string[] bits = raw.Split('-');
            if (bits.Length >= 2) { return bits[bits.Length - 2]; }
        }
        catch (Exception) { }
        return "";
    }

    private static bool TagExistsInTagManager(string tag)
    {
        UnityEngine.Object[] assets =
            AssetDatabase.LoadAllAssetsAtPath("ProjectSettings/TagManager.asset");
        if (assets == null || assets.Length == 0) { return false; }
        SerializedObject manager = new SerializedObject(assets[0]);
        SerializedProperty tags = manager.FindProperty("tags");
        if (tags == null || !tags.isArray) { return false; }
        for (int i = 0; i < tags.arraySize; i++)
        {
            SerializedProperty entry = tags.GetArrayElementAtIndex(i);
            if (entry != null && entry.stringValue == tag) { return true; }
        }
        return false;
    }

    public static void SetTag()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject go = GameObject.Find(ObjectName);
            if (go == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("game_object", Esc(ObjectName)),
                    Field("tag", Esc(TagName))));
                return;
            }

            if (!TagExistsInTagManager(TagName))
            {
                WriteResult(Payload(
                    Field("status", "TAG_NOT_FOUND"),
                    Field("game_object", Esc(ObjectName)),
                    Field("tag", Esc(TagName))));
                return;
            }

            string fileId = ObjectFileId(go);
            bool changed = go.tag != TagName;
            go.tag = TagName;

            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            WriteResult(Payload(
                Field("status", "ok"),
                Field("game_object", Esc(ObjectName)),
                Field("tag", Esc(TagName)),
                BoolField("changed", changed),
                BoolField("saved", saved),
                Field("file_id", fileId)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_set_tag_script(
    result_path: str, scene_arg: str, go_name: str, tag_name: str
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_SetTag.cs``."""
    return (
        _SET_TAG_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__OBJECT__", _verbatim(go_name))
        .replace("__TAG__", _verbatim(tag_name))
    )


class SceneSetTagTool(_UnityCliWriteTool):
    name = NAMESPACE + "scene_set_tag"
    description = (
        "Assign a tag to one GameObject in a Unity scene by driving the installed Unity Editor "
        "from the command line: a temporary Assets/Editor/AetherTools_SetTag.cs script is "
        "written (checks ProjectSettings/TagManager.asset, sets go.tag and SaveScene), Unity "
        "runs in batchmode (-batchmode -nographics -quit -projectPath <workspace> "
        "-executeMethod AetherTools_SetTag.SetTag -logFile <temp log>, 120s timeout) and the "
        "script plus its .meta are removed again afterwards. The tag MUST already exist in the "
        "project TagManager; otherwise Unity answers TAG_NOT_FOUND and nothing is written. "
        "Unity statuses: ok, NOT_FOUND, TAG_NOT_FOUND, ERROR. Afterwards the scene is re-read "
        "with scene_parse to verify m_TagString really equals the requested tag."
    )
    script_name = _SET_TAG_SCRIPT_NAME
    execute_method = _SET_TAG_METHOD
    cli_timeout = _SET_TAG_TIMEOUT
    log_name = "unity_set_tag.log"
    temp_prefix = "aether_scene_set_tag_"
    asset_suffix = ".unity"
    input_schema = {
        "type": "object",
        "properties": {
            "scene_path": {
                "type": "string",
                "description": "Path of the .unity scene to edit (e.g. Assets/Scenes/SampleScene.unity).",
            },
            "game_object": {
                "type": "string",
                "description": "Exact m_Name of the target GameObject (e.g. Player).",
            },
            "tag": {
                "type": "string",
                "description": "Tag that already exists in ProjectSettings/TagManager.asset (e.g. Player).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["scene_path", "game_object", "tag"],
    }

    @staticmethod
    def _status_reason(
        status: str, result: Dict[str, Any], go_name: str, tag_name: str
    ) -> str:
        if status == "NOT_FOUND":
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene (status Unity: NOT_FOUND)."
            )
        if status == "TAG_NOT_FOUND":
            tag = str(result.get("tag") or tag_name)
            return (
                f"Tag '{tag}' belum ada di TagManager (ProjectSettings/TagManager.asset) — "
                "tambahkan dulu tag-nya, baru jalankan lagi (status Unity: TAG_NOT_FOUND)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    def _verify(self, scene: Path, go_name: str, tag_name: str) -> "tuple[str, str]":
        """Verifikasi ``scene_parse``: '' berarti m_TagString == ``tag_name``."""
        matches, failure = self._matches(scene, go_name)
        if matches is None:
            return f"scene_parse gagal verifikasi: {failure}", ""
        if not matches:
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene setelah Unity selesai "
                "(scene_parse).",
                "",
            )
        if len(matches) > 1:
            return (
                f"scene_parse menemukan {len(matches)} GameObject bernama '{go_name}' "
                "(duplikat).",
                "",
            )
        file_id = str(matches[0].get("file_id") or "")
        current = _scene_go_tag(scene, file_id)
        if not current:
            return (
                f"m_TagString GameObject '{go_name}' tidak bisa dibaca dari scene (scene_parse).",
                file_id,
            )
        if current != tag_name:
            return (
                f"m_TagString GameObject '{go_name}' masih '{current}', bukan '{tag_name}'.",
                file_id,
            )
        return "", file_id

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        scene = self._resolve(arguments.get("scene_path"), argument="scene_path")
        go_name = arguments.get("game_object")
        if not isinstance(go_name, str) or not go_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'game_object' berupa string yang tidak kosong."
            )
        go_name = go_name.strip()
        tag_name = arguments.get("tag")
        if not isinstance(tag_name, str) or not tag_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'tag' berupa string yang tidak kosong."
            )
        tag_name = tag_name.strip()

        context: Dict[str, Any] = {
            "scene": scene.as_posix(),
            "game_object": go_name,
            "tag": tag_name,
        }

        failure_payload = self._check_asset(scene, context)
        if failure_payload is not None:
            return failure_payload
        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        matches, failure = self._matches(scene, go_name)
        if matches is None:
            return self._error(
                f"Tidak bisa memeriksa GameObject '{go_name}': {failure}", **context
            )
        if not matches:
            return self._error(
                f"GameObject '{go_name}' tidak ditemukan di scene "
                "(status: NOT_FOUND) — tidak ada tag yang dipasang.",
                unity_status="NOT_FOUND",
                **context,
            )

        scene_arg = self._asset_arg(scene)
        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_set_tag_script(
                str(result_path), scene_arg, go_name, tag_name
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(st, res, go_name, tag_name),
        )
        if error_payload is not None:
            return error_payload

        failure, file_id = self._verify(scene, go_name, tag_name)
        if failure:
            return self._error(
                f"Verifikasi scene_parse gagal: {failure}",
                unity_status=status,
                unity_result=run.get("result"),
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "game_object": go_name,
            "tag": tag_name,
            "file_id": file_id or str((run.get("result") or {}).get("file_id") or ""),
            "tagged": True,
            "changed": bool((run.get("result") or {}).get("changed", True)),
            "unity_status": status,
            "unity_result": run.get("result"),
            "scene_parse_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


# ---------------------------------------------------------------------------
# 15. scene_add_component (WRITE: AddComponent bawaan Unity lewat CLI)
# ---------------------------------------------------------------------------
_ADD_COMPONENT_SCRIPT_NAME = "AetherTools_AddComponent.cs"
_ADD_COMPONENT_METHOD = "AetherTools_AddComponent.AddComponent"
_ADD_COMPONENT_TIMEOUT = 120

_ADD_COMPONENT_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.scene_add_component (deleted again).
using System;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_AddComponent
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string ObjectName = @"__OBJECT__";
    private const string ComponentName = @"__COMPONENT__";
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static string ObjectFileId(GameObject go)
    {
        try
        {
            string raw = GlobalObjectId.GetGlobalObjectIdSlow(go).ToString();
            string[] bits = raw.Split('-');
            if (bits.Length >= 2) { return bits[bits.Length - 2]; }
        }
        catch (Exception) { }
        return "";
    }

    private static Type ResolveComponent(string name)
    {
        if (name == "Rigidbody") { return typeof(Rigidbody); }
        if (name == "BoxCollider") { return typeof(BoxCollider); }
        if (name == "SphereCollider") { return typeof(SphereCollider); }
        if (name == "CapsuleCollider") { return typeof(CapsuleCollider); }
        if (name == "AudioSource") { return typeof(AudioSource); }
        return null;
    }

    public static void AddComponent()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject go = GameObject.Find(ObjectName);
            if (go == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("game_object", Esc(ObjectName)),
                    Field("component", Esc(ComponentName))));
                return;
            }

            Type type = ResolveComponent(ComponentName);
            if (type == null)
            {
                WriteResult(Payload(
                    Field("status", "UNKNOWN_TYPE"),
                    Field("game_object", Esc(ObjectName)),
                    Field("component", Esc(ComponentName))));
                return;
            }

            if (go.GetComponent(type) != null)
            {
                WriteResult(Payload(
                    Field("status", "ALREADY_EXISTS"),
                    Field("game_object", Esc(ObjectName)),
                    Field("component", Esc(ComponentName))));
                return;
            }

            string fileId = ObjectFileId(go);
            Component added = go.AddComponent(type);
            if (added == null)
            {
                WriteResult(Payload(
                    Field("status", "ERROR"),
                    Field("reason", Esc("AddComponent mengembalikan null")),
                    Field("game_object", Esc(ObjectName)),
                    Field("component", Esc(ComponentName))));
                return;
            }

            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            WriteResult(Payload(
                Field("status", "ok"),
                Field("game_object", Esc(ObjectName)),
                Field("component", Esc(ComponentName)),
                BoolField("added", true),
                BoolField("saved", saved),
                Field("file_id", fileId)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_add_component_script(
    result_path: str, scene_arg: str, go_name: str, component_name: str
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_AddComponent.cs``."""
    return (
        _ADD_COMPONENT_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__OBJECT__", _verbatim(go_name))
        .replace("__COMPONENT__", _verbatim(component_name))
    )


class SceneAddComponentTool(_UnityCliWriteTool):
    name = NAMESPACE + "scene_add_component"
    description = (
        "Attach one built-in Unity component to a GameObject by driving the installed Unity "
        "Editor from the command line: a temporary Assets/Editor/AetherTools_AddComponent.cs "
        "script is written (AddComponent via typeof), Unity runs in batchmode (-batchmode "
        "-nographics -quit -projectPath <workspace> -executeMethod "
        "AetherTools_AddComponent.AddComponent -logFile <temp log>, 120s timeout) and the "
        "script plus its .meta are removed again afterwards. Allowed components: Rigidbody, "
        "BoxCollider, SphereCollider, CapsuleCollider, AudioSource. When the GameObject already "
        "has that component nothing is added and ALREADY_EXISTS is answered. Unity statuses: "
        "ok, NOT_FOUND, ALREADY_EXISTS, UNKNOWN_TYPE, ERROR. Afterwards the scene is re-read "
        "with scene_parse to verify the component list really contains the component."
    )
    script_name = _ADD_COMPONENT_SCRIPT_NAME
    execute_method = _ADD_COMPONENT_METHOD
    cli_timeout = _ADD_COMPONENT_TIMEOUT
    log_name = "unity_add_component.log"
    temp_prefix = "aether_scene_add_component_"
    asset_suffix = ".unity"
    input_schema = {
        "type": "object",
        "properties": {
            "scene_path": {
                "type": "string",
                "description": "Path of the .unity scene to edit (e.g. Assets/Scenes/SampleScene.unity).",
            },
            "game_object": {
                "type": "string",
                "description": "Exact m_Name of the target GameObject (e.g. Player).",
            },
            "component": {
                "type": "string",
                "description": (
                    "Built-in component to add: Rigidbody | BoxCollider | SphereCollider | "
                    "CapsuleCollider | AudioSource."
                ),
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["scene_path", "game_object", "component"],
    }

    @staticmethod
    def _status_reason(
        status: str, result: Dict[str, Any], go_name: str, component_name: str
    ) -> str:
        if status == "NOT_FOUND":
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene (status Unity: NOT_FOUND)."
            )
        if status == "ALREADY_EXISTS":
            return (
                f"Komponen '{component_name}' sudah ada di GameObject '{go_name}' — tidak "
                "ditambahkan dua kali (status Unity: ALREADY_EXISTS)."
            )
        if status == "UNKNOWN_TYPE":
            kind = str(result.get("component") or component_name)
            return (
                f"Komponen '{kind}' tidak dikenal Unity (status Unity: UNKNOWN_TYPE) — "
                f"didukung: {', '.join(ADDABLE_COMPONENTS)}."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    def _verify(self, scene: Path, go_name: str, component_name: str) -> "tuple[str, str]":
        """Verifikasi ``scene_parse``: '' berarti komponen ada di GameObject."""
        matches, failure = self._matches(scene, go_name)
        if matches is None:
            return f"scene_parse gagal verifikasi: {failure}", ""
        if not matches:
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene setelah Unity selesai "
                "(scene_parse).",
                "",
            )
        if len(matches) > 1:
            return (
                f"scene_parse menemukan {len(matches)} GameObject bernama '{go_name}' "
                "(duplikat).",
                "",
            )
        item = matches[0]
        file_id = str(item.get("file_id") or "")
        labels = item.get("components")
        labels = [str(label).strip() for label in labels] if isinstance(labels, list) else []
        if component_name not in labels:
            return (
                f"komponen '{component_name}' tidak ada di daftar komponen GameObject "
                f"'{go_name}' ({labels!r}) menurut scene_parse.",
                file_id,
            )
        return "", file_id

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        scene = self._resolve(arguments.get("scene_path"), argument="scene_path")
        go_name = arguments.get("game_object")
        if not isinstance(go_name, str) or not go_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'game_object' berupa string yang tidak kosong."
            )
        go_name = go_name.strip()
        component_name = arguments.get("component")
        if not isinstance(component_name, str) or not component_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'component' berupa string yang tidak kosong."
            )
        component_name = component_name.strip()

        context: Dict[str, Any] = {
            "scene": scene.as_posix(),
            "game_object": go_name,
            "component": component_name,
        }

        failure_payload = self._check_asset(scene, context)
        if failure_payload is not None:
            return failure_payload
        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        if component_name not in ADDABLE_COMPONENTS:
            return self._error(
                f"Komponen '{component_name}' tidak didukung {self._short_name} — "
                f"hanya: {', '.join(ADDABLE_COMPONENTS)} (status: UNKNOWN_TYPE).",
                unity_status="UNKNOWN_TYPE",
                **context,
            )

        matches, failure = self._matches(scene, go_name)
        if matches is None:
            return self._error(
                f"Tidak bisa memeriksa GameObject '{go_name}': {failure}", **context
            )
        if not matches:
            return self._error(
                f"GameObject '{go_name}' tidak ditemukan di scene "
                "(status: NOT_FOUND) — tidak ada komponen yang ditambahkan.",
                unity_status="NOT_FOUND",
                **context,
            )
        existing = matches[0].get("components")
        existing = [str(label).strip() for label in existing] if isinstance(existing, list) else []
        if component_name in existing:
            return self._error(
                f"Komponen '{component_name}' sudah ada di GameObject '{go_name}' — tidak "
                "ditambahkan dua kali (status: ALREADY_EXISTS).",
                unity_status="ALREADY_EXISTS",
                **context,
            )

        scene_arg = self._asset_arg(scene)
        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_add_component_script(
                str(result_path), scene_arg, go_name, component_name
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(st, res, go_name, component_name),
        )
        if error_payload is not None:
            return error_payload

        failure, file_id = self._verify(scene, go_name, component_name)
        if failure:
            return self._error(
                f"Verifikasi scene_parse gagal: {failure}",
                unity_status=status,
                unity_result=run.get("result"),
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "game_object": go_name,
            "component": component_name,
            "file_id": file_id or str((run.get("result") or {}).get("file_id") or ""),
            "added": True,
            "unity_status": status,
            "unity_result": run.get("result"),
            "scene_parse_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


# ---------------------------------------------------------------------------
# 16. prefab_set_field (WRITE: ubah 1 field .prefab lewat PrefabUtility + CLI)
# ---------------------------------------------------------------------------
_PREFAB_SET_FIELD_SCRIPT_NAME = "AetherTools_PrefabSetField.cs"
_PREFAB_SET_FIELD_METHOD = "AetherTools_PrefabSetField.SetField"
_PREFAB_SET_FIELD_TIMEOUT = 120

_PREFAB_SET_FIELD_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.prefab_set_field (deleted again).
using System;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEngine;

public static class AetherTools_PrefabSetField
{
    private const string ResultPath = @"__RESULT__";
    private const string PrefabPath = @"__PREFAB__";
    private const string ObjectName = @"__OBJECT__";
    private const string ComponentName = @"__COMPONENT__";
    private const string FieldName = @"__FIELD__";
    private const string ValueText = @"__VALUE__";
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static GameObject FindInPrefab(GameObject root, string name)
    {
        if (root == null) { return null; }
        if (root.name == name) { return root; }
        foreach (Transform child in root.GetComponentsInChildren<Transform>(true))
        {
            if (child != null && child.gameObject != null && child.name == name)
            {
                return child.gameObject;
            }
        }
        return null;
    }

    private static bool ApplyValue(SerializedProperty property, string raw, out string problem)
    {
        problem = "";
        if (property.propertyType == SerializedPropertyType.Float)
        {
            float parsed;
            if (!float.TryParse(raw, NumberStyles.Float, CultureInfo.InvariantCulture, out parsed))
            {
                problem = "bukan angka float";
                return false;
            }
            property.floatValue = parsed;
            return true;
        }
        if (property.propertyType == SerializedPropertyType.Integer)
        {
            int parsed;
            if (!int.TryParse(raw, NumberStyles.Integer, CultureInfo.InvariantCulture, out parsed))
            {
                problem = "bukan angka integer";
                return false;
            }
            property.intValue = parsed;
            return true;
        }
        if (property.propertyType == SerializedPropertyType.Boolean)
        {
            property.boolValue = raw == "1" || raw.Equals("true", StringComparison.OrdinalIgnoreCase);
            return true;
        }
        if (property.propertyType == SerializedPropertyType.String)
        {
            property.stringValue = raw;
            return true;
        }
        problem = property.propertyType.ToString();
        return false;
    }

    public static void SetField()
    {
        GameObject root = null;
        try
        {
            root = PrefabUtility.LoadPrefabContents(PrefabPath);
            if (root == null)
            {
                WriteResult(Payload(
                    Field("status", "PREFAB_NOT_FOUND"),
                    Field("prefab", Esc(PrefabPath))));
                return;
            }

            GameObject target = ObjectName == "" ? root : FindInPrefab(root, ObjectName);
            if (target == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("prefab", Esc(PrefabPath)),
                    Field("game_object", Esc(ObjectName))));
                PrefabUtility.UnloadPrefabContents(root);
                root = null;
                return;
            }
            string targetName = target.name;

            Component found = null;
            SerializedObject foundObject = null;
            string unsupported = "";
            foreach (Component component in target.GetComponents<Component>())
            {
                if (component == null) { continue; }
                string typeName = component.GetType().Name;
                if (ComponentName != "" && typeName != ComponentName) { continue; }
                SerializedObject candidate = new SerializedObject(component);
                SerializedProperty property = candidate.FindProperty(FieldName);
                if (property == null) { continue; }
                string problem;
                if (!ApplyValue(property, ValueText, out problem))
                {
                    unsupported = typeName + ":" + problem;
                    break;
                }
                found = component;
                foundObject = candidate;
                break;
            }

            if (unsupported != "")
            {
                WriteResult(Payload(
                    Field("status", "UNSUPPORTED_TYPE"),
                    Field("prefab", Esc(PrefabPath)),
                    Field("field", Esc(FieldName)),
                    Field("type", Esc(unsupported))));
                PrefabUtility.UnloadPrefabContents(root);
                root = null;
                return;
            }

            if (found == null || foundObject == null)
            {
                WriteResult(Payload(
                    Field("status", "FIELD_NOT_FOUND"),
                    Field("prefab", Esc(PrefabPath)),
                    Field("game_object", Esc(targetName)),
                    Field("component", Esc(ComponentName)),
                    Field("field", Esc(FieldName))));
                PrefabUtility.UnloadPrefabContents(root);
                root = null;
                return;
            }

            string appliedComponent = found.GetType().Name;
            foundObject.ApplyModifiedPropertiesWithoutUndo();

            PrefabUtility.SaveAsPrefabAsset(root, PrefabPath);
            PrefabUtility.UnloadPrefabContents(root);
            root = null;
            AssetDatabase.SaveAssets();

            WriteResult(Payload(
                Field("status", "ok"),
                Field("prefab", Esc(PrefabPath)),
                Field("game_object", Esc(targetName)),
                Field("component", Esc(appliedComponent)),
                Field("field", Esc(FieldName)),
                Field("value", Esc(ValueText))));
        }
        catch (Exception ex)
        {
            if (root != null)
            {
                try { PrefabUtility.UnloadPrefabContents(root); }
                catch (Exception) { }
            }
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_prefab_set_field_script(
    result_path: str,
    prefab_arg: str,
    object_name: str,
    component_name: str,
    field_name: str,
    value_text: str,
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_PrefabSetField.cs``."""
    return (
        _PREFAB_SET_FIELD_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__PREFAB__", _verbatim(prefab_arg))
        .replace("__OBJECT__", _verbatim(object_name))
        .replace("__COMPONENT__", _verbatim(component_name))
        .replace("__FIELD__", _verbatim(field_name))
        .replace("__VALUE__", _verbatim(value_text))
    )


class PrefabSetFieldTool(_UnityCliWriteTool):
    name = NAMESPACE + "prefab_set_field"
    description = (
        "Change ONE serialized field of a Unity ``.prefab`` by driving the installed Unity "
        "Editor from the command line: a temporary Assets/Editor/AetherTools_PrefabSetField.cs "
        "script is written (PrefabUtility.LoadPrefabContents -> SerializedObject/"
        "FindProperty -> ApplyModifiedPropertiesWithoutUndo -> SaveAsPrefabAsset -> "
        "UnloadPrefabContents), Unity runs in batchmode (-batchmode -nographics -quit "
        "-projectPath <workspace> -executeMethod AetherTools_PrefabSetField.SetField -logFile "
        "<temp log>, 120s timeout) and the script plus its .meta are removed again afterwards. "
        "The prefab YAML is NEVER edited by hand. Args: prefab_path (.prefab), field "
        "(serialized property name, e.g. speed), value (number / boolean / string), optional "
        "game_object (default: prefab root) and component (type name, default: search every "
        "component). Unity statuses: ok, PREFAB_NOT_FOUND, NOT_FOUND, FIELD_NOT_FOUND, "
        "UNSUPPORTED_TYPE, ERROR. Afterwards the .prefab is re-read (read-only) to verify the "
        "field really holds the requested value."
    )
    script_name = _PREFAB_SET_FIELD_SCRIPT_NAME
    execute_method = _PREFAB_SET_FIELD_METHOD
    cli_timeout = _PREFAB_SET_FIELD_TIMEOUT
    log_name = "unity_prefab_set_field.log"
    temp_prefix = "aether_prefab_set_field_"
    asset_suffix = ".prefab"
    input_schema = {
        "type": "object",
        "properties": {
            "prefab_path": {
                "type": "string",
                "description": "Path of the .prefab to edit (e.g. Assets/Prefabs/Player.prefab).",
            },
            "field": {
                "type": "string",
                "description": "Serialized field / property name to change (e.g. speed).",
            },
            "value": {
                "type": ["number", "string", "boolean"],
                "description": "New value for the field (e.g. 8).",
            },
            "game_object": {
                "type": "string",
                "description": "Optional name of a GameObject inside the prefab (default: prefab root).",
            },
            "component": {
                "type": "string",
                "description": "Optional component type name owning the field (e.g. PlayerMove).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["prefab_path", "field", "value"],
    }

    @staticmethod
    def _status_reason(
        status: str, result: Dict[str, Any], field_name: str, prefab_name: str
    ) -> str:
        if status == "PREFAB_NOT_FOUND":
            return (
                f"Prefab '{prefab_name}' tidak bisa dibuka Unity "
                "(status Unity: PREFAB_NOT_FOUND)."
            )
        if status == "NOT_FOUND":
            return (
                f"GameObject '{result.get('game_object') or '?'}' tidak ditemukan di dalam "
                f"prefab '{prefab_name}' (status Unity: NOT_FOUND)."
            )
        if status == "FIELD_NOT_FOUND":
            component = str(result.get("component") or "")
            scope = f" pada komponen '{component}'" if component else ""
            return (
                f"Field '{field_name}' tidak ditemukan{scope} (status Unity: FIELD_NOT_FOUND) — "
                "periksa nama property serialized-nya."
            )
        if status == "UNSUPPORTED_TYPE":
            kind = str(result.get("type") or "?")
            return (
                f"Tipe property '{field_name}' tidak didukung ({kind}) — hanya float, integer, "
                "boolean, dan string (status Unity: UNSUPPORTED_TYPE)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    def _verify(self, prefab: Path, field_name: str, expected: str) -> str:
        """Verifikasi read-only: nilai field di .prefab sudah sesuai (never writes)."""
        try:
            text = prefab.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001 - dilaporkan, tidak di-raise
            return f"Tidak bisa membaca prefab untuk verifikasi: {type(exc).__name__}: {exc}"
        values = _prefab_field_values(text, field_name)
        if not values:
            return (
                f"field '{field_name}' tidak ditemukan di {prefab.name} setelah Unity selesai "
                "(verifikasi YAML read-only)."
            )
        if not _value_matches(values, expected):
            return (
                f"nilai field '{field_name}' di {prefab.name} masih {values!r}, bukan "
                f"{expected!r}."
            )
        return ""

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        prefab = self._resolve(arguments.get("prefab_path"), argument="prefab_path")
        field_name = arguments.get("field")
        if not isinstance(field_name, str) or not field_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'field' berupa string yang tidak kosong."
            )
        field_name = field_name.strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", field_name):
            return self._error(
                f"Argumen 'field' harus berupa nama field sederhana (huruf/angka/underscore), "
                f"dapat: {field_name!r}.",
                prefab=prefab.as_posix(),
                field=field_name,
            )
        value_text, failure = _scalar_text(arguments.get("value"))
        context: Dict[str, Any] = {
            "prefab": prefab.as_posix(),
            "field": field_name,
        }
        if failure:
            return self._error(f"Argumen 'value' tidak valid: {failure}", **context)
        context["value"] = value_text

        raw_component = arguments.get("component")
        component_name = raw_component.strip() if isinstance(raw_component, str) else ""
        raw_object = arguments.get("game_object")
        object_name = raw_object.strip() if isinstance(raw_object, str) else ""
        if component_name:
            context["component"] = component_name
        if object_name:
            context["game_object"] = object_name

        failure_payload = self._check_asset(prefab, context)
        if failure_payload is not None:
            return failure_payload
        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        prefab_arg = self._asset_arg(prefab)
        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_prefab_set_field_script(
                str(result_path),
                prefab_arg,
                object_name,
                component_name,
                field_name,
                value_text,
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(
                st, res, field_name, prefab.name
            ),
        )
        if error_payload is not None:
            return error_payload

        failure_text = self._verify(prefab, field_name, value_text)
        if failure_text:
            return self._error(
                f"Verifikasi prefab gagal: {failure_text}",
                unity_status=status,
                unity_result=run.get("result"),
                log_tail=run.get("log_tail") or [],
                **context,
            )

        result = run.get("result") or {}
        return {
            "status": "ok",
            "tool": self.name,
            "prefab": prefab.as_posix(),
            "game_object": str(result.get("game_object") or object_name),
            "component": str(result.get("component") or component_name),
            "field": field_name,
            "value": value_text,
            "field_set": True,
            "unity_status": status,
            "unity_result": result,
            "prefab_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


# ---------------------------------------------------------------------------
# 17..24 shared plumbing (ADDITIVE — 16 tool lama tidak disentuh)
# ---------------------------------------------------------------------------
#: Scene default untuk tool yang hanya menerima nama GameObject di scene.
DEFAULT_SCENE_REL = "Assets/Scenes/SampleScene.unity"
#: Ekstensi model 3D yang boleh dijadikan sumber ``prefab_create_from_fbx``.
MODEL_SUFFIXES = (".fbx", ".obj", ".gltf", ".glb", ".dae")
#: ParticleSystem shape yang didukung ``particle_set``.
PARTICLE_SHAPES = ("Cone", "Sphere")


def _hex_color(value: Any) -> "tuple[tuple[float, float, float, float], str]":
    """``'#RRGGBB'`` / ``'#RRGGBBAA'`` -> ``((r, g, b, a), '')`` (komponen 0..1)."""
    base = (1.0, 1.0, 1.0, 1.0)
    if not isinstance(value, str) or not value.strip():
        return base, "argumen 'color' wajib diisi hex seperti '#FF4500'."
    text = value.strip()
    if text.startswith("#"):
        text = text[1:]
    if len(text) not in (6, 8):
        return base, (
            f"warna '{value}' harus hex 6 digit ('#FF4500') atau 8 digit ('#FF4500FF')."
        )
    try:
        channels = [int(text[i : i + 2], 16) / 255.0 for i in range(0, len(text), 2)]
    except Exception:  # noqa: BLE001 - dilaporkan sebagai validasi argumen
        return base, f"warna '{value}' bukan hex yang valid."
    if len(channels) == 3:
        channels.append(1.0)
    return (channels[0], channels[1], channels[2], channels[3]), ""


def _color_literal(color: "tuple[float, float, float, float]") -> str:
    """``r, g, b, a`` C# float literals untuk ``new Color(...)``."""
    return ", ".join(_cs_float(item) for item in color)


def _asset_guid(asset: Path) -> str:
    """GUID aset dari ``<asset>.meta`` ('' bila ``.meta`` / guid tidak ada)."""
    meta = asset.with_name(asset.name + ".meta")
    try:
        text = meta.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - best effort
        return ""
    match = _META_GUID_RE.search(text)
    return match.group(1) if match else ""


def _scene_component_doc(asset: Path, go_file_id: str, doc_key: str) -> str:
    """Body dokumen ``doc_key`` (mis. ``'AudioSource:'``) milik GameObject ``go_file_id``."""
    if not go_file_id:
        return ""
    try:
        text = asset.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - best effort
        return ""
    docs = list(_SCENE_DOC_RE.finditer(text))
    for index, match in enumerate(docs):
        start = match.end()
        end = docs[index + 1].start() if index + 1 < len(docs) else len(text)
        body = text[start:end]
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        if not lines or lines[0] != doc_key + ":":
            continue
        ref = _SCENE_GO_REF_RE.search(body)
        if ref is not None and ref.group(1) == go_file_id:
            return body
    return ""


def _doc_number(doc: str, key: str) -> Optional[float]:
    """Nilai numerik field ``key`` (``Key:`` atau ``m_Key:``) dalam dokumen komponen."""
    if not doc:
        return None
    match = re.search(
        r"^[ \t]*(?:m_)?" + re.escape(key) + r":[ \t]*([-0-9.eE+]+)[ \t]*$", doc, re.M
    )
    if match is None:
        return None
    try:
        return float(match.group(1))
    except Exception:  # noqa: BLE001 - bukan angka
        return None


def _scene_name_candidates(root: Path, scene_name: str) -> List[Path]:
    """Semua ``<scene_name>.unity`` di bawah ``Assets/`` (sorted, dedup)."""
    assets = root / "Assets"
    if not assets.is_dir():
        return []
    wanted = scene_name.lower()
    try:
        found = sorted(
            path for path in assets.rglob("*.unity") if path.stem.lower() == wanted
        )
    except Exception:  # noqa: BLE001 - best effort
        return []
    return found


class _UnityCliAssetTool(_UnityCliWriteTool):
    """Plumbing tambahan tool ke-17..ke-24 (subclass BARU, additive).

    Menambah guard scene, resolusi scene lewat nama file, dan verifikasi
    read-only dari YAML scene (dokumen komponen). Tidak mengubah apa pun yang
    dipakai 16 tool lama.
    """

    # -- CLI hints -------------------------------------------------------
    @staticmethod
    def _license_hint(log_tail: List[str]) -> str:
        """Hint lisensi (warisan base lama) + hint Unity Editor masih terbuka."""
        hint = _UnityCliWriteTool._license_hint(log_tail)
        blob = " ".join(str(line) for line in log_tail).lower()
        for marker in (
            "handleprojectalreadyopen",
            "already open",
            "another unity instance",
            "multiple unity instances",
        ):
            if marker in blob:
                hint += (
                    " Unity Editor sepertinya masih terbuka untuk project ini — tutup dulu "
                    "sebelum menjalankan CLI (HandleProjectAlreadyOpen)."
                )
                break
        return hint

    # -- guards ----------------------------------------------------------
    def _check_scene(self, scene: Path, context: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Guard path scene (cache/temp + suffix ``.unity`` + keberadaan file)."""
        reason = self._deny_reason(scene)
        if reason:
            return self._error(reason, **context)
        if scene.suffix.lower() != ".unity":
            return self._error(
                f"File '{scene.name}' bukan file .unity — {self._short_name} hanya menerima "
                "scene .unity.",
                **context,
            )
        if not scene.is_file():
            return self._error(f"Scene tidak ditemukan: {scene.as_posix()}", **context)
        return None

    def _check_asset_file(
        self, asset: Path, suffixes: "tuple[str, ...]", label: str, context: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Guard aset dengan daftar suffix yang diizinkan (mis. ``.mat``)."""
        reason = self._deny_reason(asset)
        if reason:
            return self._error(reason, **context)
        if asset.suffix.lower() not in suffixes:
            return self._error(
                f"File '{asset.name}' bukan file {label} ({'/'.join(suffixes)}) — "
                f"{self._short_name} hanya menerima {label}.",
                **context,
            )
        if not asset.is_file():
            return self._error(f"File tidak ditemukan: {asset.as_posix()}", **context)
        return None

    # -- scene resolution ------------------------------------------------
    def _scene_optional(
        self, arguments: Dict[str, Any], context: Dict[str, Any]
    ) -> "tuple[Optional[Path], Optional[Dict[str, Any]]]":
        """``scene_path`` opsional; default ``Assets/Scenes/SampleScene.unity``."""
        raw = arguments.get("scene_path")
        text = raw.strip() if isinstance(raw, str) else ""
        if not text:
            scene = self._resolve(DEFAULT_SCENE_REL, argument="scene_path")
            context["scene"] = scene.as_posix()
            if not scene.is_file():
                return None, self._error(
                    "Argumen 'scene_path' kosong dan scene default "
                    f"'{DEFAULT_SCENE_REL}' tidak ada — sertakan 'scene_path'.",
                    **context,
                )
            return scene, None
        scene = self._resolve(text, argument="scene_path")
        context["scene"] = scene.as_posix()
        return scene, None

    def _scene_by_name(
        self, value: Any, context: Dict[str, Any]
    ) -> "tuple[Optional[Path], Optional[Dict[str, Any]]]":
        """Resolve ``scene_name`` (mis. ``SampleScene``) ke satu file ``.unity``."""
        raw = _require_path_argument(value, tool=self.name, argument="scene_name").strip()
        if raw.lower().endswith(".unity") or "/" in raw or "\\" in raw:
            scene = self._resolve(raw, argument="scene_name")
            context["scene"] = scene.as_posix()
            return scene, None
        candidates = _scene_name_candidates(self.bound_root, raw)
        if not candidates:
            return None, self._error(
                f"Scene '{raw}' tidak ditemukan di bawah Assets/ (dicari '{raw}.unity').",
                **context,
            )
        if len(candidates) > 1:
            listed = ", ".join(path.as_posix() for path in candidates[:5])
            return None, self._error(
                f"Ada {len(candidates)} scene bernama '{raw}' ({listed}) — pakai path lengkap "
                "'.unity' agar tidak ambigu.",
                **context,
            )
        scene = candidates[0]
        context["scene"] = scene.as_posix()
        return scene, None

    # -- GameObject lookup (via scene_parse, read-only) ------------------
    def _require_go(
        self, scene: Path, go_name: str, context: Dict[str, Any]
    ) -> "tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]":
        """``(item, None)`` untuk GameObject di scene, atau ``(None, payload error)``."""
        matches, failure = self._matches(scene, go_name)
        if matches is None:
            return None, self._error(
                f"Tidak bisa memeriksa GameObject '{go_name}': {failure}", **context
            )
        if not matches:
            return None, self._error(
                f"GameObject '{go_name}' tidak ditemukan di scene (status: NOT_FOUND) — "
                f"{self._short_name} dibatalkan.",
                unity_status="NOT_FOUND",
                **context,
            )
        if len(matches) > 1:
            return None, self._error(
                f"scene_parse menemukan {len(matches)} GameObject bernama '{go_name}' "
                "(duplikat) — pakai nama yang unik.",
                **context,
            )
        return matches[0], None

    @staticmethod
    def _go_components(item: Dict[str, Any]) -> List[str]:
        labels = item.get("components")
        return [str(label).strip() for label in labels] if isinstance(labels, list) else []

    def _verify_component(
        self,
        scene: Path,
        go_name: str,
        component: str,
        context: Dict[str, Any],
    ) -> "tuple[str, str]":
        """Verifikasi ``scene_parse``: '' bila komponen ada di GameObject."""
        item, error = self._require_go(scene, go_name, context)
        if error is not None or item is None:
            return str((error or {}).get("reason") or "verifikasi GameObject gagal"), ""
        file_id = str(item.get("file_id") or "")
        labels = self._go_components(item)
        if component not in labels:
            return (
                f"komponen '{component}' tidak ada di daftar komponen GameObject "
                f"'{go_name}' ({labels!r}) menurut scene_parse.",
                file_id,
            )
        return "", file_id

    # -- read-only verification helpers ----------------------------------
    @staticmethod
    def _guid_in_scene(scene: Path, guid: str, label: str) -> str:
        """'' bila ``guid`` aset benar-benar direferensikan di file scene."""
        if not guid:
            return f"GUID {label} tidak bisa dibaca dari .meta-nya."
        try:
            text = scene.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001 - dilaporkan, tidak di-raise
            return f"Tidak bisa membaca scene untuk verifikasi: {type(exc).__name__}: {exc}"
        if guid not in text:
            return (
                f"scene '{scene.name}' tidak mereferensikan GUID {label} ({guid}) — "
                "penugasan tidak tersimpan."
            )
        return ""


# ---------------------------------------------------------------------------
# 17. asset_import (WRITE: copy file luar -> Assets/ + ImportAsset lewat CLI)
# ---------------------------------------------------------------------------
_ASSET_IMPORT_SCRIPT_NAME = "AetherTools_ImportAsset.cs"
_ASSET_IMPORT_METHOD = "AetherTools_ImportAsset.ImportAsset"
_ASSET_IMPORT_TIMEOUT = 120

_ASSET_IMPORT_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.asset_import (deleted again).
using System;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEngine;

public static class AetherTools_ImportAsset
{
    private const string ResultPath = @"__RESULT__";
    private const string SourcePath = @"__SOURCE__";
    private const string DestPath = @"__DEST__";
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    public static void ImportAsset()
    {
        try
        {
            if (!File.Exists(SourcePath))
            {
                WriteResult(Payload(
                    Field("status", "SOURCE_NOT_FOUND"),
                    Field("source", Esc(SourcePath))));
                return;
            }

            string normalized = DestPath.Replace('\\', '/');
            if (!normalized.StartsWith("Assets/"))
            {
                WriteResult(Payload(
                    Field("status", "DEST_NOT_IN_ASSETS"),
                    Field("dest", Esc(normalized))));
                return;
            }

            string folder = Path.GetDirectoryName(DestPath);
            if (!string.IsNullOrEmpty(folder) && !Directory.Exists(folder))
            {
                Directory.CreateDirectory(folder);
            }

            File.Copy(SourcePath, DestPath, true);
            AssetDatabase.ImportAsset(normalized, ImportAssetOptions.ForceUpdate);
            AssetDatabase.Refresh();

            WriteResult(Payload(
                Field("status", "ok"),
                Field("source", Esc(SourcePath)),
                Field("dest", Esc(normalized)),
                BoolField("file_exists", File.Exists(DestPath)),
                BoolField("meta_exists", File.Exists(DestPath + ".meta"))));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_asset_import_script(result_path: str, source_arg: str, dest_arg: str) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_ImportAsset.cs``."""
    return (
        _ASSET_IMPORT_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SOURCE__", _verbatim(source_arg))
        .replace("__DEST__", _verbatim(dest_arg))
    )


class AssetImportTool(_UnityCliAssetTool):
    name = NAMESPACE + "asset_import"
    description = (
        "Import ONE external file (FBX / PNG / WAV / ...) into the Unity project by driving "
        "the installed Unity Editor from the command line: a temporary "
        "Assets/Editor/AetherTools_ImportAsset.cs script is written (Directory.CreateDirectory "
        "-> File.Copy -> AssetDatabase.ImportAsset(dest, ForceUpdate) -> AssetDatabase.Refresh"
        "()), Unity runs in batchmode (-batchmode -nographics -quit -projectPath <workspace> "
        "-executeMethod AetherTools_ImportAsset.ImportAsset -logFile <temp log>, 120s timeout) "
        "and the script plus its .meta are removed again afterwards. Args: source_path (an "
        "ABSOLUTE path to a file OUTSIDE the Unity project, e.g. D:\\FBX\\Musuh.fbx), dest_path "
        "(inside Assets/, e.g. Assets/Models/Musuh.fbx), editor_path (Unity.exe). Refuses a "
        "missing source file, a dest outside Assets/, Library/, Temp/, Build/, Obj/ and paths "
        "outside the workspace. Unity statuses: ok, SOURCE_NOT_FOUND, DEST_NOT_IN_ASSETS, "
        "ERROR. Afterwards the copied file and its .meta are checked on disk."
    )
    script_name = _ASSET_IMPORT_SCRIPT_NAME
    execute_method = _ASSET_IMPORT_METHOD
    cli_timeout = _ASSET_IMPORT_TIMEOUT
    log_name = "unity_asset_import.log"
    temp_prefix = "aether_asset_import_"
    asset_suffix = ""
    input_schema = {
        "type": "object",
        "properties": {
            "source_path": {
                "type": "string",
                "description": (
                    "Absolute path of the source file OUTSIDE the Unity project "
                    "(e.g. D:\\FBX\\Musuh.fbx, D:\\Tex\\Kayu.png, D:\\Sfx\\Musik.wav)."
                ),
            },
            "dest_path": {
                "type": "string",
                "description": "Destination inside the project (e.g. Assets/Models/Musuh.fbx).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["source_path", "dest_path"],
    }

    @staticmethod
    def _status_reason(
        status: str, result: Dict[str, Any], source: str, dest: str
    ) -> str:
        if status == "SOURCE_NOT_FOUND":
            return (
                f"File sumber tidak ditemukan: {source} (status Unity: SOURCE_NOT_FOUND)."
            )
        if status == "DEST_NOT_IN_ASSETS":
            return (
                "dest_path harus berada di bawah Assets/ "
                f"(status Unity: DEST_NOT_IN_ASSETS), dapat: {dest}."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    def _resolve_source(
        self, value: Any, context: Dict[str, Any]
    ) -> "tuple[Optional[Path], Optional[Dict[str, Any]]]":
        """Sumber boleh DI LUAR workspace (file eksternal), tapi harus ada."""
        raw = _require_path_argument(value, tool=self.name, argument="source_path")
        source = Path(raw).expanduser()
        if not source.is_absolute():
            return None, self._error(
                "Argumen 'source_path' harus berupa path absolut ke file di luar project "
                f"(contoh: D:\\FBX\\Musuh.fbx), dapat: {raw!r}.",
                **context,
            )
        if not source.suffix:
            return None, self._error(
                f"File sumber '{source.name}' tidak punya ekstensi — tidak bisa diimpor.",
                **context,
            )
        if source.suffix.lower() in _FORBIDDEN_SUFFIXES:
            return None, self._error(
                f"File '{source.name}' ({source.suffix}) adalah file solution/project yang "
                "tidak boleh diimpor ekstensi ini.",
                **context,
            )
        if not source.is_file():
            return None, self._error(
                f"File sumber tidak ditemukan: {source.as_posix()} "
                "(status: SOURCE_NOT_FOUND).",
                unity_status="SOURCE_NOT_FOUND",
                **context,
            )
        return source, None

    def _resolve_dest(
        self, value: Any, context: Dict[str, Any]
    ) -> "tuple[Optional[Path], Optional[Dict[str, Any]]]":
        """Tujuan WAJIB di bawah ``Assets/`` (dan bukan cache/temp Unity)."""
        dest = self._resolve(value, argument="dest_path")
        context["dest"] = dest.as_posix()
        reason = self._deny_reason(dest)
        if reason:
            return None, self._error(reason, **context)
        parts = self._asset_arg(dest).split("/")
        if not parts or parts[0].lower() != "assets":
            return None, self._error(
                "dest_path harus berada di bawah Assets/ (contoh: Assets/Models/Musuh.fbx) "
                f"(status: DEST_NOT_IN_ASSETS), dapat: {self._asset_arg(dest)!r}.",
                unity_status="DEST_NOT_IN_ASSETS",
                **context,
            )
        if len(parts) < 2 or not parts[-1]:
            return None, self._error(
                "dest_path harus menunjuk ke sebuah FILE di dalam Assets/ "
                f"(status: DEST_NOT_IN_ASSETS), dapat: {self._asset_arg(dest)!r}.",
                unity_status="DEST_NOT_IN_ASSETS",
                **context,
            )
        if not dest.suffix:
            return None, self._error(
                f"dest_path '{self._asset_arg(dest)}' tidak punya ekstensi file.",
                **context,
            )
        if dest.is_dir():
            return None, self._error(
                f"dest_path adalah folder, bukan file: {dest.as_posix()}.", **context
            )
        return dest, None

    def _verify(self, dest: Path) -> str:
        """Verifikasi on-disk: file hasil copy ada di Assets/ dan .meta dibuat."""
        if not dest.is_file():
            return (
                f"file hasil import tidak ada di '{dest.as_posix()}' setelah Unity selesai "
                "(verifikasi file)."
            )
        meta = dest.with_name(dest.name + ".meta")
        if not meta.is_file():
            return (
                f"Unity tidak membuat '{dest.name}.meta' setelah ImportAsset "
                "(verifikasi .meta gagal)."
            )
        return ""

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        context: Dict[str, Any] = {}
        source, error = self._resolve_source(arguments.get("source_path"), context)
        if error is not None or source is None:
            return error
        context["source"] = source.as_posix()

        dest, error = self._resolve_dest(arguments.get("dest_path"), context)
        if error is not None or dest is None:
            return error

        editor, error = self._resolve_editor(arguments, context)
        if error is not None or editor is None:
            return error

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_asset_import_script(
                str(result_path), source.as_posix(), self._asset_arg(dest)
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(
                st, res, source.as_posix(), self._asset_arg(dest)
            ),
        )
        if error_payload is not None:
            return error_payload

        failure = self._verify(dest)
        if failure:
            return self._error(
                f"Verifikasi import gagal: {failure}",
                unity_status=status,
                unity_result=run.get("result"),
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "source": source.as_posix(),
            "dest": dest.as_posix(),
            "asset_path": self._asset_arg(dest),
            "meta_created": True,
            "imported": True,
            "unity_status": status,
            "unity_result": run.get("result"),
            "import_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


# ---------------------------------------------------------------------------
# 18. prefab_create_from_fbx (WRITE: buat .prefab dari FBX lewat PrefabUtility)
# ---------------------------------------------------------------------------
_PREFAB_FROM_FBX_SCRIPT_NAME = "AetherTools_PrefabFromFbx.cs"
_PREFAB_FROM_FBX_METHOD = "AetherTools_PrefabFromFbx.CreatePrefab"
_PREFAB_FROM_FBX_TIMEOUT = 120

_PREFAB_FROM_FBX_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.prefab_create_from_fbx (deleted again).
using System;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEngine;

public static class AetherTools_PrefabFromFbx
{
    private const string ResultPath = @"__RESULT__";
    private const string FbxPath = @"__FBX__";
    private const string PrefabPath = @"__PREFAB__";
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    public static void CreatePrefab()
    {
        try
        {
            GameObject model = AssetDatabase.LoadAssetAtPath<GameObject>(FbxPath);
            if (model == null)
            {
                AssetDatabase.Refresh();
                model = AssetDatabase.LoadAssetAtPath<GameObject>(FbxPath);
            }
            if (model == null)
            {
                WriteResult(Payload(
                    Field("status", "FBX_NOT_FOUND"),
                    Field("fbx", Esc(FbxPath))));
                return;
            }

            string normalized = PrefabPath.Replace('\\', '/');
            if (!normalized.StartsWith("Assets/"))
            {
                WriteResult(Payload(
                    Field("status", "DEST_NOT_IN_ASSETS"),
                    Field("prefab", Esc(normalized))));
                return;
            }

            string folder = Path.GetDirectoryName(normalized);
            if (!string.IsNullOrEmpty(folder) && !Directory.Exists(folder))
            {
                Directory.CreateDirectory(folder);
                AssetDatabase.Refresh();
            }

            GameObject saved = PrefabUtility.SaveAsPrefabAsset(model, normalized);
            if (saved == null)
            {
                WriteResult(Payload(
                    Field("status", "SAVE_FAILED"),
                    Field("prefab", Esc(normalized))));
                return;
            }

            AssetDatabase.SaveAssets();
            AssetDatabase.Refresh();

            WriteResult(Payload(
                Field("status", "ok"),
                Field("fbx", Esc(FbxPath)),
                Field("prefab", Esc(normalized)),
                Field("name", Esc(saved.name)),
                BoolField("prefab_exists", File.Exists(normalized)),
                BoolField("meta_exists", File.Exists(normalized + ".meta"))));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_prefab_from_fbx_script(result_path: str, fbx_arg: str, prefab_arg: str) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_PrefabFromFbx.cs``."""
    return (
        _PREFAB_FROM_FBX_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__FBX__", _verbatim(fbx_arg))
        .replace("__PREFAB__", _verbatim(prefab_arg))
    )


class PrefabCreateFromFbxTool(_UnityCliAssetTool):
    name = NAMESPACE + "prefab_create_from_fbx"
    description = (
        "Create a Unity ``.prefab`` from an imported model (FBX) by driving the installed Unity "
        "Editor from the command line: a temporary Assets/Editor/AetherTools_PrefabFromFbx.cs "
        "script is written (AssetDatabase.LoadAssetAtPath<GameObject>(fbx) -> "
        "PrefabUtility.SaveAsPrefabAsset(model, prefabPath) -> AssetDatabase.SaveAssets), Unity "
        "runs in batchmode (-batchmode -nographics -quit -projectPath <workspace> "
        "-executeMethod AetherTools_PrefabFromFbx.CreatePrefab -logFile <temp log>, 120s "
        "timeout) and the script plus its .meta are removed again afterwards. The .prefab YAML "
        "is NEVER edited by hand. Args: fbx_path (.fbx/.obj/.gltf/.glb/.dae inside Assets/), "
        "prefab_path (inside Assets/, e.g. Assets/Prefabs/Musuh.prefab), editor_path (Unity.exe)."
        " Refuses a missing model, a prefab path outside Assets/, Library/, Temp/, Build/, Obj/ "
        "and paths outside the workspace. Unity statuses: ok, FBX_NOT_FOUND, "
        "DEST_NOT_IN_ASSETS, SAVE_FAILED, ERROR. Afterwards the .prefab and its .meta are "
        "checked on disk."
    )
    script_name = _PREFAB_FROM_FBX_SCRIPT_NAME
    execute_method = _PREFAB_FROM_FBX_METHOD
    cli_timeout = _PREFAB_FROM_FBX_TIMEOUT
    log_name = "unity_prefab_from_fbx.log"
    temp_prefix = "aether_prefab_from_fbx_"
    asset_suffix = ".prefab"
    input_schema = {
        "type": "object",
        "properties": {
            "fbx_path": {
                "type": "string",
                "description": "Path of the imported model inside Assets/ (e.g. Assets/Models/Musuh.fbx).",
            },
            "prefab_path": {
                "type": "string",
                "description": "Path of the .prefab to create (e.g. Assets/Prefabs/Musuh.prefab).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["fbx_path", "prefab_path"],
    }

    @staticmethod
    def _status_reason(
        status: str, result: Dict[str, Any], fbx: str, prefab: str
    ) -> str:
        if status == "FBX_NOT_FOUND":
            return (
                f"Model '{fbx}' tidak bisa dibaca Unity sebagai GameObject "
                "(status Unity: FBX_NOT_FOUND) — impor dulu FBX-nya (asset_import)."
            )
        if status == "DEST_NOT_IN_ASSETS":
            return (
                "prefab_path harus berada di bawah Assets/ "
                f"(status Unity: DEST_NOT_IN_ASSETS), dapat: {prefab}."
            )
        if status == "SAVE_FAILED":
            return (
                f"Unity gagal menyimpan prefab '{prefab}' "
                "(status Unity: SAVE_FAILED)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    def _verify(self, prefab: Path) -> str:
        """Verifikasi on-disk: ``.prefab`` + ``.prefab.meta`` benar-benar dibuat."""
        if not prefab.is_file():
            return (
                f"file prefab '{prefab.as_posix()}' tidak ada setelah Unity selesai "
                "(verifikasi file)."
            )
        meta = prefab.with_name(prefab.name + ".meta")
        if not meta.is_file():
            return (
                f"Unity tidak membuat '{prefab.name}.meta' (verifikasi .meta gagal)."
            )
        return ""

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        fbx = self._resolve(arguments.get("fbx_path"), argument="fbx_path")
        context: Dict[str, Any] = {"fbx": fbx.as_posix()}
        failure_payload = self._check_asset_file(
            fbx, MODEL_SUFFIXES, "model 3D", context
        )
        if failure_payload is not None:
            return failure_payload

        prefab = self._resolve(arguments.get("prefab_path"), argument="prefab_path")
        context["prefab"] = prefab.as_posix()
        reason = self._deny_reason(prefab)
        if reason:
            return self._error(reason, **context)
        if prefab.suffix.lower() != ".prefab":
            return self._error(
                f"File '{prefab.name}' bukan file .prefab — {self._short_name} hanya membuat "
                ".prefab.",
                **context,
            )
        parts = self._asset_arg(prefab).split("/")
        if not parts or parts[0].lower() != "assets":
            return self._error(
                "prefab_path harus berada di bawah Assets/ (contoh: Assets/Prefabs/Musuh.prefab)"
                f" (status: DEST_NOT_IN_ASSETS), dapat: {self._asset_arg(prefab)!r}.",
                unity_status="DEST_NOT_IN_ASSETS",
                **context,
            )
        if prefab.is_dir():
            return self._error(
                f"prefab_path adalah folder, bukan file: {prefab.as_posix()}.", **context
            )

        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_prefab_from_fbx_script(
                str(result_path), self._asset_arg(fbx), self._asset_arg(prefab)
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(
                st, res, self._asset_arg(fbx), self._asset_arg(prefab)
            ),
        )
        if error_payload is not None:
            return error_payload

        failure = self._verify(prefab)
        if failure:
            return self._error(
                f"Verifikasi prefab gagal: {failure}",
                unity_status=status,
                unity_result=run.get("result"),
                log_tail=run.get("log_tail") or [],
                **context,
            )

        result = run.get("result") or {}
        return {
            "status": "ok",
            "tool": self.name,
            "fbx": fbx.as_posix(),
            "prefab": prefab.as_posix(),
            "asset_path": self._asset_arg(prefab),
            "prefab_name": prefab.stem,
            "game_object": str(result.get("name") or prefab.stem),
            "meta_created": True,
            "prefab_created": True,
            "unity_status": status,
            "unity_result": result,
            "prefab_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


# ---------------------------------------------------------------------------
# 19. prefab_instantiate (WRITE: InstantiatePrefab ke scene lewat CLI)
# ---------------------------------------------------------------------------
_PREFAB_INSTANTIATE_SCRIPT_NAME = "AetherTools_PrefabInstantiate.cs"
_PREFAB_INSTANTIATE_METHOD = "AetherTools_PrefabInstantiate.Instantiate"
_PREFAB_INSTANTIATE_TIMEOUT = 120

_PREFAB_INSTANTIATE_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.prefab_instantiate (deleted again).
using System;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_PrefabInstantiate
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string PrefabPath = @"__PREFAB__";
    private const string ParentName = @"__PARENT__";
    private const string NameOverride = @"__NAME__";
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string NumberField(string key, float value)
    {
        return Quote + key + Quote + ": " + value.ToString("R", CultureInfo.InvariantCulture);
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static string ObjectFileId(GameObject go)
    {
        try
        {
            string raw = GlobalObjectId.GetGlobalObjectIdSlow(go).ToString();
            string[] bits = raw.Split('-');
            if (bits.Length >= 2) { return bits[bits.Length - 2]; }
        }
        catch (Exception) { }
        return "";
    }

    public static void Instantiate()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject prefab = AssetDatabase.LoadAssetAtPath<GameObject>(PrefabPath);
            if (prefab == null)
            {
                WriteResult(Payload(
                    Field("status", "PREFAB_NOT_FOUND"),
                    Field("prefab", Esc(PrefabPath))));
                return;
            }

            GameObject parentGo = null;
            if (ParentName != "")
            {
                parentGo = GameObject.Find(ParentName);
                if (parentGo == null)
                {
                    WriteResult(Payload(
                        Field("status", "PARENT_NOT_FOUND"),
                        Field("prefab", Esc(PrefabPath)),
                        Field("parent", Esc(ParentName))));
                    return;
                }
            }

            GameObject instance = PrefabUtility.InstantiatePrefab(prefab) as GameObject;
            if (instance == null)
            {
                WriteResult(Payload(
                    Field("status", "INSTANTIATE_FAILED"),
                    Field("prefab", Esc(PrefabPath))));
                return;
            }

            if (NameOverride != "") { instance.name = NameOverride; }
            instance.transform.position = new Vector3(__POSITION__);
            if (parentGo != null) { instance.transform.SetParent(parentGo.transform, true); }

            string fileId = ObjectFileId(instance);
            string instanceName = instance.name;
            Vector3 world = instance.transform.position;
            string parentNow = instance.transform.parent != null ? instance.transform.parent.name : "";

            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            WriteResult(Payload(
                Field("status", "ok"),
                Field("name", Esc(instanceName)),
                Field("prefab", Esc(PrefabPath)),
                Field("parent", Esc(parentNow)),
                Field("file_id", Esc(fileId)),
                BoolField("saved", saved),
                NumberField("x", world.x),
                NumberField("y", world.y),
                NumberField("z", world.z)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_prefab_instantiate_script(
    result_path: str,
    scene_arg: str,
    prefab_arg: str,
    position: "tuple[float, float, float]",
    parent_name: str,
    name_override: str,
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_PrefabInstantiate.cs``."""
    return (
        _PREFAB_INSTANTIATE_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__PREFAB__", _verbatim(prefab_arg))
        .replace("__POSITION__", _vector_literal(position))
        .replace("__PARENT__", _verbatim(parent_name))
        .replace("__NAME__", _verbatim(name_override))
    )


class PrefabInstantiateTool(_UnityCliAssetTool):
    name = NAMESPACE + "prefab_instantiate"
    description = (
        "Instantiate a Unity ``.prefab`` into a scene by driving the installed Unity Editor from "
        "the command line: a temporary Assets/Editor/AetherTools_PrefabInstantiate.cs script is "
        "written (EditorSceneManager.OpenScene -> AssetDatabase.LoadAssetAtPath<GameObject> -> "
        "PrefabUtility.InstantiatePrefab -> set position / optional parent / optional new name "
        "-> EditorSceneManager.SaveScene), Unity runs in batchmode (-batchmode -nographics -quit "
        "-projectPath <workspace> -executeMethod AetherTools_PrefabInstantiate.Instantiate "
        "-logFile <temp log>, 120s timeout) and the script plus its .meta are removed again "
        "afterwards. Args: prefab_path (.prefab inside Assets/), scene_name (e.g. SampleScene or "
        "a path ending in .unity), position {x, y, z}, optional parent (exact m_Name of an "
        "existing GameObject) and new_name (rename the instance). Unity statuses: ok, "
        "PREFAB_NOT_FOUND, PARENT_NOT_FOUND, INSTANTIATE_FAILED, ERROR. Afterwards the scene is "
        "re-read with scene_parse to verify the instance exists, sits at the requested position "
        "and (when given) is parented correctly."
    )
    script_name = _PREFAB_INSTANTIATE_SCRIPT_NAME
    execute_method = _PREFAB_INSTANTIATE_METHOD
    cli_timeout = _PREFAB_INSTANTIATE_TIMEOUT
    log_name = "unity_prefab_instantiate.log"
    temp_prefix = "aether_prefab_instantiate_"
    asset_suffix = ".prefab"
    input_schema = {
        "type": "object",
        "properties": {
            "prefab_path": {
                "type": "string",
                "description": "Path of the .prefab to instantiate (e.g. Assets/Prefabs/Musuh.prefab).",
            },
            "scene_name": {
                "type": "string",
                "description": "Scene name (e.g. SampleScene) or a path ending in .unity.",
            },
            "position": {
                "type": "object",
                "description": "World position {x, y, z} (default 0, 0, 0).",
            },
            "parent": {
                "type": "string",
                "description": "Optional exact m_Name of an existing parent GameObject. May be empty.",
            },
            "new_name": {
                "type": "string",
                "description": "Optional new name for the instance. May be empty (uses the prefab name).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["prefab_path", "scene_name"],
    }

    @staticmethod
    def _status_reason(
        status: str, result: Dict[str, Any], prefab: str, parent: str
    ) -> str:
        if status == "PREFAB_NOT_FOUND":
            return (
                f"Prefab '{prefab}' tidak bisa dibaca Unity "
                "(status Unity: PREFAB_NOT_FOUND)."
            )
        if status == "PARENT_NOT_FOUND":
            name = str(result.get("parent") or parent or "?")
            return (
                f"GameObject parent '{name}' tidak ditemukan di scene "
                "(status Unity: PARENT_NOT_FOUND)."
            )
        if status == "INSTANTIATE_FAILED":
            return (
                f"Unity gagal meng-instance prefab '{prefab}' "
                "(status Unity: INSTANTIATE_FAILED)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    def _verify(
        self,
        scene: Path,
        expected_name: str,
        position: "tuple[float, float, float]",
        parent_name: str,
        context: Dict[str, Any],
    ) -> "tuple[str, str, str]":
        """``(failure, go file_id, parent file_id)`` — '' berarti instance valid."""
        item, error = self._require_go(scene, expected_name, context)
        if error is not None or item is None:
            return str((error or {}).get("reason") or "instance tidak ditemukan"), "", ""
        go_id = str(item.get("file_id") or "")
        if not parent_name:
            local, note = SceneMoveTool._scene_local_position(scene, go_id)
            if note:
                return note, go_id, ""
            if local is not None and not _vectors_close(local, position, 1e-2):
                return (
                    f"posisi '{expected_name}' di scene ({local[0]}, {local[1]}, {local[2]}) "
                    f"tidak sama dengan yang diminta ({position[0]}, {position[1]}, "
                    f"{position[2]}).",
                    go_id,
                    "",
                )
            return "", go_id, ""
        parent_item, parent_error = self._require_go(scene, parent_name, context)
        if parent_error is not None or parent_item is None:
            return (
                str((parent_error or {}).get("reason") or "parent tidak ditemukan"),
                go_id,
                "",
            )
        parent_id = str(parent_item.get("file_id") or "")
        _, father = _scene_transform_ref(scene, go_id)
        parent_transform, _ = _scene_transform_ref(scene, parent_id)
        if not parent_transform:
            return (
                f"Transform parent '{parent_name}' tidak ditemukan di scene (scene_parse).",
                go_id,
                parent_id,
            )
        if father != parent_transform:
            return (
                f"m_Father instance '{expected_name}' menunjuk fileID '{father or '?'}', bukan "
                f"Transform '{parent_name}' ({parent_transform}).",
                go_id,
                parent_id,
            )
        return "", go_id, parent_id

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        prefab = self._resolve(arguments.get("prefab_path"), argument="prefab_path")
        context: Dict[str, Any] = {"prefab": prefab.as_posix()}
        failure_payload = self._check_asset(prefab, context)
        if failure_payload is not None:
            return failure_payload

        position, failure = _parse_vector(arguments.get("position"), key="position", default=0.0)
        if failure:
            return self._error(f"Argumen 'position' tidak valid: {failure}", **context)

        raw_parent = arguments.get("parent")
        parent_name = raw_parent.strip() if isinstance(raw_parent, str) else ""
        raw_name = arguments.get("new_name")
        name_override = raw_name.strip() if isinstance(raw_name, str) else ""
        if parent_name:
            context["parent"] = parent_name
        expected_name = name_override or prefab.stem
        context["new_name"] = expected_name

        scene, failure_payload = self._scene_by_name(arguments.get("scene_name"), context)
        if failure_payload is not None or scene is None:
            return failure_payload
        failure_payload = self._check_scene(scene, context)
        if failure_payload is not None:
            return failure_payload
        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        # Nama hasil harus belum ada (menghindari instance ganda/ambigu).
        existing, failure = self._matches(scene, expected_name)
        if existing is None:
            return self._error(
                f"Tidak bisa memeriksa GameObject '{expected_name}': {failure}", **context
            )
        if existing:
            return self._error(
                f"GameObject '{expected_name}' sudah ada di scene — instance tidak dibuat "
                "(status: ALREADY_EXISTS). Pakai 'new_name' lain.",
                unity_status="ALREADY_EXISTS",
                **context,
            )
        if parent_name:
            parents, failure = self._matches(scene, parent_name)
            if parents is None:
                return self._error(
                    f"Tidak bisa memeriksa parent '{parent_name}': {failure}", **context
                )
            if not parents:
                return self._error(
                    f"GameObject parent '{parent_name}' tidak ditemukan di scene "
                    "(status: PARENT_NOT_FOUND) — instance tidak dibuat.",
                    unity_status="PARENT_NOT_FOUND",
                    **context,
                )

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_prefab_instantiate_script(
                str(result_path),
                self._asset_arg(scene),
                self._asset_arg(prefab),
                position,
                parent_name,
                name_override,
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(
                st, res, self._asset_arg(prefab), parent_name
            ),
        )
        if error_payload is not None:
            return error_payload

        result = run.get("result") or {}
        name_now = str(result.get("name") or expected_name)
        failure, go_id, parent_id = self._verify(
            scene, name_now, position, parent_name, context
        )
        if failure:
            return self._error(
                f"Verifikasi scene_parse gagal: {failure}",
                unity_status=status,
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "prefab": prefab.as_posix(),
            "game_object": name_now,
            "file_id": go_id or str(result.get("file_id") or ""),
            "position": [position[0], position[1], position[2]],
            "parent": parent_name,
            "parent_file_id": parent_id,
            "parented": bool(parent_name),
            "instantiated": True,
            "unity_status": status,
            "unity_result": result,
            "scene_parse_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


# ---------------------------------------------------------------------------
# 20. material_assign (WRITE: pasang Material ke Renderer lewat CLI)
# ---------------------------------------------------------------------------
#: Komponen yang dianggap "Renderer" (punya ``sharedMaterial``).
RENDERER_COMPONENTS = (
    "MeshRenderer",
    "SkinnedMeshRenderer",
    "SpriteRenderer",
    "LineRenderer",
    "TrailRenderer",
)

_MATERIAL_ASSIGN_SCRIPT_NAME = "AetherTools_MaterialAssign.cs"
_MATERIAL_ASSIGN_METHOD = "AetherTools_MaterialAssign.Assign"
_MATERIAL_ASSIGN_TIMEOUT = 120

_MATERIAL_ASSIGN_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.material_assign (deleted again).
using System;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_MaterialAssign
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string ObjectName = @"__OBJECT__";
    private const string MaterialPath = @"__MATERIAL__";
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static string ObjectFileId(GameObject go)
    {
        try
        {
            string raw = GlobalObjectId.GetGlobalObjectIdSlow(go).ToString();
            string[] bits = raw.Split('-');
            if (bits.Length >= 2) { return bits[bits.Length - 2]; }
        }
        catch (Exception) { }
        return "";
    }

    public static void Assign()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject go = GameObject.Find(ObjectName);
            if (go == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("game_object", Esc(ObjectName))));
                return;
            }

            Material material = AssetDatabase.LoadAssetAtPath<Material>(MaterialPath);
            if (material == null)
            {
                WriteResult(Payload(
                    Field("status", "MATERIAL_NOT_FOUND"),
                    Field("material", Esc(MaterialPath))));
                return;
            }

            Renderer renderer = go.GetComponent<Renderer>();
            if (renderer == null)
            {
                WriteResult(Payload(
                    Field("status", "RENDERER_NOT_FOUND"),
                    Field("game_object", Esc(ObjectName))));
                return;
            }

            string fileId = ObjectFileId(go);
            renderer.sharedMaterial = material;

            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            Material readBack = renderer.sharedMaterial;
            WriteResult(Payload(
                Field("status", "ok"),
                Field("game_object", Esc(ObjectName)),
                Field("material", Esc(MaterialPath)),
                Field("material_name", Esc(readBack != null ? readBack.name : "")),
                Field("renderer", Esc(renderer.GetType().Name)),
                Field("file_id", Esc(fileId)),
                BoolField("saved", saved)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_material_assign_script(
    result_path: str, scene_arg: str, go_name: str, material_arg: str
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_MaterialAssign.cs``."""
    return (
        _MATERIAL_ASSIGN_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__OBJECT__", _verbatim(go_name))
        .replace("__MATERIAL__", _verbatim(material_arg))
    )


class MaterialAssignTool(_UnityCliAssetTool):
    name = NAMESPACE + "material_assign"
    description = (
        "Assign a Unity ``.mat`` material to a GameObject's Renderer by driving the installed "
        "Unity Editor from the command line: a temporary "
        "Assets/Editor/AetherTools_MaterialAssign.cs script is written (GameObject.Find -> "
        "AssetDatabase.LoadAssetAtPath<Material> -> GetComponent<Renderer>().sharedMaterial = "
        "material -> EditorSceneManager.SaveScene), Unity runs in batchmode (-batchmode "
        "-nographics -quit -projectPath <workspace> -executeMethod "
        "AetherTools_MaterialAssign.Assign -logFile <temp log>, 120s timeout) and the script "
        "plus its .meta are removed again afterwards. Args: target (exact m_Name of the "
        "GameObject), material_path (.mat inside Assets/, e.g. Assets/Materials/Kayu.mat), "
        "optional scene_path (default Assets/Scenes/SampleScene.unity), editor_path (Unity.exe). "
        "Unity statuses: ok, NOT_FOUND, MATERIAL_NOT_FOUND, RENDERER_NOT_FOUND, ERROR. "
        "Afterwards the scene is verified read-only: the Renderer component is present, the "
        ".mat GUID is referenced and the material name read back by Unity matches the file name."
    )
    script_name = _MATERIAL_ASSIGN_SCRIPT_NAME
    execute_method = _MATERIAL_ASSIGN_METHOD
    cli_timeout = _MATERIAL_ASSIGN_TIMEOUT
    log_name = "unity_material_assign.log"
    temp_prefix = "aether_material_assign_"
    asset_suffix = ".mat"
    input_schema = {
        "type": "object",
        "properties": {
            "target": {
                "type": "string",
                "description": "Exact m_Name of the GameObject in the scene (e.g. Meja).",
            },
            "material_path": {
                "type": "string",
                "description": "Path of the .mat inside Assets/ (e.g. Assets/Materials/Kayu.mat).",
            },
            "scene_path": {
                "type": "string",
                "description": "Optional .unity scene (default Assets/Scenes/SampleScene.unity).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["target", "material_path"],
    }

    @staticmethod
    def _status_reason(
        status: str, result: Dict[str, Any], go_name: str, material: str
    ) -> str:
        if status == "NOT_FOUND":
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene (status Unity: NOT_FOUND)."
            )
        if status == "MATERIAL_NOT_FOUND":
            return (
                f"Material '{material}' tidak bisa dibaca Unity "
                "(status Unity: MATERIAL_NOT_FOUND)."
            )
        if status == "RENDERER_NOT_FOUND":
            return (
                f"GameObject '{go_name}' tidak punya komponen Renderer "
                "(status Unity: RENDERER_NOT_FOUND)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        go_name = arguments.get("target")
        if not isinstance(go_name, str) or not go_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'target' berupa string yang tidak kosong."
            )
        go_name = go_name.strip()
        context: Dict[str, Any] = {"game_object": go_name}

        material = self._resolve(arguments.get("material_path"), argument="material_path")
        context["material"] = material.as_posix()
        failure_payload = self._check_asset(material, context)
        if failure_payload is not None:
            return failure_payload

        scene, failure_payload = self._scene_optional(arguments, context)
        if failure_payload is not None or scene is None:
            return failure_payload
        failure_payload = self._check_scene(scene, context)
        if failure_payload is not None:
            return failure_payload
        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        item, error = self._require_go(scene, go_name, context)
        if error is not None or item is None:
            return error
        labels = self._go_components(item)
        renderer_label = next(
            (label for label in labels if label in RENDERER_COMPONENTS), ""
        )
        if not renderer_label:
            return self._error(
                f"GameObject '{go_name}' tidak punya komponen Renderer ({labels!r}) — "
                "tambahkan MeshRenderer dulu (status: RENDERER_NOT_FOUND).",
                unity_status="RENDERER_NOT_FOUND",
                **context,
            )

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_material_assign_script(
                str(result_path), self._asset_arg(scene), go_name, self._asset_arg(material)
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(
                st, res, go_name, self._asset_arg(material)
            ),
        )
        if error_payload is not None:
            return error_payload

        result = run.get("result") or {}
        problems: List[str] = []
        name_now = str(result.get("material_name") or "")
        if name_now != material.stem:
            problems.append(
                f"Renderable material.name terbaca {name_now!r}, bukan {material.stem!r}"
            )
        guid_failure = self._guid_in_scene(scene, _asset_guid(material), "material")
        if guid_failure:
            problems.append(guid_failure)
        component_failure, file_id = self._verify_component(
            scene, go_name, renderer_label, context
        )
        if component_failure:
            problems.append(component_failure)
        if problems:
            return self._error(
                "Verifikasi material gagal: " + "; ".join(problems),
                unity_status=status,
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "game_object": go_name,
            "material": material.as_posix(),
            "material_name": material.stem,
            "material_guid": _asset_guid(material),
            "renderer": str(result.get("renderer") or renderer_label),
            "file_id": file_id,
            "assigned": True,
            "unity_status": status,
            "unity_result": result,
            "scene_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


# ---------------------------------------------------------------------------
# 21. audio_set_clip (WRITE: clip + loop + volume pada AudioSource lewat CLI)
# ---------------------------------------------------------------------------
_AUDIO_SET_CLIP_SCRIPT_NAME = "AetherTools_AudioSetClip.cs"
_AUDIO_SET_CLIP_METHOD = "AetherTools_AudioSetClip.SetClip"
_AUDIO_SET_CLIP_TIMEOUT = 120

_AUDIO_SET_CLIP_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.audio_set_clip (deleted again).
using System;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_AudioSetClip
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string ObjectName = @"__OBJECT__";
    private const string ClipPath = @"__CLIP__";
    private const bool LoopFlag = __LOOP__;
    private const float VolumeValue = __VOLUME__;
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string NumberField(string key, float value)
    {
        return Quote + key + Quote + ": " + value.ToString("R", CultureInfo.InvariantCulture);
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static string ObjectFileId(GameObject go)
    {
        try
        {
            string raw = GlobalObjectId.GetGlobalObjectIdSlow(go).ToString();
            string[] bits = raw.Split('-');
            if (bits.Length >= 2) { return bits[bits.Length - 2]; }
        }
        catch (Exception) { }
        return "";
    }

    public static void SetClip()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject go = GameObject.Find(ObjectName);
            if (go == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("game_object", Esc(ObjectName))));
                return;
            }

            AudioClip clip = AssetDatabase.LoadAssetAtPath<AudioClip>(ClipPath);
            if (clip == null)
            {
                WriteResult(Payload(
                    Field("status", "CLIP_NOT_FOUND"),
                    Field("clip", Esc(ClipPath))));
                return;
            }

            string fileId = ObjectFileId(go);
            AudioSource source = go.GetComponent<AudioSource>();
            bool added = false;
            if (source == null)
            {
                source = go.AddComponent<AudioSource>();
                added = true;
            }
            if (source == null)
            {
                WriteResult(Payload(
                    Field("status", "COMPONENT_FAILED"),
                    Field("game_object", Esc(ObjectName))));
                return;
            }

            source.clip = clip;
            source.loop = LoopFlag;
            source.volume = VolumeValue;

            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            WriteResult(Payload(
                Field("status", "ok"),
                Field("game_object", Esc(ObjectName)),
                Field("clip", Esc(ClipPath)),
                Field("clip_name", Esc(source.clip != null ? source.clip.name : "")),
                Field("file_id", Esc(fileId)),
                BoolField("added", added),
                BoolField("loop", source.loop),
                NumberField("volume", source.volume),
                BoolField("saved", saved)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_audio_set_clip_script(
    result_path: str,
    scene_arg: str,
    go_name: str,
    clip_arg: str,
    loop: bool,
    volume: float,
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_AudioSetClip.cs``."""
    return (
        _AUDIO_SET_CLIP_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__OBJECT__", _verbatim(go_name))
        .replace("__CLIP__", _verbatim(clip_arg))
        .replace("__LOOP__", "true" if loop else "false")
        .replace("__VOLUME__", _cs_float(volume))
    )


class AudioSetClipTool(_UnityCliAssetTool):
    name = NAMESPACE + "audio_set_clip"
    description = (
        "Assign an AudioClip to a GameObject's AudioSource (added when missing) by driving the "
        "installed Unity Editor from the command line: a temporary "
        "Assets/Editor/AetherTools_AudioSetClip.cs script is written (GameObject.Find -> "
        "AssetDatabase.LoadAssetAtPath<AudioClip> -> GetComponent<AudioSource>() ?? "
        "AddComponent<AudioSource>() -> clip / loop / volume -> EditorSceneManager.SaveScene), "
        "Unity runs in batchmode (-batchmode -nographics -quit -projectPath <workspace> "
        "-executeMethod AetherTools_AudioSetClip.SetClip -logFile <temp log>, 120s timeout) and "
        "the script plus its .meta are removed again afterwards. Args: target (exact m_Name), "
        "clip_path (audio asset inside Assets/, e.g. Assets/Audio/Musik.wav), loop (true/false), "
        "volume (0..1), optional scene_path (default Assets/Scenes/SampleScene.unity), "
        "editor_path (Unity.exe). Unity statuses: ok, NOT_FOUND, CLIP_NOT_FOUND, "
        "COMPONENT_FAILED, ERROR. Afterwards the AudioSource component is checked with "
        "scene_parse and the values Unity read back (clip.name, loop, volume) are compared with "
        "the request."
    )
    script_name = _AUDIO_SET_CLIP_SCRIPT_NAME
    execute_method = _AUDIO_SET_CLIP_METHOD
    cli_timeout = _AUDIO_SET_CLIP_TIMEOUT
    log_name = "unity_audio_set_clip.log"
    temp_prefix = "aether_audio_set_clip_"
    asset_suffix = ".wav"
    input_schema = {
        "type": "object",
        "properties": {
            "target": {
                "type": "string",
                "description": "Exact m_Name of the GameObject in the scene (e.g. Speaker).",
            },
            "clip_path": {
                "type": "string",
                "description": "Path of the audio clip inside Assets/ (e.g. Assets/Audio/Musik.wav).",
            },
            "loop": {
                "type": "boolean",
                "description": "Whether the AudioSource loops (true/false).",
            },
            "volume": {
                "type": "number",
                "description": "AudioSource volume between 0 and 1 (e.g. 0.8).",
            },
            "scene_path": {
                "type": "string",
                "description": "Optional .unity scene (default Assets/Scenes/SampleScene.unity).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["target", "clip_path", "loop", "volume"],
    }

    @staticmethod
    def _status_reason(
        status: str, result: Dict[str, Any], go_name: str, clip: str
    ) -> str:
        if status == "NOT_FOUND":
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene (status Unity: NOT_FOUND)."
            )
        if status == "CLIP_NOT_FOUND":
            return (
                f"AudioClip '{clip}' tidak bisa dibaca Unity "
                "(status Unity: CLIP_NOT_FOUND)."
            )
        if status == "COMPONENT_FAILED":
            return (
                f"Unity gagal menambahkan AudioSource ke '{go_name}' "
                "(status Unity: COMPONENT_FAILED)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    @staticmethod
    def _parse_loop(value: Any) -> "tuple[Optional[bool], str]":
        if isinstance(value, bool):
            return value, ""
        if isinstance(value, str) and value.strip().lower() in ("true", "false", "1", "0"):
            return value.strip().lower() in ("true", "1"), ""
        return None, "argumen 'loop' wajib berupa boolean (true/false)."

    @staticmethod
    def _parse_volume(value: Any) -> "tuple[Optional[float], str]":
        if isinstance(value, bool) or value is None:
            return None, "argumen 'volume' wajib berupa angka 0..1."
        try:
            number = float(value)
        except Exception:  # noqa: BLE001 - validasi argumen
            return None, f"argumen 'volume' bukan angka yang valid (dapat: {value!r})."
        if number != number or number in (float("inf"), float("-inf")):
            return None, "argumen 'volume' harus angka finite."
        if number < 0.0 or number > 1.0:
            return None, f"argumen 'volume' harus di rentang 0..1 (dapat: {number})."
        return number, ""

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        go_name = arguments.get("target")
        if not isinstance(go_name, str) or not go_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'target' berupa string yang tidak kosong."
            )
        go_name = go_name.strip()
        context: Dict[str, Any] = {"game_object": go_name}

        clip = self._resolve(arguments.get("clip_path"), argument="clip_path")
        context["clip"] = clip.as_posix()
        failure_payload = self._check_asset(clip, context)
        if failure_payload is not None:
            return failure_payload

        loop, failure = self._parse_loop(arguments.get("loop"))
        if failure or loop is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        volume, failure = self._parse_volume(arguments.get("volume"))
        if failure or volume is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        context["loop"] = loop
        context["volume"] = volume

        scene, failure_payload = self._scene_optional(arguments, context)
        if failure_payload is not None or scene is None:
            return failure_payload
        failure_payload = self._check_scene(scene, context)
        if failure_payload is not None:
            return failure_payload
        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        item, error = self._require_go(scene, go_name, context)
        if error is not None or item is None:
            return error

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_audio_set_clip_script(
                str(result_path),
                self._asset_arg(scene),
                go_name,
                self._asset_arg(clip),
                bool(loop),
                float(volume),
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(
                st, res, go_name, self._asset_arg(clip)
            ),
        )
        if error_payload is not None:
            return error_payload

        result = run.get("result") or {}
        problems: List[str] = []
        clip_name = str(result.get("clip_name") or "")
        if clip_name != clip.stem:
            problems.append(
                f"AudioSource.clip.name terbaca {clip_name!r}, bukan {clip.stem!r}"
            )
        if bool(result.get("loop")) != bool(loop):
            problems.append(f"AudioSource.loop terbaca {result.get('loop')!r}, bukan {loop!r}")
        try:
            volume_now = float(result.get("volume"))
        except Exception:  # noqa: BLE001 - nilai tidak terbaca
            volume_now = None
        if volume_now is None or abs(volume_now - float(volume)) > 1e-3:
            problems.append(
                f"AudioSource.volume terbaca {result.get('volume')!r}, bukan {volume!r}"
            )
        guid_failure = self._guid_in_scene(scene, _asset_guid(clip), "audio clip")
        if guid_failure:
            problems.append(guid_failure)
        component_failure, file_id = self._verify_component(
            scene, go_name, "AudioSource", context
        )
        if component_failure:
            problems.append(component_failure)
        if problems:
            return self._error(
                "Verifikasi audio gagal: " + "; ".join(problems),
                unity_status=status,
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "game_object": go_name,
            "clip": clip.as_posix(),
            "clip_name": clip.stem,
            "loop": bool(loop),
            "volume": float(volume),
            "file_id": file_id,
            "audio_source_added": bool(result.get("added")),
            "clip_set": True,
            "unity_status": status,
            "unity_result": result,
            "scene_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


# ---------------------------------------------------------------------------
# 22. animator_assign (WRITE: pasang AnimatorController lewat CLI)
# ---------------------------------------------------------------------------
_ANIMATOR_ASSIGN_SCRIPT_NAME = "AetherTools_AnimatorAssign.cs"
_ANIMATOR_ASSIGN_METHOD = "AetherTools_AnimatorAssign.Assign"
_ANIMATOR_ASSIGN_TIMEOUT = 120

_ANIMATOR_ASSIGN_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.animator_assign (deleted again).
using System;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_AnimatorAssign
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string ObjectName = @"__OBJECT__";
    private const string ControllerPath = @"__CONTROLLER__";
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static string ObjectFileId(GameObject go)
    {
        try
        {
            string raw = GlobalObjectId.GetGlobalObjectIdSlow(go).ToString();
            string[] bits = raw.Split('-');
            if (bits.Length >= 2) { return bits[bits.Length - 2]; }
        }
        catch (Exception) { }
        return "";
    }

    public static void Assign()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject go = GameObject.Find(ObjectName);
            if (go == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("game_object", Esc(ObjectName))));
                return;
            }

            RuntimeAnimatorController controller =
                AssetDatabase.LoadAssetAtPath<RuntimeAnimatorController>(ControllerPath);
            if (controller == null)
            {
                WriteResult(Payload(
                    Field("status", "CONTROLLER_NOT_FOUND"),
                    Field("controller", Esc(ControllerPath))));
                return;
            }

            string fileId = ObjectFileId(go);
            Animator animator = go.GetComponent<Animator>();
            bool added = false;
            if (animator == null)
            {
                animator = go.AddComponent<Animator>();
                added = true;
            }
            if (animator == null)
            {
                WriteResult(Payload(
                    Field("status", "COMPONENT_FAILED"),
                    Field("game_object", Esc(ObjectName))));
                return;
            }

            animator.runtimeAnimatorController = controller;

            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            RuntimeAnimatorController readBack = animator.runtimeAnimatorController;
            WriteResult(Payload(
                Field("status", "ok"),
                Field("game_object", Esc(ObjectName)),
                Field("controller", Esc(ControllerPath)),
                Field("controller_name", Esc(readBack != null ? readBack.name : "")),
                Field("file_id", Esc(fileId)),
                BoolField("added", added),
                BoolField("saved", saved)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_animator_assign_script(
    result_path: str, scene_arg: str, go_name: str, controller_arg: str
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_AnimatorAssign.cs``."""
    return (
        _ANIMATOR_ASSIGN_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__OBJECT__", _verbatim(go_name))
        .replace("__CONTROLLER__", _verbatim(controller_arg))
    )


class AnimatorAssignTool(_UnityCliAssetTool):
    name = NAMESPACE + "animator_assign"
    description = (
        "Assign a RuntimeAnimatorController to a GameObject's Animator (added when missing) by "
        "driving the installed Unity Editor from the command line: a temporary "
        "Assets/Editor/AetherTools_AnimatorAssign.cs script is written (GameObject.Find -> "
        "AssetDatabase.LoadAssetAtPath<RuntimeAnimatorController> -> "
        "GetComponent<Animator>() ?? AddComponent<Animator>() -> runtimeAnimatorController = "
        "controller -> EditorSceneManager.SaveScene), Unity runs in batchmode (-batchmode "
        "-nographics -quit -projectPath <workspace> -executeMethod "
        "AetherTools_AnimatorAssign.Assign -logFile <temp log>, 120s timeout) and the script "
        "plus its .meta are removed again afterwards. Args: target (exact m_Name), "
        "controller_path (.controller inside Assets/, e.g. Assets/Animators/Musuh.controller), "
        "optional scene_path (default Assets/Scenes/SampleScene.unity), editor_path (Unity.exe). "
        "Unity statuses: ok, NOT_FOUND, CONTROLLER_NOT_FOUND, COMPONENT_FAILED, ERROR. "
        "Afterwards the Animator component is checked with scene_parse and the controller name "
        "Unity read back is compared with the .controller file name."
    )
    script_name = _ANIMATOR_ASSIGN_SCRIPT_NAME
    execute_method = _ANIMATOR_ASSIGN_METHOD
    cli_timeout = _ANIMATOR_ASSIGN_TIMEOUT
    log_name = "unity_animator_assign.log"
    temp_prefix = "aether_animator_assign_"
    asset_suffix = ".controller"
    input_schema = {
        "type": "object",
        "properties": {
            "target": {
                "type": "string",
                "description": "Exact m_Name of the GameObject in the scene (e.g. Musuh).",
            },
            "controller_path": {
                "type": "string",
                "description": "Path of the .controller inside Assets/ (e.g. Assets/Animators/Musuh.controller).",
            },
            "scene_path": {
                "type": "string",
                "description": "Optional .unity scene (default Assets/Scenes/SampleScene.unity).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["target", "controller_path"],
    }

    @staticmethod
    def _status_reason(
        status: str, result: Dict[str, Any], go_name: str, controller: str
    ) -> str:
        if status == "NOT_FOUND":
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene (status Unity: NOT_FOUND)."
            )
        if status == "CONTROLLER_NOT_FOUND":
            return (
                f"AnimatorController '{controller}' tidak bisa dibaca Unity "
                "(status Unity: CONTROLLER_NOT_FOUND)."
            )
        if status == "COMPONENT_FAILED":
            return (
                f"Unity gagal menambahkan Animator ke '{go_name}' "
                "(status Unity: COMPONENT_FAILED)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        go_name = arguments.get("target")
        if not isinstance(go_name, str) or not go_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'target' berupa string yang tidak kosong."
            )
        go_name = go_name.strip()
        context: Dict[str, Any] = {"game_object": go_name}

        controller = self._resolve(arguments.get("controller_path"), argument="controller_path")
        context["controller"] = controller.as_posix()
        failure_payload = self._check_asset(controller, context)
        if failure_payload is not None:
            return failure_payload

        scene, failure_payload = self._scene_optional(arguments, context)
        if failure_payload is not None or scene is None:
            return failure_payload
        failure_payload = self._check_scene(scene, context)
        if failure_payload is not None:
            return failure_payload
        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        item, error = self._require_go(scene, go_name, context)
        if error is not None or item is None:
            return error

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_animator_assign_script(
                str(result_path),
                self._asset_arg(scene),
                go_name,
                self._asset_arg(controller),
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(
                st, res, go_name, self._asset_arg(controller)
            ),
        )
        if error_payload is not None:
            return error_payload

        result = run.get("result") or {}
        problems: List[str] = []
        controller_name = str(result.get("controller_name") or "")
        if controller_name != controller.stem:
            problems.append(
                f"Animator.runtimeAnimatorController.name terbaca {controller_name!r}, "
                f"bukan {controller.stem!r}"
            )
        guid_failure = self._guid_in_scene(scene, _asset_guid(controller), "animator controller")
        if guid_failure:
            problems.append(guid_failure)
        component_failure, file_id = self._verify_component(scene, go_name, "Animator", context)
        if component_failure:
            problems.append(component_failure)
        if problems:
            return self._error(
                "Verifikasi animator gagal: " + "; ".join(problems),
                unity_status=status,
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "game_object": go_name,
            "controller": controller.as_posix(),
            "controller_name": controller.stem,
            "file_id": file_id,
            "animator_added": bool(result.get("added")),
            "assigned": True,
            "unity_status": status,
            "unity_result": result,
            "scene_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


# ---------------------------------------------------------------------------
# 23. navmesh_bake (WRITE: NavMeshBuilder.BuildNavMesh + SaveScene lewat CLI)
# ---------------------------------------------------------------------------
_NAVMESH_BAKE_SCRIPT_NAME = "AetherTools_NavMeshBake.cs"
_NAVMESH_BAKE_METHOD = "AetherTools_NavMeshBake.Bake"
_NAVMESH_BAKE_TIMEOUT = 180

#: Nama GameObject yang wajib ada sebelum NavMesh di-bake (geometri dasar).
NAVMESH_GROUND_NAME = "Ground"

_NAVMESH_BAKE_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.navmesh_bake (deleted again).
using System;
using System.IO;
using System.Reflection;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_NavMeshBake
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string GroundName = @"Ground";
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string IntField(string key, int value)
    {
        return Quote + key + Quote + ": " + value.ToString();
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    // NavMesh API dicari lewat reflection supaya script sementara SELALU bisa
    // dikompilasi (modul AI tidak tersedia -> status jelas, bukan crash compile).
    private static MethodInfo FindStatic(string typeName, string methodName)
    {
        Type type = Type.GetType(typeName);
        if (type == null)
        {
            foreach (Assembly assembly in AppDomain.CurrentDomain.GetAssemblies())
            {
                Type candidate = assembly.GetType(typeName, false);
                if (candidate != null) { type = candidate; break; }
            }
        }
        if (type == null) { return null; }
        return type.GetMethod(
            methodName,
            BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static,
            null,
            Type.EmptyTypes,
            null);
    }

    private static int TriangulationLength(string fieldName)
    {
        MethodInfo calculate = FindStatic("UnityEngine.AI.NavMesh", "CalculateTriangulation");
        if (calculate == null) { return 0; }
        object triangulation = calculate.Invoke(null, null);
        if (triangulation == null) { return 0; }
        FieldInfo field = triangulation.GetType().GetField(fieldName);
        if (field == null) { return 0; }
        Array array = field.GetValue(triangulation) as Array;
        return array != null ? array.Length : 0;
    }

    public static void Bake()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            if (GameObject.Find(GroundName) == null)
            {
                WriteResult(Payload(
                    Field("status", "NO_GROUND"),
                    Field("scene", Esc(ScenePath)),
                    Field("reason", Esc("scene tidak punya GameObject bernama 'Ground'"))));
                return;
            }

            MethodInfo build = FindStatic("UnityEditor.AI.NavMeshBuilder", "BuildNavMesh");
            if (build == null)
            {
                WriteResult(Payload(
                    Field("status", "NAVMESH_MODULE_MISSING"),
                    Field("scene", Esc(ScenePath))));
                return;
            }

            build.Invoke(null, null);

            int vertices = TriangulationLength("vertices");
            int indices = TriangulationLength("indices");
            int triangles = indices / 3;

            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            WriteResult(Payload(
                Field("status", vertices > 0 ? "ok" : "NAVMESH_EMPTY"),
                Field("scene", Esc(ScenePath)),
                IntField("vertices", vertices),
                IntField("triangles", triangles),
                BoolField("saved", saved)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_navmesh_bake_script(result_path: str, scene_arg: str) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_NavMeshBake.cs``."""
    return _NAVMESH_BAKE_SCRIPT_TEMPLATE.replace(
        "__RESULT__", _verbatim(result_path)
    ).replace("__SCENE__", _verbatim(scene_arg))


class NavMeshBakeTool(_UnityCliAssetTool):
    name = NAMESPACE + "navmesh_bake"
    description = (
        "Bake the scene NavMesh by driving the installed Unity Editor from the command line: a "
        "temporary Assets/Editor/AetherTools_NavMeshBake.cs script is written "
        "(EditorSceneManager.OpenScene -> require a GameObject named 'Ground' -> "
        "UnityEditor.AI.NavMeshBuilder.BuildNavMesh() -> read the baked NavMesh back through "
        "UnityEngine.AI.NavMesh.CalculateTriangulation() -> EditorSceneManager.SaveScene), "
        "Unity runs in batchmode (-batchmode -nographics -quit -projectPath <workspace> "
        "-executeMethod AetherTools_NavMeshBake.Bake -logFile <temp log>, 180s timeout) and the "
        "script plus its .meta are removed again afterwards. The NavMesh API is invoked through "
        "reflection so the temporary script always compiles even when the AI module is missing "
        "(status NAVMESH_MODULE_MISSING instead of a crash). Args: scene_name (e.g. SampleScene, "
        "or a path ending in .unity), editor_path (Unity.exe). A scene without a 'Ground' "
        "GameObject answers a clear NO_GROUND error and Unity is not launched. Unity statuses: "
        "ok, NO_GROUND, NAVMESH_MODULE_MISSING, NAVMESH_EMPTY, ERROR. Afterwards the baked "
        "NavMesh must report at least one vertex/triangle."
    )
    script_name = _NAVMESH_BAKE_SCRIPT_NAME
    execute_method = _NAVMESH_BAKE_METHOD
    cli_timeout = _NAVMESH_BAKE_TIMEOUT
    log_name = "unity_navmesh_bake.log"
    temp_prefix = "aether_navmesh_bake_"
    asset_suffix = ".unity"
    input_schema = {
        "type": "object",
        "properties": {
            "scene_name": {
                "type": "string",
                "description": "Scene name (e.g. SampleScene) or a path ending in .unity.",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["scene_name"],
    }

    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any], scene_label: str) -> str:
        if status == "NO_GROUND":
            return (
                f"Scene '{scene_label}' belum punya GameObject bernama "
                f"'{NAVMESH_GROUND_NAME}' — tidak ada geometri untuk di-bake "
                "(status Unity: NO_GROUND). Buat Ground dulu (scene_create)."
            )
        if status == "NAVMESH_MODULE_MISSING":
            return (
                "Modul AI Unity (UnityEditor.AI.NavMeshBuilder) tidak tersedia di editor ini — "
                "NavMesh tidak bisa di-bake (status Unity: NAVMESH_MODULE_MISSING)."
            )
        if status == "NAVMESH_EMPTY":
            return (
                "Unity selesai membangun NavMesh tetapi hasilnya kosong (0 vertex) — "
                "periksa collider / NavMeshSettings scene (status Unity: NAVMESH_EMPTY)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    @staticmethod
    def _count(result: Dict[str, Any], key: str) -> int:
        raw = result.get(key)
        if isinstance(raw, bool):
            return 0
        if isinstance(raw, (int, float)):
            return int(raw)
        try:
            return int(str(raw))
        except Exception:  # noqa: BLE001 - nilai tidak terbaca
            return 0

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        context: Dict[str, Any] = {}
        scene, failure_payload = self._scene_by_name(arguments.get("scene_name"), context)
        if failure_payload is not None or scene is None:
            return failure_payload
        failure_payload = self._check_scene(scene, context)
        if failure_payload is not None:
            return failure_payload
        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        item, error = self._require_go(scene, NAVMESH_GROUND_NAME, context)
        if error is not None or item is None:
            return self._error(
                f"Scene '{scene.name}' belum punya GameObject bernama "
                f"'{NAVMESH_GROUND_NAME}' — NavMesh tidak di-bake "
                "(status: NO_GROUND). Buat Ground dulu (scene_create).",
                unity_status="NO_GROUND",
                **context,
            )

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_navmesh_bake_script(
                str(result_path), self._asset_arg(scene)
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(st, res, scene.name),
        )
        if error_payload is not None:
            return error_payload

        result = run.get("result") or {}
        vertices = self._count(result, "vertices")
        triangles = self._count(result, "triangles")
        if vertices <= 0:
            return self._error(
                "Verifikasi NavMesh gagal: Unity melaporkan 0 vertex NavMesh setelah bake "
                "(status: NAVMESH_EMPTY) — periksa collider / NavMeshSettings scene.",
                unity_status="NAVMESH_EMPTY",
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "ground": NAVMESH_GROUND_NAME,
            "navmesh_vertices": vertices,
            "navmesh_triangles": triangles,
            "navmesh_data_created": True,
            "saved": bool(result.get("saved")),
            "navmesh_verified": True,
            "unity_status": status,
            "unity_result": result,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


# ---------------------------------------------------------------------------
# 24. particle_set (WRITE: warna/speed/size/lifetime/shape/emission lewat CLI)
# ---------------------------------------------------------------------------
_PARTICLE_SET_SCRIPT_NAME = "AetherTools_ParticleSet.cs"
_PARTICLE_SET_METHOD = "AetherTools_ParticleSet.SetParticle"
_PARTICLE_SET_TIMEOUT = 120

_PARTICLE_SET_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.particle_set (deleted again).
using System;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_ParticleSet
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string ObjectName = @"__OBJECT__";
    private const bool SphereFlag = __SPHERE__;
    private const float SpeedValue = __SPEED__;
    private const float SizeValue = __SIZE__;
    private const float LifetimeValue = __LIFETIME__;
    private const float RateValue = __RATE__;
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string NumberField(string key, float value)
    {
        return Quote + key + Quote + ": " + value.ToString("R", CultureInfo.InvariantCulture);
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static string ObjectFileId(GameObject go)
    {
        try
        {
            string raw = GlobalObjectId.GetGlobalObjectIdSlow(go).ToString();
            string[] bits = raw.Split('-');
            if (bits.Length >= 2) { return bits[bits.Length - 2]; }
        }
        catch (Exception) { }
        return "";
    }

    public static void SetParticle()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject go = GameObject.Find(ObjectName);
            if (go == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("game_object", Esc(ObjectName))));
                return;
            }

            string fileId = ObjectFileId(go);
            ParticleSystem system = go.GetComponent<ParticleSystem>();
            bool added = false;
            if (system == null)
            {
                system = go.AddComponent<ParticleSystem>();
                added = true;
            }
            if (system == null)
            {
                WriteResult(Payload(
                    Field("status", "COMPONENT_FAILED"),
                    Field("game_object", Esc(ObjectName))));
                return;
            }

            ParticleSystem.MainModule main = system.main;
            main.startColor = new Color(__COLOR__);
            main.startSpeed = SpeedValue;
            main.startSize = SizeValue;
            main.startLifetime = LifetimeValue;

            ParticleSystem.ShapeModule shape = system.shape;
            shape.enabled = true;
            shape.shapeType = SphereFlag
                ? ParticleSystemShapeType.Sphere
                : ParticleSystemShapeType.Cone;

            ParticleSystem.EmissionModule emission = system.emission;
            emission.enabled = true;
            emission.rateOverTime = RateValue;

            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            Color colorNow = system.main.startColor.color;
            WriteResult(Payload(
                Field("status", "ok"),
                Field("game_object", Esc(ObjectName)),
                Field("shape", Esc(system.shape.shapeType.ToString())),
                Field("file_id", Esc(fileId)),
                BoolField("added", added),
                BoolField("saved", saved),
                NumberField("r", colorNow.r),
                NumberField("g", colorNow.g),
                NumberField("b", colorNow.b),
                NumberField("a", colorNow.a),
                NumberField("speed", system.main.startSpeed.constant),
                NumberField("size", system.main.startSize.constant),
                NumberField("lifetime", system.main.startLifetime.constant),
                NumberField("emission", system.emission.rateOverTime.constant)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_particle_set_script(
    result_path: str,
    scene_arg: str,
    go_name: str,
    color: "tuple[float, float, float, float]",
    speed: float,
    size: float,
    lifetime: float,
    rate: float,
    shape: str,
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_ParticleSet.cs``."""
    return (
        _PARTICLE_SET_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__OBJECT__", _verbatim(go_name))
        .replace("__COLOR__", _color_literal(color))
        .replace("__SPHERE__", "true" if shape == "Sphere" else "false")
        .replace("__SPEED__", _cs_float(speed))
        .replace("__SIZE__", _cs_float(size))
        .replace("__LIFETIME__", _cs_float(lifetime))
        .replace("__RATE__", _cs_float(rate))
    )


class ParticleSetTool(_UnityCliAssetTool):
    name = NAMESPACE + "particle_set"
    description = (
        "Configure a GameObject's ParticleSystem (added when missing) by driving the installed "
        "Unity Editor from the command line: a temporary "
        "Assets/Editor/AetherTools_ParticleSet.cs script is written (GameObject.Find -> "
        "GetComponent<ParticleSystem>() ?? AddComponent<ParticleSystem>() -> main.startColor / "
        "startSpeed / startSize / startLifetime -> shape.shapeType (Cone|Sphere) -> "
        "emission.rateOverTime -> EditorSceneManager.SaveScene), Unity runs in batchmode "
        "(-batchmode -nographics -quit -projectPath <workspace> -executeMethod "
        "AetherTools_ParticleSet.SetParticle -logFile <temp log>, 120s timeout) and the script "
        "plus its .meta are removed again afterwards. Args: target (exact m_Name), color "
        "('#FF4500'), speed, size, lifetime, shape (Cone|Sphere), emission (rate over time), "
        "optional scene_path (default Assets/Scenes/SampleScene.unity), editor_path (Unity.exe). "
        "Unity statuses: ok, NOT_FOUND, COMPONENT_FAILED, ERROR. Afterwards the ParticleSystem "
        "component is checked with scene_parse and the settings Unity read back (color rgba, "
        "speed, size, lifetime, shape, emission) are compared with the request."
    )
    script_name = _PARTICLE_SET_SCRIPT_NAME
    execute_method = _PARTICLE_SET_METHOD
    cli_timeout = _PARTICLE_SET_TIMEOUT
    log_name = "unity_particle_set.log"
    temp_prefix = "aether_particle_set_"
    asset_suffix = ".unity"
    input_schema = {
        "type": "object",
        "properties": {
            "target": {
                "type": "string",
                "description": "Exact m_Name of the GameObject in the scene (e.g. Api).",
            },
            "color": {
                "type": "string",
                "description": "Hex color '#FF4500' (6 digit) or '#FF4500FF' (8 digit).",
            },
            "speed": {
                "type": "number",
                "description": "main.startSpeed (e.g. 7).",
            },
            "size": {
                "type": "number",
                "description": "main.startSize (e.g. 0.5).",
            },
            "lifetime": {
                "type": "number",
                "description": "main.startLifetime (e.g. 0.5).",
            },
            "shape": {
                "type": "string",
                "description": "shape.shapeType: Cone | Sphere.",
            },
            "emission": {
                "type": "number",
                "description": "emission.rateOverTime (particles per second, e.g. 20).",
            },
            "scene_path": {
                "type": "string",
                "description": "Optional .unity scene (default Assets/Scenes/SampleScene.unity).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["target", "color", "speed", "size", "lifetime", "shape", "emission"],
    }

    #: Toleransi perbandingan nilai read-back Unity (float / channel warna 1/255).
    VALUE_TOLERANCE = 0.02

    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any], go_name: str) -> str:
        if status == "NOT_FOUND":
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene (status Unity: NOT_FOUND)."
            )
        if status == "COMPONENT_FAILED":
            return (
                f"Unity gagal menambahkan ParticleSystem ke '{go_name}' "
                "(status Unity: COMPONENT_FAILED)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    @staticmethod
    def _number(value: Any, key: str, *, minimum: float = 0.0) -> "tuple[Optional[float], str]":
        """Validasi angka argumen (finite, >= ``minimum``)."""
        if isinstance(value, bool) or value is None:
            return None, f"argumen '{key}' wajib berupa angka (>= {minimum})."
        try:
            number = float(value)
        except Exception:  # noqa: BLE001 - validasi argumen
            return None, f"argumen '{key}' bukan angka yang valid (dapat: {value!r})."
        if number != number or number in (float("inf"), float("-inf")):
            return None, f"argumen '{key}' harus angka finite."
        if number < minimum:
            return None, f"argumen '{key}' harus >= {minimum} (dapat: {number})."
        return number, ""

    @staticmethod
    def _shape_name(value: Any) -> "tuple[str, str]":
        if not isinstance(value, str) or not value.strip():
            return "", "argumen 'shape' wajib diisi (Cone atau Sphere)."
        text = value.strip()
        for known in PARTICLE_SHAPES:
            if text.lower() == known.lower():
                return known, ""
        return "", (
            f"argumen 'shape' harus salah satu dari: {', '.join(PARTICLE_SHAPES)} "
            f"(dapat: {value!r})."
        )

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        go_name = arguments.get("target")
        if not isinstance(go_name, str) or not go_name.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'target' berupa string yang tidak kosong."
            )
        go_name = go_name.strip()
        context: Dict[str, Any] = {"game_object": go_name}

        color, failure = _hex_color(arguments.get("color"))
        if failure:
            return self._error(f"Argumen 'color' tidak valid: {failure}", **context)
        speed, failure = self._number(arguments.get("speed"), "speed")
        if failure or speed is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        size, failure = self._number(arguments.get("size"), "size", minimum=0.0001)
        if failure or size is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        lifetime, failure = self._number(arguments.get("lifetime"), "lifetime", minimum=0.0001)
        if failure or lifetime is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        rate, failure = self._number(arguments.get("emission"), "emission")
        if failure or rate is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        shape, failure = self._shape_name(arguments.get("shape"))
        if failure or not shape:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        context["shape"] = shape

        scene, failure_payload = self._scene_optional(arguments, context)
        if failure_payload is not None or scene is None:
            return failure_payload
        failure_payload = self._check_scene(scene, context)
        if failure_payload is not None:
            return failure_payload
        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        item, error = self._require_go(scene, go_name, context)
        if error is not None or item is None:
            return error

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_particle_set_script(
                str(result_path),
                self._asset_arg(scene),
                go_name,
                color,
                float(speed),
                float(size),
                float(lifetime),
                float(rate),
                shape,
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(st, res, go_name),
        )
        if error_payload is not None:
            return error_payload

        result = run.get("result") or {}
        problems: List[str] = []
        for channel, expected in zip(("r", "g", "b", "a"), color):
            got = self._as_number(result.get(channel))
            if got is None or abs(got - expected) > self.VALUE_TOLERANCE:
                problems.append(
                    f"warna.{channel} terbaca {result.get(channel)!r}, bukan {expected!r}"
                )
        for key, expected in (
            ("speed", float(speed)),
            ("size", float(size)),
            ("lifetime", float(lifetime)),
            ("emission", float(rate)),
        ):
            got = self._as_number(result.get(key))
            if got is None or abs(got - expected) > self.VALUE_TOLERANCE:
                problems.append(f"{key} terbaca {result.get(key)!r}, bukan {expected!r}")
        shape_now = str(result.get("shape") or "")
        if shape_now != shape:
            problems.append(f"shape terbaca {shape_now!r}, bukan {shape!r}")
        component_failure, file_id = self._verify_component(
            scene, go_name, "ParticleSystem", context
        )
        if component_failure:
            problems.append(component_failure)
        if problems:
            return self._error(
                "Verifikasi particle gagal: " + "; ".join(problems),
                unity_status=status,
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "game_object": go_name,
            "file_id": file_id,
            "color": "#%02X%02X%02X"
            % (
                round(color[0] * 255),
                round(color[1] * 255),
                round(color[2] * 255),
            ),
            "speed": float(speed),
            "size": float(size),
            "lifetime": float(lifetime),
            "shape": shape,
            "emission": float(rate),
            "particle_system_added": bool(result.get("added")),
            "particle_set": True,
            "unity_status": status,
            "unity_result": result,
            "scene_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }

    @staticmethod
    def _as_number(value: Any) -> Optional[float]:
        if isinstance(value, bool) or value is None:
            return None
        try:
            return float(value)
        except Exception:  # noqa: BLE001 - nilai tidak terbaca
            return None


def build_scene_set_parent_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 13th (write) Unity tool: ``unity3d.coder.scene_set_parent``."""
    if root is not None:
        set_injected_root(root)
    return SceneSetParentTool(service, root=root)


def build_scene_set_tag_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 14th (write) Unity tool: ``unity3d.coder.scene_set_tag``."""
    if root is not None:
        set_injected_root(root)
    return SceneSetTagTool(service, root=root)


def build_scene_add_component_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 15th (write) Unity tool: ``unity3d.coder.scene_add_component``."""
    if root is not None:
        set_injected_root(root)
    return SceneAddComponentTool(service, root=root)


def build_prefab_set_field_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 16th (write) Unity tool: ``unity3d.coder.prefab_set_field``."""
    if root is not None:
        set_injected_root(root)
    return PrefabSetFieldTool(service, root=root)


def build_asset_import_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 17th (write) Unity tool: ``unity3d.coder.asset_import``."""
    if root is not None:
        set_injected_root(root)
    return AssetImportTool(service, root=root)


def build_prefab_create_from_fbx_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 18th (write) Unity tool: ``unity3d.coder.prefab_create_from_fbx``."""
    if root is not None:
        set_injected_root(root)
    return PrefabCreateFromFbxTool(service, root=root)


def build_prefab_instantiate_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 19th (write) Unity tool: ``unity3d.coder.prefab_instantiate``."""
    if root is not None:
        set_injected_root(root)
    return PrefabInstantiateTool(service, root=root)


def build_material_assign_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 20th (write) Unity tool: ``unity3d.coder.material_assign``."""
    if root is not None:
        set_injected_root(root)
    return MaterialAssignTool(service, root=root)


def build_audio_set_clip_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 21st (write) Unity tool: ``unity3d.coder.audio_set_clip``."""
    if root is not None:
        set_injected_root(root)
    return AudioSetClipTool(service, root=root)


def build_animator_assign_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 22nd (write) Unity tool: ``unity3d.coder.animator_assign``."""
    if root is not None:
        set_injected_root(root)
    return AnimatorAssignTool(service, root=root)


def build_navmesh_bake_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 23rd (write) Unity tool: ``unity3d.coder.navmesh_bake``."""
    if root is not None:
        set_injected_root(root)
    return NavMeshBakeTool(service, root=root)


def build_particle_set_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 24th (write) Unity tool: ``unity3d.coder.particle_set``."""
    if root is not None:
        set_injected_root(root)
    return ParticleSetTool(service, root=root)


# ---------------------------------------------------------------------------
# 25..28. terrain tools (WRITE: TerrainData lewat Unity batchmode CLI)
# ---------------------------------------------------------------------------
#: Blok bantuan C# yang dipakai bersama 4 template Terrain (JSON result writer).
_TERRAIN_CS_HELPERS = r'''
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < value.Length; i++)
        {
            char c = value[i];
            if (c == '\\') { sb.Append("\\\\"); }
            else if (c == '"') { sb.Append("\\\""); }
            else if (c == '\n') { sb.Append("\\n"); }
            else if (c == '\r') { sb.Append("\\r"); }
            else if (c == '\t') { sb.Append("\\t"); }
            else if (c < 32) { sb.Append(" "); }
            else { sb.Append(c); }
        }
        return sb.ToString();
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string NumberField(string key, float value)
    {
        return Quote + key + Quote + ": " + value.ToString("R", CultureInfo.InvariantCulture);
    }

    private static string IntField(string key, int value)
    {
        return Quote + key + Quote + ": " + value.ToString(CultureInfo.InvariantCulture);
    }

    private static string ArrayField(string key, int[] values)
    {
        StringBuilder sb = new StringBuilder();
        sb.Append("[");
        for (int i = 0; i < values.Length; i++)
        {
            if (i > 0) { sb.Append(", "); }
            sb.Append(values[i].ToString(CultureInfo.InvariantCulture));
        }
        sb.Append("]");
        return Quote + key + Quote + ": " + sb.ToString();
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static string ObjectFileId(GameObject go)
    {
        try
        {
            string raw = GlobalObjectId.GetGlobalObjectIdSlow(go).ToString();
            string[] bits = raw.Split('-');
            if (bits.Length >= 2) { return bits[bits.Length - 2]; }
        }
        catch (Exception) { }
        return "";
    }
'''

_TERRAIN_CREATE_SCRIPT_NAME = "AetherTools_TerrainCreate.cs"
_TERRAIN_CREATE_METHOD = "AetherTools_TerrainCreate.CreateTerrain"
_TERRAIN_CREATE_TIMEOUT = 120

_TERRAIN_SET_HEIGHT_SCRIPT_NAME = "AetherTools_TerrainSetHeight.cs"
_TERRAIN_SET_HEIGHT_METHOD = "AetherTools_TerrainSetHeight.SetHeight"
_TERRAIN_SET_HEIGHT_TIMEOUT = 180

_TERRAIN_PAINT_SCRIPT_NAME = "AetherTools_TerrainPaint.cs"
_TERRAIN_PAINT_METHOD = "AetherTools_TerrainPaint.Paint"
_TERRAIN_PAINT_TIMEOUT = 180

_TERRAIN_PLACE_TREE_SCRIPT_NAME = "AetherTools_TerrainPlaceTree.cs"
_TERRAIN_PLACE_TREE_METHOD = "AetherTools_TerrainPlaceTree.PlaceTree"
_TERRAIN_PLACE_TREE_TIMEOUT = 180

#: Mode yang didukung ``unity3d.coder.terrain_set_height``.
TERRAIN_HEIGHT_MODES = ("raise", "lower", "flatten", "smooth", "custom")

#: Suffix file gambar yang diterima ``texture_paths`` (``terrain_paint``).
TERRAIN_TEXTURE_SUFFIXES = (
    ".png",
    ".jpg",
    ".jpeg",
    ".tga",
    ".bmp",
    ".psd",
    ".tif",
    ".tiff",
)

#: Folder aset Terrain (TerrainData / TerrainLayer) di bawah ``Assets/``.
TERRAIN_DATA_FOLDER = "Assets/Terrain"

_TERRAIN_CREATE_SCRIPT_TEMPLATE = (
    r'''// Temporary script generated by AETHER unity3d.coder.terrain_create (deleted again).
using System;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_TerrainCreate
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string TerrainName = @"__TERRAIN__";
    private const string DataFolder = "Assets/Terrain";
    private const float WidthValue = __WIDTH__;
    private const float LengthValue = __LENGTH__;
    private const float HeightMaxValue = __HEIGHT__;
'''
    + _TERRAIN_CS_HELPERS
    + r'''
    public static void CreateTerrain()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject existing = GameObject.Find(TerrainName);
            if (existing != null)
            {
                WriteResult(Payload(
                    Field("status", "ALREADY_EXISTS"),
                    Field("terrain_name", Esc(TerrainName))));
                return;
            }

            if (!AssetDatabase.IsValidFolder(DataFolder))
            {
                AssetDatabase.CreateFolder("Assets", "Terrain");
            }
            string assetPath = DataFolder + "/" + TerrainName + ".asset";

            TerrainData data = new TerrainData();
            data.size = new Vector3(WidthValue, HeightMaxValue, LengthValue);
            data.heightmapResolution = 513;
            AssetDatabase.CreateAsset(data, assetPath);

            GameObject go = Terrain.CreateTerrainGameObject(data);
            go.name = TerrainName;
            Terrain terrain = go.GetComponent<Terrain>();
            if (terrain == null)
            {
                terrain = go.AddComponent<Terrain>();
            }
            terrain.terrainData = data;
            TerrainCollider collider = go.GetComponent<TerrainCollider>();
            if (collider == null)
            {
                collider = go.AddComponent<TerrainCollider>();
            }
            collider.terrainData = data;

            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            TerrainData now = terrain.terrainData;
            if (now == null)
            {
                WriteResult(Payload(
                    Field("status", "COMPONENT_FAILED"),
                    Field("terrain_name", Esc(TerrainName))));
                return;
            }
            TerrainData reloaded = AssetDatabase.LoadAssetAtPath<TerrainData>(assetPath);
            WriteResult(Payload(
                Field("status", "ok"),
                Field("terrain_name", Esc(TerrainName)),
                Field("terrain_data", Esc(assetPath)),
                Field("file_id", Esc(ObjectFileId(go))),
                BoolField("terrain_data_created", reloaded != null),
                BoolField("saved", saved),
                NumberField("width", now.size.x),
                NumberField("depth", now.size.z),
                NumberField("height", now.size.y),
                IntField("heightmap_resolution", now.heightmapResolution)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''
)

_TERRAIN_SET_HEIGHT_SCRIPT_TEMPLATE = (
    r'''// Temporary script generated by AETHER unity3d.coder.terrain_set_height (deleted again).
using System;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_TerrainSetHeight
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string TerrainName = @"__TERRAIN__";
    private const string ModeName = @"__MODE__";
    private const float CenterX = __CENTER_X__;
    private const float CenterZ = __CENTER_Z__;
    private const float Radius = __RADIUS__;
    private const float Strength = __STRENGTH__;
    private const float TargetHeight = __TARGET__;
'''
    + _TERRAIN_CS_HELPERS
    + r'''
    private static float NeighborAverage(float[,] source, int i, int j, int res, float maxY)
    {
        float sum = 0f;
        int count = 0;
        for (int dj = -1; dj <= 1; dj++)
        {
            for (int di = -1; di <= 1; di++)
            {
                if (di == 0 && dj == 0) { continue; }
                int ni = i + di;
                int nj = j + dj;
                if (ni < 0 || nj < 0 || ni >= res || nj >= res) { continue; }
                sum += source[nj, ni] * maxY;
                count++;
            }
        }
        return count > 0 ? sum / count : source[j, i] * maxY;
    }

    public static void SetHeight()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject go = GameObject.Find(TerrainName);
            Terrain terrain = go == null ? null : go.GetComponent<Terrain>();
            if (terrain == null || terrain.terrainData == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("terrain_name", Esc(TerrainName))));
                return;
            }

            TerrainData data = terrain.terrainData;
            int res = data.heightmapResolution;
            float sizeX = data.size.x;
            float sizeZ = data.size.z;
            float maxY = data.size.y;
            if (res < 2 || sizeX <= 0f || sizeZ <= 0f || maxY <= 0f)
            {
                WriteResult(Payload(
                    Field("status", "INVALID_TERRAIN"),
                    Field("terrain_name", Esc(TerrainName))));
                return;
            }

            float[,] heights = data.GetHeights(0, 0, res, res);
            float[,] original = (float[,])heights.Clone();

            int ci = Mathf.Clamp(Mathf.RoundToInt(CenterX / sizeX * (res - 1)), 0, res - 1);
            int cj = Mathf.Clamp(Mathf.RoundToInt(CenterZ / sizeZ * (res - 1)), 0, res - 1);
            float centerSampleX = (float)ci / (res - 1) * sizeX;
            float centerSampleZ = (float)cj / (res - 1) * sizeZ;
            float centerDistance = Mathf.Sqrt(
                (centerSampleX - CenterX) * (centerSampleX - CenterX)
                + (centerSampleZ - CenterZ) * (centerSampleZ - CenterZ));
            float centerFalloff = Radius > 0f ? 1f - (centerDistance / Radius) : 0f;
            if (centerFalloff < 0f) { centerFalloff = 0f; }
            float centerBefore = original[cj, ci] * maxY;

            int changed = 0;
            int insideCount = 0;
            float insideMin = float.MaxValue;
            float insideMax = float.MinValue;

            for (int j = 0; j < res; j++)
            {
                float z = (float)j / (res - 1) * sizeZ;
                for (int i = 0; i < res; i++)
                {
                    float x = (float)i / (res - 1) * sizeX;
                    float dx = x - CenterX;
                    float dz = z - CenterZ;
                    float dist = Mathf.Sqrt(dx * dx + dz * dz);
                    if (dist > Radius) { continue; }
                    float t = Radius > 0f ? 1f - (dist / Radius) : 1f;
                    float world = original[j, i] * maxY;
                    float value = world;
                    if (ModeName == "flatten")
                    {
                        value = TargetHeight;
                    }
                    else if (ModeName == "custom")
                    {
                        value = TargetHeight + Strength * t;
                    }
                    else if (ModeName == "smooth")
                    {
                        value = NeighborAverage(original, i, j, res, maxY);
                    }
                    else if (ModeName == "lower")
                    {
                        value = world - Strength * t;
                    }
                    else
                    {
                        value = world + Strength * t;
                    }
                    if (value < 0f) { value = 0f; }
                    if (value > maxY) { value = maxY; }
                    float normalized = value / maxY;
                    if (Mathf.Abs(normalized - original[j, i]) > 1e-6f)
                    {
                        heights[j, i] = normalized;
                        changed++;
                    }
                    if (value < insideMin) { insideMin = value; }
                    if (value > insideMax) { insideMax = value; }
                    insideCount++;
                }
            }

            data.SetHeights(0, 0, heights);
            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            float[,] after = data.GetHeights(0, 0, res, res);
            float centerAfter = after[cj, ci] * maxY;
            float expectedDelta;
            if (ModeName == "flatten")
            {
                expectedDelta = TargetHeight - centerBefore;
            }
            else if (ModeName == "custom")
            {
                expectedDelta = (TargetHeight + Strength * centerFalloff) - centerBefore;
            }
            else if (ModeName == "lower")
            {
                expectedDelta = -(Strength * centerFalloff);
            }
            else if (ModeName == "smooth")
            {
                float neighbor = NeighborAverage(original, ci, cj, res, maxY);
                if (neighbor < 0f) { neighbor = 0f; }
                if (neighbor > maxY) { neighbor = maxY; }
                expectedDelta = neighbor - centerBefore;
            }
            else
            {
                expectedDelta = Strength * centerFalloff;
            }

            // Sample pinggir: sudut terjauh dari titik tengah (harus tidak berubah).
            int edgeI = 0;
            int edgeJ = 0;
            float edgeBest = -1f;
            int[] candI = new int[] { 0, res - 1, 0, res - 1 };
            int[] candJ = new int[] { 0, 0, res - 1, res - 1 };
            for (int k = 0; k < 4; k++)
            {
                float ex = (float)candI[k] / (res - 1) * sizeX;
                float ez = (float)candJ[k] / (res - 1) * sizeZ;
                float ed = Mathf.Sqrt((ex - CenterX) * (ex - CenterX) + (ez - CenterZ) * (ez - CenterZ));
                if (ed > edgeBest) { edgeBest = ed; edgeI = candI[k]; edgeJ = candJ[k]; }
            }
            float edgeBefore = original[edgeJ, edgeI] * maxY;
            float edgeAfter = after[edgeJ, edgeI] * maxY;

            if (insideCount == 0)
            {
                insideMin = 0f;
                insideMax = 0f;
            }

            WriteResult(Payload(
                Field("status", "ok"),
                Field("terrain_name", Esc(TerrainName)),
                Field("mode", Esc(ModeName)),
                Field("terrain_data", Esc(AssetDatabase.GetAssetPath(data))),
                IntField("heightmap_resolution", res),
                IntField("changed", changed),
                IntField("inside_count", insideCount),
                NumberField("center_sample_x", centerSampleX),
                NumberField("center_sample_z", centerSampleZ),
                NumberField("center_distance", centerDistance),
                NumberField("center_before", centerBefore),
                NumberField("center_after", centerAfter),
                NumberField("expected_center_delta", expectedDelta),
                NumberField("inside_min_after", insideMin),
                NumberField("inside_max_after", insideMax),
                NumberField("edge_before", edgeBefore),
                NumberField("edge_after", edgeAfter),
                NumberField("edge_distance", edgeBest),
                BoolField("edge_outside", edgeBest > Radius),
                BoolField("saved", saved)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''
)

_TERRAIN_PAINT_SCRIPT_TEMPLATE = (
    r'''// Temporary script generated by AETHER unity3d.coder.terrain_paint (deleted again).
using System;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_TerrainPaint
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string TerrainName = @"__TERRAIN__";
    private const string LayerFolder = "Assets/Terrain/Layers";
    private static readonly float[] RangeMin = new float[] { __RANGE_MIN__ };
    private static readonly float[] RangeMax = new float[] { __RANGE_MAX__ };
    private static readonly int[] RangeLayer = new int[] { __RANGE_LAYER__ };
    private static readonly string[] TexturePaths = new string[] { __TEXTURE_PATHS__ };
'''
    + _TERRAIN_CS_HELPERS
    + r'''
    private static int WinnerFor(float height)
    {
        int winner = -1;
        float bestMax = float.MinValue;
        for (int k = 0; k < RangeLayer.Length; k++)
        {
            if (height < RangeMin[k] - 0.0001f) { continue; }
            if (height > RangeMax[k] + 0.0001f) { continue; }
            if (RangeMax[k] >= bestMax)
            {
                bestMax = RangeMax[k];
                winner = RangeLayer[k];
            }
        }
        return winner;
    }

    private static int DominantLayer(float[,,] alpha, int j, int i, int layerCount)
    {
        int best = 0;
        float bestValue = alpha[j, i, 0];
        for (int k = 1; k < layerCount; k++)
        {
            if (alpha[j, i, k] > bestValue)
            {
                bestValue = alpha[j, i, k];
                best = k;
            }
        }
        return best;
    }

    public static void Paint()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject go = GameObject.Find(TerrainName);
            Terrain terrain = go == null ? null : go.GetComponent<Terrain>();
            if (terrain == null || terrain.terrainData == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("terrain_name", Esc(TerrainName))));
                return;
            }
            TerrainData data = terrain.terrainData;

            int layerCount = TexturePaths.Length;
            if (!AssetDatabase.IsValidFolder("Assets/Terrain"))
            {
                AssetDatabase.CreateFolder("Assets", "Terrain");
            }
            if (!AssetDatabase.IsValidFolder(LayerFolder))
            {
                AssetDatabase.CreateFolder("Assets/Terrain", "Layers");
            }
            TerrainLayer[] layers = new TerrainLayer[layerCount];
            for (int k = 0; k < layerCount; k++)
            {
                string texPath = TexturePaths[k];
                Texture2D tex = AssetDatabase.LoadAssetAtPath<Texture2D>(texPath);
                if (tex == null)
                {
                    WriteResult(Payload(
                        Field("status", "TEXTURE_NOT_FOUND"),
                        Field("texture_path", Esc(texPath))));
                    return;
                }
                string layerPath = LayerFolder + "/" + Path.GetFileNameWithoutExtension(texPath) + ".terrainlayer";
                TerrainLayer layer = AssetDatabase.LoadAssetAtPath<TerrainLayer>(layerPath);
                if (layer == null)
                {
                    layer = new TerrainLayer();
                    layer.diffuseTexture = tex;
                    layer.tileSize = new Vector2(2f, 2f);
                    AssetDatabase.CreateAsset(layer, layerPath);
                }
                else
                {
                    layer.diffuseTexture = tex;
                }
                layers[k] = layer;
            }
            data.terrainLayers = layers;

            int aRes = data.alphamapResolution;
            if (aRes < 2)
            {
                aRes = 2;
                data.alphamapResolution = aRes;
            }
            float[,,] source = data.GetAlphamaps(0, 0, aRes, aRes);
            int sourceLayers = source.GetLength(2);
            float[,,] alpha = new float[aRes, aRes, layerCount];
            for (int j = 0; j < aRes; j++)
            {
                for (int i = 0; i < aRes; i++)
                {
                    for (int k = 0; k < layerCount; k++)
                    {
                        alpha[j, i, k] = k < sourceLayers ? source[j, i, k] : (k == 0 ? 1f : 0f);
                    }
                }
            }

            int totalCells = 0;
            int unmatched = 0;
            int[] layerCells = new int[layerCount];
            for (int j = 0; j < aRes; j++)
            {
                float v = aRes > 1 ? (float)j / (aRes - 1) : 0f;
                for (int i = 0; i < aRes; i++)
                {
                    float u = aRes > 1 ? (float)i / (aRes - 1) : 0f;
                    float height = data.GetInterpolatedHeight(u, v);
                    int winner = WinnerFor(height);
                    totalCells++;
                    if (winner < 0) { unmatched++; continue; }
                    for (int k = 0; k < layerCount; k++)
                    {
                        alpha[j, i, k] = (k == winner) ? 1f : 0f;
                    }
                    layerCells[winner]++;
                }
            }

            data.SetAlphamaps(0, 0, alpha);
            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            float[,,] readBack = data.GetAlphamaps(0, 0, aRes, aRes);
            int mismatches = 0;
            int verified = 0;
            for (int j = 0; j < aRes; j++)
            {
                float v = aRes > 1 ? (float)j / (aRes - 1) : 0f;
                for (int i = 0; i < aRes; i++)
                {
                    float u = aRes > 1 ? (float)i / (aRes - 1) : 0f;
                    float height = data.GetInterpolatedHeight(u, v);
                    int expected = WinnerFor(height);
                    if (expected < 0) { continue; }
                    int best = DominantLayer(readBack, j, i, layerCount);
                    float bestValue = readBack[j, i, best];
                    verified++;
                    if (best != expected || bestValue < 0.99f) { mismatches++; }
                }
            }

            WriteResult(Payload(
                Field("status", "ok"),
                Field("terrain_name", Esc(TerrainName)),
                Field("terrain_data", Esc(AssetDatabase.GetAssetPath(data))),
                IntField("layer_count", layerCount),
                IntField("alphamap_resolution", aRes),
                IntField("total_cells", totalCells),
                IntField("verified_cells", verified),
                IntField("unmatched_cells", unmatched),
                IntField("mismatches", mismatches),
                ArrayField("layer_cells", layerCells),
                BoolField("saved", saved)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''
)

_TERRAIN_PLACE_TREE_SCRIPT_TEMPLATE = (
    r'''// Temporary script generated by AETHER unity3d.coder.terrain_place_tree (deleted again).
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_TerrainPlaceTree
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string TerrainName = @"__TERRAIN__";
    private const string PrefabPath = @"__PREFAB__";
    private const int CountValue = __COUNT__;
    private const float HeightMinValue = __HEIGHT_MIN__;
    private const float HeightMaxValue = __HEIGHT_MAX__;
    private const float MinDistanceValue = __MIN_DISTANCE__;
    private const int SeedValue = __SEED__;
'''
    + _TERRAIN_CS_HELPERS
    + r'''
    public static void PlaceTree()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject go = GameObject.Find(TerrainName);
            Terrain terrain = go == null ? null : go.GetComponent<Terrain>();
            if (terrain == null || terrain.terrainData == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("terrain_name", Esc(TerrainName))));
                return;
            }
            GameObject prefab = AssetDatabase.LoadAssetAtPath<GameObject>(PrefabPath);
            if (prefab == null)
            {
                WriteResult(Payload(
                    Field("status", "PREFAB_NOT_FOUND"),
                    Field("tree_prefab", Esc(PrefabPath))));
                return;
            }

            TerrainData data = terrain.terrainData;
            float sizeX = data.size.x;
            float sizeZ = data.size.z;
            float maxY = data.size.y;
            if (sizeX <= 0f || sizeZ <= 0f || maxY <= 0f)
            {
                WriteResult(Payload(
                    Field("status", "INVALID_TERRAIN"),
                    Field("terrain_name", Esc(TerrainName))));
                return;
            }

            TreePrototype[] prototypes = data.treePrototypes ?? new TreePrototype[0];
            int prototypeIndex = -1;
            for (int k = 0; k < prototypes.Length; k++)
            {
                if (prototypes[k] != null && prototypes[k].prefab == prefab)
                {
                    prototypeIndex = k;
                    break;
                }
            }
            if (prototypeIndex < 0)
            {
                TreePrototype[] grown = new TreePrototype[prototypes.Length + 1];
                for (int k = 0; k < prototypes.Length; k++) { grown[k] = prototypes[k]; }
                grown[prototypes.Length] = new TreePrototype { prefab = prefab };
                data.treePrototypes = grown;
                prototypeIndex = prototypes.Length;
            }
            data.RefreshPrototypes();

            int beforeCount = data.treeInstances.Length;
            System.Random rng = new System.Random(SeedValue);
            List<Vector3> placed = new List<Vector3>();
            int attempts = 0;
            int maxAttempts = CountValue * 40 + 200;
            while (placed.Count < CountValue && attempts < maxAttempts)
            {
                attempts++;
                float u = (float)rng.NextDouble();
                float v = (float)rng.NextDouble();
                float height = data.GetInterpolatedHeight(u, v);
                if (height < HeightMinValue || height > HeightMaxValue) { continue; }
                float worldX = u * sizeX;
                float worldZ = v * sizeZ;
                bool blocked = false;
                for (int k = 0; k < placed.Count; k++)
                {
                    float ox = placed[k].x - worldX;
                    float oz = placed[k].z - worldZ;
                    if (Mathf.Sqrt(ox * ox + oz * oz) <= MinDistanceValue)
                    {
                        blocked = true;
                        break;
                    }
                }
                if (blocked) { continue; }
                TreeInstance instance = new TreeInstance();
                instance.position = new Vector3(u, height / maxY, v);
                instance.prototypeIndex = prototypeIndex;
                instance.widthScale = 1f;
                instance.heightScale = 1f;
                instance.color = Color.white;
                instance.lightmapColor = Color.white;
                instance.rotation = (float)(rng.NextDouble() * 6.2831853);
                data.AddTreeInstance(instance);
                placed.Add(new Vector3(worldX, height, worldZ));
            }

            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            TreeInstance[] all = data.treeInstances;
            int afterCount = all.Length;
            int added = afterCount - beforeCount;
            if (added < 0) { added = 0; }
            float minH = float.MaxValue;
            float maxH = float.MinValue;
            float minPair = float.MaxValue;
            for (int k = beforeCount; k < afterCount; k++)
            {
                float hx = all[k].position.x * sizeX;
                float hz = all[k].position.z * sizeZ;
                float hy = all[k].position.y * maxY;
                if (hy < minH) { minH = hy; }
                if (hy > maxH) { maxH = hy; }
                for (int m = beforeCount; m < k; m++)
                {
                    float dx = all[m].position.x * sizeX - hx;
                    float dz = all[m].position.z * sizeZ - hz;
                    float d = Mathf.Sqrt(dx * dx + dz * dz);
                    if (d < minPair) { minPair = d; }
                }
            }
            if (added <= 0)
            {
                minH = 0f;
                maxH = 0f;
                minPair = 0f;
            }
            else if (added == 1)
            {
                minPair = 0f;
            }

            WriteResult(Payload(
                Field("status", "ok"),
                Field("terrain_name", Esc(TerrainName)),
                Field("tree_prefab", Esc(PrefabPath)),
                Field("terrain_data", Esc(AssetDatabase.GetAssetPath(data))),
                IntField("prototype_index", prototypeIndex),
                IntField("requested", CountValue),
                IntField("before_count", beforeCount),
                IntField("after_count", afterCount),
                IntField("added", added),
                NumberField("min_height", minH),
                NumberField("max_height", maxH),
                NumberField("min_pair_distance", minPair),
                BoolField("saved", saved)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''
)


def _build_terrain_create_script(
    result_path: str,
    scene_arg: str,
    terrain_name: str,
    width: float,
    length: float,
    height_max: float,
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_TerrainCreate.cs``."""
    return (
        _TERRAIN_CREATE_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__TERRAIN__", _verbatim(terrain_name))
        .replace("__WIDTH__", _cs_float(width))
        .replace("__LENGTH__", _cs_float(length))
        .replace("__HEIGHT__", _cs_float(height_max))
    )


def _build_terrain_set_height_script(
    result_path: str,
    scene_arg: str,
    terrain_name: str,
    mode: str,
    center_x: float,
    center_z: float,
    radius: float,
    strength: float,
    target_height: float,
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_TerrainSetHeight.cs``."""
    return (
        _TERRAIN_SET_HEIGHT_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__TERRAIN__", _verbatim(terrain_name))
        .replace("__MODE__", _verbatim(mode))
        .replace("__CENTER_X__", _cs_float(center_x))
        .replace("__CENTER_Z__", _cs_float(center_z))
        .replace("__RADIUS__", _cs_float(radius))
        .replace("__STRENGTH__", _cs_float(strength))
        .replace("__TARGET__", _cs_float(target_height))
    )


def _build_terrain_paint_script(
    result_path: str,
    scene_arg: str,
    terrain_name: str,
    texture_paths: "List[str]",
    ranges: "List[Dict[str, Any]]",
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_TerrainPaint.cs``."""
    mins = ", ".join(_cs_float(item["min_height"]) for item in ranges)
    maxs = ", ".join(_cs_float(item["max_height"]) for item in ranges)
    layers = ", ".join(str(int(item["texture_index"])) for item in ranges)
    paths = ", ".join(_cs_literal(item) for item in texture_paths)
    return (
        _TERRAIN_PAINT_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__TERRAIN__", _verbatim(terrain_name))
        .replace("__RANGE_MIN__", mins)
        .replace("__RANGE_MAX__", maxs)
        .replace("__RANGE_LAYER__", layers)
        .replace("__TEXTURE_PATHS__", paths)
    )


def _build_terrain_place_tree_script(
    result_path: str,
    scene_arg: str,
    terrain_name: str,
    prefab_arg: str,
    count: int,
    height_min: float,
    height_max: float,
    min_distance: float,
    seed: int,
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_TerrainPlaceTree.cs``."""
    return (
        _TERRAIN_PLACE_TREE_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__TERRAIN__", _verbatim(terrain_name))
        .replace("__PREFAB__", _verbatim(prefab_arg))
        .replace("__COUNT__", str(int(count)))
        .replace("__HEIGHT_MIN__", _cs_float(height_min))
        .replace("__HEIGHT_MAX__", _cs_float(height_max))
        .replace("__MIN_DISTANCE__", _cs_float(min_distance))
        .replace("__SEED__", str(int(seed)))
    )


class _UnityTerrainTool(_UnityCliAssetTool):
    """Plumbing tambahan tool ke-25..ke-28 (Terrain, additive).

    Kelas BARU (subclass dari :class:`_UnityCliAssetTool`) supaya 24 tool lama
    tidak tersentuh: hanya menambah helper resolusi scene + pencarian objek
    Terrain + parsing angka untuk argumen Terrain.
    """

    #: Toleransi angka tinggi (satuan world) hasil read-back Unity.
    VALUE_TOLERANCE = 0.05
    #: Toleransi "tinggi pinggir tidak berubah".
    EDGE_TOLERANCE = 0.0001

    # -- scene / terrain helpers -----------------------------------------
    def _terrain_scene(
        self, arguments: Dict[str, Any], context: Dict[str, Any]
    ) -> "tuple[Optional[Path], Optional[Dict[str, Any]]]":
        """``scene_name`` (nama/path) bila ada, kalau tidak ``scene_path``."""
        raw = arguments.get("scene_name")
        text = raw.strip() if isinstance(raw, str) else ""
        if text:
            return self._scene_by_name(text, context)
        return self._scene_optional(arguments, context)

    def _require_terrain(
        self, scene: Path, terrain_name: str, context: Dict[str, Any]
    ) -> "tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]":
        """``(item, None)`` bila GameObject ``terrain_name`` ada di scene."""
        matches, failure = self._matches(scene, terrain_name)
        if matches is None:
            return None, self._error(
                f"Tidak bisa memeriksa Terrain '{terrain_name}': {failure}", **context
            )
        if not matches:
            return None, self._error(
                f"Terrain '{terrain_name}' tidak ditemukan di scene '{scene.name}' "
                f"(status: NOT_FOUND) — {self._short_name} dibatalkan.",
                unity_status="NOT_FOUND",
                **context,
            )
        if len(matches) > 1:
            return None, self._error(
                f"scene_parse menemukan {len(matches)} GameObject bernama '{terrain_name}' "
                "(duplikat) — pakai nama yang unik.",
                **context,
            )
        return matches[0], None

    def _verify_terrain_object(
        self, scene: Path, terrain_name: str, context: Dict[str, Any]
    ) -> "tuple[str, str]":
        """'' bila GameObject Terrain ada di scene (komponen Terrain/Collider)."""
        item, error = self._require_terrain(scene, terrain_name, context)
        if error is not None or item is None:
            return str((error or {}).get("reason") or "verifikasi Terrain gagal"), ""
        file_id = str(item.get("file_id") or "")
        labels = self._go_components(item)
        if "Terrain" not in labels and "TerrainCollider" not in labels:
            return (
                f"GameObject '{terrain_name}' ada di scene tetapi tidak punya komponen "
                f"Terrain/TerrainCollider ({labels!r}) menurut scene_parse.",
                file_id,
            )
        return "", file_id

    # -- argumen ----------------------------------------------------------
    @staticmethod
    def _number(
        value: Any,
        key: str,
        *,
        required: bool = True,
        default: float = 0.0,
        strictly_positive: bool = False,
        minimum: Optional[float] = None,
    ) -> "tuple[Optional[float], str]":
        """Validasi angka argumen (finite, opsional batas bawah)."""
        if value is None and not required:
            return float(default), ""
        if isinstance(value, bool) or value is None:
            return None, f"argumen '{key}' wajib berupa angka."
        try:
            number = float(value)
        except Exception:  # noqa: BLE001 - validasi argumen
            return None, f"argumen '{key}' bukan angka yang valid (dapat: {value!r})."
        if number != number or number in (float("inf"), float("-inf")):
            return None, f"argumen '{key}' harus angka finite."
        if strictly_positive and number <= 0.0:
            return None, f"argumen '{key}' harus > 0 (dapat: {number})."
        if minimum is not None and number < minimum:
            return None, f"argumen '{key}' harus >= {minimum} (dapat: {number})."
        return number, ""

    @staticmethod
    def _int_arg(
        value: Any, key: str, *, minimum: Optional[int] = None, maximum: Optional[int] = None
    ) -> "tuple[Optional[int], str]":
        """Validasi argumen bilangan bulat."""
        if isinstance(value, bool) or value is None:
            return None, f"argumen '{key}' wajib berupa bilangan bulat."
        if isinstance(value, float):
            if value != int(value):
                return None, f"argumen '{key}' harus bilangan bulat (dapat: {value!r})."
            number = int(value)
        elif isinstance(value, int):
            number = value
        elif isinstance(value, str) and value.strip().lstrip("+-").isdigit():
            number = int(value.strip())
        else:
            return None, f"argumen '{key}' bukan bilangan bulat yang valid (dapat: {value!r})."
        if minimum is not None and number < minimum:
            return None, f"argumen '{key}' harus >= {minimum} (dapat: {number})."
        if maximum is not None and number > maximum:
            return None, f"argumen '{key}' harus <= {maximum} (dapat: {number})."
        return number, ""

    @staticmethod
    def _as_number(value: Any) -> Optional[float]:
        if isinstance(value, bool) or value is None:
            return None
        try:
            return float(value)
        except Exception:  # noqa: BLE001 - nilai tidak terbaca
            return None

    @staticmethod
    def _as_int(value: Any) -> Optional[int]:
        if isinstance(value, bool) or value is None:
            return None
        try:
            if isinstance(value, str):
                return int(value.strip())
            return int(float(value))
        except Exception:  # noqa: BLE001 - nilai tidak terbaca
            return None

    @staticmethod
    def _terrain_name_arg(arguments: Dict[str, Any], tool_name: str) -> str:
        """``terrain_name`` wajib: string tidak kosong (else ToolValidationError)."""
        raw = arguments.get("terrain_name")
        if not isinstance(raw, str) or not raw.strip():
            raise ToolValidationError(
                f"Tool '{tool_name}' membutuhkan argumen 'terrain_name' berupa string "
                "yang tidak kosong."
            )
        return raw.strip()


class TerrainCreateTool(_UnityTerrainTool):
    name = NAMESPACE + "terrain_create"
    description = (
        "Create a Terrain in a Unity scene by driving the installed Unity Editor from the "
        "command line: a temporary Assets/Editor/AetherTools_TerrainCreate.cs script is written "
        "(EditorSceneManager.OpenScene -> reject an existing GameObject with the same name "
        "(ALREADY_EXISTS) -> new TerrainData with size = (width, height_max, length) saved as "
        "Assets/Terrain/<terrain_name>.asset -> Terrain.CreateTerrainGameObject(terrainData) -> "
        "GameObject + Terrain + TerrainCollider -> EditorSceneManager.SaveScene), Unity runs in "
        "batchmode (-batchmode -nographics -quit -projectPath <workspace> -executeMethod "
        "AetherTools_TerrainCreate.CreateTerrain -logFile <temp log>, 120s timeout) and the "
        "script plus its .meta are removed again afterwards. Args: scene_name (e.g. SampleScene, "
        "or a path ending in .unity), terrain_name (GameObject name, e.g. Terrain_Pulau), width, "
        "length, height_max, editor_path (Unity.exe). Unity statuses: ok, ALREADY_EXISTS, "
        "COMPONENT_FAILED, ERROR. Afterwards the Terrain GameObject is checked in the scene "
        "YAML and the TerrainData read back by Unity (size + asset path) is compared with the "
        "request. Close the Unity Editor first (HandleProjectAlreadyOpen)."
    )
    script_name = _TERRAIN_CREATE_SCRIPT_NAME
    execute_method = _TERRAIN_CREATE_METHOD
    cli_timeout = _TERRAIN_CREATE_TIMEOUT
    log_name = "unity_terrain_create.log"
    temp_prefix = "aether_terrain_create_"
    asset_suffix = ".unity"
    input_schema = {
        "type": "object",
        "properties": {
            "scene_name": {
                "type": "string",
                "description": "Scene name (e.g. SampleScene) or a path ending in .unity.",
            },
            "terrain_name": {
                "type": "string",
                "description": "Name of the new Terrain GameObject (e.g. Terrain_Pulau).",
            },
            "width": {
                "type": "number",
                "description": "Terrain size.x in world units (e.g. 100).",
            },
            "length": {
                "type": "number",
                "description": "Terrain size.z in world units (e.g. 100).",
            },
            "height_max": {
                "type": "number",
                "description": "Terrain size.y (maximum height) in world units (e.g. 10).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["scene_name", "terrain_name", "width", "length", "height_max"],
    }

    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any], terrain_name: str) -> str:
        if status == "ALREADY_EXISTS":
            return (
                f"Terrain '{terrain_name}' sudah ada di scene — tidak dibuat ulang "
                "(status Unity: ALREADY_EXISTS)."
            )
        if status == "COMPONENT_FAILED":
            return (
                f"Terrain '{terrain_name}' dibuat tetapi TerrainData/komponen Terrain tidak "
                "bisa dibaca balik (status Unity: COMPONENT_FAILED)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        context: Dict[str, Any] = {}
        scene, failure_payload = self._scene_by_name(arguments.get("scene_name"), context)
        if failure_payload is not None or scene is None:
            return failure_payload
        failure_payload = self._check_scene(scene, context)
        if failure_payload is not None:
            return failure_payload

        terrain_name = self._terrain_name_arg(arguments, self.name)
        context["terrain_name"] = terrain_name

        width, failure = self._number(arguments.get("width"), "width", strictly_positive=True)
        if failure or width is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        length, failure = self._number(arguments.get("length"), "length", strictly_positive=True)
        if failure or length is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        height_max, failure = self._number(
            arguments.get("height_max"), "height_max", strictly_positive=True
        )
        if failure or height_max is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)

        existing, failure = self._matches(scene, terrain_name)
        if existing is None:
            return self._error(f"Tidak bisa memeriksa scene: {failure}", **context)
        if existing:
            return self._error(
                f"Terrain '{terrain_name}' sudah ada di scene '{scene.name}' — tidak dibuat "
                "ulang (status: ALREADY_EXISTS).",
                unity_status="ALREADY_EXISTS",
                **context,
            )

        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_terrain_create_script(
                str(result_path),
                self._asset_arg(scene),
                terrain_name,
                float(width),
                float(length),
                float(height_max),
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(st, res, terrain_name),
        )
        if error_payload is not None:
            return error_payload

        result = run.get("result") or {}
        problems: List[str] = []
        reported_name = str(result.get("terrain_name") or terrain_name)
        if reported_name != terrain_name:
            problems.append(
                f"nama terrain terbaca {reported_name!r}, bukan {terrain_name!r}"
            )
        asset_path = str(result.get("terrain_data") or "")
        if not asset_path.lower().endswith(".asset"):
            problems.append(
                f"TerrainData tidak tersimpan sebagai aset .asset (terbaca {asset_path!r})"
            )
        if not result.get("terrain_data_created"):
            problems.append("TerrainData tidak bisa dimuat balik dari AssetDatabase")
        for key, expected in (
            ("width", float(width)),
            ("depth", float(length)),
            ("height", float(height_max)),
        ):
            got = self._as_number(result.get(key))
            if got is None or abs(got - expected) > self.VALUE_TOLERANCE:
                problems.append(f"size.{key} terbaca {result.get(key)!r}, bukan {expected!r}")
        verify_failure, file_id = self._verify_terrain_object(scene, terrain_name, context)
        if verify_failure:
            problems.append(verify_failure)
        if problems:
            return self._error(
                "Verifikasi terrain gagal: " + "; ".join(problems),
                unity_status=status,
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "terrain_name": terrain_name,
            "terrain_data": asset_path,
            "file_id": file_id,
            "width": float(width),
            "length": float(length),
            "height_max": float(height_max),
            "terrain_data_created": bool(result.get("terrain_data_created")),
            "saved": bool(result.get("saved")),
            "unity_status": status,
            "unity_result": result,
            "scene_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


class TerrainSetHeightTool(_UnityTerrainTool):
    name = NAMESPACE + "terrain_set_height"
    description = (
        "Reshape one Terrain region by driving the installed Unity Editor from the command "
        "line: a temporary Assets/Editor/AetherTools_TerrainSetHeight.cs script is written "
        "(EditorSceneManager.OpenScene -> TerrainData.GetHeights() -> edit the 2D array inside "
        "a radius -> TerrainData.SetHeights() -> EditorSceneManager.SaveScene). Formulas "
        "(distance d from the center, radius R): raise: h += strength * (1 - d/R); lower: "
        "h -= strength * (1 - d/R); flatten: h = target_height; smooth: h = average of the 8 "
        "neighbours (one blur pass, computed from the original array); custom: h = "
        "target_height + strength * (1 - d/R). Unity runs in batchmode (-batchmode -nographics "
        "-quit -projectPath <workspace> -executeMethod "
        "AetherTools_TerrainSetHeight.SetHeight -logFile <temp log>, 180s timeout) and the "
        "script plus its .meta are removed again afterwards. Args: terrain_name, mode "
        "(raise|lower|flatten|smooth|custom), center_x, center_z (world XZ), radius, strength "
        "(raise/lower/custom), target_height (flatten/custom), optional scene_name/scene_path, "
        "editor_path (Unity.exe). Unity statuses: ok, NOT_FOUND, INVALID_TERRAIN, ERROR. "
        "Afterwards GetHeights() is read back and the center/edge heights are compared with "
        "the formula (the edge sample outside the radius must stay unchanged)."
    )
    script_name = _TERRAIN_SET_HEIGHT_SCRIPT_NAME
    execute_method = _TERRAIN_SET_HEIGHT_METHOD
    cli_timeout = _TERRAIN_SET_HEIGHT_TIMEOUT
    log_name = "unity_terrain_set_height.log"
    temp_prefix = "aether_terrain_set_height_"
    asset_suffix = ".unity"
    input_schema = {
        "type": "object",
        "properties": {
            "terrain_name": {
                "type": "string",
                "description": "Name of the Terrain GameObject (e.g. Terrain_Pulau).",
            },
            "mode": {
                "type": "string",
                "description": "raise | lower | flatten | smooth | custom.",
            },
            "center_x": {
                "type": "number",
                "description": "Center X in terrain world units (e.g. 50).",
            },
            "center_z": {
                "type": "number",
                "description": "Center Z in terrain world units (e.g. 50).",
            },
            "radius": {
                "type": "number",
                "description": "Effect radius in world units (e.g. 20).",
            },
            "strength": {
                "type": "number",
                "description": "Height delta at the center in world units (raise/lower/custom).",
            },
            "target_height": {
                "type": "number",
                "description": "Target height in world units (flatten/custom).",
            },
            "scene_name": {
                "type": "string",
                "description": "Optional scene name or path ending in .unity.",
            },
            "scene_path": {
                "type": "string",
                "description": "Optional .unity scene (default Assets/Scenes/SampleScene.unity).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["terrain_name", "mode", "center_x", "center_z", "radius"],
    }

    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any], terrain_name: str) -> str:
        if status == "NOT_FOUND":
            return (
                f"Terrain '{terrain_name}' tidak ditemukan di scene (status Unity: NOT_FOUND)."
            )
        if status == "INVALID_TERRAIN":
            return (
                f"TerrainData '{terrain_name}' tidak valid (ukuran/resolusi nol) — "
                "tidak bisa diubah (status Unity: INVALID_TERRAIN)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    @staticmethod
    def _mode_name(value: Any) -> "tuple[str, str]":
        if not isinstance(value, str) or not value.strip():
            return "", (
                "argumen 'mode' wajib diisi ("
                + " | ".join(TERRAIN_HEIGHT_MODES)
                + ")."
            )
        text = value.strip()
        for known in TERRAIN_HEIGHT_MODES:
            if text.lower() == known:
                return known, ""
        return "", (
            f"argumen 'mode' harus salah satu dari: {', '.join(TERRAIN_HEIGHT_MODES)} "
            f"(dapat: {value!r})."
        )

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        context: Dict[str, Any] = {}
        terrain_name = self._terrain_name_arg(arguments, self.name)
        context["terrain_name"] = terrain_name

        mode, failure = self._mode_name(arguments.get("mode"))
        if failure or not mode:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        context["mode"] = mode

        center_x, failure = self._number(arguments.get("center_x"), "center_x")
        if failure or center_x is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        center_z, failure = self._number(arguments.get("center_z"), "center_z")
        if failure or center_z is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        radius, failure = self._number(arguments.get("radius"), "radius", strictly_positive=True)
        if failure or radius is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)

        needs_strength = mode in ("raise", "lower", "custom")
        needs_target = mode in ("flatten", "custom")
        if needs_strength and arguments.get("strength") is None:
            return self._error(
                f"Argumen 'strength' wajib untuk mode '{mode}' "
                f"(besar perubahan tinggi di tengah, mis. 5).",
                **context,
            )
        if needs_target and arguments.get("target_height") is None:
            return self._error(
                f"Argumen 'target_height' wajib untuk mode '{mode}' (mis. 3).", **context
            )
        strength, failure = self._number(
            arguments.get("strength"),
            "strength",
            required=False,
            default=0.0,
            strictly_positive=mode in ("raise", "lower"),
            minimum=0.0 if mode in ("raise", "lower") else None,
        )
        if failure or strength is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        target_height, failure = self._number(
            arguments.get("target_height"), "target_height", required=False, default=0.0
        )
        if failure or target_height is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        context["radius"] = float(radius)

        scene, failure_payload = self._terrain_scene(arguments, context)
        if failure_payload is not None or scene is None:
            return failure_payload
        failure_payload = self._check_scene(scene, context)
        if failure_payload is not None:
            return failure_payload
        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        item, error = self._require_terrain(scene, terrain_name, context)
        if error is not None or item is None:
            return error

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_terrain_set_height_script(
                str(result_path),
                self._asset_arg(scene),
                terrain_name,
                mode,
                float(center_x),
                float(center_z),
                float(radius),
                float(strength),
                float(target_height),
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(st, res, terrain_name),
        )
        if error_payload is not None:
            return error_payload

        result = run.get("result") or {}
        problems: List[str] = []
        reported_mode = str(result.get("mode") or "")
        if reported_mode != mode:
            problems.append(f"mode terbaca {reported_mode!r}, bukan {mode!r}")

        center_before = self._as_number(result.get("center_before"))
        center_after = self._as_number(result.get("center_after"))
        expected_delta = self._as_number(result.get("expected_center_delta"))
        edge_before = self._as_number(result.get("edge_before"))
        edge_after = self._as_number(result.get("edge_after"))
        changed = self._as_int(result.get("changed"))
        inside_count = self._as_int(result.get("inside_count"))
        inside_min = self._as_number(result.get("inside_min_after"))
        inside_max = self._as_number(result.get("inside_max_after"))
        edge_outside = bool(result.get("edge_outside"))

        if center_before is None or center_after is None or expected_delta is None:
            problems.append("Unity tidak melaporkan tinggi tengah (center_before/center_after)")
        else:
            actual_delta = center_after - center_before
            if abs(actual_delta - expected_delta) > self.VALUE_TOLERANCE:
                problems.append(
                    f"perubahan tinggi di tengah {actual_delta:.4f}, seharusnya "
                    f"{expected_delta:.4f} (mode {mode})"
                )
        if mode == "flatten":
            if inside_count is None or inside_count <= 0 or inside_min is None or inside_max is None:
                problems.append("tidak ada titik di dalam radius untuk di-flatten")
            elif (
                abs(inside_min - float(target_height)) > self.VALUE_TOLERANCE
                or abs(inside_max - float(target_height)) > self.VALUE_TOLERANCE
            ):
                problems.append(
                    f"tinggi di dalam radius berkisar {inside_min:.4f}..{inside_max:.4f}, "
                    f"bukan {float(target_height)} (flatten)"
                )
        if edge_outside:
            if edge_before is None or edge_after is None:
                problems.append("Unity tidak melaporkan tinggi pinggir (edge)")
            elif abs(edge_after - edge_before) > self.EDGE_TOLERANCE:
                problems.append(
                    f"tinggi di luar radius berubah dari {edge_before:.4f} ke "
                    f"{edge_after:.4f} (pinggir seharusnya tetap)"
                )
        if mode == "smooth":
            if inside_count is None or inside_count <= 0:
                problems.append("tidak ada titik di dalam radius untuk di-smooth")
        elif changed is None or changed <= 0:
            problems.append("tidak ada titik yang berubah di dalam radius")
        verify_failure, file_id = self._verify_terrain_object(scene, terrain_name, context)
        if verify_failure:
            problems.append(verify_failure)
        if problems:
            return self._error(
                "Verifikasi terrain_set_height gagal: " + "; ".join(problems),
                unity_status=status,
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "terrain_name": terrain_name,
            "file_id": file_id,
            "mode": mode,
            "center_x": float(center_x),
            "center_z": float(center_z),
            "radius": float(radius),
            "strength": float(strength),
            "target_height": float(target_height),
            "center_before": center_before,
            "center_after": center_after,
            "center_delta": (center_after - center_before) if (
                center_before is not None and center_after is not None
            ) else None,
            "expected_center_delta": expected_delta,
            "edge_before": edge_before,
            "edge_after": edge_after,
            "edge_outside": edge_outside,
            "inside_count": inside_count,
            "changed_cells": changed,
            "heightmap_resolution": self._as_int(result.get("heightmap_resolution")),
            "saved": bool(result.get("saved")),
            "unity_status": status,
            "unity_result": result,
            "scene_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


class TerrainPaintTool(_UnityTerrainTool):
    name = NAMESPACE + "terrain_paint"
    description = (
        "Assign terrain layers by height by driving the installed Unity Editor from the "
        "command line: a temporary Assets/Editor/AetherTools_TerrainPaint.cs script is written "
        "(EditorSceneManager.OpenScene -> build TerrainLayer[] from texture_paths -> "
        "TerrainData.GetAlphamaps() -> rewrite the alpha 3D array from each cell height "
        "(TerrainData.GetInterpolatedHeight) using texture_map -> TerrainData.SetAlphamaps() "
        "-> EditorSceneManager.SaveScene). texture_map is a list of height ranges: either "
        "objects {min_height, max_height, texture_index} or strings "
        "'tinggi_min - tinggi_max -> texture_index' (e.g. '2-7->1'); texture_index points into "
        "texture_paths. Bounds are inclusive and when two ranges overlap the range with the "
        "highest max_height wins (tie: the later entry). Cells outside every range keep their "
        "current layer. Unity runs in batchmode (-batchmode -nographics -quit -projectPath "
        "<workspace> -executeMethod AetherTools_TerrainPaint.Paint -logFile <temp log>, 180s "
        "timeout) and the script plus its .meta are removed again afterwards. Args: "
        "terrain_name, texture_map, texture_paths (e.g. Assets/Textures/Rumput.png, "
        "Assets/Textures/Batu.png), optional scene_name/scene_path, editor_path (Unity.exe). "
        "Unity statuses: ok, NOT_FOUND, TEXTURE_NOT_FOUND, INVALID_TERRAIN, ERROR. Afterwards "
        "GetAlphamaps() is read back and every painted cell is compared with the height rule "
        "(mismatches must be 0)."
    )
    script_name = _TERRAIN_PAINT_SCRIPT_NAME
    execute_method = _TERRAIN_PAINT_METHOD
    cli_timeout = _TERRAIN_PAINT_TIMEOUT
    log_name = "unity_terrain_paint.log"
    temp_prefix = "aether_terrain_paint_"
    asset_suffix = ".unity"
    input_schema = {
        "type": "object",
        "properties": {
            "terrain_name": {
                "type": "string",
                "description": "Name of the Terrain GameObject (e.g. Terrain_Pulau).",
            },
            "texture_map": {
                "type": "array",
                "description": (
                    "Height range -> texture boundary. Items are objects "
                    "{min_height, max_height, texture_index} or strings "
                    "'tinggi_min - tinggi_max -> texture_index' (e.g. '2-7->1')."
                ),
                "items": {"type": ["object", "string"]},
            },
            "texture_paths": {
                "type": "array",
                "description": (
                    "Terrain textures inside Assets/, index = texture_index "
                    "(e.g. ['Assets/Textures/Rumput.png', 'Assets/Textures/Batu.png'])."
                ),
                "items": {"type": "string"},
            },
            "scene_name": {
                "type": "string",
                "description": "Optional scene name or path ending in .unity.",
            },
            "scene_path": {
                "type": "string",
                "description": "Optional .unity scene (default Assets/Scenes/SampleScene.unity).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["terrain_name", "texture_map", "texture_paths"],
    }

    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any], terrain_name: str) -> str:
        if status == "NOT_FOUND":
            return (
                f"Terrain '{terrain_name}' tidak ditemukan di scene (status Unity: NOT_FOUND)."
            )
        if status == "TEXTURE_NOT_FOUND":
            return (
                f"Texture '{result.get('texture_path') or '?'}' tidak bisa dimuat Unity "
                "(status Unity: TEXTURE_NOT_FOUND) — impor gambarnya dulu."
            )
        if status == "INVALID_TERRAIN":
            return (
                f"TerrainData '{terrain_name}' tidak valid (ukuran nol) — tidak bisa "
                "di-paint (status Unity: INVALID_TERRAIN)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    def _texture_asset(
        self, value: Any, index: int
    ) -> "tuple[str, str]":
        """Resolve satu ``texture_paths[i]`` ke path aset ``Assets/...``."""
        if not isinstance(value, str) or not value.strip():
            return "", f"texture_paths[{index}] harus berupa path yang tidak kosong."
        raw = value.strip().replace("\\", "/")
        try:
            resolved = self._resolve(raw, argument="texture_paths")
        except ToolValidationError as exc:
            return "", f"texture_paths[{index}] ditolak: {exc}"
        relative = self._asset_arg(resolved)
        if not relative.lower().startswith("assets/"):
            return "", (
                f"texture_paths[{index}] harus berada di bawah Assets/ agar bisa dimuat "
                f"AssetDatabase (dapat: {raw})."
            )
        if resolved.suffix.lower() not in TERRAIN_TEXTURE_SUFFIXES:
            return "", (
                f"texture_paths[{index}] harus file gambar "
                f"({', '.join(TERRAIN_TEXTURE_SUFFIXES)}) — dapat: {resolved.name}."
            )
        if not resolved.is_file():
            return "", f"texture_paths[{index}] tidak ditemukan: {relative}."
        return relative, ""

    @staticmethod
    def _range_entry(
        entry: Any, index: int, layer_count: int
    ) -> "tuple[Optional[Dict[str, Any]], str]":
        """Parse satu entri ``texture_map`` menjadi {min_height, max_height, texture_index}."""
        low_raw: Any = None
        high_raw: Any = None
        layer_raw: Any = None
        if isinstance(entry, dict):
            low_raw = entry.get("min_height", entry.get("min"))
            high_raw = entry.get("max_height", entry.get("max"))
            layer_raw = entry.get("texture_index", entry.get("index", entry.get("layer")))
        elif isinstance(entry, str):
            match = re.match(
                r"^\s*(-?\d+(?:\.\d+)?)\s*(?:-|\.\.|:)\s*(-?\d+(?:\.\d+)?)\s*(?:->|=>)\s*(\d+)\s*$",
                entry,
            )
            if not match:
                return None, (
                    f"texture_map[{index}] tidak bisa dibaca ({entry!r}); pakai bentuk "
                    "'tinggi_min - tinggi_max -> texture_index' (mis. '2-7->1') atau object "
                    "{min_height, max_height, texture_index}."
                )
            low_raw, high_raw, layer_raw = match.group(1), match.group(2), match.group(3)
        else:
            return None, (
                f"texture_map[{index}] harus berupa object {{min_height, max_height, "
                "texture_index}} atau string 'tinggi_min - tinggi_max -> texture_index'."
            )
        try:
            low = float(low_raw)
            high = float(high_raw)
        except Exception:  # noqa: BLE001 - validasi argumen
            return None, (
                f"texture_map[{index}] harus punya batas tinggi berupa angka "
                f"(dapat min={low_raw!r}, max={high_raw!r})."
            )
        if low != low or high != high or low in (float("inf"), float("-inf")) or high in (
            float("inf"),
            float("-inf"),
        ):
            return None, f"texture_map[{index}] batas tingginya harus angka finite."
        if high < low:
            return None, (
                f"texture_map[{index}] tidak valid: max_height {high} < min_height {low}."
            )
        if isinstance(layer_raw, bool) or layer_raw is None:
            return None, (
                f"texture_map[{index}] wajib punya 'texture_index' berupa bilangan bulat."
            )
        try:
            if isinstance(layer_raw, float):
                if layer_raw != int(layer_raw):
                    raise ValueError
                layer = int(layer_raw)
            elif isinstance(layer_raw, int):
                layer = layer_raw
            elif isinstance(layer_raw, str) and layer_raw.strip().lstrip("+-").isdigit():
                layer = int(layer_raw.strip())
            else:
                raise ValueError
        except Exception:  # noqa: BLE001 - validasi argumen
            return None, (
                f"texture_map[{index}].texture_index bukan bilangan bulat yang valid "
                f"(dapat: {layer_raw!r})."
            )
        if layer < 0 or layer >= layer_count:
            return None, (
                f"texture_map[{index}].texture_index={layer} di luar jangkauan "
                f"texture_paths (0..{layer_count - 1})."
            )
        return {"min_height": low, "max_height": high, "texture_index": layer}, ""

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        context: Dict[str, Any] = {}
        terrain_name = self._terrain_name_arg(arguments, self.name)
        context["terrain_name"] = terrain_name

        raw_paths = arguments.get("texture_paths")
        if not isinstance(raw_paths, list) or not raw_paths:
            return self._error(
                "Argumen 'texture_paths' wajib berupa list path texture yang tidak kosong "
                "(mis. ['Assets/Textures/Rumput.png', 'Assets/Textures/Batu.png']).",
                **context,
            )
        texture_paths: List[str] = []
        for index, item in enumerate(raw_paths):
            relative, failure = self._texture_asset(item, index)
            if failure or not relative:
                return self._error(f"Argumen tidak valid: {failure}", **context)
            texture_paths.append(relative)

        raw_map = arguments.get("texture_map")
        if not isinstance(raw_map, list) or not raw_map:
            return self._error(
                "Argumen 'texture_map' wajib berupa list range tinggi -> texture_index "
                "(mis. [{\"min_height\": 2, \"max_height\": 7, \"texture_index\": 1}]).",
                **context,
            )
        ranges: List[Dict[str, Any]] = []
        for index, entry in enumerate(raw_map):
            parsed, failure = self._range_entry(entry, index, len(texture_paths))
            if failure or parsed is None:
                return self._error(f"Argumen tidak valid: {failure}", **context)
            ranges.append(parsed)
        context["texture_count"] = len(texture_paths)

        scene, failure_payload = self._terrain_scene(arguments, context)
        if failure_payload is not None or scene is None:
            return failure_payload
        failure_payload = self._check_scene(scene, context)
        if failure_payload is not None:
            return failure_payload
        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        item, error = self._require_terrain(scene, terrain_name, context)
        if error is not None or item is None:
            return error

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_terrain_paint_script(
                str(result_path),
                self._asset_arg(scene),
                terrain_name,
                texture_paths,
                ranges,
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(st, res, terrain_name),
        )
        if error_payload is not None:
            return error_payload

        result = run.get("result") or {}
        problems: List[str] = []
        layer_count = self._as_int(result.get("layer_count"))
        if layer_count != len(texture_paths):
            problems.append(
                f"jumlah layer terbaca {result.get('layer_count')!r}, seharusnya "
                f"{len(texture_paths)} (texture_paths)"
            )
        mismatches = self._as_int(result.get("mismatches"))
        if mismatches is None or mismatches != 0:
            problems.append(
                f"read-back alphamap tidak cocok dengan aturan tinggi pada "
                f"{result.get('mismatches')!r} titik"
            )
        total_cells = self._as_int(result.get("total_cells"))
        unmatched = self._as_int(result.get("unmatched_cells"))
        layer_cells = result.get("layer_cells")
        if not isinstance(layer_cells, list) or len(layer_cells) != len(texture_paths):
            problems.append(
                "layer_cells tidak dilaporkan per texture (dapat: "
                f"{layer_cells!r})"
            )
        elif total_cells is not None and unmatched is not None:
            counts = [self._as_int(value) or 0 for value in layer_cells]
            if sum(counts) + unmatched != total_cells:
                problems.append(
                    f"jumlah sel per layer ({sum(counts)}) + unmatched ({unmatched}) != "
                    f"total_cells ({total_cells})"
                )
        verify_failure, file_id = self._verify_terrain_object(scene, terrain_name, context)
        if verify_failure:
            problems.append(verify_failure)
        if problems:
            return self._error(
                "Verifikasi terrain_paint gagal: " + "; ".join(problems),
                unity_status=status,
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "terrain_name": terrain_name,
            "file_id": file_id,
            "texture_paths": texture_paths,
            "texture_map": ranges,
            "layer_count": layer_count,
            "alphamap_resolution": self._as_int(result.get("alphamap_resolution")),
            "total_cells": total_cells,
            "verified_cells": self._as_int(result.get("verified_cells")),
            "unmatched_cells": unmatched,
            "mismatches": mismatches,
            "layer_cells": layer_cells,
            "saved": bool(result.get("saved")),
            "unity_status": status,
            "unity_result": result,
            "scene_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


class TerrainPlaceTreeTool(_UnityTerrainTool):
    name = NAMESPACE + "terrain_place_tree"
    description = (
        "Scatter trees on a Terrain by driving the installed Unity Editor from the command "
        "line: a temporary Assets/Editor/AetherTools_TerrainPlaceTree.cs script is written "
        "(EditorSceneManager.OpenScene -> load the prefab -> append a TreePrototype -> "
        "System.Random(seed) picks normalized positions -> TerrainData.GetInterpolatedHeight "
        "must fall inside [height_min, height_max] -> the XZ distance to every already placed "
        "tree must be greater than min_distance -> TerrainData.AddTreeInstance() -> "
        "EditorSceneManager.SaveScene). Unity runs in batchmode (-batchmode -nographics -quit "
        "-projectPath <workspace> -executeMethod "
        "AetherTools_TerrainPlaceTree.PlaceTree -logFile <temp log>, 180s timeout) and the "
        "script plus its .meta are removed again afterwards. Args: terrain_name, "
        "tree_prefab_path (Assets/Prefabs/Pohon.prefab), count (e.g. 50), height_min (e.g. 2), "
        "height_max (e.g. 7), min_distance (e.g. 3), seed (e.g. 123 — same seed, same result), "
        "optional scene_name/scene_path, editor_path (Unity.exe). Unity statuses: ok, "
        "NOT_FOUND, PREFAB_NOT_FOUND, INVALID_TERRAIN, ERROR. Afterwards "
        "TerrainData.treeInstances is read back and the placed trees are compared with the "
        "requested height range and min_distance."
    )
    script_name = _TERRAIN_PLACE_TREE_SCRIPT_NAME
    execute_method = _TERRAIN_PLACE_TREE_METHOD
    cli_timeout = _TERRAIN_PLACE_TREE_TIMEOUT
    log_name = "unity_terrain_place_tree.log"
    temp_prefix = "aether_terrain_place_tree_"
    asset_suffix = ".unity"
    input_schema = {
        "type": "object",
        "properties": {
            "terrain_name": {
                "type": "string",
                "description": "Name of the Terrain GameObject (e.g. Terrain_Pulau).",
            },
            "tree_prefab_path": {
                "type": "string",
                "description": "Prefab inside Assets/ (e.g. Assets/Prefabs/Pohon.prefab).",
            },
            "count": {
                "type": "integer",
                "description": "How many trees to place (e.g. 50).",
            },
            "height_min": {
                "type": "number",
                "description": "Minimum terrain height for a tree in world units (e.g. 2).",
            },
            "height_max": {
                "type": "number",
                "description": "Maximum terrain height for a tree in world units (e.g. 7).",
            },
            "min_distance": {
                "type": "number",
                "description": "Minimum XZ distance between two trees (e.g. 3).",
            },
            "seed": {
                "type": "integer",
                "description": "Deterministic seed so repeated runs give the same layout (e.g. 123).",
            },
            "scene_name": {
                "type": "string",
                "description": "Optional scene name or path ending in .unity.",
            },
            "scene_path": {
                "type": "string",
                "description": "Optional .unity scene (default Assets/Scenes/SampleScene.unity).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": [
            "terrain_name",
            "tree_prefab_path",
            "count",
            "height_min",
            "height_max",
            "min_distance",
        ],
    }

    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any], terrain_name: str) -> str:
        if status == "NOT_FOUND":
            return (
                f"Terrain '{terrain_name}' tidak ditemukan di scene (status Unity: NOT_FOUND)."
            )
        if status == "PREFAB_NOT_FOUND":
            return (
                f"Prefab '{result.get('tree_prefab') or '?'}' tidak bisa dimuat Unity "
                "(status Unity: PREFAB_NOT_FOUND)."
            )
        if status == "INVALID_TERRAIN":
            return (
                f"TerrainData '{terrain_name}' tidak valid (ukuran nol) — tidak bisa "
                "ditanami pohon (status Unity: INVALID_TERRAIN)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        context: Dict[str, Any] = {}
        terrain_name = self._terrain_name_arg(arguments, self.name)
        context["terrain_name"] = terrain_name

        raw_prefab = arguments.get("tree_prefab_path")
        if not isinstance(raw_prefab, str) or not raw_prefab.strip():
            return self._error(
                "Argumen 'tree_prefab_path' wajib berupa path .prefab yang tidak kosong "
                "(mis. Assets/Prefabs/Pohon.prefab).",
                **context,
            )
        try:
            prefab = self._resolve(raw_prefab.strip(), argument="tree_prefab_path")
        except ToolValidationError as exc:
            return self._error(f"Argumen 'tree_prefab_path' ditolak: {exc}", **context)
        prefab_arg = self._asset_arg(prefab)
        context["tree_prefab"] = prefab_arg
        if not prefab_arg.lower().startswith("assets/"):
            return self._error(
                "Argumen 'tree_prefab_path' harus berada di bawah Assets/ agar bisa dimuat "
                f"AssetDatabase (dapat: {raw_prefab}).",
                **context,
            )
        failure_payload = self._check_asset_file(prefab, (".prefab",), "prefab", context)
        if failure_payload is not None:
            return failure_payload

        count, failure = self._int_arg(arguments.get("count"), "count", minimum=1)
        if failure or count is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        height_min, failure = self._number(arguments.get("height_min"), "height_min")
        if failure or height_min is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        height_max, failure = self._number(arguments.get("height_max"), "height_max")
        if failure or height_max is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        if float(height_max) < float(height_min):
            return self._error(
                f"Argumen tidak valid: height_max ({height_max}) lebih kecil dari "
                f"height_min ({height_min}).",
                **context,
            )
        min_distance, failure = self._number(
            arguments.get("min_distance"), "min_distance", minimum=0.0
        )
        if failure or min_distance is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        if arguments.get("seed") is None:
            seed = 0
        else:
            seed, failure = self._int_arg(
                arguments.get("seed"), "seed", minimum=-2147483647, maximum=2147483647
            )
            if failure or seed is None:
                return self._error(f"Argumen tidak valid: {failure}", **context)
        context["count"] = int(count)

        scene, failure_payload = self._terrain_scene(arguments, context)
        if failure_payload is not None or scene is None:
            return failure_payload
        failure_payload = self._check_scene(scene, context)
        if failure_payload is not None:
            return failure_payload
        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        item, error = self._require_terrain(scene, terrain_name, context)
        if error is not None or item is None:
            return error

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_terrain_place_tree_script(
                str(result_path),
                self._asset_arg(scene),
                terrain_name,
                prefab_arg,
                int(count),
                float(height_min),
                float(height_max),
                float(min_distance),
                int(seed),
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(st, res, terrain_name),
        )
        if error_payload is not None:
            return error_payload

        result = run.get("result") or {}
        problems: List[str] = []
        added = self._as_int(result.get("added"))
        before_count = self._as_int(result.get("before_count"))
        after_count = self._as_int(result.get("after_count"))
        min_height = self._as_number(result.get("min_height"))
        max_height = self._as_number(result.get("max_height"))
        min_pair = self._as_number(result.get("min_pair_distance"))

        if added is None or added <= 0:
            problems.append(
                "tidak ada pohon yang berhasil ditempatkan (cek height_min/height_max/"
                "min_distance terhadap tinggi terrain)"
            )
        if added is not None and added > int(count):
            problems.append(f"jumlah pohon ditambahkan {added} melebihi count {count}")
        if None in (before_count, after_count) or added is None:
            problems.append("Unity tidak melaporkan jumlah treeInstances (before/after)")
        elif after_count - before_count != added:
            problems.append(
                f"treeInstances bertambah {after_count - before_count}, dilaporkan added {added}"
            )
        if added is not None and added > 0:
            if min_height is None or max_height is None:
                problems.append("tinggi pohon hasil read-back tidak dilaporkan")
            else:
                if min_height < float(height_min) - self.VALUE_TOLERANCE:
                    problems.append(
                        f"ada pohon di ketinggian {min_height:.4f} (< height_min "
                        f"{float(height_min)})"
                    )
                if max_height > float(height_max) + self.VALUE_TOLERANCE:
                    problems.append(
                        f"ada pohon di ketinggian {max_height:.4f} (> height_max "
                        f"{float(height_max)})"
                    )
            if added >= 2:
                if min_pair is None:
                    problems.append("jarak antar pohon tidak dilaporkan")
                elif min_pair + self.EDGE_TOLERANCE < float(min_distance):
                    problems.append(
                        f"jarak antar pohon minimum {min_pair:.4f} <= min_distance "
                        f"{float(min_distance)}"
                    )
        verify_failure, file_id = self._verify_terrain_object(scene, terrain_name, context)
        if verify_failure:
            problems.append(verify_failure)
        if problems:
            return self._error(
                "Verifikasi terrain_place_tree gagal: " + "; ".join(problems),
                unity_status=status,
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "terrain_name": terrain_name,
            "file_id": file_id,
            "tree_prefab": prefab_arg,
            "requested": int(count),
            "added": added,
            "before_count": before_count,
            "after_count": after_count,
            "placement_complete": added == int(count),
            "prototype_index": self._as_int(result.get("prototype_index")),
            "height_min": float(height_min),
            "height_max": float(height_max),
            "min_distance": float(min_distance),
            "seed": int(seed),
            "min_height_seen": min_height,
            "max_height_seen": max_height,
            "min_pair_distance": min_pair,
            "saved": bool(result.get("saved")),
            "unity_status": status,
            "unity_result": result,
            "scene_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


def build_terrain_create_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 25th (write) Unity tool: ``unity3d.coder.terrain_create``."""
    if root is not None:
        set_injected_root(root)
    return TerrainCreateTool(service, root=root)


def build_terrain_set_height_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 26th (write) Unity tool: ``unity3d.coder.terrain_set_height``."""
    if root is not None:
        set_injected_root(root)
    return TerrainSetHeightTool(service, root=root)


def build_terrain_paint_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 27th (write) Unity tool: ``unity3d.coder.terrain_paint``."""
    if root is not None:
        set_injected_root(root)
    return TerrainPaintTool(service, root=root)


def build_terrain_place_tree_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 28th (write) Unity tool: ``unity3d.coder.terrain_place_tree``."""
    if root is not None:
        set_injected_root(root)
    return TerrainPlaceTreeTool(service, root=root)


# ---------------------------------------------------------------------------
# 29..31 shared plumbing (ADDITIVE — tool 1..28 TIDAK disentuh sama sekali)
# ---------------------------------------------------------------------------
#: Profil yang diterima ``import_set`` (7 profil utama + alias tekstur).
IMPORT_PROFILES = (
    "auto",
    "karakter",
    "gedung",
    "baju",
    "sprite",
    "musik",
    "sfx",
    "ui",
    "lightmap",
    "pixel_art",
    "tanah",
    "jalan",
)
#: Suffix aset yang dikenali ``import_set`` (model / tekstur / audio).
IMPORT_MODEL_SUFFIXES = MODEL_SUFFIXES
IMPORT_TEXTURE_SUFFIXES = (".png", ".jpg", ".jpeg", ".tga", ".tif", ".tiff", ".psd", ".bmp")
IMPORT_AUDIO_SUFFIXES = (".wav", ".mp3", ".ogg", ".aiff", ".aif", ".flac")
#: Tipe parameter Animator yang didukung ``animator_set``.
ANIMATOR_PARAM_TYPES = ("Bool", "Trigger", "Float", "Int")
#: Mode kondisi transition Animator + padanan enum Unity (``AnimatorConditionMode``).
ANIMATOR_CONDITION_MODES = {
    "if": "If",
    "ifnot": "IfNot",
    "greater": "Greater",
    "less": "Less",
    "equals": "Equals",
    "notequal": "NotEqual",
}
#: Interruption source transition + padanan enum Unity.
ANIMATOR_INTERRUPTION_SOURCES = {
    "none": "None",
    "source": "Source",
    "destination": "Destination",
    "source_then_destination": "SourceThenDestination",
    "destination_then_source": "DestinationThenSource",
}
#: Tipe collider yang didukung ``physics_set`` + alias pendeknya.
PHYSICS_COLLIDER_TYPES = {
    "box": "BoxCollider",
    "boxcollider": "BoxCollider",
    "sphere": "SphereCollider",
    "spherecollider": "SphereCollider",
    "capsule": "CapsuleCollider",
    "capsulecollider": "CapsuleCollider",
}
#: Toleransi angka hasil read-back Unity (float presisi tunggal).
SET_VALUE_TOLERANCE = 1e-3


def _unity_lock_message(root: Path) -> str:
    """Pesan bila Unity Editor masih terbuka untuk project ini ('' bila aman).

    Unity menulis ``Temp/UnityLockfile`` selama project terbuka; CLI batchmode
    akan gagal dengan ``HandleProjectAlreadyOpen``. Guard ini read-only.
    """
    try:
        lock = Path(root) / "Temp" / "UnityLockfile"
        if lock.is_file():
            return (
                "Unity Editor sepertinya masih terbuka untuk project ini "
                "(Temp/UnityLockfile ada) — tutup Unity dulu sebelum menjalankan "
                "CLI (HandleProjectAlreadyOpen)."
            )
    except Exception:  # noqa: BLE001 - best effort
        return ""
    return ""


def _unq(value: Any) -> str:
    """Kembalikan string hasil ``Uri.EscapeDataString`` dari script C#."""
    import urllib.parse

    text = "" if value is None else str(value)
    try:
        return urllib.parse.unquote(text)
    except Exception:  # noqa: BLE001 - best effort
        return text


def _set_number(
    value: Any,
    key: str,
    *,
    required: bool = True,
    default: float = 0.0,
    minimum: Optional[float] = None,
    maximum: Optional[float] = None,
    strictly_positive: bool = False,
) -> "tuple[Optional[float], str]":
    """Validasi argumen angka (finite + opsional batas)."""
    if value is None and not required:
        return float(default), ""
    if isinstance(value, bool) or value is None:
        return None, f"argumen '{key}' wajib berupa angka."
    try:
        number = float(value)
    except Exception:  # noqa: BLE001 - validasi argumen
        return None, f"argumen '{key}' bukan angka yang valid (dapat: {value!r})."
    if number != number or number in (float("inf"), float("-inf")):
        return None, f"argumen '{key}' harus angka finite."
    if strictly_positive and number <= 0.0:
        return None, f"argumen '{key}' harus > 0 (dapat: {number})."
    if minimum is not None and number < minimum:
        return None, f"argumen '{key}' harus >= {minimum} (dapat: {number})."
    if maximum is not None and number > maximum:
        return None, f"argumen '{key}' harus <= {maximum} (dapat: {number})."
    return number, ""


def _set_int(
    value: Any,
    key: str,
    *,
    required: bool = True,
    default: int = 0,
    minimum: Optional[int] = None,
    maximum: Optional[int] = None,
) -> "tuple[Optional[int], str]":
    """Validasi argumen bilangan bulat."""
    if value is None and not required:
        return int(default), ""
    if isinstance(value, bool) or value is None:
        return None, f"argumen '{key}' wajib berupa bilangan bulat."
    if isinstance(value, float):
        if value != int(value):
            return None, f"argumen '{key}' harus bilangan bulat (dapat: {value!r})."
        number = int(value)
    elif isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        number = int(value.strip())
    else:
        return None, f"argumen '{key}' bukan bilangan bulat yang valid (dapat: {value!r})."
    if minimum is not None and number < minimum:
        return None, f"argumen '{key}' harus >= {minimum} (dapat: {number})."
    if maximum is not None and number > maximum:
        return None, f"argumen '{key}' harus <= {maximum} (dapat: {number})."
    return number, ""


def _set_bool(value: Any, key: str, *, required: bool = True, default: bool = False) -> "tuple[Optional[bool], str]":
    """Validasi argumen boolean (menerima ``true``/``false``/``1``/``0``)."""
    if value is None and not required:
        return bool(default), ""
    if isinstance(value, bool):
        return value, ""
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True, ""
        if text in ("false", "0", "no", "off"):
            return False, ""
    if isinstance(value, int) and value in (0, 1):
        return bool(value), ""
    return None, f"argumen '{key}' wajib berupa boolean (true/false)."


def _set_as_number(value: Any) -> Optional[float]:
    """Nilai numerik hasil read-back (None bila tidak terbaca)."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except Exception:  # noqa: BLE001 - nilai tidak terbaca
        return None


def _set_as_int(value: Any) -> Optional[int]:
    """Nilai integer hasil read-back (None bila tidak terbaca)."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        if isinstance(value, str):
            return int(value.strip())
        return int(float(value))
    except Exception:  # noqa: BLE001 - nilai tidak terbaca
        return None


def _set_as_bool(value: Any) -> Optional[bool]:
    """Nilai boolean hasil read-back (None bila tidak terbaca)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1"):
            return True
        if text in ("false", "0"):
            return False
    return None


# -- import_set rules (dipakai untuk verifikasi read-back) ------------------
def _import_kind(suffix: str) -> str:
    """``'model'`` / ``'texture'`` / ``'audio'`` / ``''`` dari suffix file."""
    lowered = str(suffix or "").lower()
    if lowered in IMPORT_MODEL_SUFFIXES:
        return "model"
    if lowered in IMPORT_TEXTURE_SUFFIXES:
        return "texture"
    if lowered in IMPORT_AUDIO_SUFFIXES:
        return "audio"
    return ""


def _import_profile_from_name(stem: str, kind: str) -> str:
    """Tebak profil dari nama file (dipakai saat ``profile == 'auto'``)."""
    text = str(stem or "").lower()
    for needles, profile in (
        (("karakter", "character", "player", "hero", "musuh", "enemy"), "karakter"),
        (("gedung", "building", "house", "rumah", "dinding", "wall", "tower", "menara"), "gedung"),
        (("baju", "shirt", "cloth", "kain", "pakaian"), "baju"),
        (("sprite", "icon", "ikon", "hud"), "sprite"),
        (("musik", "music", "bgm", "song", "lagu"), "musik"),
        (("sfx", "sound", "tembak", "shot", "hit", "pukul"), "sfx"),
        (("tanah", "ground", "land", "grass", "rumput"), "tanah"),
        (("jalan", "road", "path"), "jalan"),
        (("lightmap",), "lightmap"),
        (("pixel",), "pixel_art"),
    ):
        if any(needle in text for needle in needles):
            return profile
    return {"model": "karakter", "texture": "baju", "audio": "sfx"}.get(kind, "")


def _import_model_scale(mesh_size: float) -> float:
    """Scale Factor dari ukuran mesh: >10 -> 0.01, 0.1..10 -> 1, <0.1 -> 100."""
    if mesh_size > 10.0:
        return 0.01
    if mesh_size >= 0.1:
        return 1.0
    return 100.0


def _import_model_rig(has_bones: bool, has_animation: bool) -> str:
    """Rig + Animation Type: Humanoid / Generic / None."""
    if has_bones and has_animation:
        return "Humanoid"
    if has_animation:
        return "Generic"
    return "None"


def _import_texture_max_size(width: int, height: int) -> int:
    """>1024 -> 1024, 512..1024 -> 512, <512 -> 256."""
    longest = max(int(width or 0), int(height or 0))
    if longest > 1024:
        return 1024
    if longest >= 512:
        return 512
    return 256


def _import_texture_type(profile: str, stem: str) -> str:
    """Default / Sprite / NormalMap / Lightmap (nama enum Unity)."""
    text = str(stem or "").lower()
    if "_normal" in text or "_bump" in text:
        return "NormalMap"
    if profile == "lightmap":
        return "Lightmap"
    if profile in ("sprite", "ui"):
        return "Sprite"
    return "Default"


def _import_texture_compression(profile: str) -> str:
    """Compression Unity (``TextureImporterCompression``) untuk profil ini."""
    if profile == "ui":
        return "Uncompressed"
    if profile == "gedung":
        return "CompressedHQ"
    return "Compressed"


def _import_texture_wrap(profile: str) -> str:
    """Repeat untuk gedung/tanah/jalan, Clamp untuk baju/sprite/UI."""
    if profile in ("gedung", "tanah", "jalan"):
        return "Repeat"
    return "Clamp"


def _import_texture_filter(profile: str) -> str:
    """Bilinear default, Point untuk pixel-art, Trilinear untuk gedung."""
    if profile == "pixel_art":
        return "Point"
    if profile == "gedung":
        return "Trilinear"
    return "Bilinear"


def _import_audio_load_type(duration: float) -> str:
    """Streaming >10s, DecompressOnLoad <2s, CompressedInMemory 2..10s."""
    if duration > 10.0:
        return "Streaming"
    if duration < 2.0:
        return "DecompressOnLoad"
    return "CompressedInMemory"


def _import_audio_compression(profile: str, duration: float) -> str:
    """Vorbis musik, PCM sfx pendek, ADPCM sfx panjang yang harus ringan."""
    if profile == "musik" or duration > 10.0:
        return "Vorbis"
    if duration < 2.0:
        return "PCM"
    return "ADPCM"


def _import_audio_sample_rate(profile: str, duration: float, override: int = 0) -> int:
    """44100 default; 22050 untuk sfx panjang yang tidak butuh jernih."""
    if override:
        return int(override)
    if profile == "sfx" and duration >= 2.0:
        return 22050
    return 44100


def _import_audio_force_mono(profile: str, duration: float) -> bool:
    """false untuk musik, true untuk sfx mono."""
    if profile == "musik":
        return False
    if profile == "sfx":
        return True
    return duration <= 10.0


# ---------------------------------------------------------------------------
# 29. import_set (WRITE: setting ModelImporter / TextureImporter / AudioImporter)
# ---------------------------------------------------------------------------
_IMPORT_SET_SCRIPT_NAME = "AetherTools_ImportSet.cs"
_IMPORT_SET_METHOD = "AetherTools_ImportSet.SetImport"
_IMPORT_SET_TIMEOUT = 180

_IMPORT_SET_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.import_set (deleted again).
using System;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Text;
using UnityEditor;
using UnityEngine;

public static class AetherTools_ImportSet
{
    private const string ResultPath = @"__RESULT__";
    private const string AssetPath = @"__ASSET__";
    private const string KindValue = @"__KIND__";
    private const string ProfileValue = @"__PROFILE__";
    private const int SampleRateValue = __SAMPLE_RATE__;
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string NumberField(string key, float value)
    {
        return Quote + key + Quote + ": " + value.ToString("R", CultureInfo.InvariantCulture);
    }

    private static string IntField(string key, int value)
    {
        return Quote + key + Quote + ": " + value.ToString(CultureInfo.InvariantCulture);
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static void ImporterMismatch(AssetImporter importer, string expected)
    {
        WriteResult(Payload(
            Field("status", "IMPORTER_MISMATCH"),
            Field("asset", Esc(AssetPath)),
            Field("expected", Esc(expected)),
            Field("importer", Esc(importer != null ? importer.GetType().Name : ""))));
    }

    public static void SetImport()
    {
        try
        {
            AssetImporter importer = AssetImporter.GetAtPath(AssetPath);
            if (importer == null)
            {
                WriteResult(Payload(
                    Field("status", "ASSET_NOT_FOUND"),
                    Field("asset", Esc(AssetPath))));
                return;
            }

            if (KindValue == "model") { SetModel(importer); return; }
            if (KindValue == "texture") { SetTexture(importer); return; }
            if (KindValue == "audio") { SetAudio(importer); return; }

            WriteResult(Payload(
                Field("status", "UNSUPPORTED_ASSET"),
                Field("asset", Esc(AssetPath)),
                Field("kind", Esc(KindValue))));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }

    private static void SetModel(AssetImporter importer)
    {
        ModelImporter mi = importer as ModelImporter;
        if (mi == null) { ImporterMismatch(importer, "ModelImporter"); return; }

        float meshSize = 0f;
        bool hasBones = false;
        bool hasAnimation = false;
        GameObject model = AssetDatabase.LoadAssetAtPath<GameObject>(AssetPath);
        if (model != null)
        {
            foreach (Renderer renderer in model.GetComponentsInChildren<Renderer>(true))
            {
                if (renderer == null) { continue; }
                Vector3 size = renderer.bounds.size;
                float longest = Mathf.Max(size.x, Mathf.Max(size.y, size.z));
                if (longest > meshSize) { meshSize = longest; }
                SkinnedMeshRenderer skinned = renderer as SkinnedMeshRenderer;
                if (skinned != null && skinned.bones != null && skinned.bones.Length > 0) { hasBones = true; }
            }
        }
        foreach (UnityEngine.Object asset in AssetDatabase.LoadAllAssetsAtPath(AssetPath))
        {
            if (asset is AnimationClip) { hasAnimation = true; break; }
        }

        float scale = meshSize > 10f ? 0.01f : (meshSize >= 0.1f ? 1f : 100f);
        string rig = (hasBones && hasAnimation) ? "Humanoid" : (hasAnimation ? "Generic" : "None");
        ModelImporterAnimationType animationType = ModelImporterAnimationType.None;
        if (rig == "Humanoid") { animationType = ModelImporterAnimationType.Humanoid; }
        else if (rig == "Generic") { animationType = ModelImporterAnimationType.Generic; }

        int externalMaterials = 0;
        string folder = Path.GetDirectoryName(AssetPath);
        if (!string.IsNullOrEmpty(folder) && !Path.IsPathRooted(folder))
        {
            string projectFolder = Path.GetDirectoryName(Application.dataPath);
            if (!string.IsNullOrEmpty(projectFolder))
            {
                folder = Path.Combine(projectFolder, folder);
            }
        }
        if (!string.IsNullOrEmpty(folder) && Directory.Exists(folder))
        {
            externalMaterials = Directory.GetFiles(folder, "*.mat").Length;
        }
        bool useExternal = ProfileValue == "gedung" && externalMaterials > 0;

        mi.globalScale = scale;
        mi.animationType = animationType;
        mi.importMaterials = true;
        mi.meshCompression = ModelImporterMeshCompression.Off;
        if (useExternal) { mi.materialLocation = ModelImporterMaterialLocation.External; }
        mi.SaveAndReimport();
        AssetDatabase.ImportAsset(AssetPath, ImportAssetOptions.ForceUpdate);

        ModelImporter readBack = AssetImporter.GetAtPath(AssetPath) as ModelImporter;
        if (readBack == null) { ImporterMismatch(importer, "ModelImporter"); return; }

        WriteResult(Payload(
            Field("status", "ok"),
            Field("asset", Esc(AssetPath)),
            Field("kind", "model"),
            Field("profile", Esc(ProfileValue)),
            NumberField("mesh_size", meshSize),
            BoolField("has_bones", hasBones),
            BoolField("has_animation", hasAnimation),
            NumberField("scale_factor", readBack.globalScale),
            Field("rig", Esc(readBack.animationType.ToString())),
            Field("animation_type", Esc(readBack.animationType.ToString())),
            BoolField("import_materials", readBack.importMaterials),
            Field("material_location", Esc(readBack.materialLocation.ToString())),
            Field("mesh_compression", Esc(readBack.meshCompression.ToString())),
            IntField("external_materials", externalMaterials),
            BoolField("saved", true)));
    }

    private static void ReadSourceSize(TextureImporter importer, out int width, out int height)
    {
        width = 0;
        height = 0;
        try
        {
            MethodInfo method = typeof(TextureImporter).GetMethod("GetSourceTextureWidthAndHeight");
            if (method != null)
            {
                object[] args = new object[] { 0, 0 };
                method.Invoke(importer, args);
                width = Convert.ToInt32(args[0]);
                height = Convert.ToInt32(args[1]);
            }
        }
        catch (Exception) { }
        if (width > 0 && height > 0) { return; }
        Texture2D texture = AssetDatabase.LoadAssetAtPath<Texture2D>(AssetPath);
        if (texture != null)
        {
            width = texture.width;
            height = texture.height;
        }
    }

    private static void SetTexture(AssetImporter importer)
    {
        TextureImporter ti = importer as TextureImporter;
        if (ti == null) { ImporterMismatch(importer, "TextureImporter"); return; }

        int width;
        int height;
        ReadSourceSize(ti, out width, out height);
        int longest = Mathf.Max(width, height);
        int maxSize = longest > 1024 ? 1024 : (longest >= 512 ? 512 : 256);

        string stem = Path.GetFileNameWithoutExtension(AssetPath).ToLowerInvariant();
        string textureType = "Default";
        if (stem.Contains("_normal") || stem.Contains("_bump")) { textureType = "NormalMap"; }
        else if (ProfileValue == "lightmap") { textureType = "Lightmap"; }
        else if (ProfileValue == "sprite" || ProfileValue == "ui") { textureType = "Sprite"; }

        string compression = ProfileValue == "ui" ? "Uncompressed" : (ProfileValue == "gedung" ? "CompressedHQ" : "Compressed");
        string wrap = (ProfileValue == "gedung" || ProfileValue == "tanah" || ProfileValue == "jalan") ? "Repeat" : "Clamp";
        string filter = ProfileValue == "pixel_art" ? "Point" : (ProfileValue == "gedung" ? "Trilinear" : "Bilinear");

        if (textureType == "NormalMap") { ti.textureType = TextureImporterType.NormalMap; }
        else if (textureType == "Sprite") { ti.textureType = TextureImporterType.Sprite; }
        else if (textureType == "Lightmap") { ti.textureType = TextureImporterType.Lightmap; }
        else { ti.textureType = TextureImporterType.Default; }
        ti.maxTextureSize = maxSize;
        if (compression == "Uncompressed") { ti.textureCompression = TextureImporterCompression.Uncompressed; }
        else if (compression == "CompressedHQ") { ti.textureCompression = TextureImporterCompression.CompressedHQ; }
        else { ti.textureCompression = TextureImporterCompression.Compressed; }
        ti.wrapMode = wrap == "Repeat" ? TextureWrapMode.Repeat : TextureWrapMode.Clamp;
        if (filter == "Point") { ti.filterMode = FilterMode.Point; }
        else if (filter == "Trilinear") { ti.filterMode = FilterMode.Trilinear; }
        else { ti.filterMode = FilterMode.Bilinear; }
        ti.SaveAndReimport();
        AssetDatabase.ImportAsset(AssetPath, ImportAssetOptions.ForceUpdate);

        TextureImporter readBack = AssetImporter.GetAtPath(AssetPath) as TextureImporter;
        if (readBack == null) { ImporterMismatch(importer, "TextureImporter"); return; }

        WriteResult(Payload(
            Field("status", "ok"),
            Field("asset", Esc(AssetPath)),
            Field("kind", "texture"),
            Field("profile", Esc(ProfileValue)),
            IntField("source_width", width),
            IntField("source_height", height),
            Field("texture_type", Esc(readBack.textureType.ToString())),
            IntField("max_size", readBack.maxTextureSize),
            Field("compression", Esc(readBack.textureCompression.ToString())),
            Field("wrap_mode", Esc(readBack.wrapMode.ToString())),
            Field("filter_mode", Esc(readBack.filterMode.ToString())),
            BoolField("saved", true)));
    }

    private static void SetAudio(AssetImporter importer)
    {
        AudioImporter ai = importer as AudioImporter;
        if (ai == null) { ImporterMismatch(importer, "AudioImporter"); return; }

        AudioClip clip = AssetDatabase.LoadAssetAtPath<AudioClip>(AssetPath);
        float duration = clip != null ? clip.length : 0f;

        string loadType = duration > 10f ? "Streaming" : (duration < 2f ? "DecompressOnLoad" : "CompressedInMemory");
        string compression = (ProfileValue == "musik" || duration > 10f) ? "Vorbis" : (duration < 2f ? "PCM" : "ADPCM");
        int sampleRate = SampleRateValue > 0 ? SampleRateValue : ((ProfileValue == "sfx" && duration >= 2f) ? 22050 : 44100);
        bool forceMono = ProfileValue == "musik" ? false : (ProfileValue == "sfx" ? true : duration <= 10f);

        AudioImporterSampleSettings settings = ai.defaultSampleSettings;
        if (loadType == "Streaming") { settings.loadType = AudioClipLoadType.Streaming; }
        else if (loadType == "DecompressOnLoad") { settings.loadType = AudioClipLoadType.DecompressOnLoad; }
        else { settings.loadType = AudioClipLoadType.CompressedInMemory; }
        if (compression == "Vorbis") { settings.compressionFormat = AudioCompressionFormat.Vorbis; }
        else if (compression == "PCM") { settings.compressionFormat = AudioCompressionFormat.PCM; }
        else { settings.compressionFormat = AudioCompressionFormat.ADPCM; }
        settings.sampleRateSetting = AudioSampleRateSetting.OverrideSampleRate;
        settings.sampleRateOverride = (uint)sampleRate;
        ai.defaultSampleSettings = settings;
        ai.forceToMono = forceMono;
        ai.SaveAndReimport();
        AssetDatabase.ImportAsset(AssetPath, ImportAssetOptions.ForceUpdate);

        AudioImporter readBack = AssetImporter.GetAtPath(AssetPath) as AudioImporter;
        if (readBack == null) { ImporterMismatch(importer, "AudioImporter"); return; }
        AudioImporterSampleSettings readBackSettings = readBack.defaultSampleSettings;

        WriteResult(Payload(
            Field("status", "ok"),
            Field("asset", Esc(AssetPath)),
            Field("kind", "audio"),
            Field("profile", Esc(ProfileValue)),
            NumberField("duration", duration),
            Field("load_type", Esc(readBackSettings.loadType.ToString())),
            Field("compression_format", Esc(readBackSettings.compressionFormat.ToString())),
            IntField("sample_rate", (int)readBackSettings.sampleRateOverride),
            BoolField("force_to_mono", readBack.forceToMono),
            BoolField("saved", true)));
    }
}
'''


def _build_import_set_script(
    result_path: str, asset_arg: str, kind: str, profile: str, sample_rate: int
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_ImportSet.cs``."""
    return (
        _IMPORT_SET_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__ASSET__", _verbatim(asset_arg))
        .replace("__KIND__", _verbatim(kind))
        .replace("__PROFILE__", _verbatim(profile))
        .replace("__SAMPLE_RATE__", str(int(sample_rate)))
    )


class ImportSetTool(_UnityCliAssetTool):
    name = NAMESPACE + "import_set"
    description = (
        "Tune the Unity Inspector import settings of ONE asset that ALREADY lives inside "
        "Assets/ (it never copies a file — that is what asset_import does) by driving the "
        "installed Unity Editor from the command line: a temporary "
        "Assets/Editor/AetherTools_ImportSet.cs script is written (AssetImporter.GetAtPath -> "
        "ModelImporter / TextureImporter / AudioImporter -> set the settings -> "
        "SaveAndReimport + AssetDatabase.ImportAsset(ForceUpdate) -> read the importer back), "
        "Unity runs in batchmode (-batchmode -nographics -quit -projectPath <workspace> "
        "-executeMethod AetherTools_ImportSet.SetImport -logFile <temp log>, 180s timeout) and "
        "the script plus its .meta are removed again afterwards. Args: asset_path "
        "(Assets/Models/Karakter.fbx, Assets/Textures/Baju.png, Assets/Audio/Musik.wav), "
        "profile (auto / karakter / gedung / baju / sprite / musik / sfx, plus the texture "
        "aliases ui / lightmap / pixel_art / tanah / jalan), optional sample_rate (audio), "
        "editor_path (Unity.exe). Rules: FBX -> Scale Factor from the mesh size (>10 -> 0.01, "
        "0.1..10 -> 1, <0.1 -> 100), Rig + Animation Type (Humanoid when bones + animation, "
        "Generic when animation only, None when neither), Import Materials true, Use External "
        "Materials for profile gedung when .mat files sit next to the model, Mesh Compression "
        "Off. PNG -> Texture Type (Default / Sprite / NormalMap for *_Normal|*_Bump / "
        "Lightmap), Max Size 1024/512/256 from the source size, Compression (Normal, None for "
        "ui, High for gedung), Wrap Mode (Repeat for gedung/tanah/jalan, Clamp otherwise), "
        "Filter Mode (Bilinear, Point for pixel-art, Trilinear for gedung). WAV -> Load Type "
        "(Streaming >10s, DecompressOnLoad <2s, CompressedInMemory 2..10s), Compression "
        "Format (Vorbis musik, PCM short sfx, ADPCM long sfx), Sample Rate 44100 (22050 for "
        "long sfx), Force To Mono false for musik / true for sfx. Close the Unity Editor "
        "first (HandleProjectAlreadyOpen). Unity statuses: ok, ASSET_NOT_FOUND, "
        "IMPORTER_MISMATCH, UNSUPPORTED_ASSET, ERROR. Afterwards the importer is read back "
        "and every setting is compared with the rule for the reported read-back values."
    )
    script_name = _IMPORT_SET_SCRIPT_NAME
    execute_method = _IMPORT_SET_METHOD
    cli_timeout = _IMPORT_SET_TIMEOUT
    log_name = "unity_import_set.log"
    temp_prefix = "aether_import_set_"
    asset_suffix = ".fbx"
    input_schema = {
        "type": "object",
        "properties": {
            "asset_path": {
                "type": "string",
                "description": (
                    "Asset inside Assets/ whose importer settings are tuned "
                    "(e.g. Assets/Models/Karakter.fbx, Assets/Textures/Baju.png, "
                    "Assets/Audio/Musik.wav). The file is never copied."
                ),
            },
            "profile": {
                "type": "string",
                "description": (
                    "auto | karakter | gedung | baju | sprite | musik | sfx (plus the texture "
                    "aliases ui | lightmap | pixel_art | tanah | jalan). 'auto' guesses the "
                    "profile from the file name."
                ),
            },
            "sample_rate": {
                "type": "integer",
                "description": "Optional audio override (e.g. 44100 or 22050); 0 = auto.",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["asset_path", "profile"],
    }

    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any], asset: str, kind: str) -> str:
        if status == "ASSET_NOT_FOUND":
            return (
                f"Asset '{asset}' tidak bisa dibaca Unity lewat AssetImporter.GetAtPath "
                "(status Unity: ASSET_NOT_FOUND) — pastikan file sudah ada di dalam Assets/."
            )
        if status == "IMPORTER_MISMATCH":
            expected = str(result.get("expected") or "")
            importer = str(result.get("importer") or "")
            return (
                f"Importer '{asset}' bukan {expected} (dapat: {importer}) "
                "(status Unity: IMPORTER_MISMATCH)."
            )
        if status == "UNSUPPORTED_ASSET":
            return (
                f"Jenis aset '{asset}' (kind '{kind}') tidak didukung import_set "
                "(status Unity: UNSUPPORTED_ASSET)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    def _verify_model(
        self, result: Dict[str, Any], profile: str
    ) -> "tuple[List[str], Dict[str, Any]]":
        """Verifikasi read-back ModelImporter + kembalikan ringkasannya."""
        problems: List[str] = []
        mesh_size = _set_as_number(result.get("mesh_size")) or 0.0
        has_bones = bool(_set_as_bool(result.get("has_bones")) or False)
        has_animation = bool(_set_as_bool(result.get("has_animation")) or False)

        expected_scale = _import_model_scale(mesh_size)
        scale_now = _set_as_number(result.get("scale_factor"))
        if scale_now is None or abs(scale_now - expected_scale) > 1e-4:
            problems.append(
                f"ModelImporter.globalScale terbaca {result.get('scale_factor')!r}, seharusnya "
                f"{expected_scale!r} (ukuran mesh {mesh_size:.4f})"
            )

        expected_rig = _import_model_rig(has_bones, has_animation)
        rig_now = _unq(result.get("rig"))
        if rig_now != expected_rig:
            problems.append(f"Rig terbaca {rig_now!r}, seharusnya {expected_rig!r}")
        animation_now = _unq(result.get("animation_type"))
        if animation_now != expected_rig:
            problems.append(
                f"Animation Type terbaca {animation_now!r}, seharusnya {expected_rig!r}"
            )

        if not bool(_set_as_bool(result.get("import_materials")) or False):
            problems.append("ModelImporter.importMaterials bukan true (Import Materials harus true)")

        compression_now = _unq(result.get("mesh_compression"))
        if compression_now != "Off":
            problems.append(f"Mesh Compression terbaca {compression_now!r}, seharusnya 'Off'")

        external = _set_as_int(result.get("external_materials")) or 0
        location_now = _unq(result.get("material_location"))
        use_external = profile == "gedung" and external > 0
        if use_external and location_now != "External":
            problems.append(
                f"Material Location terbaca {location_now!r}, seharusnya 'External' "
                f"(profile gedung dengan {external} file .mat di folder yang sama)"
            )

        summary = {
            "mesh_size": mesh_size,
            "has_bones": has_bones,
            "has_animation": has_animation,
            "scale_factor": scale_now,
            "rig": rig_now,
            "animation_type": animation_now,
            "import_materials": bool(_set_as_bool(result.get("import_materials")) or False),
            "material_location": location_now,
            "use_external_materials": bool(use_external and location_now == "External"),
            "external_materials": external,
            "mesh_compression": compression_now,
        }
        return problems, summary

    def _verify_texture(
        self, result: Dict[str, Any], profile: str, stem: str
    ) -> "tuple[List[str], Dict[str, Any]]":
        """Verifikasi read-back TextureImporter + kembalikan ringkasannya."""
        problems: List[str] = []
        width = _set_as_int(result.get("source_width")) or 0
        height = _set_as_int(result.get("source_height")) or 0

        expected_max = _import_texture_max_size(width, height)
        max_now = _set_as_int(result.get("max_size"))
        if max_now is None or int(max_now) != int(expected_max):
            problems.append(
                f"TextureImporter.maxTextureSize terbaca {result.get('max_size')!r}, "
                f"seharusnya {expected_max} (sumber {width}x{height})"
            )

        expected_type = _import_texture_type(profile, stem)
        type_now = _unq(result.get("texture_type"))
        if type_now != expected_type:
            problems.append(f"Texture Type terbaca {type_now!r}, seharusnya {expected_type!r}")

        expected_compression = _import_texture_compression(profile)
        compression_now = _unq(result.get("compression"))
        if compression_now != expected_compression:
            problems.append(
                f"Compression terbaca {compression_now!r}, seharusnya {expected_compression!r}"
            )

        expected_wrap = _import_texture_wrap(profile)
        wrap_now = _unq(result.get("wrap_mode"))
        if wrap_now != expected_wrap:
            problems.append(f"Wrap Mode terbaca {wrap_now!r}, seharusnya {expected_wrap!r}")

        expected_filter = _import_texture_filter(profile)
        filter_now = _unq(result.get("filter_mode"))
        if filter_now != expected_filter:
            problems.append(
                f"Filter Mode terbaca {filter_now!r}, seharusnya {expected_filter!r}"
            )

        summary = {
            "source_width": width,
            "source_height": height,
            "texture_type": type_now,
            "max_size": max_now,
            "compression": compression_now,
            "wrap_mode": wrap_now,
            "filter_mode": filter_now,
        }
        return problems, summary

    def _verify_audio(
        self, result: Dict[str, Any], profile: str, sample_rate: int
    ) -> "tuple[List[str], Dict[str, Any]]":
        """Verifikasi read-back AudioImporter + kembalikan ringkasannya."""
        problems: List[str] = []
        duration = _set_as_number(result.get("duration")) or 0.0

        expected_load = _import_audio_load_type(duration)
        load_now = _unq(result.get("load_type"))
        if load_now != expected_load:
            problems.append(f"Load Type terbaca {load_now!r}, seharusnya {expected_load!r}")

        expected_compression = _import_audio_compression(profile, duration)
        compression_now = _unq(result.get("compression_format"))
        if compression_now != expected_compression:
            problems.append(
                f"Compression Format terbaca {compression_now!r}, "
                f"seharusnya {expected_compression!r}"
            )

        expected_rate = _import_audio_sample_rate(profile, duration, sample_rate)
        rate_now = _set_as_int(result.get("sample_rate"))
        if rate_now is None or int(rate_now) != int(expected_rate):
            problems.append(
                f"Sample Rate terbaca {result.get('sample_rate')!r}, seharusnya {expected_rate}"
            )

        expected_mono = _import_audio_force_mono(profile, duration)
        mono_now = _set_as_bool(result.get("force_to_mono"))
        if mono_now is None or bool(mono_now) != bool(expected_mono):
            problems.append(
                f"Force To Mono terbaca {result.get('force_to_mono')!r}, "
                f"seharusnya {expected_mono!r}"
            )

        summary = {
            "duration": duration,
            "load_type": load_now,
            "compression_format": compression_now,
            "sample_rate": rate_now,
            "force_to_mono": mono_now,
        }
        return problems, summary

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        asset = self._resolve(arguments.get("asset_path"), argument="asset_path")
        asset_arg = self._asset_arg(asset)
        context: Dict[str, Any] = {"asset": asset_arg}

        if not asset_arg.lower().startswith("assets/"):
            return self._error(
                "Argumen 'asset_path' harus berada di bawah Assets/ agar bisa dibaca "
                f"AssetImporter.GetAtPath (dapat: {asset_arg}).",
                **context,
            )
        kind = _import_kind(asset.suffix)
        if not kind:
            return self._error(
                f"File '{asset.name}' bukan aset yang didukung import_set (model "
                f"{'/'.join(IMPORT_MODEL_SUFFIXES)}, tekstur "
                f"{'/'.join(IMPORT_TEXTURE_SUFFIXES)}, audio "
                f"{'/'.join(IMPORT_AUDIO_SUFFIXES)}).",
                **context,
            )
        context["kind"] = kind

        reason = self._deny_reason(asset)
        if reason:
            return self._error(reason, **context)
        if not asset.is_file():
            return self._error(f"Asset tidak ditemukan: {asset_arg}", **context)

        raw_profile = arguments.get("profile")
        if raw_profile is None:
            raw_profile = "auto"
        if not isinstance(raw_profile, str):
            return self._error(
                "Argumen 'profile' harus berupa string "
                f"({', '.join(IMPORT_PROFILES)}).",
                **context,
            )
        profile = raw_profile.strip().lower().replace("-", "_").replace(" ", "_") or "auto"
        if profile not in IMPORT_PROFILES:
            return self._error(
                f"profile '{profile}' tidak dikenal — pakai salah satu dari: "
                f"{', '.join(IMPORT_PROFILES)}.",
                **context,
            )
        if profile == "auto":
            profile = _import_profile_from_name(asset.stem, kind)
        context["profile"] = profile

        sample_rate = 0
        if arguments.get("sample_rate") is not None:
            parsed_rate, failure = _set_int(
                arguments.get("sample_rate"), "sample_rate", minimum=8000, maximum=192000
            )
            if failure or parsed_rate is None:
                return self._error(f"Argumen tidak valid: {failure}", **context)
            sample_rate = int(parsed_rate)
        if sample_rate:
            context["sample_rate"] = sample_rate

        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload
        lock_reason = _unity_lock_message(self.bound_root)
        if lock_reason:
            return self._error(lock_reason, **context)

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_import_set_script(
                str(result_path), asset_arg, kind, profile, int(sample_rate)
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(st, res, asset_arg, kind),
        )
        if error_payload is not None:
            return error_payload

        result = run.get("result") or {}
        if kind == "model":
            problems, settings = self._verify_model(result, profile)
        elif kind == "texture":
            problems, settings = self._verify_texture(result, profile, asset.stem)
        else:
            problems, settings = self._verify_audio(result, profile, int(sample_rate))
        if problems:
            return self._error(
                "Verifikasi import_set gagal: " + "; ".join(problems),
                unity_status=status,
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "asset": asset_arg,
            "kind": kind,
            "profile": profile,
            "settings": settings,
            "import_settings_verified": True,
            "copied": False,
            "unity_status": status,
            "unity_result": result,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


def build_import_set_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 29th (write) Unity tool: ``unity3d.coder.import_set``."""
    if root is not None:
        set_injected_root(root)
    return ImportSetTool(service, root=root)


# ---------------------------------------------------------------------------
# 30. animator_set (WRITE: Parameter + Transition + Blend Tree di .controller)
# ---------------------------------------------------------------------------
_ANIMATOR_SET_SCRIPT_NAME = "AetherTools_AnimatorSet.cs"
_ANIMATOR_SET_METHOD = "AetherTools_AnimatorSet.SetAnimator"
_ANIMATOR_SET_TIMEOUT = 120

_ANIMATOR_SET_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.animator_set (deleted again).
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.Animations;
using UnityEngine;

public static class AetherTools_AnimatorSet
{
    private const string ResultPath = @"__RESULT__";
    private const string ControllerPath = @"__CONTROLLER__";
    private const int LayerIndex = __LAYER_INDEX__;
    private const string BlendTypeValue = @"__BLEND_TYPE__";
    private const string BlendNameValue = @"__BLEND_NAME__";
    private const string BlendParameterValue = @"__BLEND_PARAMETER__";
    private const string BlendTargetState = @"__BLEND_STATE__";
    private static readonly string Quote = ((char)34).ToString();

    private static readonly string[] ParamNames = new string[] { __PARAM_NAMES__ };
    private static readonly string[] ParamTypes = new string[] { __PARAM_TYPES__ };
    private static readonly string[] ParamDefaults = new string[] { __PARAM_DEFAULTS__ };

    private static readonly string[] TransFrom = new string[] { __TRANS_FROM__ };
    private static readonly string[] TransTo = new string[] { __TRANS_TO__ };
    private static readonly bool[] TransHasExit = new bool[] { __TRANS_HAS_EXIT__ };
    private static readonly float[] TransDuration = new float[] { __TRANS_DURATION__ };
    private static readonly string[] TransInterruption = new string[] { __TRANS_INTERRUPTION__ };
    private static readonly string[] ConditionRows = new string[] { __CONDITION_ROWS__ };

    private static readonly float[] BlendThresholds = new float[] { __BLEND_THRESHOLDS__ };
    private static readonly string[] BlendStates = new string[] { __BLEND_STATES__ };

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string NumberField(string key, float value)
    {
        return Quote + key + Quote + ": " + value.ToString("R", CultureInfo.InvariantCulture);
    }

    private static string IntField(string key, int value)
    {
        return Quote + key + Quote + ": " + value.ToString(CultureInfo.InvariantCulture);
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static string Raw(string key, string json)
    {
        return Quote + key + Quote + ": " + json;
    }

    private static string JsonArray(List<string> items)
    {
        StringBuilder builder = new StringBuilder();
        builder.Append("[");
        for (int i = 0; i < items.Count; i++)
        {
            if (i > 0) { builder.Append(", "); }
            builder.Append(items[i]);
        }
        builder.Append("]");
        return builder.ToString();
    }

    private static float ParseFloat(string raw)
    {
        float parsed;
        if (float.TryParse(raw, NumberStyles.Float, CultureInfo.InvariantCulture, out parsed)) { return parsed; }
        return 0f;
    }

    private static bool ParseBool(string raw)
    {
        if (raw == null) { return false; }
        string text = raw.Trim().ToLowerInvariant();
        return text == "true" || text == "1" || text == "yes";
    }

    private static AnimatorControllerParameterType ParamType(string raw)
    {
        if (raw == "Int") { return AnimatorControllerParameterType.Int; }
        if (raw == "Bool") { return AnimatorControllerParameterType.Bool; }
        if (raw == "Trigger") { return AnimatorControllerParameterType.Trigger; }
        return AnimatorControllerParameterType.Float;
    }

    private static AnimatorConditionMode ConditionMode(string raw)
    {
        if (raw == "Less") { return AnimatorConditionMode.Less; }
        if (raw == "Equals") { return AnimatorConditionMode.Equals; }
        if (raw == "NotEqual") { return AnimatorConditionMode.NotEqual; }
        if (raw == "If") { return AnimatorConditionMode.If; }
        if (raw == "IfNot") { return AnimatorConditionMode.IfNot; }
        return AnimatorConditionMode.Greater;
    }

    private static TransitionInterruptionSource InterruptionSource(string raw)
    {
        if (raw == "Source") { return TransitionInterruptionSource.Source; }
        if (raw == "Destination") { return TransitionInterruptionSource.Destination; }
        if (raw == "SourceThenDestination") { return TransitionInterruptionSource.SourceThenDestination; }
        if (raw == "DestinationThenSource") { return TransitionInterruptionSource.DestinationThenSource; }
        return TransitionInterruptionSource.None;
    }

    private static AnimatorState FindState(AnimatorStateMachine machine, string name)
    {
        foreach (ChildAnimatorState child in machine.states)
        {
            if (child.state != null && child.state.name == name) { return child.state; }
        }
        return null;
    }

    private static AnimatorState EnsureState(AnimatorStateMachine machine, string name, ref int created)
    {
        AnimatorState state = FindState(machine, name);
        if (state != null) { return state; }
        state = machine.AddState(name);
        if (state != null)
        {
            created += 1;
            if (machine.defaultState == null) { machine.defaultState = state; }
        }
        return state;
    }

    private static string ParametersJson(AnimatorController controller)
    {
        List<string> items = new List<string>();
        foreach (AnimatorControllerParameter parameter in controller.parameters)
        {
            if (parameter == null) { continue; }
            string defaultText;
            if (parameter.type == AnimatorControllerParameterType.Float)
            {
                defaultText = parameter.defaultFloat.ToString("R", CultureInfo.InvariantCulture);
            }
            else if (parameter.type == AnimatorControllerParameterType.Int)
            {
                defaultText = parameter.defaultInt.ToString(CultureInfo.InvariantCulture);
            }
            else
            {
                defaultText = parameter.defaultBool ? "true" : "false";
            }
            List<string> fields = new List<string>();
            fields.Add(Field("name", Esc(parameter.name)));
            fields.Add(Field("type", Esc(parameter.type.ToString())));
            fields.Add(Raw("default", defaultText));
            items.Add("{" + string.Join(", ", fields) + "}");
        }
        return JsonArray(items);
    }

    private static string TransitionsJson(AnimatorStateMachine machine)
    {
        List<string> items = new List<string>();
        foreach (ChildAnimatorState child in machine.states)
        {
            AnimatorState state = child.state;
            if (state == null) { continue; }
            foreach (AnimatorStateTransition transition in state.transitions)
            {
                if (transition == null) { continue; }
                List<string> conditions = new List<string>();
                foreach (AnimatorCondition condition in transition.conditions)
                {
                    List<string> conditionFields = new List<string>();
                    conditionFields.Add(Field("parameter", Esc(condition.parameter)));
                    conditionFields.Add(Field("mode", Esc(condition.mode.ToString())));
                    conditionFields.Add(NumberField("threshold", condition.threshold));
                    conditions.Add("{" + string.Join(", ", conditionFields) + "}");
                }
                List<string> fields = new List<string>();
                fields.Add(Field("from", Esc(state.name)));
                fields.Add(Field("to", Esc(transition.destinationState != null ? transition.destinationState.name : "")));
                fields.Add(BoolField("has_exit_time", transition.hasExitTime));
                fields.Add(NumberField("duration", transition.duration));
                fields.Add(Field("interruption", Esc(transition.interruptionSource.ToString())));
                fields.Add(Raw("conditions", JsonArray(conditions)));
                items.Add("{" + string.Join(", ", fields) + "}");
            }
        }
        return JsonArray(items);
    }

    private static string StateNameForMotion(AnimatorStateMachine machine, Motion motion)
    {
        if (motion == null) { return ""; }
        foreach (ChildAnimatorState child in machine.states)
        {
            if (child.state != null && child.state.motion == motion) { return child.state.name; }
        }
        return motion.name ?? "";
    }

    private static string BlendTreesJson(AnimatorStateMachine machine)
    {
        List<string> items = new List<string>();
        foreach (ChildAnimatorState child in machine.states)
        {
            AnimatorState state = child.state;
            if (state == null) { continue; }
            BlendTree tree = state.motion as BlendTree;
            if (tree == null) { continue; }
            List<string> children = new List<string>();
            foreach (ChildMotion motionChild in tree.children)
            {
                List<string> motionFields = new List<string>();
                motionFields.Add(NumberField("threshold", motionChild.threshold));
                motionFields.Add(Field("motion", Esc(motionChild.motion != null ? motionChild.motion.name : "")));
                motionFields.Add(Field("state", Esc(StateNameForMotion(machine, motionChild.motion))));
                children.Add("{" + string.Join(", ", motionFields) + "}");
            }
            List<string> fields = new List<string>();
            fields.Add(Field("name", Esc(tree.name)));
            fields.Add(Field("state", Esc(state.name)));
            fields.Add(Field("blend_type", Esc(tree.blendType.ToString())));
            fields.Add(Field("blend_parameter", Esc(tree.blendParameter ?? "")));
            fields.Add(Raw("children", JsonArray(children)));
            items.Add("{" + string.Join(", ", fields) + "}");
        }
        return JsonArray(items);
    }

    public static void SetAnimator()
    {
        try
        {
            AnimatorController controller =
                AssetDatabase.LoadAssetAtPath<AnimatorController>(ControllerPath);
            if (controller == null)
            {
                WriteResult(Payload(
                    Field("status", "CONTROLLER_NOT_FOUND"),
                    Field("controller", Esc(ControllerPath))));
                return;
            }
            if (controller.layers == null || controller.layers.Length == 0)
            {
                WriteResult(Payload(
                    Field("status", "NO_LAYER"),
                    Field("controller", Esc(ControllerPath))));
                return;
            }
            if (LayerIndex < 0 || LayerIndex >= controller.layers.Length)
            {
                WriteResult(Payload(
                    Field("status", "LAYER_NOT_FOUND"),
                    Field("controller", Esc(ControllerPath)),
                    IntField("layer_index", LayerIndex)));
                return;
            }

            AnimatorStateMachine machine = controller.layers[LayerIndex].stateMachine;
            if (machine == null)
            {
                WriteResult(Payload(
                    Field("status", "NO_LAYER"),
                    Field("controller", Esc(ControllerPath))));
                return;
            }

            int parametersAdded = 0;
            int parametersExisting = 0;
            for (int i = 0; i < ParamNames.Length; i++)
            {
                string paramName = ParamNames[i];
                if (paramName == "") { continue; }
                bool exists = false;
                foreach (AnimatorControllerParameter parameter in controller.parameters)
                {
                    if (parameter != null && parameter.name == paramName) { exists = true; break; }
                }
                if (exists) { parametersExisting += 1; continue; }

                AnimatorControllerParameterType type = ParamType(ParamTypes[i]);
                AnimatorControllerParameter created = new AnimatorControllerParameter();
                created.name = paramName;
                created.type = type;
                string rawDefault = i < ParamDefaults.Length ? ParamDefaults[i] : "";
                if (type == AnimatorControllerParameterType.Float) { created.defaultFloat = ParseFloat(rawDefault); }
                else if (type == AnimatorControllerParameterType.Int) { created.defaultInt = (int)ParseFloat(rawDefault); }
                else { created.defaultBool = ParseBool(rawDefault); }
                controller.AddParameter(created);
                parametersAdded += 1;
            }

            int createdStates = 0;
            int transitionsAdded = 0;
            for (int i = 0; i < TransFrom.Length; i++)
            {
                if (TransFrom[i] == "" || TransTo[i] == "") { continue; }
                AnimatorState from = EnsureState(machine, TransFrom[i], ref createdStates);
                AnimatorState to = EnsureState(machine, TransTo[i], ref createdStates);
                if (from == null || to == null)
                {
                    WriteResult(Payload(
                        Field("status", "STATE_FAILED"),
                        Field("controller", Esc(ControllerPath)),
                        Field("from_state", Esc(TransFrom[i])),
                        Field("to_state", Esc(TransTo[i]))));
                    return;
                }
                AnimatorStateTransition transition = from.AddTransition(to);
                if (transition == null)
                {
                    WriteResult(Payload(
                        Field("status", "TRANSITION_FAILED"),
                        Field("controller", Esc(ControllerPath)),
                        Field("from_state", Esc(TransFrom[i])),
                        Field("to_state", Esc(TransTo[i]))));
                    return;
                }
                transition.hasExitTime = i < TransHasExit.Length && TransHasExit[i];
                transition.hasFixedDuration = true;
                transition.duration = i < TransDuration.Length ? TransDuration[i] : 0f;
                transition.interruptionSource = InterruptionSource(i < TransInterruption.Length ? TransInterruption[i] : "");
                transition.orderedInterruption = false;

                List<AnimatorCondition> conditions = new List<AnimatorCondition>();
                for (int c = 0; c < ConditionRows.Length; c++)
                {
                    string[] bits = ConditionRows[c].Split('|');
                    if (bits.Length < 4) { continue; }
                    int owner;
                    if (!int.TryParse(bits[0], NumberStyles.Integer, CultureInfo.InvariantCulture, out owner)) { continue; }
                    if (owner != i) { continue; }
                    AnimatorCondition condition = new AnimatorCondition();
                    condition.parameter = bits[1];
                    condition.mode = ConditionMode(bits[2]);
                    condition.threshold = ParseFloat(bits[3] == "" ? "0" : bits[3]);
                    conditions.Add(condition);
                }
                if (conditions.Count > 0)
                {
                    transition.conditions = conditions.ToArray();
                }
                transitionsAdded += 1;
            }

            bool blendTreeCreated = false;
            if (BlendTypeValue != "")
            {
                BlendTree tree = new BlendTree();
                tree.name = BlendNameValue == "" ? "Blend Tree" : BlendNameValue;
                tree.blendType = BlendTypeValue == "2D" ? BlendTreeType.SimpleDirectional2D : BlendTreeType.Simple1D;
                tree.blendParameter = BlendParameterValue;
                AssetDatabase.AddObjectToAsset(tree, controller);

                for (int i = 0; i < BlendStates.Length; i++)
                {
                    AnimatorState source = EnsureState(machine, BlendStates[i], ref createdStates);
                    Motion motion = source != null ? source.motion : null;
                    if (motion == null)
                    {
                        WriteResult(Payload(
                            Field("status", "MOTION_NOT_FOUND"),
                            Field("controller", Esc(ControllerPath)),
                            Field("state", Esc(BlendStates[i]))));
                        return;
                    }
                    float threshold = i < BlendThresholds.Length ? BlendThresholds[i] : 0f;
                    if (tree.blendType == BlendTreeType.SimpleDirectional2D)
                    {
                        tree.AddChild(motion, new Vector2(threshold, 0f));
                    }
                    else
                    {
                        tree.AddChild(motion, threshold);
                    }
                }

                string hostName = BlendTargetState != "" ? BlendTargetState : tree.name;
                AnimatorState host = EnsureState(machine, hostName, ref createdStates);
                if (host == null)
                {
                    WriteResult(Payload(
                        Field("status", "STATE_FAILED"),
                        Field("controller", Esc(ControllerPath)),
                        Field("from_state", Esc(hostName)),
                        Field("to_state", Esc(hostName))));
                    return;
                }
                host.motion = tree;
                blendTreeCreated = true;
            }

            EditorUtility.SetDirty(controller);
            AssetDatabase.SaveAssets();
            AssetDatabase.Refresh();

            WriteResult(Payload(
                Field("status", "ok"),
                Field("controller", Esc(ControllerPath)),
                IntField("layer_index", LayerIndex),
                IntField("parameters_added", parametersAdded),
                IntField("parameters_existing", parametersExisting),
                IntField("states_created", createdStates),
                IntField("transitions_added", transitionsAdded),
                BoolField("blend_tree_created", blendTreeCreated),
                Raw("parameters", ParametersJson(controller)),
                Raw("transitions", TransitionsJson(machine)),
                Raw("blend_trees", BlendTreesJson(machine)),
                BoolField("saved", true)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _cs_string_array(values: List[str]) -> str:
    """``"a", "b"`` untuk inisialisasi ``new string[] { ... }`` C#."""
    return ", ".join(_cs_literal(value) for value in values)


def _cs_bool_array(values: List[bool]) -> str:
    """``true, false`` untuk inisialisasi ``new bool[] { ... }`` C#."""
    return ", ".join("true" if value else "false" for value in values)


def _cs_float_array(values: List[float]) -> str:
    """``0.1f, 0.5f`` untuk inisialisasi ``new float[] { ... }`` C#."""
    return ", ".join(_cs_float(value) for value in values)


def _build_animator_set_script(
    result_path: str, controller_arg: str, spec: Dict[str, Any]
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_AnimatorSet.cs``."""
    transitions = spec.get("transitions") or []
    blend = spec.get("blend_tree") or {}
    return (
        _ANIMATOR_SET_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__CONTROLLER__", _verbatim(controller_arg))
        .replace("__LAYER_INDEX__", str(int(spec.get("layer", 0))))
        .replace("__BLEND_TYPE__", _verbatim(str(blend.get("type") or "")))
        .replace("__BLEND_NAME__", _verbatim(str(blend.get("name") or "")))
        .replace("__BLEND_PARAMETER__", _verbatim(str(blend.get("parameter") or "")))
        .replace("__BLEND_STATE__", _verbatim(str(blend.get("state") or "")))
        .replace(
            "__PARAM_NAMES__",
            _cs_string_array([item["name"] for item in spec.get("parameters") or []]),
        )
        .replace(
            "__PARAM_TYPES__",
            _cs_string_array([item["type"] for item in spec.get("parameters") or []]),
        )
        .replace(
            "__PARAM_DEFAULTS__",
            _cs_string_array([item["default_text"] for item in spec.get("parameters") or []]),
        )
        .replace("__TRANS_FROM__", _cs_string_array([item["from"] for item in transitions]))
        .replace("__TRANS_TO__", _cs_string_array([item["to"] for item in transitions]))
        .replace(
            "__TRANS_HAS_EXIT__",
            _cs_bool_array([bool(item["has_exit_time"]) for item in transitions]),
        )
        .replace(
            "__TRANS_DURATION__",
            _cs_float_array([float(item["duration"]) for item in transitions]),
        )
        .replace(
            "__TRANS_INTERRUPTION__",
            _cs_string_array([str(item["interruption"]) for item in transitions]),
        )
        .replace("__CONDITION_ROWS__", _cs_string_array(spec.get("condition_rows") or []))
        .replace(
            "__BLEND_THRESHOLDS__",
            _cs_float_array([float(value) for value in blend.get("thresholds") or []]),
        )
        .replace(
            "__BLEND_STATES__",
            _cs_string_array([str(value) for value in blend.get("states") or []]),
        )
    )


class AnimatorSetTool(_UnityCliAssetTool):
    name = NAMESPACE + "animator_set"
    description = (
        "Configure the INSIDE of an existing .controller (Parameters + Transitions + an "
        "optional Blend Tree) by driving the installed Unity Editor from the command line; "
        "attaching the controller to a GameObject is animator_assign's job, this tool only "
        "edits the controller asset: a temporary Assets/Editor/AetherTools_AnimatorSet.cs "
        "script is written (AssetDatabase.LoadAssetAtPath<AnimatorController> -> "
        "AddParameter -> AnimatorState.AddTransition -> hasExitTime / hasFixedDuration / "
        "duration / interruptionSource / conditions -> BlendTree.AddChild -> "
        "EditorUtility.SetDirty + AssetDatabase.SaveAssets), Unity runs in batchmode "
        "(-batchmode -nographics -quit -projectPath <workspace> -executeMethod "
        "AetherTools_AnimatorSet.SetAnimator -logFile <temp log>, 120s timeout) and the "
        "script plus its .meta are removed again afterwards. Args: controller_path "
        "(Assets/Animators/Karakter.controller), parameters (list of {name, type: Bool | "
        "Trigger | Float | Int, default}), transitions (list of {from_state, to_state, "
        "has_exit_time, duration, interruption, conditions: [{parameter, mode: if | ifnot | "
        "greater | less | equals | notequal, threshold}]}), optional blend_tree ({type: 1D | "
        "2D, name, parameter, state, motions: [{threshold, state}]}), optional layer (default "
        "0), editor_path (Unity.exe). A transition does not have to exist yet and a missing "
        "state is created (AddState, the first one becomes defaultState); a blend-tree child "
        "needs a state that already has a motion (MOTION_NOT_FOUND otherwise). Unity "
        "statuses: ok, CONTROLLER_NOT_FOUND, NO_LAYER, LAYER_NOT_FOUND, STATE_FAILED, "
        "TRANSITION_FAILED, MOTION_NOT_FOUND, ERROR. Afterwards the controller is read back "
        "and every requested parameter / transition (Has Exit Time, Duration, Interruption "
        "Source, conditions) / blend-tree child is compared with the read-back values. Close "
        "the Unity Editor first (HandleProjectAlreadyOpen)."
    )
    script_name = _ANIMATOR_SET_SCRIPT_NAME
    execute_method = _ANIMATOR_SET_METHOD
    cli_timeout = _ANIMATOR_SET_TIMEOUT
    log_name = "unity_animator_set.log"
    temp_prefix = "aether_animator_set_"
    asset_suffix = ".controller"
    input_schema = {
        "type": "object",
        "properties": {
            "controller_path": {
                "type": "string",
                "description": "Path of the .controller inside Assets/ (e.g. Assets/Animators/Karakter.controller).",
            },
            "parameters": {
                "type": "array",
                "description": (
                    "Parameters to add: [{name, type: Bool|Trigger|Float|Int, default}]. "
                    "A parameter that already exists is kept as-is."
                ),
                "items": {"type": "object"},
            },
            "transitions": {
                "type": "array",
                "description": (
                    "Transitions to add: [{from_state, to_state, has_exit_time, duration, "
                    "interruption: none|source|destination|source_then_destination|"
                    "destination_then_source, conditions: [{parameter, mode, threshold}]}]."
                ),
                "items": {"type": "object"},
            },
            "blend_tree": {
                "type": "object",
                "description": (
                    "Optional blend tree: {type: 1D|2D, name, parameter, state, motions: "
                    "[{threshold, state}]}. Motions must reference states that already have a "
                    "motion (AnimationClip)."
                ),
            },
            "layer": {
                "type": "integer",
                "description": "Optional controller layer index (default 0).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["controller_path"],
    }

    # -- status ----------------------------------------------------------
    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any], controller: str) -> str:
        if status == "CONTROLLER_NOT_FOUND":
            return (
                f"AnimatorController '{controller}' tidak bisa dimuat Unity "
                "(status Unity: CONTROLLER_NOT_FOUND)."
            )
        if status == "NO_LAYER":
            return (
                f"AnimatorController '{controller}' tidak punya layer/state machine "
                "(status Unity: NO_LAYER)."
            )
        if status == "LAYER_NOT_FOUND":
            return (
                f"Layer index {result.get('layer_index')!r} tidak ada di '{controller}' "
                "(status Unity: LAYER_NOT_FOUND)."
            )
        if status == "STATE_FAILED":
            return (
                f"State '{result.get('from_state') or '?'}' / '{result.get('to_state') or '?'}' "
                f"tidak bisa dibuat di '{controller}' (status Unity: STATE_FAILED)."
            )
        if status == "TRANSITION_FAILED":
            return (
                f"Transition '{result.get('from_state') or '?'}' -> "
                f"'{result.get('to_state') or '?'}' tidak bisa dibuat "
                "(status Unity: TRANSITION_FAILED)."
            )
        if status == "MOTION_NOT_FOUND":
            return (
                f"State '{result.get('state') or '?'}' belum punya motion (AnimationClip) — "
                "Blend Tree butuh state yang sudah berisi clip "
                "(status Unity: MOTION_NOT_FOUND)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    # -- argument parsing -------------------------------------------------
    @staticmethod
    def _parse_parameters(raw: Any) -> "tuple[List[Dict[str, Any]], str]":
        """Validasi ``parameters`` -> list {name, type, default_text, default}."""
        if raw is None:
            return [], ""
        if not isinstance(raw, list):
            return [], "argumen 'parameters' wajib berupa list {name, type, default}."
        parsed: List[Dict[str, Any]] = []
        seen: List[str] = []
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                return [], f"parameters[{index}] harus berupa object {{name, type, default}}."
            name_raw = item.get("name", item.get("parameter"))
            if not isinstance(name_raw, str) or not name_raw.strip():
                return [], f"parameters[{index}].name wajib string yang tidak kosong."
            name = name_raw.strip()
            if name in seen:
                return [], f"parameters[{index}].name duplikat: '{name}'."
            seen.append(name)
            type_raw = item.get("type", "Float")
            if not isinstance(type_raw, str):
                return [], (
                    f"parameters[{index}].type wajib string "
                    f"({'/'.join(ANIMATOR_PARAM_TYPES)})."
                )
            type_name = {value.lower(): value for value in ANIMATOR_PARAM_TYPES}.get(
                type_raw.strip().lower()
            )
            if type_name is None:
                return [], (
                    f"parameters[{index}].type '{type_raw}' tidak dikenal — pakai "
                    f"{'/'.join(ANIMATOR_PARAM_TYPES)}."
                )
            default_raw = item.get("default")
            if type_name == "Float":
                number, failure = _set_number(
                    default_raw, f"parameters[{index}].default", required=False, default=0.0
                )
                if failure or number is None:
                    return [], failure
                default_value: Any = float(number)
                default_text = repr(float(number))
            elif type_name == "Int":
                integer, failure = _set_int(
                    default_raw, f"parameters[{index}].default", required=False, default=0
                )
                if failure or integer is None:
                    return [], failure
                default_value = int(integer)
                default_text = str(int(integer))
            else:
                flag, failure = _set_bool(
                    default_raw,
                    f"parameters[{index}].default",
                    required=False,
                    default=False,
                )
                if failure or flag is None:
                    return [], failure
                default_value = bool(flag)
                default_text = "true" if flag else "false"
            parsed.append(
                {
                    "name": name,
                    "type": type_name,
                    "default_text": default_text,
                    "default": default_value,
                }
            )
        return parsed, ""

    @staticmethod
    def _parse_conditions(raw: Any, index: int) -> "tuple[List[Dict[str, Any]], str]":
        """Validasi kondisi satu transition -> list {parameter, mode, threshold}."""
        if raw is None:
            return [], ""
        if not isinstance(raw, list):
            return [], f"transitions[{index}].conditions wajib berupa list."
        parsed: List[Dict[str, Any]] = []
        for position, item in enumerate(raw):
            if not isinstance(item, dict):
                return [], f"transitions[{index}].conditions[{position}] harus berupa object."
            param_raw = item.get("parameter", item.get("name"))
            if not isinstance(param_raw, str) or not param_raw.strip():
                return [], (
                    f"transitions[{index}].conditions[{position}].parameter wajib string "
                    "yang tidak kosong."
                )
            mode_raw = item.get("mode", "if")
            if not isinstance(mode_raw, str):
                return [], (
                    f"transitions[{index}].conditions[{position}].mode wajib string "
                    f"({', '.join(sorted(ANIMATOR_CONDITION_MODES))})."
                )
            mode_key = (
                mode_raw.strip().lower().replace("-", "").replace("_", "").replace(" ", "")
            )
            mode = ANIMATOR_CONDITION_MODES.get(mode_key)
            if mode is None:
                return [], (
                    f"transitions[{index}].conditions[{position}].mode '{mode_raw}' tidak "
                    f"dikenal — pakai {', '.join(sorted(ANIMATOR_CONDITION_MODES))}."
                )
            threshold, failure = _set_number(
                item.get("threshold"),
                f"transitions[{index}].conditions[{position}].threshold",
                required=False,
                default=0.0,
            )
            if failure or threshold is None:
                return [], failure
            parsed.append(
                {
                    "parameter": param_raw.strip(),
                    "mode": mode,
                    "threshold": float(threshold),
                }
            )
        return parsed, ""

    def _parse_transitions(self, raw: Any) -> "tuple[List[Dict[str, Any]], List[str], str]":
        """Validasi ``transitions`` -> (list transition, baris kondisi C#)."""
        if raw is None:
            return [], [], ""
        if not isinstance(raw, list):
            return [], [], "argumen 'transitions' wajib berupa list."
        parsed: List[Dict[str, Any]] = []
        rows: List[str] = []
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                return [], [], f"transitions[{index}] harus berupa object."
            from_raw = item.get("from_state", item.get("from"))
            to_raw = item.get("to_state", item.get("to"))
            if not isinstance(from_raw, str) or not from_raw.strip():
                return [], [], f"transitions[{index}].from_state wajib string yang tidak kosong."
            if not isinstance(to_raw, str) or not to_raw.strip():
                return [], [], f"transitions[{index}].to_state wajib string yang tidak kosong."
            has_exit, failure = _set_bool(
                item.get("has_exit_time"),
                f"transitions[{index}].has_exit_time",
                required=False,
                default=False,
            )
            if failure or has_exit is None:
                return [], [], failure
            duration, failure = _set_number(
                item.get("duration"),
                f"transitions[{index}].duration",
                required=False,
                default=0.1,
                minimum=0.0,
            )
            if failure or duration is None:
                return [], [], failure
            interruption_raw = item.get("interruption", item.get("interruption_source"))
            if interruption_raw is None:
                interruption_raw = "none"
            if not isinstance(interruption_raw, str):
                return [], [], f"transitions[{index}].interruption wajib string."
            interruption_key = (
                interruption_raw.strip().lower().replace("-", "_").replace(" ", "_")
            )
            interruption = ANIMATOR_INTERRUPTION_SOURCES.get(interruption_key)
            if interruption is None:
                return [], [], (
                    f"transitions[{index}].interruption '{interruption_raw}' tidak dikenal — "
                    f"pakai {', '.join(sorted(ANIMATOR_INTERRUPTION_SOURCES))}."
                )
            conditions, failure = self._parse_conditions(item.get("conditions"), index)
            if failure:
                return [], [], failure
            if item.get("parameter") is not None:
                single, failure = self._parse_conditions(
                    [
                        {
                            "parameter": item.get("parameter"),
                            "mode": item.get("mode", "if"),
                            "threshold": item.get("threshold", 0.0),
                        }
                    ],
                    index,
                )
                if failure:
                    return [], [], failure
                conditions = conditions + single
            for condition in conditions:
                rows.append(
                    f"{index}|{condition['parameter']}|{condition['mode']}|"
                    f"{condition['threshold']}"
                )
            parsed.append(
                {
                    "from": from_raw.strip(),
                    "to": to_raw.strip(),
                    "has_exit_time": bool(has_exit),
                    "duration": float(duration),
                    "interruption": interruption,
                    "conditions": conditions,
                }
            )
        return parsed, rows, ""

    @staticmethod
    def _parse_blend_tree(raw: Any) -> "tuple[Optional[Dict[str, Any]], str]":
        """Validasi ``blend_tree`` opsional -> dict spec untuk script C#."""
        if raw is None:
            return None, ""
        if not isinstance(raw, dict):
            return None, "argumen 'blend_tree' wajib berupa object."
        type_raw = raw.get("type", "1D")
        if not isinstance(type_raw, str):
            return None, "blend_tree.type wajib string ('1D' atau '2D')."
        blend_type = type_raw.strip().upper()
        if blend_type not in ("1D", "2D"):
            return None, f"blend_tree.type '{type_raw}' tidak dikenal — pakai '1D' atau '2D'."
        parameter = raw.get("parameter", raw.get("blend_parameter"))
        if not isinstance(parameter, str) or not parameter.strip():
            return None, "blend_tree.parameter wajib string yang tidak kosong (nama parameter)."
        name_raw = raw.get("name", "Blend Tree")
        name = name_raw.strip() if isinstance(name_raw, str) and name_raw.strip() else "Blend Tree"
        state_raw = raw.get("state", "")
        state = state_raw.strip() if isinstance(state_raw, str) else ""
        motions = raw.get("motions", raw.get("thresholds", raw.get("children")))
        if not isinstance(motions, list) or not motions:
            return None, "blend_tree.motions wajib list {threshold, state} yang tidak kosong."
        thresholds: List[float] = []
        states: List[str] = []
        for index, item in enumerate(motions):
            if not isinstance(item, dict):
                return None, (
                    f"blend_tree.motions[{index}] harus berupa object {{threshold, state}}."
                )
            threshold, failure = _set_number(
                item.get("threshold"), f"blend_tree.motions[{index}].threshold", required=True
            )
            if failure or threshold is None:
                return None, failure
            state_name = item.get("state", item.get("motion"))
            if not isinstance(state_name, str) or not state_name.strip():
                return None, (
                    f"blend_tree.motions[{index}].state wajib string yang tidak kosong."
                )
            thresholds.append(float(threshold))
            states.append(state_name.strip())
        return (
            {
                "type": blend_type,
                "name": name,
                "parameter": parameter.strip(),
                "state": state,
                "thresholds": thresholds,
                "states": states,
            },
            "",
        )

    # -- verification -----------------------------------------------------
    @staticmethod
    def _verify_parameters(
        requested: List[Dict[str, Any]], result: Dict[str, Any]
    ) -> List[str]:
        problems: List[str] = []
        read_back = [item for item in (result.get("parameters") or []) if isinstance(item, dict)]
        for wanted in requested:
            match = None
            for item in read_back:
                if _unq(item.get("name")) == wanted["name"]:
                    match = item
                    break
            if match is None:
                problems.append(
                    f"parameter '{wanted['name']}' tidak ada di AnimatorController setelah "
                    "Unity selesai"
                )
                continue
            type_now = _unq(match.get("type"))
            if type_now != wanted["type"]:
                problems.append(
                    f"parameter '{wanted['name']}' bertipe {type_now!r}, bukan "
                    f"{wanted['type']!r}"
                )
            default_now = match.get("default")
            if wanted["type"] == "Float":
                number = _set_as_number(default_now)
                if number is None or abs(number - float(wanted["default"])) > SET_VALUE_TOLERANCE:
                    problems.append(
                        f"default parameter '{wanted['name']}' terbaca {default_now!r}, bukan "
                        f"{wanted['default']!r}"
                    )
            elif wanted["type"] == "Int":
                integer = _set_as_int(default_now)
                if integer is None or int(integer) != int(wanted["default"]):
                    problems.append(
                        f"default parameter '{wanted['name']}' terbaca {default_now!r}, bukan "
                        f"{wanted['default']!r}"
                    )
            else:
                flag = _set_as_bool(default_now)
                if flag is None or bool(flag) != bool(wanted["default"]):
                    problems.append(
                        f"default parameter '{wanted['name']}' terbaca {default_now!r}, bukan "
                        f"{wanted['default']!r}"
                    )
        return problems

    @staticmethod
    def _verify_transitions(
        requested: List[Dict[str, Any]], result: Dict[str, Any]
    ) -> List[str]:
        problems: List[str] = []
        read_back = [item for item in (result.get("transitions") or []) if isinstance(item, dict)]
        consumed = [False] * len(read_back)
        for wanted in requested:
            match = None
            for index, item in enumerate(read_back):
                if consumed[index]:
                    continue
                if _unq(item.get("from")) != wanted["from"]:
                    continue
                if _unq(item.get("to")) != wanted["to"]:
                    continue
                match = item
                consumed[index] = True
                break
            label = f"{wanted['from']} -> {wanted['to']}"
            if match is None:
                problems.append(
                    f"transition {label} tidak ada di controller setelah Unity selesai"
                )
                continue
            exit_now = _set_as_bool(match.get("has_exit_time"))
            if exit_now is None or bool(exit_now) != bool(wanted["has_exit_time"]):
                problems.append(
                    f"transition {label}: Has Exit Time terbaca {match.get('has_exit_time')!r}, "
                    f"bukan {wanted['has_exit_time']!r}"
                )
            duration_now = _set_as_number(match.get("duration"))
            if (
                duration_now is None
                or abs(duration_now - float(wanted["duration"])) > SET_VALUE_TOLERANCE
            ):
                problems.append(
                    f"transition {label}: Duration terbaca {match.get('duration')!r}, bukan "
                    f"{wanted['duration']!r}"
                )
            interruption_now = _unq(match.get("interruption"))
            if interruption_now != wanted["interruption"]:
                problems.append(
                    f"transition {label}: Interruption Source terbaca {interruption_now!r}, "
                    f"bukan {wanted['interruption']!r}"
                )
            conditions = [
                item for item in (match.get("conditions") or []) if isinstance(item, dict)
            ]
            if len(conditions) != len(wanted["conditions"]):
                problems.append(
                    f"transition {label}: jumlah kondisi terbaca {len(conditions)}, "
                    f"bukan {len(wanted['conditions'])}"
                )
                continue
            for position, wanted_condition in enumerate(wanted["conditions"]):
                now = conditions[position]
                if _unq(now.get("parameter")) != wanted_condition["parameter"]:
                    problems.append(
                        f"transition {label}: kondisi[{position}] parameter terbaca "
                        f"{_unq(now.get('parameter'))!r}, bukan "
                        f"{wanted_condition['parameter']!r}"
                    )
                if _unq(now.get("mode")) != wanted_condition["mode"]:
                    problems.append(
                        f"transition {label}: kondisi[{position}] mode terbaca "
                        f"{_unq(now.get('mode'))!r}, bukan {wanted_condition['mode']!r}"
                    )
                threshold_now = _set_as_number(now.get("threshold"))
                if (
                    threshold_now is None
                    or abs(threshold_now - float(wanted_condition["threshold"]))
                    > SET_VALUE_TOLERANCE
                ):
                    problems.append(
                        f"transition {label}: kondisi[{position}] threshold terbaca "
                        f"{now.get('threshold')!r}, bukan {wanted_condition['threshold']!r}"
                    )
        return problems

    @staticmethod
    def _verify_blend_tree(requested: Dict[str, Any], result: Dict[str, Any]) -> List[str]:
        problems: List[str] = []
        expected_type = "Simple1D" if requested["type"] == "1D" else "SimpleDirectional2D"
        trees = [item for item in (result.get("blend_trees") or []) if isinstance(item, dict)]
        match = None
        for item in trees:
            if (
                _unq(item.get("blend_type")) == expected_type
                and _unq(item.get("blend_parameter")) == requested["parameter"]
            ):
                match = item
                break
        if match is None:
            return [
                f"Blend Tree {requested['type']} dengan parameter "
                f"{requested['parameter']!r} tidak ditemukan di controller setelah Unity selesai"
            ]
        children = [item for item in (match.get("children") or []) if isinstance(item, dict)]
        if len(children) != len(requested["states"]):
            problems.append(
                f"Blend Tree: jumlah child terbaca {len(children)}, bukan "
                f"{len(requested['states'])}"
            )
            return problems
        for position, wanted_state in enumerate(requested["states"]):
            child = children[position]
            threshold_now = _set_as_number(child.get("threshold"))
            wanted_threshold = float(requested["thresholds"][position])
            if threshold_now is None or abs(threshold_now - wanted_threshold) > SET_VALUE_TOLERANCE:
                problems.append(
                    f"Blend Tree: threshold child[{position}] terbaca {child.get('threshold')!r}, "
                    f"bukan {wanted_threshold!r}"
                )
            state_now = _unq(child.get("state"))
            if state_now != wanted_state:
                problems.append(
                    f"Blend Tree: child[{position}] menunjuk state {state_now!r}, bukan "
                    f"{wanted_state!r}"
                )
        return problems

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        controller = self._resolve(arguments.get("controller_path"), argument="controller_path")
        controller_arg = self._asset_arg(controller)
        context: Dict[str, Any] = {"controller": controller_arg}

        failure_payload = self._check_asset(controller, context)
        if failure_payload is not None:
            return failure_payload
        if not controller_arg.lower().startswith("assets/"):
            return self._error(
                "Argumen 'controller_path' harus berada di bawah Assets/ agar bisa dimuat "
                f"AssetDatabase (dapat: {controller_arg}).",
                **context,
            )

        layer, failure = _set_int(
            arguments.get("layer"), "layer", required=False, default=0, minimum=0
        )
        if failure or layer is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)

        parameters, failure = self._parse_parameters(arguments.get("parameters"))
        if failure:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        transitions, condition_rows, failure = self._parse_transitions(
            arguments.get("transitions")
        )
        if failure:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        blend_tree, failure = self._parse_blend_tree(arguments.get("blend_tree"))
        if failure:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        if not parameters and not transitions and blend_tree is None:
            return self._error(
                "Tidak ada yang di-setting: sertakan minimal salah satu dari 'parameters', "
                "'transitions', atau 'blend_tree'.",
                **context,
            )
        context["parameters"] = [item["name"] for item in parameters]
        context["transitions"] = [f"{item['from']} -> {item['to']}" for item in transitions]

        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload
        lock_reason = _unity_lock_message(self.bound_root)
        if lock_reason:
            return self._error(lock_reason, **context)

        spec: Dict[str, Any] = {
            "layer": int(layer),
            "parameters": parameters,
            "transitions": transitions,
            "condition_rows": condition_rows,
            "blend_tree": blend_tree or {},
        }
        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_animator_set_script(
                str(result_path), controller_arg, spec
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(st, res, controller_arg),
        )
        if error_payload is not None:
            return error_payload

        result = run.get("result") or {}
        problems: List[str] = []
        problems.extend(self._verify_parameters(parameters, result))
        problems.extend(self._verify_transitions(transitions, result))
        if blend_tree is not None:
            problems.extend(self._verify_blend_tree(blend_tree, result))
        if problems:
            return self._error(
                "Verifikasi animator_set gagal: " + "; ".join(problems),
                unity_status=status,
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "controller": controller_arg,
            "layer_index": _set_as_int(result.get("layer_index")) or 0,
            "parameters": [item["name"] for item in parameters],
            "transitions": [f"{item['from']} -> {item['to']}" for item in transitions],
            "blend_tree": blend_tree or None,
            "parameters_added": _set_as_int(result.get("parameters_added")) or 0,
            "parameters_existing": _set_as_int(result.get("parameters_existing")) or 0,
            "states_created": _set_as_int(result.get("states_created")) or 0,
            "transitions_added": _set_as_int(result.get("transitions_added")) or 0,
            "blend_tree_created": bool(_set_as_bool(result.get("blend_tree_created")) or False),
            "animator_verified": True,
            "unity_status": status,
            "unity_result": result,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


def build_animator_set_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 30th (write) Unity tool: ``unity3d.coder.animator_set``."""
    if root is not None:
        set_injected_root(root)
    return AnimatorSetTool(service, root=root)


# ---------------------------------------------------------------------------
# 31. physics_set (WRITE: nilai Rigidbody + Collider + layer/tag/isStatic)
# ---------------------------------------------------------------------------
_PHYSICS_SET_SCRIPT_NAME = "AetherTools_PhysicsSet.cs"
_PHYSICS_SET_METHOD = "AetherTools_PhysicsSet.SetPhysics"
_PHYSICS_SET_TIMEOUT = 120

#: Key ``rigidbody`` yang dikenali ``physics_set`` (nama ternormalisasi).
_PHYSICS_RIGIDBODY_KEYS = ("mass", "drag", "angulardrag", "usegravity", "iskinematic")
#: Key ``collider`` yang dikenali ``physics_set`` (nama ternormalisasi).
_PHYSICS_COLLIDER_KEYS = ("type", "istrigger", "center", "size", "radius", "height")

_PHYSICS_SET_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.physics_set (deleted again).
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_PhysicsSet
{
    private const string ResultPath = @"__RESULT__";
    private const string ScenePath = @"__SCENE__";
    private const string ObjectName = @"__OBJECT__";
    private const string RigidbodyFlags = @"__RB_FLAGS__";
    private const float RbMassValue = __MASS__;
    private const float RbDragValue = __DRAG__;
    private const float RbAngularDragValue = __ANGULAR_DRAG__;
    private const bool RbUseGravityValue = __USE_GRAVITY__;
    private const bool RbIsKinematicValue = __IS_KINEMATIC__;
    private const string ColliderTypeName = @"__COLLIDER_TYPE__";
    private const string ColliderFlags = @"__COLLIDER_FLAGS__";
    private const bool ColliderIsTriggerValue = __IS_TRIGGER__;
    private const float ColliderCenterX = __CENTER_X__;
    private const float ColliderCenterY = __CENTER_Y__;
    private const float ColliderCenterZ = __CENTER_Z__;
    private const float ColliderSizeX = __SIZE_X__;
    private const float ColliderSizeY = __SIZE_Y__;
    private const float ColliderSizeZ = __SIZE_Z__;
    private const float ColliderRadiusValue = __RADIUS__;
    private const float ColliderHeightValue = __HEIGHT__;
    private const string LayerName = @"__LAYER__";
    private const string TagName = @"__TAG__";
    private const string MiscFlags = @"__MISC_FLAGS__";
    private const bool IsStaticValue = __IS_STATIC__;
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string NumberField(string key, float value)
    {
        return Quote + key + Quote + ": " + value.ToString("R", CultureInfo.InvariantCulture);
    }

    private static string IntField(string key, int value)
    {
        return Quote + key + Quote + ": " + value.ToString(CultureInfo.InvariantCulture);
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static bool HasFlag(string flags, string flag)
    {
        if (flags == null || flags == "" || flag == "") { return false; }
        return (" " + flags + " ").IndexOf(" " + flag + " ", StringComparison.Ordinal) >= 0;
    }

    private static string ObjectFileId(GameObject go)
    {
        try
        {
            string raw = GlobalObjectId.GetGlobalObjectIdSlow(go).ToString();
            string[] bits = raw.Split('-');
            if (bits.Length >= 2) { return bits[bits.Length - 2]; }
        }
        catch (Exception) { }
        return "";
    }

    private static bool TagExistsInTagManager(string tag)
    {
        UnityEngine.Object[] assets =
            AssetDatabase.LoadAllAssetsAtPath("ProjectSettings/TagManager.asset");
        if (assets == null || assets.Length == 0) { return false; }
        SerializedObject manager = new SerializedObject(assets[0]);
        SerializedProperty tags = manager.FindProperty("tags");
        if (tags == null || !tags.isArray) { return false; }
        for (int i = 0; i < tags.arraySize; i++)
        {
            SerializedProperty entry = tags.GetArrayElementAtIndex(i);
            if (entry != null && entry.stringValue == tag) { return true; }
        }
        return false;
    }

    public static void SetPhysics()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject go = GameObject.Find(ObjectName);
            if (go == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("game_object", Esc(ObjectName))));
                return;
            }
            string fileId = ObjectFileId(go);

            bool rigidbodyAdded = false;
            Rigidbody body = go.GetComponent<Rigidbody>();
            if (RigidbodyFlags != "" && body == null)
            {
                body = go.AddComponent<Rigidbody>();
                rigidbodyAdded = body != null;
            }
            if (RigidbodyFlags != "" && body == null)
            {
                WriteResult(Payload(
                    Field("status", "COMPONENT_FAILED"),
                    Field("game_object", Esc(ObjectName)),
                    Field("component", "Rigidbody")));
                return;
            }
            if (body != null)
            {
                if (HasFlag(RigidbodyFlags, "mass")) { body.mass = RbMassValue; }
                if (HasFlag(RigidbodyFlags, "drag")) { body.drag = RbDragValue; }
                if (HasFlag(RigidbodyFlags, "angular_drag")) { body.angularDrag = RbAngularDragValue; }
                if (HasFlag(RigidbodyFlags, "use_gravity")) { body.useGravity = RbUseGravityValue; }
                if (HasFlag(RigidbodyFlags, "is_kinematic")) { body.isKinematic = RbIsKinematicValue; }
            }

            Collider collider = go.GetComponent<Collider>();
            bool colliderAdded = false;
            if (ColliderTypeName != "")
            {
                string current = collider == null ? "" : collider.GetType().Name;
                if (current != ColliderTypeName)
                {
                    if (ColliderTypeName == "BoxCollider") { collider = go.AddComponent<BoxCollider>(); }
                    else if (ColliderTypeName == "SphereCollider") { collider = go.AddComponent<SphereCollider>(); }
                    else if (ColliderTypeName == "CapsuleCollider") { collider = go.AddComponent<CapsuleCollider>(); }
                    else
                    {
                        WriteResult(Payload(
                            Field("status", "UNKNOWN_COLLIDER"),
                            Field("game_object", Esc(ObjectName)),
                            Field("collider_type", Esc(ColliderTypeName))));
                        return;
                    }
                    colliderAdded = collider != null;
                }
            }
            else if (collider == null)
            {
                WriteResult(Payload(
                    Field("status", "COLLIDER_NOT_FOUND"),
                    Field("game_object", Esc(ObjectName))));
                return;
            }
            if (collider == null)
            {
                WriteResult(Payload(
                    Field("status", "COMPONENT_FAILED"),
                    Field("game_object", Esc(ObjectName)),
                    Field("component", Esc(ColliderTypeName))));
                return;
            }

            BoxCollider box = collider as BoxCollider;
            SphereCollider sphere = collider as SphereCollider;
            CapsuleCollider capsule = collider as CapsuleCollider;
            Vector3 center = new Vector3(ColliderCenterX, ColliderCenterY, ColliderCenterZ);
            Vector3 size = new Vector3(ColliderSizeX, ColliderSizeY, ColliderSizeZ);
            if (ColliderFlags != "")
            {
                if (HasFlag(ColliderFlags, "is_trigger")) { collider.isTrigger = ColliderIsTriggerValue; }
                if (HasFlag(ColliderFlags, "center"))
                {
                    if (box != null) { box.center = center; }
                    else if (sphere != null) { sphere.center = center; }
                    else if (capsule != null) { capsule.center = center; }
                }
                if (HasFlag(ColliderFlags, "size") && box != null) { box.size = size; }
                if (HasFlag(ColliderFlags, "radius"))
                {
                    if (sphere != null) { sphere.radius = ColliderRadiusValue; }
                    else if (capsule != null) { capsule.radius = ColliderRadiusValue; }
                }
                if (HasFlag(ColliderFlags, "height") && capsule != null) { capsule.height = ColliderHeightValue; }
            }

            if (LayerName != "")
            {
                int layerIndex = LayerMask.NameToLayer(LayerName);
                if (layerIndex < 0)
                {
                    WriteResult(Payload(
                        Field("status", "LAYER_NOT_FOUND"),
                        Field("game_object", Esc(ObjectName)),
                        Field("layer", Esc(LayerName))));
                    return;
                }
                go.layer = layerIndex;
            }
            if (TagName != "")
            {
                if (!TagExistsInTagManager(TagName))
                {
                    WriteResult(Payload(
                        Field("status", "TAG_NOT_FOUND"),
                        Field("game_object", Esc(ObjectName)),
                        Field("tag", Esc(TagName))));
                    return;
                }
                go.tag = TagName;
            }
            if (HasFlag(MiscFlags, "is_static")) { go.isStatic = IsStaticValue; }

            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            Rigidbody bodyNow = go.GetComponent<Rigidbody>();
            Collider colliderNow = go.GetComponent<Collider>();
            BoxCollider boxNow = colliderNow as BoxCollider;
            SphereCollider sphereNow = colliderNow as SphereCollider;
            CapsuleCollider capsuleNow = colliderNow as CapsuleCollider;

            List<string> parts = new List<string>();
            parts.Add(Field("status", "ok"));
            parts.Add(Field("game_object", Esc(ObjectName)));
            parts.Add(Field("file_id", Esc(fileId)));
            parts.Add(BoolField("saved", saved));
            parts.Add(BoolField("rigidbody_added", rigidbodyAdded));
            parts.Add(BoolField("collider_added", colliderAdded));
            parts.Add(BoolField("has_rigidbody", bodyNow != null));
            parts.Add(NumberField("mass", bodyNow != null ? bodyNow.mass : 0f));
            parts.Add(NumberField("drag", bodyNow != null ? bodyNow.drag : 0f));
            parts.Add(NumberField("angular_drag", bodyNow != null ? bodyNow.angularDrag : 0f));
            parts.Add(BoolField("use_gravity", bodyNow != null && bodyNow.useGravity));
            parts.Add(BoolField("is_kinematic", bodyNow != null && bodyNow.isKinematic));
            parts.Add(Field("collider_type", Esc(colliderNow != null ? colliderNow.GetType().Name : "")));
            parts.Add(BoolField("is_trigger", colliderNow != null && colliderNow.isTrigger));
            if (boxNow != null)
            {
                parts.Add(NumberField("center_x", boxNow.center.x));
                parts.Add(NumberField("center_y", boxNow.center.y));
                parts.Add(NumberField("center_z", boxNow.center.z));
                parts.Add(NumberField("size_x", boxNow.size.x));
                parts.Add(NumberField("size_y", boxNow.size.y));
                parts.Add(NumberField("size_z", boxNow.size.z));
            }
            else if (sphereNow != null)
            {
                parts.Add(NumberField("center_x", sphereNow.center.x));
                parts.Add(NumberField("center_y", sphereNow.center.y));
                parts.Add(NumberField("center_z", sphereNow.center.z));
                parts.Add(NumberField("radius", sphereNow.radius));
            }
            else if (capsuleNow != null)
            {
                parts.Add(NumberField("center_x", capsuleNow.center.x));
                parts.Add(NumberField("center_y", capsuleNow.center.y));
                parts.Add(NumberField("center_z", capsuleNow.center.z));
                parts.Add(NumberField("radius", capsuleNow.radius));
                parts.Add(NumberField("height", capsuleNow.height));
            }
            parts.Add(IntField("layer", go.layer));
            parts.Add(Field("layer_name", Esc(LayerMask.LayerToName(go.layer))));
            parts.Add(Field("tag", Esc(go.tag)));
            parts.Add(BoolField("is_static", go.isStatic));

            WriteResult(Payload(parts.ToArray()));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _physics_key(raw: Any) -> str:
    """Nama key ternormalisasi (``angularDrag`` / ``angular_drag`` -> ``angulardrag``)."""
    return str(raw).strip().lower().replace("_", "").replace("-", "").replace(" ", "")


def _build_physics_set_script(result_path: str, spec: Dict[str, Any]) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_PhysicsSet.cs``."""
    return (
        _PHYSICS_SET_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(str(spec.get("scene_arg") or "")))
        .replace("__OBJECT__", _verbatim(str(spec.get("target") or "")))
        .replace("__RB_FLAGS__", _verbatim(" ".join(spec.get("rigidbody_flags") or [])))
        .replace("__MASS__", _cs_float(spec.get("mass", 0.0)))
        .replace("__DRAG__", _cs_float(spec.get("drag", 0.0)))
        .replace("__ANGULAR_DRAG__", _cs_float(spec.get("angular_drag", 0.0)))
        .replace("__USE_GRAVITY__", "true" if spec.get("use_gravity") else "false")
        .replace("__IS_KINEMATIC__", "true" if spec.get("is_kinematic") else "false")
        .replace("__COLLIDER_TYPE__", _verbatim(str(spec.get("collider_type") or "")))
        .replace("__COLLIDER_FLAGS__", _verbatim(" ".join(spec.get("collider_flags") or [])))
        .replace("__IS_TRIGGER__", "true" if spec.get("is_trigger") else "false")
        .replace("__CENTER_X__", _cs_float(spec.get("center", (0.0, 0.0, 0.0))[0]))
        .replace("__CENTER_Y__", _cs_float(spec.get("center", (0.0, 0.0, 0.0))[1]))
        .replace("__CENTER_Z__", _cs_float(spec.get("center", (0.0, 0.0, 0.0))[2]))
        .replace("__SIZE_X__", _cs_float(spec.get("size", (0.0, 0.0, 0.0))[0]))
        .replace("__SIZE_Y__", _cs_float(spec.get("size", (0.0, 0.0, 0.0))[1]))
        .replace("__SIZE_Z__", _cs_float(spec.get("size", (0.0, 0.0, 0.0))[2]))
        .replace("__RADIUS__", _cs_float(spec.get("radius", 0.0)))
        .replace("__HEIGHT__", _cs_float(spec.get("height", 0.0)))
        .replace("__LAYER__", _verbatim(str(spec.get("layer") or "")))
        .replace("__TAG__", _verbatim(str(spec.get("tag") or "")))
        .replace("__MISC_FLAGS__", _verbatim(" ".join(spec.get("misc_flags") or [])))
        .replace("__IS_STATIC__", "true" if spec.get("is_static") else "false")
    )


def _scene_go_layer(scene: Path, go_file_id: str) -> Optional[int]:
    """``m_Layer`` dokumen GameObject ``go_file_id`` (None bila tidak terbaca)."""
    if not go_file_id:
        return None
    try:
        text = scene.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - best effort
        return None
    docs = list(_SCENE_DOC_RE.finditer(text))
    for index, match in enumerate(docs):
        if str(match.group(1)) != go_file_id:
            continue
        start = match.end()
        end = docs[index + 1].start() if index + 1 < len(docs) else len(text)
        body = text[start:end]
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        if not lines or lines[0] != "GameObject:":
            continue
        found = re.search(r"^[ \t]*m_Layer:[ \t]*(\d+)[ \t]*$", body, re.M)
        return int(found.group(1)) if found else None
    return None


class PhysicsSetTool(_UnityCliAssetTool):
    name = NAMESPACE + "physics_set"
    description = (
        "Set the physics VALUES of a GameObject in a Unity scene (mass / drag / gravity / "
        "isKinematic, collider isTrigger / center / size / radius / height, layer, tag, "
        "isStatic) by driving the installed Unity Editor from the command line; adding the "
        "component itself is scene_add_component's job, this tool fills in the numbers: a "
        "temporary Assets/Editor/AetherTools_PhysicsSet.cs script is written "
        "(EditorSceneManager.OpenScene -> GameObject.Find -> GetComponent<Rigidbody>() ?? "
        "AddComponent<Rigidbody>() -> GetComponent<Collider>() (Box / Sphere / Capsule as "
        "asked or as present) -> LayerMask.NameToLayer -> ProjectSettings/TagManager.asset "
        "check -> go.isStatic -> EditorSceneManager.SaveScene) and the values are read back "
        "from the components. Unity runs in batchmode (-batchmode -nographics -quit "
        "-projectPath <workspace> -executeMethod AetherTools_PhysicsSet.SetPhysics -logFile "
        "<temp log>, 120s timeout) and the script plus its .meta are removed again "
        "afterwards. Args: target (exact m_Name of the GameObject), optional rigidbody "
        "({mass, drag, angular_drag, use_gravity, is_kinematic}), optional collider "
        "({type: BoxCollider|SphereCollider|CapsuleCollider, is_trigger, center: {x,y,z}, "
        "size: {x,y,z}, radius, height}), optional layer (name as in the Layers settings, "
        "e.g. Default), optional tag (must already exist in ProjectSettings/TagManager.asset), "
        "optional is_static (true/false), optional scene_path (default "
        "Assets/Scenes/SampleScene.unity), editor_path (Unity.exe). Only the fields you send "
        "are touched. Unity statuses: ok, NOT_FOUND, COLLIDER_NOT_FOUND, LAYER_NOT_FOUND, "
        "TAG_NOT_FOUND, UNKNOWN_COLLIDER, COMPONENT_FAILED, ERROR. Afterwards the Rigidbody, "
        "the Collider, layer, tag and isStatic are read back and compared with the request; "
        "the tag and the layer are additionally confirmed in the scene YAML. Close the Unity "
        "Editor first (HandleProjectAlreadyOpen)."
    )
    script_name = _PHYSICS_SET_SCRIPT_NAME
    execute_method = _PHYSICS_SET_METHOD
    cli_timeout = _PHYSICS_SET_TIMEOUT
    log_name = "unity_physics_set.log"
    temp_prefix = "aether_physics_set_"
    asset_suffix = ".unity"
    input_schema = {
        "type": "object",
        "properties": {
            "target": {
                "type": "string",
                "description": "Exact m_Name of the GameObject in the scene (e.g. Player).",
            },
            "rigidbody": {
                "type": "object",
                "description": (
                    "Optional Rigidbody values: {mass, drag, angular_drag, use_gravity, "
                    "is_kinematic}. A missing Rigidbody component is added first."
                ),
            },
            "collider": {
                "type": "object",
                "description": (
                    "Optional Collider values: {type: BoxCollider|SphereCollider|"
                    "CapsuleCollider, is_trigger, center: {x,y,z}, size: {x,y,z}, radius, "
                    "height}. Without 'type' the collider already on the GameObject is used."
                ),
            },
            "layer": {
                "type": "string",
                "description": "Optional layer name from the Layers settings (e.g. Default).",
            },
            "tag": {
                "type": "string",
                "description": "Optional tag that already exists in ProjectSettings/TagManager.asset (e.g. Player).",
            },
            "is_static": {
                "type": "boolean",
                "description": "Optional GameObject.isStatic flag (true/false).",
            },
            "scene_path": {
                "type": "string",
                "description": "Optional .unity scene (default Assets/Scenes/SampleScene.unity).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["target"],
    }

    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any], go_name: str) -> str:
        if status == "NOT_FOUND":
            return (
                f"GameObject '{go_name}' tidak ditemukan di scene (status Unity: NOT_FOUND)."
            )
        if status == "COLLIDER_NOT_FOUND":
            return (
                f"GameObject '{go_name}' tidak punya Collider dan 'collider.type' tidak "
                "disebut — tambahkan collider dulu (status Unity: COLLIDER_NOT_FOUND)."
            )
        if status == "UNKNOWN_COLLIDER":
            return (
                f"collider.type '{result.get('collider_type') or '?'}' tidak dikenal — pakai "
                "BoxCollider / SphereCollider / CapsuleCollider (status Unity: "
                "UNKNOWN_COLLIDER)."
            )
        if status == "LAYER_NOT_FOUND":
            return (
                f"Layer '{result.get('layer') or '?'}' tidak ada di Tags and Layers "
                "(status Unity: LAYER_NOT_FOUND)."
            )
        if status == "TAG_NOT_FOUND":
            return (
                f"Tag '{result.get('tag') or '?'}' belum ada di TagManager "
                "(ProjectSettings/TagManager.asset) — tambahkan dulu tag-nya "
                "(status Unity: TAG_NOT_FOUND)."
            )
        if status == "COMPONENT_FAILED":
            return (
                f"Unity gagal menambahkan komponen '{result.get('component') or '?'}' ke "
                f"'{go_name}' (status Unity: COMPONENT_FAILED)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    # -- argument parsing -------------------------------------------------
    def _parse_rigidbody(self, raw: Any, context: Dict[str, Any]) -> "tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]":
        """Validasi ``rigidbody`` -> dict nilai + flag yang diminta."""
        parsed: Dict[str, Any] = {"flags": []}
        if raw is None:
            return parsed, None
        if not isinstance(raw, dict):
            return None, self._error("Argumen 'rigidbody' wajib berupa object.", **context)
        for key, value in raw.items():
            normalized = _physics_key(key)
            if normalized not in _PHYSICS_RIGIDBODY_KEYS:
                return None, self._error(
                    f"rigidbody.{key} tidak dikenal — pakai salah satu dari: mass, drag, "
                    "angular_drag, use_gravity, is_kinematic.",
                    **context,
                )
            if normalized in ("mass", "drag", "angulardrag"):
                number, failure = _set_number(value, f"rigidbody.{key}", minimum=0.0)
                if failure or number is None:
                    return None, self._error(f"Argumen tidak valid: {failure}", **context)
                field = "angular_drag" if normalized == "angulardrag" else normalized
                parsed[field] = float(number)
                parsed["flags"].append(field)
            else:
                flag, failure = _set_bool(value, f"rigidbody.{key}")
                if failure or flag is None:
                    return None, self._error(f"Argumen tidak valid: {failure}", **context)
                field = "use_gravity" if normalized == "usegravity" else "is_kinematic"
                parsed[field] = bool(flag)
                parsed["flags"].append(field)
        return parsed, None

    def _parse_collider(self, raw: Any, context: Dict[str, Any]) -> "tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]":
        """Validasi ``collider`` -> dict nilai + flag yang diminta."""
        parsed: Dict[str, Any] = {
            "flags": [],
            "center": (0.0, 0.0, 0.0),
            "size": (0.0, 0.0, 0.0),
        }
        if raw is None:
            return parsed, None
        if not isinstance(raw, dict):
            return None, self._error("Argumen 'collider' wajib berupa object.", **context)
        for key, value in raw.items():
            normalized = _physics_key(key)
            if normalized not in _PHYSICS_COLLIDER_KEYS:
                return None, self._error(
                    f"collider.{key} tidak dikenal — pakai salah satu dari: type, is_trigger, "
                    "center, size, radius, height.",
                    **context,
                )
            if normalized == "type":
                if not isinstance(value, str) or not value.strip():
                    return None, self._error(
                        "collider.type wajib string (BoxCollider / SphereCollider / "
                        "CapsuleCollider).",
                        **context,
                    )
                collider_type = PHYSICS_COLLIDER_TYPES.get(_physics_key(value))
                if collider_type is None:
                    return None, self._error(
                        f"collider.type '{value}' tidak dikenal — pakai BoxCollider / "
                        "SphereCollider / CapsuleCollider.",
                        **context,
                    )
                parsed["type"] = collider_type
            elif normalized == "istrigger":
                flag, failure = _set_bool(value, f"collider.{key}")
                if failure or flag is None:
                    return None, self._error(f"Argumen tidak valid: {failure}", **context)
                parsed["is_trigger"] = bool(flag)
                parsed["flags"].append("is_trigger")
            elif normalized in ("center", "size"):
                vector, failure = _parse_vector(value, key=f"collider.{key}", default=0.0)
                if failure:
                    return None, self._error(f"Argumen tidak valid: {failure}", **context)
                parsed[normalized] = vector
                parsed["flags"].append(normalized)
            else:
                number, failure = _set_number(value, f"collider.{key}", strictly_positive=True)
                if failure or number is None:
                    return None, self._error(f"Argumen tidak valid: {failure}", **context)
                parsed[normalized] = float(number)
                parsed["flags"].append(normalized)
        return parsed, None

    # -- verification -----------------------------------------------------
    @staticmethod
    def _verify_physics(
        rigidbody: Dict[str, Any], collider: Dict[str, Any], result: Dict[str, Any]
    ) -> List[str]:
        problems: List[str] = []
        rb_flags = rigidbody.get("flags") or []
        if rb_flags:
            if not bool(_set_as_bool(result.get("has_rigidbody")) or False):
                problems.append("Rigidbody tidak ada di GameObject setelah Unity selesai")
            else:
                for field in ("mass", "drag", "angular_drag"):
                    if field not in rb_flags:
                        continue
                    now = _set_as_number(result.get(field))
                    if now is None or abs(now - float(rigidbody[field])) > SET_VALUE_TOLERANCE:
                        problems.append(
                            f"Rigidbody.{field} terbaca {result.get(field)!r}, bukan "
                            f"{rigidbody[field]!r}"
                        )
                for field in ("use_gravity", "is_kinematic"):
                    if field not in rb_flags:
                        continue
                    now_flag = _set_as_bool(result.get(field))
                    if now_flag is None or bool(now_flag) != bool(rigidbody[field]):
                        problems.append(
                            f"Rigidbody.{field} terbaca {result.get(field)!r}, bukan "
                            f"{rigidbody[field]!r}"
                        )
        collider_type = _unq(result.get("collider_type"))
        collider_flags = collider.get("flags") or []
        if collider.get("type") and collider_type != collider["type"]:
            problems.append(
                f"Collider terbaca {collider_type!r}, bukan {collider['type']!r}"
            )
        if not collider_type:
            problems.append("Collider tidak ada di GameObject setelah Unity selesai")
            return problems
        if "is_trigger" in collider_flags:
            now_flag = _set_as_bool(result.get("is_trigger"))
            if now_flag is None or bool(now_flag) != bool(collider.get("is_trigger")):
                problems.append(
                    f"Collider.isTrigger terbaca {result.get('is_trigger')!r}, bukan "
                    f"{collider.get('is_trigger')!r}"
                )
        if "center" in collider_flags:
            for axis, position in (("x", 0), ("y", 1), ("z", 2)):
                now = _set_as_number(result.get(f"center_{axis}"))
                wanted = float(collider["center"][position])
                if now is None or abs(now - wanted) > SET_VALUE_TOLERANCE:
                    problems.append(
                        f"Collider.center.{axis} terbaca {result.get(f'center_{axis}')!r}, "
                        f"bukan {wanted!r}"
                    )
        if "size" in collider_flags:
            if collider_type != "BoxCollider":
                problems.append(
                    f"collider.size diabaikan: collider '{collider_type}' tidak punya size "
                    "(hanya BoxCollider)"
                )
            else:
                for axis, position in (("x", 0), ("y", 1), ("z", 2)):
                    now = _set_as_number(result.get(f"size_{axis}"))
                    wanted = float(collider["size"][position])
                    if now is None or abs(now - wanted) > SET_VALUE_TOLERANCE:
                        problems.append(
                            f"Collider.size.{axis} terbaca {result.get(f'size_{axis}')!r}, "
                            f"bukan {wanted!r}"
                        )
        if "radius" in collider_flags:
            if collider_type not in ("SphereCollider", "CapsuleCollider"):
                problems.append(
                    f"collider.radius diabaikan: collider '{collider_type}' tidak punya radius"
                )
            else:
                now = _set_as_number(result.get("radius"))
                if now is None or abs(now - float(collider["radius"])) > SET_VALUE_TOLERANCE:
                    problems.append(
                        f"Collider.radius terbaca {result.get('radius')!r}, bukan "
                        f"{collider['radius']!r}"
                    )
        if "height" in collider_flags:
            if collider_type != "CapsuleCollider":
                problems.append(
                    f"collider.height diabaikan: collider '{collider_type}' tidak punya height"
                )
            else:
                now = _set_as_number(result.get("height"))
                if now is None or abs(now - float(collider["height"])) > SET_VALUE_TOLERANCE:
                    problems.append(
                        f"Collider.height terbaca {result.get('height')!r}, bukan "
                        f"{collider['height']!r}"
                    )
        return problems

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        raw_target = arguments.get("target", arguments.get("game_object"))
        if not isinstance(raw_target, str) or not raw_target.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'target' berupa string yang tidak kosong."
            )
        target = raw_target.strip()
        context: Dict[str, Any] = {"game_object": target}

        rigidbody, failure_payload = self._parse_rigidbody(arguments.get("rigidbody"), context)
        if failure_payload is not None or rigidbody is None:
            return failure_payload
        collider, failure_payload = self._parse_collider(arguments.get("collider"), context)
        if failure_payload is not None or collider is None:
            return failure_payload

        layer_raw = arguments.get("layer")
        layer = ""
        if layer_raw is not None:
            if not isinstance(layer_raw, str) or not layer_raw.strip():
                return self._error(
                    "Argumen 'layer' wajib berupa nama layer (mis. 'Default').", **context
                )
            layer = layer_raw.strip()
            context["layer"] = layer
        tag_raw = arguments.get("tag")
        tag = ""
        if tag_raw is not None:
            if not isinstance(tag_raw, str) or not tag_raw.strip():
                return self._error(
                    "Argumen 'tag' wajib berupa string yang tidak kosong (mis. 'Player').",
                    **context,
                )
            tag = tag_raw.strip()
            context["tag"] = tag
        is_static = False
        has_is_static = arguments.get("is_static") is not None
        if has_is_static:
            parsed_static, failure = _set_bool(arguments.get("is_static"), "is_static")
            if failure or parsed_static is None:
                return self._error(f"Argumen tidak valid: {failure}", **context)
            is_static = bool(parsed_static)
            context["is_static"] = is_static

        if (
            not (rigidbody.get("flags") or [])
            and not (collider.get("flags") or [])
            and not collider.get("type")
            and not layer
            and not tag
            and not has_is_static
        ):
            return self._error(
                "Tidak ada yang di-setting: sertakan minimal salah satu dari 'rigidbody', "
                "'collider', 'layer', 'tag', atau 'is_static'.",
                **context,
            )

        scene, failure_payload = self._scene_optional(arguments, context)
        if failure_payload is not None or scene is None:
            return failure_payload
        failure_payload = self._check_scene(scene, context)
        if failure_payload is not None:
            return failure_payload
        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        item, error = self._require_go(scene, target, context)
        if error is not None or item is None:
            return error
        lock_reason = _unity_lock_message(self.bound_root)
        if lock_reason:
            return self._error(lock_reason, **context)

        spec: Dict[str, Any] = {
            "scene_arg": self._asset_arg(scene),
            "target": target,
            "rigidbody_flags": list(rigidbody.get("flags") or []),
            "mass": float(rigidbody.get("mass", 0.0)),
            "drag": float(rigidbody.get("drag", 0.0)),
            "angular_drag": float(rigidbody.get("angular_drag", 0.0)),
            "use_gravity": bool(rigidbody.get("use_gravity", False)),
            "is_kinematic": bool(rigidbody.get("is_kinematic", False)),
            "collider_type": str(collider.get("type") or ""),
            "collider_flags": list(collider.get("flags") or []),
            "is_trigger": bool(collider.get("is_trigger", False)),
            "center": collider.get("center") or (0.0, 0.0, 0.0),
            "size": collider.get("size") or (0.0, 0.0, 0.0),
            "radius": float(collider.get("radius", 0.0)),
            "height": float(collider.get("height", 0.0)),
            "layer": layer,
            "tag": tag,
            "misc_flags": ["is_static"] if has_is_static else [],
            "is_static": is_static,
        }
        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_physics_set_script(
                str(result_path), spec
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(st, res, target),
        )
        if error_payload is not None:
            return error_payload

        result = run.get("result") or {}
        problems: List[str] = []
        problems.extend(self._verify_physics(rigidbody, collider, result))
        layer_now = _set_as_int(result.get("layer"))
        layer_name_now = _unq(result.get("layer_name"))
        if layer and layer_name_now != layer:
            problems.append(
                f"GameObject.layer terbaca {layer_name_now!r} (index {layer_now!r}), bukan "
                f"{layer!r}"
            )
        tag_now = _unq(result.get("tag"))
        if tag and tag_now != tag:
            problems.append(f"GameObject.tag terbaca {tag_now!r}, bukan {tag!r}")
        if has_is_static:
            static_now = _set_as_bool(result.get("is_static"))
            if static_now is None or bool(static_now) != bool(is_static):
                problems.append(
                    f"GameObject.isStatic terbaca {result.get('is_static')!r}, bukan "
                    f"{is_static!r}"
                )
        file_id = str(result.get("file_id") or item.get("file_id") or "")
        if tag:
            current_tag = _scene_go_tag(scene, file_id)
            if not current_tag:
                problems.append(
                    f"m_TagString GameObject '{target}' tidak bisa dibaca dari scene YAML"
                )
            elif current_tag != tag:
                problems.append(
                    f"m_TagString GameObject '{target}' di scene masih '{current_tag}', "
                    f"bukan '{tag}'"
                )
        if layer:
            current_layer = _scene_go_layer(scene, file_id)
            expected_layer = _set_as_int(result.get("layer"))
            if current_layer is None:
                problems.append(
                    f"m_Layer GameObject '{target}' tidak bisa dibaca dari scene YAML"
                )
            elif expected_layer is not None and int(current_layer) != int(expected_layer):
                problems.append(
                    f"m_Layer GameObject '{target}' di scene masih {current_layer}, bukan "
                    f"{expected_layer}"
                )
        if problems:
            return self._error(
                "Verifikasi physics_set gagal: " + "; ".join(problems),
                unity_status=status,
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "game_object": target,
            "file_id": file_id,
            "rigidbody": {
                "mass": _set_as_number(result.get("mass")),
                "drag": _set_as_number(result.get("drag")),
                "angular_drag": _set_as_number(result.get("angular_drag")),
                "use_gravity": _set_as_bool(result.get("use_gravity")),
                "is_kinematic": _set_as_bool(result.get("is_kinematic")),
            },
            "collider": {
                "type": _unq(result.get("collider_type")),
                "is_trigger": _set_as_bool(result.get("is_trigger")),
                "center": [
                    _set_as_number(result.get("center_x")),
                    _set_as_number(result.get("center_y")),
                    _set_as_number(result.get("center_z")),
                ],
                "size": [
                    _set_as_number(result.get("size_x")),
                    _set_as_number(result.get("size_y")),
                    _set_as_number(result.get("size_z")),
                ],
                "radius": _set_as_number(result.get("radius")),
                "height": _set_as_number(result.get("height")),
            },
            "layer": layer_now,
            "layer_name": layer_name_now,
            "tag": tag_now,
            "is_static": _set_as_bool(result.get("is_static")),
            "rigidbody_added": bool(_set_as_bool(result.get("rigidbody_added")) or False),
            "collider_added": bool(_set_as_bool(result.get("collider_added")) or False),
            "physics_verified": True,
            "scene_verified": True,
            "unity_status": status,
            "unity_result": result,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


def build_physics_set_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 31st (write) Unity tool: ``unity3d.coder.physics_set``."""
    if root is not None:
        set_injected_root(root)
    return PhysicsSetTool(service, root=root)


#: 3 tool setting tambahan (29..31) — daftar TERPISAH supaya ``EXTRA_TOOL_CLASSES``
#: (tool ke-8..ke-28) tidak berubah sama sekali.
SETTING_TOOL_CLASSES: List[type] = [
    ImportSetTool,
    AnimatorSetTool,
    PhysicsSetTool,
]


def build_setting_tools(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> List[BaseTool]:
    """Instantiate the 29..31 setting tools (separate loop, tool 1..28 utuh)."""
    if root is not None:
        set_injected_root(root)
    return [cls(service, root=root) for cls in SETTING_TOOL_CLASSES]


#: Extra tool classes registered on top of :data:`TOOL_CLASSES` (kept separate so
#: the 7 existing tools / ``build_unity_tools`` contract stay untouched).
EXTRA_TOOL_CLASSES: List[type] = [
    SceneAttachTool,
    SceneDetachTool,
    SceneCreateTool,
    SceneMoveTool,
    SceneDeleteTool,
    SceneSetParentTool,
    SceneSetTagTool,
    SceneAddComponentTool,
    PrefabSetFieldTool,
    AssetImportTool,
    PrefabCreateFromFbxTool,
    PrefabInstantiateTool,
    MaterialAssignTool,
    AudioSetClipTool,
    AnimatorAssignTool,
    NavMeshBakeTool,
    ParticleSetTool,
    TerrainCreateTool,
    TerrainSetHeightTool,
    TerrainPaintTool,
    TerrainPlaceTreeTool,
]


def build_scene_move_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 11th (write) Unity tool: ``unity3d.coder.scene_move``."""
    if root is not None:
        set_injected_root(root)
    return SceneMoveTool(service, root=root)


def build_scene_delete_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 12th (write) Unity tool: ``unity3d.coder.scene_delete``."""
    if root is not None:
        set_injected_root(root)
    return SceneDeleteTool(service, root=root)


def build_scene_detach_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 9th (write) Unity tool: ``unity3d.coder.scene_detach``."""
    if root is not None:
        set_injected_root(root)
    return SceneDetachTool(service, root=root)


def build_scene_attach_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 8th (write) Unity tool: ``unity3d.coder.scene_attach``."""
    if root is not None:
        set_injected_root(root)
    return SceneAttachTool(service, root=root)


def build_scene_create_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 10th (write) Unity tool: ``unity3d.coder.scene_create``."""
    if root is not None:
        set_injected_root(root)
    return SceneCreateTool(service, root=root)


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


def build_unity_tools(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> List[BaseTool]:
    """Instantiate every Unity tool bound to ``service``.

    Args:
        service: the Unity3dCoderService instance.
        root: workspace root the path guards must stay inside of (di-inject dari
            registry / extension). ``None`` -> fallback ke default root AETHER
            (perilaku lama, backward compatible).
    """
    if root is not None:
        set_injected_root(root)
    return [cls(service, root=root) for cls in TOOL_CLASSES]


__all__ = [
    "build_unity_tools",
    "build_scene_attach_tool",
    "build_scene_detach_tool",
    "build_scene_create_tool",
    "build_scene_move_tool",
    "build_scene_delete_tool",
    "build_scene_set_parent_tool",
    "build_scene_set_tag_tool",
    "build_scene_add_component_tool",
    "build_prefab_set_field_tool",
    "build_asset_import_tool",
    "build_prefab_create_from_fbx_tool",
    "build_prefab_instantiate_tool",
    "build_material_assign_tool",
    "build_audio_set_clip_tool",
    "build_animator_assign_tool",
    "build_navmesh_bake_tool",
    "build_particle_set_tool",
    "build_terrain_create_tool",
    "build_terrain_set_height_tool",
    "build_terrain_paint_tool",
    "build_terrain_place_tree_tool",
    "build_import_set_tool",
    "build_animator_set_tool",
    "build_physics_set_tool",
    "build_setting_tools",
    "ADDABLE_COMPONENTS",
    "AssetImportTool",
    "PrefabCreateFromFbxTool",
    "PrefabInstantiateTool",
    "MaterialAssignTool",
    "AudioSetClipTool",
    "AnimatorAssignTool",
    "NavMeshBakeTool",
    "ParticleSetTool",
    "TerrainCreateTool",
    "TerrainSetHeightTool",
    "TerrainPaintTool",
    "TerrainPlaceTreeTool",
    "ImportSetTool",
    "AnimatorSetTool",
    "PhysicsSetTool",
    "SETTING_TOOL_CLASSES",
    "IMPORT_PROFILES",
    "IMPORT_MODEL_SUFFIXES",
    "IMPORT_TEXTURE_SUFFIXES",
    "IMPORT_AUDIO_SUFFIXES",
    "ANIMATOR_PARAM_TYPES",
    "ANIMATOR_CONDITION_MODES",
    "ANIMATOR_INTERRUPTION_SOURCES",
    "PHYSICS_COLLIDER_TYPES",
    "SET_VALUE_TOLERANCE",
    "DEFAULT_SCENE_REL",
    "MODEL_SUFFIXES",
    "PARTICLE_SHAPES",
    "TERRAIN_HEIGHT_MODES",
    "TERRAIN_TEXTURE_SUFFIXES",
    "RENDERER_COMPONENTS",
    "NAVMESH_GROUND_NAME",
    "SceneSetParentTool",
    "SceneSetTagTool",
    "SceneAddComponentTool",
    "PrefabSetFieldTool",
    "set_injected_root",
    "TOOL_CLASSES",
    "EXTRA_TOOL_CLASSES",
    "SceneAttachTool",
    "SceneDetachTool",
    "SceneCreateTool",
    "SceneMoveTool",
    "SceneDeleteTool",
    "NAMESPACE",
    "ProjectScanTool",
    "SceneParseTool",
    "ScriptScanTool",
    "MetaCheckTool",
    "SafeEditTool",
    "CompileCheckTool",
    "EditorDumpTool",
]
