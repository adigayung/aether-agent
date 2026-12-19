"""Unity3dCoder tool layer - tool LODGroup + AnimatorController BARU (additive).

Dua tool write tambahan (pasangan ``blender.coder.lod_create`` dan
``unity3d.coder.animator_set``):

* ``unity3d.coder.lod_group_set``  — pasang/konfigurasi ``LODGroup`` pada
  GameObject di scene ATAU prefab (LOD0/LOD1/LOD2, transition per level).
* ``unity3d.coder.animator_create`` — bikin AnimatorController BARU dari clip
  animasi yang sudah ada di project (state per clip, state default,
  parameter, transisi sederhana), lalu pasang ke object bila diminta.

Pola persis tool lama (``physics_set`` / ``animator_set``): script sementara
di ``Assets/Editor/AetherTools_*.cs`` -> Unity batchmode
(-batchmode -nographics -quit -projectPath <workspace> -executeMethod ...)
-> script + ``.meta`` dihapus lagi. Unity TIDAK pernah jalan di root AETHER
(guard ``_unity_launch_block_reason`` tetap berlaku lewat ``_run_unity_cli``).

Helper bersama dipakai ulang dari scene_tools.py (``_verbatim``, ``_cs_float``,
``NAMESPACE``, ``set_injected_root``, ``_asset_guid``) dan prefab_tools.py
(``_UnityCliAssetTool``) — tidak diduplikasi.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from agent_ai.tools.base import BaseTool, ToolValidationError  # noqa: F401

__all__ = [
    "LodGroupSetTool",
    "AnimatorCreateTool",
    "build_lod_group_set_tool",
    "build_animator_create_tool",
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
        _asset_guid,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    _st = _load_sibling("scene_tools")
    NAMESPACE = _st.NAMESPACE
    set_injected_root = _st.set_injected_root
    _verbatim = _st._verbatim
    _cs_float = _st._cs_float
    _asset_guid = _st._asset_guid

try:  # helper asset dipakai ulang dari prefab_tools.py (tidak diduplikasi)
    from prefab_tools import _UnityCliAssetTool  # noqa: E402,F401
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    _UnityCliAssetTool = getattr(_load_sibling("prefab_tools"), "_UnityCliAssetTool")


try:  # guard Unity-lock dipakai ulang dari set_tools.py (tidak diduplikasi)
    from set_tools import _unity_lock_message  # noqa: E402,F401
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    _unity_lock_message = getattr(_load_sibling("set_tools"), "_unity_lock_message")


def _cs_string_array(values: List[str]) -> str:
    """``"a", "b"`` untuk inisialisasi ``new string[] { ... }`` C#."""
    try:
        from scene_tools import _cs_literal
    except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
        _cs_literal = getattr(_load_sibling("scene_tools"), "_cs_literal")

    return ", ".join(_cs_literal(value) for value in values)


def _cs_float_array(values: List[float]) -> str:
    """``0.1f, 0.5f`` untuk inisialisasi ``new float[] { ... }`` C#."""
    return ", ".join(_cs_float(value) for value in values)


def _as_number(value: Any) -> Optional[float]:
    """Best-effort angka dari hasil JSON Unity (None bila bukan angka)."""
    try:
        if value is None:
            return None
        return float(value)
    except Exception:  # noqa: BLE001 - bukan angka
        return None


def _unq(value: Any) -> str:
    """String hasil ``Uri.EscapeDataString`` Unity di-unquote ('' bila None)."""
    try:
        from urllib.parse import unquote

        text = unquote(str(value or ""))
    except Exception:  # pragma: no cover - best effort
        text = str(value or "")
    return text


# ---------------------------------------------------------------------------
# 32. lod_group_set (WRITE: LODGroup LOD0/LOD1/LOD2 di scene ATAU prefab)
# ---------------------------------------------------------------------------
_LOD_GROUP_SET_SCRIPT_NAME = "AetherTools_LodGroupSet.cs"
_LOD_GROUP_SET_METHOD = "AetherTools_LodGroupSet.SetLodGroup"
_LOD_GROUP_SET_TIMEOUT = 180

#: Suffix asset yang diterima ``lod_group_set`` (scene .unity atau prefab .prefab).
LOD_TARGET_SUFFIXES = (".unity", ".prefab")

#: Default transition height per jumlah level (persentase). Nilai WAJIB MENURUN
#: (LOD0 paling tinggi) karena ``LODGroup.SetLODs`` Unity menolak array yang
#: tidak terurut menurun. Meniru default wizard LOD Unity (60/30/10).
_DEFAULT_LOD_THRESHOLDS = {
    2: [60.0, 30.0],
    3: [60.0, 30.0, 10.0],
    4: [60.0, 40.0, 20.0, 10.0],
}

_LOD_GROUP_SET_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.lod_group_set (deleted again).
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_LodGroupSet
{
    private const string ResultPath = @"__RESULT__";
    private const string AssetPath = @"__ASSET__";
    private const bool IsPrefab = __IS_PREFAB__;
    private const string ObjectName = @"__OBJECT__";
    private static readonly string Quote = ((char)34).ToString();

    private static readonly string[] LevelNames = new string[] { __LEVEL_NAMES__ };
    private static readonly float[] LevelThresholds = new float[] { __LEVEL_THRESHOLDS__ };
    private static readonly string[][] LevelRenderers = new string[][]
    {
__LEVEL_RENDERERS__
    };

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

    private static List<string> RendererNames(GameObject go)
    {
        List<string> names = new List<string>();
        if (go == null) { return names; }
        Renderer[] renderers = go.GetComponentsInChildren<Renderer>(true);
        foreach (Renderer renderer in renderers)
        {
            if (renderer == null) { continue; }
            if (renderer is LODGroup) { continue; }
            names.Add(renderer.gameObject.name);
        }
        return names;
    }

    private static string RenderersJson(LODGroup group)
    {
        List<string> items = new List<string>();
        if (group == null) { return "[]"; }
        LOD[] lods = group.GetLODs();
        for (int i = 0; i < lods.Length; i++)
        {
            List<string> names = new List<string>();
            if (lods[i].renderers != null)
            {
                foreach (Renderer renderer in lods[i].renderers)
                {
                    if (renderer == null) { continue; }
                    names.Add("{" + Field("name", Esc(renderer.gameObject.name)) + "}");
                }
            }
            List<string> fields = new List<string>();
            fields.Add(IntField("level", i));
            fields.Add(NumberField("transition", lods[i].screenRelativeTransitionHeight * 100f));
            fields.Add(Raw("renderers", "[" + string.Join(", ", names.ToArray()) + "]"));
            items.Add("{" + string.Join(", ", fields) + "}");
        }
        return "[" + string.Join(", ", items.ToArray()) + "]";
    }

    private static string Raw(string key, string json)
    {
        return Quote + key + Quote + ": " + json;
    }

    public static void SetLodGroup()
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
                        Field("asset", Esc(AssetPath))));
                    return;
                }
                target = ObjectName == "" ? prefabRoot : FindDeep(prefabRoot, ObjectName);
            }
            else
            {
                scene = EditorSceneManager.OpenScene(AssetPath, OpenSceneMode.Single);
                target = GameObject.Find(ObjectName);
                if (target == null)
                {
                    GameObject[] all = UnityEngine.Object.FindObjectsOfType<GameObject>(true);
                    foreach (GameObject candidate in all)
                    {
                        if (candidate != null && candidate.name == ObjectName && candidate.transform.root == candidate.transform)
                        {
                            target = candidate;
                            break;
                        }
                    }
                }
            }
            if (target == null)
            {
                WriteResult(Payload(
                    Field("status", "NOT_FOUND"),
                    Field("game_object", Esc(ObjectName)),
                    Field("asset", Esc(AssetPath))));
                if (prefabRoot != null) { PrefabUtility.UnloadPrefabContents(prefabRoot); }
                return;
            }

            List<string> available = RendererNames(target);

            List<Renderer[]> levelRenderers = new List<Renderer[]>();
            List<string> missing = new List<string>();
            for (int level = 0; level < LevelNames.Length; level++)
            {
                string[] wanted = level < LevelRenderers.Length ? LevelRenderers[level] : new string[0];
                List<Renderer> levelFound = new List<Renderer>();
                foreach (string name in wanted)
                {
                    Renderer renderer = FindRendererByName(target, name);
                    if (renderer == null)
                    {
                        missing.Add(name);
                        continue;
                    }
                    levelFound.Add(renderer);
                }
                levelRenderers.Add(levelFound.ToArray());
            }
            if (missing.Count > 0)
            {
                WriteResult(Payload(
                    Field("status", "RENDERER_NOT_FOUND"),
                    Field("game_object", Esc(ObjectName)),
                    Field("asset", Esc(AssetPath)),
                    Field("missing", Esc(string.Join(", ", missing.ToArray()))),
                    Field("available", Esc(string.Join(", ", available.ToArray()))),
                    Field("available_count", available.Count.ToString(CultureInfo.InvariantCulture))));
                if (prefabRoot != null) { PrefabUtility.UnloadPrefabContents(prefabRoot); }
                return;
            }

            LODGroup group = target.GetComponent<LODGroup>();
            bool added = false;
            if (group == null)
            {
                group = target.AddComponent<LODGroup>();
                added = true;
            }
            if (group == null)
            {
                WriteResult(Payload(
                    Field("status", "COMPONENT_FAILED"),
                    Field("game_object", Esc(ObjectName))));
                if (prefabRoot != null) { PrefabUtility.UnloadPrefabContents(prefabRoot); }
                return;
            }

            List<LOD> lods = new List<LOD>();
            for (int level = 0; level < LevelNames.Length; level++)
            {
                Renderer[] renderers = levelRenderers[level];
                float transition = level < LevelThresholds.Length ? LevelThresholds[level] : 100f;
                lods.Add(new LOD(Mathf.Clamp01(transition / 100f), renderers));
            }
            group.SetLODs(lods.ToArray());

            // Unity menolak array LOD yang transisinya tidak menurun (SetLODs diam-diam
            // tidak mengubah apa pun). Laporkan sebagai error yang jelas, bukan "ok" palsu.
            if (group.lodCount != LevelNames.Length)
            {
                WriteResult(Payload(
                    Field("status", "LODS_REJECTED"),
                    Field("game_object", Esc(ObjectName)),
                    Field("asset", Esc(AssetPath)),
                    IntField("level_count", group.lodCount),
                    IntField("level_requested", LevelNames.Length)));
                if (prefabRoot != null) { PrefabUtility.UnloadPrefabContents(prefabRoot); }
                return;
            }

            if (IsPrefab)
            {
                PrefabUtility.SaveAsPrefabAsset(prefabRoot, AssetPath);
                PrefabUtility.UnloadPrefabContents(prefabRoot);
                prefabRoot = null;
            }
            else
            {
                EditorSceneManager.MarkSceneDirty(scene);
                bool saved = EditorSceneManager.SaveScene(scene);
                AssetDatabase.SaveAssets();
                if (!saved)
                {
                    WriteResult(Payload(
                        Field("status", "SAVE_FAILED"),
                        Field("asset", Esc(AssetPath))));
                    return;
                }
            }
            AssetDatabase.Refresh();

            string fileId = "";
            int levelCount = 0;
            string renderersJson = "[]";
            if (IsPrefab)
            {
                GameObject savedPrefab = AssetDatabase.LoadAssetAtPath<GameObject>(AssetPath);
                if (savedPrefab != null)
                {
                    GameObject savedTarget = ObjectName == "" ? savedPrefab : FindDeep(savedPrefab, ObjectName);
                    if (savedTarget != null)
                    {
                        fileId = ObjectFileId(savedTarget);
                        LODGroup savedGroup = savedTarget.GetComponent<LODGroup>();
                        if (savedGroup != null)
                        {
                            levelCount = savedGroup.lodCount;
                            renderersJson = RenderersJson(savedGroup);
                        }
                    }
                }
            }
            else
            {
                fileId = ObjectFileId(target);
                levelCount = group.lodCount;
                renderersJson = RenderersJson(group);
            }

            WriteResult(Payload(
                Field("status", "ok"),
                Field("asset", Esc(AssetPath)),
                Field("game_object", Esc(ObjectName)),
                Field("file_id", Esc(fileId)),
                IntField("level_count", levelCount),
                BoolField("component_added", added),
                Raw("levels", renderersJson),
                BoolField("saved", true)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
            if (prefabRoot != null) { PrefabUtility.UnloadPrefabContents(prefabRoot); }
        }
    }

    private static Renderer FindRendererByName(GameObject go, string name)
    {
        if (go == null) { return null; }
        Renderer[] renderers = go.GetComponentsInChildren<Renderer>(true);
        foreach (Renderer renderer in renderers)
        {
            if (renderer == null) { continue; }
            if (renderer is LODGroup) { continue; }
            if (renderer.gameObject.name == name) { return renderer; }
        }
        return null;
    }
}
'''


def _build_lod_group_set_script(
    result_path: str, asset_arg: str, is_prefab: bool, go_name: str, levels: List[Dict[str, Any]]
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_LodGroupSet.cs``."""
    renderer_rows: List[str] = []
    for level in levels:
        row_items = _cs_string_array([str(name) for name in level.get("renderers") or []])
        renderer_rows.append("        new string[] { " + row_items + " }")
    renderer_block = ",\n".join(renderer_rows) if renderer_rows else "        new string[0]"
    return (
        _LOD_GROUP_SET_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__ASSET__", _verbatim(asset_arg))
        .replace("__IS_PREFAB__", "true" if is_prefab else "false")
        .replace("__OBJECT__", _verbatim(go_name))
        .replace(
            "__LEVEL_NAMES__",
            _cs_string_array([str(level.get("name") or "") for level in levels]),
        )
        .replace(
            "__LEVEL_THRESHOLDS__",
            _cs_float_array([float(level.get("threshold", 100.0)) for level in levels]),
        )
        .replace("__LEVEL_RENDERERS__", renderer_block)
    )


class LodGroupSetTool(_UnityCliAssetTool):
    name = NAMESPACE + "lod_group_set"
    description = (
        "Attach/configure a LODGroup on a GameObject living in a Unity scene (.unity) or a "
        "prefab (.prefab) by driving the installed Unity Editor from the command line: a "
        "temporary Assets/Editor/AetherTools_LodGroupSet.cs script is written "
        "(EditorSceneManager.OpenScene OR PrefabUtility.LoadPrefabContents -> "
        "GameObject.Find / deep child search -> GetComponent<LODGroup>() ?? AddComponent<LODGroup>() "
        "-> renderer lookup under the object -> group.SetLODs(new LOD[] {LOD0, LOD1, LOD2}) -> "
        "SaveScene / SaveAsPrefabAsset) and the LODGroup is read back (level count + renderer per "
        "level + transition %). Unity runs in batchmode (-batchmode -nographics -quit -projectPath "
        "<workspace> -executeMethod AetherTools_LodGroupSet.SetLodGroup -logFile <temp log>, 180s "
        "timeout) and the script plus its .meta are removed again afterwards. Pair of "
        "blender.coder.lod_create (mesh levels) + this tool (wiring in Unity). Args: asset_path "
        "(.unity or .prefab inside Assets/), target (exact GameObject name inside that asset; "
        "empty = prefab root), lods (array of {renderers: [GameObject names that hold the "
        "Renderer], transition: screen-height % where this level switches, optional}), optional "
        "editor_path (Unity.exe). Transitions MUST DECREASE from LOD0 to the last level "
        "(Unity LODGroup requirement); defaults: 2 levels -> 60/30, 3 levels -> 60/30/10, "
        "4 levels -> 60/40/20/10. "
        "A renderer name that is not found under the target aborts with RENDERER_NOT_FOUND listing "
        "the renderers that DO exist. Unity statuses: ok, NOT_FOUND, ASSET_NOT_FOUND, "
        "RENDERER_NOT_FOUND, COMPONENT_FAILED, LODS_REJECTED, SAVE_FAILED, ERROR. Afterwards the LODGroup level "
        "count and the renderers per level are read back and compared with the request. Close the "
        "Unity Editor first (HandleProjectAlreadyOpen)."
    )
    script_name = _LOD_GROUP_SET_SCRIPT_NAME
    execute_method = _LOD_GROUP_SET_METHOD
    cli_timeout = _LOD_GROUP_SET_TIMEOUT
    log_name = "unity_lod_group_set.log"
    temp_prefix = "aether_lod_group_set_"
    asset_suffix = ".unity"
    input_schema = {
        "type": "object",
        "properties": {
            "asset_path": {
                "type": "string",
                "description": (
                    "Path of the .unity scene or .prefab inside Assets/ "
                    "(e.g. Assets/Scenes/SampleScene.unity)."
                ),
            },
            "target": {
                "type": "string",
                "description": (
                    "Exact m_Name of the GameObject that owns the LODGroup (e.g. Pohon_LOD). "
                    "Empty = root of the .prefab."
                ),
            },
            "lods": {
                "type": "array",
                "description": (
                    "LOD levels, ordered LOD0, LOD1, LOD2 (last one is the Culled level): each "
                    "item is {renderers: ['Name1', 'Name2'], transition: 60}. 'renderers' are the "
                    "names of the GameObjects holding the Renderer components. 'transition' is "
                    "optional (percent of screen height where this level becomes active; MUST "
                    "DECREASE from LOD0 to the last level — default 60/30 for 2 levels, "
                    "60/30/10 for 3, 60/40/20/10 for 4)."
                ),
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["asset_path", "target", "lods"],
    }

    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any], go_name: str) -> str:
        if status == "NOT_FOUND":
            return (
                f"GameObject '{go_name}' tidak ditemukan di asset (status Unity: NOT_FOUND)."
            )
        if status == "ASSET_NOT_FOUND":
            return (
                f"Asset '{_unq(result.get('asset'))}' tidak bisa dibuka Unity "
                "(status Unity: ASSET_NOT_FOUND)."
            )
        if status == "RENDERER_NOT_FOUND":
            missing = _unq(result.get("missing"))
            available = _unq(result.get("available"))
            return (
                f"Renderer tidak ditemukan di GameObject '{go_name}': {missing or '?'} — "
                f"renderer yang ada di bawah object ini: {available or '(tidak ada)'} "
                "(status Unity: RENDERER_NOT_FOUND)."
            )
        if status == "COMPONENT_FAILED":
            return (
                f"Unity gagal menambahkan LODGroup ke '{go_name}' "
                "(status Unity: COMPONENT_FAILED)."
            )
        if status == "SAVE_FAILED":
            return (
                f"Unity gagal menyimpan asset '{_unq(result.get('asset'))}' "
                "(status Unity: SAVE_FAILED)."
            )
        if status == "LODS_REJECTED":
            return (
                f"Unity menolak konfigurasi LOD ({_unq(result.get('level_count'))} level tetap, "
                f"diminta {_unq(result.get('level_requested'))}) — pastikan transition tiap "
                "level MENURUN dari LOD0 ke level terakhir (status Unity: LODS_REJECTED)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{_unq(result.get('reason')) or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    # -- argument parsing -------------------------------------------------
    def _parse_lods(
        self, raw: Any, context: Dict[str, Any]
    ) -> "Tuple[Optional[List[Dict[str, Any]]], Optional[Dict[str, Any]]]":
        """Validasi ``lods`` -> daftar level {name, renderers, threshold}."""
        if not isinstance(raw, list) or not raw:
            return None, self._error(
                "Argumen 'lods' wajib berupa array tidak kosong (mis. "
                "[{renderers: ['Pohon_LOD0'], transition: 60}]).",
                **context,
            )
        levels: List[Dict[str, Any]] = []
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                return None, self._error(
                    f"lods[{index}] wajib berupa object {{renderers: [...], transition: <persen>}}.",
                    **context,
                )
            renderer_raw = item.get("renderers")
            if renderer_raw is None:
                return None, self._error(
                    f"lods[{index}].renderers wajib diisi.",
                    **context,
                )
            if not isinstance(renderer_raw, list) or not renderer_raw:
                return None, self._error(
                    f"lods[{index}].renderers wajib berupa array nama GameObject yang memegang "
                    "Renderer-nya (minimal satu per level; level Culled tetap isi nama object-nya).",
                    **context,
                )
            renderers: List[str] = []
            for name in renderer_raw:
                text = str(name).strip() if name is not None else ""
                if not text:
                    return None, self._error(
                        f"lods[{index}].renderers tidak boleh berisi nama kosong.", **context
                    )
                renderers.append(text)
            threshold: Optional[float] = None
            transition_raw = item.get("transition")
            if transition_raw is not None and transition_raw != "":
                threshold = _as_number(transition_raw)
                if threshold is None:
                    return None, self._error(
                        f"lods[{index}].transition harus berupa angka (persen tinggi layar), "
                        f"dapat: {transition_raw!r}.",
                        **context,
                    )
                if not 0.0 < threshold <= 100.0:
                    return None, self._error(
                        f"lods[{index}].transition harus di rentang (0, 100] persen, "
                        f"dapat: {threshold!r}.",
                        **context,
                    )
            levels.append(
                {
                    "name": "LOD{0}".format(index),
                    "renderers": renderers,
                    "threshold": float(threshold) if threshold is not None else None,
                }
            )
        # Default transisi mengikuti wizard LOD Unity, hanya untuk level kosong.
        defaults = _DEFAULT_LOD_THRESHOLDS.get(len(levels))
        if defaults is None:
            return None, self._error(
                f"Jumlah level LOD ({len(levels)}) tidak didukung — pakai 2, 3, atau 4 level "
                "(termasuk level Culled).",
                **context,
            )
        for level, fallback in zip(levels, defaults):
            if level["threshold"] is None:
                level["threshold"] = float(fallback)
        # Unity LODGroup.SetLODs menolak transisi yang tidak menurun (LOD0 harus
        # paling tinggi / paling detail). Cek di sini supaya error-nya jelas.
        for index in range(1, len(levels)):
            previous = float(levels[index - 1]["threshold"])
            current = float(levels[index]["threshold"])
            if current >= previous:
                return None, self._error(
                    f"lods[{index}].transition ({current}) harus LEBIH KECIL dari "
                    f"lods[{index - 1}].transition ({previous}) — Unity LODGroup butuh "
                    "transisi menurun (LOD0 paling tinggi / paling detail).",
                    **context,
                )
        return levels, None

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        asset = self._resolve(arguments.get("asset_path"), argument="asset_path")
        raw_target = arguments.get("target")
        if not isinstance(raw_target, str):
            raise ToolValidationError(
                f"Tool '{self.name}' membutuhkan argumen 'target' berupa string "
                "(nama GameObject; '' berarti root prefab)."
            )
        go_name = raw_target.strip()
        context: Dict[str, Any] = {
            "asset": asset.as_posix(),
            "game_object": go_name,
        }

        is_prefab = asset.suffix.lower() == ".prefab"
        if asset.suffix.lower() not in LOD_TARGET_SUFFIXES:
            return self._error(
                f"File '{asset.name}' bukan scene .unity atau prefab .prefab — "
                f"{self._short_name} hanya menerima {'/'.join(LOD_TARGET_SUFFIXES)}.",
                **context,
            )
        reason = self._deny_reason(asset)
        if reason:
            return self._error(reason, **context)
        if not asset.is_file():
            return self._error(f"Asset tidak ditemukan: {asset.as_posix()}", **context)

        levels, failure_payload = self._parse_lods(arguments.get("lods"), context)
        if failure_payload is not None or levels is None:
            return failure_payload

        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload
        lock_reason = _unity_lock_message(self.bound_root)
        if lock_reason:
            return self._error(lock_reason, **context)

        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_lod_group_set_script(
                str(result_path),
                self._asset_arg(asset),
                is_prefab,
                go_name,
                levels,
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
        level_count = int(_as_number(result.get("level_count")) or 0)
        if level_count != len(levels):
            problems.append(
                f"Jumlah level LODGroup terbaca {level_count}, bukan {len(levels)}"
            )
        for index, level in enumerate(levels):
            wanted = sorted(level.get("renderers") or [])
            actual_rows = (result.get("levels") or [])
            if isinstance(actual_rows, list) and index < len(actual_rows):
                row = actual_rows[index] if isinstance(actual_rows[index], dict) else {}
                actual_names = sorted(
                    _unq(item.get("name")) for item in (row.get("renderers") or []) if isinstance(item, dict)
                )
                if actual_names != wanted:
                    problems.append(
                        f"LOD{index} renderers terbaca {actual_names!r}, bukan {wanted!r}"
                    )
        file_id = _unq(result.get("file_id"))
        if problems:
            return self._error(
                "Verifikasi lod_group_set gagal: " + "; ".join(problems),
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
            "game_object": go_name,
            "file_id": file_id,
            "level_count": level_count,
            "levels": [
                {
                    "level": index,
                    "name": "LOD{0}".format(index),
                    "renderers": list(level.get("renderers") or []),
                    "transition": float(level.get("threshold") or 0.0),
                }
                for index, level in enumerate(levels)
            ],
            "component_added": bool(result.get("component_added")),
            "lod_verified": True,
            "asset_verified": True,
            "unity_status": status,
            "unity_result": result,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


def build_lod_group_set_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 32nd (write) Unity tool: ``unity3d.coder.lod_group_set``."""
    if root is not None:
        set_injected_root(root)
    return LodGroupSetTool(service, root=root)


# ---------------------------------------------------------------------------
# 33. animator_create (WRITE: AnimatorController BARU dari clip yang ada)
# ---------------------------------------------------------------------------
_ANIMATOR_CREATE_SCRIPT_NAME = "AetherTools_AnimatorCreate.cs"
_ANIMATOR_CREATE_METHOD = "AetherTools_AnimatorCreate.CreateController"
_ANIMATOR_CREATE_TIMEOUT = 180

#: Format transisi sederhana: "state_asal>state_tujuan:parameter".
_TRANSITION_RE = re.compile(r"^\s*(.+?)\s*>\s*(.+?)\s*(?::\s*(.+?)\s*)?$")

_ANIMATOR_CREATE_SCRIPT_TEMPLATE = r'''// Temporary script generated by AETHER unity3d.coder.animator_create (deleted again).
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.Animations;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_AnimatorCreate
{
    private const string ResultPath = @"__RESULT__";
    private const string ControllerPath = @"__CONTROLLER__";
    private const bool AllowOverwrite = __ALLOW_OVERWRITE__;
    private const string ScenePath = @"__SCENE__";
    private const string TargetName = @"__TARGET__";
    private static readonly string Quote = ((char)34).ToString();

    private static readonly string[] ClipPaths = new string[] { __CLIP_PATHS__ };
    private static readonly string[] ClipNames = new string[] { __CLIP_NAMES__ };
    private static readonly string[] StateNames = new string[] { __STATE_NAMES__ };
    private static readonly string[] ParamNames = new string[] { __PARAM_NAMES__ };
    private static readonly string[] ParamTypes = new string[] { __PARAM_TYPES__ };
    private static readonly string[] TransFrom = new string[] { __TRANS_FROM__ };
    private static readonly string[] TransTo = new string[] { __TRANS_TO__ };
    private static readonly string[] TransParam = new string[] { __TRANS_PARAM__ };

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
        return "[" + string.Join(", ", items.ToArray()) + "]";
    }

    private static AnimatorControllerParameterType ParamType(string raw)
    {
        if (raw == "Int") { return AnimatorControllerParameterType.Int; }
        if (raw == "Bool") { return AnimatorControllerParameterType.Bool; }
        if (raw == "Trigger") { return AnimatorControllerParameterType.Trigger; }
        return AnimatorControllerParameterType.Float;
    }

    private static string ClipListJson()
    {
        List<string> items = new List<string>();
        string[] guids = AssetDatabase.FindAssets("t:AnimationClip");
        foreach (string guid in guids)
        {
            string path = AssetDatabase.GUIDToAssetPath(guid);
            if (string.IsNullOrEmpty(path)) { continue; }
            AnimationClip clip = AssetDatabase.LoadAssetAtPath<AnimationClip>(path);
            if (clip == null) { continue; }
            items.Add(Field("name", Esc(clip.name)));
        }
        return JsonArray(items);
    }

    private static AnimationClip ClipAt(string path, string clipName)
    {
        if (string.IsNullOrEmpty(path)) { return null; }
        UnityEngine.Object[] objects = AssetDatabase.LoadAllAssetsAtPath(path);
        if (objects == null) { return null; }
        AnimationClip first = null;
        foreach (UnityEngine.Object item in objects)
        {
            AnimationClip clip = item as AnimationClip;
            if (clip == null) { continue; }
            if (first == null) { first = clip; }
            if (clipName != "" && clip.name == clipName) { return clip; }
        }
        if (clipName == "") { return first; }
        return null;
    }

    private static string StatesJson(AnimatorStateMachine machine)
    {
        List<string> items = new List<string>();
        if (machine == null) { return "[]"; }
        foreach (ChildAnimatorState child in machine.states)
        {
            if (child.state == null) { continue; }
            List<string> fields = new List<string>();
            fields.Add(Field("name", Esc(child.state.name)));
            fields.Add(Field("motion", Esc(child.state.motion != null ? child.state.motion.name : "")));
            fields.Add(BoolField("is_default", machine.defaultState == child.state));
            items.Add("{" + string.Join(", ", fields) + "}");
        }
        return JsonArray(items);
    }

    public static void CreateController()
    {
        try
        {
            if (!AllowOverwrite && System.IO.File.Exists(ControllerPath))
            {
                WriteResult(Payload(
                    Field("status", "CONTROLLER_EXISTS"),
                    Field("controller", Esc(ControllerPath))));
                return;
            }

            List<string> available = new List<string>();
            for (int i = 0; i < ClipPaths.Length; i++)
            {
                string clipName = i < ClipNames.Length ? ClipNames[i] : "";
                AnimationClip clip = ClipAt(ClipPaths[i], clipName);
                if (clip == null)
                {
                    string[] guids = AssetDatabase.FindAssets("t:AnimationClip");
                    foreach (string guid in guids)
                    {
                        string path = AssetDatabase.GUIDToAssetPath(guid);
                        if (string.IsNullOrEmpty(path)) { continue; }
                        UnityEngine.Object[] objects = AssetDatabase.LoadAllAssetsAtPath(path);
                        if (objects == null) { continue; }
                        foreach (UnityEngine.Object item in objects)
                        {
                            AnimationClip candidate = item as AnimationClip;
                            if (candidate == null) { continue; }
                            if (!available.Contains(candidate.name)) { available.Add(candidate.name); }
                        }
                    }
                    WriteResult(Payload(
                        Field("status", "CLIP_NOT_FOUND"),
                        Field("controller", Esc(ControllerPath)),
                        Field("clip_path", Esc(ClipPaths[i])),
                        Field("available", Esc(string.Join(", ", available.ToArray()))),
                        IntField("available_count", available.Count)));
                    return;
                }
            }

            AnimatorController controller = AnimatorController.CreateAnimatorControllerAtPath(ControllerPath);
            if (controller == null)
            {
                WriteResult(Payload(
                    Field("status", "CREATE_FAILED"),
                    Field("controller", Esc(ControllerPath))));
                return;
            }

            AnimatorStateMachine machine = controller.layers[0].stateMachine;
            machine.defaultState = null;

            List<string> stateNames = new List<string>();
            for (int i = 0; i < ClipPaths.Length; i++)
            {
                string clipName = i < ClipNames.Length ? ClipNames[i] : "";
                AnimationClip clip = ClipAt(ClipPaths[i], clipName);
                if (clip == null) { continue; }
                string stateName = i < StateNames.Length && StateNames[i] != "" ? StateNames[i] : clip.name;
                AnimatorState state = machine.AddState(stateName);
                if (state == null)
                {
                    WriteResult(Payload(
                        Field("status", "STATE_FAILED"),
                        Field("controller", Esc(ControllerPath)),
                        Field("state", Esc(stateName))));
                    return;
                }
                state.motion = clip;
                stateNames.Add(stateName);
            }

            int parametersAdded = 0;
            for (int i = 0; i < ParamNames.Length; i++)
            {
                if (ParamNames[i] == "") { continue; }
                AnimatorControllerParameter parameter = new AnimatorControllerParameter();
                parameter.name = ParamNames[i];
                parameter.type = ParamType(ParamTypes[i]);
                controller.AddParameter(parameter);
                parametersAdded += 1;
            }

            int transitionsAdded = 0;
            for (int i = 0; i < TransFrom.Length; i++)
            {
                if (TransFrom[i] == "" || TransTo[i] == "") { continue; }
                AnimatorState from = null;
                AnimatorState to = null;
                foreach (ChildAnimatorState child in machine.states)
                {
                    if (child.state == null) { continue; }
                    if (child.state.name == TransFrom[i]) { from = child.state; }
                    if (child.state.name == TransTo[i]) { to = child.state; }
                }
                if (from == null || to == null)
                {
                    WriteResult(Payload(
                        Field("status", "TRANSITION_STATE_NOT_FOUND"),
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
                transition.hasExitTime = true;
                transition.duration = 0.25f;
                if (i < TransParam.Length && TransParam[i] != "")
                {
                    AnimatorCondition condition = new AnimatorCondition();
                    condition.parameter = TransParam[i];
                    condition.mode = AnimatorConditionMode.If;
                    condition.threshold = 0f;
                    List<AnimatorCondition> conditions = new List<AnimatorCondition>();
                    conditions.Add(condition);
                    transition.conditions = conditions.ToArray();
                }
                transitionsAdded += 1;
            }

            string defaultStateName = @"__DEFAULT_STATE__";
            bool defaultSet = false;
            if (defaultStateName != "")
            {
                foreach (ChildAnimatorState child in machine.states)
                {
                    if (child.state != null && child.state.name == defaultStateName)
                    {
                        machine.defaultState = child.state;
                        defaultSet = true;
                        break;
                    }
                }
                if (!defaultSet)
                {
                    WriteResult(Payload(
                        Field("status", "DEFAULT_STATE_NOT_FOUND"),
                        Field("controller", Esc(ControllerPath)),
                        Field("default_state", Esc(defaultStateName))));
                    return;
                }
            }
            if (machine.defaultState == null && machine.states.Length > 0 && machine.states[0].state != null)
            {
                machine.defaultState = machine.states[0].state;
                defaultSet = true;
            }

            bool assigned = false;
            if (ScenePath != "" && TargetName != "")
            {
                var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
                GameObject go = GameObject.Find(TargetName);
                if (go == null)
                {
                    WriteResult(Payload(
                        Field("status", "TARGET_NOT_FOUND"),
                        Field("controller", Esc(ControllerPath)),
                        Field("game_object", Esc(TargetName))));
                    return;
                }
                Animator animator = go.GetComponent<Animator>();
                bool animatorAdded = false;
                if (animator == null)
                {
                    animator = go.AddComponent<Animator>();
                    animatorAdded = true;
                }
                if (animator == null)
                {
                    WriteResult(Payload(
                        Field("status", "COMPONENT_FAILED"),
                        Field("controller", Esc(ControllerPath)),
                        Field("game_object", Esc(TargetName))));
                    return;
                }
                animator.runtimeAnimatorController = controller;
                assigned = true;
                EditorSceneManager.MarkSceneDirty(scene);
                bool sceneSaved = EditorSceneManager.SaveScene(scene);
                if (!sceneSaved)
                {
                    WriteResult(Payload(
                        Field("status", "SAVE_FAILED"),
                        Field("controller", Esc(ControllerPath)),
                        Field("scene", Esc(ScenePath))));
                    return;
                }
            }

            EditorUtility.SetDirty(controller);
            AssetDatabase.SaveAssets();
            AssetDatabase.Refresh();

            List<string> finalStates = new List<string>();
            foreach (ChildAnimatorState child in machine.states)
            {
                if (child.state != null) { finalStates.Add(child.state.name); }
            }

            WriteResult(Payload(
                Field("status", "ok"),
                Field("controller", Esc(ControllerPath)),
                Field("controller_name", Esc(controller.name)),
                IntField("state_count", finalStates.Count),
                Raw("states", StatesJson(machine)),
                IntField("parameters_added", parametersAdded),
                IntField("transitions_added", transitionsAdded),
                BoolField("default_set", defaultSet),
                Field("default_state", Esc(machine.defaultState != null ? machine.defaultState.name : "")),
                Field("target", Esc(TargetName)),
                BoolField("assigned", assigned),
                BoolField("saved", true)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _build_animator_create_script(
    result_path: str,
    controller_arg: str,
    allow_overwrite: bool,
    scene_arg: str,
    target: str,
    clips: List[Dict[str, Any]],
    parameters: List[Dict[str, Any]],
    transitions: List[Dict[str, Any]],
    default_state: str,
) -> str:
    """Isi file sementara ``Assets/Editor/AetherTools_AnimatorCreate.cs``."""
    return (
        _ANIMATOR_CREATE_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__CONTROLLER__", _verbatim(controller_arg))
        .replace("__ALLOW_OVERWRITE__", "true" if allow_overwrite else "false")
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__TARGET__", _verbatim(target))
        .replace(
            "__CLIP_PATHS__",
            _cs_string_array([str(item.get("path") or "") for item in clips]),
        )
        .replace(
            "__CLIP_NAMES__",
            _cs_string_array([str(item.get("clip") or "") for item in clips]),
        )
        .replace(
            "__STATE_NAMES__",
            _cs_string_array([str(item.get("state") or "") for item in clips]),
        )
        .replace(
            "__PARAM_NAMES__",
            _cs_string_array([str(item.get("name") or "") for item in parameters]),
        )
        .replace(
            "__PARAM_TYPES__",
            _cs_string_array([str(item.get("type") or "Float") for item in parameters]),
        )
        .replace(
            "__TRANS_FROM__",
            _cs_string_array([str(item.get("from") or "") for item in transitions]),
        )
        .replace(
            "__TRANS_TO__",
            _cs_string_array([str(item.get("to") or "") for item in transitions]),
        )
        .replace(
            "__TRANS_PARAM__",
            _cs_string_array([str(item.get("parameter") or "") for item in transitions]),
        )
        .replace("__DEFAULT_STATE__", _verbatim(default_state))
    )


def _animation_clip_candidates(root: Path, limit: int = 200) -> List[str]:
    """Daftar nama AnimationClip yang ada di project (best-effort, read-only).

    Membaca ``clipAnimations:`` di ``*.fbx.meta`` + file ``.anim`` di bawah
    ``Assets/``. Dipakai untuk pesan error "clip yang ada" tanpa membuka Unity.
    """
    names: List[str] = []
    try:
        assets_dir = Path(root) / "Assets"
        for path in assets_dir.rglob("*"):
            if len(names) >= limit:
                break
            name = path.name.lower()
            if path.is_file() and name.endswith(".anim"):
                names.append(path.stem)
                continue
            if not path.is_file() or not name.endswith(".fbx.meta"):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001 - best effort
                continue
            for match in re.finditer(r"^\s+name:\s*(.+?)\s*$", text, re.M):
                candidate = match.group(1).strip()
                if candidate and candidate not in names:
                    names.append(candidate)
    except Exception:  # noqa: BLE001 - best effort
        return names
    return names


class AnimatorCreateTool(_UnityCliAssetTool):
    name = NAMESPACE + "animator_create"
    description = (
        "Create a NEW AnimatorController from AnimationClips that already exist in the Unity "
        "project by driving the installed Unity Editor from the command line: a temporary "
        "Assets/Editor/AetherTools_AnimatorCreate.cs script is written "
        "(AnimatorController.CreateAnimatorControllerAtPath -> one AnimatorState per clip "
        "(state.motion = clip) -> optional parameters -> simple transitions "
        "\"state_from>state_to:parameter\" -> default state -> optional Animator assignment on a "
        "scene GameObject -> AssetDatabase.SaveAssets), Unity runs in batchmode (-batchmode "
        "-nographics -quit -projectPath <workspace> -executeMethod "
        "AetherTools_AnimatorCreate.CreateController -logFile <temp log>, 180s timeout) and the "
        "script plus its .meta are removed again afterwards. Args: controller_path (.controller "
        "inside Assets/ to CREATE), clips (array of {path: 'Assets/Models/Model.fbx', clip: "
        "'Take 001', state: optional state name}), optional default_state (name; default: first "
        "state), optional parameters (array of {name, type: Float|Int|Bool|Trigger}), optional "
        "transitions (array of strings \"state_from>state_to\" or \"state_from>state_to:parameter\"), "
        "optional overwrite (true to replace an existing controller — default false), optional "
        "target + scene_path to also assign the new controller to a GameObject's Animator, "
        "optional editor_path (Unity.exe). A clip that Unity cannot find aborts with "
        "CLIP_NOT_FOUND listing the AnimationClips that DO exist in the project. An existing "
        "controller is NEVER silently overwritten: without overwrite=true the tool answers "
        "CONTROLLER_EXISTS. Unity statuses: ok, CONTROLLER_EXISTS, CLIP_NOT_FOUND, CREATE_FAILED, "
        "STATE_FAILED, TRANSITION_STATE_NOT_FOUND, TRANSITION_FAILED, DEFAULT_STATE_NOT_FOUND, "
        "TARGET_NOT_FOUND, COMPONENT_FAILED, SAVE_FAILED, ERROR. Afterwards the controller is "
        "read back (state names + default state + parameter/transition counts) and compared with "
        "the request. Close the Unity Editor first (HandleProjectAlreadyOpen)."
    )
    script_name = _ANIMATOR_CREATE_SCRIPT_NAME
    execute_method = _ANIMATOR_CREATE_METHOD
    cli_timeout = _ANIMATOR_CREATE_TIMEOUT
    log_name = "unity_animator_create.log"
    temp_prefix = "aether_animator_create_"
    asset_suffix = ".controller"
    input_schema = {
        "type": "object",
        "properties": {
            "controller_path": {
                "type": "string",
                "description": (
                    "Path of the .controller to CREATE inside Assets/ "
                    "(e.g. Assets/Animators/Musuh.controller)."
                ),
            },
            "clips": {
                "type": "array",
                "description": (
                    "AnimationClips that become states: each item is "
                    "{path: 'Assets/Models/Model.fbx' or 'Assets/Anim/Idle.anim', "
                    "clip: 'Take 001' (optional for .anim), state: 'Idle' (optional)}."
                ),
            },
            "default_state": {
                "type": "string",
                "description": "Optional state name that becomes the default state (default: first state).",
            },
            "parameters": {
                "type": "array",
                "description": (
                    "Optional Animator parameters: each item is {name: 'speed', "
                    "type: 'Float'|'Int'|'Bool'|'Trigger'}."
                ),
            },
            "transitions": {
                "type": "array",
                "description": (
                    "Optional simple transitions as strings: \"state_from>state_to\" or "
                    "\"state_from>state_to:parameter\" (parameter used as an If condition)."
                ),
            },
            "overwrite": {
                "type": "boolean",
                "description": "True to overwrite a controller that already exists (default false).",
            },
            "target": {
                "type": "string",
                "description": (
                    "Optional GameObject name in the scene; when set (with scene_path) the new "
                    "controller is also assigned to its Animator."
                ),
            },
            "scene_path": {
                "type": "string",
                "description": "Optional .unity scene for the 'target' assignment (default Assets/Scenes/SampleScene.unity).",
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe) used for the batchmode run.",
            },
        },
        "required": ["controller_path", "clips"],
    }

    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any], controller_name: str) -> str:
        if status == "CONTROLLER_EXISTS":
            return (
                f"Controller '{controller_name}' sudah ada — kirim overwrite=true untuk "
                "menimpanya, atau pakai path lain (status Unity: CONTROLLER_EXISTS)."
            )
        if status == "CLIP_NOT_FOUND":
            available = _unq(result.get("available"))
            return (
                f"AnimationClip '{_unq(result.get('clip_path'))}' tidak ditemukan di project "
                f"(status Unity: CLIP_NOT_FOUND). Clip yang ada: {available or '(tidak ada)'}"
            )
        if status == "CREATE_FAILED":
            return (
                f"Unity gagal membuat controller '{controller_name}' "
                "(status Unity: CREATE_FAILED)."
            )
        if status == "STATE_FAILED":
            return (
                f"Unity gagal membuat state '{_unq(result.get('state'))}' di controller "
                f"'{controller_name}' (status Unity: STATE_FAILED)."
            )
        if status == "TRANSITION_STATE_NOT_FOUND":
            return (
                f"State transisi '{_unq(result.get('from_state'))}' -> "
                f"'{_unq(result.get('to_state'))}' tidak ada di controller "
                f"'{controller_name}' (status Unity: TRANSITION_STATE_NOT_FOUND)."
            )
        if status == "TRANSITION_FAILED":
            return (
                f"Unity gagal membuat transisi '{_unq(result.get('from_state'))}' -> "
                f"'{_unq(result.get('to_state'))}' (status Unity: TRANSITION_FAILED)."
            )
        if status == "DEFAULT_STATE_NOT_FOUND":
            return (
                f"State default '{_unq(result.get('default_state'))}' tidak ada di daftar state "
                f"(status Unity: DEFAULT_STATE_NOT_FOUND)."
            )
        if status == "TARGET_NOT_FOUND":
            return (
                f"GameObject '{_unq(result.get('game_object'))}' tidak ditemukan di scene "
                "(status Unity: TARGET_NOT_FOUND)."
            )
        if status == "COMPONENT_FAILED":
            return (
                f"Unity gagal menambahkan Animator ke '{_unq(result.get('game_object'))}' "
                "(status Unity: COMPONENT_FAILED)."
            )
        if status == "SAVE_FAILED":
            return (
                f"Unity gagal menyimpan '{_unq(result.get('scene') or result.get('controller'))}' "
                "(status Unity: SAVE_FAILED)."
            )
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{_unq(result.get('reason')) or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    # -- argument parsing -------------------------------------------------
    def _parse_clips(
        self, raw: Any, context: Dict[str, Any]
    ) -> "Tuple[Optional[List[Dict[str, Any]]], Optional[Dict[str, Any]]]":
        """Validasi ``clips`` -> daftar {path, clip, state}."""
        if not isinstance(raw, list) or not raw:
            return None, self._error(
                "Argumen 'clips' wajib berupa array tidak kosong (mis. "
                "[{path: 'Assets/Models/Model.fbx', clip: 'Take 001', state: 'Idle'}]).",
                **context,
            )
        clips: List[Dict[str, Any]] = []
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                return None, self._error(
                    f"clips[{index}] wajib berupa object {{path, clip, state}}.", **context
                )
            path_raw = item.get("path")
            if not isinstance(path_raw, str) or not path_raw.strip():
                return None, self._error(
                    f"clips[{index}].path wajib berupa path asset di dalam Assets/ "
                    "(mis. 'Assets/Models/Model.fbx' atau 'Assets/Anim/Idle.anim').",
                    **context,
                )
            path = path_raw.strip()
            if not re.search(r"\.(fbx|anim)$", path, re.I):
                return None, self._error(
                    f"clips[{index}].path harus berupa file .fbx atau .anim, dapat: {path!r}.",
                    **context,
                )
            if ".aether" in path.lower() or path.lower().startswith("library/"):
                return None, self._error(
                    f"clips[{index}].path menunjuk cache/temp — pakai path di dalam Assets/.",
                    **context,
                )
            clip_name = str(item.get("clip") or "").strip()
            state_name = str(item.get("state") or "").strip()
            if path.lower().endswith(".anim") and not clip_name:
                clip_name = Path(path).stem
            if path.lower().endswith(".fbx") and not clip_name:
                return None, self._error(
                    f"clips[{index}].clip wajib diisi untuk file .fbx (nama clip di dalam FBX, "
                    "mis. 'Take 001').",
                    **context,
                )
            clips.append(
                {
                    "path": path,
                    "clip": clip_name,
                    "state": state_name or clip_name,
                }
            )
        return clips, None

    def _parse_parameters(
        self, raw: Any, context: Dict[str, Any]
    ) -> "Tuple[Optional[List[Dict[str, Any]]], Optional[Dict[str, Any]]]":
        """Validasi ``parameters`` -> daftar {name, type}."""
        if raw is None:
            return [], None
        if not isinstance(raw, list):
            return None, self._error("Argumen 'parameters' wajib berupa array.", **context)
        parameters: List[Dict[str, Any]] = []
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                return None, self._error(
                    f"parameters[{index}] wajib berupa object {{name, type}}.", **context
                )
            name = str(item.get("name") or "").strip()
            if not name:
                return None, self._error(
                    f"parameters[{index}].name wajib string yang tidak kosong.", **context
                )
            kind = str(item.get("type") or "Float").strip().capitalize()
            if kind not in ("Float", "Int", "Bool", "Trigger"):
                return None, self._error(
                    f"parameters[{index}].type '{item.get('type')!r}' tidak dikenal — pakai "
                    "Float / Int / Bool / Trigger.",
                    **context,
                )
            parameters.append({"name": name, "type": kind})
        return parameters, None

    def _parse_transitions(
        self,
        raw: Any,
        context: Dict[str, Any],
        clips: List[Dict[str, Any]],
        parameters: List[Dict[str, Any]],
    ) -> "Tuple[Optional[List[Dict[str, Any]]], Optional[Dict[str, Any]]]":
        """Validasi ``transitions`` ("from>to:parameter") -> daftar {from, to, parameter}."""
        if raw is None:
            return [], None
        if not isinstance(raw, list):
            return None, self._error(
                "Argumen 'transitions' wajib berupa array string "
                "\"state_asal>state_tujuan:parameter\".",
                **context,
            )
        state_names = {str(item.get("state") or "") for item in clips}
        param_names = {str(item.get("name") or "") for item in parameters}
        transitions: List[Dict[str, Any]] = []
        for index, item in enumerate(raw):
            text = str(item or "").strip()
            if not text:
                continue
            match = _TRANSITION_RE.match(text)
            if match is None:
                return None, self._error(
                    f"transitions[{index}] {text!r} tidak valid — pakai format "
                    "\"state_asal>state_tujuan\" atau \"state_asal>state_tujuan:parameter\".",
                    **context,
                )
            source, destination, parameter = (
                match.group(1),
                match.group(2),
                (match.group(3) or "").strip(),
            )
            if source not in state_names:
                return None, self._error(
                    f"transitions[{index}]: state asal '{source}' tidak ada di daftar state "
                    f"({sorted(state_names)!r}).",
                    **context,
                )
            if destination not in state_names:
                return None, self._error(
                    f"transitions[{index}]: state tujuan '{destination}' tidak ada di daftar state "
                    f"({sorted(state_names)!r}).",
                    **context,
                )
            if parameter and parameter not in param_names:
                return None, self._error(
                    f"transitions[{index}]: parameter '{parameter}' belum dideklarasikan di "
                    "argumen 'parameters'.",
                    **context,
                )
            transitions.append(
                {"from": source, "to": destination, "parameter": parameter}
            )
        return transitions, None

    # -- entry point -----------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        controller = self._resolve(arguments.get("controller_path"), argument="controller_path")
        context: Dict[str, Any] = {"controller": controller.as_posix()}

        reason = self._deny_reason(controller)
        if reason:
            return self._error(reason, **context)
        if controller.suffix.lower() != ".controller":
            return self._error(
                f"File '{controller.name}' bukan file .controller — {self._short_name} membuat "
                "AnimatorController (.controller).",
                **context,
            )

        clips, failure_payload = self._parse_clips(arguments.get("clips"), context)
        if failure_payload is not None or clips is None:
            return failure_payload
        parameters, failure_payload = self._parse_parameters(arguments.get("parameters"), context)
        if failure_payload is not None or parameters is None:
            return failure_payload
        transitions, failure_payload = self._parse_transitions(
            arguments.get("transitions"), context, clips, parameters
        )
        if failure_payload is not None or transitions is None:
            return failure_payload

        state_names = [str(item.get("state") or "") for item in clips]
        default_raw = arguments.get("default_state")
        default_state = str(default_raw).strip() if isinstance(default_raw, str) else ""
        if default_state and default_state not in state_names:
            return self._error(
                f"State default '{default_state}' tidak ada di daftar state {state_names!r} — "
                "periksa argumen 'clips' / 'default_state'.",
                **context,
            )
        if not default_state:
            default_state = state_names[0]
        context["default_state"] = default_state

        overwrite_raw = arguments.get("overwrite")
        overwrite = bool(overwrite_raw) if overwrite_raw is not None else False
        if not overwrite and controller.is_file():
            return self._error(
                f"Controller '{controller.as_posix()}' sudah ada — kirim overwrite=true untuk "
                "menimpanya, atau pakai path lain. Controller TIDAK ditimpa diam-diam.",
                controller_exists=True,
                unity_status="CONTROLLER_EXISTS",
                **context,
            )
        context["overwrite"] = overwrite

        raw_target = arguments.get("target")
        target = str(raw_target).strip() if isinstance(raw_target, str) else ""
        scene: Optional[Path] = None
        if target:
            scene, failure_payload = self._scene_optional(arguments, context)
            if failure_payload is not None or scene is None:
                return failure_payload
            failure_payload = self._check_scene(scene, context)
            if failure_payload is not None:
                return failure_payload
            item, error = self._require_go(scene, target, context)
            if error is not None or item is None:
                return error

        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload
        lock_reason = _unity_lock_message(self.bound_root)
        if lock_reason:
            return self._error(lock_reason, **context)

        spec_scene_arg = self._asset_arg(scene) if scene is not None else ""
        run = self._invoke_unity(
            editor=editor,
            script_builder=lambda result_path: _build_animator_create_script(
                str(result_path),
                self._asset_arg(controller),
                overwrite,
                spec_scene_arg,
                target,
                clips,
                parameters,
                transitions,
                default_state,
            ),
        )
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(st, res, controller.name),
        )
        if error_payload is not None:
            if status == "CLIP_NOT_FOUND":
                candidates = _animation_clip_candidates(self.bound_root)
                listing = ", ".join(candidates[:40]) or "(tidak ada)"
                error_payload = dict(error_payload)
                error_payload["reason"] = (
                    str(error_payload.get("reason") or "")
                    + f" Daftar AnimationClip di project (dibaca dari Assets/, maks 40): {listing}."
                )
            return error_payload

        result = run.get("result") or {}
        problems: List[str] = []
        state_count = int(_as_number(result.get("state_count")) or 0)
        if state_count != len(clips):
            problems.append(
                f"Jumlah state controller terbaca {state_count}, bukan {len(clips)}"
            )
        states_read = [
            _unq(row.get("name"))
            for row in (result.get("states") or [])
            if isinstance(row, dict)
        ]
        for wanted in state_names:
            if wanted not in states_read:
                problems.append(f"State '{wanted}' tidak terbaca di controller ({states_read!r})")
        default_read = _unq(result.get("default_state"))
        if default_read != default_state:
            problems.append(
                f"State default terbaca {default_read!r}, bukan {default_state!r}"
            )
        if problems:
            return self._error(
                "Verifikasi animator_create gagal: " + "; ".join(problems),
                unity_status=status,
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        return {
            "status": "ok",
            "tool": self.name,
            "controller": controller.as_posix(),
            "controller_name": _unq(result.get("controller_name")) or controller.stem,
            "created": True,
            "overwritten": bool(overwrite and controller.is_file()),
            "state_count": state_count,
            "states": states_read,
            "default_state": default_read,
            "parameters_added": int(_as_number(result.get("parameters_added")) or 0),
            "transitions_added": int(_as_number(result.get("transitions_added")) or 0),
            "target": target,
            "assigned": bool(result.get("assigned")),
            "scene": scene.as_posix() if scene is not None else "",
            "controller_verified": True,
            "unity_status": status,
            "unity_result": result,
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "unity_launched": True,
        }


def build_animator_create_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the 33rd (write) Unity tool: ``unity3d.coder.animator_create``."""
    if root is not None:
        set_injected_root(root)
    return AnimatorCreateTool(service, root=root)
