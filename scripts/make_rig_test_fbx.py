"""Generate 3 rigged FBX test assets (Blender 3.5, run headless).

Usage: blender --background --python scripts/make_rig_test_fbx.py -- <out_dir>

The armature has the humanoid bones Unity's Avatar Builder needs
(Hips, Spine, Head, LeftHand, RightHand, LeftFoot, RightFoot) and one
animation clip ("Idle") so the Animation tab has something to list.
"""
import sys
import bpy
import math
from mathutils import Vector

out_dir = sys.argv[-1]
print("OUT_DIR", out_dir)

# -- clean scene ----------------------------------------------------------
bpy.ops.wm.read_factory_settings(use_empty=True)

# -- armature -------------------------------------------------------------
arm_data = bpy.data.armatures.new("Armature")
arm_obj = bpy.data.objects.new("Armature", arm_data)
bpy.context.collection.objects.link(arm_obj)
bpy.context.view_layer.objects.active = arm_obj
bpy.ops.object.mode_set(mode='EDIT')

eb = arm_data.edit_bones

def bone(name, head, tail, parent=None):
    b = eb.new(name)
    b.head = Vector(head)
    b.tail = Vector(tail)
    if parent is not None:
        b.parent = parent
        b.use_connect = False
    return b

hips = bone("Hips", (0, 0, 0.95), (0, 0, 1.05))
spine = bone("Spine", (0, 0, 1.05), (0, 0, 1.30), hips)
chest = bone("Chest", (0, 0, 1.30), (0, 0, 1.50), spine)
neck = bone("Neck", (0, 0, 1.50), (0, 0, 1.58), chest)
head = bone("Head", (0, 0, 1.58), (0, 0, 1.78), neck)
l_sh = bone("LeftShoulder", (0.03, 0, 1.45), (0.15, 0, 1.42), chest)
l_arm = bone("LeftUpperArm", (0.15, 0, 1.42), (0.25, 0, 1.14), l_sh)
l_fore = bone("LeftLowerArm", (0.25, 0, 1.14), (0.30, 0, 0.86), l_arm)
l_hand = bone("LeftHand", (0.30, 0, 0.86), (0.32, 0, 0.76), l_fore)
r_sh = bone("RightShoulder", (-0.03, 0, 1.45), (-0.15, 0, 1.42), chest)
r_arm = bone("RightUpperArm", (-0.15, 0, 1.42), (-0.25, 0, 1.14), r_sh)
r_fore = bone("RightLowerArm", (-0.25, 0, 1.14), (-0.30, 0, 0.86), r_arm)
r_hand = bone("RightHand", (-0.30, 0, 0.86), (-0.32, 0, 0.76), r_fore)
l_leg = bone("LeftUpperLeg", (0.09, 0, 0.92), (0.09, 0, 0.50), hips)
l_shin = bone("LeftLowerLeg", (0.09, 0, 0.50), (0.09, 0, 0.09), l_leg)
l_foot = bone("LeftFoot", (0.09, 0, 0.09), (0.09, 0.10, 0.02), l_shin)
r_leg = bone("RightUpperLeg", (-0.09, 0, 0.92), (-0.09, 0, 0.50), hips)
r_shin = bone("RightLowerLeg", (-0.09, 0, 0.50), (-0.09, 0, 0.09), r_leg)
r_foot = bone("RightFoot", (-0.09, 0, 0.09), (-0.09, 0.10, 0.02), r_shin)

bpy.ops.object.mode_set(mode='OBJECT')

# -- mesh (simple capsule-ish body, parented to armature with automatic weights)
bpy.ops.mesh.primitive_uv_sphere_add(radius=0.5, location=(0, 0, 0.9))
body = bpy.context.active_object
body.name = "Body"
body.scale = (0.35, 0.22, 1.0)

# apply scale so the mesh has real vertices in armature space
bpy.context.view_layer.objects.active = body
bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

# -- animate: simple rotation of an arm bone (creates one clip) -----------
arm_obj.animation_data_create()
action = bpy.data.actions.new("Idle")
arm_obj.animation_data.action = action

bpy.context.view_layer.objects.active = arm_obj
bpy.ops.object.mode_set(mode='POSE')
pb = arm_obj.pose.bones["LeftUpperArm"]
for frame, angle in ((1, 0.0), (30, math.radians(-45)), (60, 0.0)):
    pb.rotation_mode = 'XYZ'
    pb.rotation_euler = (angle, 0.0, 0.0)
    pb.keyframe_insert(data_path="rotation_euler", frame=frame)
bpy.ops.object.mode_set(mode='OBJECT')

# -- proxy geometry for the armature (Unity needs SkinnedMeshRenderer) -----
body.parent = arm_obj
mod = body.modifiers.new("Armature", 'ARMATURE')
mod.object = arm_obj
# vertex groups so skinning is real
for b in arm_data.bones:
    vg = body.vertex_groups.new(name=b.name)
    vg.add(range(len(body.data.vertices)), 0.0, 'REPLACE')
# simple weights: bind all vertices mostly to Hips/Spine
body.vertex_groups["Hips"].add(range(len(body.data.vertices)), 1.0, 'REPLACE')

for name in ("FBX_A_Humanoid", "FBX_B_Generic", "FBX_C_None"):
    path = f"{out_dir}/{name}.fbx"
    bpy.ops.object.select_all(action='SELECT')
    bpy.ops.export_scene.fbx(
        filepath=path,
        use_selection=False,
        object_types={'ARMATURE', 'MESH'},
        apply_scale_options='FBX_SCALE_ALL',
        bake_anim=True,
        add_leaf_bones=False,
        use_armature_deform_only=False,
    )
    print("WROTE", path)
