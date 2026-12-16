// temporary probe script (deleted after run)
using System;
using System.IO;
using System.Text;
using UnityEditor;

public static class AetherTools_Probe2
{
    public static void Run()
    {
        var sb = new StringBuilder();
        sb.AppendLine("MaterialImportMode: " + string.Join(",", Enum.GetNames(typeof(ModelImporterMaterialImportMode))));
        foreach (var n in Enum.GetNames(typeof(ModelImporterMaterialImportMode)))
        {
            sb.AppendLine("  " + n + " = " + (int)Enum.Parse(typeof(ModelImporterMaterialImportMode), n));
        }
        sb.AppendLine("IsDefined Standard: " + Enum.IsDefined(typeof(ModelImporterMaterialImportMode), "Standard"));
        sb.AppendLine("IsDefined Legacy: " + Enum.IsDefined(typeof(ModelImporterMaterialImportMode), "Legacy"));
        sb.AppendLine("IsDefined LegacyImport: " + Enum.IsDefined(typeof(ModelImporterMaterialImportMode), "LegacyImport"));
        File.WriteAllText("J:\\AETHER_DI_EDIT\\aether-agent\\.aether\\probe\\probe2.txt", sb.ToString());
    }
}
