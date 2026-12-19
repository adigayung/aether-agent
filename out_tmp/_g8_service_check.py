"""Ad-hoc service-level check for the 4 new group-8 tools (headless Blender)."""
import importlib.util
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
EXT = REPO / "Extension" / "BlenderCoder"
sys.path.insert(0, str(REPO / "src"))

spec = importlib.util.spec_from_file_location(
    "_g8_svc", str(EXT / "services" / "blender_service.py"))
svc_mod = importlib.util.module_from_spec(spec)
sys.modules["_g8_svc"] = svc_mod
spec.loader.exec_module(svc_mod)

service = svc_mod.BlenderCoderService()
status = service.status()
print("[svc] blender available:", status.get("available"), status.get("version"))

out_dir = REPO / "out_tmp"

# 1. pose_set through the service
r = service.pose_set(
    path=str(out_dir / "_g8_anim_src.blend"),
    armature_name="Armature",
    pose=["Bone_Atas:0,0,45"],
    frame=1,
    output_path=str(out_dir / "_g8_svc_pose.blend"),
    overwrite=True,
)
print("[svc] pose_set:", r["status"], r.get("frame"),
      r.get("poses"), r.get("reason", ""))

# 2. anim_bake through the service
r = service.anim_bake(
    path=str(out_dir / "_g8_anim_src.blend"),
    armature_name="Armature",
    frame_start=1, frame_end=5, step=1,
    output_path=str(out_dir / "_g8_svc_bake.blend"),
    overwrite=True,
)
print("[svc] anim_bake:", r["status"], r.get("frame_count"),
      r.get("keyframes_before"), r.get("keyframes_after"), r.get("reason", ""))

# 3. anim_retarget through the service
r = service.anim_retarget(
    source_path=str(out_dir / "_g8_anim_src.blend"),
    target_path=str(out_dir / "_g8_retarget_dst.blend"),
    map=["Bone_Bawah=Hip", "Bone_Atas=Spine"],
    output_path=str(out_dir / "_g8_svc_retarget.blend"),
    overwrite=True,
)
print("[svc] anim_retarget:", r["status"], r.get("mapped_count"),
      r.get("keyframes_copied"), r.get("source_without_target"),
      r.get("reason", ""))

# 4. bind_weights through the service
r = service.bind_weights(
    path=str(out_dir / "_bw_src.blend"),
    mesh_name="Cylinder", armature_name="Armature",
    output_path=str(out_dir / "_g8_svc_bind.blend"),
    overwrite=True,
)
print("[svc] bind_weights:", r["status"], r.get("weighted_vertex_count"),
      r.get("unweighted_vertex_count"), r.get("reason", ""))

# 5. validation errors (no blender run)
r = service.pose_set(path=str(out_dir / "_g8_anim_src.blend"), pose=[],
                     output_path=str(out_dir / "x.blend"))
print("[svc] pose_set no pose:", r["status"], r["reason"][:60])
r = service.pose_set(path=str(out_dir / "_g8_anim_src.blend"),
                     pose=["Bone_Atas:0,0,45"],
                     output_path=str(out_dir / "_g8_anim_src.blend"))
print("[svc] pose_set same output:", r["status"], r["reason"][:60])
r = service.anim_retarget(source_path=str(out_dir / "_g8_anim_src.blend"),
                          target_path="", output_path=str(out_dir / "y.blend"))
print("[svc] retarget no target:", r["status"], r["reason"][:60])
