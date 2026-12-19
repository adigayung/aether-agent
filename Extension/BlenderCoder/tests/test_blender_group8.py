"""Group 8 tests (partial): bind_weights, pose_set, anim_bake, anim_retarget.

Only these 4 tools are exercised (no full suite):
  1. registration + schema checks (no Blender needed)
  2. real headless Blender runs, all artifacts under out_tmp/:
     - bind_weights on the existing out_tmp/_bw_src.blend proof file
     - pose_set 45 deg rotation, bone rotation really changes
     - 2 keyframe animation then anim_bake, keyframe exists on every frame
     - second armature with different bone names, anim_retarget via mapping,
       target bone really moves
"""

from __future__ import annotations

import importlib.util
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

_THIS = Path(__file__).resolve()
EXT_DIR = _THIS.parents[1]
REPO_ROOT = _THIS.parents[3]

if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

SERVICE_PATH = EXT_DIR / "services" / "blender_service.py"
TOOLS_PATH = EXT_DIR / "tools" / "blender_tools.py"
ANIM_SCRIPT = EXT_DIR / "scripts" / "anim_model.py"
BIND_SCRIPT = EXT_DIR / "scripts" / "bind_weights.py"

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

OUT_TMP = REPO_ROOT / "out_tmp"
BW_SRC = OUT_TMP / "_bw_src.blend"

TOOL_NAMES = (
    "blender.coder.bind_weights",
    "blender.coder.pose_set",
    "blender.coder.anim_bake",
    "blender.coder.anim_retarget",
)


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


def _service_module():
    return _load_module(SERVICE_PATH, "_blender_test_group8_service")


def _tools_module():
    return _load_module(TOOLS_PATH, "_blender_test_group8_tools")


def _blender_exe() -> str:
    """Locate blender.exe the same way the service does (or skip)."""
    svc_mod = _service_module()
    service = svc_mod.BlenderCoderService()
    exe, _kind, tried = service._locate()  # noqa: SLF001
    if exe is None:
        pytest.skip(f"Blender tidak ditemukan: {tried}")
    return str(exe)


def _run_blender(exe: str, script: Path, args, timeout: int = 300):
    cmd = [exe, "--background", "--python", str(script), "--"]
    cmd.extend(str(a) for a in args)
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          timeout=timeout)
    out = proc.stdout or ""
    if JSON_BEGIN not in out or JSON_END not in out:
        raise AssertionError(
            "no JSON marker in Blender output:\nSTDOUT:\n%s\nSTDERR:\n%s"
            % (out[-4000:], (proc.stderr or "")[-2000:]))
    raw = out.split(JSON_BEGIN, 1)[1].split(JSON_END, 1)[0].strip()
    return json.loads(raw)


PROBE_FCURVES = '''
def _fcurves(action):
    legacy = getattr(action, "fcurves", None)
    if legacy is not None:
        return list(legacy)
    found = []
    for layer in getattr(action, "layers", None) or []:
        for strip in getattr(layer, "strips", None) or []:
            bags = getattr(strip, "channelbags", None)
            if bags is not None:
                for bag in bags:
                    found.extend(bag.fcurves)
                continue
            for slot in getattr(action, "slots", None) or []:
                bag = strip.channelbag(slot)
                if bag is not None:
                    found.extend(bag.fcurves)
    return found
'''


def _run_probe(exe: str, code: str, timeout: int = 300):
    """Run inline probe code inside Blender and return its JSON line."""
    probe = OUT_TMP / "_group8_probe.py"
    probe.write_text(code, encoding="utf-8")
    try:
        cmd = [exe, "--background", "--python", str(probe)]
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout)
        out = proc.stdout or ""
        if JSON_BEGIN not in out:
            raise AssertionError(
                "probe produced no JSON:\nSTDOUT:\n%s\nSTDERR:\n%s"
                % (out[-4000:], (proc.stderr or "")[-2000:]))
        raw = out.split(JSON_BEGIN, 1)[1].split(JSON_END, 1)[0].strip()
        return json.loads(raw)
    finally:
        try:
            probe.unlink()
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# registration / schema (no Blender needed)
# --------------------------------------------------------------------------- #
def test_group8_tools_registered_old_tools_untouched():
    tools_mod = _tools_module()
    tools = tools_mod.build_blender_tools(object())
    names = [t.name for t in tools]
    for name in TOOL_NAMES:
        assert name in names, f"missing tool {name}"
    assert len(names) == 46, f"expected 46 tools, got {len(names)}"
    for old in ("blender.coder.status", "blender.coder.inspect",
                "blender.coder.turntable", "blender.coder.animation_trim",
                "blender.coder.weight_limit"):
        assert old in names, f"old tool missing: {old}"


def test_group8_schemas():
    tools_mod = _tools_module()
    tools = {t.name: t for t in tools_mod.build_blender_tools(object())}

    bind = tools["blender.coder.bind_weights"].input_schema
    for key in ("path", "file", "mesh_name", "armature_name",
                "output_path", "outputs", "overwrite"):
        assert key in bind["properties"], key

    pose = tools["blender.coder.pose_set"].input_schema
    for key in ("path", "file", "pose", "poses", "armature_name", "frame",
                "output_path"):
        assert key in pose["properties"], key

    bake = tools["blender.coder.anim_bake"].input_schema
    for key in ("path", "file", "armature_name", "frame_start", "frame_end",
                "start", "end", "step", "output_path"):
        assert key in bake["properties"], key

    retarget = tools["blender.coder.anim_retarget"].input_schema
    for key in ("source_path", "target_path", "armature_name", "map",
                "mapping", "output_path", "outputs"):
        assert key in retarget["properties"], key


def test_group8_scripts_have_markers():
    for script in (ANIM_SCRIPT, BIND_SCRIPT):
        source = script.read_text(encoding="utf-8")
        assert JSON_BEGIN in source and JSON_END in source
    anim_src = ANIM_SCRIPT.read_text(encoding="utf-8")
    for word in ("pose_set", "anim_bake", "anim_retarget",
                 "source_without_target", "keyframes_after"):
        assert word in anim_src, word


# --------------------------------------------------------------------------- #
# real headless Blender proofs (artifacts in out_tmp only)
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def exe():
    return _blender_exe()


@pytest.fixture(scope="module")
def anim_rig():
    """Build a 2-bone armature with a 2-keyframe animation in out_tmp."""
    path = OUT_TMP / "_g8_anim_src.blend"
    exe = _blender_exe()
    code = '''
import bpy, json
bpy.ops.wm.read_factory_settings(use_empty=True)
arm_data = bpy.data.armatures.new("ArmData")
arm = bpy.data.objects.new("Armature", arm_data)
bpy.context.collection.objects.link(arm)
bpy.context.view_layer.objects.active = arm
bpy.ops.object.mode_set(mode="EDIT")
eb = arm_data.edit_bones
b1 = eb.new("Bone_Bawah"); b1.head = (0,0,0); b1.tail = (0,0,1)
b2 = eb.new("Bone_Atas"); b2.head = (0,0,1); b2.tail = (0,0,2)
b2.parent = b1; b2.use_connect = True
bpy.ops.object.mode_set(mode="POSE")
pb = arm.pose.bones["Bone_Atas"]
pb.rotation_mode = "XYZ"
pb.rotation_euler = (0,0,0)
pb.keyframe_insert("rotation_euler", frame=1)
pb.rotation_euler = (0,0,1.5708)
pb.keyframe_insert("rotation_euler", frame=5)
bpy.ops.object.mode_set(mode="OBJECT")
bpy.ops.wm.save_as_mainfile(filepath=r"%s")
print("%s")
print(json.dumps({"bones": [b.name for b in arm_data.bones]}))
print("%s")
''' % (path, JSON_BEGIN, JSON_END)
    data = _run_probe(exe, code)
    assert path.is_file()
    return path, data


def test_real_bind_weights_on_out_tmp_proof(exe, tmp_path):
    """bind_weights on the existing out_tmp proof file (headless)."""
    if not BW_SRC.is_file():
        pytest.skip("out_tmp/_bw_src.blend tidak ada")
    out_blend = OUT_TMP / "_g8_bw_out.blend"
    if out_blend.exists():
        out_blend.unlink()
    payload = _run_blender(
        exe, BIND_SCRIPT,
        ["--operasi", "bind_weights", "--input", str(BW_SRC),
         "--mesh", "Cylinder", "--armature", "Armature",
         "--output", str(out_blend)])
    assert payload["ok"] is True, payload
    report = payload["report"]
    assert report["weighted_vertex_count"] > 0, report
    assert report["unweighted_vertex_count"] == 0, report
    assert report["armature_modifier_count"] == 1, report
    assert report["bones_with_vertices"], report
    assert out_blend.is_file() and out_blend.stat().st_size > 0
    print("[bind_weights] verts=%d weighted=%d unweighted=%d bones=%s "
          "bytes=%d"
          % (report["vertex_count"], report["weighted_vertex_count"],
             report["unweighted_vertex_count"],
             report["bones_with_vertices"], out_blend.stat().st_size))


def test_real_pose_set_45_degrees(exe, anim_rig):
    """pose_set 45 deg on a bone and prove the rotation really changed."""
    src, _info = anim_rig
    out = OUT_TMP / "_g8_pose_out.blend"
    if out.exists():
        out.unlink()
    payload = _run_blender(
        exe, ANIM_SCRIPT,
        ["--operasi", "pose_set", "--input", str(src),
         "--armature", "Armature", "--pose", "Bone_Atas:0,0,45",
         "--frame", "1", "--output", str(out)])
    assert payload["ok"] is True, payload
    report = payload["report"]
    assert report["armature"] == "Armature"
    assert report["frame"] == 1.0
    assert len(report["poses"]) == 1
    assert report["poses"][0]["rotation_deg"] == [0.0, 0.0, 45.0]

    probe = '''
import bpy, json, math
bpy.ops.wm.open_mainfile(filepath=r"%s")
arm = bpy.data.objects["Armature"]
pb = arm.pose.bones["Bone_Atas"]
rot = [round(math.degrees(v), 3) for v in pb.rotation_euler]
print("%s")
print(json.dumps({"rotation_euler_deg": rot,
                  "rotation_mode": pb.rotation_mode}))
print("%s")
''' % (out, JSON_BEGIN, JSON_END)
    data = _run_probe(exe, probe)
    assert abs(data["rotation_euler_deg"][2] - 45.0) < 0.01, data
    assert out.is_file() and out.stat().st_size > 0
    print("[pose_set] rotation_euler_deg=%s bytes=%d"
          % (data["rotation_euler_deg"], out.stat().st_size))


def test_real_pose_set_missing_bone_lists_bones(exe, anim_rig):
    src, _info = anim_rig
    payload = _run_blender(
        exe, ANIM_SCRIPT,
        ["--operasi", "pose_set", "--input", str(src),
         "--armature", "Armature", "--pose", "Tidak_Ada:0,0,45"])
    assert payload["ok"] is False, payload
    assert "Tidak_Ada" in payload["error"]
    assert "Bone_Bawah" in payload["error"] and "Bone_Atas" in payload["error"]
    print("[pose_set missing bone] error=%s" % payload["error"])


def test_real_anim_bake_2_keyframes(exe, anim_rig):
    """anim_bake on the 2-keyframe animation: keyframe exists per frame."""
    src, _info = anim_rig
    out = OUT_TMP / "_g8_bake_out.blend"
    if out.exists():
        out.unlink()
    payload = _run_blender(
        exe, ANIM_SCRIPT,
        ["--operasi", "anim_bake", "--input", str(src),
         "--armature", "Armature", "--start", "1", "--end", "5",
         "--step", "1", "--output", str(out)])
    assert payload["ok"] is True, payload
    report = payload["report"]
    assert report["frame_start"] == 1.0 and report["frame_end"] == 5.0
    assert report["frame_count"] == 5
    assert report["keyframes_after"] > report["keyframes_before"], report
    assert report["bones_baked"] == 2

    probe = '''
import bpy, json
''' + PROBE_FCURVES + '''
bpy.ops.wm.open_mainfile(filepath=r"%s")
arm = bpy.data.objects["Armature"]
action = arm.animation_data.action
curves = _fcurves(action)
frames_by_curve = {}
for fc in curves:
    frames_by_curve[fc.data_path + "[X" + str(fc.array_index) + "]"] = sorted(
        {round(float(kp.co.x), 3) for kp in fc.keyframe_points})
print("%s")
print(json.dumps({"curve_count": len(curves),
                  "frames_by_curve": frames_by_curve}))
print("%s")
''' % (out, JSON_BEGIN, JSON_END)
    data = _run_probe(exe, probe)
    target_curve = 'pose.bones["Bone_Atas"].rotation_euler[X2]'
    assert target_curve in data["frames_by_curve"], data
    assert data["frames_by_curve"][target_curve] == [1.0, 2.0, 3.0, 4.0, 5.0]
    print("[anim_bake] frames=%d keyframes_before=%d keyframes_after=%d "
          "curves=%d frames_on_Bone_Atas.rotZ=%s"
          % (report["frame_count"], report["keyframes_before"],
             report["keyframes_after"], data["curve_count"],
             data["frames_by_curve"][target_curve]))


def test_real_anim_retarget_with_mapping(exe, anim_rig):
    """Second armature with different bone names, retarget via mapping."""
    src, _info = anim_rig
    dst = OUT_TMP / "_g8_retarget_dst.blend"
    if dst.exists():
        dst.unlink()
    # target armature: different bone names (Hip / Spine)
    code = '''
import bpy, json
bpy.ops.wm.read_factory_settings(use_empty=True)
arm_data = bpy.data.armatures.new("TargetData")
arm = bpy.data.objects.new("TargetRig", arm_data)
bpy.context.collection.objects.link(arm)
bpy.context.view_layer.objects.active = arm
bpy.ops.object.mode_set(mode="EDIT")
eb = arm_data.edit_bones
b1 = eb.new("Hip"); b1.head = (0,0,0); b1.tail = (0,0,1)
b2 = eb.new("Spine"); b2.head = (0,0,1); b2.tail = (0,0,2)
b2.parent = b1; b2.use_connect = True
bpy.ops.object.mode_set(mode="OBJECT")
bpy.ops.wm.save_as_mainfile(filepath=r"%s")
print("%s")
print(json.dumps({"target_bones": [b.name for b in arm_data.bones]}))
print("%s")
''' % (dst, JSON_BEGIN, JSON_END)
    _run_probe(exe, code)
    assert dst.is_file()

    out = OUT_TMP / "_g8_retarget_out.blend"
    if out.exists():
        out.unlink()
    payload = _run_blender(
        exe, ANIM_SCRIPT,
        ["--operasi", "anim_retarget", "--source", str(src),
         "--target", str(dst), "--map", "Bone_Bawah=Hip",
         "--map", "Bone_Atas=Spine", "--output", str(out)])
    assert payload["ok"] is True, payload
    report = payload["report"]
    assert report["mapped_count"] == 2, report
    assert report["mapping"] == {"Bone_Bawah": "Hip", "Bone_Atas": "Spine"}
    assert report["keyframes_copied"] > 0, report
    assert report["source_without_target"] == [], report
    assert report["target_without_source"] == [], report
    assert report["frame_count"] >= 2, report

    probe = '''
import bpy, json, math
''' + PROBE_FCURVES + '''
bpy.ops.wm.open_mainfile(filepath=r"%s")
arm = bpy.data.objects["TargetRig"]
action = arm.animation_data.action
scene = bpy.context.scene
scene.frame_set(1)
pb = arm.pose.bones["Spine"]
start = math.degrees(pb.rotation_euler.z)
scene.frame_set(5)
bpy.context.view_layer.update()
end = math.degrees(pb.rotation_euler.z)
print("%s")
print(json.dumps({"spine_rot_deg_f1": round(start, 3),
                  "spine_rot_deg_f5": round(end, 3),
                  "curve_count": len(_fcurves(action))}))
print("%s")
''' % (out, JSON_BEGIN, JSON_END)
    data = _run_probe(exe, probe)
    assert abs(data["spine_rot_deg_f5"] - data["spine_rot_deg_f1"]) > 1.0, data
    assert abs(data["spine_rot_deg_f5"] - 90.0) < 0.5, data
    print("[anim_retarget] mapped=%d keyframes=%d curves=%d "
          "spine_deg f1=%.3f f5=%.3f bytes=%d"
          % (report["mapped_count"], report["keyframes_copied"],
             data["curve_count"], data["spine_rot_deg_f1"],
             data["spine_rot_deg_f5"], out.stat().st_size))


def test_real_anim_retarget_reports_unmapped(exe, anim_rig):
    """Bones without a partner must be reported, not silently dropped."""
    src, _info = anim_rig
    dst = OUT_TMP / "_g8_retarget_dst.blend"
    if not dst.is_file():
        pytest.skip("target armature belum dibuat")
    payload = _run_blender(
        exe, ANIM_SCRIPT,
        ["--operasi", "anim_retarget", "--source", str(src),
         "--target", str(dst), "--map", "Bone_Atas=Spine",
         "--output", str(OUT_TMP / "_g8_retarget_partial.blend")])
    assert payload["ok"] is True, payload
    report = payload["report"]
    assert report["source_without_target"] == ["Bone_Bawah"], report
    assert report["target_without_source"] == ["Hip"], report
    print("[anim_retarget partial] source_without_target=%s "
          "target_without_source=%s"
          % (report["source_without_target"],
             report["target_without_source"]))
