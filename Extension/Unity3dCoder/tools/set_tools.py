"""Unity3dCoder tool layer - tool Set (tahap 6 pemecahan unity_tools.py).

TAHAP 6 SELESAI (kelompok Set-tools + helper _set_* bersama):

* SET_VALUE_TOLERANCE / PHYSICS_COLLIDER_TYPES      (unity_tools.py:10827-10836)
* _unity_lock_message / _unq / _set_number / _set_int / _set_bool /
  _set_as_number / _set_as_int / _set_as_bool        (unity_tools.py:10839-10981)
* IMPORT_PROFILES / IMPORT_*_SUFFIXES + _import_*    (unity_tools.py:10789-11115)
* _IMPORT_SET_SCRIPT_NAME / _METHOD / _TIMEOUT +
  _IMPORT_SET_SCRIPT_TEMPLATE                        (unity_tools.py:11121-11416)
* _build_import_set_script / ImportSetTool /
  build_import_set_tool                              (unity_tools.py:11419-11803)
* AnimatorSetTool / build_animator_set_tool          (unity_tools.py:12321-12987)
* _PHYSICS_SET_SCRIPT_NAME / _METHOD / _TIMEOUT /
  _PHYSICS_RIGIDBODY_KEYS / _PHYSICS_COLLIDER_KEYS +
  _PHYSICS_SET_SCRIPT_TEMPLATE                       (unity_tools.py:12993-13298)
* _physics_key / _build_physics_set_script /
  _scene_go_layer / PhysicsSetTool /
  build_physics_set_tool                             (unity_tools.py:13301-13880)

Semua helper _set_* / _unq / _unity_lock_message / SET_VALUE_TOLERANCE /
IMPORT_* / PHYSICS_COLLIDER_TYPES dan seluruh _import_* / _PHYSICS_* HANYA
dipakai oleh ImportSetTool + AnimatorSetTool + PhysicsSetTool (dicek dengan
AST), jadi tidak ada tool lain di unity_tools.py yang kehilangan helper.

_build_animator_set_script TIDAK diduplikasi: modul ini meng-import-nya dari
animation_tools.py (tahap 5), termasuk ANIMATOR_SET_* + ANIMATOR_PARAM_TYPES /
ANIMATOR_CONDITION_MODES / ANIMATOR_INTERRUPTION_SOURCES.

Modul ini TIDAK meng-import unity_tools.py. Helper bersama dipakai ulang dari
scene_tools.py (NAMESPACE, set_injected_root, _verbatim, _cs_float,
_parse_vector, _scene_go_tag, _SCENE_DOC_RE) dan prefab_tools.py
(MODEL_SUFFIXES).
"""

from __future__ import annotations

import importlib
import importlib.util as _ilu
import re  # noqa: F401
import sys as _sys
from pathlib import Path
from typing import Any, Dict, List, Optional  # noqa: F401

from agent_ai.tools.base import BaseTool, ToolValidationError  # noqa: F401


def _load_sibling(name: str):
    """Muat modul saudara di direktori ``tools/`` (fallback: loader via file path)."""
    mod = _sys.modules.get(name)
    if mod is not None:
        return mod
    try:  # jalur normal: direktori tools/ ada di sys.path
        return importlib.import_module(name)
    except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
        _spec = _ilu.spec_from_file_location(
            name, str(Path(__file__).resolve().parent / (name + '.py'))
        )
        if _spec is None or _spec.loader is None:  # pragma: no cover
            raise ImportError('Cannot load %s.py' % name)
        mod = _ilu.module_from_spec(_spec)
        _sys.modules[name] = mod
        _spec.loader.exec_module(mod)
        return mod


_scene_tools = _load_sibling('scene_tools')
_prefab_tools = _load_sibling('prefab_tools')
_animation_tools = _load_sibling('animation_tools')

NAMESPACE = _scene_tools.NAMESPACE
set_injected_root = _scene_tools.set_injected_root
_verbatim = _scene_tools._verbatim
_cs_float = _scene_tools._cs_float
_parse_vector = _scene_tools._parse_vector
_scene_go_tag = _scene_tools._scene_go_tag
_SCENE_DOC_RE = _scene_tools._SCENE_DOC_RE

MODEL_SUFFIXES = _prefab_tools.MODEL_SUFFIXES
_UnityCliAssetTool = _prefab_tools._UnityCliAssetTool

ANIMATOR_PARAM_TYPES = _animation_tools.ANIMATOR_PARAM_TYPES
ANIMATOR_CONDITION_MODES = _animation_tools.ANIMATOR_CONDITION_MODES
ANIMATOR_INTERRUPTION_SOURCES = _animation_tools.ANIMATOR_INTERRUPTION_SOURCES
_ANIMATOR_SET_SCRIPT_NAME = _animation_tools._ANIMATOR_SET_SCRIPT_NAME
_ANIMATOR_SET_METHOD = _animation_tools._ANIMATOR_SET_METHOD
_ANIMATOR_SET_TIMEOUT = _animation_tools._ANIMATOR_SET_TIMEOUT
_build_animator_set_script = _animation_tools._build_animator_set_script

# --- Helper bersama Set-tools (dipakai ImportSetTool / AnimatorSetTool / PhysicsSetTool) ---
SET_VALUE_TOLERANCE = 1e-3


PHYSICS_COLLIDER_TYPES = {
    "box": "BoxCollider",
    "boxcollider": "BoxCollider",
    "sphere": "SphereCollider",
    "spherecollider": "SphereCollider",
    "capsule": "CapsuleCollider",
    "capsulecollider": "CapsuleCollider",
}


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



# --- Aturan import_set (profil + suffix + rule read-back) ---------------------------------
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


IMPORT_MODEL_SUFFIXES = MODEL_SUFFIXES


IMPORT_TEXTURE_SUFFIXES = (".png", ".jpg", ".jpeg", ".tga", ".tif", ".tiff", ".psd", ".bmp")


IMPORT_AUDIO_SUFFIXES = (".wav", ".mp3", ".ogg", ".aiff", ".aif", ".flac")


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



# --- 29. import_set (WRITE: ModelImporter / TextureImporter / AudioImporter) ---------------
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



# --- 30. animator_set (template + _build_animator_set_script ada di animation_tools.py) ---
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



# --- 31. physics_set ---------------------------------------------------------------------
_PHYSICS_SET_SCRIPT_NAME = "AetherTools_PhysicsSet.cs"


_PHYSICS_SET_METHOD = "AetherTools_PhysicsSet.SetPhysics"


_PHYSICS_SET_TIMEOUT = 120


_PHYSICS_RIGIDBODY_KEYS = ("mass", "drag", "angulardrag", "usegravity", "iskinematic")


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


