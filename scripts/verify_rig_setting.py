"""Verifikasi tool ``unity3d.coder.rig_setting`` pada 3 FBX test (Unity nyata, batchmode).

Hanya menjalankan tool rig_setting (bukan full test suite).
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

TOOLS_PATH = ROOT / "Extension" / "Unity3dCoder" / "tools" / "unity_tools.py"
RIG_PATH = ROOT / "Extension" / "Unity3dCoder" / "tools" / "rig_setting_tools.py"
SERVICE_PATH = ROOT / "Extension" / "Unity3dCoder" / "services" / "unity_service.py"

UNITY_ROOT = Path(r"C:\Users\Gayung\AppData\Local\Temp\opencode\AetherUnityTest")
EDITOR = r"C:\Program Files\Unity\Hub\Editor\2022.20f1\Editor\Unity.exe"
EDITOR = r"C:\Program Files\Unity\Hub\Editor\2022.3.20f1\Editor\Unity.exe"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    unity_tools = _load(TOOLS_PATH, "_rig_verify_unity_tools")
    rig_mod = _load(RIG_PATH, "_rig_verify_rig_tools")
    service_mod = _load(SERVICE_PATH, "_rig_verify_service")
    service = service_mod.Unity3dCoderService()
    try:
        service.editor_path = EDITOR
    except Exception:
        pass

    tool = rig_mod.build_rig_setting_tool(service, root=UNITY_ROOT, base_module=unity_tools)

    scenarios = [
        (
            "FBX_A_Humanoid",
            {
                "asset_path": "Assets/Models/FBX_A_Humanoid.fbx",
                "scale_factor": 1,
                "convert_units": True,
                "import_blend_shapes": True,
                "import_visibility": True,
                "import_cameras": False,
                "import_lights": False,
                "preserve_hierarchy": False,
                "sort_hierarchy_by_name": True,
                "mesh_compression": "Off",
                "animation_type": "Humanoid",
                "avatar_definition": "CreateFromThisModel",
                "optimize_game_object": False,
                "skin_weights": "Standard",
                "max_bones_per_vertex": 4,
                "import_constraints": False,
                "import_animation": True,
                "bake_animations": False,
                "resample_curves": True,
                "animation_compression": "KeyframeReduction",
                "material_creation": "Standard",
                "material_naming": "BasedOnMaterialName",
                "material_search": "Local",
                "editor_path": EDITOR,
            },
        ),
        (
            "FBX_B_Generic",
            {
                "asset_path": "Assets/Models/FBX_B_Generic.fbx",
                "scale_factor": 1,
                "convert_units": True,
                "import_blend_shapes": False,
                "import_visibility": False,
                "import_cameras": False,
                "import_lights": False,
                "preserve_hierarchy": True,
                "sort_hierarchy_by_name": False,
                "mesh_compression": "Low",
                "animation_type": "Generic",
                "avatar_definition": "NoAvatar",
                "generic_root_node": "Armature",
                "optimize_game_object": True,
                "hidden_bones": ["Spine", "Chest"],
                "skin_weights": "Standard",
                "max_bones_per_vertex": 2,
                "import_constraints": True,
                "import_animation": True,
                "bake_animations": True,
                "resample_curves": False,
                "animation_compression": "KeyframeReductionAndCompression",
                "material_creation": "UseExternalMaterials(Legacy)",
                "material_naming": "BasedOnTextureName",
                "material_search": "RecursiveUp",
                "materials_folder": "Assets/Models/Materials",
                "editor_path": EDITOR,
            },
        ),
        (
            "FBX_C_None",
            {
                "asset_path": "Assets/Models/FBX_C_None.fbx",
                "scale_factor": 1,
                "convert_units": False,
                "import_blend_shapes": False,
                "import_visibility": False,
                "import_cameras": False,
                "import_lights": False,
                "preserve_hierarchy": False,
                "sort_hierarchy_by_name": False,
                "mesh_compression": "Medium",
                "animation_type": "None",
                "avatar_definition": "NoAvatar",
                "optimize_game_object": False,
                "skin_weights": "Custom",
                "max_bones_per_vertex": 1,
                "import_constraints": False,
                "import_animation": False,
                "bake_animations": False,
                "resample_curves": False,
                "animation_compression": "Off",
                "material_creation": "None",
                "material_naming": "BasedOnMaterialName",
                "material_search": "Everywhere",
                "editor_path": EDITOR,
            },
        ),
    ]

    report = {}
    failures = 0
    for name, args in scenarios:
        print(f"=== {name} ===", flush=True)
        out = tool.execute(**args)
        report[name] = out
        print(json.dumps(out, indent=2, default=str)[:4000], flush=True)
        if out.get("status") != "ok":
            failures += 1

    # skenario e: ubah 2x (Humanoid -> Generic -> Humanoid) pada FBX_A
    print("=== FBX_A toggle Humanoid -> Generic -> Humanoid ===", flush=True)
    toggle = []
    base_a = dict(scenarios[0][1])
    for atype in ("Generic", "Humanoid"):
        args = dict(base_a)
        args["animation_type"] = atype
        args["avatar_definition"] = (
            "NoAvatar" if atype == "Generic" else "CreateFromThisModel"
        )
        out = tool.execute(**args)
        toggle.append({"animation_type": atype, "out": out})
        print(json.dumps(out, indent=2, default=str)[:2000], flush=True)
        if out.get("status") != "ok":
            failures += 1
    report["toggle"] = toggle

    # skenario scale: 1 -> 0.01 -> 100 -> 1 pada FBX_C, memastikan read-back konsisten
    print("=== FBX_C scale cycle 1 -> 0.01 -> 100 -> 1 ===", flush=True)
    scale_cycle = []
    base_c = dict(scenarios[2][1])
    for scale in (0.01, 100, 1):
        args = dict(base_c)
        args["scale_factor"] = scale
        out = tool.execute(**args)
        scale_cycle.append({"scale_factor": scale, "out": out})
        print(
            json.dumps(
                {
                    "requested": scale,
                    "status": out.get("status"),
                    "read_back": (out.get("settings") or {}).get("scale_factor"),
                    "reason": out.get("reason"),
                },
                indent=2,
            ),
            flush=True,
        )
        if out.get("status") != "ok":
            failures += 1
    report["scale_cycle"] = scale_cycle

    out_path = ROOT / ".aether" / "probe" / "rig_setting_verification.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print("REPORT:", out_path, flush=True)
    print("FAILURES:", failures, flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
