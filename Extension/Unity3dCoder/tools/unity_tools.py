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
    "ADDABLE_COMPONENTS",
    "AssetImportTool",
    "PrefabCreateFromFbxTool",
    "PrefabInstantiateTool",
    "MaterialAssignTool",
    "AudioSetClipTool",
    "AnimatorAssignTool",
    "NavMeshBakeTool",
    "ParticleSetTool",
    "DEFAULT_SCENE_REL",
    "MODEL_SUFFIXES",
    "PARTICLE_SHAPES",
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
