"""Bind a mesh to an armature with automatic weights inside Blender (headless).

Invocation (same CLI/JSON pattern as create_model.py):

    blender --background --python bind_weights.py -- \
        --input model.blend --mesh Cylinder --armature Armature \
        --output out.blend [--output out.fbx] [--output out.glb]

The script opens the input model (.blend/.fbx/.glb), binds the named mesh
object to the named armature object using Blender's automatic weights
(ARMATURE_AUTO), replaces any existing Armature modifier on the mesh (never
duplicates it), writes the requested output files and prints a JSON report
between the BLENDERCODER_JSON markers.
"""

import os
import sys
import argparse
import json

try:
    import bpy
except ImportError:  # allows `python bind_weights.py --help` outside Blender
    bpy = None

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

MODEL_EXTS = (".blend", ".fbx", ".glb", ".gltf")


def emit(payload):
    """Print a JSON report between markers so the service can parse it."""
    sys.stdout.write("\n" + JSON_BEGIN + "\n")
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.write(JSON_END + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------------------
# argument parsing
# ---------------------------------------------------------------------------

def _argv_after_separator(argv):
    """Return the script-level arguments (those after a bare '--')."""
    if "--" in argv:
        return argv[argv.index("--") + 1:]
    return []


def build_parser():
    p = argparse.ArgumentParser(
        prog="bind_weights.py",
        description="Bind a mesh to an armature using automatic weights. "
                    "Operasi: bind_weights.",
    )
    p.add_argument("--operasi", default=None,
                   help="opsional: bind_weights (default)")
    p.add_argument("--input", dest="input_file", default=None,
                   help="file model masuk (.blend/.fbx/.glb) yang berisi "
                        "mesh dan armature")
    p.add_argument("--mesh", default=None,
                   help="nama object mesh yang akan diikat")
    p.add_argument("--armature", default=None,
                   help="nama object armature target")
    p.add_argument("--output", action="append", default=None,
                   help="output file (.blend/.fbx/.glb); boleh diulang")
    return p


def parse_args(argv=None):
    if argv is None:
        argv = _argv_after_separator(sys.argv[1:])
    return build_parser().parse_args(argv)


# ---------------------------------------------------------------------------
# scene helpers
# ---------------------------------------------------------------------------

def reset_scene():
    """Empty the current scene (objects + orphan data)."""
    bpy.ops.wm.read_factory_settings(use_empty=True)


def _clean_name(name):
    return os.path.splitext(os.path.basename(name or ""))[0]


def import_model(path):
    """Open/import a model file into the current scene."""
    if not os.path.isfile(path):
        raise FileNotFoundError("file input tidak ditemukan: %s" % path)
    ext = os.path.splitext(path)[1].lower()
    if ext == ".blend":
        bpy.ops.wm.open_mainfile(filepath=path)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    elif ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    else:
        raise ValueError(
            "format input tidak didukung: %s (didukung: %s)"
            % (ext, ", ".join(MODEL_EXTS)))


def _object_summary():
    """List of 'name (type)' for every object currently in the scene."""
    items = ["%s (%s)" % (o.name, o.type) for o in bpy.data.objects]
    if not items:
        return "(tidak ada object)"
    return ", ".join(sorted(items))


def find_object(name, expected_type, role):
    """Find an object by exact name, or fail with a clear message."""
    if not name:
        raise ValueError(
            "parameter --%s wajib diisi; object yang ada: %s"
            % (role, _object_summary()))
    obj = bpy.data.objects.get(name)
    if obj is None:
        raise ValueError(
            "%s '%s' tidak ditemukan; object yang ada: %s"
            % ("mesh" if expected_type == "MESH" else "armature",
               name, _object_summary()))
    if obj.type != expected_type:
        raise ValueError(
            "object '%s' bertipe %s, bukan %s; object yang ada: %s"
            % (obj.name, obj.type, expected_type, _object_summary()))
    return obj


def _select_only(mesh_obj, armature_obj):
    """Deselect all, select mesh then armature, armature becomes active."""
    if bpy.context.mode != "OBJECT":
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
        except RuntimeError:
            pass
    for o in bpy.context.view_layer.objects:
        if o.name not in (mesh_obj.name, armature_obj.name):
            o.select_set(False)
    mesh_obj.hide_viewport = False
    armature_obj.hide_viewport = False
    try:
        mesh_obj.hide_set(False)
        armature_obj.hide_set(False)
    except RuntimeError:
        pass
    mesh_obj.select_set(True)
    armature_obj.select_set(True)
    bpy.context.view_layer.objects.active = armature_obj


def replace_armature_modifiers(mesh_obj, armature_obj):
    """Remove existing Armature modifiers on mesh (avoid duplicates) and
    report how many were removed."""
    removed = 0
    for mod in list(mesh_obj.modifiers):
        if mod.type == "ARMATURE":
            mesh_obj.modifiers.remove(mod)
            removed += 1
    return removed


def bind_weights(input_file, mesh_name, armature_name, outputs=None):
    """Open input, bind mesh to armature with automatic weights, export."""
    if not input_file:
        raise ValueError("parameter --input wajib diisi")
    import_model(input_file)

    mesh_obj = find_object(mesh_name, "MESH", "mesh")
    arm_obj = find_object(armature_name, "ARMATURE", "armature")

    removed_mods = replace_armature_modifiers(mesh_obj, arm_obj)

    # clear existing vertex groups so automatic weights start clean
    mesh_obj.vertex_groups.clear()

    _select_only(mesh_obj, arm_obj)
    bpy.ops.object.parent_set(type="ARMATURE_AUTO")

    # parent_set(ARMATURE_AUTO) adds an Armature modifier (one only).
    arm_mods = [m for m in mesh_obj.modifiers if m.type == "ARMATURE"]
    if not arm_mods:
        # Fallback: create modifier manually (still single, not duplicated).
        mod = mesh_obj.modifiers.new(name="Armature", type="ARMATURE")
        mod.object = arm_obj
        arm_mods = [mod]
    else:
        for m in arm_mods:
            m.object = arm_obj
        # keep only one armature modifier
        for m in arm_mods[1:]:
            mesh_obj.modifiers.remove(m)
        arm_mods = [m for m in mesh_obj.modifiers if m.type == "ARMATURE"]

    # On failure of automatic weights Blender sometimes leaves 0 groups.
    # Report stats regardless.
    bone_names = set(b.name for b in arm_obj.data.bones)
    groups = {g.index: g.name for g in mesh_obj.vertex_groups}

    total_verts = len(mesh_obj.data.vertices)
    weighted_verts = 0
    unweighted_verts = 0
    bones_with_verts = set()

    for v in mesh_obj.data.vertices:
        has_weight = False
        for ge in v.groups:
            if ge.weight > 0.0:
                has_weight = True
                gname = groups.get(ge.group)
                if gname in bone_names:
                    bones_with_verts.add(gname)
        if has_weight:
            weighted_verts += 1
        else:
            unweighted_verts += 1

    if outputs:
        if not mesh_obj.parent:
            mesh_obj.parent = arm_obj

    exported = export_outputs(outputs) if outputs else []

    report = {
        "operation": "bind_weights",
        "input": os.path.abspath(input_file),
        "mesh": mesh_obj.name,
        "armature": arm_obj.name,
        "vertex_count": total_verts,
        "weighted_vertex_count": weighted_verts,
        "unweighted_vertex_count": unweighted_verts,
        "bones_with_vertices": sorted(bones_with_verts),
        "removed_armature_modifiers": removed_mods,
        "armature_modifier_count": len(arm_mods),
        "outputs": exported,
    }
    return report, mesh_obj


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------

def export_outputs(outputs):
    """Export the current scene to each requested output path."""
    written = []
    for path in outputs:
        ext = os.path.splitext(path)[1].lower()
        folder = os.path.dirname(os.path.abspath(path))
        if folder and not os.path.isdir(folder):
            os.makedirs(folder, exist_ok=True)
        if ext == ".blend":
            bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(path))
        elif ext == ".fbx":
            bpy.ops.export_scene.fbx(filepath=os.path.abspath(path))
        elif ext in (".glb", ".gltf"):
            bpy.ops.export_scene.gltf(
                filepath=os.path.abspath(path),
                export_format="GLB" if ext == ".glb" else "GLTF_SEPARATE",
            )
        else:
            raise ValueError(
                "format output tidak didukung: %s (didukung: .blend/.fbx/.glb)"
                % ext)
        written.append(os.path.abspath(path))
        print("[bind_weights] wrote %s" % os.path.abspath(path))
    return written


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def main(argv=None):
    if bpy is None:
        raise RuntimeError("bind_weights.py must run inside Blender "
                           "(blender --background --python bind_weights.py -- ...)")

    args = parse_args(argv)
    report, mesh_obj = bind_weights(
        input_file=args.input_file,
        mesh_name=args.mesh,
        armature_name=args.armature,
        outputs=args.output,
    )
    print("[bind_weights] mesh=%s verts=%d weighted=%d unweighted=%d bones=%s"
          % (report["mesh"], report["vertex_count"],
             report["weighted_vertex_count"],
             report["unweighted_vertex_count"],
             ",".join(report["bones_with_vertices"])))
    emit({"ok": True, "report": report})
    return mesh_obj


if __name__ == "__main__":
    try:
        main()
    except Exception as _exc:  # noqa: BLE001 - always emit a clear message
        emit({"ok": False, "error_type": type(_exc).__name__,
              "error": str(_exc)})
        sys.exit(1)
