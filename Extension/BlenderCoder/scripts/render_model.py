"""render_model.py -- headless preview + turntable render for BlenderCoder.

Operasi:
    render_preview : 1 gambar PNG dari file model (.fbx/.glb/.obj/.blend)
    turntable      : rangkaian PNG model berputar 360 derajat

Argumen:
    --operasi      render_preview | turntable
    --input        file model masuk
    --output       render_preview: path PNG; turntable: folder keluaran
    --resolusi     "512" atau "800x600" (lebar x tinggi)
    --sudut        depan|samping|atas|isometrik|belakang (render_preview)
    --transparan   ya|tidak (latar transparan)
    --frames       jumlah frame turntable (default 8)

Kamera + lampu dibuat otomatis; model diposisikan agar utuh di frame.
"""

import json
import math
import os
import sys

import bpy
from mathutils import Vector

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

SUPPORTED_FORMATS = (".fbx", ".obj", ".gltf", ".glb", ".blend")

# arah kamera (dari model menuju kamera)
VIEW_DIRS = {
    "depan": (0.0, -1.0, 0.15),
    "belakang": (0.0, 1.0, 0.15),
    "samping": (1.0, 0.0, 0.15),
    "atas": (0.0, -0.001, 1.0),
    "isometrik": (1.0, -1.0, 0.8),
}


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


def _round(values, digits=4):
    return [round(float(v), digits) for v in values]


def parse_kv(argv):
    """Parse gaya '--key value' menjadi dict sederhana."""
    out = {}
    i = 0
    while i < len(argv):
        token = argv[i]
        if token.startswith("--"):
            key = token[2:].replace("-", "_")
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                out[key] = argv[i + 1]
                i += 2
            else:
                out[key] = "ya"
                i += 1
        else:
            i += 1
    return out


def parse_bool(text, default=True):
    if text is None:
        return default
    raw = str(text).strip().lower()
    if raw in ("1", "true", "ya", "y", "yes", "on"):
        return True
    if raw in ("0", "false", "tidak", "no", "n", "off", ""):
        return False
    raise ValueError("nilai boolean tidak dikenal: %r" % (text,))


def parse_resolution(text):
    if text is None or str(text).strip() == "":
        return 512, 512
    raw = str(text).strip().lower().replace(" ", "")
    if "x" in raw:
        a, b = raw.split("x", 1)
        return max(int(a), 1), max(int(b), 1)
    n = max(int(raw), 1)
    return n, n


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
        raise ValueError("Format '%s' tidak didukung" % ext)


def mesh_bounds(mesh_objects):
    bmin = None
    bmax = None
    for obj in mesh_objects:
        for corner in obj.bound_box:
            p = obj.matrix_world @ Vector(corner)
            vals = [p.x, p.y, p.z]
            if bmin is None:
                bmin = list(vals)
                bmax = list(vals)
            else:
                bmin = [min(bmin[i], vals[i]) for i in range(3)]
                bmax = [max(bmax[i], vals[i]) for i in range(3)]
    return bmin, bmax


def _add_light(scene, name, kind, location, energy, color=(1, 1, 1),
               size=3.0):
    data = bpy.data.lights.new(name, kind)
    data.energy = energy
    data.color = color
    if kind == "AREA":
        data.size = size
    obj = bpy.data.objects.new(name, data)
    scene.collection.objects.link(obj)
    obj.location = location
    direction = -Vector(location).normalized()
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    return obj


def _pick_engine(scene):
    """Coba EEVEE (dengan lampu); fallback Workbench bila tak tersedia."""
    try:
        items = scene.render.bl_rna.properties["engine"].enum_items
        available = [it.identifier for it in items]
    except Exception:
        available = []
    for name in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"):
        if not available or name in available:
            try:
                scene.render.engine = name
                return name
            except Exception:
                continue
    scene.render.engine = "BLENDER_WORKBENCH"
    return "BLENDER_WORKBENCH"


def _setup_scene(scene, res_x, res_y, transparent):
    scene.render.resolution_x = res_x
    scene.render.resolution_y = res_y
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = bool(transparent)
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA" if transparent else "RGB"
    engine = _pick_engine(scene)
    if engine == "BLENDER_WORKBENCH":
        shading = scene.display.shading
        shading.light = "STUDIO"
        shading.show_shadows = True
        shading.show_cavity = True
        shading.show_specular_highlight = True
        shading.color_type = "MATERIAL"
    else:
        try:
            scene.eevee.taa_render_samples = 16
        except Exception:
            pass
    # world background
    if scene.world is None:
        scene.world = bpy.data.worlds.new("BC_World")
    world = scene.world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg is not None:
        bg.inputs[0].default_value = (0.55, 0.6, 0.68, 1.0) if transparent \
            else (0.18, 0.19, 0.21, 1.0)
        bg.inputs[1].default_value = 1.0 if not transparent else 0.6
    return engine


def _sync_viewport_colors(mesh_objects):
    for obj in mesh_objects:
        for slot in obj.material_slots:
            mat = slot.material
            if mat is None or mat.node_tree is None:
                continue
            for node in mat.node_tree.nodes:
                if node.type != "BSDF_PRINCIPLED":
                    continue
                socket = node.inputs.get("Base Color")
                if socket is None or socket.is_linked:
                    continue
                r, g, b, a = (tuple(socket.default_value) + (1.0,))[:4]
                mat.diffuse_color = (r, g, b, a)


def _camera_basis(direction):
    """Kembalikan (dir_from_model, right, up, forward_look)."""
    d = Vector(direction)
    if d.length < 1e-6:
        d = Vector((1.0, -1.0, 0.8))
    d.normalize()
    forward = -d  # arah pandang kamera (menuju model)
    up_world = Vector((0.0, 0.0, 1.0))
    if abs(forward.dot(up_world)) > 0.999:
        up_world = Vector((0.0, 1.0, 0.0))
    right = forward.cross(up_world).normalized()
    up = right.cross(forward).normalized()
    return d, right, up, forward


def _fit_distance(corners, center, direction, res_x, res_y, lens, margin=1.12):
    """Hitung jarak kamera agar semua sudut bbox masuk frame (perspektif)."""
    d, right, up, _ = _camera_basis(direction)
    sensor = 36.0
    if res_x >= res_y:
        tan_w = (sensor / 2.0) / lens
        tan_h = tan_w * (res_y / float(res_x))
    else:
        tan_h = (sensor / 2.0) / lens
        tan_w = tan_h * (res_x / float(res_y))
    dist = 1e-4
    for p in corners:
        rel = Vector(p) - Vector(center)
        s = rel.dot(d)          # komponen searah kamera
        a = abs(rel.dot(right))
        b = abs(rel.dot(up))
        dist = max(dist, s + (a * margin) / max(tan_w, 1e-6))
        dist = max(dist, s + (b * margin) / max(tan_h, 1e-6))
    return dist


def _make_camera(scene, center, direction, corners, res_x, res_y, lens=50.0,
                 margin=1.12):
    d, right, up, forward = _camera_basis(direction)
    dist = _fit_distance(corners, center, direction, res_x, res_y, lens,
                         margin)
    cam_data = bpy.data.cameras.new("BC_Cam")
    cam_data.lens = lens
    cam_data.clip_start = max(dist * 0.001, 1e-4)
    cam_data.clip_end = dist * 10.0 + 100.0
    cam = bpy.data.objects.new("BC_Cam", cam_data)
    scene.collection.objects.link(cam)
    cam.location = Vector(center) + d * dist
    cam.rotation_euler = forward.to_track_quat("-Z", "Y").to_euler()
    scene.camera = cam
    bpy.context.view_layer.update()
    return cam, dist


def _make_lights(scene, center, radius):
    r = max(radius, 0.5)
    center = Vector(center)
    lights = []
    key_pos = center + Vector((r * 2.2, -r * 2.4, r * 2.4))
    fill_pos = center + Vector((-r * 2.4, -r * 1.6, r * 0.8))
    rim_pos = center + Vector((0.0, r * 2.6, r * 2.0))
    lights.append(_add_light(scene, "BC_Key", "SUN", key_pos, 3.5,
                             size=r * 2))
    lights.append(_add_light(scene, "BC_Fill", "AREA", fill_pos, 220.0 * r * r,
                             color=(0.85, 0.9, 1.0), size=r * 2.5))
    lights.append(_add_light(scene, "BC_Rim", "AREA", rim_pos, 160.0 * r * r,
                             color=(1.0, 0.95, 0.85), size=r * 2.0))
    # arahkan lampu ke pusat model
    for light in lights:
        direction = center - light.location
        if direction.length > 1e-6:
            light.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    return lights


def _load_model(path):
    ext = os.path.splitext(path)[1].lower()
    if ext not in SUPPORTED_FORMATS:
        raise ValueError(
            "Format '%s' tidak didukung. Didukung: %s"
            % (ext or "(tanpa ekstensi)", ", ".join(SUPPORTED_FORMATS)))
    load_file(path, ext)
    scene = bpy.context.scene
    mesh_objects = [o for o in scene.objects if o.type == "MESH"]
    if not mesh_objects:
        mesh_objects = [o for o in bpy.data.objects if o.type == "MESH"]
    if not mesh_objects:
        raise ValueError("File tidak berisi mesh apa pun untuk dirender.")
    for obj in bpy.data.objects:
        if obj.type not in ("MESH",):
            obj.hide_render = True
    bpy.context.view_layer.update()
    return scene, mesh_objects


def _prepare_geometry(mesh_objects):
    bmin, bmax = mesh_bounds(mesh_objects)
    center = [(bmin[i] + bmax[i]) / 2.0 for i in range(3)]
    size = [bmax[i] - bmin[i] for i in range(3)]
    corners = []
    for x in (bmin[0], bmax[0]):
        for y in (bmin[1], bmax[1]):
            for z in (bmin[2], bmax[2]):
                corners.append((x, y, z))
    radius = max(max(size) * 0.5, 1e-4)
    return bmin, bmax, size, center, corners, radius


def render_preview(path, output, res_x, res_y, sudut, transparent):
    scene, mesh_objects = _load_model(path)
    bmin, bmax, size, center, corners, radius = _prepare_geometry(mesh_objects)

    direction = VIEW_DIRS.get(str(sudut or "isometrik").strip().lower())
    if direction is None:
        raise ValueError(
            "sudut '%s' tidak dikenal. Pilihan: %s"
            % (sudut, ", ".join(VIEW_DIRS.keys())))

    engine = _setup_scene(scene, res_x, res_y, transparent)
    _sync_viewport_colors(mesh_objects)
    _make_lights(scene, center, radius)
    cam, dist = _make_camera(scene, center, direction, corners, res_x, res_y)

    # matikan objek kamera/lampu lama supaya tak mengganggu
    for obj in list(bpy.data.objects):
        if obj.name not in [o.name for o in mesh_objects] \
                and obj.type in ("CAMERA", "LIGHT") \
                and obj is not cam \
                and not obj.name.startswith("BC_"):
            obj.hide_render = True

    out_abs = os.path.abspath(os.path.expanduser(str(output)))
    folder = os.path.dirname(out_abs)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder, exist_ok=True)
    scene.render.filepath = out_abs
    bpy.ops.render.render(write_still=True)

    size_bytes = os.path.getsize(out_abs) if os.path.isfile(out_abs) else 0
    width = height = 0
    if os.path.isfile(out_abs):
        try:
            img = bpy.data.images.load(out_abs, check_existing=False)
            width, height = int(img.size[0]), int(img.size[1])
            bpy.data.images.remove(img)
        except Exception:
            pass
    report = {
        "operation": "render_preview",
        "file": os.path.abspath(path),
        "output": out_abs,
        "exists": os.path.isfile(out_abs),
        "bytes": size_bytes,
        "width": width,
        "height": height,
        "resolusi": [res_x, res_y],
        "sudut": str(sudut).strip().lower(),
        "transparan": bool(transparent),
        "engine": engine,
        "camera_distance": round(dist, 4),
        "bbox": {
            "min": _round(bmin),
            "max": _round(bmax),
            "size": _round(size),
        },
        "mesh_objects": [o.name for o in mesh_objects],
    }
    print("[render_preview] %s -> %s (%dx%d, %d bytes)"
          % (path, out_abs, width, height, size_bytes))
    return report


def render_turntable(path, output_dir, res_x, res_y, frames, transparent):
    scene, mesh_objects = _load_model(path)
    bmin, bmax, size, center, corners, radius = _prepare_geometry(mesh_objects)

    engine = _setup_scene(scene, res_x, res_y, transparent)
    _sync_viewport_colors(mesh_objects)
    _make_lights(scene, center, radius)

    # kamera isometrik tetap; model diputar lewat pivot
    direction = VIEW_DIRS["isometrik"]
    cam, dist = _make_camera(scene, center, direction, corners, res_x, res_y)

    for obj in list(bpy.data.objects):
        if obj.type in ("CAMERA", "LIGHT") and obj is not cam \
                and not obj.name.startswith("BC_"):
            obj.hide_render = True

    out_dir = os.path.abspath(os.path.expanduser(str(output_dir)))
    os.makedirs(out_dir, exist_ok=True)

    total = max(int(frames), 1)
    pivot = bpy.data.objects.new("BC_Turntable", None)
    scene.collection.objects.link(pivot)
    pivot.location = Vector(center)
    for obj in mesh_objects:
        if obj.parent is None:
            obj.parent = pivot
            obj.matrix_parent_inverse = pivot.matrix_world.inverted()

    images = []
    for index in range(total):
        angle = 360.0 * index / total
        pivot.rotation_euler = (0.0, 0.0, math.radians(angle))
        bpy.context.view_layer.update()
        out_path = os.path.join(out_dir, "frame_%03d.png" % (index + 1))
        scene.render.filepath = out_path
        bpy.ops.render.render(write_still=True)
        size_bytes = os.path.getsize(out_path) if os.path.isfile(out_path) else 0
        images.append({
            "frame": index + 1,
            "angle": round(angle, 2),
            "file": out_path,
            "name": os.path.basename(out_path),
            "bytes": size_bytes,
            "exists": os.path.isfile(out_path),
        })

    report = {
        "operation": "turntable",
        "file": os.path.abspath(path),
        "output_dir": out_dir,
        "frames": total,
        "frame_count": len(images),
        "resolusi": [res_x, res_y],
        "transparan": bool(transparent),
        "engine": engine,
        "camera_distance": round(dist, 4),
        "images": images,
        "bbox": {
            "min": _round(bmin),
            "max": _round(bmax),
            "size": _round(size),
        },
    }
    print("[turntable] %s -> %s frames=%d" % (path, out_dir, len(images)))
    return report


def main():
    args = parse_kv(_take_argv())
    operasi = str(args.get("operasi") or "render_preview").strip().lower()
    path = str(args.get("input") or "").strip()
    if not path:
        raise ValueError("--input (file model) wajib diisi")
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isfile(path):
        raise ValueError("file input tidak ditemukan: %s" % path)
    res_x, res_y = parse_resolution(args.get("resolusi"))
    transparent = parse_bool(args.get("transparan"), True)
    output = str(args.get("output") or "").strip()
    if not output:
        raise ValueError("--output wajib diisi")

    if operasi == "turntable":
        try:
            frames = int(args.get("frames") or 8)
        except (TypeError, ValueError):
            frames = 8
        if frames <= 0:
            frames = 8
        return render_turntable(path, output, res_x, res_y, frames, transparent)
    sudut = args.get("sudut") or "isometrik"
    return render_preview(path, output, res_x, res_y, sudut, transparent)


try:
    emit({"ok": True, "report": main()})
except Exception as exc:  # noqa: BLE001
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
