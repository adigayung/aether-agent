// temporary probe script (deleted after run)
using System;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using UnityEditor;
using UnityEngine;

public static class AetherTools_Probe
{
    public static void Run()
    {
        var sb = new StringBuilder();
        sb.AppendLine("=== ModelImporter properties ===");
        foreach (var p in typeof(ModelImporter).GetProperties(BindingFlags.Public | BindingFlags.Instance | BindingFlags.DeclaredOnly).OrderBy(x => x.Name))
        {
            sb.AppendLine(p.Name + " : " + p.PropertyType.Name + " write=" + p.CanWrite);
        }
        sb.AppendLine("=== enums ===");
        sb.AppendLine("AvatarSetup: " + string.Join(",", Enum.GetNames(typeof(ModelImporterAvatarSetup))));
        sb.AppendLine("AnimationType: " + string.Join(",", Enum.GetNames(typeof(ModelImporterAnimationType))));
        sb.AppendLine("MaterialLocation: " + string.Join(",", Enum.GetNames(typeof(ModelImporterMaterialLocation))));
        sb.AppendLine("MaterialName: " + string.Join(",", Enum.GetNames(typeof(ModelImporterMaterialName))));
        sb.AppendLine("MaterialSearch: " + string.Join(",", Enum.GetNames(typeof(ModelImporterMaterialSearch))));
        sb.AppendLine("MeshCompression: " + string.Join(",", Enum.GetNames(typeof(ModelImporterMeshCompression))));
        sb.AppendLine("AnimationCompression: " + string.Join(",", Enum.GetNames(typeof(ModelImporterAnimationCompression))));
        sb.AppendLine("SkinWeights: " + string.Join(",", Enum.GetNames(typeof(ModelImporterSkinWeights))));
        sb.AppendLine("=== serialized props (fbx) ===");
        string asset = "Assets/Models/FBX_A_Humanoid.fbx";
        var imp = AssetImporter.GetAtPath(asset) as ModelImporter;
        if (imp == null) { sb.AppendLine("NO IMPORTER for " + asset); }
        else
        {
            var so = new SerializedObject(imp);
            var it = so.GetIterator();
            while (it.NextVisible(true))
            {
                string extra = "";
                try
                {
                    if (it.propertyType == SerializedPropertyType.Boolean) extra = " = " + it.boolValue;
                    else if (it.propertyType == SerializedPropertyType.String) extra = " = " + it.stringValue;
                    else if (it.propertyType == SerializedPropertyType.Enum) extra = " = " + it.enumValueIndex + " (" + it.enumNames[it.enumValueIndex] + ")";
                    else if (it.propertyType == SerializedPropertyType.Float) extra = " = " + it.floatValue;
                    else if (it.propertyType == SerializedPropertyType.Integer) extra = " = " + it.intValue;
                }
                catch { }
                sb.AppendLine(it.propertyPath + " [" + it.propertyType + "]" + extra);
            }
            sb.AppendLine("=== assets at path ===");
            foreach (var o in AssetDatabase.LoadAllAssetsAtPath(asset))
            {
                sb.AppendLine(o.GetType().Name + " :: " + o.name);
                if (o is Avatar av)
                {
                    var hd = imp.humanDescription;
                    sb.AppendLine("  humanDescription.human count=" + (hd.human == null ? -1 : hd.human.Length));
                    if (hd.human != null)
                    {
                        foreach (var hb in hd.human)
                        {
                            sb.AppendLine("   human " + hb.humanName + " -> '" + hb.boneName + "'");
                        }
                    }
                    sb.AppendLine("  avatar.isValid=" + av.isValid + " isHuman=" + av.isHuman);
                }
            }
        }
        sb.AppendLine("=== refs ===");
        sb.AppendLine("reflection: " + (typeof(ModelImporter).GetProperty("maxBonesPerVertex") != null ? "has maxBonesPerVertex" : "no maxBonesPerVertex"));
        File.WriteAllText(Path.Combine(Path.GetTempPath(), "aether_probe.txt"), sb.ToString());
    }
}
