"""Unity3dCoder tool layer - 3 tool komponen tambahan (ADDITIVE).

Modul BARU berisi tiga tool write yang belum ada, tanpa mengubah / me-rename
tool lama:

* ``unity3d.coder.camera_set``              — atur komponen ``Camera``
  (fov, near, far, clear_flags, background_color, depth).
* ``unity3d.coder.character_controller_set`` — pasang/atur ``CharacterController``
  (radius, height, center, slope_limit, step_offset, skin_width).
* ``unity3d.coder.navmesh_agent_set``       — pasang/atur ``NavMeshAgent``
  (radius, height, speed, angular_speed, acceleration, stopping_distance).

Aturan yang sama untuk ketiganya:

* target bisa GameObject di scene ``.unity`` ATAU di prefab ``.prefab``;
* field yang TIDAK dikirim tidak diubah (dipakai flag per-field);
* GameObject tidak ditemukan -> error jelas yang MENYEBUT object yang ada
  (dibaca dari scene_parse untuk scene, dari isi prefab untuk prefab);
* nilai tidak masuk akal (fov di luar 1..179, radius negatif, dst.) DITOLAK
  di Python SEBELUM Unity dijalankan;
* setiap nilai dibaca balik dari komponen setelah Unity selesai dan
  dibandingkan dengan permintaan (tidak ada "sukses palsu"); hasilnya juga
  memuat nilai SEBELUM (``before``) dan SESUDAH (``after``).

Pola sama dengan tool lama (``physics_set`` / ``lod_group_set``): script
sementara di ``Assets/Editor/AetherTools_ComponentSet.cs`` -> Unity batchmode
(-batchmode -nographics -quit -projectPath <workspace> -executeMethod ...)
-> script + ``.meta`` dihapus lagi. Unity TIDAK pernah jalan di root AETHER
(guard ``_unity_launch_block_reason`` lewat ``_run_unity_cli`` tetap berlaku).

Helper bersama dipakai ulang (tidak diduplikasi) dari ``scene_tools.py``
(NAMESPACE, set_injected_root, _verbatim, _cs_float, _parse_vector) dan
``set_tools.py`` (_unity_lock_message, _set_number, _set_as_number, _unq)
serta ``remaining_tools.py`` (_hex_color, _color_literal).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from agent_ai.tools.base import BaseTool, ToolValidationError  # noqa: F401

__all__ = [
    "CameraSetTool",
    "CharacterControllerSetTool",
    "NavMeshAgentSetTool",
    "build_camera_set_tool",
    "build_character_controller_set_tool",
    "build_navmesh_agent_set_tool",
]


def _load_sibling(name: str):
    """Muat modul saudara di direktori ``tools/`` (fallback: loader via file path)."""
    import importlib
    import importlib.util as _ilu
    import sys as _sys

    mod = _sys.modules.get(name)
    if mod is not None:
        return mod
    try:  # jalur normal: direktori tools/ ada di sys.path
        return importlib.import_module(name)
    except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
        _spec = _ilu.spec_from_file_location(
            name, str(Path(__file__).resolve().parent / (name + ".py"))
        )
        if _spec is None or _spec.loader is None:  # pragma: no cover
            raise ImportError("Cannot load %s.py" % name)
        mod = _ilu.module_from_spec(_spec)
        _sys.modules[name] = mod
        _spec.loader.exec_module(mod)
        return mod


try:  # jalur normal: direktori tools/ ada di sys.path
    from scene_tools import (  # noqa: E402,F401
        NAMESPACE,
        set_injected_root,
        _verbatim,
        _cs_float,
        _parse_vector,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    _st = _load_sibling("scene_tools")
    NAMESPACE = _st.NAMESPACE
    set_injected_root = _st.set_injected_root
    _verbatim = _st._verbatim
    _cs_float = _st._cs_float
    _parse_vector = _st._parse_vector

try:  # helper asset dipakai ulang dari prefab_tools.py (tidak diduplikasi)
    from prefab_tools import _UnityCliAssetTool  # noqa: E402,F401
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    _UnityCliAssetTool = getattr(_load_sibling("prefab_tools"), "_UnityCliAssetTool")

try:  # helper bersama Set-tools dipakai ulang dari set_tools.py
    from set_tools import (  # noqa: E402,F401
        _unity_lock_message,
        _set_number,
        _set_as_number,
        _unq,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    _set_mod = _load_sibling("set_tools")
    _unity_lock_message = _set_mod._unity_lock_message
    _set_number = _set_mod._set_number
    _set_as_number = _set_mod._set_as_number
    _unq = _set_mod._unq

try:  # warna dipakai ulang dari remaining_tools.py (tidak diduplikasi)
    from remaining_tools import _hex_color, _color_literal  # noqa: E402,F401
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    _rm_mod = _load_sibling("remaining_tools")
    _hex_color = _rm_mod._hex_color
    _color_literal = _rm_mod._color_literal


#: Suffix asset yang diterima ketiga tool (scene atau prefab).
COMPONENT_ASSET_SUFFIXES = (".unity", ".prefab")

#: Nilai ``CameraClearFlags`` yang diterima + nama kanonik untuk C#.
CAMERA_CLEAR_FLAGS = {
    "skybox": "Skybox",
    "color": "SolidColor",
    "solidcolor": "SolidColor",
    "solid_color": "SolidColor",
    "depth": "Depth",
    "nothing": "Nothing",
}

#: Toleransi pembanding nilai float hasil read-back (sama seperti physics_set).
COMPONENT_VALUE_TOLERANCE = 1e-3

_COMPONENT_SET_SCRIPT_NAME = "AetherTools_ComponentSet.cs"
_COMPONENT_SET_METHOD = "AetherTools_ComponentSet.SetComponent"
_COMPONENT_SET_TIMEOUT = 180

_COMPONENT_SET_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.__KIND__ (deleted again).
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.AI;

public static class AetherTools_ComponentSet
{
    private const string ResultPath = @"__RESULT__";
    private const string AssetPath = @"__ASSET__";
    private const bool IsPrefab = __IS_PREFAB__;
    private const string ObjectName = @"__OBJECT__";
    private const string Kind = @"__KIND__";
    private const string Flags = @"__FLAGS__";
    private const string ClearFlagsName = @"__CLEAR_FLAGS__";

    private const float FovValue = __FOV__;
    private const float NearValue = __NEAR__;
    private const float FarValue = __FAR__;
    private const float DepthValue = __DEPTH__;
    private const float BgR = __BG_R__;
    private const float BgG = __BG_G__;
    private const float BgB = __BG_B__;
    private const float BgA = __BG_A__;

    private const float CcRadius = __CC_RADIUS__;
    private const float CcHeight = __CC_HEIGHT__;
    private const float CcCenterX = __CC_CENTER_X__;
    private const float CcCenterY = __CC_CENTER_Y__;
    private const float CcCenterZ = __CC_CENTER_Z__;
    private const float CcSlope = __CC_SLOPE__;
    private const float CcStep = __CC_STEP__;
    private const float CcSkin = __CC_SKIN__;

    private const float NavRadius = __NAV_RADIUS__;
    private const float NavHeight = __NAV_HEIGHT__;
    private const float NavSpeed = __NAV_SPEED__;
    private const float NavAngular = __NAV_ANGULAR__;
    private const float NavAccel = __NAV_ACCEL__;
    private const float NavStop = __NAV_STOP__;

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
        return Quote + key + Quote + ": " + value.ToString(CultureInfo.InvariantCulture);
    }

    private static string NumberField(string key, float value)
    {
        return Quote + key + Quote + ": " + value.ToString("R", CultureInfo.InvariantCulture);
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static bool HasFlag(string flag)
    {
        if (Flags == null || Flags == "" || flag == null || flag == "") { return false; }
        return (" " + Flags + " ").IndexOf(" " + flag + " ", StringComparison.Ordinal) >= 0;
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

    private static GameObject FindDeep(GameObject root, string name)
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

    private static void Collect(Transform transform, List<string> names)
    {
        if (transform == null || names.Count >= 200) { return; }
        names.Add(transform.gameObject.name);
        for (int i = 0; i < transform.childCount; i++)
        {
            Collect(transform.GetChild(i), names);
        }
    }

    private static List<string> AllNames(GameObject prefabRoot)
    {
        List<string> names = new List<string>();
        if (prefabRoot != null)
        {
            Collect(prefabRoot.transform, names);
            return names;
        }
        GameObject[] roots = EditorSceneManager.GetActiveScene().GetRootGameObjects();
        foreach (GameObject root in roots)
        {
            if (root == null) { continue; }
            Collect(root.transform, names);
        }
        return names;
    }

    private static List<string> ComponentNames(GameObject go)
    {
        List<string> names = new List<string>();
        if (go == null) { return names; }
        Component[] components = go.GetComponents<Component>();
        foreach (Component component in components)
        {
            if (component == null) { continue; }
            names.Add(component.GetType().Name);
        }
        return names;
    }

    private static CameraClearFlags ParseClearFlags(string raw)
    {
        string text = (raw ?? "").Trim().ToLowerInvariant();
        if (text == "skybox") { return CameraClearFlags.Skybox; }
        if (text == "color" || text == "solidcolor" || text == "solid_color") { return CameraClearFlags.SolidColor; }
        if (text == "depth") { return CameraClearFlags.Depth; }
        if (text == "nothing") { return CameraClearFlags.Nothing; }
        return CameraClearFlags.SolidColor;
    }

    private static void Fail(string status, string reason, List<string> extra, GameObject prefabRoot)
    {
        List<string> parts = new List<string>();
        parts.Add(Field("status", status));
        parts.Add(Field("game_object", Esc(ObjectName)));
        parts.Add(Field("asset", Esc(AssetPath)));
        parts.Add(Field("kind", Esc(Kind)));
        if (!string.IsNullOrEmpty(reason)) { parts.Add(Field("reason", Esc(reason))); }
        if (extra != null) { parts.AddRange(extra); }
        WriteResult(Payload(parts.ToArray()));
        if (prefabRoot != null) { PrefabUtility.UnloadPrefabContents(prefabRoot); }
    }

    public static void SetComponent()
    {
        GameObject prefabRoot = null;
        try
        {
            GameObject target = null;
            UnityEngine.SceneManagement.Scene scene = default(UnityEngine.SceneManagement.Scene);
            if (IsPrefab)
            {
                prefabRoot = PrefabUtility.LoadPrefabContents(AssetPath);
                if (prefabRoot == null)
                {
                    WriteResult(Payload(
                        Field("status", "ASSET_NOT_FOUND"),
                        Field("asset", Esc(AssetPath)),
                        Field("game_object", Esc(ObjectName))));
                    return;
                }
                target = FindDeep(prefabRoot, ObjectName);
            }
            else
            {
                scene = EditorSceneManager.OpenScene(AssetPath, OpenSceneMode.Single);
                target = GameObject.Find(ObjectName);
            }
            if (target == null)
            {
                List<string> available = AllNames(prefabRoot);
                List<string> extra = new List<string>();
                extra.Add(Field("available", Esc(string.Join(", ", available.ToArray()))));
                extra.Add(IntField("available_count", available.Count));
                Fail("NOT_FOUND", "", extra, prefabRoot);
                return;
            }

            List<string> parts = new List<string>();
            parts.Add(Field("status", "ok"));
            parts.Add(Field("asset", Esc(AssetPath)));
            parts.Add(Field("game_object", Esc(target.name)));
            parts.Add(Field("kind", Esc(Kind)));
            parts.Add(Field("file_id", Esc(ObjectFileId(target))));
            parts.Add(Field("component_type", Esc(Kind == "camera" ? "Camera" : (Kind == "character_controller" ? "CharacterController" : "NavMeshAgent"))));

            bool componentAdded = false;

            if (Kind == "camera")
            {
                Camera camera = target.GetComponent<Camera>();
                if (camera == null)
                {
                    List<string> extra = new List<string>();
                    extra.Add(Field("component", "Camera"));
                    extra.Add(Field("components", Esc(string.Join(", ", ComponentNames(target).ToArray()))));
                    Fail("COMPONENT_NOT_FOUND", "", extra, prefabRoot);
                    return;
                }
                Color bgBefore = camera.backgroundColor;
                parts.Add(NumberField("before_fov", camera.fieldOfView));
                parts.Add(NumberField("before_near", camera.nearClipPlane));
                parts.Add(NumberField("before_far", camera.farClipPlane));
                parts.Add(NumberField("before_depth", camera.depth));
                parts.Add(Field("before_clear_flags", Esc(camera.clearFlags.ToString())));
                parts.Add(NumberField("before_bg_r", bgBefore.r));
                parts.Add(NumberField("before_bg_g", bgBefore.g));
                parts.Add(NumberField("before_bg_b", bgBefore.b));
                parts.Add(NumberField("before_bg_a", bgBefore.a));

                if (HasFlag("fov")) { camera.fieldOfView = FovValue; }
                if (HasFlag("near")) { camera.nearClipPlane = NearValue; }
                if (HasFlag("far")) { camera.farClipPlane = FarValue; }
                if (HasFlag("clear_flags")) { camera.clearFlags = ParseClearFlags(ClearFlagsName); }
                if (HasFlag("background_color")) { camera.backgroundColor = new Color(BgR, BgG, BgB, BgA); }
                if (HasFlag("depth")) { camera.depth = DepthValue; }
            }
            else if (Kind == "character_controller")
            {
                CharacterController controller = target.GetComponent<CharacterController>();
                if (controller == null)
                {
                    controller = target.AddComponent<CharacterController>();
                    componentAdded = controller != null;
                }
                if (controller == null)
                {
                    List<string> extra = new List<string>();
                    extra.Add(Field("component", "CharacterController"));
                    extra.Add(Field("components", Esc(string.Join(", ", ComponentNames(target).ToArray()))));
                    Fail("COMPONENT_FAILED", "", extra, prefabRoot);
                    return;
                }
                Vector3 ccCenterBefore = controller.center;
                parts.Add(NumberField("before_radius", controller.radius));
                parts.Add(NumberField("before_height", controller.height));
                parts.Add(NumberField("before_center_x", ccCenterBefore.x));
                parts.Add(NumberField("before_center_y", ccCenterBefore.y));
                parts.Add(NumberField("before_center_z", ccCenterBefore.z));
                parts.Add(NumberField("before_slope_limit", controller.slopeLimit));
                parts.Add(NumberField("before_step_offset", controller.stepOffset));
                parts.Add(NumberField("before_skin_width", controller.skinWidth));

                if (HasFlag("center")) { controller.center = new Vector3(CcCenterX, CcCenterY, CcCenterZ); }
                // Urutan radius/height: set height dulu lalu radius supaya Unity tidak
                // meng-clamp nilai saat capsule dihitung ulang.
                if (HasFlag("height")) { controller.height = CcHeight; }
                if (HasFlag("radius")) { controller.radius = CcRadius; }
                if (HasFlag("slope_limit")) { controller.slopeLimit = CcSlope; }
                if (HasFlag("step_offset")) { controller.stepOffset = CcStep; }
                if (HasFlag("skin_width")) { controller.skinWidth = CcSkin; }
            }
            else if (Kind == "navmesh_agent")
            {
                NavMeshAgent agent = target.GetComponent<NavMeshAgent>();
                if (agent == null)
                {
                    agent = target.AddComponent<NavMeshAgent>();
                    componentAdded = agent != null;
                }
                if (agent == null)
                {
                    List<string> extra = new List<string>();
                    extra.Add(Field("component", "NavMeshAgent"));
                    extra.Add(Field("components", Esc(string.Join(", ", ComponentNames(target).ToArray()))));
                    Fail("COMPONENT_FAILED", "", extra, prefabRoot);
                    return;
                }
                parts.Add(NumberField("before_radius", agent.radius));
                parts.Add(NumberField("before_height", agent.height));
                parts.Add(NumberField("before_speed", agent.speed));
                parts.Add(NumberField("before_angular_speed", agent.angularSpeed));
                parts.Add(NumberField("before_acceleration", agent.acceleration));
                parts.Add(NumberField("before_stopping_distance", agent.stoppingDistance));

                if (HasFlag("height")) { agent.height = NavHeight; }
                if (HasFlag("radius")) { agent.radius = NavRadius; }
                if (HasFlag("speed")) { agent.speed = NavSpeed; }
                if (HasFlag("angular_speed")) { agent.angularSpeed = NavAngular; }
                if (HasFlag("acceleration")) { agent.acceleration = NavAccel; }
                if (HasFlag("stopping_distance")) { agent.stoppingDistance = NavStop; }
            }
            else
            {
                Fail("UNKNOWN_KIND", "Kind '" + Kind + "' tidak dikenal.", null, prefabRoot);
                return;
            }

            bool saved = true;
            if (IsPrefab)
            {
                PrefabUtility.SaveAsPrefabAsset(prefabRoot, AssetPath);
                PrefabUtility.UnloadPrefabContents(prefabRoot);
                prefabRoot = null;
            }
            else
            {
                EditorSceneManager.MarkSceneDirty(scene);
                saved = EditorSceneManager.SaveScene(scene);
                AssetDatabase.SaveAssets();
                if (!saved)
                {
                    WriteResult(Payload(
                        Field("status", "SAVE_FAILED"),
                        Field("asset", Esc(AssetPath)),
                        Field("game_object", Esc(ObjectName))));
                    return;
                }
            }
            AssetDatabase.Refresh();

            // --- read-back SESUDAH (dari komponen yang sama / dari prefab tersimpan)
            GameObject readTarget = target;
            if (IsPrefab)
            {
                GameObject savedPrefab = AssetDatabase.LoadAssetAtPath<GameObject>(AssetPath);
                readTarget = savedPrefab == null ? null : FindDeep(savedPrefab, ObjectName);
            }

            if (Kind == "camera")
            {
                Camera cameraNow = readTarget == null ? null : readTarget.GetComponent<Camera>();
                if (cameraNow == null)
                {
                    Fail("READBACK_FAILED", "Camera tidak terbaca setelah save.", null, null);
                    return;
                }
                Color bgNow = cameraNow.backgroundColor;
                parts.Add(NumberField("fov", cameraNow.fieldOfView));
                parts.Add(NumberField("near", cameraNow.nearClipPlane));
                parts.Add(NumberField("far", cameraNow.farClipPlane));
                parts.Add(NumberField("depth", cameraNow.depth));
                parts.Add(Field("clear_flags", Esc(cameraNow.clearFlags.ToString())));
                parts.Add(NumberField("bg_r", bgNow.r));
                parts.Add(NumberField("bg_g", bgNow.g));
                parts.Add(NumberField("bg_b", bgNow.b));
                parts.Add(NumberField("bg_a", bgNow.a));
            }
            else if (Kind == "character_controller")
            {
                CharacterController controllerNow = readTarget == null ? null : readTarget.GetComponent<CharacterController>();
                if (controllerNow == null)
                {
                    Fail("READBACK_FAILED", "CharacterController tidak terbaca setelah save.", null, null);
                    return;
                }
                Vector3 ccCenterNow = controllerNow.center;
                parts.Add(NumberField("radius", controllerNow.radius));
                parts.Add(NumberField("height", controllerNow.height));
                parts.Add(NumberField("center_x", ccCenterNow.x));
                parts.Add(NumberField("center_y", ccCenterNow.y));
                parts.Add(NumberField("center_z", ccCenterNow.z));
                parts.Add(NumberField("slope_limit", controllerNow.slopeLimit));
                parts.Add(NumberField("step_offset", controllerNow.stepOffset));
                parts.Add(NumberField("skin_width", controllerNow.skinWidth));
            }
            else
            {
                NavMeshAgent agentNow = readTarget == null ? null : readTarget.GetComponent<NavMeshAgent>();
                if (agentNow == null)
                {
                    Fail("READBACK_FAILED", "NavMeshAgent tidak terbaca setelah save.", null, null);
                    return;
                }
                parts.Add(NumberField("radius", agentNow.radius));
                parts.Add(NumberField("height", agentNow.height));
                parts.Add(NumberField("speed", agentNow.speed));
                parts.Add(NumberField("angular_speed", agentNow.angularSpeed));
                parts.Add(NumberField("acceleration", agentNow.acceleration));
                parts.Add(NumberField("stopping_distance", agentNow.stoppingDistance));
            }

            parts.Add(BoolField("component_added", componentAdded));
            parts.Add(BoolField("saved", saved));
            WriteResult(Payload(parts.ToArray()));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(
                Field("status", "ERROR"),
                Field("reason", Esc(ex.GetType().Name + ": " + ex.Message)),
                Field("game_object", Esc(ObjectName)),
                Field("asset", Esc(AssetPath)),
                Field("kind", Esc(Kind))));
            if (prefabRoot != null) { PrefabUtility.UnloadPrefabContents(prefabRoot); }
        }
    }
}
'''


def _build_component_set_script(
    result_path: str,
    asset_arg: str,
    is_prefab: bool,
    go_name: str,
    kind: str,
    spec: Dict[str, Any],
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_ComponentSet.cs``."""
    background = spec.get("background_color") or (0.0, 0.0, 0.0, 1.0)
    center = spec.get("center") or (0.0, 0.0, 0.0)
    return (
        _COMPONENT_SET_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__ASSET__", _verbatim(asset_arg))
        .replace("__IS_PREFAB__", "true" if is_prefab else "false")
        .replace("__OBJECT__", _verbatim(go_name))
        .replace("__KIND__", kind)
        .replace("__FLAGS__", " ".join(spec.get("flags") or []))
        .replace("__CLEAR_FLAGS__", _verbatim(str(spec.get("clear_flags") or "")))
        .replace("__FOV__", _cs_float(spec.get("fov", 0.0)))
        .replace("__NEAR__", _cs_float(spec.get("near", 0.0)))
        .replace("__FAR__", _cs_float(spec.get("far", 0.0)))
        .replace("__DEPTH__", _cs_float(spec.get("depth", 0.0)))
        .replace("__BG_R__", _cs_float(background[0]))
        .replace("__BG_G__", _cs_float(background[1]))
        .replace("__BG_B__", _cs_float(background[2]))
        .replace("__BG_A__", _cs_float(background[3]))
        .replace("__CC_RADIUS__", _cs_float(spec.get("radius", 0.0)))
        .replace("__CC_HEIGHT__", _cs_float(spec.get("height", 0.0)))
        .replace("__CC_CENTER_X__", _cs_float(center[0]))
        .replace("__CC_CENTER_Y__", _cs_float(center[1]))
        .replace("__CC_CENTER_Z__", _cs_float(center[2]))
        .replace("__CC_SLOPE__", _cs_float(spec.get("slope_limit", 0.0)))
        .replace("__CC_STEP__", _cs_float(spec.get("step_offset", 0.0)))
        .replace("__CC_SKIN__", _cs_float(spec.get("skin_width", 0.0)))
        .replace("__NAV_RADIUS__", _cs_float(spec.get("radius", 0.0)))
        .replace("__NAV_HEIGHT__", _cs_float(spec.get("height", 0.0)))
        .replace("__NAV_SPEED__", _cs_float(spec.get("speed", 0.0)))
        .replace("__NAV_ANGULAR__", _cs_float(spec.get("angular_speed", 0.0)))
        .replace("__NAV_ACCEL__", _cs_float(spec.get("acceleration", 0.0)))
        .replace("__NAV_STOP__", _cs_float(spec.get("stopping_distance", 0.0)))
    )


class _ComponentSetTool(_UnityCliAssetTool):
    """Plumbing bersama 3 tool komponen (scene ATAU prefab, field opsional)."""

    kind: str = ""
    component_type: str = ""
    field_help: str = ""
    script_name = _COMPONENT_SET_SCRIPT_NAME
    execute_method = _COMPONENT_SET_METHOD
    cli_timeout = _COMPONENT_SET_TIMEOUT
    log_name = "unity_component_set.log"
    temp_prefix = "aether_component_set_"
    asset_suffix = ".unity"

    # -- status -> pesan ---------------------------------------------------
    def _status_reason(self, status: str, result: Dict[str, Any], go_name: str) -> str:
        component = self.component_type or "komponen"
        if status == "NOT_FOUND":
            available = _unq(result.get("available"))
            listing = available or "(tidak ada object)"
            return (
                f"GameObject '{go_name}' tidak ditemukan di asset "
                f"'{_unq(result.get('asset')) or '?'}' (status Unity: NOT_FOUND). "
                f"Object yang ada: {listing}"
            )
        if status == "ASSET_NOT_FOUND":
            return (
                f"Asset '{_unq(result.get('asset'))}' tidak bisa dibuka Unity "
                "(status Unity: ASSET_NOT_FOUND)."
            )
        if status == "COMPONENT_NOT_FOUND":
            components = _unq(result.get("components"))
            return (
                f"GameObject '{go_name}' tidak punya komponen {component} — "
                f"{self._short_name} hanya MENGUBAH komponen yang sudah ada, tidak "
                f"menambahkannya (status Unity: COMPONENT_NOT_FOUND). Komponen yang ada di "
                f"object ini: {components or '(tidak ada)'}"
            )
        if status == "COMPONENT_FAILED":
            return (
                f"Unity gagal menambahkan komponen {component} ke '{go_name}' "
                "(status Unity: COMPONENT_FAILED)."
            )
        if status == "READBACK_FAILED":
            return (
                f"Nilai {component} tidak bisa dibaca balik setelah Unity menyimpan asset: "
                f"{_unq(result.get('reason')) or 'tanpa detail'} (status Unity: READBACK_FAILED)."
            )
        if status == "SAVE_FAILED":
            return (
                f"Unity gagal menyimpan asset '{_unq(result.get('asset'))}' "
                "(status Unity: SAVE_FAILED)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{_unq(result.get('reason')) or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    # -- parsing -----------------------------------------------------------
    def _number_field(
        self,
        raw: Any,
        key: str,
        parsed: Dict[str, Any],
        context: Dict[str, Any],
        **limits: Any,
    ) -> Optional[Dict[str, Any]]:
        """Validasi satu field angka; kembalikan payload error atau None."""
        if raw is None:
            return None
        number, failure = _set_number(raw, key, **limits)
        if failure or number is None:
            return self._error(f"Argumen tidak valid: {failure}", **context)
        parsed[key] = float(number)
        parsed["flags"].append(key)
        return None

    def _parse_fields(
        self, arguments: Dict[str, Any], context: Dict[str, Any]
    ) -> "Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]":
        """Override di subclass: kembalikan (spec, payload_error)."""
        raise NotImplementedError

    def _verify(self, spec: Dict[str, Any], result: Dict[str, Any]) -> List[str]:
        """Override di subclass: daftar masalah hasil read-back."""
        return []

    # -- entry point -------------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        asset = self._resolve(arguments.get("asset_path"), argument="asset_path")
        raw_target = arguments.get("target", arguments.get("game_object"))
        if not isinstance(raw_target, str) or not raw_target.strip():
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'target' berupa string yang tidak "
                "kosong (nama GameObject)."
            )
        target = raw_target.strip()
        context: Dict[str, Any] = {
            "asset": asset.as_posix(),
            "game_object": target,
        }

        is_prefab = asset.suffix.lower() == ".prefab"
        if asset.suffix.lower() not in COMPONENT_ASSET_SUFFIXES:
            return self._error(
                f"File '{asset.name}' bukan scene .unity atau prefab .prefab — "
                f"{self._short_name} hanya menerima {'/'.join(COMPONENT_ASSET_SUFFIXES)}.",
                **context,
            )
        deny = self._deny_reason(asset)
        if deny:
            return self._error(deny, **context)
        if not asset.is_file():
            return self._error(f"Asset tidak ditemukan: {asset.as_posix()}", **context)

        spec, failure_payload = self._parse_fields(arguments, context)
        if failure_payload is not None or spec is None:
            return failure_payload
        if not (spec.get("flags") or []):
            return self._error(
                f"Tidak ada yang di-setting: sertakan minimal salah satu dari "
                f"{self.field_help}.",
                **context,
            )

        # --- guard scene (read-only) SEBELUM Unity dijalankan -------------
        if not is_prefab:
            failure_payload = self._check_scene(asset, context)
            if failure_payload is not None:
                return failure_payload
            objects, failure = self._scene_objects(asset)
            if objects is None:
                return self._error(
                    f"Tidak bisa memeriksa GameObject '{target}' di scene "
                    f"'{asset.as_posix()}': {failure}",
                    **context,
                )
            names = [
                str(entry.get("name", "")).strip()
                for entry in objects
                if str(entry.get("name", "")).strip()
            ]
            if target not in names:
                listing = ", ".join(names[:60]) or "(tidak ada object)"
                return self._error(
                    f"GameObject '{target}' tidak ditemukan di scene "
                    f"'{asset.as_posix()}' (status: NOT_FOUND) — {self._short_name} "
                    f"dibatalkan. Object yang ada di scene ({len(names)}): {listing}. "
                    "Tidak ada perubahan yang dilakukan.",
                    unity_status="NOT_FOUND",
                    available_objects=names[:60],
                    **context,
                )

        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload
        lock_reason = _unity_lock_message(self.bound_root)
        if lock_reason:
            return self._error(lock_reason, **context)

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_component_set_script(
                str(result_path),
                self._asset_arg(asset),
                is_prefab,
                target,
                self.kind,
                spec,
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
        problems = self._verify(spec, result)
        if problems:
            return self._error(
                f"Verifikasi {self._short_name} gagal: " + "; ".join(problems),
                unity_status=status,
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "asset": asset.as_posix(),
            "asset_kind": "prefab" if is_prefab else "scene",
            "game_object": target,
            "component": self.component_type,
            "file_id": _unq(result.get("file_id")),
            "fields_set": list(spec.get("flags") or []),
            "component_added": bool(result.get("component_added")),
            "before": self._read_side(result, "before_"),
            "after": self._read_side(result, ""),
            "verified": True,
            "unity_status": status,
            "unity_result": result,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }

    # -- read-back helpers -------------------------------------------------
    readback_numeric: Tuple[str, ...] = ()
    readback_text: Tuple[str, ...] = ()

    def _read_side(self, result: Dict[str, Any], prefix: str) -> Dict[str, Any]:
        """Ambil nilai read-back (``before_*`` atau ``after``) sebagai dict."""
        values: Dict[str, Any] = {}
        for key in self.readback_numeric:
            values[key] = _set_as_number(result.get(prefix + key))
        for key in self.readback_text:
            values[key] = _unq(result.get(prefix + key))
        return values


class CameraSetTool(_ComponentSetTool):
    name = NAMESPACE + "camera_set"
    kind = "camera"
    component_type = "Camera"
    field_help = "fov, near, far, clear_flags, background_color, depth"
    readback_numeric = ("fov", "near", "far", "depth", "bg_r", "bg_g", "bg_b", "bg_a")
    readback_text = ("clear_flags",)
    description = (
        "Set the VALUES of the Camera component on a GameObject that lives in a Unity scene "
        "(.unity) or a prefab (.prefab) by driving the installed Unity Editor from the command "
        "line: a temporary Assets/Editor/AetherTools_ComponentSet.cs script is written "
        "(EditorSceneManager.OpenScene OR PrefabUtility.LoadPrefabContents -> GameObject.Find / "
        "deep child search -> GetComponent<Camera>() -> apply only the fields you send -> "
        "SaveScene / SaveAsPrefabAsset), then every value is read back. The Camera component is "
        "NOT added by this tool: an object without a Camera answers COMPONENT_NOT_FOUND and "
        "lists the components it does have. Args: asset_path (.unity or .prefab inside "
        "Assets/), target (exact GameObject name), and any of fov (1..179), near (> 0), far "
        "(> 0, must be greater than near when both are sent), clear_flags "
        "(Skybox|SolidColor|Color|Depth|Nothing), background_color ('#RRGGBB' / '#RRGGBBAA' or "
        "{r,g,b,a} in 0..1), depth (render order), editor_path (Unity.exe). Only the fields you "
        "send are touched; the rest is left exactly as it was. Out-of-range values are rejected "
        "BEFORE Unity is launched. A missing GameObject answers NOT_FOUND and lists the objects "
        "that DO exist. Unity statuses: ok, NOT_FOUND, ASSET_NOT_FOUND, COMPONENT_NOT_FOUND, "
        "READBACK_FAILED, SAVE_FAILED, ERROR. The answer contains the read-back value BEFORE and "
        "AFTER the change. Close the Unity Editor first (HandleProjectAlreadyOpen)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "asset_path": {
                "type": "string",
                "description": "Path of the .unity scene or .prefab inside Assets/ (e.g. Assets/Scenes/SampleScene.unity).",
            },
            "target": {
                "type": "string",
                "description": "Exact m_Name of the GameObject that owns the Camera (e.g. Main Camera).",
            },
            "fov": {
                "type": "number",
                "description": "Optional Camera.fieldOfView in degrees (1..179).",
            },
            "near": {
                "type": "number",
                "description": "Optional Camera.nearClipPlane (> 0).",
            },
            "far": {
                "type": "number",
                "description": "Optional Camera.farClipPlane (> 0, must be greater than 'near' when both are sent).",
            },
            "clear_flags": {
                "type": "string",
                "description": "Optional Camera.clearFlags: Skybox | SolidColor (alias Color) | Depth | Nothing.",
            },
            "background_color": {
                "type": ["string", "object"],
                "description": "Optional Camera.backgroundColor: hex '#RRGGBB' / '#RRGGBBAA' or {r,g,b,a} in 0..1.",
            },
            "depth": {
                "type": "number",
                "description": "Optional Camera.depth (render order, e.g. -1, 0, 1).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["asset_path", "target"],
    }

    def _parse_fields(self, arguments: Dict[str, Any], context: Dict[str, Any]):
        parsed: Dict[str, Any] = {"flags": [], "background_color": (0.0, 0.0, 0.0, 1.0)}
        allowed = ("fov", "near", "far", "clear_flags", "background_color", "depth")
        for key in arguments:
            if key in ("asset_path", "target", "game_object", "editor_path"):
                continue
            if key not in allowed:
                return None, self._error(
                    f"Argumen '{key}' tidak dikenal untuk {self._short_name} — pakai salah satu "
                    f"dari: {', '.join(allowed)}.",
                    **context,
                )

        failure = self._number_field(
            arguments.get("fov"), "fov", parsed, context, minimum=1.0, maximum=179.0
        )
        if failure is not None:
            return None, failure
        failure = self._number_field(
            arguments.get("near"), "near", parsed, context, strictly_positive=True
        )
        if failure is not None:
            return None, failure
        failure = self._number_field(
            arguments.get("far"), "far", parsed, context, strictly_positive=True
        )
        if failure is not None:
            return None, failure
        if "near" in parsed and "far" in parsed and parsed["far"] <= parsed["near"]:
            return None, self._error(
                f"Argumen tidak valid: 'far' ({parsed['far']}) harus lebih besar dari 'near' "
                f"({parsed['near']}).",
                **context,
            )
        failure = self._number_field(arguments.get("depth"), "depth", parsed, context)
        if failure is not None:
            return None, failure

        clear_raw = arguments.get("clear_flags")
        if clear_raw is not None:
            if not isinstance(clear_raw, str) or not clear_raw.strip():
                return None, self._error(
                    "Argumen 'clear_flags' wajib berupa string (Skybox / SolidColor / Depth / "
                    "Nothing).",
                    **context,
                )
            canonical = CAMERA_CLEAR_FLAGS.get(clear_raw.strip().lower().replace(" ", ""))
            if canonical is None:
                return None, self._error(
                    f"Argumen 'clear_flags' '{clear_raw}' tidak dikenal — pakai Skybox / "
                    "SolidColor (alias Color) / Depth / Nothing.",
                    **context,
                )
            parsed["clear_flags"] = canonical
            parsed["flags"].append("clear_flags")

        color_raw = arguments.get("background_color")
        if color_raw is not None:
            if isinstance(color_raw, dict):
                channels: List[float] = []
                for axis in ("r", "g", "b", "a"):
                    raw = color_raw.get(axis, 1.0 if axis == "a" else None)
                    if raw is None:
                        return None, self._error(
                            "background_color wajib berisi r, g, b (dan opsional a) di 0..1.",
                            **context,
                        )
                    number, failure = _set_number(
                        raw, f"background_color.{axis}", minimum=0.0, maximum=1.0
                    )
                    if failure or number is None:
                        return None, self._error(
                            f"Argumen tidak valid: {failure}", **context
                        )
                    channels.append(float(number))
                parsed["background_color"] = tuple(channels)
            else:
                color, failure = _hex_color(color_raw)
                if failure:
                    return None, self._error(
                        f"Argumen 'background_color' tidak valid: {failure}", **context
                    )
                parsed["background_color"] = tuple(color)
            parsed["flags"].append("background_color")
        return parsed, None

    def _verify(self, spec: Dict[str, Any], result: Dict[str, Any]) -> List[str]:
        problems: List[str] = []
        flags = spec.get("flags") or []
        for key in ("fov", "near", "far", "depth"):
            if key not in flags:
                continue
            now = _set_as_number(result.get(key))
            wanted = float(spec[key])
            if now is None or abs(now - wanted) > COMPONENT_VALUE_TOLERANCE:
                problems.append(f"Camera.{key} terbaca {result.get(key)!r}, bukan {wanted!r}")
        if "clear_flags" in flags:
            now_text = _unq(result.get("clear_flags"))
            if now_text != spec.get("clear_flags"):
                problems.append(
                    f"Camera.clearFlags terbaca {now_text!r}, bukan "
                    f"{spec.get('clear_flags')!r}"
                )
        if "background_color" in flags:
            wanted_color = spec.get("background_color") or (0.0, 0.0, 0.0, 1.0)
            for axis, position in (("r", 0), ("g", 1), ("b", 2), ("a", 3)):
                now = _set_as_number(result.get(f"bg_{axis}"))
                wanted = float(wanted_color[position])
                if now is None or abs(now - wanted) > 1e-2:
                    problems.append(
                        f"Camera.backgroundColor.{axis} terbaca "
                        f"{result.get(f'bg_{axis}')!r}, bukan {wanted!r}"
                    )
        return problems


class CharacterControllerSetTool(_ComponentSetTool):
    name = NAMESPACE + "character_controller_set"
    kind = "character_controller"
    component_type = "CharacterController"
    field_help = "radius, height, center, slope_limit, step_offset, skin_width"
    readback_numeric = (
        "radius",
        "height",
        "center_x",
        "center_y",
        "center_z",
        "slope_limit",
        "step_offset",
        "skin_width",
    )
    description = (
        "Attach or configure a CharacterController on a GameObject living in a Unity scene "
        "(.unity) or a prefab (.prefab) by driving the installed Unity Editor from the command "
        "line: a temporary Assets/Editor/AetherTools_ComponentSet.cs script is written "
        "(EditorSceneManager.OpenScene OR PrefabUtility.LoadPrefabContents -> GameObject.Find / "
        "deep child search -> GetComponent<CharacterController>() ?? AddComponent<"
        "CharacterController>() -> apply only the fields you send -> SaveScene / "
        "SaveAsPrefabAsset) and the component is read back. Args: asset_path (.unity or "
        ".prefab inside Assets/), target (exact GameObject name), and any of radius (> 0), "
        "height (> 0), center ({x,y,z}), slope_limit (0..90 degrees), step_offset (>= 0), "
        "skin_width (>= 0), editor_path (Unity.exe). Only the fields you send are touched; the "
        "rest keeps the value it had. Out-of-range values are rejected BEFORE Unity is launched. "
        "A missing GameObject answers NOT_FOUND and lists the objects that DO exist. Unity "
        "statuses: ok, NOT_FOUND, ASSET_NOT_FOUND, COMPONENT_FAILED, READBACK_FAILED, "
        "SAVE_FAILED, ERROR. The answer contains the read-back value BEFORE (null-ish zeros when "
        "the component had to be added) and AFTER the change, plus component_added. Close the "
        "Unity Editor first (HandleProjectAlreadyOpen)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "asset_path": {
                "type": "string",
                "description": "Path of the .unity scene or .prefab inside Assets/ (e.g. Assets/Scenes/SampleScene.unity).",
            },
            "target": {
                "type": "string",
                "description": "Exact m_Name of the GameObject (e.g. Player).",
            },
            "radius": {
                "type": "number",
                "description": "Optional CharacterController.radius (> 0).",
            },
            "height": {
                "type": "number",
                "description": "Optional CharacterController.height (> 0).",
            },
            "center": {
                "type": "object",
                "description": "Optional CharacterController.center as {x, y, z}.",
            },
            "slope_limit": {
                "type": "number",
                "description": "Optional CharacterController.slopeLimit in degrees (0..90).",
            },
            "step_offset": {
                "type": "number",
                "description": "Optional CharacterController.stepOffset (>= 0).",
            },
            "skin_width": {
                "type": "number",
                "description": "Optional CharacterController.skinWidth (>= 0).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["asset_path", "target"],
    }

    def _parse_fields(self, arguments: Dict[str, Any], context: Dict[str, Any]):
        parsed: Dict[str, Any] = {"flags": [], "center": (0.0, 0.0, 0.0)}
        allowed = ("radius", "height", "center", "slope_limit", "step_offset", "skin_width")
        for key in arguments:
            if key in ("asset_path", "target", "game_object", "editor_path"):
                continue
            if key not in allowed:
                return None, self._error(
                    f"Argumen '{key}' tidak dikenal untuk {self._short_name} — pakai salah satu "
                    f"dari: {', '.join(allowed)}.",
                    **context,
                )

        for key in ("radius", "height"):
            failure = self._number_field(
                arguments.get(key), key, parsed, context, strictly_positive=True
            )
            if failure is not None:
                return None, failure
        for key in ("step_offset", "skin_width"):
            failure = self._number_field(
                arguments.get(key), key, parsed, context, minimum=0.0
            )
            if failure is not None:
                return None, failure
        failure = self._number_field(
            arguments.get("slope_limit"),
            "slope_limit",
            parsed,
            context,
            minimum=0.0,
            maximum=90.0,
        )
        if failure is not None:
            return None, failure

        center_raw = arguments.get("center")
        if center_raw is not None:
            vector, failure = _parse_vector(center_raw, key="center", default=0.0)
            if failure:
                return None, self._error(f"Argumen tidak valid: {failure}", **context)
            parsed["center"] = vector
            parsed["flags"].append("center")
        return parsed, None

    def _verify(self, spec: Dict[str, Any], result: Dict[str, Any]) -> List[str]:
        problems: List[str] = []
        flags = spec.get("flags") or []
        for key in ("radius", "height", "slope_limit", "step_offset", "skin_width"):
            if key not in flags:
                continue
            now = _set_as_number(result.get(key))
            wanted = float(spec[key])
            if now is None or abs(now - wanted) > COMPONENT_VALUE_TOLERANCE:
                problems.append(
                    f"CharacterController.{key} terbaca {result.get(key)!r}, bukan {wanted!r}"
                )
        if "center" in flags:
            center = spec.get("center") or (0.0, 0.0, 0.0)
            for axis, position in (("x", 0), ("y", 1), ("z", 2)):
                now = _set_as_number(result.get(f"center_{axis}"))
                wanted = float(center[position])
                if now is None or abs(now - wanted) > COMPONENT_VALUE_TOLERANCE:
                    problems.append(
                        f"CharacterController.center.{axis} terbaca "
                        f"{result.get(f'center_{axis}')!r}, bukan {wanted!r}"
                    )
        return problems


class NavMeshAgentSetTool(_ComponentSetTool):
    name = NAMESPACE + "navmesh_agent_set"
    kind = "navmesh_agent"
    component_type = "NavMeshAgent"
    field_help = (
        "radius, height, speed, angular_speed, acceleration, stopping_distance"
    )
    readback_numeric = (
        "radius",
        "height",
        "speed",
        "angular_speed",
        "acceleration",
        "stopping_distance",
    )
    description = (
        "Attach or configure a NavMeshAgent on a GameObject living in a Unity scene (.unity) or "
        "a prefab (.prefab) by driving the installed Unity Editor from the command line: a "
        "temporary Assets/Editor/AetherTools_ComponentSet.cs script is written "
        "(EditorSceneManager.OpenScene OR PrefabUtility.LoadPrefabContents -> GameObject.Find / "
        "deep child search -> GetComponent<NavMeshAgent>() ?? AddComponent<NavMeshAgent>() -> "
        "apply only the fields you send -> SaveScene / SaveAsPrefabAsset) and the component is "
        "read back. Args: asset_path (.unity or .prefab inside Assets/), target (exact "
        "GameObject name), and any of radius (>= 0), height (>= 0), speed (>= 0), angular_speed "
        "(>= 0), acceleration (>= 0), stopping_distance (>= 0), editor_path (Unity.exe). Only "
        "the fields you send are touched; the rest keeps the value it had. Negative values are "
        "rejected BEFORE Unity is launched. A missing GameObject answers NOT_FOUND and lists the "
        "objects that DO exist. Unity statuses: ok, NOT_FOUND, ASSET_NOT_FOUND, "
        "COMPONENT_FAILED, READBACK_FAILED, SAVE_FAILED, ERROR. The answer contains the "
        "read-back value BEFORE and AFTER the change, plus component_added. Close the Unity "
        "Editor first (HandleProjectAlreadyOpen)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "asset_path": {
                "type": "string",
                "description": "Path of the .unity scene or .prefab inside Assets/ (e.g. Assets/Scenes/SampleScene.unity).",
            },
            "target": {
                "type": "string",
                "description": "Exact m_Name of the GameObject (e.g. Enemy).",
            },
            "radius": {
                "type": "number",
                "description": "Optional NavMeshAgent.radius (>= 0).",
            },
            "height": {
                "type": "number",
                "description": "Optional NavMeshAgent.height (>= 0).",
            },
            "speed": {
                "type": "number",
                "description": "Optional NavMeshAgent.speed (>= 0).",
            },
            "angular_speed": {
                "type": "number",
                "description": "Optional NavMeshAgent.angularSpeed in degrees/second (>= 0).",
            },
            "acceleration": {
                "type": "number",
                "description": "Optional NavMeshAgent.acceleration (>= 0).",
            },
            "stopping_distance": {
                "type": "number",
                "description": "Optional NavMeshAgent.stoppingDistance (>= 0).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["asset_path", "target"],
    }

    def _parse_fields(self, arguments: Dict[str, Any], context: Dict[str, Any]):
        parsed: Dict[str, Any] = {"flags": []}
        allowed = (
            "radius",
            "height",
            "speed",
            "angular_speed",
            "acceleration",
            "stopping_distance",
        )
        for key in arguments:
            if key in ("asset_path", "target", "game_object", "editor_path"):
                continue
            if key not in allowed:
                return None, self._error(
                    f"Argumen '{key}' tidak dikenal untuk {self._short_name} — pakai salah satu "
                    f"dari: {', '.join(allowed)}.",
                    **context,
                )
        for key in allowed:
            failure = self._number_field(arguments.get(key), key, parsed, context, minimum=0.0)
            if failure is not None:
                return None, failure
        return parsed, None

    def _verify(self, spec: Dict[str, Any], result: Dict[str, Any]) -> List[str]:
        problems: List[str] = []
        flags = spec.get("flags") or []
        for key in (
            "radius",
            "height",
            "speed",
            "angular_speed",
            "acceleration",
            "stopping_distance",
        ):
            if key not in flags:
                continue
            now = _set_as_number(result.get(key))
            wanted = float(spec[key])
            if now is None or abs(now - wanted) > COMPONENT_VALUE_TOLERANCE:
                problems.append(
                    f"NavMeshAgent.{key} terbaca {result.get(key)!r}, bukan {wanted!r}"
                )
        return problems


def build_camera_set_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the write tool ``unity3d.coder.camera_set``."""
    if root is not None:
        set_injected_root(root)
    return CameraSetTool(service, root=root)


def build_character_controller_set_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the write tool ``unity3d.coder.character_controller_set``."""
    if root is not None:
        set_injected_root(root)
    return CharacterControllerSetTool(service, root=root)


def build_navmesh_agent_set_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the write tool ``unity3d.coder.navmesh_agent_set``."""
    if root is not None:
        set_injected_root(root)
    return NavMeshAgentSetTool(service, root=root)
