// FIX: rig-setting — batchmode PlayMode-equivalent check for the 3 rig test FBX.
// Deleted after the run; writes results to .aether/probe/playmode_result.json
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

public static class AetherTools_RigPlayCheck
{
    private const string OutPath = @"J:\AETHER_DI_EDIT\aether-agent\.aether\probe\playmode_result.json";

    public static void Run()
    {
        var sb = new StringBuilder();
        sb.Append("{");
        string[] paths = new string[]
        {
            "Assets/Models/FBX_A_Humanoid.fbx",
            "Assets/Models/FBX_B_Generic.fbx",
            "Assets/Models/FBX_C_None.fbx"
        };
        bool first = true;
        foreach (string asset in paths)
        {
            if (!first) { sb.Append(", "); }
            first = false;
            sb.Append("\"" + Path.GetFileNameWithoutExtension(asset) + "\": ");
            string entry;
            try { entry = Check(asset); }
            catch (Exception ex) { entry = "{\"status\":\"ERROR\",\"reason\":\"" + ex.GetType().Name + ": " + ex.Message.Replace("\"", "'") + "\"}"; }
            sb.Append(entry);
        }
        sb.Append("}");
        File.WriteAllText(OutPath, sb.ToString(), new UTF8Encoding(false));
    }

    private static string Check(string asset)
    {
        var parts = new List<string>();
        ModelImporter mi = AssetImporter.GetAtPath(asset) as ModelImporter;
        GameObject prefab = AssetDatabase.LoadAssetAtPath<GameObject>(asset);
        if (mi == null || prefab == null)
        {
            return "{\"status\":\"MISSING\"}";
        }

        // simulate PlayMode: create a fresh scene, instantiate the imported model
        var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
        GameObject go = PrefabUtility.InstantiatePrefab(prefab) as GameObject;
        Vector3 origin = go.transform.position;

        Renderer[] renderers = go.GetComponentsInChildren<Renderer>(true);
        float maxExtent = 0f;
        float height = 0f;
        Bounds b = new Bounds(go.transform.position, Vector3.zero);
        bool hasBounds = false;
        foreach (Renderer r in renderers)
        {
            if (r == null) { continue; }
            if (!hasBounds) { b = r.bounds; hasBounds = true; } else { b.Encapsulate(r.bounds); }
            maxExtent = Mathf.Max(maxExtent, r.bounds.size.magnitude);
            height = Mathf.Max(height, r.bounds.size.y);
        }

        // skala relatif terhadap ukuran sumber: model PlayMode harus tidak raksasa/kecil
        float worldHeight = hasBounds ? b.size.y : 0f;

        // animation: ambil clip pertama lalu sample pada dua waktu, ukur perubahan bone
        AnimationClip clip = null;
        foreach (UnityEngine.Object o in AssetDatabase.LoadAllAssetsAtPath(asset))
        {
            AnimationClip c = o as AnimationClip;
            if (c == null || c.name.StartsWith("__preview__")) { continue; }
            clip = c;
            break;
        }
        float boneDelta = 0f;
        string animatedBone = "";
        float clipDuration = clip != null ? clip.length : 0f;
        if (clip != null)
        {
            Transform t = FindDeep(go.transform, "LeftUpperArm");
            if (t != null)
            {
                clip.SampleAnimation(go, 0f);
                Quaternion q0 = t.localRotation;
                clip.SampleAnimation(go, Mathf.Min(0.5f, clipDuration * 0.5f));
                Quaternion q1 = t.localRotation;
                boneDelta = Quaternion.Angle(q0, q1);
                animatedBone = t.name;
            }
        }
        bool animationPlays = clip != null && boneDelta > 0.5f;

        // Animator component presence check (PlayMode would drive it)
        Animator animator = go.GetComponent<Animator>();

        parts.Add("\"status\": \"ok\"");
        parts.Add("\"animationType\": \"" + mi.animationType + "\"");
        parts.Add("\"avatarSetup\": \"" + mi.avatarSetup + "\"");
        parts.Add("\"scaleFactor\": " + mi.globalScale.ToString("R", CultureInfo.InvariantCulture));
        parts.Add("\"rendererCount\": " + renderers.Length);
        parts.Add("\"worldHeight\": " + worldHeight.ToString("R", CultureInfo.InvariantCulture));
        parts.Add("\"maxExtent\": " + maxExtent.ToString("R", CultureInfo.InvariantCulture));
        parts.Add("\"scaleNormal\": " + (worldHeight > 0.2f && worldHeight < 5f ? "true" : "false"));
        parts.Add("\"clipName\": \"" + (clip != null ? clip.name : "") + "\"");
        parts.Add("\"clipDuration\": " + clipDuration.ToString("R", CultureInfo.InvariantCulture));
        parts.Add("\"animatedBone\": \"" + animatedBone + "\"");
        parts.Add("\"boneRotationDelta\": " + boneDelta.ToString("R", CultureInfo.InvariantCulture));
        parts.Add("\"animationPlays\": " + (animationPlays ? "true" : "false"));
        parts.Add("\"hasAnimator\": " + (animator != null ? "true" : "false"));
        parts.Add("\"origin\": \"" + origin.x.ToString(CultureInfo.InvariantCulture) + "," + origin.y.ToString(CultureInfo.InvariantCulture) + "," + origin.z.ToString(CultureInfo.InvariantCulture) + "\"");
        return "{" + string.Join(", ", parts.ToArray()) + "}";
    }

    private static Transform FindDeep(Transform root, string name)
    {
        foreach (Transform t in root.GetComponentsInChildren<Transform>(true))
        {
            if (t.name == name) { return t; }
        }
        return null;
    }
}
