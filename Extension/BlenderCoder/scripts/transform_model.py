"""In-Blender script: apply ONE transform operation, then export the result.

Run by ``BlenderCoderService.run_script`` as::

    blender --background --python <this script> -- <op> <in> <out> <fmt> \
[target_height_m] [mode] [rotation_deg]

``op`` is one of ``fix_transform``, ``fix_origin``, ``normalize_size``,
``center_ground``.  ``fmt`` is one of ``fbx`` (Unity settings), ``glb``,
``obj``, ``blend`` and uses the SAME exporters / settings as
``export_model.py``.  The input file is only read, never written.

Optional trailing arguments:

* ``target_height_m`` — Z height in meters, only for ``normalize_size``;
* ``mode`` — ``feet`` (default) | ``center`` | ``bottom`` for ``fix_origin``;
* ``rotation_deg`` — three comma separated degrees ``rx,ry,rz`` for
  ``fix_transform``; empty means no rotation correction.

Guarantees:

* mesh topology is never edited — the triangle count is reported
  before/after and must stay identical;
* every operation acts on the whole scene (mesh + armature together), so a
  mesh never drifts away from the armature that drives it.
"""

import json
import math
import os
import sys

import bpy
from mathutils import Matrix, Vector

try:  # Blender bundles numpy; the per-vertex loop is only a fallback.
    import numpy as _np
except Exception:  # noqa: BLE001 - optional acceleration only
    _np = None

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

SUPPORTED_FORMATS = (".fbx", ".obj", ".gltf", ".glb", ".blend")

_EPS = 1e-6

ORIGIN_MODES = ("feet", "center", "bottom")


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


# --------------------------------------------------------------------------- #
# Load / export (same helpers + settings as export_model.py)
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
        raise ValueError("Format '%s' tidak didukung script transform" % ext)


def _select_all_if_needed(selected_only):
    if selected_only:
        for obj in bpy.data.objects:
            obj.select_set(True)
        return
    for obj in bpy.data.objects:
        obj.select_set(False)


def export_fbx_unity(output, bake_anim, selected_only):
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
        bake_anim=bool(bake_anim),
    )
    try:
        bpy.ops.export_scene.fbx(**kwargs)
    except TypeError as exc:
        raise RuntimeError("Operator export_scene.fbx menolak parameter: %s" % exc)


def export_glb(output, bake_anim, selected_only):
    """Binary glTF (.glb) with materials + textures packed."""
    kwargs = dict(
        filepath=output,
        export_format="GLB",
        use_selection=bool(selected_only),
        export_materials="EXPORT",
        export_image_format="AUTO",
        export_animations=bool(bake_anim),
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


def export_obj(output, bake_anim, selected_only):
    """Wavefront OBJ + MTL."""
    del bake_anim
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


def export_blend(output, bake_anim, selected_only):
    """Save a copy of the scene as .blend (current session file untouched)."""
    del bake_anim, selected_only
    bpy.ops.wm.save_as_mainfile(filepath=output, copy=True)


EXPORTERS = {
    "fbx": export_fbx_unity,
    "glb": export_glb,
    "obj": export_obj,
    "blend": export_blend,
}


# --------------------------------------------------------------------------- #
# Scene metrics (before / after report)
# --------------------------------------------------------------------------- #
def _float_list(values, digits=6):
    return [round(float(v), digits) for v in values]


def _live_objects():
    shapes = _custom_shape_objects()
    return [
        obj for obj in bpy.context.scene.objects if obj.name not in shapes
    ]


def _object_world_bounds(obj):
    """Exact world-space min/max of a mesh object's vertices."""
    mesh = obj.data
    count = len(mesh.vertices)
    if count == 0:
        return None
    matrix = obj.matrix_world
    if _np is not None:
        co = _np.empty(count * 3, dtype=_np.float32)
        mesh.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3).astype(_np.float64)
        mat = _np.array(matrix, dtype=_np.float64)
        world = co @ mat[:3, :3].T + mat[:3, 3]
        return world.min(axis=0).tolist(), world.max(axis=0).tolist()
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    for vert in mesh.vertices:
        point = matrix @ vert.co
        for axis in range(3):
            if point[axis] < lo[axis]:
                lo[axis] = point[axis]
            if point[axis] > hi[axis]:
                hi[axis] = point[axis]
    return lo, hi


def scene_bounds():
    """World bbox over every mesh object; ``(None, None)`` when empty."""
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    found = False
    for obj in _live_objects():
        if obj.type != "MESH":
            continue
        bounds = _object_world_bounds(obj)
        if bounds is None:
            continue
        found = True
        obj_lo, obj_hi = bounds
        for axis in range(3):
            lo[axis] = min(lo[axis], obj_lo[axis])
            hi[axis] = max(hi[axis], obj_hi[axis])
    if not found:
        return None, None
    return lo, hi


def _armature_world_bounds(live):
    """World bbox of every rest bone (head+tail); proves a rig stayed in place."""
    found = False
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    for obj in live:
        if obj.type != "ARMATURE":
            continue
        matrix = obj.matrix_world
        for bone in obj.data.bones:
            for point in (bone.head_local, bone.tail_local):
                world = matrix @ point
                found = True
                for axis in range(3):
                    lo[axis] = min(lo[axis], world[axis])
                    hi[axis] = max(hi[axis], world[axis])
    if not found:
        return None
    return lo, hi


def scene_metrics():
    """Bbox, size, bottom point, center, object scale and triangle count."""
    shapes = _custom_shape_objects()
    live = [obj for obj in bpy.context.scene.objects if obj.name not in shapes]
    meshes = 0
    triangles = 0
    bones = 0
    scales = {}
    non_unit = []
    for obj in live:
        scale = obj.matrix_world.to_scale()
        scales[obj.name] = _float_list(scale, 4)
        if not all(abs(value - 1.0) < 1e-4 for value in scale):
            non_unit.append(obj.name)
        if obj.type == "MESH":
            meshes += 1
            mesh = obj.data
            mesh.calc_loop_triangles()
            triangles += len(mesh.loop_triangles)
        elif obj.type == "ARMATURE":
            bones += len(obj.data.bones)
    metrics = {
        "objects": len(live),
        "meshes": meshes,
        "bones": bones,
        "triangles": triangles,
        "object_scales": scales,
        "non_unit_scale_objects": non_unit,
    }
    armature_bounds = _armature_world_bounds(live)
    if armature_bounds is not None:
        arm_lo, arm_hi = armature_bounds
        metrics.update(
            {
                "armature_bbox_min": _float_list(arm_lo),
                "armature_bbox_max": _float_list(arm_hi),
                "armature_center": _float_list(
                    [(arm_lo[i] + arm_hi[i]) / 2.0 for i in range(3)]
                ),
            }
        )
    lo, hi = scene_bounds()
    if lo is not None:
        metrics.update(
            {
                "bbox_min": _float_list(lo),
                "bbox_max": _float_list(hi),
                "size": _float_list([hi[i] - lo[i] for i in range(3)]),
                "bottom_center": _float_list(
                    [(lo[0] + hi[0]) / 2.0, (lo[1] + hi[1]) / 2.0, lo[2]]
                ),
                "center": _float_list([(lo[i] + hi[i]) / 2.0 for i in range(3)]),
            }
        )
    return metrics


# --------------------------------------------------------------------------- #
# Shared transform helpers
# --------------------------------------------------------------------------- #
def _unit_scale(scale):
    return all(abs(value - 1.0) < _EPS for value in scale)


def _identity_rot(quat):
    return abs(abs(quat.w) - 1.0) < _EPS


def _apply_world_targets(targets):
    """Give every object in ``targets`` exactly that world matrix.

    The parent/child relationship is re-derived from the parents' NEW world
    matrix (``matrix_parent_inverse`` is reset), so a parent whose scale was
    baked away can never drag its children along by accident.
    """
    for obj in _live_objects():
        target = targets.get(obj.name)
        if target is None:
            continue
        parent = obj.parent
        if parent is None:
            obj.matrix_basis = target
            continue
        parent_target = targets.get(parent.name)
        if parent_target is None:
            parent_target = parent.matrix_world
            obj.matrix_basis = (
                parent_target @ obj.matrix_parent_inverse
            ).inverted() @ target
            continue
        obj.matrix_parent_inverse = Matrix.Identity(4)
        obj.matrix_basis = parent_target.inverted() @ target


def apply_object_transforms():
    """Bake world rotation+scale so every object has scale 1 and rotation 0.

    Geometry keeps its exact world placement: mesh/armature data absorbs the
    transform, and every object (parent and child alike) gets an explicit
    world target so an armature and its mesh can never drift apart.
    """
    bpy.context.view_layer.update()
    objects = _live_objects()
    targets = {}
    baked = []
    skipped = []
    for obj in objects:
        world = obj.matrix_world.copy()
        loc, rot, scale = world.decompose()
        target = Matrix.Translation(loc)
        if _unit_scale(scale) and _identity_rot(rot):
            targets[obj.name] = target
            continue
        local = target.inverted() @ world  # the part the data has to absorb
        if obj.type == "MESH":
            if obj.data.users > 1:
                skipped.append(
                    {
                        "object": obj.name,
                        "reason": "mesh data dipakai lebih dari satu object",
                    }
                )
                targets[obj.name] = world  # leave its world placement alone
                continue
            obj.data.transform(local, shape_keys=True)
        elif obj.type == "ARMATURE":
            obj.data.transform(local)
        # objects without editable data (empties) simply lose their own
        # rotation/scale here; their children get their own target below
        targets[obj.name] = target
        baked.append(obj.name)
    _apply_world_targets(targets)
    bpy.context.view_layer.update()
    return {"baked_objects": baked, "skipped_objects": skipped}


# --------------------------------------------------------------------------- #
# Operations — one per tool, all on the same script
# --------------------------------------------------------------------------- #
def apply_rotation_correction(rotation_deg):
    """Rotate every object around the world origin by X/Y/Z degrees.

    Applied BEFORE scale/rotation are baked, so a generated model that came
    out flipped can be straightened first. Geometry world placement follows
    the rotation (the whole model turns as one rigid body).
    """
    axes = [float(value) for value in rotation_deg]
    if len(axes) != 3:
        raise ValueError("rotation_deg harus berisi tiga angka (X Y Z)")
    if all(abs(value) < _EPS for value in axes):
        return {"rotated_objects": [], "rotation_deg": [0.0, 0.0, 0.0]}
    rotation = (
        Matrix.Rotation(math.radians(axes[2]), 4, "Z")
        @ Matrix.Rotation(math.radians(axes[1]), 4, "Y")
        @ Matrix.Rotation(math.radians(axes[0]), 4, "X")
    )
    bpy.context.view_layer.update()
    targets = {
        obj.name: rotation @ obj.matrix_world for obj in _live_objects()
    }
    _apply_world_targets(targets)
    bpy.context.view_layer.update()
    return {
        "rotated_objects": sorted(targets),
        "rotation_deg": _float_list(axes, 6),
    }


def op_fix_transform(params):
    """Apply scale + rotation so scale becomes 1 and rotation 0.

    ``rotation_deg`` (optional) turns the model first, before scale and
    rotation are applied.
    """
    detail = {}
    rotation_deg = params.get("rotation_deg")
    if rotation_deg:
        detail["rotation_correction"] = apply_rotation_correction(rotation_deg)
    detail.update(apply_object_transforms())
    return detail


def op_fix_origin(params):
    """Move each mesh origin to a chosen anchor; geometry stays in place.

    ``mode`` = ``feet`` (bottom-center, default) | ``center`` (bbox center)
    | ``bottom`` (lowest point of the model).
    """
    mode = str(params.get("mode") or "feet").strip().lower()
    if mode not in ORIGIN_MODES:
        raise ValueError(
            "mode '%s' tidak didukung. Didukung: %s"
            % (mode, ", ".join(ORIGIN_MODES))
        )
    bpy.context.view_layer.update()
    objects = _live_objects()
    targets = {obj.name: obj.matrix_world.copy() for obj in objects}
    moved = []
    skipped = []
    for obj in objects:
        if obj.type != "MESH":
            continue
        bounds = _object_world_bounds(obj)
        if bounds is None:
            continue
        if obj.data.users > 1:
            skipped.append(
                {
                    "object": obj.name,
                    "reason": "mesh data dipakai lebih dari satu object",
                }
            )
            continue
        lo, hi = bounds
        if mode == "center":
            pivot = Vector([(lo[i] + hi[i]) / 2.0 for i in range(3)])
        elif mode == "bottom":
            pivot = Vector((lo[0], lo[1], lo[2]))
        else:  # feet -> bottom-center of the bounding box
            pivot = Vector(((lo[0] + hi[0]) / 2.0, (lo[1] + hi[1]) / 2.0, lo[2]))
        world = targets[obj.name]
        local_delta = world.inverted() @ pivot
        # geometry moves back by the same amount the origin moves forward
        obj.data.transform(Matrix.Translation(-local_delta), shape_keys=True)
        new_world = world.copy()
        new_world.translation = pivot
        targets[obj.name] = new_world
        moved.append(obj.name)
    _apply_world_targets(targets)
    bpy.context.view_layer.update()
    return {"mode": mode, "moved_objects": moved, "skipped_objects": skipped}


def op_normalize_size(params):
    """Uniform scale so the model's Z height equals ``target_height_m``."""
    height_target = params.get("target_height_m")
    if height_target is None:
        raise ValueError("target_height_m wajib diisi dan harus lebih besar dari 0")
    height_target = float(height_target)
    if height_target <= 0:
        raise ValueError("target_height_m harus lebih besar dari 0")
    # First make every object's own scale 1 so the factor lands in the data.
    detail = apply_object_transforms()
    lo, hi = scene_bounds()
    if lo is None:
        raise RuntimeError("Scene tidak punya mesh untuk dinormalisasi")
    height = hi[2] - lo[2]
    if height <= _EPS:
        raise RuntimeError(
            "Tinggi model (sumbu Z) nol; tidak bisa dinormalisasi ke target_height_m"
        )
    factor = height_target / height
    scale_matrix = Matrix.Diagonal((factor, factor, factor, 1.0))
    targets = {
        obj.name: scale_matrix @ obj.matrix_world for obj in _live_objects()
    }
    _apply_world_targets(targets)
    bpy.context.view_layer.update()
    detail.update(apply_object_transforms())
    lo_after, hi_after = scene_bounds()
    height_after = (hi_after[2] - lo_after[2]) if lo_after is not None else 0.0
    detail["scale_factor"] = round(factor, 8)
    detail["target_height_m"] = height_target
    detail["height_before_m"] = round(height, 6)
    detail["height_after_m"] = round(height_after, 6)
    return detail


def op_center_ground(params):  # noqa: ARG001 - signature shared by all ops
    """Move the model so bottom-center sits on the world origin (z = 0)."""
    lo, hi = scene_bounds()
    if lo is None:
        raise RuntimeError("Scene tidak punya mesh untuk di-center")
    delta = Vector(
        (
            -((lo[0] + hi[0]) / 2.0),
            -((lo[1] + hi[1]) / 2.0),
            -lo[2],
        )
    )
    translation = Matrix.Translation(delta)
    targets = {
        obj.name: translation @ obj.matrix_world for obj in _live_objects()
    }
    _apply_world_targets(targets)
    bpy.context.view_layer.update()
    return {
        "translated_objects": sorted(targets),
        "translation": _float_list(delta),
    }


OPERATIONS = {
    "fix_transform": op_fix_transform,
    "fix_origin": op_fix_origin,
    "normalize_size": op_normalize_size,
    "center_ground": op_center_ground,
}


def parse_rotation_deg(text):
    """Parse ``"rx,ry,rz"`` degrees; empty/None means no correction."""
    raw = str(text if text is not None else "").strip()
    if not raw:
        return None
    parts = [part.strip() for part in raw.replace(";", ",").split(",")]
    if len(parts) != 3:
        raise ValueError(
            "rotation_deg harus berisi tiga angka derajat X,Y,Z (contoh: 0,0,90); "
            "diterima: '%s'" % raw
        )
    try:
        return [float(part) for part in parts]
    except ValueError:
        raise ValueError(
            "rotation_deg '%s' berisi nilai yang bukan angka derajat" % raw
        )


def main():
    args = _take_argv()
    if len(args) < 4:
        raise ValueError(
            "Argumen script transform tidak lengkap: <op> <in> <out> <fmt> "
            "[target_height_m] [mode] [rotation_deg]"
        )
    op = args[0].strip().lower()
    in_path = os.path.abspath(args[1])
    out_path = os.path.abspath(args[2])
    fmt = args[3].strip().lower()
    target_height_m = None
    if len(args) > 4 and args[4].strip():
        target_height_m = float(args[4])
    mode = args[5].strip().lower() if len(args) > 5 else ""
    rotation_deg = parse_rotation_deg(args[6]) if len(args) > 6 else None

    if op not in OPERATIONS:
        raise ValueError(
            "Operasi '%s' tidak didukung. Didukung: %s"
            % (op, ", ".join(sorted(OPERATIONS)))
        )
    if fmt not in EXPORTERS:
        raise ValueError(
            "Format tujuan '%s' tidak didukung. Didukung: %s"
            % (fmt, ", ".join(sorted(EXPORTERS)))
        )
    if op == "normalize_size" and target_height_m is None:
        raise ValueError(
            "target_height_m wajib untuk normalize_size dan harus lebih besar "
            "dari 0 (contoh: 1.75)"
        )
    if mode and mode not in ORIGIN_MODES:
        raise ValueError(
            "mode '%s' tidak didukung. Didukung: %s"
            % (mode, ", ".join(ORIGIN_MODES))
        )
    in_ext = os.path.splitext(in_path)[1].lower()
    if in_ext not in SUPPORTED_FORMATS:
        raise ValueError(
            "Format '%s' tidak didukung. Didukung: %s"
            % (in_ext or "(tanpa ekstensi)", ", ".join(SUPPORTED_FORMATS))
        )

    load_file(in_path, in_ext)
    before = scene_metrics()

    detail = OPERATIONS[op]({
        "target_height_m": target_height_m,
        "mode": mode or "feet",
        "rotation_deg": rotation_deg,
    }) or {}
    bpy.context.view_layer.update()
    after = scene_metrics()

    _select_all_if_needed(False)
    EXPORTERS[fmt](out_path, True, False)

    if not os.path.isfile(out_path):
        raise RuntimeError(
            "Blender selesai tanpa error tetapi file keluaran tidak ada: %s"
            % out_path
        )
    output_bytes = os.path.getsize(out_path)

    # Re-load the exported file in a clean scene to prove the result is valid.
    load_file(out_path, os.path.splitext(out_path)[1].lower())
    output_check = scene_metrics()

    return {
        "operation": op,
        "input": in_path,
        "output": out_path,
        "format_out": fmt,
        "output_bytes": output_bytes,
        "target_height_m": target_height_m,
        "mode": mode or "feet",
        "rotation_deg": rotation_deg,
        "height_before_m": detail.get("height_before_m"),
        "height_after_m": detail.get("height_after_m"),
        "before": before,
        "after": after,
        "output_check": output_check,
        "triangles_preserved": before.get("triangles") == after.get("triangles"),
        "detail": detail,
    }


try:
    emit({"ok": True, "report": main()})
except Exception as exc:  # noqa: BLE001 - always report a clear message
    trace = sys.exc_info()[2]
    where = ""
    while trace is not None:
        where = "%s:%s" % (
            os.path.basename(trace.tb_frame.f_code.co_filename),
            trace.tb_lineno,
        )
        trace = trace.tb_next
    emit(
        {
            "ok": False,
            "error_type": type(exc).__name__,
            "error": str(exc),
            "where": where,
        }
    )
