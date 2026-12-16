"""// FIX: rig-setting — complete FBX ModelImporter configuration through Unity batchmode.

Tool ke-45 (write) ``unity3d.coder.rig_setting``: sets EVERY FBX Import setting that the
Inspector exposes (Model / Rig / Animation / Materials tab) in one Editor transaction,
reimports (SaveAndReimport + AssetDatabase.ImportAsset(ForceUpdate)) and verifies the
read-back values, the created Avatar (humanoid bone mapping incl. which bones are Missing),
the imported animation clips (name / duration / loop) and the exposed/hidden bones when
Optimize Game Objects is on.

Semua field memakai API resmi ModelImporter (nama properti diverifikasi lewat probe
Unity 2022.3.20f1: ``importMaterials`` read-only -> pakai ``materialImportMode``;
``ModelImporterAnimationType`` = None/Legacy/Generic/Human).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

__all__ = ["build_rig_setting_tool", "RIG_SETTING_REQUIRED_HUMAN_BONES"]

#: Nama tulang humanoid minimum yang wajib ter-map (sesuai permintaan task).
RIG_SETTING_REQUIRED_HUMAN_BONES = (
    "Hips",
    "Head",
    "LeftHand",
    "RightHand",
    "LeftFoot",
    "RightFoot",
)

#: Alias -> nama enum Unity (``ModelImporterAnimationType``).
_ANIMATION_TYPE_ALIASES = {
    "none": "None",
    "legacy": "Legacy",
    "generic": "Generic",
    "human": "Human",
    "humanoid": "Human",
}

#: Alias -> nama enum Unity (``ModelImporterAvatarSetup``).
_AVATAR_SETUP_ALIASES = {
    "noavatar": "NoAvatar",
    "none": "NoAvatar",
    "createfromthismodel": "CreateFromThisModel",
    "create": "CreateFromThisModel",
    "copyfromother": "CopyFromOther",
    "copyfromotheravatar": "CopyFromOther",
    "copy": "CopyFromOther",
}

#: Alias -> nama enum Unity (``ModelImporterMaterialImportMode``).
_MATERIAL_MODE_ALIASES = {
    "none": "None",
    "importstandard": "ImportStandard",
    "standard": "ImportStandard",
    "legacy": "LegacyImport",
    "legacyimport": "LegacyImport",
    "useexternalmaterials": "LegacyImport",
    "useexternalmaterials(legacy)": "LegacyImport",
    "useexternal": "LegacyImport",
    "importviamaterialdescription": "ImportViaMaterialDescription",
}

#: Alias -> nama enum Unity (``ModelImporterMaterialName``).
_MATERIAL_NAME_ALIASES = {
    "basedontexturename": "BasedOnTextureName",
    "bybasetexturename": "BasedOnTextureName",
    "basedonmaterialname": "BasedOnMaterialName",
    "frommodel'smaterial": "BasedOnMaterialName",
    "frommodelsmaterial": "BasedOnMaterialName",
    "basedonmodelnameandmaterialname": "BasedOnModelNameAndMaterialName",
    "modelname+model'smaterial": "BasedOnModelNameAndMaterialName",
    "modelnamemodelsmaterial": "BasedOnModelNameAndMaterialName",
}

#: Alias -> nama enum Unity (``ModelImporterMaterialSearch``).
_MATERIAL_SEARCH_ALIASES = {
    "local": "Local",
    "recursiveup": "RecursiveUp",
    "everywhere": "Everywhere",
}

#: Alias -> nama enum Unity (``ModelImporterAnimationCompression``).
_ANIM_COMPRESSION_ALIASES = {
    "off": "Off",
    "keyframereduction": "KeyframeReduction",
    "keyframereductionandcompression": "KeyframeReductionAndCompression",
    "optimal": "Optimal",
}

#: Alias -> nama enum Unity (``ModelImporterSkinWeights``).
_SKIN_WEIGHTS_ALIASES = {
    "standard": "Standard",
    "custom": "Custom",
}

#: Alias -> nama enum Unity (``ModelImporterMeshCompression``).
_MESH_COMPRESSION_ALIASES = {
    "off": "Off",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
}


def _alias(table: Dict[str, str], raw: Any) -> str:
    text = str(raw or "").strip()
    key = text.lower().replace(" ", "").replace("_", "").replace("-", "")
    key = key.replace("'", "")
    return table.get(key, "")


def _cs_str(value: Any) -> str:
    """C# string literal (double quoted, JSON escaping is C#-compatible)."""
    return json.dumps(str(value), ensure_ascii=True)


def _cs_verbatim(value: Any) -> str:
    """Isi literal verbatim C# ``@"..."`` (kutip digandakan)."""
    return str(value).replace('"', '""')


def _cs_float(value: Any) -> str:
    text = format(float(value), ".10g")
    if "e" in text or "E" in text or "." not in text:
        text = text + ".0"
    return text + "f"


def _cs_bool(value: Any) -> str:
    return "true" if bool(value) else "false"


def _parse_request(arguments: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """Validasi argumen tool -> (request ternormalisasi, daftar problem)."""
    problems: List[str] = []
    req: Dict[str, Any] = {}

    scale = arguments.get("scale_factor")
    if scale is not None:
        try:
            value = float(scale)
        except Exception:
            problems.append(f"scale_factor bukan angka: {scale!r}")
            value = None
        if value is not None:
            if value <= 0:
                problems.append(f"scale_factor harus > 0 (dapat {value!r})")
            else:
                req["scale_factor"] = value

    for key in (
        "convert_units",
        "import_blend_shapes",
        "import_visibility",
        "import_cameras",
        "import_lights",
        "preserve_hierarchy",
        "sort_hierarchy_by_name",
        "optimize_game_object",
        "import_constraints",
        "import_animation",
        "bake_animations",
        "resample_curves",
    ):
        value = arguments.get(key)
        if value is None:
            continue
        if not isinstance(value, bool):
            problems.append(f"{key} harus boolean true/false (dapat {value!r})")
            continue
        req[key] = value

    for key, table in (
        ("mesh_compression", _MESH_COMPRESSION_ALIASES),
        ("animation_type", _ANIMATION_TYPE_ALIASES),
        ("avatar_definition", _AVATAR_SETUP_ALIASES),
        ("skin_weights", _SKIN_WEIGHTS_ALIASES),
        ("animation_compression", _ANIM_COMPRESSION_ALIASES),
        ("material_creation", _MATERIAL_MODE_ALIASES),
        ("material_naming", _MATERIAL_NAME_ALIASES),
        ("material_search", _MATERIAL_SEARCH_ALIASES),
    ):
        value = arguments.get(key)
        if value is None:
            continue
        resolved = _alias(table, value)
        if not resolved:
            problems.append(
                f"{key} '{value}' tidak dikenal (pilihan: "
                f"{', '.join(sorted(set(table.values())))})"
            )
            continue
        req[key] = resolved

    bones_per_vertex = arguments.get("max_bones_per_vertex")
    if bones_per_vertex is not None:
        try:
            count = int(bones_per_vertex)
        except Exception:
            problems.append(f"max_bones_per_vertex bukan integer: {bones_per_vertex!r}")
            count = 0
        if count and count not in (1, 2, 4):
            problems.append(f"max_bones_per_vertex harus 1, 2, atau 4 (dapat {count})")
        elif count:
            req["max_bones_per_vertex"] = count

    for key in (
        "generic_root_node",
        "source_avatar",
        "materials_folder",
    ):
        value = arguments.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            problems.append(f"{key} harus string (dapat {type(value).__name__})")
            continue
        req[key] = value.strip()

    for key in ("hidden_bones", "expose_bones"):
        value = arguments.get(key)
        if value is None:
            continue
        if not isinstance(value, list) or any(not isinstance(i, str) for i in value):
            problems.append(f"{key} harus array string (nama tulang)")
            continue
        req[key] = [item.strip() for item in value if str(item).strip()]

    # FIX: rig-setting — Use External Materials (Legacy) wajib menaruh material di
    # folder Materials (materialLocation = External); ditandai agar bisa diverifikasi.
    if req.get("material_creation") in ("LegacyImport", "Legacy"):
        req["_external_legacy"] = True

    return req, problems


_RIG_SETTING_SCRIPT_TEMPLATE = r'''// FIX: rig-setting — generated importer transaction; deleted after execution.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEngine;

public static class AetherTools_RigSetting
{
    private const string ResultPath = @"__RESULT__";
    private const string AssetPath = @"__ASSET__";
    private static readonly string Quote = ((char)34).ToString();
    private static readonly List<string> LogLines = new List<string>();

    private static void W(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        // FIX: rig-setting — escape JSON murni (bukan URL-encode) supaya nilai read-back
        // seperti "Armature|Idle" dan path Assets/x.fbx tidak berubah jadi %7C / %2F.
        if (value == null) { return ""; }
        StringBuilder sb = new StringBuilder(value.Length + 8);
        foreach (char c in value)
        {
            if (c == (char)92) { sb.Append((char)92 + "" + (char)92); }
            else if (c == (char)34) { sb.Append((char)92 + "" + (char)34); }
            else if (c == (char)10) { sb.Append((char)92 + "n"); }
            else if (c == (char)13) { sb.Append((char)92 + "r"); }
            else if (c == (char)9) { sb.Append((char)92 + "t"); }
            else if (c < 32) { sb.Append(" "); }
            else { sb.Append(c); }
        }
        return sb.ToString();
    }

    private static string F(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + Esc(value) + Quote;
    }

    private static string Raw(string key, string json)
    {
        // FIX: rig-setting — field JSON bersarang (object / array) disisipkan apa adanya.
        return Quote + key + Quote + ": " + (string.IsNullOrEmpty(json) ? "null" : json);
    }

    private static string B(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string N(string key, float value)
    {
        return Quote + key + Quote + ": " + value.ToString("R", CultureInfo.InvariantCulture);
    }

    private static string I(string key, int value)
    {
        return Quote + key + Quote + ": " + value.ToString(CultureInfo.InvariantCulture);
    }

    private static string P(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static string J(params string[] parts)
    {
        return "[" + string.Join(", ", parts) + "]";
    }

    public static void SetRigSetting()
    {
        try
        {
            Run();
        }
        catch (Exception ex)
        {
            W(P(F("status", "ERROR"),
                F("reason", ex.GetType().Name + ": " + ex.Message),
                F("trace", ex.StackTrace ?? "")));
        }
    }

    private static void Run()
    {
        try
        {
            AssetDatabase.Refresh();
        }
        catch (Exception) { }

        ModelImporter mi = AssetImporter.GetAtPath(AssetPath) as ModelImporter;
        if (mi == null)
        {
            W(P(F("status", "FBX_NOT_FOUND"), F("asset", AssetPath)));
            return;
        }

        ApplySettings(mi);

        mi.SaveAndReimport();
        AssetDatabase.ImportAsset(AssetPath, ImportAssetOptions.ForceUpdate);

        ModelImporter r = AssetImporter.GetAtPath(AssetPath) as ModelImporter;
        if (r == null)
        {
            W(P(F("status", "IMPORTER_MISMATCH"),
                F("asset", AssetPath),
                F("importer", mi.GetType().Name)));
            return;
        }

        // FIX: rig-setting — humanoid mapping ditulis eksplisit lalu reimport kedua,
        // supaya Avatar Configuration benar-benar ter-map (bukan kosong).
__HUMAN_MAP_BLOCK__

        WriteReport();
    }

    private static void ApplySettings(ModelImporter mi)
    {
__APPLY_BLOCK__
    }

    private static int EnumIndex(Type t, string name, int fallback)
    {
        try
        {
            if (!string.IsNullOrEmpty(name) && Enum.IsDefined(t, name))
            {
                return (int)Enum.Parse(t, name, true);
            }
        }
        catch (Exception) { }
        LogLines.Add("enum '" + name + "' tidak dikenal untuk " + t.Name + " (pakai " + fallback + ")");
        return fallback;
    }

    private static List<string> CollectTransformPaths()
    {
        List<string> paths = new List<string>();
        Transform root = FindModelRoot();
        if (root == null) { return paths; }
        foreach (Transform t in root.GetComponentsInChildren<Transform>(true))
        {
            if (t == root) { continue; }
            string path = RelativePath(t, root);
            if (!string.IsNullOrEmpty(path) && !paths.Contains(path)) { paths.Add(path); }
        }
        return paths;
    }

    private static Transform FindModelRoot()
    {
        GameObject go = AssetDatabase.LoadAssetAtPath<GameObject>(AssetPath);
        return go != null ? go.transform : null;
    }

    private static string RelativePath(Transform t, Transform root)
    {
        if (t == root) { return ""; }
        string parent = RelativePath(t.parent, root);
        if (t.parent == root) { return t.name; }
        if (string.IsNullOrEmpty(parent)) { return t.name; }
        return parent + "/" + t.name;
    }

    private static string NormalizeBoneName(string name)
    {
        if (string.IsNullOrEmpty(name)) { return ""; }
        string lowered = name.ToLowerInvariant();
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < lowered.Length; i++)
        {
            char c = lowered[i];
            if (char.IsLetterOrDigit(c)) { sb.Append(c); }
        }
        string text = sb.ToString();
        foreach (string prefix in new string[] { "mixamorig", "bip001", "bip01", "bip", "valvebiped", "armature" })
        {
            if (text.StartsWith(prefix) && text.Length > prefix.Length) { text = text.Substring(prefix.Length); }
        }
        return text;
    }

    private static string MatchBoneName(List<string> boneNames, string humanName)
    {
        string want = NormalizeBoneName(humanName);
        if (string.IsNullOrEmpty(want)) { return ""; }
        foreach (string bone in boneNames)
        {
            if (NormalizeBoneName(bone) == want) { return bone; }
        }
        foreach (string bone in boneNames)
        {
            string norm = NormalizeBoneName(bone);
            if (norm.EndsWith(want) && norm.Length - want.Length <= 8) { return bone; }
        }
        if (humanName.StartsWith("Left"))
        {
            string stem = want.Substring(4);
            foreach (string bone in boneNames)
            {
                string norm = NormalizeBoneName(bone);
                if (norm == "l" + stem || norm == stem + "l" || norm == "left" + stem) { return bone; }
            }
        }
        if (humanName.StartsWith("Right"))
        {
            string stem = want.Substring(5);
            foreach (string bone in boneNames)
            {
                string norm = NormalizeBoneName(bone);
                if (norm == "r" + stem || norm == stem + "r" || norm == "right" + stem) { return bone; }
            }
        }
        return "";
    }

    private static void WriteReport()
    {
        ModelImporter r = AssetImporter.GetAtPath(AssetPath) as ModelImporter;
        if (r == null)
        {
            W(P(F("status", "IMPORTER_MISMATCH"), F("asset", AssetPath)));
            return;
        }

        List<string> clipParts = new List<string>();
        int clipCount = 0;
        foreach (UnityEngine.Object o in AssetDatabase.LoadAllAssetsAtPath(AssetPath))
        {
            AnimationClip clip = o as AnimationClip;
            if (clip == null) { continue; }
            if (clip.name.StartsWith("__preview__")) { continue; }
            clipCount++;
            string loopValue = B("loop", clip.isLooping).Replace(Quote + "loop" + Quote + ": ", "");
            clipParts.Add(P(F("name", clip.name),
                N("duration", clip.length),
                B("loop", clip.isLooping)));
        }

        List<string> exposed = new List<string>();
        if (r.extraExposedTransformPaths != null)
        {
            foreach (string p in r.extraExposedTransformPaths) { exposed.Add(p); }
        }
        List<string> allBones = CollectTransformPaths();
        List<string> hiddenParts = new List<string>();
        int hiddenCount = 0;
        if (r.optimizeGameObjects)
        {
            foreach (string bone in allBones)
            {
                if (!exposed.Contains(bone))
                {
                    hiddenCount++;
                    hiddenParts.Add(Quote + Esc(bone) + Quote);
                }
            }
        }

        Avatar avatar = null;
        foreach (UnityEngine.Object o in AssetDatabase.LoadAllAssetsAtPath(AssetPath))
        {
            Avatar found = o as Avatar;
            if (found != null) { avatar = found; break; }
        }

        List<string> mappedParts = new List<string>();
        List<string> missingParts = new List<string>();
        int mappedCount = 0;
        if (r.animationType == ModelImporterAnimationType.Human)
        {
            HumanDescription hd = r.humanDescription;
            Dictionary<string, string> assigned = new Dictionary<string, string>();
            if (hd.human != null)
            {
                foreach (HumanBone hb in hd.human)
                {
                    if (!string.IsNullOrEmpty(hb.humanName) && !string.IsNullOrEmpty(hb.boneName))
                    {
                        assigned[hb.humanName] = hb.boneName;
                    }
                }
            }
            string[] required = new string[] { __REQUIRED_BONES__ };
            foreach (string bone in HumanTrait.BoneName)
            {
                string actual;
                if (assigned.TryGetValue(bone, out actual) && !string.IsNullOrEmpty(actual))
                {
                    mappedCount++;
                    mappedParts.Add(F(bone, actual));
                }
                else
                {
                    missingParts.Add(Quote + Esc(bone) + Quote);
                }
            }
            List<string> requiredMissing = new List<string>();
            foreach (string bone in required)
            {
                string actual;
                if (!assigned.TryGetValue(bone, out actual) || string.IsNullOrEmpty(actual))
                {
                    requiredMissing.Add(Quote + Esc(bone) + Quote);
                }
            }
            mappedParts.Add(Quote + "__required_missing__" + Quote + ": " + J(requiredMissing.ToArray()));
        }

        string avatarName = avatar != null ? avatar.name : "";
        bool avatarIsHuman = avatar != null && avatar.isHuman;
        bool avatarIsValid = avatar != null && avatar.isValid;

        string settingsJson = P(
            N("scale_factor", r.globalScale),
            B("convert_units", r.useFileUnits),
            B("import_blend_shapes", r.importBlendShapes),
            B("import_visibility", r.importVisibility),
            B("import_cameras", r.importCameras),
            B("import_lights", r.importLights),
            B("preserve_hierarchy", r.preserveHierarchy),
            B("sort_hierarchy_by_name", r.sortHierarchyByName),
            F("mesh_compression", r.meshCompression.ToString()),
            F("animation_type", r.animationType.ToString()),
            F("avatar_definition", r.avatarSetup.ToString()),
            B("optimize_game_object", r.optimizeGameObjects),
            F("skin_weights", r.skinWeights.ToString()),
            I("max_bones_per_vertex", r.maxBonesPerVertex),
            B("import_constraints", r.importConstraints),
            B("import_animation", r.importAnimation),
            B("bake_animations", GetSerializedBool(r, "m_BakeSimulation")),
            B("resample_curves", r.resampleCurves),
            F("animation_compression", r.animationCompression.ToString()),
            F("material_creation", r.materialImportMode.ToString()),
            F("material_naming", r.materialName.ToString()),
            F("material_search", r.materialSearch.ToString()),
            F("material_location", r.materialLocation.ToString()),
            // FIX: rig-setting — ModelImporter.importMaterials sudah dihapus di Unity 2022
            // (CS0619); Import Materials diturunkan dari materialImportMode != None.
            B("import_materials", r.materialImportMode != ModelImporterMaterialImportMode.None),
            F("root_node", r.motionNodeName ?? ""),
            F("source_avatar", r.sourceAvatar != null ? r.sourceAvatar.name : ""));

        LogLines.Insert(0, "FBX=" + AssetPath
            + " scaleFactor=" + r.globalScale.ToString("R", CultureInfo.InvariantCulture)
            + " animationType=" + r.animationType
            + " avatar=" + (avatarName == "" ? "(none)" : avatarName)
            + " clips=" + clipCount);

        List<string> logParts = new List<string>();
        foreach (string line in LogLines)
        {
            logParts.Add(Quote + Esc(line) + Quote);
        }

        W(P(
            F("status", "ok"),
            F("asset", AssetPath),
            B("reimported", true),
            Raw("settings", settingsJson),
            Raw("clips", J(string.Join(", ", clipParts.ToArray()))),
            F("avatar_name", avatarName),
            B("avatar_is_human", avatarIsHuman),
            B("avatar_is_valid", avatarIsValid),
            Raw("humanoid_mapping", P(string.Join(", ", mappedParts.ToArray()))),
            Raw("humanoid_missing", J(string.Join(", ", missingParts.ToArray()))),
            I("humanoid_mapped_count", mappedCount),
            Raw("exposed_bones", J(string.Join(", ", exposed.ConvertAll(x => Quote + Esc(x) + Quote).ToArray()))),
            Raw("hidden_bones", J(string.Join(", ", hiddenParts.ToArray()))),
            I("hidden_bone_count", hiddenCount),
            Raw("log", J(string.Join(", ", logParts.ToArray())))));
    }
}
'''


def _human_map_block(req: Dict[str, Any], asset_arg: str) -> str:
    """Blok C# yang menulis ulang humanDescription (mapping tulang eksplisit)."""
    wanted = str(req.get("animation_type") or "")
    avatar_setup = str(req.get("avatar_definition") or "")
    human_mode = wanted == "Human" or avatar_setup == "CreateFromThisModel"
    if not human_mode:
        return (
            '        if (r.animationType == ModelImporterAnimationType.Human)\n'
            "        {\n"
            "            // FIX: rig-setting — mapping tulang hanya dilaporkan, tidak diubah.\n"
            "            LogLines.Add(\"humanoid mapping read-back (tidak diminta ubah)\");\n"
            "        }\n"
        )
    return r'''        if (r.animationType == ModelImporterAnimationType.Human
            && (r.avatarSetup == ModelImporterAvatarSetup.CreateFromThisModel
                || r.avatarSetup == ModelImporterAvatarSetup.CopyFromOther))
        {
            // FIX: rig-setting — Avatar Configuration tidak boleh kosong: setiap human bone
            // yang dikenal (HumanTrait.BoneName) dipetakan ke tulang model yang namanya cocok.
            List<string> boneNames = new List<string>();
            foreach (string path in CollectTransformPaths())
            {
                int slash = path.LastIndexOf('/');
                string leaf = slash >= 0 ? path.Substring(slash + 1) : path;
                if (!boneNames.Contains(leaf)) { boneNames.Add(leaf); }
            }
            HumanDescription hd = r.humanDescription;
            List<HumanBone> humans = new List<HumanBone>();
            List<string> unmapped = new List<string>();
            foreach (string humanName in HumanTrait.BoneName)
            {
                string bone = MatchBoneName(boneNames, humanName);
                if (string.IsNullOrEmpty(bone))
                {
                    unmapped.Add(humanName);
                    continue;
                }
                HumanBone hb = new HumanBone();
                hb.humanName = humanName;
                hb.boneName = bone;
                HumanLimit limit = new HumanLimit();
                limit.useDefaultValues = true;
                hb.limit = limit;
                humans.Add(hb);
            }
            hd.human = humans.ToArray();
            r.humanDescription = hd;
            LogLines.Add("humanDescription ditulis ulang: " + humans.Count
                + " bone ter-map, " + unmapped.Count + " tidak ada di model");
            r.SaveAndReimport();
            AssetDatabase.ImportAsset(AssetPath, ImportAssetOptions.ForceUpdate);
        }
'''


def _apply_block(req: Dict[str, Any]) -> str:
    """Blok C# berisi semua assignment setting (hanya field yang diminta)."""
    lines: List[str] = []

    def add(line: str) -> None:
        lines.append("        " + line)

    if "scale_factor" in req:
        add("mi.globalScale = %s;  // Scale Factor" % _cs_float(req["scale_factor"]))
    if "convert_units" in req:
        add("mi.useFileUnits = %s;  // Convert Units" % _cs_bool(req["convert_units"]))
    if "import_blend_shapes" in req:
        add("mi.importBlendShapes = %s;" % _cs_bool(req["import_blend_shapes"]))
    if "import_visibility" in req:
        add("mi.importVisibility = %s;" % _cs_bool(req["import_visibility"]))
    if "import_cameras" in req:
        add("mi.importCameras = %s;" % _cs_bool(req["import_cameras"]))
    if "import_lights" in req:
        add("mi.importLights = %s;" % _cs_bool(req["import_lights"]))
    if "preserve_hierarchy" in req:
        add("mi.preserveHierarchy = %s;" % _cs_bool(req["preserve_hierarchy"]))
    if "sort_hierarchy_by_name" in req:
        add("mi.sortHierarchyByName = %s;" % _cs_bool(req["sort_hierarchy_by_name"]))
    if "mesh_compression" in req:
        add(
            "mi.meshCompression = (ModelImporterMeshCompression)EnumIndex("
            "typeof(ModelImporterMeshCompression), %s, 0);"
            % _cs_str(req["mesh_compression"])
        )
    if "animation_type" in req:
        add(
            "mi.animationType = (ModelImporterAnimationType)EnumIndex("
            "typeof(ModelImporterAnimationType), %s, 0);" % _cs_str(req["animation_type"])
        )
    if "avatar_definition" in req:
        add(
            "mi.avatarSetup = (ModelImporterAvatarSetup)EnumIndex("
            "typeof(ModelImporterAvatarSetup), %s, 0);" % _cs_str(req["avatar_definition"])
        )
    if req.get("source_avatar"):
        add(
            "mi.sourceAvatar = AssetDatabase.LoadAssetAtPath<Avatar>(%s);"
            % _cs_str(req["source_avatar"])
        )
    if "generic_root_node" in req:
        add("mi.motionNodeName = %s;  // Root Node (Generic)" % _cs_str(req["generic_root_node"]))
    if "optimize_game_object" in req:
        add("mi.optimizeGameObjects = %s;" % _cs_bool(req["optimize_game_object"]))
    if "skin_weights" in req:
        add(
            "mi.skinWeights = (ModelImporterSkinWeights)EnumIndex("
            "typeof(ModelImporterSkinWeights), %s, 0);" % _cs_str(req["skin_weights"])
        )
    if "max_bones_per_vertex" in req:
        add("mi.maxBonesPerVertex = %d;" % int(req["max_bones_per_vertex"]))
    if "import_constraints" in req:
        add("mi.importConstraints = %s;" % _cs_bool(req["import_constraints"]))
    if "import_animation" in req:
        add("mi.importAnimation = %s;" % _cs_bool(req["import_animation"]))
    if "bake_animations" in req:
        # FIX: rig-setting — Unity 2022 tidak punya ModelImporter.bakeAnimations lagi,
        # flag "Bake Animations" ditulis lewat serialized property m_BakeSimulation.
        add(
            "SetSerializedBool(mi, %s, %s);  // Bake Animations"
            % (_cs_str("m_BakeSimulation"), _cs_bool(req["bake_animations"]))
        )
    if "resample_curves" in req:
        add("mi.resampleCurves = %s;" % _cs_bool(req["resample_curves"]))
    if "animation_compression" in req:
        add(
            "mi.animationCompression = (ModelImporterAnimationCompression)EnumIndex("
            "typeof(ModelImporterAnimationCompression), %s, 0);"
            % _cs_str(req["animation_compression"])
        )
    if "material_creation" in req:
        add(
            "mi.materialImportMode = (ModelImporterMaterialImportMode)EnumIndex("
            "typeof(ModelImporterMaterialImportMode), %s, 1);" % _cs_str(req["material_creation"])
        )
        if req["material_creation"] in ("LegacyImport", "Legacy"):
            add("mi.materialLocation = ModelImporterMaterialLocation.External;")
    if "material_naming" in req:
        add(
            "mi.materialName = (ModelImporterMaterialName)EnumIndex("
            "typeof(ModelImporterMaterialName), %s, 0);" % _cs_str(req["material_naming"])
        )
    if "material_search" in req:
        add(
            "mi.materialSearch = (ModelImporterMaterialSearch)EnumIndex("
            "typeof(ModelImporterMaterialSearch), %s, 0);" % _cs_str(req["material_search"])
        )
    if req.get("materials_folder"):
        add(
            "EnsureMaterialsFolder(mi, %s);" % _cs_str(req["materials_folder"])
        )

    expose = req.get("expose_bones")
    hidden = req.get("hidden_bones")
    if expose is not None:
        add("mi.extraExposedTransformPaths = new string[] { %s };"
            % ", ".join(_cs_str(b) for b in expose))
    elif hidden is not None:
        add("ApplyHiddenBones(mi, new string[] { %s });"
            % ", ".join(_cs_str(b) for b in hidden))
    elif "optimize_game_object" in req and req["optimize_game_object"]:
        add("// Optimize Game Object on tanpa daftar tulang: semua tulang tetap di-hide (default Unity).")

    if not lines:
        add("// tidak ada setting yang diminta — hanya laporan read-back")
    return "\n".join(lines)


def _helper_block() -> str:
    return r'''
    private static void SetSerializedBool(ModelImporter mi, string propertyPath, bool value)
    {
        // FIX: rig-setting — setting yang tidak lagi punya properti publik (mis. Bake
        // Animations) ditulis lewat SerializedObject supaya tetap tersimpan + reimport.
        SerializedObject so = new SerializedObject(mi);
        SerializedProperty prop = so.FindProperty(propertyPath);
        if (prop == null)
        {
            LogLines.Add("serialized property tidak ditemukan: " + propertyPath);
            return;
        }
        prop.boolValue = value;
        so.ApplyModifiedPropertiesWithoutUndo();
    }

    private static bool GetSerializedBool(ModelImporter mi, string propertyPath)
    {
        SerializedObject so = new SerializedObject(mi);
        SerializedProperty prop = so.FindProperty(propertyPath);
        if (prop == null) { return false; }
        return prop.boolValue;
    }

    private static void EnsureMaterialsFolder(ModelImporter mi, string folder)
    {
        // FIX: rig-setting — folder Materials wajib ada supaya material tidak hilang / pink.
        string projectRoot = Path.GetDirectoryName(Application.dataPath);
        if (string.IsNullOrEmpty(projectRoot)) { projectRoot = Directory.GetCurrentDirectory(); }
        string full = Path.Combine(projectRoot, folder.Replace("/", Path.DirectorySeparatorChar.ToString()));
        if (!Directory.Exists(full)) { Directory.CreateDirectory(full); }
        LogLines.Add("materials folder siap: " + folder);
        try { AssetDatabase.Refresh(); } catch (Exception) { }
    }

    private static void ApplyHiddenBones(ModelImporter mi, string[] hidden)
    {
        // FIX: rig-setting — daftar tulang yang di-hide saat Optimize Game Object on:
        // extraExposedTransformPaths = semua tulang DIKURANGI daftar hidden.
        HashSet<string> hide = new HashSet<string>();
        foreach (string name in hidden) { hide.Add(name); }
        List<string> expose = new List<string>();
        foreach (string path in CollectTransformPaths())
        {
            int slash = path.LastIndexOf('/');
            string leaf = slash >= 0 ? path.Substring(slash + 1) : path;
            if (hide.Contains(leaf) || hide.Contains(path)) { continue; }
            expose.Add(path);
        }
        mi.extraExposedTransformPaths = expose.ToArray();
        LogLines.Add("hidden bones: " + hidden.Length + " (expose " + expose.Count + ")");
    }
'''


def _build_rig_script(result_path: str, asset_arg: str, req: Dict[str, Any]) -> str:
    required = ", ".join(_cs_str(name) for name in RIG_SETTING_REQUIRED_HUMAN_BONES)
    body = _RIG_SETTING_SCRIPT_TEMPLATE
    body = body.replace("__RESULT__", _cs_verbatim(result_path))
    body = body.replace("__ASSET__", _cs_verbatim(asset_arg))
    body = body.replace("__REQUIRED_BONES__", required)
    body = body.replace("__APPLY_BLOCK__", _apply_block(req))
    body = body.replace("__HUMAN_MAP_BLOCK__", _human_map_block(req, asset_arg))
    # helper methods disisipkan sebelum penutup class
    marker = "    private static void WriteReport()"
    body = body.replace(marker, _helper_block() + "\n" + marker, 1)
    return body


def build_rig_setting_tool(service, root=None, base_module=None):
    """Instantiate tool ket-45: ``unity3d.coder.rig_setting``."""
    base = base_module
    if base is None:
        raise RuntimeError("rig_setting requires unity_tools base module")

    class RigSettingTool(base._UnityCliAssetTool):
        name = base.NAMESPACE + "rig_setting"
        description = (
            "Configure EVERY FBX Import setting of one model that already lives inside "
            "Assets/ (Model / Rig / Animation / Materials tab) in one Unity batchmode "
            "transaction, then reimport (SaveAndReimport + ImportAsset(ForceUpdate)) and "
            "verify the read-back. Model tab: scale_factor, convert_units, "
            "import_blend_shapes, import_visibility, import_cameras, import_lights, "
            "preserve_hierarchy, sort_hierarchy_by_name, mesh_compression "
            "(Off/Low/Medium/High). Rig tab: animation_type (None/Generic/Humanoid), "
            "avatar_definition (CreateFromThisModel/CopyFromOtherAvatar/NoAvatar), "
            "source_avatar, generic_root_node (Root Node for Generic), "
            "optimize_game_object, hidden_bones / expose_bones, skin_weights "
            "(Standard/Custom), max_bones_per_vertex (1/2/4), import_constraints. For "
            "Humanoid the tool writes an explicit humanDescription bone mapping (from "
            "HumanTrait.BoneName) and reports humanoid_mapping + humanoid_missing so an "
            "empty Avatar Configuration is never claimed as mapping. Animation tab: "
            "import_animation, bake_animations, resample_curves, animation_compression; the "
            "result lists every clip with duration + loop. Materials tab: material_creation "
            "(None/Standard/UseExternalMaterials(Legacy)), material_naming "
            "(BasedOnTextureName/BasedOnMaterialName/BasedOnModelNameAndMaterialName), "
            "material_search (Local/RecursiveUp/Everywhere), materials_folder (created when "
            "external). Always logs FBX path + Scale Factor + Animation Type + Avatar + "
            "clip count. Unity statuses: ok, FBX_NOT_FOUND, IMPORTER_MISMATCH, ERROR."
        )
        script_name = "AetherTools_RigSetting.cs"
        execute_method = "AetherTools_RigSetting.SetRigSetting"
        cli_timeout = 300
        log_name = "unity_rig_setting.log"
        temp_prefix = "aether_rig_setting_"
        asset_suffix = ".fbx"
        input_schema = {
            "type": "object",
            "properties": {
                "asset_path": {"type": "string", "description": "FBX inside Assets/, e.g. Assets/Models/Karakter.fbx"},
                "scale_factor": {"type": "number", "description": "Model tab Scale Factor: 1, 0.01 or 100"},
                "convert_units": {"type": "boolean"},
                "import_blend_shapes": {"type": "boolean"},
                "import_visibility": {"type": "boolean"},
                "import_cameras": {"type": "boolean"},
                "import_lights": {"type": "boolean"},
                "preserve_hierarchy": {"type": "boolean"},
                "sort_hierarchy_by_name": {"type": "boolean"},
                "mesh_compression": {"type": "string", "enum": ["Off", "Low", "Medium", "High"]},
                "animation_type": {"type": "string", "enum": ["None", "Generic", "Humanoid"]},
                "avatar_definition": {
                    "type": "string",
                    "enum": ["CreateFromThisModel", "CopyFromOtherAvatar", "NoAvatar"],
                },
                "source_avatar": {"type": "string", "description": "Avatar asset path when CopyFromOtherAvatar"},
                "generic_root_node": {"type": "string", "description": "Root Node for Generic ('' = None)"},
                "optimize_game_object": {"type": "boolean"},
                "hidden_bones": {"type": "array", "items": {"type": "string"}},
                "expose_bones": {"type": "array", "items": {"type": "string"}},
                "skin_weights": {"type": "string", "enum": ["Standard", "Custom"]},
                "max_bones_per_vertex": {"type": "integer", "enum": [1, 2, 4]},
                "import_constraints": {"type": "boolean"},
                "import_animation": {"type": "boolean"},
                "bake_animations": {"type": "boolean"},
                "resample_curves": {"type": "boolean"},
                "animation_compression": {
                    "type": "string",
                    "enum": ["Off", "KeyframeReduction", "KeyframeReductionAndCompression"],
                },
                "material_creation": {
                    "type": "string",
                    "enum": ["None", "Standard", "UseExternalMaterials(Legacy)"],
                },
                "material_naming": {
                    "type": "string",
                    "enum": [
                        "BasedOnTextureName",
                        "BasedOnMaterialName",
                        "BasedOnModelNameAndMaterialName",
                    ],
                },
                "material_search": {"type": "string", "enum": ["Local", "RecursiveUp", "Everywhere"]},
                "materials_folder": {"type": "string", "description": "Folder (Assets/...) created for external materials"},
                "editor_path": {"type": "string"},
            },
            "required": ["asset_path"],
        }

        @staticmethod
        def _status_reason(status: str, result: Dict[str, Any], asset: str) -> str:
            if status == "FBX_NOT_FOUND":
                return (
                    f"FBX '{asset}' tidak bisa dibaca Unity lewat AssetImporter.GetAtPath "
                    "(status Unity: FBX_NOT_FOUND) — pastikan file ada di dalam Assets/."
                )
            if status == "IMPORTER_MISMATCH":
                return (
                    f"Importer '{asset}' bukan ModelImporter "
                    f"(dapat: {result.get('importer') or '?'}) (status Unity: IMPORTER_MISMATCH)."
                )
            if status == "ERROR":
                return (
                    "Unity melaporkan error: "
                    f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
                )
            return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

        def _verify(self, req: Dict[str, Any], result: Dict[str, Any]) -> Tuple[List[str], Dict[str, Any]]:
            """Bandingkan read-back Unity dengan setting yang diminta."""
            problems: List[str] = []
            settings = result.get("settings") or {}
            if not isinstance(settings, dict):
                return ["read-back 'settings' dari Unity bukan object"], {}

            def expect_number(key: str) -> None:
                if key not in req:
                    return
                got = settings.get(key)
                try:
                    got_value = float(got)
                except Exception:
                    problems.append(f"{key} read-back tidak terbaca: {got!r}")
                    return
                if abs(got_value - float(req[key])) > 1e-4:
                    problems.append(f"{key} read-back {got_value!r} != diminta {req[key]!r}")

            def expect_bool(key: str) -> None:
                if key not in req:
                    return
                got = settings.get(key)
                if bool(got) != bool(req[key]):
                    problems.append(f"{key} read-back {got!r} != diminta {req[key]!r}")

            def expect_enum(key: str) -> None:
                if key not in req:
                    return
                got = str(settings.get(key) or "")
                if got != req[key]:
                    problems.append(f"{key} read-back {got!r} != diminta {req[key]!r}")

            # FIX: rig-setting — ModelImporterMaterialImportMode punya dua nama untuk
            # nilai yang sama (ImportStandard == LegacyImport == 1), jadi read-back Unity
            # bisa melaporkan nama lainnya; keduanya dianggap sama.
            if "material_creation" in req:
                def _norm_material_mode(value: str) -> str:
                    return (
                        "ImportStandard"
                        if value in ("ImportStandard", "LegacyImport")
                        else value
                    )

                got_mode = str(settings.get("material_creation") or "")
                if _norm_material_mode(got_mode) != _norm_material_mode(
                    str(req["material_creation"])
                ):
                    problems.append(
                        f"material_creation read-back {got_mode!r} != "
                        f"diminta {req['material_creation']!r}"
                    )

            expect_number("scale_factor")
            for key in (
                "convert_units",
                "import_blend_shapes",
                "import_visibility",
                "import_cameras",
                "import_lights",
                "preserve_hierarchy",
                "sort_hierarchy_by_name",
                "optimize_game_object",
                "import_constraints",
                "import_animation",
                "bake_animations",
                "resample_curves",
            ):
                expect_bool(key)
            for key in (
                "mesh_compression",
                "animation_type",
                "avatar_definition",
                "skin_weights",
                "animation_compression",
                "material_naming",
                "material_search",
            ):
                expect_enum(key)
            if "max_bones_per_vertex" in req:
                got = settings.get("max_bones_per_vertex")
                if int(got or 0) != int(req["max_bones_per_vertex"]):
                    problems.append(
                        f"max_bones_per_vertex read-back {got!r} != "
                        f"diminta {req['max_bones_per_vertex']!r}"
                    )
            if "generic_root_node" in req:
                got = str(settings.get("root_node") or "")
                if got != req["generic_root_node"]:
                    problems.append(
                        f"root_node read-back {got!r} != diminta {req['generic_root_node']!r}"
                    )
            if req.get("_external_legacy"):
                if str(settings.get("material_location") or "") != "External":
                    problems.append(
                        "material_location read-back "
                        f"{settings.get('material_location')!r}, seharusnya 'External' untuk "
                        "UseExternalMaterials(Legacy)"
                    )
            if req.get("animation_type") == "None":
                if result.get("avatar_name"):
                    problems.append(
                        "Animation Type None tetapi Unity masih punya Avatar "
                        f"'{result.get('avatar_name')}'"
                    )
            if req.get("animation_type") == "Human":
                mapping = result.get("humanoid_mapping") or {}
                if not isinstance(mapping, dict):
                    mapping = {}
                required_missing = mapping.get("__required_missing__") or []
                if required_missing:
                    problems.append(
                        "Avatar Configuration belum lengkap — tulang wajib Missing: "
                        + ", ".join(str(b) for b in required_missing)
                    )
                if not result.get("avatar_is_human"):
                    problems.append("Avatar bukan humanoid valid (avatar.isHuman = false)")
            return problems, settings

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
            if asset.suffix.lower() != ".fbx":
                return self._error(
                    f"File '{asset.name}' bukan .fbx — rig_setting hanya menerima model FBX.",
                    **context,
                )
            reason = self._deny_reason(asset)
            if reason:
                return self._error(reason, **context)
            if not asset.is_file():
                return self._error(f"FBX tidak ditemukan: {asset_arg}", **context)

            req, problems = _parse_request(arguments)
            if problems:
                return self._error(
                    "Argumen rig_setting tidak valid: " + "; ".join(problems), **context
                )
            context["requested"] = req

            editor, failure_payload = self._resolve_editor(arguments, context)
            if failure_payload is not None:
                return failure_payload
            lock_reason = base._unity_lock_message(self.bound_root)
            if lock_reason:
                return self._error(lock_reason, **context)

            run = self._invoke_unity(
                editor=editor,
                script_builder=lambda result_path: _build_rig_script(
                    str(result_path), asset_arg, req
                ),
            )
            setup_error = str(run.get("setup_error") or "")
            if setup_error:
                return self._error(setup_error, **context)

            status, error_payload = self._outcome(
                run,
                context=context,
                status_reason=lambda st, res: self._status_reason(st, res, asset_arg),
            )
            if error_payload is not None:
                return error_payload

            result = run.get("result") or {}
            verify_problems, settings = self._verify(req, result)
            if verify_problems:
                return self._error(
                    "Verifikasi rig_setting gagal: " + "; ".join(verify_problems),
                    unity_status=status,
                    unity_result=result,
                    log_tail=run.get("log_tail") or [],
                    **context,
                )

            mapping = result.get("humanoid_mapping") or {}
            if not isinstance(mapping, dict):
                mapping = {}
            required_missing = mapping.get("__required_missing__") or []
            mapped = {k: v for k, v in mapping.items() if not k.startswith("__")}

            return {
                "status": "ok",
                "tool": self.name,
                "asset": asset_arg,
                "requested": {k: v for k, v in req.items() if not k.startswith("_")},
                "settings": settings,
                "reimported": bool(result.get("reimported")),
                "clips": result.get("clips") or [],
                "avatar_name": result.get("avatar_name") or "",
                "avatar_is_human": bool(result.get("avatar_is_human")),
                "avatar_is_valid": bool(result.get("avatar_is_valid")),
                "humanoid_mapping": mapped,
                "humanoid_missing": result.get("humanoid_missing") or [],
                "humanoid_required_missing": required_missing,
                "humanoid_mapped_count": result.get("humanoid_mapped_count") or 0,
                "exposed_bones": result.get("exposed_bones") or [],
                "hidden_bones": result.get("hidden_bones") or [],
                "hidden_bone_count": result.get("hidden_bone_count") or 0,
                "log": result.get("log") or [],
                "import_settings_verified": True,
                "unity_status": status,
                "unity_result": result,
                "command": run.get("command"),
                "returncode": run.get("returncode"),
                "log_tail": run.get("log_tail") or [],
                "unity_launched": True,
            }

    return RigSettingTool(service, root=root)
