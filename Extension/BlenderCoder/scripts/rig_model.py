"""In-Blender script: procedural humanoid rig (v1) + automatic weights.

Run by ``BlenderCoderService.run_script`` as::

    blender --background --python <this script> -- <in> <out> <fmt> \
<pose_mode> <forward_axis> <armature_name> <report_deformation_test>

Arguments
---------
``in``      source 3D file (read only, never written)
``out``     output file, format from its extension (fbx/glb/obj/blend)
``fmt``     one of ``fbx``, ``glb``, ``obj``, ``blend`` (same exporters as
            ``transform_model.py`` / ``export_model.py``)
``pose_mode``               auto | t_pose | a_pose | arms_down
``forward_axis``            auto | +Y | -Y | +X | -X
``armature_name``           name of the created armature object
``report_deformation_test`` "true"/"false" — run the pose test, then reset

The tool builds a FIXED 19 bone humanoid skeleton:

    Hips, Spine, Chest, Neck, Head,
    UpperArm.L, ForeArm.L, Hand.L, UpperArm.R, ForeArm.R, Hand.R,
    UpperLeg.L, LowerLeg.L, Foot.L, Toe.L, UpperLeg.R, LowerLeg.R,
    Foot.R, Toe.R

Landmarks come from geometry (crotch / knee / ankle) and from the audit
percentages of the mesh height (chest, neck, head base).  Weights come from
Blender's bone-heat automatic weights — no Rigify, no envelope fallback.
Geometry, materials and UVs are never modified: only vertex groups and one
Armature modifier are added.  If anything is rejected (no mesh, several
meshes, armature already present, ambiguous axis/pose, no crotch, absurd
bounding box, automatic weights failed) the script reports a clear error and
writes NO output file.
"""

import json
import math
import os
import sys

import bpy
from mathutils import Matrix, Vector

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

SUPPORTED_FORMATS = (".fbx", ".obj", ".gltf", ".glb", ".blend")

MAX_INFLUENCES = 4

#: Weight cleanup (Task 9C).  The midline band is RELATIVE to the mesh height
#: (never an absolute number), so the same rule works for a 1.8 m and a 0.2 m
#: character: |lateral offset from the torso centre| <= 0.035 * height is
#: treated as "near the midline" and may share .L/.R weights (pelvis, crotch).
MIDLINE_HALF_BAND_PCT = 0.035

#: Region above the neck landmark may only be weighted by these bones.
HEAD_REGION_BONES = ("Head", "Neck", "Chest")
#: ... and these arm bones are stripped from that region.
HEAD_REGION_ARM_BONES = (
    "UpperArm.L", "ForeArm.L", "Hand.L",
    "UpperArm.R", "ForeArm.R", "Hand.R",
)

#: Audit (Task 9A) percentages of the mesh height, measured from the ground.
PCT_CHEST = 0.72
PCT_NECK = 0.845
PCT_HEAD_BASE = 0.885
PCT_KNEE = 0.285
PCT_HIPS_OFFSET = 0.08

#: Task 9D landmark proportions (anatomy starting points).
#: Arm segments as fractions of the shoulder -> fingertip distance.
ARM_UPPER_PCT = 0.42
ARM_FORE_PCT = 0.33
ARM_HAND_PCT = 0.25
#: UpperLeg head sits this fraction of the mesh height ABOVE the crotch
#: (hip joint), staying below the Hips head.
HIP_JOINT_OFFSET_PCT = 0.035
#: Ball joint (Foot tail / Toe head) as a fraction of ankle -> shoe tip.
FOOT_BALL_PCT = 0.75

#: Pose thresholds (arm angle from horizontal, degrees).
T_POSE_MAX_DEG = 20.0
A_POSE_MAX_DEG = 60.0

#: (name, parent) — exact 19 bone skeleton, in creation order.
BONE_SPECS = (
    ("Hips", None),
    ("Spine", "Hips"),
    ("Chest", "Spine"),
    ("Neck", "Chest"),
    ("Head", "Neck"),
    ("UpperArm.L", "Chest"),
    ("ForeArm.L", "UpperArm.L"),
    ("Hand.L", "ForeArm.L"),
    ("UpperArm.R", "Chest"),
    ("ForeArm.R", "UpperArm.R"),
    ("Hand.R", "ForeArm.R"),
    ("UpperLeg.L", "Hips"),
    ("LowerLeg.L", "UpperLeg.L"),
    ("Foot.L", "LowerLeg.L"),
    ("Toe.L", "Foot.L"),
    ("UpperLeg.R", "Hips"),
    ("LowerLeg.R", "UpperLeg.R"),
    ("Foot.R", "LowerLeg.R"),
    ("Toe.R", "Foot.R"),
)

LEFT_BONES = ("UpperArm.L", "ForeArm.L", "Hand.L", "UpperLeg.L", "LowerLeg.L", "Foot.L", "Toe.L")
RIGHT_BONES = ("UpperArm.R", "ForeArm.R", "Hand.R", "UpperLeg.R", "LowerLeg.R", "Foot.R", "Toe.R")

FORWARD_AXES = {
    "+Y": Vector((0.0, 1.0, 0.0)),
    "-Y": Vector((0.0, -1.0, 0.0)),
    "+X": Vector((1.0, 0.0, 0.0)),
    "-X": Vector((-1.0, 0.0, 0.0)),
}

POSE_MODES = ("auto", "t_pose", "a_pose", "arms_down")


class RigRejected(Exception):
    """A clear, user facing rejection (no output file is written)."""


def emit(payload):
    sys.stdout.write("\n" + JSON_BEGIN + "\n")
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.write(JSON_END + "\n")
    sys.stdout.flush()


def _take_argv():
    argv = sys.argv
    if "--" in argv:
        return argv[argv.index("--") + 1 :]
    return []


def _r(value, digits=6):
    return round(float(value), digits)


def _rv(vec, digits=6):
    return [_r(v, digits) for v in vec]


# --------------------------------------------------------------------------- #
# Load / export (same helpers + settings as transform_model.py)
# --------------------------------------------------------------------------- #
def _drop_bone_shape_helpers():
    """Remove the icosphere the glTF importer adds as a bone display shape."""
    shapes = set()
    for obj in bpy.data.objects:
        if obj.type != "ARMATURE":
            continue
        for pbone in obj.pose.bones:
            if pbone.custom_shape is not None:
                shapes.add(pbone.custom_shape)
    for shape in shapes:
        try:
            bpy.data.objects.remove(shape, do_unlink=True)
        except Exception:  # noqa: BLE001 - helper cleanup is best effort
            pass


def _custom_shape_objects():
    """Objects used only as bone display shapes (glTF importer adds one)."""
    shapes = set()
    for obj in bpy.data.objects:
        if obj.type != "ARMATURE":
            continue
        for pbone in obj.pose.bones:
            if pbone.custom_shape is not None:
                shapes.add(pbone.custom_shape.name)
    return shapes


def load_file(path, ext):
    """Open/import a 3D file into a single clean scene."""
    if ext == ".blend":
        bpy.ops.wm.open_mainfile(filepath=path)
        return
    bpy.ops.wm.read_factory_settings(use_empty=True)
    for scene in list(bpy.data.scenes):
        if scene != bpy.context.scene:
            bpy.data.scenes.remove(scene)
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    if ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=path)
    elif ext in (".gltf", ".glb"):
        bpy.ops.import_scene.gltf(filepath=path)
        _drop_bone_shape_helpers()
    else:
        raise ValueError("Format '%s' tidak didukung script rig" % ext)


def export_fbx_unity(output, selected_only=False):
    """FBX with Unity-friendly axes/scale; names and armature untouched."""
    kwargs = dict(
        filepath=output,
        use_selection=bool(selected_only),
        axis_forward="-Z",
        axis_up="Y",
        apply_unit_scale=True,
        apply_scale_options="FBX_SCALE_ALL",
        bake_space_transform=False,
        add_leaf_bones=False,
        object_types={"EMPTY", "MESH", "ARMATURE", "OTHER"},
        use_mesh_modifiers=False,
        mesh_smooth_type="FACE",
        embed_textures=True,
        path_mode="COPY",
        use_custom_props=False,
        bake_anim=False,
    )
    try:
        bpy.ops.export_scene.fbx(**kwargs)
    except TypeError as exc:
        raise RuntimeError("Operator export_scene.fbx menolak parameter: %s" % exc)


def export_glb(output, selected_only=False):
    """Binary glTF (.glb) with materials + textures packed."""
    kwargs = dict(
        filepath=output,
        export_format="GLB",
        use_selection=bool(selected_only),
        export_materials="EXPORT",
        export_image_format="AUTO",
        export_animations=False,
        export_skins=True,
        export_yup=True,
        export_apply=False,
        export_cameras=False,
        export_lights=False,
    )
    try:
        bpy.ops.export_scene.gltf(**kwargs)
    except TypeError as exc:
        raise RuntimeError("Operator export_scene.gltf menolak parameter: %s" % exc)


def export_obj(output, selected_only=False):
    """Wavefront OBJ + MTL."""
    kwargs = dict(
        filepath=output,
        export_materials=True,
        export_selected_objects=bool(selected_only),
        apply_modifiers=False,
    )
    try:
        bpy.ops.wm.obj_export(**kwargs)
    except TypeError as exc:
        raise RuntimeError("Operator wm.obj_export menolak parameter: %s" % exc)


def export_blend(output, selected_only=False):
    """Save a copy of the scene as .blend (current session file untouched)."""
    del selected_only
    bpy.ops.wm.save_as_mainfile(filepath=output, copy=True)


EXPORTERS = {
    "fbx": export_fbx_unity,
    "glb": export_glb,
    "obj": export_obj,
    "blend": export_blend,
}


# --------------------------------------------------------------------------- #
# Scene helpers
# --------------------------------------------------------------------------- #
def _live_objects():
    shapes = _custom_shape_objects()
    return [obj for obj in bpy.data.objects if obj.name not in shapes]


def _mesh_objects():
    return [obj for obj in _live_objects() if obj.type == "MESH"]


def _armature_objects():
    return [obj for obj in _live_objects() if obj.type == "ARMATURE"]


def _world_vertices(mesh_obj):
    """All vertex positions of ``mesh_obj`` in world space."""
    matrix = mesh_obj.matrix_world
    return [matrix @ v.co for v in mesh_obj.data.vertices]


def _bbox(points):
    xs = [p.x for p in points]
    ys = [p.y for p in points]
    zs = [p.z for p in points]
    return (min(xs), max(xs)), (min(ys), max(ys)), (min(zs), max(zs))


def _scene_metrics():
    meshes = _mesh_objects()
    vertices = sum(len(m.data.vertices) for m in meshes)
    triangles = 0
    for m in meshes:
        m.data.calc_loop_triangles()
        triangles += len(m.data.loop_triangles)
    return {
        "objects": len(_live_objects()),
        "meshes": len(meshes),
        "armatures": len(_armature_objects()),
        "vertices": vertices,
        "triangles": triangles,
        "materials": len(bpy.data.materials),
        "has_uv": bool(meshes) and all(bool(m.data.uv_layers) for m in meshes),
    }


def _select_only(active):
    for obj in bpy.data.objects:
        obj.select_set(False)
    if active is not None:
        active.select_set(True)
        bpy.context.view_layer.objects.active = active


# --------------------------------------------------------------------------- #
# Landmarks
# --------------------------------------------------------------------------- #
def _axis_name(vec):
    for name, direction in FORWARD_AXES.items():
        if (vec - direction).length < 1e-4:
            return name
    return ""


def _side_axis(extents):
    """The horizontal axis with the largest extent is the left-right axis."""
    # extents: {"X": width, "Y": depth} — Z is up.
    if extents["X"] >= extents["Y"]:
        return "X", "Y"
    return "Y", "X"


def _unit(axis, sign=1.0):
    if axis == "X":
        return Vector((sign, 0.0, 0.0))
    if axis == "Y":
        return Vector((0.0, sign, 0.0))
    return Vector((0.0, 0.0, sign))


def _axis_index(axis):
    return 0 if axis == "X" else 1


def _band(points, z_lo, z_hi):
    return [p for p in points if z_lo <= p.z <= z_hi]


def _band_center(points, axis_index):
    values = [p[axis_index] for p in points]
    return (min(values) + max(values)) / 2.0


def _detect_forward(points, z_min, height, lr_axis, fwd_axis):
    """Forward from the head band and the foot band; reject if they disagree."""
    fwd_index = _axis_index(fwd_axis)
    head = _band(points, z_min + 0.85 * height, z_min + 1.00 * height)
    feet = _band(points, z_min, z_min + 0.10 * height)
    if not head or not feet:
        raise RigRejected(
            "forward_axis auto ambigu: band kepala atau band kaki tidak berisi "
            "vertex (head=%d, feet=%d)." % (len(head), len(feet))
        )
    body = _band(points, z_min + 0.35 * height, z_min + 0.70 * height)
    if not body:
        raise RigRejected(
            "forward_axis auto ambigu: band badan (35-70%% tinggi) kosong."
        )
    body_center = _band_center(body, fwd_index)
    head_center = _band_center(head, fwd_index)
    feet_center = _band_center(feet, fwd_index)
    head_sign = 1.0 if head_center >= body_center else -1.0
    feet_sign = 1.0 if feet_center >= body_center else -1.0
    if abs(head_center - body_center) < 1e-6 or abs(feet_center - body_center) < 1e-6:
        raise RigRejected(
            "forward_axis auto ambigu: band kepala dan band kaki tidak "
            "menunjukkan arah depan yang jelas (head_offset=%.6f, "
            "feet_offset=%.6f)." % (head_center - body_center, feet_center - body_center)
        )
    if head_sign != feet_sign:
        raise RigRejected(
            "forward_axis auto ambigu: band kepala dan band kaki bertentangan "
            "(head=%+.4f, feet=%+.4f pada sumbu %s)."
            % (head_center - body_center, feet_center - body_center, fwd_axis)
        )
    name = ("+" if head_sign > 0 else "-") + fwd_axis
    del lr_axis
    return FORWARD_AXES[name], name, {
        "head_band_offset": _r(head_center - body_center),
        "feet_band_offset": _r(feet_center - body_center),
    }


def _torso_silhouette(points, z_min, height, lr_index):
    """Centre + half width of the torso.

    The centre is the median lateral coordinate of the whole mesh (robust
    against asymmetric limb poses).  The torso half width comes from the lower
    body band (hips + legs, well below the arms) as the 95th percentile of
    |lateral - centre|, capped at 22% of the mesh height.
    """
    values = sorted(p[lr_index] for p in points)
    centre = values[len(values) // 2]
    lower = _band(points, z_min + 0.22 * height, z_min + 0.48 * height)
    if not lower:
        lower = _band(points, z_min + 0.10 * height, z_min + 0.60 * height)
    if not lower:
        lower = points
    offsets = sorted(abs(p[lr_index] - centre) for p in lower)
    index = min(len(offsets) - 1, int(len(offsets) * 0.95))
    # Task 9C: cap tightened from 0.22 to 0.16 * height.  In an arms_down pose
    # the hanging hands fall into the lower-body band and used to push the
    # torso half width out to the arm span, which hid the arms from
    # _arm_points (pose auto then reported a_pose / no arms).  A human torso
    # half width never exceeds ~0.16 * height, so the cap is safe.
    half = min(offsets[index], 0.16 * height)
    return centre, max(half, 0.02 * height)


def _arm_points(points, z_min, height, lr_index, centre, waist_half):
    """Arm vertices: shoulder band vertices OUTSIDE the torso silhouette."""
    band = _band(points, z_min + 0.50 * height, z_min + 0.95 * height)
    if not band:
        raise RigRejected(
            "pose_mode auto tidak bisa ditentukan: band bahu (50-95%% tinggi) "
            "tidak berisi vertex."
        )
    limit = max(waist_half * 1.02, 1e-4)
    arm_points = [p for p in band if abs(p[lr_index] - centre) > limit]
    return arm_points


def _pca_angle_deg(arm_points, lr_axis, centre):
    """Arm angle from horizontal (degrees) from per-side PCA of the arms."""
    lr_index = _axis_index(lr_axis)
    if len(arm_points) < 3:
        raise RigRejected(
            "pose_mode auto tidak bisa ditentukan: segmentasi gap lengan hanya "
            "menemukan %d vertex lengan (minimal 3 untuk PCA)." % len(arm_points)
        )
    sides = [
        [p for p in arm_points if (p[lr_index] - centre) * sign > 0.0]
        for sign in (-1.0, 1.0)
    ]
    angles = []
    for group in sides:
        if len(group) < 3:
            continue
        n = float(len(group))
        mean_lr = sum(p[lr_index] for p in group) / n
        mean_z = sum(p.z for p in group) / n
        sll = sum((p[lr_index] - mean_lr) ** 2 for p in group)
        szz = sum((p.z - mean_z) ** 2 for p in group)
        slz = sum((p[lr_index] - mean_lr) * (p.z - mean_z) for p in group)
        if sll + szz <= 1e-12:
            continue
        angle = 0.5 * math.atan2(2.0 * slz, sll - szz)
        deg = abs(math.degrees(angle))
        if deg > 90.0:
            deg = 180.0 - deg
        angles.append(deg)
    if not angles:
        raise RigRejected(
            "pose_mode auto tidak bisa ditentukan: PCA sudut lengan gagal "
            "(titik lengan degeneratif)."
        )
    return sum(angles) / float(len(angles))


def _classify_pose(angle_deg):
    if angle_deg <= T_POSE_MAX_DEG:
        return "t_pose"
    if angle_deg <= A_POSE_MAX_DEG:
        return "a_pose"
    return "arms_down"


def _crotch_height(points, z_min, height, lr_axis):
    """Geometry crotch: lowest Z where the centre of the body becomes solid.

    Near the ground only the two legs exist, so the centre line (the lateral
    midpoint of the torso) has NO vertices close to it. Scanning up in z bins,
    the first bin that contains a vertex within ``tol`` of that centre line is
    the crotch. If the centre line is already solid near the ground there is
    no leg gap at all, so the crotch cannot be detected.
    """
    lr_index = _axis_index(lr_axis)
    body = _band(points, z_min + 0.35 * height, z_min + 0.70 * height) or points
    values = [p[lr_index] for p in body]
    centre = (min(values) + max(values)) / 2.0
    tol = max(0.012 * height, 1e-4)

    bins = 60
    step = height / bins
    filled = [False] * bins
    for point in points:
        if abs(point[lr_index] - centre) > tol:
            continue
        index = int((point.z - z_min) / step)
        index = max(0, min(bins - 1, index))
        filled[index] = True

    low_bins = max(1, int(bins * 0.08))
    if any(filled[:low_bins]):
        raise RigRejected(
            "crotch/pelvis tidak terdeteksi: bagian tengah tubuh sudah terisi "
            "sejak dasar mesh (tidak ada celah di antara kedua kaki)."
        )
    for index in range(low_bins, bins):
        if filled[index]:
            return z_min + index * step
    raise RigRejected(
        "crotch/pelvis tidak terdeteksi: garis tengah tubuh tidak pernah "
        "terisi (pelvis tidak berada di antara kedua kaki)."
    )


def _limb_center(points, lr_index, side_sign, z_lo, z_hi, fallback):
    """Average lateral position of the leg chain on one side."""
    selected = [p for p in points
                if (p[lr_index] - 0.0) * side_sign > 0.0 and z_lo <= p.z <= z_hi]
    if not selected:
        return fallback
    return sum(p[lr_index] for p in selected) / float(len(selected))


def _median(values):
    """Median of a list (``None`` when the list is empty)."""
    ordered = sorted(values)
    if not ordered:
        return None
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return 0.5 * (ordered[middle - 1] + ordered[middle])


def _leg_axis(points, z_min, height, lr_index, fwd_index, centre, side_sign):
    """Lateral + forward axis of one leg from the mesh cross sections.

    Samples the thigh, knee, calf and ankle bands on ONE side of the torso
    and takes the median of every cross section centre.  No shoulder width is
    used: the leg axis comes only from the leg geometry itself.
    """
    lateral_min = 0.004 * height
    samples = []
    bands = (
        ("thigh", z_min + 0.31 * height, z_min + 0.38 * height),
        ("knee", z_min + 0.25 * height, z_min + 0.31 * height),
        ("calf", z_min + 0.14 * height, z_min + 0.22 * height),
        ("ankle", z_min + 0.02 * height, z_min + 0.06 * height),
    )
    for name, z_lo, z_hi in bands:
        selected = [p for p in points
                    if z_lo <= p.z <= z_hi and p[lr_index] * side_sign > lateral_min]
        if not selected:
            continue
        lateral = _median([p[lr_index] for p in selected])
        forward = _median([p[fwd_index] for p in selected])
        samples.append({
            "region": name,
            "lateral": lateral,
            "forward": forward,
            "count": len(selected),
        })
    if not samples:
        return {
            "lateral": None,
            "forward": None,
            "samples": [],
            "by_region": {},
            "source": "fallback",
        }
    by_region = {s["region"]: s for s in samples}
    return {
        "lateral": _median([s["lateral"] for s in samples]),
        "forward": _median([s["forward"] for s in samples]),
        "samples": samples,
        "by_region": by_region,
        "source": "mesh cross section median",
    }


def _silhouette_contains(points, joint, z_band, lr_index, fwd_index, side_sign,
                         lateral_min):
    """True when ``joint`` lies inside the limb silhouette at its own z.

    The silhouette is the bounding box of the mesh vertices on the same side
    within ``joint.z +/- z_band``: the joint's lateral AND forward coordinate
    must fall inside that box.
    """
    selected = [p for p in points
                if abs(p.z - joint.z) <= z_band
                and p[lr_index] * side_sign > lateral_min]
    if not selected:
        # coarse meshes may have no vertex in the thin band: widen it until
        # the limb silhouette at that height is sampled (max 3x the band)
        for factor in (2.0, 3.0, 5.0, 8.0):
            selected = [p for p in points
                        if abs(p.z - joint.z) <= z_band * factor
                        and p[lr_index] * side_sign > lateral_min]
            if selected:
                break
    if not selected:
        return False
    lr_values = [p[lr_index] for p in selected]
    fwd_values = [p[fwd_index] for p in selected]
    return (
        min(lr_values) - 1e-6 <= joint[lr_index] <= max(lr_values) + 1e-6
        and min(fwd_values) - 1e-6 <= joint[fwd_index] <= max(fwd_values) + 1e-6
    )


def _foot_extent(points, z_min, height, lr_index, fwd_index, fwd_sign,
                 side_sign, ankle_z):
    """Forward extent of the shoe mesh on one side (below the ankle)."""
    lateral_min = 0.004 * height
    selected = [p for p in points
                if p.z <= ankle_z + 0.01 * height
                and p[lr_index] * side_sign > lateral_min]
    if not selected:
        return None
    values = [p[fwd_index] * fwd_sign for p in selected]
    return {
        "tip_forward": max(values),
        "heel_forward": min(values),
        "count": len(selected),
    }


# --------------------------------------------------------------------------- #
# Skeleton construction
# --------------------------------------------------------------------------- #
def _build_armature(armature_name, landmarks, lr_axis, fwd_vec):
    arm_data = bpy.data.armatures.new(armature_name)
    arm_obj = bpy.data.objects.new(armature_name, arm_data)
    bpy.context.scene.collection.objects.link(arm_obj)
    _select_only(arm_obj)
    bpy.ops.object.mode_set(mode="EDIT")

    bones = {}
    for name, parent in BONE_SPECS:
        head, tail = landmarks["bone_points"][name]
        bone = arm_data.edit_bones.new(name)
        bone.head = head
        bone.tail = tail
        bone.use_deform = True
        bones[name] = bone
    for name, parent in BONE_SPECS:
        if parent:
            bones[name].parent = bones[parent]
            bones[name].use_connect = False
    # consistent roll: the armature's forward axis defines the bone roll.
    for name, _parent in BONE_SPECS:
        bone = bones[name]
        bone.align_roll(fwd_vec)
    bpy.ops.object.mode_set(mode="OBJECT")
    return arm_obj


def _bone_report(arm_obj):
    rows = []
    for name, _parent in BONE_SPECS:
        bone = arm_obj.data.bones.get(name)
        if bone is None:
            continue
        rows.append({
            "name": name,
            "parent": bone.parent.name if bone.parent else None,
            "head": _rv(bone.head_local),
            "tail": _rv(bone.tail_local),
            "length": _r(bone.length),
            "use_deform": bool(bone.use_deform),
        })
    return rows


# --------------------------------------------------------------------------- #
# Weights
# --------------------------------------------------------------------------- #
def _vertex_weight_rows(mesh_obj):
    """{vertex_index: {group_name: weight}} for every vertex."""
    index_to_name = {vg.index: vg.name for vg in mesh_obj.vertex_groups}
    rows = {}
    for vertex in mesh_obj.data.vertices:
        entry = {}
        for group in vertex.groups:
            name = index_to_name.get(group.group)
            if name is None:
                continue
            if group.weight > 0.0:
                entry[name] = float(group.weight)
        rows[vertex.index] = entry
    return rows


def _count_unweighted(rows):
    return sum(1 for entry in rows.values() if not entry)


def _nearest_bone_name(position, arm_obj, bone_names):
    best_name = None
    best_distance = None
    for name in bone_names:
        bone = arm_obj.data.bones.get(name)
        if bone is None:
            continue
        head = arm_obj.matrix_world @ bone.head_local
        tail = arm_obj.matrix_world @ bone.tail_local
        segment = tail - head
        length_sq = segment.length_squared
        if length_sq <= 1e-12:
            closest = head
        else:
            t = (position - head).dot(segment) / length_sq
            t = max(0.0, min(1.0, t))
            closest = head + segment * t
        distance = (position - closest).length
        if best_distance is None or distance < best_distance:
            best_distance = distance
            best_name = name
    return best_name


def _assign_nearest_bone(mesh_obj, arm_obj, bone_names, vertex_index, position):
    name = _nearest_bone_name(position, arm_obj, bone_names)
    if name is None:
        return None
    group = mesh_obj.vertex_groups.get(name)
    if group is None:
        group = mesh_obj.vertex_groups.new(name=name)
    group.add([vertex_index], 1.0, "REPLACE")
    return name


def _limit_and_normalize(mesh_obj, rows, max_influences=MAX_INFLUENCES):
    """Keep the largest ``max_influences`` weights per vertex and normalize."""
    groups = {vg.name: vg for vg in mesh_obj.vertex_groups}
    removed = 0
    for vertex_index, entry in rows.items():
        if not entry:
            continue
        ordered = sorted(entry.items(), key=lambda kv: kv[1], reverse=True)
        keep = ordered[:max_influences]
        drop = ordered[max_influences:]
        for name, _weight in drop:
            group = groups.get(name)
            if group is not None:
                group.remove([vertex_index])
            removed += 1
        total = sum(weight for _name, weight in keep)
        if total <= 1e-9:
            continue
        for name, weight in keep:
            group = groups.get(name)
            if group is None:
                continue
            group.add([vertex_index], weight / total, "REPLACE")
    return removed


def _max_influences(rows):
    return max((len(entry) for entry in rows.values()), default=0)


def _bleed_report(rows, offsets=None, half_band=None):
    """Cross side bleed + head-to-arm bleed on the fixed weights.

    ``offsets`` (lateral offset of every vertex from the torso centre) and
    ``half_band`` (the relative midline threshold) are optional; when given,
    the remaining cross-side bleed is split into "inside the midline band"
    (allowed) and "outside" (must be 0 after cleanup).
    """
    cross_count = 0
    cross_max = 0.0
    head_arm_max = 0.0
    outside_count = 0
    outside_max = 0.0
    for vertex_index, entry in rows.items():
        left = sum(w for name, w in entry.items() if name in LEFT_BONES)
        right = sum(w for name, w in entry.items() if name in RIGHT_BONES)
        if left > 0.0 and right > 0.0:
            cross_count += 1
            shared = min(left, right)
            cross_max = max(cross_max, shared)
            if offsets is not None and half_band is not None:
                if abs(offsets.get(vertex_index, 0.0)) > half_band:
                    outside_count += 1
                    outside_max = max(outside_max, shared)
        head = entry.get("Head", 0.0)
        arm = sum(w for name, w in entry.items()
                  if name.startswith("UpperArm") or name.startswith("ForeArm")
                  or name.startswith("Hand"))
        if head > 0.0 and arm > 0.0:
            head_arm_max = max(head_arm_max, min(head, arm))
    return {
        "cross_count": cross_count,
        "cross_max": cross_max,
        "head_arm_max": head_arm_max,
        "outside_count": outside_count,
        "outside_max": outside_max,
    }


def _weight_offsets(mesh_obj, centre, lr_index):
    matrix = mesh_obj.matrix_world
    return {
        vertex.index: (matrix @ vertex.co)[lr_index] - centre
        for vertex in mesh_obj.data.vertices
    }, matrix


def _weight_cleanup(mesh_obj, arm_obj, rows, centre, lr_index, neck_z, height):
    """Task 9C weight cleanup (side rule + head region rule).

    Runs after the bone-heat automatic weights and before the final 4
    influence limit / normalization:

    1. ``*.L`` bones may only weight vertices on the left side or inside the
       midline band; ``*.R`` only right side / midline band.  The band is
       ``MIDLINE_HALF_BAND_PCT * height`` (relative, never absolute) so the
       pelvis and crotch may still share left/right weight.
    2. Vertices above the neck landmark may only keep Head / Neck / Chest.
    3. Remaining weights are normalized, limited to MAX_INFLUENCES, normalized
       again; a vertex left with no weight gets the nearest allowed deform
       bone.

    Returns (removed_assignment_count, repaired_unweighted_vertex_count,
    half_band).
    """
    half_band = MIDLINE_HALF_BAND_PCT * height
    groups = {vg.name: vg for vg in mesh_obj.vertex_groups}
    deform_names = [b.name for b in arm_obj.data.bones if b.use_deform]
    matrix = mesh_obj.matrix_world

    def _allowed(name, offset, z):
        if name in LEFT_BONES and offset > half_band:
            return False
        if name in RIGHT_BONES and offset < -half_band:
            return False
        if z > neck_z and name not in HEAD_REGION_BONES:
            return False
        return True

    def _group(name):
        group = groups.get(name)
        if group is None:
            group = mesh_obj.vertex_groups.new(name=name)
            groups[name] = group
        return group

    removed = 0
    repaired = 0
    for vertex in mesh_obj.data.vertices:
        index = vertex.index
        position = matrix @ vertex.co
        offset = position[lr_index] - centre
        z = position.z
        entry = rows.get(index, {})
        kept = {}
        for name, weight in entry.items():
            if _allowed(name, offset, z):
                kept[name] = weight
                continue
            group = groups.get(name)
            if group is not None:
                group.remove([index])
            removed += 1

        # 4. no vertex may keep Head AND an arm bone at the same time (Task 9C
        #    target: head_to_arm_max_weight_after_cleanup == 0).  Above the
        #    neck the arm bones are already gone; below the neck this only
        #    drops the weaker of the two (the bone-heat bleed).
        head_weight = kept.get("Head", 0.0)
        arm_names = [name for name in kept if name in HEAD_REGION_ARM_BONES]
        if head_weight > 0.0 and arm_names:
            arm_total = sum(kept[name] for name in arm_names)
            if head_weight >= arm_total:
                for name in arm_names:
                    kept.pop(name, None)
                    group = groups.get(name)
                    if group is not None:
                        group.remove([index])
                    removed += 1
            else:
                kept.pop("Head", None)
                group = groups.get("Head")
                if group is not None:
                    group.remove([index])
                removed += 1

        total = sum(kept.values())
        if total > 1e-9:
            kept = {name: weight / total for name, weight in kept.items()}
        else:
            kept = {}

        if len(kept) > MAX_INFLUENCES:
            ordered = sorted(kept.items(), key=lambda kv: kv[1], reverse=True)
            for name, _weight in ordered[MAX_INFLUENCES:]:
                group = groups.get(name)
                if group is not None:
                    group.remove([index])
                removed += 1
            kept = dict(ordered[:MAX_INFLUENCES])
            total = sum(kept.values())
            if total > 1e-9:
                kept = {name: weight / total for name, weight in kept.items()}
            else:
                kept = {}

        if kept:
            total = sum(kept.values())
            if total > 1e-9:
                for name, weight in kept.items():
                    _group(name).add([index], weight / total, "REPLACE")
                continue

        candidates = [name for name in deform_names if _allowed(name, offset, z)]
        if not candidates:
            candidates = ["Head"] if z > neck_z else ["Chest"]
        name = _nearest_bone_name(position, arm_obj, candidates) or candidates[0]
        _group(name).add([index], 1.0, "REPLACE")
        repaired += 1

    return removed, repaired, half_band


def _add_armature_modifier(mesh_obj, arm_obj):
    for modifier in list(mesh_obj.modifiers):
        if modifier.type == "ARMATURE":
            mesh_obj.modifiers.remove(modifier)
    modifier = mesh_obj.modifiers.new(name="Armature", type="ARMATURE")
    modifier.object = arm_obj
    modifier.use_vertex_groups = True
    modifier.use_bone_envelopes = False
    # parent the mesh to the armature (plain object parent, matrix kept)
    world = mesh_obj.matrix_world.copy()
    mesh_obj.parent = arm_obj
    mesh_obj.parent_type = "OBJECT"
    mesh_obj.matrix_world = world
    return modifier


# --------------------------------------------------------------------------- #
# Deformation test
# --------------------------------------------------------------------------- #
def _evaluated_positions(mesh_obj, depsgraph):
    evaluated = mesh_obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    try:
        matrix = evaluated.matrix_world
        return [matrix @ v.co for v in mesh.vertices]
    finally:
        evaluated.to_mesh_clear()


def _edge_stretch(before, after, edges):
    worst = 1.0
    over = 0
    for edge in edges:
        a, b = edge.vertices
        base = (before[a] - before[b]).length
        moved = (after[a] - after[b]).length
        if base <= 1e-9:
            continue
        ratio = moved / base
        worst = max(worst, ratio)
        if ratio > 1.5:
            over += 1
    return worst, over


def _dominant_bone(entry):
    if not entry:
        return ""
    return max(entry.items(), key=lambda kv: kv[1])[0]


def _deformation_test(mesh_obj, arm_obj, vertex_count, edges, rows):
    depsgraph = bpy.context.evaluated_depsgraph_get()
    neutral = _evaluated_positions(mesh_obj, depsgraph)
    dominant = [_dominant_bone(rows.get(index, {}))
                for index in range(vertex_count)]

    # (bone, euler XYZ, still-region bone prefixes)
    tests = (
        ("ForeArm.L", (0.0, 0.0, math.radians(-70.0)), (".R",)),
        ("UpperLeg.L", (math.radians(45.0), 0.0, 0.0),
         ("Right", ".R")),
        ("Head", (0.0, 0.0, math.radians(25.0)),
         ("UpperLeg", "LowerLeg", "Foot", "Toe")),
        ("Spine", (math.radians(20.0), 0.0, 0.0),
         ("UpperLeg", "LowerLeg", "Foot", "Toe")),
    )
    report = []
    for bone_name, value, still_prefixes in tests:
        pose_bone = arm_obj.pose.bones.get(bone_name)
        if pose_bone is None:
            report.append({"bone": bone_name, "error": "bone tidak ada"})
            continue
        pose_bone.rotation_mode = "XYZ"
        pose_bone.rotation_euler = value
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        posed = _evaluated_positions(mesh_obj, depsgraph)
        moved = 0
        max_disp = 0.0
        still_max = 0.0
        still_count = 0
        limit = min(len(neutral), len(posed))
        for index in range(limit):
            delta = (posed[index] - neutral[index]).length
            if delta > 1e-5:
                moved += 1
            max_disp = max(max_disp, delta)
            name = dominant[index] if index < len(dominant) else ""
            if name and any(key in name for key in still_prefixes):
                still_count += 1
                still_max = max(still_max, delta)
        stretch, over = _edge_stretch(neutral, posed, edges)
        report.append({
            "bone": bone_name,
            "vertex_moved_percent": _r(100.0 * moved / max(vertex_count, 1), 3),
            "max_displacement": _r(max_disp),
            "edge_stretch_max": _r(stretch, 4),
            "edge_stretch_over_1_5_count": over,
            "still_region_definition": "vertex dominan " + "/".join(still_prefixes),
            "still_region_vertex_count": still_count,
            "still_region_max_displacement": _r(still_max),
        })
        pose_bone.rotation_euler = (0.0, 0.0, 0.0)
        bpy.context.view_layer.update()

    # every pose channel back to neutral before the file is exported
    for pose_bone in arm_obj.pose.bones:
        pose_bone.location = (0.0, 0.0, 0.0)
        pose_bone.rotation_mode = "XYZ"
        pose_bone.rotation_euler = (0.0, 0.0, 0.0)
        pose_bone.scale = (1.0, 1.0, 1.0)
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    restored = _evaluated_positions(mesh_obj, depsgraph)
    residual = 0.0
    for index in range(min(len(neutral), len(restored))):
        residual = max(residual, (restored[index] - neutral[index]).length)
    return {"tests": report, "pose_reset_residual_max": _r(residual)}


# --------------------------------------------------------------------------- #
# Main pipeline
# --------------------------------------------------------------------------- #
def _landmarks(points, mesh_obj, pose_mode, forward_axis):
    (x_lo, x_hi), (y_lo, y_hi), (z_lo, z_hi) = _bbox(points)
    height = z_hi - z_lo
    extents = {"X": x_hi - x_lo, "Y": y_hi - y_lo}
    if height <= 1e-6:
        raise RigRejected(
            "bounding box tidak wajar untuk humanoid berdiri: tinggi mesh "
            "%.6f <= 0." % height
        )
    lr_axis, _fwd_axis_guess = _side_axis(extents)
    ratio = height / max(extents[lr_axis], 1e-9)
    if not (0.8 <= ratio <= 6.0):
        raise RigRejected(
            "bounding box tidak wajar untuk humanoid berdiri: rasio tinggi/"
            "lebar %.3f (lebar sumbu %s = %.4f, tinggi = %.4f)."
            % (ratio, lr_axis, extents[lr_axis], height)
        )

    warnings = []
    if forward_axis == "auto":
        fwd_vec, fwd_name, fwd_detail = _detect_forward(
            points, z_lo, height, lr_axis, "X" if lr_axis == "Y" else "Y"
        )
    else:
        fwd_vec = FORWARD_AXES[forward_axis]
        fwd_name = forward_axis
        fwd_detail = {}
    fwd_axis = "X" if abs(fwd_vec.x) > 0.5 else "Y"
    if fwd_axis == lr_axis:
        raise RigRejected(
            "forward_axis %s bertentangan dengan sumbu kiri-kanan %s."
            % (fwd_name, lr_axis)
        )

    lr_index = _axis_index(lr_axis)
    centre, waist_half = _torso_silhouette(points, z_lo, height, lr_index)
    arm_points = _arm_points(points, z_lo, height, lr_index, centre, waist_half)
    if not arm_points:
        raise RigRejected(
            "pose_mode auto tidak bisa ditentukan: segmentasi gap lengan tidak "
            "menemukan vertex lengan di luar siluet torso."
        )
    angle_deg = _pca_angle_deg(arm_points, lr_axis, centre)
    if pose_mode == "auto":
        detected_pose = _classify_pose(angle_deg)
    else:
        detected_pose = pose_mode

    crotch_z = _crotch_height(points, z_lo, height, lr_axis)
    hips_z = min(crotch_z + PCT_HIPS_OFFSET * height, z_lo + 0.55 * height)
    knee_z = z_lo + PCT_KNEE * height
    chest_z = z_lo + PCT_CHEST * height
    neck_z = z_lo + PCT_NECK * height
    head_base_z = z_lo + PCT_HEAD_BASE * height
    ankle_z = z_lo + 0.035 * height

    # torso silhouette (waist band has no arms) -> shoulder attach + centre
    arm_span = max(abs(p[lr_index] - centre) for p in arm_points)
    shoulder_z = z_lo + 0.80 * height
    shoulder_lat = max(waist_half, 0.02 * height)

    fwd_index = _axis_index(fwd_axis)
    fwd_sign = 1.0 if fwd_vec[fwd_index] > 0.0 else -1.0

    other_axis = "Y" if lr_axis == "X" else "X"
    origin = Vector((0.0, 0.0, 0.0))
    origin[lr_index] = centre
    other_band = _band(points, z_lo + 0.25 * height, z_lo + 0.75 * height) or points
    origin[_axis_index(other_axis)] = _band_center(
        other_band, _axis_index(other_axis)
    )
    torso_fwd = origin[fwd_index]

    def world_point(lr_coord, z, fwd_coord):
        """World point from absolute lateral / forward coordinates + z."""
        position = Vector((0.0, 0.0, z))
        position[lr_index] = lr_coord
        position[fwd_index] = fwd_coord
        return position

    def spine_point(lat_offset, z):
        """World point on the torso midline at lateral offset + z."""
        return world_point(centre + lat_offset, z, torso_fwd)

    # ------------------------------------------------------------------ #
    # Legs: axis from the mesh cross sections (per side), shoe extent
    # ------------------------------------------------------------------ #
    leg_axes = {}
    foot_extents = {}
    for side, sign in ((".L", -1.0), (".R", 1.0)):
        leg_axes[side] = _leg_axis(
            points, z_lo, height, lr_index, fwd_index, centre, sign
        )
        foot_extents[side] = _foot_extent(
            points, z_lo, height, lr_index, fwd_index, fwd_sign,
            sign, ankle_z,
        )

    # ------------------------------------------------------------------ #
    # Arms: shoulder -> fingertip from the mesh, anatomy ratios, and the
    # arm axis (z / forward) from the mesh cross sections
    # ------------------------------------------------------------------ #
    arm_details = {}
    sample_tol = max(0.012 * height, 1e-4)
    for side, sign in ((".L", -1.0), (".R", 1.0)):
        # arm vertices on ONE side.  For arms_down the hanging forearms fall
        # below the shoulder band used by _arm_points, so the region outside
        # the torso silhouette is extended down to the hips in that pose.
        side_points = [p for p in arm_points if (p[lr_index] - centre) * sign > 0.0]
        if detected_pose == "arms_down":
            arm_points_ids = set(id(p) for p in arm_points)
            for p in points:
                if id(p) in arm_points_ids:
                    continue
                if (p[lr_index] - centre) * sign > shoulder_lat * 1.02 \
                        and p.z >= z_lo + 0.30 * height:
                    side_points.append(p)
        if not side_points:
            side_points = list(arm_points)
        # rough shoulder anchor: torso edge at shoulder height, arm forward
        rough = world_point(centre + sign * shoulder_lat, shoulder_z, torso_fwd)
        distances = [(p - rough).length for p in side_points]
        farthest = max(distances)
        tip_points = [p for p, d in zip(side_points, distances)
                      if d >= farthest - 0.02 * height]
        tip_lr = _median([p[lr_index] for p in tip_points])
        tip_fwd = _median([p[fwd_index] for p in tip_points])
        tip_z = _median([p.z for p in tip_points])
        direction = world_point(tip_lr, tip_z, tip_fwd) - rough
        arm_length = direction.length
        if arm_length <= 1e-6:
            raise RigRejected(
                "rantai lengan %s tidak bisa ditentukan: jarak bahu ke "
                "fingertip nol." % side
            )
        unit_dir = direction / arm_length

        # cross sections along the arm (fractions of shoulder -> fingertip)
        fractions = (0.10, 0.20, 0.30, 0.42, 0.55, 0.68, 0.80)
        samples = []
        for fraction in fractions:
            anchor = rough + unit_dir * (fraction * arm_length)
            selected = [p for p in side_points
                        if abs((p - anchor).dot(unit_dir)) <= sample_tol]
            if not selected:
                continue
            samples.append({
                "fraction": fraction,
                "lateral": _median([p[lr_index] for p in selected]),
                "forward": _median([p[fwd_index] for p in selected]),
                "z": _median([p.z for p in selected]),
                "count": len(selected),
            })
        if not samples:
            # fallback (e.g. a nearly vertical arm): use the arm vertices
            # themselves as the cross-section sample set
            samples.append({
                "fraction": 0.5,
                "lateral": _median([p[lr_index] for p in side_points]),
                "forward": _median([p[fwd_index] for p in side_points]),
                "z": _median([p.z for p in side_points]),
                "count": len(side_points),
            })
            warnings.append(
                "penampang lengan %s jarang; sumbu pakai median vertex lengan."
                % side
            )

        # arm axis (Task 9D): the arm bone follows the MEDIAN centre of the
        # cross sections sampled along the arm (z and forward), never the
        # lower edge of the shoulder.  Bone chain is split by anatomy ratios
        # of the shoulder -> fingertip distance (42 / 33 / 25 %).
        # Arm axis from the mesh cross sections (Task 9D): the bone z and
        # forward coordinate follow the MEDIAN centre of the sampled arm cross
        # sections (never the lower edge of the shoulder).
        arm_z = _median([s["z"] for s in samples])
        arm_fwd = _median([s["forward"] for s in samples])
        shoulder_lr = centre + sign * shoulder_lat
        elbow_lat = shoulder_lr + sign * ARM_UPPER_PCT * abs(tip_lr - shoulder_lr)
        wrist_lat = shoulder_lr + sign * (
            ARM_UPPER_PCT + ARM_FORE_PCT
        ) * abs(tip_lr - shoulder_lr)
        arm_start = world_point(shoulder_lr, arm_z, arm_fwd)
        elbow = world_point(elbow_lat, arm_z, arm_fwd)
        wrist = world_point(wrist_lat, arm_z, arm_fwd)
        hand_tip = world_point(tip_lr, tip_z, tip_fwd)
        arm_vec = hand_tip - arm_start
        hand_length = ARM_HAND_PCT * arm_vec.length

        # proof: largest offset between the arm bone and the sampled
        # cross-section centres in the elbow / forearm region (42..70 % of
        # the shoulder -> fingertip span).  Target: <= 0.015 m.
        offset_max = 0.0
        for sample in samples:
            if not (ARM_UPPER_PCT - 0.05 <= sample["fraction"] <= 0.70):
                continue
            offset_max = max(offset_max, abs(sample["z"] - arm_z))
            offset_max = max(offset_max, abs(sample["forward"] - arm_fwd))

        arm_details[side] = {
            "sign": sign,
            "fingertip_lateral": tip_lr,
            "fingertip_forward": tip_fwd,
            "fingertip_z": tip_z,
            "arm_length": arm_vec.length,
            "wrist_lateral": wrist[lr_index],
            "wrist_z": wrist.z,
            "elbow_lateral": elbow[lr_index],
            "elbow_z": elbow.z,
            "hand_length": hand_length,
            "arm_forward": wrist[fwd_index],
            "samples": len(samples),
            "offset_max": offset_max,
            "points": {
                "shoulder": arm_start,
                "elbow": elbow,
                "wrist": wrist,
                "hand_tip": hand_tip,
            },
        }
        if hand_tip[fwd_index] - tip_fwd > 0.01:
            warnings.append(
                "Hand%s melewati fingertip lebih dari 0.01 m." % side
            )

    bone_points = {}
    bone_points["Hips"] = (
        spine_point(0.0, hips_z), spine_point(0.0, chest_z - 0.02 * height)
    )
    bone_points["Spine"] = (bone_points["Hips"][1], spine_point(0.0, chest_z))
    bone_points["Chest"] = (spine_point(0.0, chest_z), spine_point(0.0, neck_z))
    bone_points["Neck"] = (spine_point(0.0, neck_z), spine_point(0.0, head_base_z))
    bone_points["Head"] = (spine_point(0.0, head_base_z), spine_point(0.0, z_hi))

    limb_report = {}
    for side, sign in ((".L", -1.0), (".R", 1.0)):
        detail = arm_details[side]
        arm_points_out = detail["points"]
        bone_points["UpperArm" + side] = (
            arm_points_out["shoulder"], arm_points_out["elbow"]
        )
        bone_points["ForeArm" + side] = (
            arm_points_out["elbow"], arm_points_out["wrist"]
        )
        bone_points["Hand" + side] = (
            arm_points_out["wrist"], arm_points_out["hand_tip"]
        )

        axis = leg_axes[side]
        extent = foot_extents[side]
        leg_lat = axis["lateral"]
        leg_fwd = axis["forward"]
        regions = axis.get("by_region") or {}

        def region_center(name, fallback_lat, fallback_fwd):
            sample = regions.get(name)
            if sample is None:
                return fallback_lat, fallback_fwd
            return sample["lateral"], sample["forward"]

        if leg_lat is None:
            leg_lat = centre + sign * 0.095 * height
            warnings.append(
                "sumbu kaki %s tidak bisa disampel dari penampang mesh; "
                "dipakai posisi default." % side
            )
        if leg_fwd is None:
            leg_fwd = torso_fwd
        hip_lat, hip_fwd = region_center("thigh", leg_lat, leg_fwd)
        knee_lat_z, knee_fwd = region_center("knee", leg_lat, leg_fwd)
        ankle_lat_z, ankle_fwd = region_center("ankle", leg_lat, leg_fwd)
        # hip joint: below the Hips head, near the crotch
        hip_joint_z = min(crotch_z + HIP_JOINT_OFFSET_PCT * height, hips_z)
        leg_hip = world_point(hip_lat, hip_joint_z, hip_fwd)
        leg_knee = world_point(knee_lat_z, knee_z, knee_fwd)
        leg_ankle = world_point(ankle_lat_z, ankle_z, ankle_fwd)
        if extent is not None:
            toe_coord = fwd_sign * extent["tip_forward"]
            heel_coord = fwd_sign * extent["heel_forward"]
            ball_coord = ankle_fwd + FOOT_BALL_PCT * (toe_coord - ankle_fwd)
        else:
            warnings.append(
                "extent sepatu %s tidak ditemukan; panjang kaki dari "
                "persentase tinggi dipakai." % side
            )
            toe_coord = ankle_fwd + fwd_sign * 0.14 * height
            heel_coord = ankle_fwd
            ball_coord = ankle_fwd + fwd_sign * 0.10 * height
        ball_z = z_lo + 0.03 * height
        toe_tail_z = z_lo + 0.01 * height
        leg_ball = world_point(ankle_lat_z, ball_z, ball_coord)
        leg_toe_tail = world_point(ankle_lat_z, toe_tail_z, toe_coord)
        bone_points["UpperLeg" + side] = (leg_hip, leg_knee)
        bone_points["LowerLeg" + side] = (leg_knee, leg_ankle)
        bone_points["Foot" + side] = (leg_ankle, leg_ball)
        bone_points["Toe" + side] = (leg_ball, leg_toe_tail)

        z_band = max(0.02 * height, 1e-4)
        lateral_min = 0.004 * height
        knee_inside = _silhouette_contains(
            points, leg_knee, z_band, lr_index, fwd_index, sign, lateral_min
        )
        ankle_inside = _silhouette_contains(
            points, leg_ankle, z_band, lr_index, fwd_index, sign, lateral_min
        )

        limb_report[side] = {
            "fingertip_lateral": _r(detail["fingertip_lateral"]),
            "fingertip_forward": _r(detail["fingertip_forward"]),
            "fingertip_z": _r(detail["fingertip_z"]),
            "wrist_lateral": _r(detail["wrist_lateral"]),
            "wrist_z": _r(detail["wrist_z"]),
            "elbow_lateral": _r(detail["elbow_lateral"]),
            "elbow_z": _r(detail["elbow_z"]),
            "hand_length": _r(detail["hand_length"]),
            "arm_length": _r(detail["arm_length"]),
            "arm_forward": _r(detail["arm_forward"]),
            "arm_axis_samples": detail["samples"],
            "arm_center_offset_max": _r(detail["offset_max"]),
            "leg_axis_lateral": _r(leg_lat),
            "leg_axis_forward": _r(leg_fwd),
            "leg_axis_samples": len(axis["samples"]),
            "toe_tip_mesh_forward": (
                _r(toe_coord) if extent is not None else None
            ),
            "toe_tail_forward": _r(toe_coord),
            "heel_forward": _r(heel_coord),
            "ball_forward": _r(ball_coord),
            "hip_joint_z": _r(hip_joint_z),
            "knee_z": _r(leg_knee.z),
            "ankle_z": _r(leg_ankle.z),
            "knee_inside_silhouette": bool(knee_inside),
            "ankle_inside_silhouette": bool(ankle_inside),
        }

    landmarks = {
        "bone_points": bone_points,
        "hips_z": hips_z,
        "crotch_z": crotch_z,
        "knee_z": knee_z,
        "chest_z": chest_z,
        "neck_z": neck_z,
        "head_base_z": head_base_z,
        "ankle_z": ankle_z,
        "shoulder_z": shoulder_z,
        "shoulder_lateral": shoulder_lat,
        "arm_span": arm_span,
        "height": height,
        "z_min": z_lo,
        "z_max": z_hi,
        "centre": centre,
        "detected_pose": detected_pose,
        "arm_angle_deg": angle_deg,
        "forward_axis": fwd_name,
        "forward_detail": fwd_detail,
        "left_right_axis": lr_axis,
        "limb_report": limb_report,
        "warnings": warnings,
    }
    return landmarks


def main():
    args = _take_argv()
    if len(args) < 3:
        raise ValueError(
            "Argumen script rig tidak lengkap: <in> <out> <fmt> "
            "[pose_mode] [forward_axis] [armature_name] "
            "[report_deformation_test]"
        )
    in_path = os.path.abspath(args[0])
    out_path = os.path.abspath(args[1])
    fmt = args[2].strip().lower()
    pose_mode = args[3].strip().lower() if len(args) > 3 and args[3].strip() else "auto"
    forward_axis = args[4].strip().upper() if len(args) > 4 and args[4].strip() else "AUTO"
    armature_name = args[5].strip() if len(args) > 5 and args[5].strip() else "Armature"
    report_test = True
    if len(args) > 6 and args[6].strip():
        report_test = args[6].strip().lower() in ("1", "true", "yes", "ya", "on")

    if fmt not in EXPORTERS:
        raise ValueError(
            "Format tujuan '%s' tidak didukung. Didukung: %s"
            % (fmt, ", ".join(sorted(EXPORTERS)))
        )
    if pose_mode not in POSE_MODES:
        raise ValueError(
            "pose_mode '%s' tidak didukung. Didukung: %s"
            % (pose_mode, ", ".join(POSE_MODES))
        )
    if forward_axis != "AUTO" and forward_axis not in FORWARD_AXES:
        raise ValueError(
            "forward_axis '%s' tidak didukung. Didukung: auto, %s"
            % (forward_axis, ", ".join(FORWARD_AXES))
        )
    if forward_axis == "AUTO":
        forward_axis = "auto"
    else:
        forward_axis = forward_axis

    in_ext = os.path.splitext(in_path)[1].lower()
    if in_ext not in SUPPORTED_FORMATS:
        raise ValueError(
            "Format '%s' tidak didukung. Didukung: %s"
            % (in_ext or "(tanpa ekstensi)", ", ".join(SUPPORTED_FORMATS))
        )

    load_file(in_path, in_ext)
    before = _scene_metrics()

    meshes = _mesh_objects()
    if not meshes:
        raise RigRejected(
            "Tidak ada mesh di file '%s' — rig humanoid membutuhkan tepat satu "
            "mesh." % os.path.basename(in_path)
        )
    if len(meshes) > 1:
        raise RigRejected(
            "Ada %d mesh (%s) — rig otomatis v1 hanya menerima tepat satu mesh."
            % (len(meshes), ", ".join(sorted(m.name for m in meshes)))
        )
    existing = _armature_objects()
    if existing:
        raise RigRejected(
            "Armature sudah ada (%s) — rig otomatis tidak menimpa rig yang "
            "sudah ada." % ", ".join(sorted(a.name for a in existing))
        )
    if bpy.data.objects.get(armature_name) is not None:
        raise RigRejected(
            "Objek bernama '%s' sudah ada di scene — pilih armature_name lain."
            % armature_name
        )

    mesh_obj = meshes[0]
    points = _world_vertices(mesh_obj)
    if not points:
        raise RigRejected("Mesh '%s' tidak punya vertex." % mesh_obj.name)

    landmarks = _landmarks(points, mesh_obj, pose_mode, forward_axis)
    warnings = landmarks["warnings"]

    arm_obj = _build_armature(
        armature_name, landmarks, landmarks["left_right_axis"],
        FORWARD_AXES[landmarks["forward_axis"]],
    )
    bone_names = [name for name, _parent in BONE_SPECS]

    # automatic weights (bone heat) — no envelope fallback
    _select_only(mesh_obj)
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    try:
        bpy.ops.object.parent_set(type="ARMATURE_AUTO")
    except Exception as exc:  # noqa: BLE001 - reported as rejection
        raise RigRejected(
            "Automatic weights (bone heat) gagal: %s" % exc
        )
    rows = _vertex_weight_rows(mesh_obj)
    unweighted_before = _count_unweighted(rows)
    if unweighted_before == len(mesh_obj.data.vertices):
        raise RigRejected(
            "Automatic weights (bone heat) gagal: tidak ada vertex yang "
            "mendapat weight."
        )
    if unweighted_before:
        warnings.append(
            "bone heat tidak meng-weight %d vertex; diisi bone deform terdekat."
            % unweighted_before
        )
    for vertex in mesh_obj.data.vertices:
        if rows.get(vertex.index):
            continue
        _assign_nearest_bone(
            mesh_obj, arm_obj, bone_names, vertex.index,
            mesh_obj.matrix_world @ vertex.co,
        )
    rows = _vertex_weight_rows(mesh_obj)
    lr_index = _axis_index(landmarks["left_right_axis"])
    offsets, _matrix = _weight_offsets(
        mesh_obj, landmarks["centre"], lr_index
    )
    bleed_before = _bleed_report(
        rows, offsets, MIDLINE_HALF_BAND_PCT * landmarks["height"]
    )
    removed_assignments, repaired_unweighted, midline_half_band = (
        _weight_cleanup(
            mesh_obj, arm_obj, rows,
            landmarks["centre"], lr_index,
            landmarks["neck_z"], landmarks["height"],
        )
    )
    rows = _vertex_weight_rows(mesh_obj)
    _limit_and_normalize(mesh_obj, rows)
    rows = _vertex_weight_rows(mesh_obj)
    unweighted_after = _count_unweighted(rows)
    if unweighted_after:
        raise RigRejected(
            "Automatic weights gagal: %d vertex masih tanpa weight setelah "
            "perbaikan." % unweighted_after
        )
    bleed_after = _bleed_report(
        rows, offsets, MIDLINE_HALF_BAND_PCT * landmarks["height"]
    )
    cross_count = bleed_after["cross_count"]
    cross_max = bleed_after["cross_max"]
    head_arm_max = bleed_after["head_arm_max"]
    max_influences = _max_influences(rows)

    modifier = _add_armature_modifier(mesh_obj, arm_obj)
    for other in meshes[1:]:
        del other

    deformation = None
    if report_test:
        edges = [edge for edge in mesh_obj.data.edges]
        deformation = _deformation_test(
            mesh_obj, arm_obj, len(mesh_obj.data.vertices), edges, rows
        )

    after = _scene_metrics()
    group_names = [vg.name for vg in mesh_obj.vertex_groups]
    group_weights = {}
    for entry in rows.values():
        for name, weight in entry.items():
            group_weights[name] = group_weights.get(name, 0.0) + weight
    bones_without_weight = [
        name for name, _parent in BONE_SPECS if group_weights.get(name, 0.0) <= 0.0
    ]
    _select_only(None)
    EXPORTERS[fmt](out_path, False)
    if not os.path.isfile(out_path):
        raise RuntimeError(
            "Blender selesai tanpa error tetapi file keluaran tidak ada: %s"
            % out_path
        )
    output_bytes = os.path.getsize(out_path)

    manual_fix_required = bool(
        warnings
        or landmarks["detected_pose"] == "arms_down"
        or bleed_after["outside_count"] > 0
        or head_arm_max > 0.0
    )

    return {
        "input": in_path,
        "output": out_path,
        "format_out": fmt,
        "output_bytes": output_bytes,
        "armature_name": armature_name,
        "pose_mode": pose_mode,
        "forward_axis_requested": forward_axis,
        "report_deformation_test": report_test,
        "detected_pose": landmarks["detected_pose"],
        "arm_angle_deg": _r(landmarks["arm_angle_deg"], 3),
        "forward_axis": landmarks["forward_axis"],
        "forward_detail": landmarks["forward_detail"],
        "left_right_axis": landmarks["left_right_axis"],
        "landmarks": {
            "height": _r(landmarks["height"]),
            "z_min": _r(landmarks["z_min"]),
            "z_max": _r(landmarks["z_max"]),
            "crotch_z": {"value": _r(landmarks["crotch_z"]), "source": "geometry"},
            "hips_z": {"value": _r(landmarks["hips_z"]), "source": "geometry"},
            "knee_z": {"value": _r(landmarks["knee_z"]), "source": "percent"},
            "chest_z": {"value": _r(landmarks["chest_z"]), "source": "percent"},
            "neck_z": {"value": _r(landmarks["neck_z"]), "source": "percent"},
            "head_base_z": {"value": _r(landmarks["head_base_z"]), "source": "percent"},
            "ankle_z": {"value": _r(landmarks["ankle_z"]), "source": "percent"},
            "shoulder_z": {"value": _r(landmarks["shoulder_z"]), "source": "geometry"},
            "shoulder_lateral": {"value": _r(landmarks["shoulder_lateral"]),
                                 "source": "geometry"},
            "arm_span": {"value": _r(landmarks["arm_span"]), "source": "geometry"},
            "percentages": {
                "hips_offset": PCT_HIPS_OFFSET,
                "knee": PCT_KNEE,
                "chest": PCT_CHEST,
                "neck": PCT_NECK,
                "head_base": PCT_HEAD_BASE,
            },
        },
        "limb_landmarks": landmarks["limb_report"],
        "vertex_group_count": len(group_names),
        "vertex_group_names": group_names,
        "bones_without_weight": bones_without_weight,
        "bone_count": len(arm_obj.data.bones),
        "bone_names": [bone.name for bone in arm_obj.data.bones],
        "bones": _bone_report(arm_obj),
        "vertex_count": len(mesh_obj.data.vertices),
        "unweighted_vertex_count_before_fix": unweighted_before,
        "unweighted_vertex_count_after": unweighted_after,
        "max_influences_after": max_influences,
        "cross_side_bleed_count": cross_count,
        "cross_side_bleed_max_weight": _r(cross_max),
        "head_to_arm_max_weight": _r(head_arm_max),
        "weight_cleanup": {
            "midline_half_band_abs": _r(midline_half_band),
            "midline_half_band_pct_of_height": MIDLINE_HALF_BAND_PCT,
            "midline_threshold_rule": (
                "abs(lateral_offset_from_torso_centre) <= %.3f * mesh_height"
                % MIDLINE_HALF_BAND_PCT
            ),
            "head_region_z_threshold": _r(landmarks["neck_z"]),
            "head_region_allowed_bones": list(HEAD_REGION_BONES),
            "head_region_removed_arm_bones": list(HEAD_REGION_ARM_BONES),
        },
        "cross_side_bleed_count_before_cleanup": bleed_before["cross_count"],
        "cross_side_bleed_max_weight_before_cleanup": _r(
            bleed_before["cross_max"]
        ),
        "cross_side_bleed_count_after_cleanup": bleed_after["cross_count"],
        "cross_side_bleed_max_weight_after_cleanup": _r(
            bleed_after["cross_max"]
        ),
        "cross_side_bleed_outside_midline_count_after_cleanup": (
            bleed_after["outside_count"]
        ),
        "cross_side_bleed_outside_midline_max_weight_after_cleanup": _r(
            bleed_after["outside_max"]
        ),
        "head_to_arm_max_weight_before_cleanup": _r(
            bleed_before["head_arm_max"]
        ),
        "head_to_arm_max_weight_after_cleanup": _r(bleed_after["head_arm_max"]),
        "removed_weight_assignment_count": removed_assignments,
        "repaired_unweighted_vertex_count": repaired_unweighted,
        "armature_modifier": {
            "name": modifier.name,
            "object": modifier.object.name if modifier.object else "",
            "use_vertex_groups": bool(modifier.use_vertex_groups),
            "use_bone_envelopes": bool(modifier.use_bone_envelopes),
        },
        "mesh_parent": mesh_obj.parent.name if mesh_obj.parent else None,
        "deformation_test": deformation,
        "warnings": warnings,
        "manual_fix_required": manual_fix_required,
        "before": before,
        "after": after,
        "geometry_unchanged": (
            before.get("vertices") == after.get("vertices")
            and before.get("triangles") == after.get("triangles")
            and before.get("materials") == after.get("materials")
            and before.get("has_uv") == after.get("has_uv")
        ),
    }


try:
    emit({"ok": True, "report": main()})
except RigRejected as exc:
    emit({
        "ok": False,
        "error_type": "RigRejected",
        "error": str(exc),
        "where": "",
    })
except Exception as exc:  # noqa: BLE001 - always report a clear message
    trace = sys.exc_info()[2]
    where = ""
    while trace is not None:
        where = "%s:%s" % (
            os.path.basename(trace.tb_frame.f_code.co_filename),
            trace.tb_lineno,
        )
        trace = trace.tb_next
    emit({
        "ok": False,
        "error_type": type(exc).__name__,
        "error": str(exc),
        "where": where,
    })
