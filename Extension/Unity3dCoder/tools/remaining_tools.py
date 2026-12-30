"""Unity3dCoder tool layer - kelompok REMAINING (tahap 8 pemecahan unity_tools.py).

Isi modul ini dipindahkan APA ADANYA dari unity_tools.py:
* Scan/utility: ProjectScanTool, ScriptScanTool, MetaCheckTool, SafeEditTool,
  CompileCheckTool, EditorDumpTool
* Audio: AudioSetClipTool + _build_audio_set_clip_script + build_audio_set_clip_tool
  (+ konstanta _AUDIO_SET_CLIP_* dan template script-nya)
* NavMesh: NavMeshBakeTool + _build_navmesh_bake_script + build_navmesh_bake_tool
  (+ _NAVMESH_* + NAVMESH_GROUND_NAME)
* Particle: ParticleSetTool + _build_particle_set_script + build_particle_set_tool
  (+ _PARTICLE_SET_* + PARTICLE_SHAPES + _hex_color + _color_literal)
* Terrain: TerrainCreateTool / TerrainSetHeightTool / TerrainPaintTool /
  TerrainPlaceTreeTool + _UnityTerrainTool + 4 script builder + 4 factory
  (+ _TERRAIN_* / TERRAIN_* dan 4 template script)

Modul ini TIDAK meng-import unity_tools.py (mencegah import circular).
Helper bersama dipakai ulang (tidak diduplikasi):
* dari scene_tools.py: set_injected_root, _verbatim, _cs_literal, _cs_float,
  _asset_guid, _META_GUID_RE, _FIELD_NAME_RE, _FORBIDDEN_DIR_PARTS, NAMESPACE,
  _require_path_argument, _resolve_in_workspace, _UnityTool
* dari prefab_tools.py: _UnityCliAssetTool

DITINGGAL di unity_tools.py (belum dipindah, sengaja):
* _UnityTool, _UnityCliWriteTool (base class, dipakai banyak tool lain)
* _FORBIDDEN_SUFFIXES, _FORBIDDEN_REL_PATHS (masih dipakai _UnityCliWriteTool di
  unity_tools.py; karena modul ini DILARANG import unity_tools.py, dua konstanta
  kecil itu DISALIN dengan nilai identik di bawah)
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from agent_ai.permission.models import ActionClass, PolicyMode
from agent_ai.tools.base import BaseTool, ToolValidationError


def _load_sibling(name):
    import importlib.util as _ilu
    import sys as _sys

    mod = _sys.modules.get(name)
    if mod is None:
        _spec = _ilu.spec_from_file_location(
            name, str(Path(__file__).resolve().parent / (name + ".py"))
        )
        if _spec is None or _spec.loader is None:  # pragma: no cover
            raise ImportError("Cannot load " + name + ".py")
        mod = _ilu.module_from_spec(_spec)
        _sys.modules[name] = mod
        _spec.loader.exec_module(mod)
    return mod


_SCENE_SHARED_NAMES = (
    "set_injected_root",
    "_verbatim",
    "_cs_literal",
    "_cs_float",
    "_asset_guid",
    "_META_GUID_RE",
    "_FIELD_NAME_RE",
    "_FORBIDDEN_DIR_PARTS",
    "NAMESPACE",
    "_require_path_argument",
    "_resolve_in_workspace",
    "_UnityTool",
)

try:  # jalur normal: direktori tools/ ada di sys.path
    from scene_tools import (  # noqa: E402,F401
        set_injected_root,
        _verbatim,
        _cs_literal,
        _cs_float,
        _asset_guid,
        _META_GUID_RE,
        _FIELD_NAME_RE,
        _FORBIDDEN_DIR_PARTS,
        NAMESPACE,
        _require_path_argument,
        _resolve_in_workspace,
        _UnityTool,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    _st_mod = _load_sibling("scene_tools")
    globals().update({_n: getattr(_st_mod, _n) for _n in _SCENE_SHARED_NAMES})

try:  # helper asset dipakai ulang dari prefab_tools.py (tidak diduplikasi)
    from prefab_tools import _UnityCliAssetTool  # noqa: E402,F401
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    _UnityCliAssetTool = getattr(_load_sibling("prefab_tools"), "_UnityCliAssetTool")


# --- disalin dari unity_tools.py baris 67 (definisi tetap di unity_tools.py
#     karena masih dipakai _UnityCliWriteTool di sana) ---
_FORBIDDEN_SUFFIXES = (".csproj", ".sln")
# --- disalin dari unity_tools.py baris 69 (alasan sama seperti di atas) ---
_FORBIDDEN_REL_PATHS = frozenset({"projectsettings/projectversion.txt"})


# ===========================================================================
# --- particle helper (dari unity_tools.py baris 2428-2455) ---
# ===========================================================================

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


# ===========================================================================
# --- kelompok Scan/utility (dari unity_tools.py baris 177-460) ---
# ===========================================================================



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


# ===========================================================================
# --- kelompok Audio (dari unity_tools.py baris 3233-3604 + 4356-4362) ---
# ===========================================================================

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

            // FIX: audio_set_clip — AudioSource tidak terdengar tanpa AudioListener.
            bool listenerAdded = false;
            if (UnityEngine.Object.FindObjectOfType(typeof(AudioListener)) == null)
            {
                GameObject host = GameObject.Find("Main Camera");
                if (host == null)
                {
                    Camera anyCamera = UnityEngine.Object.FindObjectOfType(typeof(Camera)) as Camera;
                    if (anyCamera != null) { host = anyCamera.gameObject; }
                }
                if (host == null)
                {
                    host = new GameObject("Main Camera");
                    host.AddComponent<Camera>();
                }
                if (host.GetComponent<AudioListener>() == null)
                {
                    host.AddComponent<AudioListener>();
                    listenerAdded = true;
                }
            }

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
                BoolField("listener_added", listenerAdded),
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
        "AddComponent<AudioSource>() -> clip / loop / volume -> AudioListener ensured on the "
        "Main Camera when the scene has none -> EditorSceneManager.SaveScene), "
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
            "listener_added": bool(result.get("listener_added")),
            "clip_set": True,
            "unity_status": status,
            "unity_result": result,
            "scene_verified": True,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


def build_audio_set_clip_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 21st (write) Unity tool: ``unity3d.coder.audio_set_clip``."""
    if root is not None:
        set_injected_root(root)
    return AudioSetClipTool(service, root=root)


# ===========================================================================
# --- kelompok NavMesh (dari unity_tools.py baris 3617-3907 + 4367-4373) ---
# ===========================================================================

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


def build_navmesh_bake_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 23rd (write) Unity tool: ``unity3d.coder.navmesh_bake``."""
    if root is not None:
        set_injected_root(root)
    return NavMeshBakeTool(service, root=root)


# ===========================================================================
# --- kelompok Particle (dari unity_tools.py baris 3913-4337 + 4376-4382) ---
# ===========================================================================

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


def build_particle_set_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 24th (write) Unity tool: ``unity3d.coder.particle_set``."""
    if root is not None:
        set_injected_root(root)
    return ParticleSetTool(service, root=root)


# ===========================================================================
# --- kelompok Terrain (dari unity_tools.py baris 4389-6572) ---
# ===========================================================================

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


__all__ = [
    'ProjectScanTool',
    'ScriptScanTool',
    'MetaCheckTool',
    'SafeEditTool',
    'CompileCheckTool',
    'EditorDumpTool',
    '_build_audio_set_clip_script',
    'AudioSetClipTool',
    'build_audio_set_clip_tool',
    '_build_navmesh_bake_script',
    'NavMeshBakeTool',
    'build_navmesh_bake_tool',
    '_build_particle_set_script',
    'ParticleSetTool',
    'build_particle_set_tool',
    '_build_terrain_create_script',
    '_build_terrain_set_height_script',
    '_build_terrain_paint_script',
    '_build_terrain_place_tree_script',
    'TerrainCreateTool',
    'TerrainSetHeightTool',
    'TerrainPaintTool',
    'TerrainPlaceTreeTool',
    'build_terrain_create_tool',
    'build_terrain_set_height_tool',
    'build_terrain_paint_tool',
    'build_terrain_place_tree_tool',
]
