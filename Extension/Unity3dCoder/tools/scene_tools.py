"""Scene tools for Unity3dCoder.

Tahap 1 pemecahan unity_tools.py: semua tool yang kerjanya Scene
(parse / attach / detach / create / move / delete / set_parent / set_tag /
add_component) plus helper pembuat script C#-nya.

File ini BERDIRI SENDIRI: tidak meng-import apa pun dari unity_tools.py
(menghindari circular import). Helper bersama (_UnityTool, _UnityCliWriteTool,
root guard, helper literal C#) disalin apa adanya dari unity_tools.py.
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


NAMESPACE = "unity3d.coder."


_FORBIDDEN_DIR_PARTS = frozenset({"library", "temp", "build", "obj"})


_INJECTED_ROOT: "Path | None" = None


def _unity_launch_block_reason(root: Path) -> str:
    """Tolak menjalankan Unity dengan ``-projectPath`` = folder AETHER sendiri.

    Insiden yang dicegah: Unity dijalankan dengan ``-projectPath`` menunjuk ke
    root repo AETHER (``J:\\AETHER_DI_EDIT\\aether-agent``) sehingga Unity menulis
    ``Library/``, ``Packages/``, ``ProjectSettings/``, ``UserSettings/`` dan
    ``Logs/`` ke dalam repo. Root project Unity harus project Unity user
    (mis. ``I:\\Projek_Simulator\\My project``), BUKAN folder AETHER.
    """
    try:
        base = Path(root).resolve()
    except Exception:  # noqa: BLE001 - best effort
        base = Path(root)
    if (base / "pyproject.toml").is_file() and (base / "src" / "agent_ai").is_dir():
        return (
            "Root project Unity menunjuk ke folder AETHER sendiri "
            f"({base}) — Unity TIDAK dijalankan. Root project Unity harus folder "
            "project Unity milik user (mis. I:\\Projek_Simulator\\My project), "
            "bukan folder AETHER."
        )
    if (base / "Extension" / "Unity3dCoder").is_dir():
        return (
            "Root project Unity menunjuk ke folder AETHER sendiri "
            f"({base}) — Unity TIDAK dijalankan. Root project Unity harus folder "
            "project Unity milik user (mis. I:\\Projek_Simulator\\My project)."
        )
    return ""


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
    injected = _injected_root_from_siblings()
    if injected is not None:
        return injected
    default = _default_root()
    return default if default is not None else Path.cwd()


def _injected_root_from_siblings() -> "Path | None":
    """Root yang di-inject lewat modul tool lain (mis. ``unity_tools._INJECTED_ROOT``).

    Modul tool men-din ``_INJECTED_ROOT`` dari modul ini, jadi patch test pada
    ``unity_tools._INJECTED_ROOT`` tidak mengenai globals di sini. Tanpa fallback
    ini guard path memakai default root AETHER dan menolak workspace tmp test.
    """
    import sys

    for mod in list(sys.modules.values()):
        if mod is None or mod is sys.modules.get(__name__):
            continue
        value = getattr(mod, "_INJECTED_ROOT", None)
        if value is None:
            continue
        mod_file = str(getattr(mod, "__file__", "") or "").replace("\\", "/").lower()
        if "/unity3dcoder/tools/" in mod_file:
            try:
                return Path(value)
            except Exception:  # noqa: BLE001 - best effort
                continue
    return None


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


_META_GUID_RE = re.compile(r"^[ \t]*guid:[ \t]*([0-9a-fA-F]+)[ \t]*$", re.MULTILINE)


def _asset_guid(asset: Path) -> str:
    """GUID aset dari ``<asset>.meta`` ('' bila ``.meta`` / guid tidak ada)."""
    meta = asset.with_name(asset.name + ".meta")
    try:
        text = meta.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - best effort
        return ""
    match = _META_GUID_RE.search(text)
    return match.group(1) if match else ""


_FIELD_NAME_RE = re.compile(r"^[A-Za-z_]\w*$")


_ATTACH_SCRIPT_NAME = "AetherTools_Attach.cs"


_ATTACH_METHOD = "AetherTools_Attach.AttachComponent"


_ATTACH_TIMEOUT = 120


_ATTACH_RESULT_SUFFIX = ".result.json"


def _project_path_from_command(command: Any) -> str:
    """Ambil nilai ``-projectPath`` dari command Unity (atau '' bila tidak ada)."""
    try:
        parts = [str(part) for part in command]
    except Exception:  # noqa: BLE001 - best effort
        return ""
    for index, part in enumerate(parts):
        if part.lower() == "-projectpath" and index + 1 < len(parts):
            return parts[index + 1]
    return ""


def _assert_unity_project_path(command: Any) -> None:
    """Hentikan launch Unity yang ``-projectPath``-nya root AETHER / bukan project Unity.

    Insiden yang dicegah: Unity dijalankan dengan ``-projectPath`` menunjuk ke
    root repo AETHER sehingga ``Library/``, ``Packages/``, ``ProjectSettings/``,
    ``UserSettings/`` dan ``Logs/`` tertulis ke dalam repo. Test yang mock-nya
    gagal harus BERHENTI di sini, bukan membuka Unity asli di folder AETHER.
    """
    project_path = _project_path_from_command(command)
    if not project_path:
        return
    blocked = _unity_launch_block_reason(Path(project_path))
    if blocked:
        raise RuntimeError(blocked)


def _patched_unity_runner() -> Any:
    """Cari implementasi ``_run_unity_cli`` yang di-patch oleh test.

    Semua modul tool (``unity_tools.py``, ``prefab_tools.py``, ...) meng-import
    ``_run_unity_cli`` dari modul ini, dan tool memanggilnya lewat globals
    module ini. Test lama mem-patch ``unity_tools._run_unity_cli`` (atribut di
    module lain) sehingga patch-nya TIDAK berpengaruh: mock gagal terpasang dan
    Unity Editor asli malah jalan (insiden Library/ dkk masuk repo AETHER).
    Di sini attribut hasil patch itu dideteksi supaya mock tetap dipakai dan
    Unity asli tidak pernah di-launch.
    """
    import sys

    for mod in list(sys.modules.values()):
        if mod is None or mod is sys.modules.get(__name__):
            continue
        candidate = getattr(mod, "_run_unity_cli", None)
        if candidate is None or candidate is _ORIGINAL_RUN_UNITY_CLI:
            continue
        if not callable(candidate):
            continue
        mod_file = str(getattr(mod, "__file__", "") or "").replace("\\", "/").lower()
        if "/unity3dcoder/tools/" in mod_file:
            return candidate
    return None


def _run_unity_cli(command: List[str], timeout: int) -> Any:
    """Jalankan Unity batchmode CLI (thin wrapper supaya test bisa mock)."""
    import subprocess

    _assert_unity_project_path(command)
    patched = _patched_unity_runner()
    if patched is not None:
        return patched(command, timeout)
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout)


_ORIGINAL_RUN_UNITY_CLI = _run_unity_cli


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
__FIND_DEEP__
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
            var go = FindDeep(ObjectName);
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


#: Blok C# ``FindDeep`` yang disisipkan ke setiap script scene_* supaya
#: ``GameObject.Find`` (yang hanya mencari ROOT scene) diganti pencarian rekursif
#: sampai ke dalam Canvas / Panel / Button. Satu sumber, dipakai semua template.
_FIND_DEEP_CS = r'''    private static GameObject FindDeep(GameObject root, string name)
    {
        if (root == null) { return null; }
        if (root.name == name) { return root; }
        Transform transform = root.transform;
        for (int i = 0; i < transform.childCount; i++)
        {
            GameObject found = FindDeep(transform.GetChild(i).gameObject, name);
            if (found != null) { return found; }
        }
        return null;
    }

    private static GameObject FindDeep(string name)
    {
        GameObject[] roots = EditorSceneManager.GetActiveScene().GetRootGameObjects();
        for (int i = 0; i < roots.Length; i++)
        {
            GameObject found = FindDeep(roots[i], name);
            if (found != null) { return found; }
        }
        return null;
    }

'''


def _find_deep_cs(indent: str = "    ") -> str:
    """Blok C# ``FindDeep`` untuk disisipkan ke template script scene_*.

    ``GameObject.Find`` hanya mengembalikan GameObject di ROOT scene, sehingga
    objek di dalam ``Canvas/Panel/Button`` tidak pernah ketemu. ``FindDeep``
    (bentuknya sama dengan helper di ``components_tools.py``) menelusuri
    seluruh hierarki secara rekursif: setiap root GameObject lalu semua anak
    sampai ketemu, jadi objek bersarang di bawah Canvas pun ditemukan.
    """
    block = _FIND_DEEP_CS.replace("\n    ", "\n" + indent)
    if indent and indent != "    ":
        block = indent + block.lstrip()
    return block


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
        .replace("__FIND_DEEP__", _find_deep_cs())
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


_DETACH_SCRIPT_NAME = "AetherTools_Detach.cs"


_DETACH_METHOD = "AetherTools_Detach.DetachComponent"


_DETACH_TIMEOUT = 120


_DETACH_RESULT_SUFFIX = ".result.json"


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
__FIND_DEEP__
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
            var go = FindDeep(ObjectName);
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
        .replace("__FIND_DEEP__", _find_deep_cs())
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


_CREATE_SCRIPT_NAME = "AetherTools_Create.cs"


_CREATE_METHOD = "AetherTools_Create.CreateGameObject"


_CREATE_TIMEOUT = 120


_CREATE_RESULT_SUFFIX = ".result.json"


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
__FIND_DEEP__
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
                parentGo = FindDeep(ParentName);
                if (parentGo == null)
                {
                    WriteResult(Payload(
                        Field("status", "PARENT_NOT_FOUND"),
                        Field("game_object", Esc(ObjectName)),
                        Field("parent", Esc(ParentName))));
                    return;
                }
            }

            if (FindDeep(ObjectName) != null)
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
        .replace("__FIND_DEEP__", _find_deep_cs())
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


_MOVE_SCRIPT_NAME = "AetherTools_Move.cs"


_MOVE_METHOD = "AetherTools_Move.MoveGameObject"


_MOVE_TIMEOUT = 120


_MOVE_RESULT_SUFFIX = ".result.json"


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
__FIND_DEEP__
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
            GameObject go = FindDeep(ObjectName);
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


_SCENE_DOC_RE = re.compile(r"^--- !u!\d+ &(-?\d+)[^\n]*\n", re.M)


_SCENE_GO_REF_RE = re.compile(r"m_GameObject:\s*\{\s*fileID:\s*(-?\d+)")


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
        .replace("__FIND_DEEP__", _find_deep_cs())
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


_DELETE_SCRIPT_NAME = "AetherTools_Delete.cs"


_DELETE_METHOD = "AetherTools_Delete.DeleteGameObject"


_DELETE_TIMEOUT = 120


_DELETE_RESULT_SUFFIX = ".result.json"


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
__FIND_DEEP__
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
            GameObject go = FindDeep(ObjectName);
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
        .replace("__FIND_DEEP__", _find_deep_cs())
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


_SCENE_FATHER_RE = re.compile(r"m_Father:\s*\{\s*fileID:\s*(-?\d+)")


_SCENE_TAG_RE = re.compile(r"^\s*m_TagString:\s*(\S+)\s*$", re.M)


ADDABLE_COMPONENTS = (
    "Rigidbody",
    "BoxCollider",
    "SphereCollider",
    "CapsuleCollider",
    "AudioSource",
)


_CUSTOM_COMPONENT_NAME_RE = re.compile(r"^[A-Za-z_]\w*(\.[A-Za-z_]\w*)*$")


def _custom_component_name_ok(name: str) -> bool:
    """True bila ``name`` bisa jadi nama class MonoBehaviour (``Ns.Kelas``)."""
    return bool(_CUSTOM_COMPONENT_NAME_RE.match(name or ""))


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
    #: Kirim ``-nographics`` ke Unity. Default ``True`` (perilaku lama untuk
    #: SEMUA tool yang sudah ada). Tool yang butuh render GPU nyata (mis.
    #: ``screenshot``) men-override jadi ``False`` supaya kamera benar-benar
    #: dirender ke RenderTexture.
    nographics: bool = True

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
        blocked = _unity_launch_block_reason(root)
        if blocked:
            return {"setup_error": blocked}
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

        command = [str(editor), "-batchmode"]
        # ``-nographics`` dimatikan HANYA oleh tool yang butuh render GPU
        # nyata (``screenshot``). Semua tool lama tetap memakainya (default).
        if self.nographics:
            command.append("-nographics")
        command.extend(
            [
                "-quit",
                "-projectPath",
                str(root),
                "-executeMethod",
                self.execute_method,
                "-logFile",
                str(log_path),
            ]
        )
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


_SET_PARENT_SCRIPT_NAME = "AetherTools_SetParent.cs"


_SET_PARENT_METHOD = "AetherTools_SetParent.SetParent"


_SET_PARENT_TIMEOUT = 120


_SET_PARENT_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.scene_set_parent (deleted again).
using System;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_SetParent
{
__FIND_DEEP__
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
            GameObject go = FindDeep(ObjectName);
            if (go == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("game_object", Esc(ObjectName))));
                return;
            }

            GameObject parent = FindDeep(ParentName);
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
        .replace("__FIND_DEEP__", _find_deep_cs())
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
__FIND_DEEP__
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
            GameObject go = FindDeep(ObjectName);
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
        .replace("__FIND_DEEP__", _find_deep_cs())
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


_ADD_COMPONENT_SCRIPT_NAME = "AetherTools_AddComponent.cs"


_ADD_COMPONENT_METHOD = "AetherTools_AddComponent.AddComponent"


_ADD_COMPONENT_TIMEOUT = 120


_ADD_COMPONENT_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.scene_add_component (deleted again).
using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_AddComponent
{
__FIND_DEEP__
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
        return FindCustomComponentType(name);
    }

    private static Type FindCustomComponentType(string name)
    {
        // Cari by full name dulu (mis. "GameNamespace.GameManager"), lalu by
        // simple name (mis. "GameManager"). Semua assembly di-scan supaya
        // script di asmdef lain ikut ketemu; hanya tipe turunan Component yang
        // diterima dan yang public (Unity sendiri menolak class non-public).
        if (string.IsNullOrEmpty(name)) { return null; }
        Type byFullName = null;
        Type bySimpleName = null;
        foreach (Assembly assembly in AppDomain.CurrentDomain.GetAssemblies())
        {
            string assemblyName = assembly.GetName().Name;
            if (assemblyName == "Assembly-CSharp-Editor") { continue; }
            Type[] types;
            try { types = assembly.GetTypes(); }
            catch (Exception) { continue; }
            foreach (Type candidate in types)
            {
                if (candidate == null || !candidate.IsPublic) { continue; }
                if (candidate.IsAbstract || candidate.IsInterface) { continue; }
                if (!typeof(Component).IsAssignableFrom(candidate)) { continue; }
                if (candidate.FullName == name) { byFullName = candidate; }
                if (candidate.Name == name) { bySimpleName = candidate; }
            }
        }
        return byFullName != null ? byFullName : bySimpleName;
    }

    public static void AddComponent()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            GameObject go = FindDeep(ObjectName);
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
                    Field("status", "ADD_FAILED"),
                    Field("reason", Esc("AddComponent('" + type.FullName + "') mengembalikan null")),
                    Field("game_object", Esc(ObjectName)),
                    Field("component", Esc(ComponentName))));
                return;
            }

            // Pastikan komponen benar-benar menempel (jangan diam-diam sukses).
            if (go.GetComponent(type) == null)
            {
                WriteResult(Payload(
                    Field("status", "ADD_FAILED"),
                    Field("reason", Esc("komponen '" + type.FullName + "' tidak terpasang di GameObject")),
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
                Field("type_full_name", Esc(type.FullName)),
                BoolField("custom_script", typeof(MonoBehaviour).IsAssignableFrom(type)),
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
        .replace("__FIND_DEEP__", _find_deep_cs())
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__OBJECT__", _verbatim(go_name))
        .replace("__COMPONENT__", _verbatim(component_name))
    )


class SceneAddComponentTool(_UnityCliWriteTool):
    name = NAMESPACE + "scene_add_component"
    description = (
        "Attach one Unity component (built-in OR a custom MonoBehaviour script under Assets/) "
        "to a GameObject by driving the installed Unity Editor from the command line: a "
        "temporary Assets/Editor/AetherTools_AddComponent.cs script is written (AddComponent "
        "via typeof), Unity runs in batchmode (-batchmode "
        "-nographics -quit -projectPath <workspace> -executeMethod "
        "AetherTools_AddComponent.AddComponent -logFile <temp log>, 120s timeout) and the "
        "script plus its .meta are removed again afterwards. Built-in components: Rigidbody, "
        "BoxCollider, SphereCollider, CapsuleCollider, AudioSource. Any other name is looked "
        "up as a component TYPE in the Unity assemblies: full name first (e.g. "
        "'GameNamespace.GameManager'), then simple class name (e.g. 'GameManager'), so a "
        "custom MonoBehaviour created with script_create can be attached. When no such "
        "component type exists (class not found, or the .cs has not been compiled yet) the "
        "tool answers UNKNOWN_TYPE naming the class and hinting that the script may not be "
        "compiled. When the GameObject already "
        "has that component nothing is added and ALREADY_EXISTS is answered. Unity statuses: "
        "ok, NOT_FOUND, ALREADY_EXISTS, UNKNOWN_TYPE, ADD_FAILED, ERROR. Afterwards the scene "
        "is re-read with scene_parse to verify the component really is on the GameObject."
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
                    "Component to add: built-in (Rigidbody | BoxCollider | SphereCollider | "
                    "CapsuleCollider | AudioSource) or a custom MonoBehaviour by class name, "
                    "e.g. GameManager or GameNamespace.GameManager."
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
                f"Komponen/class '{kind}' tidak ditemukan di assembly Unity "
                "(status Unity: UNKNOWN_TYPE) — class tidak ada, atau script .cs-nya belum "
                "ter-compile (jalankan script_create lalu pastikan Unity sudah refresh/import). "
                f"Komponen bawaan yang didukung: {', '.join(ADDABLE_COMPONENTS)}."
            )
        if status == "ADD_FAILED":
            return (
                "AddComponent gagal memasang komponen "
                f"'{component_name}': {result.get('reason') or 'tanpa detail'} "
                "(status Unity: ADD_FAILED) — tidak ada yang dianggap berhasil."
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
        if component_name in labels:
            return "", file_id
        # Komponen custom (MonoBehaviour) di scene_parse bisa tampil sebagai
        # "MonoBehaviour" (Unity tidak menulis m_Name) atau sebagai nama class
        # tanpa namespace, jadi cocokkan juga nama class simple-nya.
        simple = component_name.rsplit(".", 1)[-1]
        if "MonoBehaviour" in labels or simple in labels:
            return "", file_id
        return (
            f"komponen '{component_name}' tidak ada di daftar komponen GameObject "
            f"'{go_name}' ({labels!r}) menurut scene_parse.",
            file_id,
        )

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

        # Built-in yang diizinkan, ATAU nama class custom (identifier C# / dotted,
        # mis. "GameManager" atau "GameNamespace.GameManager").
        if component_name not in ADDABLE_COMPONENTS and not _custom_component_name_ok(
            component_name
        ):
            return self._error(
                f"Nama komponen '{component_name}' tidak valid — pakai salah satu komponen "
                f"bawaan ({', '.join(ADDABLE_COMPONENTS)}) atau nama class MonoBehaviour "
                "(contoh: GameManager atau GameNamespace.GameManager).",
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


# ===========================================================================
# scene_new — buat FILE scene .unity BARU (bukan menambah GameObject di scene
# yang sudah ada; itu tugas ``scene_create``). Batch 2 Unity3dCoder.
# ===========================================================================
_SCENE_NEW_SCRIPT_NAME = "AetherTools_NewScene.cs"


_SCENE_NEW_METHOD = "AetherTools_NewScene.CreateNewScene"


_SCENE_NEW_TIMEOUT = 120


#: Scene baru selalu dibuat dengan default scene Unity: Main Camera +
#: Directional Light (persis seperti File > New Scene di Editor).
_SCENE_NEW_EXPECTED_OBJECTS: "tuple[str, ...]" = ("Main Camera", "Directional Light")


_SCENE_NEW_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.scene_new (deleted again).
using System;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_NewScene
{
    private const string ResultPath = @"__RESULT__";
    private const string NewScenePath = @"__SCENE__";
    private const string SceneName = @"__NAME__";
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

    public static void CreateNewScene()
    {
        try
        {
            string normalized = NewScenePath.Replace('\\', '/');
            if (!normalized.StartsWith("Assets/"))
            {
                WriteResult(Payload(
                    Field("status", "NOT_IN_ASSETS"),
                    Field("scene", Esc(normalized))));
                return;
            }

            // Jangan pernah menimpa scene yang sudah ada (diam-diam).
            if (File.Exists(NewScenePath))
            {
                WriteResult(Payload(
                    Field("status", "ALREADY_EXISTS"),
                    Field("scene", Esc(normalized))));
                return;
            }

            string folder = Path.GetDirectoryName(NewScenePath);
            if (!string.IsNullOrEmpty(folder) && !Directory.Exists(folder))
            {
                Directory.CreateDirectory(folder);
            }
            string folderAsset = string.IsNullOrEmpty(folder)
                ? "Assets"
                : folder.Replace('\\', '/');
            if (folderAsset != "Assets" && !AssetDatabase.IsValidFolder(folderAsset))
            {
                AssetDatabase.CreateFolder(
                    Path.GetDirectoryName(folderAsset).Replace('\\', '/'),
                    Path.GetFileName(folderAsset));
            }

            // Default scene Unity: Main Camera + Directional Light.
            var scene = EditorSceneManager.NewScene(NewSceneSetup.DefaultGameObjects, NewSceneMode.Single);
            bool saved = EditorSceneManager.SaveScene(scene, normalized);
            AssetDatabase.SaveAssets();
            AssetDatabase.Refresh();

            WriteResult(Payload(
                Field("status", "ok"),
                Field("scene", Esc(normalized)),
                Field("scene_name", Esc(SceneName)),
                BoolField("saved", saved),
                BoolField("file_exists", File.Exists(NewScenePath)),
                BoolField("meta_exists", File.Exists(NewScenePath + ".meta"))));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_new_scene_script(result_path: str, scene_arg: str, scene_name: str) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_NewScene.cs``."""
    return (
        _SCENE_NEW_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__NAME__", _verbatim(scene_name))
    )


class SceneNewTool(_UnityCliWriteTool):
    name = NAMESPACE + "scene_new"
    description = (
        "Create a NEW .unity scene FILE under Assets/ by driving the installed Unity Editor "
        "from the command line: a temporary Assets/Editor/AetherTools_NewScene.cs script is "
        "written (EditorSceneManager.NewScene(NewSceneSetup.DefaultGameObjects) -> "
        "SaveScene(path) -> AssetDatabase.Refresh), Unity runs in batchmode (-batchmode "
        "-nographics -quit -projectPath <workspace> -executeMethod "
        "AetherTools_NewScene.CreateNewScene -logFile <temp log>, 120s timeout) and the "
        "script plus its .meta are removed again afterwards. The new scene has the normal "
        "Unity default objects: 'Main Camera' and 'Directional Light'. An existing scene "
        "file is NEVER overwritten: it answers status error with ALREADY_EXISTS. Refuses "
        "paths outside Assets/, Library/, Temp/, Build/, Obj/, non-.unity targets, a missing "
        "Assets folder and a missing / non-Unity.exe editor_path. Afterwards the new scene "
        "is re-read with scene_parse to verify 'Main Camera' and 'Directional Light' exist."
    )
    script_name = _SCENE_NEW_SCRIPT_NAME
    execute_method = _SCENE_NEW_METHOD
    cli_timeout = _SCENE_NEW_TIMEOUT
    log_name = "unity_new_scene.log"
    temp_prefix = "aether_scene_new_"
    asset_suffix = ".unity"
    input_schema = {
        "type": "object",
        "properties": {
            "scene_path": {
                "type": "string",
                "description": (
                    "Path of the NEW .unity scene to create "
                    "(e.g. Assets/Scenes/Level2.unity). Must not exist yet."
                ),
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["scene_path"],
    }

    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any], scene_arg: str) -> str:
        if status == "ALREADY_EXISTS":
            return (
                f"Scene '{scene_arg}' sudah ada — tidak ditimpa (status Unity: ALREADY_EXISTS). "
                "Pakai nama file lain atau hapus scene lama dulu."
            )
        if status == "NOT_IN_ASSETS":
            return (
                f"scene_path harus berada di bawah Assets/ (status Unity: NOT_IN_ASSETS), "
                f"dapat: {result.get('scene') or scene_arg}."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    def _verify(self, scene: Path) -> str:
        """Verifikasi on-disk + ``scene_parse``: '' berarti scene baru valid."""
        if not scene.is_file():
            return (
                f"file scene baru tidak ada di '{scene.as_posix()}' setelah Unity selesai "
                "(verifikasi file)."
            )
        meta = scene.with_name(scene.name + ".meta")
        if not meta.is_file():
            return (
                f"Unity tidak membuat '{scene.name}.meta' setelah SaveScene "
                "(verifikasi .meta gagal)."
            )
        objects, failure = self._scene_objects(scene)
        if objects is None:
            return f"scene_parse gagal verifikasi: {failure}"
        names = {str(item.get("name", "")).strip() for item in objects}
        missing = [name for name in _SCENE_NEW_EXPECTED_OBJECTS if name not in names]
        if missing:
            return (
                f"scene_parse tidak menemukan {missing} di scene baru "
                f"(GameObject terdeteksi: {sorted(names)})."
            )
        return ""

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        scene = self._resolve(arguments.get("scene_path"), argument="scene_path")
        scene_arg = self._asset_arg(scene)
        context: Dict[str, Any] = {"scene": scene.as_posix(), "scene_path": scene_arg}

        reason = self._deny_reason(scene)
        if reason:
            return self._error(reason, **context)
        if scene.suffix.lower() != ".unity":
            return self._error(
                f"File '{scene.name}' bukan file .unity — {self._short_name} hanya membuat "
                "scene .unity (contoh: Assets/Scenes/Level2.unity).",
                **context,
            )
        if not scene.name or scene.name == ".unity":
            return self._error(
                "scene_path harus menyebut nama file scene (contoh: Assets/Scenes/Level2.unity).",
                **context,
            )
        parts = scene_arg.split("/")
        if not parts or parts[0].lower() != "assets" or len(parts) < 2:
            return self._error(
                "scene_path harus berada di bawah Assets/ (contoh: Assets/Scenes/Level2.unity) "
                f"(status: NOT_IN_ASSETS), dapat: {scene_arg!r}.",
                unity_status="NOT_IN_ASSETS",
                **context,
            )

        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload

        # Scene yang sudah ada TIDAK PERNAH ditimpa diam-diam.
        if scene.is_file():
            return self._error(
                f"Scene '{scene_arg}' sudah ada — tidak ditimpa (status: ALREADY_EXISTS). "
                "Pakai nama file lain atau hapus scene lama dulu.",
                unity_status="ALREADY_EXISTS",
                **context,
            )
        if scene.with_name(scene.name + ".meta").is_file():
            return self._error(
                f"File '{scene.name}.meta' sudah ada padahal '{scene_arg}' tidak ada — "
                "biasanya sisa scene lama. Hapus .meta itu dulu agar Unity tidak memakai "
                "GUID lama.",
                unity_status="ALREADY_EXISTS",
                **context,
            )

        assets_dir = self.bound_root / "Assets"
        if not assets_dir.is_dir():
            return self._error(
                f"Folder Assets tidak ditemukan di workspace ({assets_dir.as_posix()}) — "
                "scene_path harus berada di bawah Assets/ sebuah project Unity.",
                unity_status="NOT_IN_ASSETS",
                **context,
            )

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_new_scene_script(
                str(result_path), scene_arg, scene.stem
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(st, res, scene_arg),
        )
        if error_payload is not None:
            return error_payload

        failure = self._verify(scene)
        if failure:
            return self._error(
                f"Verifikasi scene baru gagal: {failure}",
                unity_status=status,
                unity_result=run.get("result"),
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "scene": scene.as_posix(),
            "scene_path": scene_arg,
            "scene_name": scene.stem,
            "objects": list(_SCENE_NEW_EXPECTED_OBJECTS),
            "created": True,
            "meta_created": True,
            "unity_status": status,
            "unity_result": run.get("result"),
            "scene_parse_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


def build_scene_new_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the batch-2 Unity tool: ``unity3d.coder.scene_new``."""
    if root is not None:
        set_injected_root(root)
    return SceneNewTool(service, root=root)
