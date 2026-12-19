"""In-Blender script: read a 3D file and report its contents as JSON.

Run by ``BlenderCoderService.run_script`` as::

    blender --background --python <this script> -- <path-to-3d-file>

The result is printed as JSON wrapped in marker lines (``JSON_BEGIN`` /
``JSON_END``) so the service can pick it out of Blender's own chatter.
Blender is only used to *read* the file: nothing is ever written back.

Written against the Blender 5.3 Python API (verified headless):
  * import operators live in ``bpy.ops.wm.obj_import`` (not
    ``import_scene.obj``), ``bpy.ops.import_scene.fbx`` /
    ``bpy.ops.import_scene.gltf``;
  * ``Mesh.calc_loop_triangles()`` for triangle counts (``calc_normals_split``
    no longer exists);
  * ``Action`` has no ``fcurves`` attribute anymore — frame range comes from
    ``action.frame_range``.
"""

import json
import math
import os
import sys

import bpy
from mathutils import Vector

#: Must match the constants in ``services/blender_service.py``.
JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

SUPPORTED_FORMATS = (".fbx", ".obj", ".gltf", ".glb", ".blend")

#: Fraction of faces pointing "inward" before a flipped normal is suspected.
FLIP_WARN_RATIO = 0.7
#: Triangle count above which a short heads-up is reported.
HIGH_TRIANGLE_COUNT = 100000


def emit(payload):
    """Print ``payload`` as JSON between the marker lines."""
    sys.stdout.write("\n" + JSON_BEGIN + "\n")
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.write(JSON_END + "\n")
    sys.stdout.flush()


def _round(values, digits=4):
    return [round(float(value), digits) for value in values]


def _take_argv():
    argv = sys.argv
    if "--" in argv:
        return argv[argv.index("--") + 1 :]
    return []


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
def load_file(path, ext):
    """Open/import the 3D file into an empty scene (read-only)."""
    if ext == ".blend":
        bpy.ops.wm.open_mainfile(filepath=path)
        return
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=path)
    elif ext in (".gltf", ".glb"):
        bpy.ops.import_scene.gltf(filepath=path)
    else:
        raise ValueError("Format '%s' tidak didukung script inspect" % ext)


# --------------------------------------------------------------------------- #
# Per-object measurements
# --------------------------------------------------------------------------- #
def mesh_stats(obj):
    mesh = obj.data
    mesh.calc_loop_triangles()
    polygons = mesh.polygons
    ngons = sum(1 for poly in polygons if poly.loop_total > 4)
    materials = [slot.material.name for slot in obj.material_slots if slot.material]
    return {
        "vertices": len(mesh.vertices),
        "faces": len(polygons),
        "triangles": len(mesh.loop_triangles),
        "ngons": ngons,
        "has_uv": len(mesh.uv_layers) > 0,
        "uv_layers": [layer.name for layer in mesh.uv_layers],
        "materials": materials,
    }


def inward_face_ratio(mesh):
    """Share of faces whose normal points toward the mesh centroid."""
    if len(mesh.vertices) < 4 or len(mesh.polygons) < 4:
        return 0.0
    total = Vector((0.0, 0.0, 0.0))
    for vertex in mesh.vertices:
        total += vertex.co
    center = total / float(len(mesh.vertices))
    inward = 0
    for poly in mesh.polygons:
        if (poly.center - center).dot(poly.normal) < 0.0:
            inward += 1
    return inward / float(len(mesh.polygons))


def world_bbox(obj):
    """World-space bounding box of ``obj`` (min / max / size)."""
    try:
        corners = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
    except Exception:
        return None
    if not corners:
        return None
    xs = [corner.x for corner in corners]
    ys = [corner.y for corner in corners]
    zs = [corner.z for corner in corners]
    return {
        "min": _round([min(xs), min(ys), min(zs)]),
        "max": _round([max(xs), max(ys), max(zs)]),
        "size": _round([max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)]),
    }


def rotation_deg(obj):
    try:
        euler = obj.matrix_world.to_euler()
        return [round(math.degrees(value), 3) for value in euler]
    except Exception:
        return [0.0, 0.0, 0.0]


def _is_unit_scale(scale, tol=1e-4):
    return all(abs(float(value) - 1.0) <= tol for value in scale)


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def build_report(path, ext):
    objects = []
    armatures = []
    warnings = []
    total_triangles = 0
    total_vertices = 0
    mesh_count = 0
    materials = set()
    overall_min = None
    overall_max = None

    for obj in bpy.data.objects:
        entry = {
            "name": obj.name,
            "type": obj.type,
            "scale": _round(obj.scale),
            "rotation_deg": rotation_deg(obj),
        }

        if obj.type == "MESH":
            stats = mesh_stats(obj)
            entry.update(stats)
            mesh_count += 1
            total_triangles += stats["triangles"]
            total_vertices += stats["vertices"]
            materials.update(stats["materials"])

            bbox = world_bbox(obj)
            if bbox:
                entry["bbox"] = bbox
                if overall_min is None:
                    overall_min = list(bbox["min"])
                    overall_max = list(bbox["max"])
                else:
                    overall_min = [
                        min(overall_min[i], bbox["min"][i]) for i in range(3)
                    ]
                    overall_max = [
                        max(overall_max[i], bbox["max"][i]) for i in range(3)
                    ]

            if stats["faces"] and not stats["has_uv"]:
                warnings.append(
                    "Mesh '%s' belum punya UV map (tekstur tidak akan tampil benar)."
                    % obj.name
                )

            ratio = inward_face_ratio(obj.data)
            if ratio >= FLIP_WARN_RATIO:
                warnings.append(
                    "Normal mesh '%s' kemungkinan terbalik (~%d%% face menghadap ke dalam)."
                    % (obj.name, int(round(ratio * 100)))
                )

            if not _is_unit_scale(obj.scale):
                warnings.append(
                    "Object '%s' berskala (%s), bukan (1, 1, 1)."
                    % (
                        obj.name,
                        ", ".join("%g" % round(float(v), 4) for v in obj.scale),
                    )
                )

        elif obj.type == "ARMATURE":
            bones = [bone.name for bone in obj.data.bones]
            armatures.append(
                {
                    "object": obj.name,
                    "bone_count": len(bones),
                    "bones": bones,
                }
            )

        objects.append(entry)

    local_actions = []
    for action in bpy.data.actions:
        frame_range = [float(value) for value in action.frame_range]
        local_actions.append(
            {
                "name": action.name,
                "frame_start": round(frame_range[0], 3),
                "frame_end": round(frame_range[1], 3),
            }
        )

    images = []
    for image in bpy.data.images:
        if image.name in ("Render Result", "Viewer Node"):
            continue
        if getattr(image, "source", "") == "VIEWER":
            continue
        filepath = getattr(image, "filepath", "") or ""
        images.append(
            {
                "name": image.name,
                "file": os.path.basename(filepath) if filepath else "",
            }
        )

    if total_triangles > HIGH_TRIANGLE_COUNT:
        warnings.append(
            "Total segitiga %d melebihi %d; pertimbangkan decimate atau LOD."
            % (total_triangles, HIGH_TRIANGLE_COUNT)
        )

    scene = bpy.context.scene
    overall_bbox = None
    if overall_min is not None:
        overall_bbox = {
            "min": _round(overall_min),
            "max": _round(overall_max),
            "size": _round([overall_max[i] - overall_min[i] for i in range(3)]),
        }

    return {
        "file": path,
        "format": ext,
        "blender_version": bpy.app.version_string,
        "object_count": len(objects),
        "objects": objects,
        "armatures": armatures,
        "actions": local_actions,
        "scene": {
            "fps": scene.render.fps if scene else 0,
            "frame_start": scene.frame_start if scene else 0,
            "frame_end": scene.frame_end if scene else 0,
        },
        "images": {
            "has_textures": bool(images),
            "count": len(images),
            "files": images,
        },
        "overall_bbox": overall_bbox,
        "totals": {
            "objects": len(objects),
            "meshes": mesh_count,
            "vertices": total_vertices,
            "triangles": total_triangles,
            "bones": sum(item["bone_count"] for item in armatures),
            "materials": len(materials),
        },
        "warnings": warnings,
    }


def _round4(value):
    return round(float(value), 4)


def _armature_objects():
    return [obj for obj in bpy.context.scene.objects if obj.type == "ARMATURE"]


def _mesh_objects():
    shapes = set()
    for obj in bpy.context.scene.objects:
        if obj.type != "ARMATURE":
            continue
        for pbone in obj.pose.bones:
            if pbone.custom_shape is not None:
                shapes.add(pbone.custom_shape.name)
    return [
        obj
        for obj in bpy.context.scene.objects
        if obj.type == "MESH" and obj.name not in shapes
    ]


def build_armature_report(path, ext):
    """Read-only report of armatures, bones, vertex groups and weights."""
    armatures = _armature_objects()
    armature_reports = []
    deform_names = set()
    for arm_obj in armatures:
        bones = []
        for bone in arm_obj.data.bones:
            parent = bone.parent.name if bone.parent is not None else None
            bones.append(
                {
                    "name": bone.name,
                    "parent": parent,
                    "use_deform": bool(bone.use_deform),
                    "head": _round4_list(bone.head_local),
                    "tail": _round4_list(bone.tail_local),
                    "length": round(float(bone.length), 4),
                }
            )
            if bone.use_deform:
                deform_names.add(bone.name)
        armature_reports.append(
            {"name": arm_obj.name, "bone_count": len(bones), "bones": bones}
        )

    meshes = _mesh_objects()
    mesh_reports = []
    all_group_names = set()
    groups_without_bone = set()
    unweighted_by_mesh = {}
    max_influences_by_mesh = {}
    for obj in meshes:
        group_names = [g.name for g in obj.vertex_groups]
        all_group_names.update(group_names)
        arm_mods = [
            mod.object.name
            for mod in obj.modifiers
            if mod.type == "ARMATURE" and mod.object is not None
        ]
        unweighted = 0
        max_influences = 0
        for vertex in obj.data.vertices:
            count = sum(1 for g in vertex.groups if g.weight > 0.0)
            if count == 0:
                unweighted += 1
            if count > max_influences:
                max_influences = count
        mesh_reports.append(
            {
                "name": obj.name,
                "vertex_group_count": len(group_names),
                "vertex_group_names": group_names,
                "modifier_armature_names": arm_mods,
                "unweighted_vertex_count": unweighted,
                "max_influences": max_influences,
            }
        )
        unweighted_by_mesh[obj.name] = unweighted
        max_influences_by_mesh[obj.name] = max_influences
        for group_name in group_names:
            if group_name not in deform_names:
                groups_without_bone.add(group_name)

    return {
        "file": path,
        "format": ext,
        "readonly": True,
        "armature_count": len(armatures),
        "armature_names": [item["name"] for item in armature_reports],
        "bone_count": sum(item["bone_count"] for item in armature_reports),
        "armatures": armature_reports,
        "bones": [bone for item in armature_reports for bone in item["bones"]],
        "mesh_count": len(mesh_reports),
        "meshes": mesh_reports,
        "unweighted_vertex_count_by_mesh": unweighted_by_mesh,
        "max_influences_by_mesh": max_influences_by_mesh,
        "bones_without_vertex_group": sorted(deform_names - all_group_names),
        "vertex_groups_without_bone": sorted(groups_without_bone),
        "warnings": [],
    }


def _round4_list(values):
    return [round(float(value), 4) for value in values]


def main():
    args = _take_argv()
    if not args or not args[0].strip():
        raise ValueError("Path file 3D tidak diberikan ke script inspect")
    armature_mode = len(args) >= 2 and args[0].strip().lower() == "armature"
    raw_path = args[1] if armature_mode else args[0]
    path = os.path.abspath(raw_path)
    ext = os.path.splitext(path)[1].lower()
    if ext not in SUPPORTED_FORMATS:
        raise ValueError(
            "Format '%s' tidak didukung. Didukung: %s"
            % (ext or "(tanpa ekstensi)", ", ".join(SUPPORTED_FORMATS))
        )
    load_file(path, ext)
    if armature_mode:
        return build_armature_report(path, ext)
    return build_report(path, ext)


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
