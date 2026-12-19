"""Temporary proof harness: build a vertical cylinder + 2 stacked bone armature
in one .blend, then verify bind_weights results. NOT part of the project."""
import os
import sys
import math
import json

import bpy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "out_tmp")
SRC = os.path.join(OUT_DIR, "_bw_src.blend")


def build_source():
    bpy.ops.wm.read_factory_settings(use_empty=True)

    # vertical cylinder: radius 0.3, height 2 -> z from 0 to 2
    bpy.ops.mesh.primitive_cylinder_add(vertices=32, radius=0.3, depth=2.0,
                                        location=(0.0, 0.0, 1.0))
    mesh_obj = bpy.context.active_object
    mesh_obj.name = "Cylinder"

    # armature with two stacked bones
    arm_data = bpy.data.armatures.new("ArmatureData")
    arm_obj = bpy.data.objects.new("Armature", arm_data)
    bpy.context.collection.objects.link(arm_obj)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")
    eb = arm_data.edit_bones
    b1 = eb.new("Bone_Bawah")
    b1.head = (0.0, 0.0, 0.0)
    b1.tail = (0.0, 0.0, 1.0)
    b2 = eb.new("Bone_Atas")
    b2.head = (0.0, 0.0, 1.0)
    b2.tail = (0.0, 0.0, 2.0)
    b2.parent = b1
    b2.use_connect = True
    bpy.ops.object.mode_set(mode="OBJECT")

    bpy.ops.wm.save_as_mainfile(filepath=SRC)
    print("[proof] source written", SRC,
          "objects:", [(o.name, o.type) for o in bpy.data.objects])


def run_bind():
    """Import the bind_weights module and run it in-process."""
    sys.path.insert(0, os.path.join(ROOT, "Extension", "BlenderCoder", "scripts"))
    import bind_weights as bw
    report, _mesh = bw.bind_weights(
        SRC, "Cylinder", "Armature",
        [os.path.join(OUT_DIR, "_bw_out.blend")],
    )
    print("[proof] report:", json.dumps(report, ensure_ascii=False))
    return report


def check():
    bpy.ops.wm.open_mainfile(filepath=os.path.join(OUT_DIR, "_bw_out.blend"))
    mesh_obj = bpy.data.objects["Cylinder"]

    arm_mods = [m for m in mesh_obj.modifiers if m.type == "ARMATURE"]
    groups = {g.index: g.name for g in mesh_obj.vertex_groups}

    lower_major = 0
    upper_major = 0
    unweighted = 0
    lower_total = 0
    upper_total = 0

    for v in mesh_obj.data.vertices:
        weights = {groups.get(ge.group): ge.weight
                   for ge in v.groups if ge.weight > 0.0}
        if not weights:
            unweighted += 1
            continue
        best = max(weights, key=weights.get)
        if v.co.z < 1.0:
            lower_total += 1
            if best == "Bone_Bawah":
                lower_major += 1
        else:
            upper_total += 1
            if best == "Bone_Atas":
                upper_major += 1

    print("[proof] armature_modifier_count=%d" % len(arm_mods))
    print("[proof] total_verts=%d" % len(mesh_obj.data.vertices))
    print("[proof] lower_verts=%d lower_majority_to_Bone_Bawah=%d"
          % (lower_total, lower_major))
    print("[proof] upper_verts=%d upper_majority_to_Bone_Atas=%d"
          % (upper_total, upper_major))
    print("[proof] unweighted_verts=%d" % unweighted)
    print("[proof] vertex_groups=%s" % sorted(groups.values()))


build_source()
report = run_bind()
check()
bpy.ops.wm.quit_blender()
