"""Bukti nyata 2 tool baru di project Unity test (I:\\Projek_Simulator\\My project).

Jalankan manual (BUKAN pytest, karena ini benar-benar membuka Unity batchmode):
    python Extension/Unity3dCoder/tests/_run_real_lod_animator.py

Yg dibuktikan:
1. unity3d.coder.lod_group_set  -> bikin LODGroup 2 level di 1 object scene,
   lalu baca balik jumlah levelnya (scene_parse + read-back Unity).
2. unity3d.coder.animator_create -> bikin AnimatorController baru dari clip
   yang ada, lalu baca balik nama state-nya.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXT_DIR = HERE.parent
REPO_ROOT = HERE.parents[2]

sys.path.insert(0, str(EXT_DIR / "tools"))
sys.path.insert(0, str(REPO_ROOT / "src"))

UNITY_PROJECT = r"I:\Projek_Simulator\My project"
UNITY_EXE = r"C:\Program Files\Unity\Hub\Editor\2022.3.20f1\Editor\Unity.exe"

SCENE_REL = "Assets/Scenes/SampleScene.unity"
CLIP_FBX = "Assets/Models/Nathan/rp_nathan_animated_003_walking.fbx"
CLIP_NAME = "Take 001"

PARENT_LOD = "BalokKayu"          # object dgn MeshRenderer di scene test
LOD_LEVEL_A = "BalokKayu_LOD0"    # dibuat oleh script ini (cube, anak BalokKayu)
LOD_LEVEL_B = "BalokKayu_LOD1"    # dibuat oleh script ini (cube, anak BalokKayu)
CONTROLLER_REL = "Assets/Animators/AetherTest_Nathan.controller"


def _load_service():
    sys.path.insert(0, str(EXT_DIR / "services"))
    import unity_service  # noqa: F401

    return sys.modules["unity_service"].Unity3dCoderService()


def _load_tools():
    """Muat lod_animator_tools lewat import normal (scene_tools SATU copy)."""
    import lod_animator_tools  # noqa: F401

    return sys.modules["lod_animator_tools"]


def _load_scene_tools():
    """Muat scene_tools lewat import normal (jangan duplikat modul)."""
    import scene_tools  # noqa: F401

    return sys.modules["scene_tools"]


def _existing_names(service, scene_rel: str):
    parsed = service.scene_parse(str(Path(UNITY_PROJECT) / scene_rel))
    if parsed.get("status") != "ok":
        return set()
    return {str(item.get("name", "")).strip() for item in parsed.get("game_objects", [])}


def main() -> int:
    service = _load_service()
    tools = _load_tools()

    # --- 0. buat 2 object kandidat renderer via scene_create ------------------
    print("=" * 72)
    print("STEP 0 — bikin 2 object LOD (scene_create, lewat CLI Unity)")
    print("=" * 72)
    scene_mod = _load_scene_tools()
    for name, x in ((LOD_LEVEL_A, 3), (LOD_LEVEL_B, 6)):
        if name in _existing_names(service, SCENE_REL):
            print(f"scene_create {name}: sudah ada, lewati")
            continue
        tool = scene_mod.SceneCreateTool(service, root=UNITY_PROJECT)
        out = tool.execute(
            scene_path=SCENE_REL,
            game_object=name,
            object_type="Cube",
            position={"x": x, "y": 1, "z": 0},
            parent=PARENT_LOD,
            editor_path=UNITY_EXE,
        )
        print(
            f"scene_create {name}: status={out.get('status')} "
            f"game_object={out.get('game_object')}"
        )
        if out.get("status") != "ok":
            print(json.dumps(out, indent=2)[:2000])
            return 1

    # --- 1. lod_group_set: 2 level di PARENT_LOD -------------------------------
    # Renderernya = 2 cube anak (BalokKayu_LOD0/LOD1) di bawah BalokKayu.
    print()
    print("=" * 72)
    print("STEP 1 — lod_group_set: LODGroup 2 level (LOD0/LOD1) di 1 object")
    print("=" * 72)
    lod_tool = tools.LodGroupSetTool(service, root=UNITY_PROJECT)
    lod_out = lod_tool.execute(
        asset_path=SCENE_REL,
        target=PARENT_LOD,
        lods=[
            {"renderers": [LOD_LEVEL_A], "transition": 60},
            {"renderers": [LOD_LEVEL_B], "transition": 30},
        ],
        editor_path=UNITY_EXE,
    )
    print(json.dumps(lod_out, indent=2)[:3000])
    if lod_out.get("status") != "ok":
        return 1

    level_count = lod_out.get("level_count")
    print()
    print(f">>> READ-BACK: jumlah level LODGroup = {level_count}")
    print(f">>> levels = {[(l['level'], l['renderers'], l['transition']) for l in lod_out['levels']]}")

    # verifikasi tambahan lewat scene_parse (read-only, tanpa Unity)
    parsed = service.scene_parse(str(Path(UNITY_PROJECT) / SCENE_REL))
    if parsed.get("status") == "ok":
        hosts = [
            item for item in parsed.get("game_objects", []) if item.get("name") == PARENT_LOD
        ]
        for host in hosts:
            comps = host.get("components") or []
            print(f">>> scene_parse: komponen '{PARENT_LOD}' = {comps}")

    # --- 2. animator_create: controller dari clip yang ada -------------------
    print()
    print("=" * 72)
    print("STEP 2 — animator_create: controller baru dari clip FBX Nathan")
    print("=" * 72)
    anim_tool = tools.AnimatorCreateTool(service, root=UNITY_PROJECT)
    controller_path = Path(UNITY_PROJECT) / CONTROLLER_REL
    existed = controller_path.is_file()
    anim_out = anim_tool.execute(
        controller_path=CONTROLLER_REL,
        clips=[
            {"path": CLIP_FBX, "clip": CLIP_NAME, "state": "Walk"},
            {"path": CLIP_FBX, "clip": CLIP_NAME, "state": "Run"},
        ],
        default_state="Walk",
        parameters=[{"name": "isRunning", "type": "Bool"}],
        transitions=["Walk>Run:isRunning"],
        overwrite=existed,
        editor_path=UNITY_EXE,
    )
    print(json.dumps(anim_out, indent=2)[:3000])
    if anim_out.get("status") != "ok":
        return 1

    print()
    print(f">>> READ-BACK: jumlah state = {anim_out.get('state_count')}")
    print(f">>> nama state = {anim_out.get('states')}")
    print(f">>> state default = {anim_out.get('default_state')}")

    # --- ringkasan -------------------------------------------------------------
    print()
    print("=" * 72)
    print("RINGKASAN")
    print("=" * 72)
    print(f"lod_group_set   : level_count={level_count} (harus 2)")
    print(f"animator_create: state_count={anim_out.get('state_count')} (harus 2), "
          f"states={anim_out.get('states')} (harus ['Walk', 'Run']), "
          f"default={anim_out.get('default_state')} (harus Walk)")
    ok = level_count == 2 and anim_out.get("state_count") == 2 and anim_out.get("states") == ["Walk", "Run"]
    print("HASIL:", "SEMUA SESUAI" if ok else "ADA YANG TIDAK SESUAI")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
