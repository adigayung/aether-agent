"""In-Blender script: apply ONE mesh operation, then export the result.

Run by ``BlenderCoderService.run_script`` as::

    blender --background --python <this script> -- <op> <in> <out> <fmt> \
[arg1] [arg2] [arg3]

``op`` is one of ``cleanup_mesh``, ``decimate``, ``triangulate``,
``smooth_shade``, ``separate_merge``, ``remesh``, ``uv_unwrap``,
``material_rename``, ``texture_assign``, ``object_rename``,
``texture_pack``, ``texture_resize``, ``vertex_color``,
``lod_create``.

Per-op trailing arguments:

* cleanup_mesh  -> arg1 = merge_distance (float, default 0.0001)
* decimate      -> arg1 = target_triangles (int) OR arg2 = ratio (float)
* triangulate   -> (none)
* smooth_shade  -> arg1 = mode (auto|smooth|flat), arg2 = angle_deg (float)
* separate_merge-> arg1 = mode (separate_loose|separate_material|merge_all)
* remesh        -> arg1 = voxel_size_m (float, empty = hitung otomatis)
* uv_unwrap     -> arg1 = method (smart|cube), arg2 = margin (float, 0.003)
* material_rename -> arg1 = from_name, arg2 = to_name
* texture_assign -> arg1 = target (nama object ATAU material),
                    arg2 = image_path, arg3 = map_type
                    (base_color|roughness|metallic|normal|emission)
* object_rename -> arg1 = daftar "nama_lama=nama_baru" dipisah ';',
                   arg2 = find_text, arg3 = replace_text (cari-ganti massal)
* texture_pack  -> (none, output must be .blend)
* texture_resize-> arg1 = max_size (int 64..8192)
* vertex_color  -> arg1 = mode (fill|clear), arg2 = layer_name,
                   arg3 = color_hex ternormalisasi (#RRGGBBAA)
* lod_create    -> <out> = output_dir, arg1 = ratios (koma), arg2 = overwrite
* animation_rename     -> arg1 = from_name, arg2 = to_name
* animation_shift      -> arg1 = action_name, arg2 = frame_offset (int)
* animation_scale_time -> arg1 = action_name, arg2 = factor,
                          arg3 = anchor_frame (kosong = frame_start action)
* animation_trim       -> arg1 = action_name, arg2 = frame_start,
                          arg3 = frame_end

``fmt`` is one of ``fbx`` (Unity settings), ``glb``, ``obj``, ``blend`` and
uses the SAME exporters / settings as ``export_model.py``. The input file is
only read, never written.
"""

import json
import math
import os
import shutil
import sys
import tempfile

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
VERTEX_COLOR_MODES = ("fill", "clear")
TEXTURE_RESIZE_MIN = 64
TEXTURE_RESIZE_MAX = 8192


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


def _material_images():
    """Images referenced by material node trees (order stable, deduped)."""
    images = []
    seen = set()
    for mat in bpy.data.materials:
        tree = getattr(mat, "node_tree", None)
        if tree is None:
            continue
        for node in tree.nodes:
            image = getattr(node, "image", None)
            if image is None:
                continue
            if image.name in seen:
                continue
            seen.add(image.name)
            images.append(image)
    return images


def _image_disk_path(image):
    """Absolute path an image would be loaded from, or '' when not a file."""
    raw = (image.filepath or "").strip()
    if not raw:
        return ""
    try:
        return os.path.normpath(bpy.path.abspath(raw))
    except Exception:  # noqa: BLE001 - weird library paths are reported later
        return ""


def _image_size(image):
    try:
        width, height = int(image.size[0]), int(image.size[1])
    except Exception:  # noqa: BLE001
        return (0, 0)
    return (width, height)


def op_material_rename(params):
    """Rename exactly-matching materials; fail before touching anything."""
    from_name = str(params.get("from_name") or "")
    to_name = str(params.get("to_name") or "")
    if not from_name.strip():
        raise ValueError("from_name tidak boleh kosong.")
    if not to_name.strip():
        raise ValueError("to_name tidak boleh kosong.")
    if from_name == to_name:
        raise ValueError(
            "from_name dan to_name sama ('%s'); tidak ada yang bisa diganti."
            % from_name
        )

    matches = [m for m in bpy.data.materials if m.name == from_name]
    if not matches:
        available = sorted(m.name for m in bpy.data.materials)
        raise ValueError(
            "Material bernama '%s' tidak ditemukan. Material yang ada: %s"
            % (from_name, ", ".join(available) or "(tidak ada)")
        )
    clash = [m for m in bpy.data.materials if m.name == to_name]
    if clash:
        raise ValueError(
            "Nama material '%s' sudah dipakai material lain; tidak ada yang "
            "diubah." % to_name
        )

    renamed = 0
    for mat in matches:
        mat.name = to_name
        renamed += 1

    return {
        "renamed_count": renamed,
        "from_name": from_name,
        "to_name": to_name,
        "material_names": sorted(m.name for m in bpy.data.materials),
    }


TEXTURE_ASSIGN_MAPS = (
    "base_color",
    "roughness",
    "metallic",
    "normal",
    "emission",
)
PRINCIPLED_INPUTS = {
    "base_color": ("Base Color",),
    "roughness": ("Roughness",),
    "metallic": ("Metallic",),
    "emission": ("Emission Color", "Emission"),
    "normal": ("Normal",),
}


def _find_or_create_principled(mat):
    """Return the Principled BSDF node of ``mat``, creating it if missing."""
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    bsdf = next((n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is not None:
        return bsdf, False
    output = next((n for n in nodes if n.type == "OUTPUT_MATERIAL"), None)
    if output is None:
        output = nodes.new("ShaderNodeOutputMaterial")
        output.location = (300.0, 0.0)
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (0.0, 0.0)
    links.new(bsdf.outputs["BSDF"], output.inputs["Surface"])
    return bsdf, True


def _resolve_assign_material(target):
    """Material by exact name, else first material of object by exact name."""
    mat = next((m for m in bpy.data.materials if m.name == target), None)
    if mat is not None:
        return mat, None, ("material", target)
    obj = next((o for o in bpy.data.objects if o.name == target), None)
    if obj is None:
        available_mats = sorted(m.name for m in bpy.data.materials)
        available_objs = sorted(o.name for o in bpy.data.objects)
        raise ValueError(
            "Object/material bernama '%s' tidak ditemukan. Material yang ada: "
            "%s. Object yang ada: %s"
            % (
                target,
                ", ".join(available_mats) or "(tidak ada)",
                ", ".join(available_objs) or "(tidak ada)",
            )
        )
    if obj.material_slots:
        for slot in obj.material_slots:
            if slot.material is not None:
                return slot.material, obj, ("object", target)
    new_mat = bpy.data.materials.new("MAT_" + obj.name)
    new_mat.use_nodes = True
    if obj.type == "MESH":
        obj.data.materials.append(new_mat)
    else:
        obj.active_material = new_mat
    return new_mat, obj, ("object", target)


def op_texture_assign(params):
    """Assign an image file to a material node tree for one map type."""
    target = str(params.get("target") or "").strip()
    image_path = str(params.get("image_path") or "").strip()
    map_type = str(params.get("map_type") or "base_color").strip().lower()
    if not target:
        raise ValueError("target (nama object atau material) tidak boleh kosong.")
    if not image_path:
        raise ValueError("image_path wajib diisi.")
    if map_type not in TEXTURE_ASSIGN_MAPS:
        raise ValueError(
            "map_type '%s' tidak didukung. Pilihan: %s"
            % (map_type, ", ".join(TEXTURE_ASSIGN_MAPS))
        )
    if not os.path.isfile(image_path):
        raise ValueError("File gambar tidak ditemukan: %s" % image_path)

    mat, obj, matched_by = _resolve_assign_material(target)
    mat.use_nodes = True
    bsdf, bsdf_created = _find_or_create_principled(mat)
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links

    image = bpy.data.images.load(image_path, check_existing=True)
    if map_type in ("normal", "roughness", "metallic"):
        try:
            image.colorspace_settings.name = "Non-Color"
        except Exception:  # noqa: BLE001 - color space is best effort
            pass

    tex = nodes.new("ShaderNodeTexImage")
    tex.image = image
    tex.label = "%s (%s)" % (image.name, map_type)
    tex.location = (-400.0, 0.0)
    added_nodes = [tex.name]

    input_names = PRINCIPLED_INPUTS[map_type]
    if map_type == "normal":
        nmap = nodes.new("ShaderNodeNormalMap")
        nmap.location = (-180.0, -200.0)
        added_nodes.append(nmap.name)
        links.new(tex.outputs["Color"], nmap.inputs["Color"])
        source_socket = nmap.outputs["Normal"]
    else:
        source_socket = tex.outputs["Color"]

    dest = None
    for name in input_names:
        if name in bsdf.inputs:
            dest = bsdf.inputs[name]
            break
    if dest is None:
        raise ValueError(
            "Principled BSDF tidak punya input untuk map '%s' (dicari: %s)."
            % (map_type, ", ".join(input_names))
        )
    links.new(source_socket, dest)

    return {
        "material_name": mat.name,
        "matched_by": matched_by[0],
        "target": target,
        "object_name": obj.name if obj is not None else "",
        "map_type": map_type,
        "image_name": image.name,
        "image_path": image_path,
        "linked_input": dest.name,
        "node_names": sorted(n.name for n in nodes),
        "added_nodes": added_nodes,
        "image_texture_node": tex.name,
        "principled_created": bsdf_created,
        "principled_node": bsdf.name,
    }


def _unique_object_name(base, taken):
    """Pick 'base' or 'base_1', 'base_2', ... that is not in ``taken``."""
    if base not in taken:
        return base
    index = 1
    while "%s_%d" % (base, index) in taken:
        index += 1
    return "%s_%d" % (base, index)


def op_object_rename(params):
    """Rename objects by exact pairs and/or a bulk find/replace pattern."""
    pairs = list(params.get("pairs") or [])
    find_text = str(params.get("find_text") or "")
    replace_text = str(params.get("replace_text") or "")
    if not pairs and not find_text:
        raise ValueError(
            "Isi minimal satu rename '<nama_lama>=<nama_baru>' atau pola "
            "find_text untuk cari-ganti nama object."
        )

    objects = list(bpy.data.objects)
    reserved = set(o.name for o in objects)
    renamed = []
    not_found = []

    def _apply(obj, requested):
        taken = reserved - {obj.name}
        final = _unique_object_name(requested, taken)
        old = obj.name
        reserved.discard(old)
        obj.name = final
        reserved.add(final)
        renamed.append(
            {
                "from": old,
                "requested": requested,
                "final": final,
                "suffixed": final != requested,
            }
        )

    for old_name, new_name in pairs:
        old_name = str(old_name or "").strip()
        new_name = str(new_name or "").strip()
        if not old_name or not new_name:
            raise ValueError(
                "Rename harus berbentuk 'nama_lama=nama_baru' dengan kedua "
                "nama terisi (didapat: '%s=%s')." % (old_name, new_name)
            )
        targets = [o for o in bpy.data.objects if o.name == old_name]
        if not targets:
            not_found.append(old_name)
            continue
        for obj in targets:
            if obj.name == new_name:
                continue
            _apply(obj, new_name)

    if find_text:
        for obj in list(bpy.data.objects):
            if find_text not in obj.name:
                continue
            requested = obj.name.replace(find_text, replace_text)
            if not requested or requested == obj.name:
                continue
            _apply(obj, requested)

    return {
        "renamed_count": len(renamed),
        "renamed": renamed,
        "not_found": not_found,
        "object_names": sorted(o.name for o in bpy.data.objects),
        "find_text": find_text,
        "replace_text": replace_text,
    }


def op_texture_pack(params):
    """Pack every external image used by a material into the .blend."""
    packed = []
    already = []
    missing = []
    names = []
    warnings = []

    for image in _material_images():
        names.append(image.name)
        if image.packed_file is not None:
            already.append(image.name)
            continue
        disk = _image_disk_path(image)
        if not disk:
            if image.source == "GENERATED":
                missing.append(image.name)
                warnings.append(
                    "Image '%s' tidak punya file di disk dan tidak packed; "
                    "dilaporkan sebagai texture hilang." % image.name
                )
            else:
                missing.append(image.name)
                warnings.append(
                    "Image '%s' tidak punya path file; dilaporkan sebagai "
                    "texture hilang." % image.name
                )
            continue
        if not os.path.isfile(disk):
            missing.append(image.name)
            warnings.append(
                "Texture hilang untuk image '%s': file tidak ada di %s."
                % (image.name, disk)
            )
            continue
        try:
            image.pack()
        except Exception as exc:  # noqa: BLE001 - report, never fake success
            missing.append(image.name)
            warnings.append(
                "Gagal pack image '%s': %s" % (image.name, exc)
            )
            continue
        if image.packed_file is None:
            missing.append(image.name)
            warnings.append(
                "Image '%s' masih belum packed setelah pack() dipanggil."
                % image.name
            )
            continue
        packed.append(image.name)

    return {
        "packed_count": len(packed),
        "already_packed_count": len(already),
        "missing_textures": missing,
        "packed_textures": packed,
        "already_packed_textures": already,
        "texture_names": names,
        "warnings": warnings,
    }


def _pack_resized_image(image, rgba_bytes_path):
    """Embed resized pixels into the image without touching the source file."""
    with open(rgba_bytes_path, "rb") as handle:
        data = handle.read()
    image.pack(data=data, data_len=len(data))


def op_texture_resize(params):
    """Downscale textures whose longest side exceeds max_size, embedded."""
    max_size = params.get("max_size")
    if not isinstance(max_size, int) or max_size < TEXTURE_RESIZE_MIN or max_size > TEXTURE_RESIZE_MAX:
        raise ValueError(
            "max_size harus bilangan bulat %s sampai %s."
            % (TEXTURE_RESIZE_MIN, TEXTURE_RESIZE_MAX)
        )

    resized = []
    skipped = []
    missing = []
    warnings = []

    for image in _material_images():
        width, height = _image_size(image)
        if width <= 0 or height <= 0:
            skipped.append(
                {
                    "name": image.name,
                    "width": width,
                    "height": height,
                    "reason": "ukuran texture tidak diketahui (gagal dibaca).",
                }
            )
            continue
        longest = max(width, height)
        if longest <= max_size:
            skipped.append(
                {
                    "name": image.name,
                    "width": width,
                    "height": height,
                    "reason": "sisi terpanjang %s <= max_size %s."
                    % (longest, max_size),
                }
            )
            continue

        was_packed = image.packed_file is not None
        orig_filepath = image.filepath
        if not was_packed:
            disk = _image_disk_path(image)
            if not disk or not os.path.isfile(disk):
                missing.append(image.name)
                skipped.append(
                    {
                        "name": image.name,
                        "width": width,
                        "height": height,
                        "reason": "file texture hilang di disk: %s"
                        % (disk or "(tanpa path)"),
                    }
                )
                warnings.append(
                    "Texture '%s' dilewati karena file aslinya hilang (%s)."
                    % (image.name, disk or "tanpa path")
                )
                continue

        scale = float(max_size) / float(longest)
        new_w = max(1, int(round(width * scale)))
        new_h = max(1, int(round(height * scale)))

        tmp_dir = tempfile.mkdtemp(prefix="bc_tex_")
        try:
            try:
                image.scale(new_w, new_h)
            except Exception as exc:  # noqa: BLE001
                skipped.append(
                    {
                        "name": image.name,
                        "width": width,
                        "height": height,
                        "reason": "gagal scale di memori: %s" % exc,
                    }
                )
                warnings.append(
                    "Gagal scale image '%s': %s" % (image.name, exc)
                )
                continue

            ext = ".png"
            fmt = (image.file_format or "PNG").upper()
            if fmt in ("JPEG", "JPG"):
                ext = ".jpg"
            elif fmt == "TARGA":
                ext = ".tga"
            elif fmt == "TIFF":
                ext = ".tif"
            elif fmt == "BMP":
                ext = ".bmp"
            elif fmt == "WEBP":
                ext = ".webp"
            tmp_file = os.path.join(tmp_dir, "resized" + ext)
            try:
                image.save(filepath=tmp_file, quality=100)
            except TypeError:
                image.filepath_raw = tmp_file
                image.save()
            except Exception as exc:  # noqa: BLE001
                image.filepath = orig_filepath
                skipped.append(
                    {
                        "name": image.name,
                        "width": width,
                        "height": height,
                        "reason": "gagal menulis texture sementara: %s" % exc,
                    }
                )
                warnings.append(
                    "Gagal menyimpan texture sementara untuk '%s': %s"
                    % (image.name, exc)
                )
                continue

            if not os.path.isfile(tmp_file):
                image.filepath = orig_filepath
                skipped.append(
                    {
                        "name": image.name,
                        "width": width,
                        "height": height,
                        "reason": "file texture sementara tidak terbentuk.",
                    }
                )
                warnings.append(
                    "File texture sementara untuk '%s' tidak terbentuk."
                    % image.name
                )
                continue

            # Make sure the disk reference is untouched BEFORE packing:
            # assigning filepath after pack() would reload the original file
            # and discard the resized pixels.
            if image.filepath != orig_filepath:
                image.filepath = orig_filepath

            try:
                _pack_resized_image(image, tmp_file)
            except Exception as exc:  # noqa: BLE001
                skipped.append(
                    {
                        "name": image.name,
                        "width": width,
                        "height": height,
                        "reason": "gagal pack hasil resize: %s" % exc,
                    }
                )
                warnings.append(
                    "Gagal pack hasil resize '%s': %s" % (image.name, exc)
                )
                continue

            # Path already points at the original file; packed pixels win.
            resized.append(
                {
                    "name": image.name,
                    "old_width": width,
                    "old_height": height,
                    "new_width": new_w,
                    "new_height": new_h,
                    "was_packed": was_packed,
                }
            )
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    return {
        "max_size": max_size,
        "resized_count": len(resized),
        "skipped_count": len(skipped),
        "resized": resized,
        "skipped": skipped,
        "missing_textures": missing,
        "textures": resized + [
            {
                "name": item["name"],
                "old_width": item["width"],
                "old_height": item["height"],
                "new_width": item["width"],
                "new_height": item["height"],
                "status": "skipped",
            }
            for item in skipped
        ],
        "warnings": warnings,
    }


def _hex_to_rgba(color_hex):
    text = str(color_hex or "").strip().lstrip("#")
    if len(text) == 6:
        text += "FF"
    if len(text) != 8:
        raise ValueError(
            "color_hex harus '#RRGGBB' atau '#RRGGBBAA' (contoh '#FF8800')."
        )
    try:
        values = [int(text[i : i + 2], 16) for i in range(0, 8, 2)]
    except ValueError:
        raise ValueError(
            "color_hex '%s' bukan hex yang valid (contoh '#FF8800')." % color_hex
        )
    return tuple(v / 255.0 for v in values)


def op_vertex_color(params):
    """Fill or clear a color attribute on every mesh (geometry untouched)."""
    mode = str(params.get("mode") or "").strip().lower()
    if mode not in VERTEX_COLOR_MODES:
        raise ValueError(
            "mode vertex_color '%s' tidak didukung. Pilihan: fill, clear."
            % params.get("mode")
        )
    layer_name = str(params.get("layer_name") or "Color").strip() or "Color"

    rgba = None
    hex_normalized = ""
    if mode == "fill":
        raw_hex = str(params.get("color_hex") or "").strip()
        if not raw_hex:
            raise ValueError(
                "color_hex wajib diisi saat mode fill (contoh '#FF8800')."
            )
        rgba = _hex_to_rgba(raw_hex)
        digits = raw_hex.lstrip("#").upper()
        if len(digits) == 6:
            digits += "FF"
        hex_normalized = "#" + digits

    meshes = _mesh_objects()
    changed = 0
    changed_meshes = []
    warnings = []

    for obj in meshes:
        mesh = obj.data
        if mode == "fill":
            if len(mesh.loops) == 0:
                warnings.append(
                    "Mesh '%s' tidak punya loop; color attribute tidak dibuat."
                    % obj.name
                )
                continue
            existing = mesh.color_attributes.get(layer_name)
            if existing is not None:
                mesh.color_attributes.remove(existing)
            attr = mesh.color_attributes.new(
                name=layer_name, type="BYTE_COLOR", domain="CORNER"
            )
            count = len(mesh.loops)
            try:
                attr.data.foreach_set("color", list(rgba) * count)
            except Exception:  # noqa: BLE001 - fallback to per-item assign
                for index in range(count):
                    attr.data[index].color = rgba
            try:
                mesh.color_attributes.active_color = attr
                mesh.color_attributes.render_color_index = (
                    list(mesh.color_attributes).index(attr)
                )
            except Exception:  # noqa: BLE001 - active hint is best effort
                pass
            mesh.update()
            changed += 1
            changed_meshes.append(obj.name)
        else:
            existing = mesh.color_attributes.get(layer_name)
            if existing is None:
                continue
            mesh.color_attributes.remove(existing)
            mesh.update()
            changed += 1
            changed_meshes.append(obj.name)

    detail = {
        "mode": mode,
        "layer_name": layer_name,
        "mesh_count": len(meshes),
        "changed_mesh_count": changed,
        "changed_meshes": changed_meshes,
        "warnings": warnings,
    }
    if mode == "fill":
        detail["color_hex"] = hex_normalized
    return detail


# --------------------------------------------------------------------------- #
# Armature / vertex weight group (Task 7)
# --------------------------------------------------------------------------- #
def _armature_objects():
    return [obj for obj in bpy.context.scene.objects if obj.type == "ARMATURE"]


def _deform_bone_names(armatures=None):
    names = set()
    for arm_obj in armatures if armatures is not None else _armature_objects():
        for bone in arm_obj.data.bones:
            if bone.use_deform:
                names.add(bone.name)
    return names


def _vertex_weight_snapshot(obj):
    """Per-vertex list of (group_index, weight) as currently stored."""
    snapshot = []
    for vertex in obj.data.vertices:
        snapshot.append([(g.group, float(g.weight)) for g in vertex.groups])
    return snapshot


def _nonzero(entries):
    return [(gi, w) for gi, w in entries if w > 0.0]


def _round4(value):
    return round(float(value), 4)


def op_armature_inspect(params):
    """Read-only report of armatures, bones, vertex groups and weights."""
    armatures = _armature_objects()
    armature_reports = []
    all_bone_names = []
    deform_names = set()
    for arm_obj in armatures:
        bones = []
        for bone in arm_obj.data.bones:
            entry = {
                "name": bone.name,
                "parent": bone.parent.name if bone.parent is not None else None,
                "use_deform": bool(bone.use_deform),
                "head": [_round4(v) for v in bone.head_local],
                "tail": [_round4(v) for v in bone.tail_local],
                "length": _round4(bone.length),
            }
            bones.append(entry)
            all_bone_names.append(bone.name)
            if bone.use_deform:
                deform_names.add(bone.name)
        armature_reports.append(
            {
                "name": arm_obj.name,
                "bone_count": len(bones),
                "bones": bones,
            }
        )

    meshes = _mesh_objects()
    mesh_reports = []
    unweighted_by_mesh = {}
    max_influences_by_mesh = {}
    all_group_names = set()
    groups_without_bone = set()
    for obj in meshes:
        group_names = [g.name for g in obj.vertex_groups]
        all_group_names.update(group_names)
        arm_mods = [
            mod.object.name
            for mod in obj.modifiers
            if mod.type == "ARMATURE" and mod.object is not None
        ]
        snapshot = _vertex_weight_snapshot(obj)
        unweighted = 0
        max_influences = 0
        for entries in snapshot:
            weights = _nonzero(entries)
            if not weights:
                unweighted += 1
            max_influences = max(max_influences, len(weights))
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


def op_bone_rename(params):
    """Rename an exactly-matching bone and its matching vertex groups."""
    from_name = str(params.get("from_name") or "").strip()
    to_name = str(params.get("to_name") or "").strip()
    if not from_name:
        raise ValueError("from_name tidak boleh kosong.")
    if not to_name:
        raise ValueError("to_name tidak boleh kosong.")
    if from_name == to_name:
        raise ValueError(
            "from_name dan to_name sama ('%s'); tidak ada yang bisa diganti."
            % from_name
        )

    armatures = _armature_objects()
    matches = []  # (armature_obj, bone)
    for arm_obj in armatures:
        for bone in arm_obj.data.bones:
            if bone.name == from_name:
                matches.append((arm_obj, bone))
    if not matches:
        available = sorted(
            bone.name for arm_obj in armatures for bone in arm_obj.data.bones
        )
        raise ValueError(
            "Bone bernama '%s' tidak ditemukan. Bone yang ada: %s"
            % (from_name, ", ".join(available) or "(tidak ada)")
        )

    # Conflict with an existing bone: fail before changing anything.
    for arm_obj, _bone in matches:
        for other in arm_obj.data.bones:
            if other.name == to_name:
                raise ValueError(
                    "Nama bone '%s' sudah dipakai bone lain di armature '%s'; "
                    "tidak ada yang diubah." % (to_name, arm_obj.name)
                )

    meshes = _mesh_objects()
    # Conflict with an existing destination vertex group: fail first.
    for obj in meshes:
        group_names = {g.name for g in obj.vertex_groups}
        if to_name in group_names:
            raise ValueError(
                "Vertex group '%s' sudah ada di mesh '%s', sehingga rename "
                "'%s' -> '%s' akan menimpa weight-nya; tidak ada yang diubah."
                % (to_name, obj.name, from_name, to_name)
            )

    # Remember the matching groups BEFORE renaming: Blender itself may
    # auto-sync a vertex group name when the bone is renamed.
    matched_groups = []
    for obj in meshes:
        for group in obj.vertex_groups:
            if group.name == from_name:
                matched_groups.append(group)

    renamed_bones = 0
    for _arm_obj, bone in matches:
        bone.name = to_name
        renamed_bones += 1

    renamed_groups = 0
    for group in matched_groups:
        if group.name != to_name:
            try:
                group.name = to_name
            except Exception:  # noqa: BLE001 - invalid rename skipped
                continue
        if group.name == to_name:
            renamed_groups += 1

    bone_names = sorted(
        bone.name for arm_obj in armatures for bone in arm_obj.data.bones
    )
    return {
        "renamed_bone_count": renamed_bones,
        "renamed_vertex_group_count": renamed_groups,
        "from_name": from_name,
        "to_name": to_name,
        "bone_names": bone_names,
    }


def _apply_weight_changes(obj, snapshot, plans):
    """Write planned per-vertex weights back to ``obj``.

    ``plans`` is a list of (vertex_index, remove_group_indices, add_list)
    where add_list holds (group_index, weight) pairs applied with REPLACE.
    """
    remove_map = {}
    add_map = {}
    for vidx, remove_groups, add_list in plans:
        for gi in remove_groups:
            remove_map.setdefault(gi, []).append(vidx)
        for gi, weight in add_list:
            add_map.setdefault(gi, []).append((vidx, weight))

    groups = obj.vertex_groups
    for gi, indices in remove_map.items():
        if 0 <= gi < len(groups):
            groups[gi].remove(indices)
    for gi, pairs in add_map.items():
        if not (0 <= gi < len(groups)):
            continue
        for vidx, weight in pairs:
            groups[gi].add([vidx], weight, "REPLACE")
    obj.data.update()


def op_weight_normalize(params):
    """Normalize every vertex's vertex-group weights to total 1."""
    changed_vertices = 0
    zero_weight_vertices = 0
    max_before = 0.0
    max_after = 0.0
    mesh_count = 0
    for obj in _mesh_objects():
        mesh_count += 1
        snapshot = _vertex_weight_snapshot(obj)
        plans = []
        for vidx, entries in enumerate(snapshot):
            weights = _nonzero(entries)
            zero_groups = [gi for gi, w in entries if w <= 0.0]
            total = sum(w for _gi, w in weights)
            if total > max_before:
                max_before = total
            if not weights:
                # No weight at all: total stays 0 (counted, never invented).
                zero_weight_vertices += 1
                if zero_groups:
                    plans.append((vidx, zero_groups, []))
                    changed_vertices += 1
                continue
            normalized = [(gi, w / total) for gi, w in weights]
            # Total after normalization is the sum of the weights actually
            # written, measured per vertex (never a hardcoded constant).
            after_total = sum(w for _gi, w in normalized)
            if after_total > max_after:
                max_after = after_total
            changed = abs(total - 1.0) > 1e-6 or bool(zero_groups)
            if changed:
                changed_vertices += 1
                plans.append((vidx, zero_groups, normalized))
        if plans:
            _apply_weight_changes(obj, snapshot, plans)
    return {
        "mesh_count": mesh_count,
        "changed_vertex_count": changed_vertices,
        "zero_weight_vertex_count": zero_weight_vertices,
        "max_total_weight_before": _round4(max_before),
        "max_total_weight_after": _round4(max_after),
    }


def op_weight_limit(params):
    """Keep only the N largest weights per vertex, then renormalize to 1."""
    max_influences = int(params["max_influences"])
    changed_vertices = 0
    removed_influences = 0
    zero_weight_vertices = 0
    max_before = 0
    max_after = 0
    mesh_count = 0
    for obj in _mesh_objects():
        mesh_count += 1
        snapshot = _vertex_weight_snapshot(obj)
        plans = []
        for vidx, entries in enumerate(snapshot):
            weights = _nonzero(entries)
            zero_groups = [gi for gi, w in entries if w <= 0.0]
            if len(weights) > max_before:
                max_before = len(weights)
            if not weights:
                zero_weight_vertices += 1
                if zero_groups:
                    plans.append((vidx, zero_groups, []))
                    changed_vertices += 1
                continue
            ordered = sorted(weights, key=lambda item: (-item[1], item[0]))
            kept = ordered[:max_influences]
            dropped = ordered[max_influences:]
            dropped_groups = [gi for gi, _w in dropped]
            removed_influences += len(dropped)
            total = sum(w for _gi, w in kept)
            normalized = [(gi, w / total) for gi, w in kept]
            if len(normalized) > max_after:
                max_after = len(normalized)
            original_total = sum(w for _gi, w in weights)
            changed = (
                bool(dropped)
                or bool(zero_groups)
                or abs(original_total - 1.0) > 1e-6
            )
            if changed:
                changed_vertices += 1
                plans.append(
                    (vidx, zero_groups + dropped_groups, normalized)
                )
        if plans:
            _apply_weight_changes(obj, snapshot, plans)
    return {
        "max_influences": max_influences,
        "mesh_count": mesh_count,
        "changed_vertex_count": changed_vertices,
        "removed_influence_count": removed_influences,
        "zero_weight_vertex_count": zero_weight_vertices,
        "max_influences_before": max_before,
        "max_influences_after": max_after,
    }


def op_vertex_group_cleanup(params):
    """Remove empty vertex groups and (optionally) groups without a bone."""
    remove_empty = bool(params.get("remove_empty", True))
    remove_without_bone = bool(params.get("remove_without_bone", False))
    armatures = _armature_objects()
    if remove_without_bone and not armatures:
        raise ValueError(
            "remove_without_bone=true tetapi file ini tidak punya armature; "
            "tidak ada grup yang dihapus supaya grup non-rigging tidak "
            "hilang membabi buta."
        )
    deform_names = _deform_bone_names(armatures) if armatures else set()

    removed_names = []
    remaining_by_mesh = {}
    for obj in _mesh_objects():
        snapshot = _vertex_weight_snapshot(obj)
        used_groups = set()
        for entries in snapshot:
            for gi, weight in entries:
                if weight > 0.0:
                    used_groups.add(gi)
        removals = []
        for group in obj.vertex_groups:
            drop = False
            if remove_empty and group.index not in used_groups:
                drop = True
            if remove_without_bone and group.name not in deform_names:
                drop = True
            if drop:
                removals.append(group)
        for group in reversed(removals):
            removed_names.append(group.name)
            obj.vertex_groups.remove(group)
        remaining_by_mesh[obj.name] = [g.name for g in obj.vertex_groups]

    return {
        "removed_group_count": len(removed_names),
        "removed_group_names": sorted(set(removed_names)),
        "remaining_group_names": remaining_by_mesh,
        "remove_empty": remove_empty,
        "remove_without_bone": remove_without_bone,
        "armature_count": len(armatures),
    }


def _action_fcurves(action):
    """Every F-Curve of an action: legacy (action.fcurves) or 5.x layered.

    Blender 5.x removed ``Action.fcurves``; F-Curves live in
    ``layers[].strips[].channelbags[].fcurves``. Both shapes are supported.
    """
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


def _action_key_range(fcurves):
    """(frame_start, frame_end) from real keyframes, or None when empty."""
    low = None
    high = None
    for fc in fcurves:
        for kp in fc.keyframe_points:
            x = float(kp.co[0])
            low = x if low is None else min(low, x)
            high = x if high is None else max(high, x)
    if low is None:
        return None
    return low, high


def _require_action(action_name):
    """Exactly-matching action or a clear error listing what exists."""
    name = str(action_name or "").strip()
    if not name:
        raise ValueError("action_name tidak boleh kosong.")
    action = bpy.data.actions.get(name)
    if action is None:
        available = sorted(a.name for a in bpy.data.actions)
        raise ValueError(
            "Action bernama '%s' tidak ditemukan. Action yang ada: %s"
            % (name, ", ".join(available) or "(tidak ada)")
        )
    return action


def op_animation_rename(params):
    """Rename an exactly-matching action; never touches another action."""
    from_name = str(params.get("from_name") or "").strip()
    to_name = str(params.get("to_name") or "").strip()
    if not from_name:
        raise ValueError("from_name tidak boleh kosong.")
    if not to_name:
        raise ValueError("to_name tidak boleh kosong.")
    if from_name == to_name:
        raise ValueError(
            "from_name dan to_name sama ('%s'); tidak ada yang bisa diganti."
            % from_name
        )
    action = _require_action(from_name)
    for other in bpy.data.actions:
        if other is not action and other.name == to_name:
            raise ValueError(
                "Nama action '%s' sudah dipakai action lain; tidak ada yang "
                "diubah." % to_name
            )
    action.name = to_name
    if action.name != to_name:
        raise ValueError(
            "Blender menolak nama action '%s' (hasil: '%s')."
            % (to_name, action.name)
        )
    return {
        "renamed_count": 1,
        "from_name": from_name,
        "to_name": to_name,
        "action_names": sorted(a.name for a in bpy.data.actions),
    }


def op_animation_shift(params):
    """Shift every keyframe time of ONE action by frame_offset."""
    action = _require_action(params.get("action_name"))
    offset = int(params.get("frame_offset"))
    fcurves = _action_fcurves(action)
    key_range = _action_key_range(fcurves)
    if key_range is None:
        raise ValueError(
            "Action '%s' tidak punya keyframe untuk digeser." % action.name
        )
    moved = 0
    for fc in fcurves:
        for kp in fc.keyframe_points:
            kp.co[0] = kp.co[0] + offset
            kp.handle_left[0] = kp.handle_left[0] + offset
            kp.handle_right[0] = kp.handle_right[0] + offset
            moved += 1
        fc.update()
    after = _action_key_range(fcurves)
    return {
        "action_name": action.name,
        "frame_offset": offset,
        "frame_start_before": key_range[0],
        "frame_end_before": key_range[1],
        "frame_start_after": after[0],
        "frame_end_after": after[1],
        "moved_keyframe_count": moved,
    }


def op_animation_scale_time(params):
    """Scale keyframe times of ONE action around anchor_frame."""
    action = _require_action(params.get("action_name"))
    factor = float(params.get("factor"))
    fcurves = _action_fcurves(action)
    key_range = _action_key_range(fcurves)
    if key_range is None:
        raise ValueError(
            "Action '%s' tidak punya keyframe untuk diskalakan." % action.name
        )
    anchor = params.get("anchor_frame")
    if anchor is None:
        anchor = key_range[0]
    anchor = float(anchor)
    scaled = 0
    for fc in fcurves:
        for kp in fc.keyframe_points:
            kp.co[0] = anchor + (kp.co[0] - anchor) * factor
            kp.handle_left[0] = anchor + (kp.handle_left[0] - anchor) * factor
            kp.handle_right[0] = anchor + (kp.handle_right[0] - anchor) * factor
            scaled += 1
        fc.update()
    after = _action_key_range(fcurves)
    return {
        "action_name": action.name,
        "factor": factor,
        "anchor_frame": anchor,
        "frame_start_before": key_range[0],
        "frame_end_before": key_range[1],
        "frame_start_after": after[0],
        "frame_end_after": after[1],
        "scaled_keyframe_count": scaled,
    }


def op_animation_trim(params):
    """Drop keyframes outside [frame_start, frame_end]; keep the boundaries."""
    action = _require_action(params.get("action_name"))
    frame_start = float(params.get("frame_start"))
    frame_end = float(params.get("frame_end"))
    fcurves = _action_fcurves(action)
    key_range = _action_key_range(fcurves)
    if key_range is None:
        raise ValueError(
            "Action '%s' tidak punya keyframe untuk dipotong." % action.name
        )
    removed = 0
    remaining = 0
    for fc in fcurves:
        points = fc.keyframe_points
        doomed = [
            index
            for index, kp in enumerate(points)
            if float(kp.co[0]) < frame_start or float(kp.co[0]) > frame_end
        ]
        # Highest index first: removing shifts the remaining indices.
        for index in sorted(doomed, reverse=True):
            points.remove(points[index], fast=True)
            removed += 1
        fc.update()
        remaining += len(points)
    if remaining == 0:
        raise ValueError(
            "Semua keyframe action '%s' berada di luar rentang %s sampai %s; "
            "hasil akan kosong sehingga tidak ada yang ditulis."
            % (action.name, frame_start, frame_end)
        )
    after = _action_key_range(fcurves)
    return {
        "action_name": action.name,
        "frame_start": frame_start,
        "frame_end": frame_end,
        "removed_keyframe_count": removed,
        "remaining_keyframe_count": remaining,
        "frame_start_after": after[0],
        "frame_end_after": after[1],
    }


OPERATIONS = {
    "cleanup_mesh": op_cleanup_mesh,
    "decimate": op_decimate,
    "triangulate": op_triangulate,
    "smooth_shade": op_smooth_shade,
    "separate_merge": op_separate_merge,
    "remesh": op_remesh,
    "uv_unwrap": op_uv_unwrap,
    "material_rename": op_material_rename,
    "texture_assign": op_texture_assign,
    "object_rename": op_object_rename,
    "texture_pack": op_texture_pack,
    "texture_resize": op_texture_resize,
    "vertex_color": op_vertex_color,
    "bone_rename": op_bone_rename,
    "weight_normalize": op_weight_normalize,
    "weight_limit": op_weight_limit,
    "vertex_group_cleanup": op_vertex_group_cleanup,
    "animation_rename": op_animation_rename,
    "animation_shift": op_animation_shift,
    "animation_scale_time": op_animation_scale_time,
    "animation_trim": op_animation_trim,
}

# Ops with their own multi-file flow (handled directly in main()).
MULTI_FILE_OPS = ("lod_create",)


def _parse_optional_bool(raw, default):
    """'1'/'true'/'yes' -> True, '0'/'false'/'no' -> False, '' -> default."""
    if raw is None:
        return default
    text = str(raw).strip().lower()
    if not text:
        return default
    if text in ("1", "true", "yes", "y", "on"):
        return True
    if text in ("0", "false", "no", "n", "off"):
        return False
    return default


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
    elif op == "material_rename":
        from_name = (raw1 or "").strip()
        to_name = (raw2 or "").strip()
        if not from_name:
            raise ValueError("from_name tidak boleh kosong.")
        if not to_name:
            raise ValueError("to_name tidak boleh kosong.")
        if from_name == to_name:
            raise ValueError(
                "from_name dan to_name sama ('%s'); tidak ada yang bisa "
                "diganti." % from_name
            )
        params["from_name"] = from_name
        params["to_name"] = to_name
    elif op == "texture_assign":
        target = (raw1 or "").strip()
        image_path = (raw2 or "").strip()
        map_type = (raw3 or "base_color").strip().lower()
        if not target:
            raise ValueError(
                "target (nama object atau material) tidak boleh kosong."
            )
        if not image_path:
            raise ValueError("image_path wajib diisi (path file gambar).")
        if map_type not in TEXTURE_ASSIGN_MAPS:
            raise ValueError(
                "map_type '%s' tidak didukung. Didukung: %s"
                % (raw3, ", ".join(TEXTURE_ASSIGN_MAPS))
            )
        image_path = os.path.abspath(image_path)
        if not os.path.isfile(image_path):
            raise ValueError("File gambar tidak ditemukan: %s" % image_path)
        params["target"] = target
        params["image_path"] = image_path
        params["map_type"] = map_type
    elif op == "object_rename":
        pairs = []
        for chunk in str(raw1 or "").replace(";", "|").split("|"):
            text = chunk.strip()
            if not text:
                continue
            if "=" not in text:
                raise ValueError(
                    "Rename '%s' harus berbentuk 'nama_lama=nama_baru'."
                    % text
                )
            old_name, _, new_name = text.partition("=")
            old_name = old_name.strip()
            new_name = new_name.strip()
            if not old_name or not new_name:
                raise ValueError(
                    "Rename '%s' harus punya nama_lama dan nama_baru."
                    % text
                )
            pairs.append((old_name, new_name))
        find_text = (raw2 or "").strip()
        replace_text = (raw3 or "").strip()
        if not pairs and not find_text:
            raise ValueError(
                "Isi minimal satu rename 'nama_lama=nama_baru' atau pola "
                "find_text untuk cari-ganti nama object."
            )
        if find_text and "=" in find_text:
            raise ValueError(
                "find_text hanya boleh berisi teks yang dicari (tanpa '='); "
                "daftar rename ditaruh di argumen pertama."
            )
        params["pairs"] = pairs
        params["find_text"] = find_text
        params["replace_text"] = replace_text
    elif op == "texture_pack":
        if fmt != "blend":
            raise ValueError(
                "texture_pack hanya menerima output .blend, karena texture "
                "yang dipack disimpan di dalam file blend (diminta: '%s')." % fmt
            )
    elif op == "texture_resize":
        if fmt != "blend":
            raise ValueError(
                "texture_resize hanya menerima output .blend: hasil resize "
                "dipack ke file blend agar file texture asli tidak tersentuh "
                "(diminta: '%s')." % fmt
            )
        text = str(raw1 or "").strip()
        if not text:
            raise ValueError(
                "max_size wajib diisi; bilangan bulat %s sampai %s."
                % (TEXTURE_RESIZE_MIN, TEXTURE_RESIZE_MAX)
            )
        try:
            max_size = int(text)
        except ValueError:
            raise ValueError(
                "max_size '%s' bukan bilangan bulat (contoh: 1024)." % raw1
            )
        if max_size < TEXTURE_RESIZE_MIN or max_size > TEXTURE_RESIZE_MAX:
            raise ValueError(
                "max_size harus bilangan bulat %s sampai %s (diminta: %s)."
                % (TEXTURE_RESIZE_MIN, TEXTURE_RESIZE_MAX, max_size)
            )
        params["max_size"] = max_size
    elif op == "vertex_color":
        vc_mode = (raw1 or "").strip().lower()
        if vc_mode not in VERTEX_COLOR_MODES:
            raise ValueError(
                "mode vertex_color '%s' tidak didukung. Didukung: %s"
                % (raw1, ", ".join(VERTEX_COLOR_MODES))
            )
        params["mode"] = vc_mode
        params["layer_name"] = (raw2 or "").strip() or "Color"
        if vc_mode == "fill":
            params["color_hex"] = (raw3 or "").strip()
            if not params["color_hex"]:
                raise ValueError(
                    "color_hex wajib diisi saat mode fill (contoh '#FF8800')."
                )
    elif op == "bone_rename":
        from_name = (raw1 or "").strip()
        to_name = (raw2 or "").strip()
        if not from_name:
            raise ValueError("from_name tidak boleh kosong.")
        if not to_name:
            raise ValueError("to_name tidak boleh kosong.")
        if from_name == to_name:
            raise ValueError(
                "from_name dan to_name sama ('%s'); tidak ada yang bisa "
                "diganti." % from_name
            )
        params["from_name"] = from_name
        params["to_name"] = to_name
    elif op == "weight_limit":
        text = str(raw1 or "").strip()
        if not text:
            raise ValueError(
                "max_influences wajib diisi; bilangan bulat 1 sampai 8."
            )
        try:
            max_influences = int(text)
        except ValueError:
            raise ValueError(
                "max_influences '%s' bukan bilangan bulat (contoh: 4)." % raw1
            )
        if max_influences < 1 or max_influences > 8:
            raise ValueError(
                "max_influences harus bilangan bulat 1 sampai 8 (diminta: %s)."
                % max_influences
            )
        params["max_influences"] = max_influences
    elif op == "vertex_group_cleanup":
        params["remove_empty"] = _parse_optional_bool(raw1, True)
        params["remove_without_bone"] = _parse_optional_bool(raw2, False)
    elif op == "animation_rename":
        from_name = (raw1 or "").strip()
        to_name = (raw2 or "").strip()
        if not from_name:
            raise ValueError("from_name tidak boleh kosong.")
        if not to_name:
            raise ValueError("to_name tidak boleh kosong.")
        if from_name == to_name:
            raise ValueError(
                "from_name dan to_name sama ('%s'); tidak ada yang bisa "
                "diganti." % from_name
            )
        params["from_name"] = from_name
        params["to_name"] = to_name
    elif op == "animation_shift":
        action_name = (raw1 or "").strip()
        if not action_name:
            raise ValueError("action_name tidak boleh kosong.")
        text = str(raw2 or "").strip()
        if not text:
            raise ValueError("frame_offset wajib diisi (bilangan bulat, bukan 0).")
        try:
            frame_offset = int(text)
        except ValueError:
            raise ValueError(
                "frame_offset '%s' bukan bilangan bulat (contoh: 12 atau -8)."
                % raw2
            )
        if frame_offset == 0:
            raise ValueError(
                "frame_offset tidak boleh 0; tidak ada yang bergeser."
            )
        params["action_name"] = action_name
        params["frame_offset"] = frame_offset
    elif op == "animation_scale_time":
        action_name = (raw1 or "").strip()
        if not action_name:
            raise ValueError("action_name tidak boleh kosong.")
        text = str(raw2 or "").strip()
        if not text:
            raise ValueError("factor wajib diisi dan harus lebih besar dari 0.")
        try:
            factor = float(text)
        except ValueError:
            raise ValueError(
                "factor '%s' bukan angka yang valid (contoh: 2 atau 0.5)." % raw2
            )
        if factor <= 0:
            raise ValueError(
                "factor harus lebih besar dari 0 (diminta: %s)." % factor
            )
        params["action_name"] = action_name
        params["factor"] = factor
        anchor_text = str(raw3 or "").strip()
        if anchor_text:
            try:
                params["anchor_frame"] = float(anchor_text)
            except ValueError:
                raise ValueError(
                    "anchor_frame '%s' bukan angka yang valid (contoh: 1)."
                    % raw3
                )
        else:
            params["anchor_frame"] = None
    elif op == "animation_trim":
        action_name = (raw1 or "").strip()
        if not action_name:
            raise ValueError("action_name tidak boleh kosong.")
        start_text = str(raw2 or "").strip()
        end_text = str(raw3 or "").strip()
        if not start_text or not end_text:
            raise ValueError(
                "frame_start dan frame_end wajib diisi untuk animation_trim."
            )
        try:
            frame_start = float(start_text)
        except ValueError:
            raise ValueError(
                "frame_start '%s' bukan angka yang valid (contoh: 1)." % raw2
            )
        try:
            frame_end = float(end_text)
        except ValueError:
            raise ValueError(
                "frame_end '%s' bukan angka yang valid (contoh: 20)." % raw3
            )
        if frame_end <= frame_start:
            raise ValueError(
                "frame_end harus lebih besar dari frame_start (diminta: %s "
                "sampai %s)." % (frame_start, frame_end)
            )
        params["action_name"] = action_name
        params["frame_start"] = frame_start
        params["frame_end"] = frame_end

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
