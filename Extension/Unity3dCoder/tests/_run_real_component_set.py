"""Bukti nyata 3 tool komponen BARU di project Unity test (I:\\Projek_Simulator\\My project).

Jalankan manual (BUKAN pytest, karena ini benar-benar membuka Unity batchmode):

    python Extension/Unity3dCoder/tests/_run_real_component_set.py

Yg dibuktikan (semua lewat jalur AETHER: extension.py -> register -> execute):
1. ``unity3d.coder.camera_set``              -> atur Camera di "Main Camera"
   (fov/near/far/clear_flags/background_color/depth), lalu BACA BALIK.
2. ``unity3d.coder.character_controller_set`` -> pasang CharacterController di
   "BalokKayu_ComponentsProof", lalu BACA BALIK.
3. ``unity3d.coder.navmesh_agent_set``       -> pasang NavMeshAgent di object
   yang sama, lalu BACA BALIK.

Object sisa (``BalokKayu_ComponentsProof``) SENGAJA ditinggal di scene test;
laporannya menyebut itu secara eksplisit.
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

CAMERA_TARGET = "Main Camera"
PROOF_OBJECT = "BalokKayu_ComponentsProof"

failures = []


def _load_service():
    sys.path.insert(0, str(EXT_DIR / "services"))
    import unity_service  # noqa: F401

    return sys.modules["unity_service"].Unity3dCoderService()


def _load_extension_module():
    spec = importlib.util.spec_from_file_location(
        "_aether_unity3d_coder_extension_component_proof", str(EXT_DIR / "extension.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


class _Config:
    def __init__(self, values):
        self._v = dict(values)

    def get(self, key, default=None):
        return self._v.get(key, default)

    def register(self, **kwargs):
        return None


class _Tools:
    def __init__(self):
        self.registered = []

    def register(self, tool):
        self.registered.append(tool)
        return tool


class _Context:
    def __init__(self, editor_path):
        self.tools = _Tools()
        self.config = _Config({"editor_path": editor_path})
        self.storage = None


def _existing_names(service):
    parsed = service.scene_parse(str(Path(UNITY_PROJECT) / SCENE_REL))
    if parsed.get("status") != "ok":
        return set()
    return {str(item.get("name", "")).strip() for item in parsed.get("game_objects", [])}


def _step(title):
    print()
    print("=" * 72)
    print(title)
    print("=" * 72)


def _report(prefix, values):
    for key, value in values.items():
        print(f"  {prefix:>7} {key:<20} = {value}")
    print()


def _expect(condition, message):
    if condition:
        print(f"  [OK] {message}")
    else:
        print(f"  [GAGAL] {message}")
        failures.append(message)


def main() -> int:
    service = _load_service()
    ext_mod = _load_extension_module()
    ctx = _Context(UNITY_EXE)
    ext = ext_mod.Unity3dCoderExtension()
    ext.enable(ctx, root=UNITY_PROJECT)
    tools_by_name = {tool.name: tool for tool in ctx.tools.registered}

    _step("STEP 0 — 3 tool baru ter-register lewat jalur extension.py")
    names = [tool.name for tool in ctx.tools.registered]
    print(f"total tool ter-register = {len(names)}")
    for wanted in (
        "unity3d.coder.camera_set",
        "unity3d.coder.character_controller_set",
        "unity3d.coder.navmesh_agent_set",
    ):
        _expect(wanted in names, f"{wanted} ada di registry")
    _expect("unity3d.coder.physics_set" in names, "tool lama physics_set tetap terdaftar")

    # STEP 0b: buat object bukti bila belum ada (scene_create, tool lama)
    _step(f"STEP 0b — siapkan object bukti '{PROOF_OBJECT}' (scene_create)")
    existing = _existing_names(service)
    if PROOF_OBJECT in existing:
        print(f"  {PROOF_OBJECT} sudah ada, lewati pembuatan")
    else:
        scene_mod = sys.modules["scene_tools"]
        create_tool = scene_mod.SceneCreateTool(service, root=UNITY_PROJECT)
        out = create_tool.execute(
            scene_path=SCENE_REL,
            game_object=PROOF_OBJECT,
            object_type="Cube",
            position={"x": 8, "y": 1, "z": 0},
            editor_path=UNITY_EXE,
        )
        print(f"  scene_create {PROOF_OBJECT}: status={out.get('status')}")
        if out.get("status") != "ok":
            print(json.dumps(out, indent=2)[:2000])
            return 1

    # ------------------------------------------------------------------
    # 1. camera_set di "Main Camera"
    # ------------------------------------------------------------------
    _step(f"STEP 1 — camera_set di '{CAMERA_TARGET}' (fov/near/far/clear_flags/bg/depth)")
    camera_tool = tools_by_name["unity3d.coder.camera_set"]
    camera_out = camera_tool.execute(
        asset_path=SCENE_REL,
        target=CAMERA_TARGET,
        fov=68.5,
        near=0.15,
        far=420.0,
        clear_flags="SolidColor",
        background_color="#2E4A6B",
        depth=-2.0,
        editor_path=UNITY_EXE,
    )
    print(json.dumps({k: v for k, v in camera_out.items() if k != "unity_result"}, indent=2)[:4000])
    if camera_out.get("status") != "ok":
        print("camera_set GAGAL — hentikan pembuktian.")
        return 1
    before = camera_out.get("before") or {}
    after = camera_out.get("after") or {}
    print("  Nilai Camera SEBELUM / SESUDAH:")
    _report("SEBELUM", before)
    _report("SESUDAH", after)
    _expect(abs((after.get("fov") or 0) - 68.5) < 1e-3, f"fov read-back {after.get('fov')} == 68.5")
    _expect(abs((after.get("near") or 0) - 0.15) < 1e-3, f"near read-back {after.get('near')} == 0.15")
    _expect(abs((after.get("far") or 0) - 420.0) < 1e-3, f"far read-back {after.get('far')} == 420")
    _expect(after.get("clear_flags") == "SolidColor", f"clear_flags read-back {after.get('clear_flags')}")
    _expect(abs((after.get("depth") or 0) - (-2.0)) < 1e-3, f"depth read-back {after.get('depth')} == -2")
    wanted_bg = (0x2E / 255.0, 0x4A / 255.0, 0x6B / 255.0, 1.0)
    for axis, wanted in (("bg_r", wanted_bg[0]), ("bg_g", wanted_bg[1]), ("bg_b", wanted_bg[2]), ("bg_a", wanted_bg[3])):
        _expect(
            abs((after.get(axis) or 0) - wanted) < 1e-2,
            f"{axis} read-back {after.get(axis)} ~= {wanted:.4f} (#2E4A6B)",
        )

    # ------------------------------------------------------------------
    # 2. character_controller_set di object bukti (komponen DIPASANG)
    # ------------------------------------------------------------------
    _step(f"STEP 2 — character_controller_set di '{PROOF_OBJECT}' (komponen baru)")
    cc_tool = tools_by_name["unity3d.coder.character_controller_set"]
    cc_out = cc_tool.execute(
        asset_path=SCENE_REL,
        target=PROOF_OBJECT,
        radius=0.45,
        height=1.85,
        center={"x": 0, "y": 0.9, "z": 0},
        slope_limit=42.5,
        step_offset=0.35,
        skin_width=0.09,
        editor_path=UNITY_EXE,
    )
    print(json.dumps({k: v for k, v in cc_out.items() if k != "unity_result"}, indent=2)[:4000])
    if cc_out.get("status") != "ok":
        print("character_controller_set GAGAL — hentikan pembuktian.")
        return 1
    _expect(cc_out.get("component_added") is True, "CharacterController baru dipasang (component_added=true)")
    cc_before = cc_out.get("before") or {}
    cc_after = cc_out.get("after") or {}
    print("  Nilai CharacterController SEBELUM / SESUDAH:")
    _report("SEBELUM", cc_before)
    _report("SESUDAH", cc_after)
    _expect(abs((cc_after.get("radius") or 0) - 0.45) < 1e-3, f"radius read-back {cc_after.get('radius')} == 0.45")
    _expect(abs((cc_after.get("height") or 0) - 1.85) < 1e-3, f"height read-back {cc_after.get('height')} == 1.85")
    _expect(abs((cc_after.get("center_y") or 0) - 0.9) < 1e-3, f"center.y read-back {cc_after.get('center_y')} == 0.9")
    _expect(abs((cc_after.get("slope_limit") or 0) - 42.5) < 1e-3, f"slope_limit read-back {cc_after.get('slope_limit')} == 42.5")
    _expect(abs((cc_after.get("step_offset") or 0) - 0.35) < 1e-3, f"step_offset read-back {cc_after.get('step_offset')} == 0.35")
    _expect(abs((cc_after.get("skin_width") or 0) - 0.09) < 1e-3, f"skin_width read-back {cc_after.get('skin_width')} == 0.09")

    # ------------------------------------------------------------------
    # 3. navmesh_agent_set di object bukti (komponen DIPASANG)
    # ------------------------------------------------------------------
    _step(f"STEP 3 — navmesh_agent_set di '{PROOF_OBJECT}' (komponen baru)")
    nav_tool = tools_by_name["unity3d.coder.navmesh_agent_set"]
    nav_out = nav_tool.execute(
        asset_path=SCENE_REL,
        target=PROOF_OBJECT,
        radius=0.55,
        height=1.75,
        speed=4.5,
        angular_speed=250.0,
        acceleration=11.0,
        stopping_distance=0.6,
        editor_path=UNITY_EXE,
    )
    print(json.dumps({k: v for k, v in nav_out.items() if k != "unity_result"}, indent=2)[:4000])
    if nav_out.get("status") != "ok":
        print("navmesh_agent_set GAGAL — hentikan pembuktian.")
        return 1
    _expect(nav_out.get("component_added") is True, "NavMeshAgent baru dipasang (component_added=true)")
    nav_before = nav_out.get("before") or {}
    nav_after = nav_out.get("after") or {}
    print("  Nilai NavMeshAgent SEBELUM / SESUDAH:")
    _report("SEBELUM", nav_before)
    _report("SESUDAH", nav_after)
    _expect(abs((nav_after.get("radius") or 0) - 0.55) < 1e-3, f"radius read-back {nav_after.get('radius')} == 0.55")
    _expect(abs((nav_after.get("height") or 0) - 1.75) < 1e-3, f"height read-back {nav_after.get('height')} == 1.75")
    _expect(abs((nav_after.get("speed") or 0) - 4.5) < 1e-3, f"speed read-back {nav_after.get('speed')} == 4.5")
    _expect(abs((nav_after.get("angular_speed") or 0) - 250.0) < 1e-3, f"angular_speed read-back {nav_after.get('angular_speed')} == 250")
    _expect(abs((nav_after.get("acceleration") or 0) - 11.0) < 1e-3, f"acceleration read-back {nav_after.get('acceleration')} == 11")
    _expect(abs((nav_after.get("stopping_distance") or 0) - 0.6) < 1e-3, f"stopping_distance read-back {nav_after.get('stopping_distance')} == 0.6")

    # ------------------------------------------------------------------
    # 4. verifikasi tambahan lewat scene_parse (read-only, tanpa Unity)
    # ------------------------------------------------------------------
    _step("STEP 4 — konfirmasi komponen lewat scene_parse (read-only)")
    parsed = service.scene_parse(str(Path(UNITY_PROJECT) / SCENE_REL))
    if parsed.get("status") == "ok":
        hosts = {
            str(item.get("name", "")).strip(): item.get("components") or []
            for item in parsed.get("game_objects", [])
        }
        proof_components = hosts.get(PROOF_OBJECT) or []
        camera_components = hosts.get(CAMERA_TARGET) or []
        print(f"  komponen '{PROOF_OBJECT}'  = {proof_components}")
        print(f"  komponen '{CAMERA_TARGET}' = {camera_components}")
        _expect("CharacterController" in proof_components, "CharacterController terlihat di scene_parse")
        _expect("NavMeshAgent" in proof_components, "NavMeshAgent terlihat di scene_parse")
        _expect("Camera" in camera_components, "Camera tetap ada di Main Camera")

    # ------------------------------------------------------------------
    # ringkasan
    # ------------------------------------------------------------------
    _step("RINGKASAN PEMBUKTIAN DI UNITY NYATA")
    print(f"camera_set               : {CAMERA_TARGET} -> fov {before.get('fov')} => {after.get('fov')}, near {before.get('near')} => {after.get('near')}, far {before.get('far')} => {after.get('far')}, clear_flags {before.get('clear_flags')} => {after.get('clear_flags')}, depth {before.get('depth')} => {after.get('depth')}")
    print(f"character_controller_set : {PROOF_OBJECT} -> komponen BARU; radius {cc_before.get('radius')} => {cc_after.get('radius')}, height {cc_before.get('height')} => {cc_after.get('height')}, center.y {cc_before.get('center_y')} => {cc_after.get('center_y')}, slope_limit {cc_before.get('slope_limit')} => {cc_after.get('slope_limit')}, step_offset {cc_before.get('step_offset')} => {cc_after.get('step_offset')}, skin_width {cc_before.get('skin_width')} => {cc_after.get('skin_width')}")
    print(f"navmesh_agent_set        : {PROOF_OBJECT} -> komponen BARU; radius {nav_before.get('radius')} => {nav_after.get('radius')}, height {nav_before.get('height')} => {nav_after.get('height')}, speed {nav_before.get('speed')} => {nav_after.get('speed')}, angular_speed {nav_before.get('angular_speed')} => {nav_after.get('angular_speed')}, acceleration {nav_before.get('acceleration')} => {nav_after.get('acceleration')}, stopping_distance {nav_before.get('stopping_distance')} => {nav_after.get('stopping_distance')}")
    print()
    print(f"CATATAN: object test '{PROOF_OBJECT}' SENGAJA ditinggal di scene test {SCENE_REL}")
    print("         beserta komponen CharacterController + NavMeshAgent-nya (dipakai ulang bukti berikutnya).")
    print()
    if failures:
        print(f"HASIL: {len(failures)} pemeriksaan GAGAL:")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("HASIL: SEMUA READ-BACK SESUAI PERMINTAAN (bukan cuma 'berhasil')")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
