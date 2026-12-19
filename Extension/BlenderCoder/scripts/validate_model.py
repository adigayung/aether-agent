"""In-Blender script: deeper validation of a 3D file (read-only).

Run by ``BlenderCoderService.run_script`` as::

    blender --background --python <this script> -- <path-to-3d-file>

Prints a JSON report with issues grouped by severity (error / warning / info)
and a summary count per severity. A clean model yields an empty issue list.
Written against the Blender 5.3 Python API (verified headless).
"""

import json
import math
import os
import sys

import bpy
import bmesh
from mathutils import Vector

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

SUPPORTED_FORMATS = (".fbx", ".obj", ".gltf", ".glb", ".blend")

#: Fraction of faces pointing inward before a flipped normal is suspected.
FLIP_WARN_RATIO = 0.7
#: Triangle thresholds for mobile games.
HIGH_TRIANGLES_WARNING = 100000
HIGH_TRIANGLES_ERROR = 500000
#: Ground contact tolerance (metres).
GROUND_TOL = 0.02
#: Origin considered "far" when outside the bbox by more than this share of
#: the longest bbox dimension.
ORIGIN_FAR_RATIO = 0.25
#: Reasonable model size range in metres.
MIN_REASONABLE_SIZE = 0.001
MAX_REASONABLE_SIZE = 1000.0
#: Max bones per vertex before it is reported.
MAX_BONE_INFLUENCES = 4


def emit(payload):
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


def load_file(path, ext):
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
        raise ValueError("Format '%s' tidak didukung script validate" % ext)


def world_bbox(obj):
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
        "min": [min(xs), min(ys), min(zs)],
        "max": [max(xs), max(ys), max(zs)],
        "size": [max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)],
    }


def _is_unit_scale(scale, tol=1e-4):
    return all(abs(float(value) - 1.0) <= tol for value in scale)


def _rotation_nonzero(obj, tol=1e-3):
    try:
        euler = obj.matrix_world.to_euler()
    except Exception:
        return False
    return any(abs(float(value)) > tol for value in euler)


def _issue(issues, severity, obj_name, code, message):
    issues.append(
        {
            "severity": severity,
            "object": obj_name,
            "code": code,
            "message": message,
        }
    )


# --------------------------------------------------------------------------- #
# Mesh topology checks
# --------------------------------------------------------------------------- #
def check_mesh_topology(obj, issues):
    mesh = obj.data
    name = obj.name
    bm = bmesh.new()
    bm.from_mesh(mesh)
    try:
        non_manifold = 0
        boundary = 0
        loose_edges = 0
        for edge in bm.edges:
            if edge.is_boundary:
                boundary += 1
            elif not edge.is_manifold:
                non_manifold += 1
            if not edge.link_faces:
                loose_edges += 1
        used_verts = set()
        for edge in bm.edges:
            for vert in edge.verts:
                used_verts.add(vert.index)
        loose_verts = 0
        for vert in bm.verts:
            if vert.index not in used_verts:
                loose_verts += 1
        degenerate = 0
        seen_faces = {}
        duplicate_faces = 0
        for face in bm.faces:
            if face.calc_area() <= 1e-9:
                degenerate += 1
            key = tuple(
                sorted(
                    (round(vert.co.x, 5), round(vert.co.y, 5), round(vert.co.z, 5))
                    for vert in face.verts
                )
            )
            if key in seen_faces:
                duplicate_faces += 1
            else:
                seen_faces[key] = face.index
    finally:
        bm.free()

    if non_manifold:
        _issue(
            issues, "error", name, "mesh.non_manifold_edges",
            "Mesh '%s' punya %d edge non-manifold (>2 face atau wire)."
            % (name, non_manifold),
        )
    if boundary:
        _issue(
            issues, "warning", name, "mesh.boundary_edges",
            "Mesh '%s' punya %d boundary edge (lubang / mesh terbuka)."
            % (name, boundary),
        )
    if loose_verts:
        _issue(
            issues, "warning", name, "mesh.loose_vertices",
            "Mesh '%s' punya %d vertex melayang (tidak terhubung edge)."
            % (name, loose_verts),
        )
    if loose_edges:
        _issue(
            issues, "warning", name, "mesh.loose_edges",
            "Mesh '%s' punya %d edge melayang (tidak punya face)."
            % (name, loose_edges),
        )
    if degenerate:
        _issue(
            issues, "error", name, "mesh.degenerate_faces",
            "Mesh '%s' punya %d face degenerate (luas nol)."
            % (name, degenerate),
        )
    if duplicate_faces:
        _issue(
            issues, "warning", name, "mesh.duplicate_faces",
            "Mesh '%s' punya %d face dobel (vertex set sama)."
            % (name, duplicate_faces),
        )


def inward_face_ratio(mesh):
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


# --------------------------------------------------------------------------- #
# UV / material checks
# --------------------------------------------------------------------------- #
def check_uv_material(obj, issues):
    mesh = obj.data
    name = obj.name
    if len(mesh.polygons) and not len(mesh.uv_layers):
        _issue(
            issues, "warning", name, "uv.missing",
            "Mesh '%s' punya %d face tapi tidak punya UV map."
            % (name, len(mesh.polygons)),
        )
    if not len(obj.material_slots):
        _issue(
            issues, "warning", name, "material.none",
            "Mesh '%s' tidak punya material slot sama sekali." % name,
        )
        return
    for slot in obj.material_slots:
        mat = slot.material
        if mat is None:
            _issue(
                issues, "warning", name, "material.empty_slot",
                "Mesh '%s' punya slot material kosong." % name,
            )
            continue
        if mat.use_nodes:
            nodes = mat.node_tree.nodes if mat.node_tree else []
            outputs = [n for n in nodes if n.type == "OUTPUT_MATERIAL"]
            if not nodes or not outputs:
                _issue(
                    issues, "warning", name, "material.empty",
                    "Material '%s' pada '%s' tidak punya node output/surface."
                    % (mat.name, name),
                )
        for node in (mat.node_tree.nodes if mat.use_nodes and mat.node_tree else []):
            if node.type != "TEX_IMAGE" or node.image is None:
                continue
            image = node.image
            if getattr(image, "packed_file", None) is not None:
                continue
            filepath = getattr(image, "filepath", "") or ""
            if not filepath:
                continue
            resolved = bpy.path.abspath(filepath)
            if not os.path.isfile(resolved):
                _issue(
                    issues, "error", name, "material.missing_texture",
                    "Tekstur '%s' untuk material '%s' pada '%s' tidak ditemukan: %s"
                    % (image.name, mat.name, name, resolved),
                )


# --------------------------------------------------------------------------- #
# Transform checks
# --------------------------------------------------------------------------- #
def check_transform(obj, issues, bbox):
    name = obj.name
    if not _is_unit_scale(obj.scale):
        _issue(
            issues, "warning", name, "transform.scale",
            "Object '%s' berskala (%s), bukan (1, 1, 1)."
            % (name, ", ".join("%g" % round(float(v), 4) for v in obj.scale)),
        )
    if _rotation_nonzero(obj):
        euler = obj.matrix_world.to_euler()
        _issue(
            issues, "warning", name, "transform.rotation",
            "Rotasi object '%s' belum di-apply (X %.1f deg, Y %.1f deg, Z %.1f deg)."
            % (name, math.degrees(euler.x), math.degrees(euler.y), math.degrees(euler.z)),
        )
    if bbox is None:
        return
    bmin = bbox["min"]
    bmax = bbox["max"]
    size = bbox["size"]
    max_dim = max(size) if size else 0.0
    if max_dim <= 0.0:
        return

    origin = obj.matrix_world.translation
    closest = [min(max(origin[i], bmin[i]), bmax[i]) for i in range(3)]
    distance = math.sqrt(sum((origin[i] - closest[i]) ** 2 for i in range(3)))
    if distance > max(max_dim * ORIGIN_FAR_RATIO, 0.0001):
        _issue(
            issues, "warning", name, "transform.origin_far",
            "Origin object '%s' berjarak %.3f m dari bounding box model."
            % (name, distance),
        )

    if bmin[2] > GROUND_TOL:
        _issue(
            issues, "warning", name, "transform.floating",
            "Object '%s' melayang %.3f m di atas tanah (Z minimum %.3f)."
            % (name, bmin[2], bmin[2]),
        )
    elif bmin[2] < -GROUND_TOL:
        _issue(
            issues, "warning", name, "transform.below_ground",
            "Object '%s' tenggelam %.3f m di bawah tanah (Z minimum %.3f)."
            % (name, abs(bmin[2]), bmin[2]),
        )

    if max_dim < MIN_REASONABLE_SIZE:
        _issue(
            issues, "warning", name, "transform.too_small",
            "Ukuran object '%s' sangat kecil: %.6f m (satuan meter)."
            % (name, max_dim),
        )
    elif max_dim > MAX_REASONABLE_SIZE:
        _issue(
            issues, "warning", name, "transform.too_large",
            "Ukuran object '%s' sangat besar: %.1f m (satuan meter)."
            % (name, max_dim),
        )


# --------------------------------------------------------------------------- #
# Rig checks
# --------------------------------------------------------------------------- #
def _bound_to_armature(obj):
    for modifier in obj.modifiers:
        if modifier.type == "ARMATURE" and modifier.object is not None:
            return modifier.object.name
    return ""


def check_rig(mesh_obj, armature_objs, issues):
    name = mesh_obj.name
    if not armature_objs:
        return
    armature_name = _bound_to_armature(mesh_obj)
    if not armature_name:
        _issue(
            issues, "error", name, "rig.not_bound",
            "Mesh '%s' tidak terikat ke armature (%s ada di file)."
            % (name, ", ".join(sorted(armature_objs))),
        )
        return
    bone_map = {}
    for obj in bpy.data.objects:
        if obj.type == "ARMATURE" and obj.name == armature_name:
            for bone in obj.data.bones:
                bone_map[bone.name] = bone.name
    group_names = {group.index: group.name for group in mesh_obj.vertex_groups}
    unweighted = 0
    over_limit = 0
    for vertex in mesh_obj.data.vertices:
        influences = 0
        for entry in vertex.groups:
            group_name = group_names.get(entry.group)
            if group_name in bone_map and entry.weight > 0.0:
                influences += 1
        if influences == 0:
            unweighted += 1
        elif influences > MAX_BONE_INFLUENCES:
            over_limit += 1
    if unweighted:
        _issue(
            issues, "warning", name, "rig.unweighted_vertices",
            "Mesh '%s' punya %d vertex tanpa weight tulang." % (name, unweighted),
        )
    if over_limit:
        _issue(
            issues, "warning", name, "rig.too_many_influences",
            "Mesh '%s' punya %d vertex dengan lebih dari %d tulang."
            % (name, over_limit, MAX_BONE_INFLUENCES),
        )


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def build_report(path, ext):
    issues = []
    armature_names = []
    mesh_objects = []
    total_triangles = 0

    for obj in bpy.data.objects:
        if obj.type == "ARMATURE":
            armature_names.append(obj.name)
        elif obj.type == "MESH":
            mesh_objects.append(obj)

    for obj in mesh_objects:
        mesh = obj.data
        mesh.calc_loop_triangles()
        total_triangles += len(mesh.loop_triangles)

        check_mesh_topology(obj, issues)
        check_uv_material(obj, issues)
        bbox = world_bbox(obj)
        check_transform(obj, issues, bbox)

        ratio = inward_face_ratio(mesh)
        if ratio >= FLIP_WARN_RATIO:
            _issue(
                issues, "warning", obj.name, "mesh.flipped_normals",
                "Normal mesh '%s' kemungkinan terbalik (~%d%% face menghadap ke dalam)."
                % (obj.name, int(round(ratio * 100))),
            )

        check_rig(obj, armature_names, issues)

    if total_triangles > HIGH_TRIANGLES_ERROR:
        _issue(
            issues, "error", "SCENE", "scene.triangle_count",
            "Total segitiga %d sangat besar untuk game HP (batas %d)."
            % (total_triangles, HIGH_TRIANGLES_ERROR),
        )
    elif total_triangles > HIGH_TRIANGLES_WARNING:
        _issue(
            issues, "warning", "SCENE", "scene.triangle_count",
            "Total segitiga %d besar untuk game HP (disarankan <= %d)."
            % (total_triangles, HIGH_TRIANGLES_WARNING),
        )

    summary = {
        "error": sum(1 for item in issues if item["severity"] == "error"),
        "warning": sum(1 for item in issues if item["severity"] == "warning"),
        "info": sum(1 for item in issues if item["severity"] == "info"),
    }

    return {
        "file": path,
        "format": ext,
        "blender_version": bpy.app.version_string,
        "object_count": len(bpy.data.objects),
        "mesh_count": len(mesh_objects),
        "armature_count": len(armature_names),
        "triangles": total_triangles,
        "issue_count": len(issues),
        "summary": summary,
        "issues": issues,
    }


def main():
    args = _take_argv()
    if not args or not args[0].strip():
        raise ValueError("Path file 3D tidak diberikan ke script validate")
    path = os.path.abspath(args[0])
    ext = os.path.splitext(path)[1].lower()
    if ext not in SUPPORTED_FORMATS:
        raise ValueError(
            "Format '%s' tidak didukung. Didukung: %s"
            % (ext or "(tanpa ekstensi)", ", ".join(SUPPORTED_FORMATS))
        )
    load_file(path, ext)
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
