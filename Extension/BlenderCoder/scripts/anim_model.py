"""anim_model.py -- pose / bake / retarget animation operations for BlenderCoder.

Operations (``--operasi``):
    pose_set       -> set bone rotations (degrees) at a frame on an armature
                       inside a model file (.blend/.fbx/.glb)
    anim_bake      -> bake the armature animation into per-frame keyframes for
                       every bone (frame range + step selectable)
    anim_retarget  -> copy the animation from a source armature file onto the
                       armature of a target file (bone name mapping supported)

Parameters (same CLI / JSON report pattern as create_model.py / bind_weights.py):

    --operasi    pose_set | anim_bake | anim_retarget (default pose_set)
    --input      file model masuk (.blend/.fbx/.glb) berisi armature
    --armature   nama object armature (opsional: otomatis kalau kosong)
    --pose       "nama_bone:rx,ry,rz" dalam derajat; boleh diulang
    --frame      frame tempat keyframe pose dibuat (default 1)
    --start      frame awal bake (default: awal action aktif)
    --end        frame akhir bake (default: akhir action aktif)
    --step       langkah frame bake (default 1)
    --source     file sumber animasi (anim_retarget)
    --target     file target animasi (anim_retarget)
    --map        "bone_sumber=bone_target"; boleh diulang; kalau kosong
                 nama sama otomatis dipetakan
    --output     output file path (.blend/.fbx/.glb); boleh diulang

Usage (headless):
    blender --background --python anim_model.py -- \
        --operasi pose_set --input model.blend --pose "Bone_Atas:0,0,45" \
        --frame 1 --output out.blend

Notes:
    * Blender passes script arguments after a bare ``--`` token; everything
      before it belongs to Blender itself. We parse only what comes after.
    * Every operation prints a JSON report between the BLENDERCODER markers.
    * pose_set errors clearly when a bone name is not found and lists every
      bone that exists so the agent can fix its pose request.
    * anim_retarget never fails silently: bones without a partner are listed
      in the report (source_without_target / target_without_source).
"""

import os
import sys
import math
import argparse
import json

try:
    import bpy
except ImportError:  # allows `python anim_model.py --help` outside Blender
    bpy = None

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

MODEL_EXTS = (".blend", ".fbx", ".glb", ".gltf")
OPERATIONS = ("pose_set", "anim_bake", "anim_retarget")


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
        prog="anim_model.py",
        description="Operasi animasi armature. Operasi: "
                    + ", ".join(OPERATIONS) + ".",
    )
    p.add_argument("--operasi", default=None,
                   help="pose_set | anim_bake | anim_retarget")
    p.add_argument("--input", dest="input_file", default=None,
                   help="file model masuk (.blend/.fbx/.glb) berisi armature")
    p.add_argument("--armature", default=None,
                   help="nama object armature (opsional, otomatis kalau kosong)")
    p.add_argument("--pose", action="append", default=None,
                   help='"nama_bone:rx,ry,rz" derajat; boleh diulang')
    p.add_argument("--frame", type=float, default=None,
                   help="frame untuk keyframe pose (default 1)")
    p.add_argument("--start", type=float, default=None,
                   help="frame awal bake (anim_bake)")
    p.add_argument("--end", type=float, default=None,
                   help="frame akhir bake (anim_bake)")
    p.add_argument("--step", type=float, default=None,
                   help="langkah frame bake (default 1)")
    p.add_argument("--source", default=None,
                   help="file sumber animasi (anim_retarget)")
    p.add_argument("--target", default=None,
                   help="file target animasi (anim_retarget)")
    p.add_argument("--map", action="append", default=None,
                   help='"bone_sumber=bone_target"; boleh diulang; '
                        "kalau kosong nama sama otomatis dipetakan")
    p.add_argument("--output", action="append", default=None,
                   help="output file (.blend/.fbx/.glb); boleh diulang")
    return p


def parse_args(argv=None):
    if argv is None:
        argv = _argv_after_separator(sys.argv[1:])
    return build_parser().parse_args(argv)


# ---------------------------------------------------------------------------
# scene helpers (same shape as bind_weights.py)
# ---------------------------------------------------------------------------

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


def _armature_list():
    return sorted(o.name for o in bpy.data.objects if o.type == "ARMATURE")


def find_armature(name):
    """Return the armature object: by name when given, else the only one."""
    arms = [o for o in bpy.data.objects if o.type == "ARMATURE"]
    if not arms:
        raise ValueError(
            "tidak ada object armature di file ini; object yang ada: %s"
            % _object_summary())
    if name:
        obj = bpy.data.objects.get(name)
        if obj is None or obj.type != "ARMATURE":
            raise ValueError(
                "armature '%s' tidak ditemukan; armature yang ada: %s"
                % (name, ", ".join(_armature_list())))
        return obj
    if len(arms) == 1:
        return arms[0]
    raise ValueError(
        "ada %d armature (%s); parameter --armature wajib diisi untuk "
        "memilih salah satunya." % (len(arms), ", ".join(_armature_list())))


def _bone_names(arm_obj):
    return [b.name for b in arm_obj.data.bones]


def _frame_value(raw):
    """Convert to int when integral (Blender 5.x frame_set needs int)."""
    value = float(raw)
    if value.is_integer():
        return int(value)
    return value


def _enter_pose_mode(arm_obj):
    """Switch the scene into POSE mode for the given armature."""
    try:
        if bpy.context.object is not None:
            bpy.ops.object.mode_set(mode="OBJECT")
    except RuntimeError:
        pass
    for o in bpy.context.view_layer.objects:
        try:
            o.select_set(False)
        except RuntimeError:
            pass
    arm_obj.hide_viewport = False
    try:
        arm_obj.hide_set(False)
    except RuntimeError:
        pass
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="POSE")


def _leave_pose_mode():
    try:
        bpy.ops.object.mode_set(mode="OBJECT")
    except RuntimeError:
        pass


# ---------------------------------------------------------------------------
# pose parsing
# ---------------------------------------------------------------------------

def parse_pose_items(items):
    """Parse repeated --pose "bone:rx,ry,rz" strings into a dict."""
    parsed = []
    if not items:
        return parsed
    for raw in items:
        text = str(raw).strip()
        if not text:
            continue
        if ":" not in text:
            raise ValueError(
                "format pose salah: %r (harus 'nama_bone:rx,ry,rz' derajat)"
                % (raw,))
        bone_name, rot_text = text.split(":", 1)
        bone_name = bone_name.strip()
        rot_parts = [p for p in rot_text.replace(" ", ",").split(",")
                     if p.strip() != ""]
        try:
            values = [float(p) for p in rot_parts]
        except ValueError:
            raise ValueError(
                "rotasi pose untuk bone '%s' bukan angka: %r"
                % (bone_name, rot_text))
        if len(values) != 3:
            raise ValueError(
                "rotasi pose untuk bone '%s' harus 3 angka (rx,ry,rz), "
                "didapat %d: %r" % (bone_name, len(values), rot_text))
        if not bone_name:
            raise ValueError("nama bone kosong pada pose: %r" % (raw,))
        parsed.append((bone_name, values))
    return parsed


def parse_mapping_items(items):
    """Parse repeated --map "source=target" strings into a dict."""
    mapping = {}
    if not items:
        return mapping
    for raw in items:
        text = str(raw).strip()
        if not text:
            continue
        if "=" not in text:
            raise ValueError(
                "format mapping salah: %r (harus 'bone_sumber=bone_target')"
                % (raw,))
        src, dst = text.split("=", 1)
        src = src.strip()
        dst = dst.strip()
        if not src or not dst:
            raise ValueError(
                "mapping '%s' kosong pada salah satu sisi" % (raw,))
        mapping[src] = dst
    return mapping


# ---------------------------------------------------------------------------
# operations
# ---------------------------------------------------------------------------

def op_pose_set(input_file, armature_name, pose_items, frame, outputs=None):
    """Open input, set bone rotations at a frame, keyframe them, export."""
    if not input_file:
        raise ValueError("parameter --input wajib diisi")
    if not pose_items:
        raise ValueError(
            "parameter --pose wajib diisi minimal satu, format "
            "'nama_bone:rx,ry,rz' derajat")
    import_model(input_file)
    arm_obj = find_armature(armature_name)
    pose_bones = {pb.name: pb for pb in arm_obj.pose.bones}

    missing = [name for name, _ in pose_items if name not in pose_bones]
    if missing:
        raise ValueError(
            "bone tidak ditemukan di armature '%s': %s. Bone yang ada: %s"
            % (arm_obj.name, ", ".join(missing),
               ", ".join(_bone_names(arm_obj))))

    frame_value = 1.0 if frame is None else float(frame)
    _enter_pose_mode(arm_obj)

    applied = []
    for bone_name, (rx, ry, rz) in pose_items:
        pb = pose_bones[bone_name]
        pb.rotation_mode = "XYZ"
        pb.rotation_euler = (math.radians(rx), math.radians(ry),
                            math.radians(rz))
        pb.keyframe_insert(data_path="rotation_euler", frame=frame_value)
        applied.append({
            "bone": bone_name,
            "rotation_deg": [rx, ry, rz],
            "rotation_rad": [math.radians(rx), math.radians(ry),
                             math.radians(rz)],
            "frame": frame_value,
        })

    _leave_pose_mode()
    arm_obj.animation_data_create()
    exported = export_outputs(outputs) if outputs else []

    report = {
        "operation": "pose_set",
        "input": os.path.abspath(input_file),
        "armature": arm_obj.name,
        "frame": frame_value,
        "bones": _bone_names(arm_obj),
        "poses": applied,
        "keyframe_channels": len(applied) * 3,
        "outputs": exported,
    }
    return report, arm_obj


def _active_action(arm_obj):
    ad = arm_obj.animation_data
    if ad is not None and ad.action is not None:
        return ad.action
    return None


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


def _action_frame_range(arm_obj):
    action = _active_action(arm_obj)
    if action is None:
        return None
    start = None
    end = None
    for fc in _action_fcurves(action):
        for kp in fc.keyframe_points:
            fr = float(kp.co.x)
            if start is None or fr < start:
                start = fr
            if end is None or fr > end:
                end = fr
    if start is None:
        return None
    return (start, end)


def _count_keyframes(arm_obj):
    """Total keyframe points on all fcurves of the armature's active action."""
    ad = arm_obj.animation_data
    if ad is None or ad.action is None:
        return 0
    total = 0
    for fc in _action_fcurves(ad.action):
        total += len(fc.keyframe_points)
    return total


def op_anim_bake(input_file, armature_name, start, end, step, outputs=None):
    """Bake the armature animation into keyframes on every bone."""
    if not input_file:
        raise ValueError("parameter --input wajib diisi")
    import_model(input_file)
    arm_obj = find_armature(armature_name)

    action = _active_action(arm_obj)
    rng = _action_frame_range(arm_obj)
    keyframes_before = _count_keyframes(arm_obj)
    fcurves_before = len(_action_fcurves(action)) if action else 0

    if rng is not None:
        default_start, default_end = rng
    else:
        # No animation at all: bake the current (static) pose over 1 frame
        # so the operation is still honest and reports what happened.
        default_start = 1.0
        default_end = 1.0

    start_value = float(start) if start is not None else default_start
    end_value = float(end) if end is not None else default_end
    step_value = float(step) if step is not None else 1.0
    if step_value <= 0:
        raise ValueError("--step harus lebih besar dari 0, didapat %r" % step)
    if end_value < start_value:
        raise ValueError(
            "frame akhir (%r) lebih kecil dari frame awal (%r)"
            % (end_value, start_value))

    # Reset any driver/constraint dependence by sampling the evaluated
    # pose at every step frame and writing a direct keyframe per bone.
    _enter_pose_mode(arm_obj)
    baked_frames = 0
    frames = []
    frame_cursor = start_value
    while frame_cursor <= end_value + 1e-9:
        frames.append(frame_cursor)
        frame_cursor += step_value
    baked_frames = len(frames)

    scene = bpy.context.scene
    keyframes_created = 0
    for frame_value in frames:
        scene.frame_set(_frame_value(frame_value))
        for pb in arm_obj.pose.bones:
            pb.rotation_mode = "XYZ"
            pb.keyframe_insert(data_path="rotation_euler",
                               frame=frame_value)
            pb.keyframe_insert(data_path="location", frame=frame_value)
            pb.keyframe_insert(data_path="scale", frame=frame_value)
            keyframes_created += 9
    _leave_pose_mode()

    keyframes_after = _count_keyframes(arm_obj)
    exported = export_outputs(outputs) if outputs else []

    report = {
        "operation": "anim_bake",
        "input": os.path.abspath(input_file),
        "armature": arm_obj.name,
        "action": action.name if action is not None else None,
        "frame_start": start_value,
        "frame_end": end_value,
        "step": step_value,
        "frame_count": baked_frames,
        "bones_baked": len([b for b in arm_obj.pose.bones]),
        "keyframes_before": keyframes_before,
        "keyframes_after": keyframes_after,
        "keyframes_created": keyframes_created,
        "outputs": exported,
    }
    return report, arm_obj


def op_anim_retarget(source_file, target_file, armature_name, mapping_items,
                     outputs=None, step=None):
    """Copy the animation of a source armature onto a target armature.

    The source pose is sampled at every frame of the source action and
    re-applied (keyframed) onto the mapped target bones. Sampling via
    ``pose.bones[...].rotation_euler`` + ``keyframe_insert`` keeps this
    working on Blender 4.x and 5.x (no layered-action fcurve API needed).
    """
    if not source_file:
        raise ValueError("parameter --source wajib diisi")
    if not target_file:
        raise ValueError("parameter --target wajib diisi")

    import_model(source_file)
    src_arm = find_armature(armature_name)

    src_ad = src_arm.animation_data
    if src_ad is None or src_ad.action is None:
        raise ValueError(
            "armature sumber '%s' tidak punya animasi (action aktif kosong). "
            "Object yang ada: %s" % (src_arm.name, _object_summary()))
    src_action = src_ad.action
    src_action_name = src_action.name
    src_arm_name = src_arm.name
    src_bones = _bone_names(src_arm)

    src_range = _action_frame_range(src_arm)
    if src_range is None:
        raise ValueError(
            "action '%s' pada armature '%s' tidak punya keyframe."
            % (src_action_name, src_arm_name))
    src_start, src_end = src_range
    step_value = float(step) if step is not None else 1.0
    if step_value <= 0:
        raise ValueError("--step harus lebih besar dari 0, didapat %r" % step)
    sample_frames = []
    cursor = src_start
    while cursor <= src_end + 1e-9:
        sample_frames.append(cursor)
        cursor += step_value

    # Sample the source pose at every frame BEFORE the target file replaces
    # the scene: {frame: {bone: (rot_euler, loc, scale)}}
    scene = bpy.context.scene
    sampled = {}
    for frame_value in sample_frames:
        scene.frame_set(_frame_value(frame_value))
        bpy.context.view_layer.update()
        pose_snapshot = {}
        for pb in src_arm.pose.bones:
            pose_snapshot[pb.name] = (
                tuple(pb.rotation_euler),
                tuple(pb.location),
                tuple(pb.scale),
            )
        sampled[frame_value] = pose_snapshot

    # Build the mapping: explicit --map entries win; otherwise map same names.
    explicit = parse_mapping_items(mapping_items)
    mapping = {}
    unmapped_source = []
    if explicit:
        for src_name, dst_name in explicit.items():
            if src_name in src_bones:
                mapping[src_name] = dst_name
            else:
                unmapped_source.append(src_name)

    # Load the target file into the scene (source is already sampled).
    import_model(target_file)
    dst_arm = find_armature(armature_name)
    dst_bones = _bone_names(dst_arm)

    if not explicit:
        # Auto-map by identical bone names.
        for name in src_bones:
            if name in dst_bones:
                mapping[name] = name
    else:
        # drop mappings whose target bone does not exist on the target rig
        for src_name in list(mapping.keys()):
            if mapping[src_name] not in dst_bones:
                unmapped_source.append(src_name)
                mapping.pop(src_name)

    scene = bpy.context.scene
    _enter_pose_mode(dst_arm)

    keyframes_created = 0
    bones_written = 0
    for frame_value in sample_frames:
        scene.frame_set(_frame_value(frame_value))
        pose_snapshot = sampled[frame_value]
        for src_name, dst_name in mapping.items():
            values = pose_snapshot.get(src_name)
            if values is None:
                continue
            rot, loc, scl = values
            pb = dst_arm.pose.bones.get(dst_name)
            if pb is None:
                continue
            pb.rotation_mode = "XYZ"
            pb.rotation_euler = rot
            pb.location = loc
            pb.scale = scl
            pb.keyframe_insert(data_path="rotation_euler", frame=frame_value)
            pb.keyframe_insert(data_path="location", frame=frame_value)
            pb.keyframe_insert(data_path="scale", frame=frame_value)
            keyframes_created += 9
        bones_written = len(mapping)

    _leave_pose_mode()

    dst_action = _active_action(dst_arm)
    source_without_target = [b for b in src_bones if b not in mapping]
    target_without_source = [b for b in dst_bones
                             if b not in mapping.values()]
    keyframes_total = _count_keyframes(dst_arm)
    exported = export_outputs(outputs) if outputs else []

    report = {
        "operation": "anim_retarget",
        "source": os.path.abspath(source_file),
        "target": os.path.abspath(target_file),
        "armature_source": src_arm_name,
        "armature_target": dst_arm.name,
        "action_source": src_action_name,
        "action_target": dst_action.name if dst_action is not None else None,
        "mapping": dict(mapping),
        "mapped_count": len(mapping),
        "frame_start": src_start,
        "frame_end": src_end,
        "step": step_value,
        "frame_count": len(sample_frames),
        "bones_written": bones_written,
        "keyframes_created": keyframes_created,
        "keyframes_copied": keyframes_total,
        "source_bones": src_bones,
        "target_bones": dst_bones,
        "source_without_target": source_without_target,
        "target_without_source": target_without_source,
        "unmapped_source_names": unmapped_source,
        "explicit_mapping_used": bool(explicit),
        "outputs": exported,
    }
    return report, dst_arm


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
        print("[anim_model] wrote %s" % os.path.abspath(path))
    return written


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def main(argv=None):
    if bpy is None:
        raise RuntimeError("anim_model.py must run inside Blender "
                           "(blender --background --python anim_model.py -- ...)")
    args = parse_args(argv)
    operasi = (args.operasi or "pose_set").strip().lower()
    if operasi not in OPERATIONS:
        raise ValueError(
            "operasi '%s' tidak dikenal. Pilihan: %s"
            % (args.operasi, ", ".join(OPERATIONS)))

    pose_items = parse_pose_items(args.pose)

    if operasi == "pose_set":
        report, arm = op_pose_set(
            args.input_file, args.armature, pose_items, args.frame,
            outputs=args.output)
    elif operasi == "anim_bake":
        report, arm = op_anim_bake(
            args.input_file, args.armature, args.start, args.end, args.step,
            outputs=args.output)
    else:
        report, arm = op_anim_retarget(
            args.source, args.target, args.armature, args.map,
            outputs=args.output, step=args.step)

    if operasi == "pose_set":
        print("[anim_model] pose_set armature=%s frame=%s poses=%d"
              % (report["armature"], report["frame"], len(report["poses"])))
    elif operasi == "anim_bake":
        print("[anim_model] anim_bake armature=%s frames=%d "
              "keyframes=%d bones=%d"
              % (report["armature"], report["frame_count"],
                 report["keyframes_after"], report["bones_baked"]))
    else:
        print("[anim_model] anim_retarget target=%s mapped=%d "
              "keyframes=%d source_without_target=%s"
              % (report["armature_target"], report["mapped_count"],
                 report["keyframes_copied"],
                 ",".join(report["source_without_target"])))
    emit({"ok": True, "report": report})
    return arm


if __name__ == "__main__":
    try:
        main()
    except Exception as _exc:  # noqa: BLE001 - always emit a clear message
        emit({"ok": False, "error_type": type(_exc).__name__,
              "error": str(_exc)})
        sys.exit(1)
