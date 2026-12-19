"""In-Blender script: render four preview thumbnails of a 3D file.

Run by ``BlenderCoderService.run_script`` as::

    blender --background --python <this script> -- <file> <output_dir> <size>

Output: ``<output_dir>/<name>_front.png``, ``_side.png``, ``_back.png``,
``_top.png``. The source file is only *read* (never saved back). Uses the fast
Workbench engine so headless renders stay quick and stable. Written against the
Blender 5.3 Python API (verified headless).
"""

import json
import math
import os
import re
import sys

import bpy
from mathutils import Vector

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

SUPPORTED_FORMATS = (".fbx", ".obj", ".gltf", ".glb", ".blend")

VIEWS = (
    ("front", (0.0, -1.0, 0.0)),
    ("side", (1.0, 0.0, 0.0)),
    ("back", (0.0, 1.0, 0.0)),
    ("top", (0.0, 0.0, 1.0)),
)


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
        raise ValueError("Format '%s' tidak didukung script thumbnail" % ext)


def mesh_bbox(mesh_objects):
    """Overall world-space bbox of the mesh objects (None when empty)."""
    bmin = None
    bmax = None
    for obj in mesh_objects:
        for corner in obj.bound_box:
            point = obj.matrix_world @ Vector(corner)
            if bmin is None:
                bmin = [point.x, point.y, point.z]
                bmax = [point.x, point.y, point.z]
            else:
                bmin = [min(bmin[i], [point.x, point.y, point.z][i]) for i in range(3)]
                bmax = [max(bmax[i], [point.x, point.y, point.z][i]) for i in range(3)]
    if bmin is None:
        return None
    return {"min": bmin, "max": bmax,
            "size": [bmax[i] - bmin[i] for i in range(3)]}


def _camera_rotation(camera_dir):
    """Camera euler so its -Z axis points from the camera toward the model."""
    look = -Vector(camera_dir)
    look.normalize()
    if abs(look.z) > 0.999:
        # Straight up/down: default camera orientation already looks down.
        return (0.0, 0.0, 0.0) if look.z < 0 else (math.pi, 0.0, 0.0)
    quat = look.to_track_quat("-Z", "Y")
    return tuple(quat.to_euler())


def _configure_scene(scene, size):
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.render.resolution_x = int(size)
    scene.render.resolution_y = int(size)
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    shading = scene.display.shading
    shading.light = "STUDIO"
    shading.show_shadows = True
    shading.show_cavity = True
    shading.show_specular_highlight = True
    shading.color_type = "MATERIAL"


def _sync_viewport_colors(mesh_objects):
    """Copy node Base Color -> material.diffuse_color (used by Workbench)."""
    for obj in mesh_objects:
        for slot in obj.material_slots:
            mat = slot.material
            if mat is None:
                continue
            try:
                if mat.node_tree is None:
                    continue
                for node in mat.node_tree.nodes:
                    if node.type != "BSDF_PRINCIPLED":
                        continue
                    socket = node.inputs.get("Base Color")
                    if socket is None or socket.is_linked:
                        continue
                    r, g, b, a = (tuple(socket.default_value) + (1.0,))[:4]
                    mat.diffuse_color = (r, g, b, a)
            except Exception:
                continue


def _has_image_texture(mesh_objects):
    for obj in mesh_objects:
        for slot in obj.material_slots:
            mat = slot.material
            if mat is None or not mat.use_nodes or mat.node_tree is None:
                continue
            for node in mat.node_tree.nodes:
                if node.type == "TEX_IMAGE" and node.image is not None:
                    return True
    return False


def _camera_for_view(scene, center, max_dim, direction):
    cam_data = bpy.data.cameras.new("BC_ThumbCam")
    cam_data.type = "ORTHO"
    cam = bpy.data.objects.new("BC_ThumbCam", cam_data)
    scene.collection.objects.link(cam)

    dist = max(max_dim * 3.0, 1e-4)
    rotation = _camera_rotation(direction)
    cam.location = Vector(center) + Vector(direction).normalized() * dist
    cam.rotation_euler = rotation
    cam_data.clip_start = max(dist * 0.001, 1e-5)
    cam_data.clip_end = dist * 6.0 + max_dim * 6.0
    scene.camera = cam
    bpy.context.view_layer.update()
    return cam


def _fit_ortho_scale(cam, center, bbox, margin=1.12):
    inv = cam.matrix_world.inverted()
    half_w = 0.0
    half_h = 0.0
    for corner in bbox:
        local = inv @ Vector(corner)
        half_w = max(half_w, abs(local.x))
        half_h = max(half_h, abs(local.y))
    extent = max(half_w, half_h) * 2.0
    if extent <= 0.0:
        extent = 1.0
    cam.data.ortho_scale = extent * margin


def _safe_stem(path):
    stem = os.path.splitext(os.path.basename(path))[0]
    stem = re.sub(r"[^0-9A-Za-z._-]+", "_", stem).strip("_")
    return stem or "model"


def build_thumbnails(path, output_dir, size):
    ext = os.path.splitext(path)[1].lower()
    if ext not in SUPPORTED_FORMATS:
        raise ValueError(
            "Format '%s' tidak didukung. Didukung: %s"
            % (ext or "(tanpa ekstensi)", ", ".join(SUPPORTED_FORMATS))
        )
    load_file(path, ext)

    scene = bpy.context.scene
    mesh_objects = [obj for obj in scene.objects if obj.type == "MESH"]
    if not mesh_objects:
        mesh_objects = [obj for obj in bpy.data.objects if obj.type == "MESH"]
    if not mesh_objects:
        raise ValueError("File tidak berisi mesh apa pun untuk dirender.")

    # Non-mesh helpers (armature, camera, light) must not interfere.
    for obj in bpy.data.objects:
        if obj.type != "MESH":
            obj.hide_render = True

    bbox = mesh_bbox(mesh_objects)
    bmin = bbox["min"]
    bmax = bbox["max"]
    size_vec = bbox["size"]
    center = [(bmin[i] + bmax[i]) / 2.0 for i in range(3)]
    max_dim = max(size_vec)
    if max_dim <= 0.0:
        max_dim = 1.0

    corners = []
    for x in (bmin[0], bmax[0]):
        for y in (bmin[1], bmax[1]):
            for z in (bmin[2], bmax[2]):
                corners.append((x, y, z))

    _configure_scene(scene, size)
    _sync_viewport_colors(mesh_objects)
    if _has_image_texture(mesh_objects):
        scene.display.shading.color_type = "TEXTURE"

    os.makedirs(output_dir, exist_ok=True)
    stem = _safe_stem(path)
    images = []

    for view_name, direction in VIEWS:
        cam = _camera_for_view(scene, center, max_dim, direction)
        _fit_ortho_scale(cam, center, corners)
        out_path = os.path.join(output_dir, "%s_%s.png" % (stem, view_name))
        scene.render.filepath = out_path
        bpy.ops.render.render(write_still=True)
        width = 0
        height = 0
        size_bytes = 0
        if os.path.isfile(out_path):
            size_bytes = os.path.getsize(out_path)
            try:
                img = bpy.data.images.load(out_path, check_existing=False)
                width, height = int(img.size[0]), int(img.size[1])
                bpy.data.images.remove(img)
            except Exception:
                pass
        images.append(
            {
                "view": view_name,
                "file": out_path,
                "name": os.path.basename(out_path),
                "width": width,
                "height": height,
                "size_bytes": size_bytes,
                "exists": os.path.isfile(out_path),
            }
        )
        scene.camera = None
        bpy.data.objects.remove(cam, do_unlink=True)

    return {
        "images": images,
        "size": int(size),
        "bbox": {
            "min": _round(bmin),
            "max": _round(bmax),
            "size": _round(size_vec),
        },
        "mesh_objects": [obj.name for obj in mesh_objects],
        "blender_version": bpy.app.version_string,
    }


def main():
    args = _take_argv()
    if len(args) < 2 or not args[0].strip():
        raise ValueError("Path file 3D dan output_dir wajib diberikan ke script thumbnail")
    path = os.path.abspath(args[0])
    output_dir = os.path.abspath(args[1])
    try:
        size = int(args[2]) if len(args) > 2 else 512
    except (TypeError, ValueError):
        size = 512
    if size <= 0:
        size = 512
    return build_thumbnails(path, output_dir, size)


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
