"""In-Blender script: import a 3D file, re-export it, report stats before/after.

Run by ``BlenderCoderService.run_script`` as::

    blender --background --python <this script> -- <in> <out> <fmt> <bake_anim> <selected_only>

``fmt`` is one of ``fbx`` (Unity settings), ``glb``, ``obj``, ``blend``.
Verified headless against Blender 5.3.1 operators:
  * ``bpy.ops.export_scene.fbx`` with ``apply_scale_options`` /
    ``axis_forward`` / ``axis_up``;
  * ``bpy.ops.export_scene.gltf`` with ``export_format='GLB'``;
  * ``bpy.ops.wm.obj_export``.
Nothing is repaired: the file is imported and exported, no mesh/transform edits.
"""

import json
import os
import sys

import bpy

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

SUPPORTED_FORMATS = (".fbx", ".obj", ".gltf", ".glb", ".blend")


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


def load_file(path, ext):
    """Open/import a 3D file into a single clean scene."""
    if ext == ".blend":
        bpy.ops.wm.open_mainfile(filepath=path)
        return
    # Drop every object from every scene so data from earlier loads cannot leak
    # into the statistics (``read_factory_settings`` keeps other scenes around
    # when the file is opened from an already-loaded .blend).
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
        raise ValueError("Format '%s' tidak didukung script export" % ext)


def _drop_bone_shape_helpers():
    """Remove the icosphere the glTF importer adds as a bone display shape.

    It is a viewport helper created by the importer, not part of the model.
    """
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


def scene_stats():
    """Object/mesh/triangle/bone/animation counts of the current scene."""
    scene = bpy.context.scene
    shapes = _custom_shape_objects()
    live = [obj for obj in scene.objects if obj.name not in shapes]
    objects = len(live)
    meshes = 0
    triangles = 0
    bones = 0
    for obj in live:
        if obj.type == "MESH":
            meshes += 1
            mesh = obj.data
            mesh.calc_loop_triangles()
            triangles += len(mesh.loop_triangles)
        elif obj.type == "ARMATURE":
            bones += len(obj.data.bones)
    return {
        "objects": objects,
        "meshes": meshes,
        "triangles": triangles,
        "bones": bones,
        "animations": len(bpy.data.actions),
    }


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


def main():
    args = _take_argv()
    if len(args) < 5:
        raise ValueError("Argumen script export tidak lengkap")
    in_path = os.path.abspath(args[0])
    out_path = os.path.abspath(args[1])
    fmt = args[2].strip().lower()
    bake_anim = args[3].strip() == "1"
    selected_only = args[4].strip() == "1"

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

    load_file(in_path, in_ext)
    before = scene_stats()

    _select_all_if_needed(selected_only)
    EXPORTERS[fmt](out_path, bake_anim, selected_only)

    if not os.path.isfile(out_path):
        raise RuntimeError(
            "Blender selesai tanpa error tetapi file keluaran tidak ada: %s" % out_path
        )
    output_bytes = os.path.getsize(out_path)

    # Re-load the exported file in a clean scene to measure the result.
    load_file(out_path, os.path.splitext(out_path)[1].lower())
    after = scene_stats()

    return {
        "format_out": fmt,
        "input": in_path,
        "output": out_path,
        "output_bytes": output_bytes,
        "before": before,
        "after": after,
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
