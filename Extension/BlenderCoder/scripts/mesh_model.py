"""In-Blender script: apply ONE mesh operation, then export the result.

Run by ``BlenderCoderService.run_script`` as::

    blender --background --python <this script> -- <op> <in> <out> <fmt> \
[arg1] [arg2] [arg3]

``op`` is one of ``cleanup_mesh``, ``decimate``, ``triangulate``,
``smooth_shade``, ``separate_merge``, ``remesh``, ``uv_unwrap``,
``lod_create``.

Per-op trailing arguments:

* cleanup_mesh  -> arg1 = merge_distance (float, default 0.0001)
* decimate      -> arg1 = target_triangles (int) OR arg2 = ratio (float)
* triangulate   -> (none)
* smooth_shade  -> arg1 = mode (auto|smooth|flat), arg2 = angle_deg (float)
* separate_merge-> arg1 = mode (separate_loose|separate_material|merge_all)
* remesh        -> arg1 = voxel_size_m (float, empty = hitung otomatis)
* uv_unwrap     -> arg1 = method (smart|cube), arg2 = margin (float, 0.003)
* lod_create    -> <out> = output_dir, arg1 = ratios (koma), arg2 = overwrite

``fmt`` is one of ``fbx`` (Unity settings), ``glb``, ``obj``, ``blend`` and
uses the SAME exporters / settings as ``export_model.py``. The input file is
only read, never written.
"""

import json
import math
import os
import sys

import bmesh
import bpy
import mathutils

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

SUPPORTED_FORMATS = (".fbx", ".obj", ".gltf", ".glb", ".blend")

CLEANUP_OPS = ("cleanup_mesh",)
DECIMATE_OPS = ("decimate",)
TRIANGULATE_OPS = ("triangulate",)
SMOOTH_MODES = ("auto", "smooth", "flat")
SEPARATE_MODES = ("separate_loose", "separate_material", "merge_all")
UV_METHODS = ("smart", "cube")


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
        raise ValueError("Format '%s' tidak didukung script mesh" % ext)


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
def _mesh_objects():
    shapes = _custom_shape_objects()
    return [
        obj
        for obj in bpy.context.scene.objects
        if obj.type == "MESH" and obj.name not in shapes
    ]


def _armature_bound_meshes(meshes):
    count = 0
    for obj in meshes:
        bound = False
        for mod in obj.modifiers:
            if mod.type == "ARMATURE" and mod.object is not None:
                bound = True
                break
        if bound:
            count += 1
    return count


def scene_metrics():
    """Objects, meshes, vertices, faces, triangles, ngons, materials, UV."""
    shapes = _custom_shape_objects()
    live = [obj for obj in bpy.context.scene.objects if obj.name not in shapes]
    meshes = [obj for obj in live if obj.type == "MESH"]
    vertices = 0
    faces = 0
    triangles = 0
    ngons = 0
    has_uv = False
    material_names = set()
    material_slots = 0
    vertex_groups = 0
    for obj in meshes:
        mesh = obj.data
        vertices += len(mesh.vertices)
        faces += len(mesh.polygons)
        mesh.calc_loop_triangles()
        triangles += len(mesh.loop_triangles)
        ngons += sum(1 for poly in mesh.polygons if len(poly.vertices) > 4)
        if len(mesh.uv_layers) > 0:
            has_uv = True
        material_slots += len(obj.material_slots)
        for slot in obj.material_slots:
            if slot.material is not None:
                material_names.add(slot.material.name)
        vertex_groups += len(obj.vertex_groups)
    return {
        "objects": len(live),
        "meshes": len(meshes),
        "vertices": vertices,
        "faces": faces,
        "triangles": triangles,
        "ngons": ngons,
        "materials": len(material_names),
        "material_slots": material_slots,
        "has_uv": has_uv,
        "vertex_groups": vertex_groups,
        "armature_bound_meshes": _armature_bound_meshes(meshes),
        "armatures": sum(1 for obj in live if obj.type == "ARMATURE"),
    }


def _loss_warnings(before, after, op):
    """Report anything that could not be kept (never fail silently)."""
    warnings = []
    if before.get("has_uv") and not after.get("has_uv"):
        warnings.append("UV hilang seluruhnya setelah operasi %s." % op)
    if before.get("materials", 0) > after.get("materials", 0):
        warnings.append(
            "Material berkurang: %s -> %s slot material."
            % (before.get("materials"), after.get("materials"))
        )
    if before.get("vertex_groups", 0) > after.get("vertex_groups", 0):
        warnings.append(
            "Vertex group berkurang: %s -> %s."
            % (before.get("vertex_groups"), after.get("vertex_groups"))
        )
    if before.get("armature_bound_meshes", 0) > after.get("armature_bound_meshes", 0):
        warnings.append(
            "Mesh terikat armature berkurang: %s -> %s."
            % (
                before.get("armature_bound_meshes"),
                after.get("armature_bound_meshes"),
            )
        )
    return warnings


def _mesh_bmesh(obj):
    """BMesh for ``obj.data`` with UV/material/groups data intact."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    return bm


def _write_bmesh(bm, obj):
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


# --------------------------------------------------------------------------- #
# Operations
# --------------------------------------------------------------------------- #
def op_cleanup_mesh(params):
    """Merge close verts, drop loose/degenerate/duplicate faces, recalc normals."""
    merge_distance = float(params.get("merge_distance", 0.0001))
    merged_total = 0
    loose_verts_deleted = 0
    loose_edges_deleted = 0
    faces_deleted = 0
    degenerate_count = 0
    duplicate_count = 0

    for obj in _mesh_objects():
        bm = _mesh_bmesh(obj)
        if not bm.verts:
            bm.free()
            continue
        verts_before = len(bm.verts)
        faces_before = len(bm.faces)
        bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=merge_distance)
        bm.verts.index_update()
        merged_total += max(0, verts_before - len(bm.verts))
        collapsed_faces = max(0, faces_before - len(bm.faces))
        if collapsed_faces:
            # faces collapsed by the merge are duplicates of surviving faces
            faces_deleted += collapsed_faces
            duplicate_count += collapsed_faces

        # degenerate faces
        degenerate = []
        for face in bm.faces:
            if face.calc_area() < 1e-12:
                degenerate.append(face)
                continue
            unique = {v.index for v in face.verts}
            if len(unique) < len(face.verts):
                degenerate.append(face)
        if degenerate:
            faces_deleted += len(degenerate)
            degenerate_count += len(degenerate)
            bmesh.ops.delete(bm, geom=degenerate, context="FACES_ONLY")

        # duplicate faces (same unordered vertex set)
        bm.faces.index_update()
        seen = {}
        duplicates = []
        for face in bm.faces:
            key = tuple(sorted(v.index for v in face.verts))
            if key in seen:
                duplicates.append(face)
            else:
                seen[key] = face.index
        if duplicates:
            faces_deleted += len(duplicates)
            duplicate_count += len(duplicates)
            bmesh.ops.delete(bm, geom=duplicates, context="FACES_ONLY")

        # loose verts and edges
        loose_verts = [v for v in bm.verts if not v.link_edges and not v.link_faces]
        if loose_verts:
            loose_verts_deleted += len(loose_verts)
            bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")
        loose_edges = [e for e in bm.edges if not e.link_faces]
        if loose_edges:
            loose_edges_deleted += len(loose_edges)
            bmesh.ops.delete(bm, geom=loose_edges, context="EDGES")

        if bm.faces:
            bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
        _write_bmesh(bm, obj)

    return {
        "merge_distance": merge_distance,
        "merged_vertices": merged_total,
        "loose_vertices_deleted": loose_verts_deleted,
        "loose_edges_deleted": loose_edges_deleted,
        "faces_deleted": faces_deleted,
        "degenerate_faces_deleted": degenerate_count,
        "duplicate_faces_deleted": duplicate_count,
    }


def op_decimate(params):
    """Collapse-decimate every mesh toward target_triangles or ratio."""
    target_triangles = params.get("target_triangles")
    ratio = params.get("ratio")

    before = scene_metrics()
    triangles_before = before.get("triangles", 0)
    if triangles_before <= 0:
        return {
            "target_triangles": target_triangles,
            "ratio_requested": ratio,
            "triangles_before": 0,
            "triangles_after": 0,
            "ratio_achieved": 0.0,
            "warnings": ["Tidak ada triangle untuk dikurangi."],
        }
    if target_triangles is not None:
        effective_ratio = float(target_triangles) / float(triangles_before)
    else:
        effective_ratio = float(ratio)
    effective_ratio = max(0.0001, min(1.0, effective_ratio))

    warnings = []
    for obj in _mesh_objects():
        if obj.data.shape_keys is not None:
            warnings.append(
                "Object '%s' punya shape key; decimate dilewati." % obj.name
            )
            continue
        if len(obj.data.polygons) == 0:
            continue
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        mod = obj.modifiers.new(name="BCDecimate", type="DECIMATE")
        mod.decimate_type = "COLLAPSE"
        mod.ratio = effective_ratio
        try:
            mod.use_collapse_triangulate = False
        except Exception:  # noqa: BLE001 - property is optional
            pass
        try:
            with bpy.context.temp_override(
                object=obj,
                active_object=obj,
                selected_objects=[obj],
                selected_editable_objects=[obj],
            ):
                bpy.ops.object.modifier_apply(modifier=mod.name)
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                "Gagal apply decimate pada '%s': %s" % (obj.name, exc)
            )
            try:
                obj.modifiers.remove(mod)
            except Exception:  # noqa: BLE001
                pass

    after_triangles = scene_metrics().get("triangles", 0)
    achieved = (
        float(after_triangles) / float(triangles_before)
        if triangles_before
        else 0.0
    )
    return {
        "target_triangles": target_triangles,
        "ratio_requested": ratio,
        "effective_ratio": round(effective_ratio, 6),
        "triangles_before": triangles_before,
        "triangles_after": after_triangles,
        "ratio_achieved": round(achieved, 6),
        "warnings": warnings,
    }


def op_triangulate(params):  # noqa: ARG001 - signature shared by all ops
    """Convert every face (quads/ngons) to triangles, keeping UV + material."""
    for obj in _mesh_objects():
        bm = _mesh_bmesh(obj)
        if bm.faces:
            bmesh.ops.triangulate(
                bm,
                faces=list(bm.faces),
                quad_method="BEAUTY",
                ngon_method="BEAUTY",
            )
        _write_bmesh(bm, obj)
    return {}


def op_smooth_shade(params):
    """Smooth, flat, or auto smooth (sharp edges above angle_deg)."""
    mode = params.get("mode", "auto")
    angle_deg = float(params.get("angle_deg", 30))
    angle_rad = math.radians(angle_deg)
    sharp_edges = 0
    for obj in _mesh_objects():
        bm = _mesh_bmesh(obj)
        smooth_flag = mode in ("smooth", "auto")
        for face in bm.faces:
            face.smooth = smooth_flag
        if mode == "auto":
            for edge in bm.edges:
                if len(edge.link_faces) == 2:
                    try:
                        angle = edge.calc_face_angle()
                    except ValueError:
                        angle = 0.0
                    if angle > angle_rad:
                        edge.smooth = False
                        sharp_edges += 1
                    else:
                        edge.smooth = True
                else:
                    edge.smooth = True
        else:
            for edge in bm.edges:
                edge.smooth = True
        _write_bmesh(bm, obj)
    return {
        "mode": mode,
        "angle_deg": angle_deg,
        "sharp_edges": sharp_edges,
    }


def op_separate_merge(params):
    """Separate loose parts / by material, or merge all meshes into one."""
    mode = params.get("mode", "separate_loose")
    warnings = []
    before = scene_metrics()
    objects_before = before.get("objects", 0)

    if mode in ("separate_loose", "separate_material"):
        sep_type = "LOOSE" if mode == "separate_loose" else "MATERIAL"
        for obj in list(_mesh_objects()):
            if len(obj.data.polygons) == 0:
                continue
            bpy.ops.object.select_all(action="DESELECT")
            bpy.context.view_layer.objects.active = obj
            obj.select_set(True)
            try:
                bpy.ops.object.mode_set(mode="EDIT")
                bpy.ops.mesh.select_all(action="SELECT")
                bpy.ops.mesh.separate(type=sep_type)
                bpy.ops.object.mode_set(mode="OBJECT")
            except Exception as exc:  # noqa: BLE001
                warnings.append(
                    "Gagal memisahkan '%s': %s" % (obj.name, exc)
                )
                try:
                    bpy.ops.object.mode_set(mode="OBJECT")
                except Exception:  # noqa: BLE001
                    pass
    else:  # merge_all
        meshes = list(_mesh_objects())
        if len(meshes) > 1:
            # prefer an armature-bound mesh as active so the skin stays bound
            active = meshes[0]
            for obj in meshes:
                if any(
                    mod.type == "ARMATURE" and mod.object is not None
                    for mod in obj.modifiers
                ):
                    active = obj
                    break
            bpy.ops.object.select_all(action="DESELECT")
            bpy.context.view_layer.objects.active = active
            for obj in meshes:
                obj.select_set(True)
            try:
                bpy.ops.object.join()
            except Exception as exc:  # noqa: BLE001
                warnings.append("Gagal merge_all: %s" % exc)

    after_objects = scene_metrics().get("objects", 0)
    return {
        "mode": mode,
        "objects_before": objects_before,
        "objects_after": after_objects,
        "warnings": warnings,
    }


def _object_bbox_diagonal():
    """Diagonal of the combined bounding box of every mesh object."""
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    found = False
    for obj in _mesh_objects():
        for corner in obj.bound_box:
            world = obj.matrix_world @ mathutils.Vector(corner)
            found = True
            for axis in range(3):
                lo[axis] = min(lo[axis], world[axis])
                hi[axis] = max(hi[axis], world[axis])
    if not found:
        return 0.0
    return mathutils.Vector(
        [hi[a] - lo[a] for a in range(3)]
    ).length


def _non_manifold_edges():
    """Count edges whose face count is not exactly two (holes / non-manifold)."""
    bad = 0
    for obj in _mesh_objects():
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        for edge in bm.edges:
            if len(edge.link_faces) != 2:
                bad += 1
        bm.free()
    return bad


def op_remesh(params):
    """Voxel-remesh every mesh into a closed, evenly structured mesh."""
    warnings = []
    voxel = params.get("voxel_size_m")
    auto = voxel is None
    if auto:
        diagonal = _object_bbox_diagonal()
        if diagonal <= 0:
            raise ValueError(
                "Ukuran model tidak terdeteksi; isi voxel_size_m secara manual."
            )
        voxel = diagonal / 64.0
    voxel = float(voxel)

    for obj in _mesh_objects():
        if len(obj.data.polygons) == 0:
            continue
        if obj.data.shape_keys is not None:
            warnings.append(
                "Object '%s' punya shape key; remesh dilewati." % obj.name
            )
            continue
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        try:
            obj.data.remesh_voxel_size = voxel
            try:
                obj.data.remesh_voxel_adaptivity = 0.0
            except Exception:  # noqa: BLE001 - property is optional
                pass
            with bpy.context.temp_override(
                object=obj,
                active_object=obj,
                selected_objects=[obj],
                selected_editable_objects=[obj],
            ):
                bpy.ops.object.voxel_remesh()
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                "Gagal voxel remesh pada '%s': %s" % (obj.name, exc)
            )
            continue
        # Voxel remesh drops UV, per-face material and vertex weights.
        if len(obj.material_slots) > 1:
            while len(obj.material_slots) > 1:
                obj.data.materials.pop(index=len(obj.material_slots) - 1)
        if len(obj.data.uv_layers) > 0:
            while len(obj.data.uv_layers) > 0:
                obj.data.uv_layers.remove(obj.data.uv_layers[0])
        if len(obj.vertex_groups) > 0:
            obj.vertex_groups.clear()

    non_manifold = _non_manifold_edges()
    if non_manifold:
        warnings.append(
            "Mesh hasil remesh masih punya %s edge non-manifold (tidak "
            "sepenuhnya tertutup)." % non_manifold
        )
    return {
        "voxel_size_m": round(voxel, 6),
        "voxel_size_auto": bool(auto),
        "closed": non_manifold == 0,
        "non_manifold_edges": non_manifold,
        "warnings": warnings,
    }


def op_uv_unwrap(params):
    """Replace (or create) a UV layer and unwrap it with smart/cube project."""
    method = params.get("method", "smart")
    margin = float(params.get("margin", 0.003))
    warnings = []
    unwrapped = []
    had_uv_before = False
    uv_layer_name = ""

    for obj in _mesh_objects():
        if len(obj.data.polygons) == 0:
            continue
        if len(obj.data.uv_layers) > 0:
            had_uv_before = True
            while len(obj.data.uv_layers) > 0:
                obj.data.uv_layers.remove(obj.data.uv_layers[0])
        layer = obj.data.uv_layers.new(name="UVMap")
        uv_layer_name = layer.name
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        try:
            bpy.ops.object.mode_set(mode="EDIT")
            bpy.ops.mesh.select_all(action="SELECT")
            if method == "cube":
                try:
                    bpy.ops.uv.cube_project(cube_size=1.0, correct_aspect=True)
                except TypeError:
                    bpy.ops.uv.cube_project()
                try:
                    bpy.ops.uv.pack_islands(margin=margin)
                except Exception:  # noqa: BLE001 - packing is best effort
                    warnings.append(
                        "pack_islands margin tidak diterapkan pada '%s'; "
                        "margin hanya berlaku untuk method smart."
                        % obj.name
                    )
            else:
                try:
                    bpy.ops.uv.smart_project(
                        angle_limit=math.radians(66.0), island_margin=margin
                    )
                except TypeError:
                    bpy.ops.uv.smart_project(island_margin=margin)
            bpy.ops.object.mode_set(mode="OBJECT")
            unwrapped.append(obj.name)
        except Exception as exc:  # noqa: BLE001
            warnings.append("Gagal unwrap '%s': %s" % (obj.name, exc))
            try:
                bpy.ops.object.mode_set(mode="OBJECT")
            except Exception:  # noqa: BLE001
                pass

    return {
        "method": method,
        "margin": margin,
        "unwrapped_meshes": unwrapped,
        "uv_layer_name": uv_layer_name,
        "uv_existed_before": had_uv_before,
        "warnings": warnings,
    }


def op_lod_create(in_path, in_ext, out_dir, fmt, ratios, overwrite):
    """Export one file per ratio: <name>_LOD0, _LOD1, ... One LOD failing
    does not stop the others."""
    base_name = os.path.splitext(os.path.basename(in_path))[0]
    exporter = EXPORTERS[fmt]
    os.makedirs(out_dir, exist_ok=True)
    lod_reports = []
    for index, ratio in enumerate(ratios):
        lod_name = "%s_LOD%d" % (base_name, index)
        out_path = os.path.join(out_dir, lod_name + "." + fmt)
        entry = {
            "lod": "LOD%d" % index,
            "ratio_requested": ratio,
            "file": out_path,
            "status": "ok",
        }
        try:
            load_file(in_path, in_ext)
            base = scene_metrics()
            triangles_before = base.get("triangles", 0)
            if ratio < 1.0 and triangles_before > 0:
                for obj in _mesh_objects():
                    if len(obj.data.polygons) == 0:
                        continue
                    if obj.data.shape_keys is not None:
                        continue
                    bpy.ops.object.select_all(action="DESELECT")
                    bpy.context.view_layer.objects.active = obj
                    obj.select_set(True)
                    mod = obj.modifiers.new(name="BCLodDecimate", type="DECIMATE")
                    mod.decimate_type = "COLLAPSE"
                    mod.ratio = float(ratio)
                    try:
                        with bpy.context.temp_override(
                            object=obj,
                            active_object=obj,
                            selected_objects=[obj],
                            selected_editable_objects=[obj],
                        ):
                            bpy.ops.object.modifier_apply(modifier=mod.name)
                    except Exception as exc:  # noqa: BLE001
                        entry.setdefault("warnings", []).append(
                            "Gagal decimate '%s': %s" % (obj.name, exc)
                        )
                        try:
                            obj.modifiers.remove(mod)
                        except Exception:  # noqa: BLE001
                            pass
            bpy.context.view_layer.update()
            after = scene_metrics()
            triangles_after = after.get("triangles", 0)
            _select_all_if_needed(False)
            exporter(out_path, False, False)
            if not os.path.isfile(out_path):
                raise RuntimeError(
                    "File LOD tidak terbentuk: %s" % out_path
                )
            entry.update(
                {
                    "file_name": os.path.basename(out_path),
                    "output_bytes": os.path.getsize(out_path),
                    "triangles_before": triangles_before,
                    "triangles_after": triangles_after,
                    "ratio_achieved": (
                        round(float(triangles_after) / triangles_before, 6)
                        if triangles_before
                        else 0.0
                    ),
                    "before": base,
                    "after": after,
                }
            )
        except Exception as exc:  # noqa: BLE001 - one LOD failing is reported
            entry["status"] = "error"
            entry["reason"] = "%s: %s" % (type(exc).__name__, exc)
        lod_reports.append(entry)

    # Restore the source scene for the caller's before/after report.
    load_file(in_path, in_ext)
    return {
        "lod_count": len(ratios),
        "lod_succeeded": sum(1 for r in lod_reports if r["status"] == "ok"),
        "lod_failed": sum(1 for r in lod_reports if r["status"] != "ok"),
        "lods": lod_reports,
        "warnings": [],
    }


OPERATIONS = {
    "cleanup_mesh": op_cleanup_mesh,
    "decimate": op_decimate,
    "triangulate": op_triangulate,
    "smooth_shade": op_smooth_shade,
    "separate_merge": op_separate_merge,
    "remesh": op_remesh,
    "uv_unwrap": op_uv_unwrap,
}

# Ops with their own multi-file flow (handled directly in main()).
MULTI_FILE_OPS = ("lod_create",)


def _parse_optional_float(raw):
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    return float(text)


def main():
    args = _take_argv()
    if len(args) < 4:
        raise ValueError(
            "Argumen script mesh tidak lengkap: <op> <in> <out> <fmt> "
            "[arg1] [arg2] [arg3]"
        )
    op = args[0].strip().lower()
    in_path = os.path.abspath(args[1])
    out_path = os.path.abspath(args[2])
    fmt = args[3].strip().lower()
    raw1 = args[4] if len(args) > 4 else ""
    raw2 = args[5] if len(args) > 5 else ""
    raw3 = args[6] if len(args) > 6 else ""

    if op not in OPERATIONS and op not in MULTI_FILE_OPS:
        raise ValueError(
            "Operasi '%s' tidak didukung. Didukung: %s"
            % (
                op,
                ", ".join(sorted(list(OPERATIONS) + list(MULTI_FILE_OPS))),
            )
        )
    if fmt not in EXPORTERS:
        raise ValueError(
            "Format tujuan '%s' tidak didukung. Didukung: %s"
            % (fmt, ", ".join(sorted(EXPORTERS)))
        )
    in_ext = os.path.splitext(in_path)[1].lower()
    if in_ext not in SUPPORTED_FORMATS:
        raise ValueError(
            "Format '%s' tidak didukung. Didukung: %s"
            % (in_ext or "(tanpa ekstensi)", ", ".join(SUPPORTED_FORMATS))
        )

    params = {"raw1": raw1, "raw2": raw2, "raw3": raw3}
    ratios = []
    lod_overwrite = False
    if op == "remesh":
        voxel = _parse_optional_float(raw1)
        if voxel is not None and voxel <= 0:
            raise ValueError("voxel_size_m harus lebih besar dari 0.")
        params["voxel_size_m"] = voxel
    elif op == "uv_unwrap":
        method = (raw1 or "smart").strip().lower()
        if method not in UV_METHODS:
            raise ValueError(
                "method uv_unwrap '%s' tidak didukung. Didukung: %s"
                % (raw1, ", ".join(UV_METHODS))
            )
        margin = _parse_optional_float(raw2)
        if margin is None:
            margin = 0.003
        if margin < 0:
            raise ValueError("margin harus nol atau lebih.")
        params["method"] = method
        params["margin"] = margin
    elif op == "lod_create":
        for chunk in str(raw1 or "").replace(";", ",").split(","):
            text = chunk.strip()
            if not text:
                continue
            try:
                value = float(text)
            except ValueError:
                raise ValueError("ratio LOD '%s' bukan angka." % text)
            if not (0 < value <= 1):
                raise ValueError(
                    "ratio LOD harus lebih dari 0 dan tidak lebih dari 1."
                )
            ratios.append(value)
        if not ratios:
            raise ValueError("ratios tidak boleh kosong.")
        lod_overwrite = str(raw2 or "").strip().lower() in ("1", "true", "yes")
    elif op == "cleanup_mesh":
        md = _parse_optional_float(raw1)
        params["merge_distance"] = 0.0001 if md is None else md
        if params["merge_distance"] <= 0:
            raise ValueError("merge_distance harus lebih besar dari 0.")
    elif op == "decimate":
        target = _parse_optional_float(raw1)
        ratio = _parse_optional_float(raw2)
        if (target is None) == (ratio is None):
            raise ValueError(
                "decimate butuh TEPAT SATU dari target_triangles atau ratio."
            )
        if target is not None and target <= 0:
            raise ValueError("target_triangles harus lebih besar dari 0.")
        if ratio is not None and not (0 < ratio <= 1):
            raise ValueError("ratio harus lebih dari 0 dan tidak lebih dari 1.")
        params["target_triangles"] = target
        params["ratio"] = ratio
    elif op == "smooth_shade":
        mode = (raw1 or "auto").strip().lower()
        if mode not in SMOOTH_MODES:
            raise ValueError(
                "mode smooth_shade '%s' tidak didukung. Didukung: %s"
                % (raw1, ", ".join(SMOOTH_MODES))
            )
        angle = _parse_optional_float(raw2)
        if angle is None:
            angle = 30.0
        params["mode"] = mode
        params["angle_deg"] = angle
    elif op == "separate_merge":
        mode = (raw1 or "separate_loose").strip().lower()
        if mode not in SEPARATE_MODES:
            raise ValueError(
                "mode separate_merge '%s' tidak didukung. Didukung: %s"
                % (raw1, ", ".join(SEPARATE_MODES))
            )
        params["mode"] = mode

    if op == "lod_create":
        # arg2 is the output DIRECTORY; each LOD gets its own file.
        out_dir = out_path
        if os.path.isfile(out_dir):
            raise ValueError(
                "output_dir menunjuk ke sebuah file, bukan folder: %s" % out_dir
            )
        load_file(in_path, in_ext)
        before = scene_metrics()
        detail = op_lod_create(
            in_path, in_ext, out_dir, fmt, ratios, lod_overwrite
        )
        after = scene_metrics()
        warnings = list(detail.get("warnings") or [])
        warnings.extend(_loss_warnings(before, after, op))
        if detail.get("lod_failed"):
            warnings.append(
                "%s dari %s LOD gagal dibuat; lihat 'lods' untuk detailnya."
                % (detail["lod_failed"], detail["lod_count"])
            )
        detail = dict(detail)
        detail["warnings"] = warnings
        return {
            "operation": op,
            "input": in_path,
            "output": out_dir,
            "format_out": fmt,
            "before": before,
            "after": after,
            "detail": detail,
            "warnings": warnings,
        }

    load_file(in_path, in_ext)
    before = scene_metrics()

    detail = OPERATIONS[op](params) or {}
    bpy.context.view_layer.update()
    after = scene_metrics()

    warnings = list(detail.get("warnings") or [])
    warnings.extend(_loss_warnings(before, after, op))
    detail = dict(detail)
    detail["warnings"] = warnings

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
        "before": before,
        "after": after,
        "output_check": output_check,
        "detail": detail,
        "warnings": warnings,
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
