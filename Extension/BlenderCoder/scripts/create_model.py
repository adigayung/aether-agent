"""create_model.py -- primitive modeling operations for BlenderCoder.

Scope: CREATE_PRIMITIVE + CREATE_BUILDING (plus boolean_cut,
modifier_set, import).

Supported primitive kinds (``jenis``):
    balok    -> cube / box
    silinder -> cylinder
    bola     -> UV sphere
    kerucut  -> cone
    papan    -> thin flat board (very flat box)
    tiang    -> tall thin post (tall box)

Parameters (all optional except --jenis):
    --jenis      balok|silinder|bola|kerucut|papan|tiang
    --ukuran     "X,Y,Z"  (or a single number applied to all axes)
    --posisi     "X,Y,Z"
    --rotasi     "RX,RY,RZ" in degrees
    --nama       object name (default: derived from jenis)
    --warna      material color as "R,G,B" (0..1) or "#RRGGBB"
    --output     output file path; extension decides the exporter:
                 .blend  -> save_mainfile
                 .fbx    -> export_scene.fbx
                 .glb    -> export_scene.gltf (GLB)
                 (multiple --output values are allowed)

Usage (headless):
    blender --background --python create_model.py -- --jenis balok --ukuran 2,1,1

Notes:
    * Blender passes script arguments after a bare ``--`` token; everything
      before it belongs to Blender itself. We parse only what comes after.
    * Geometry is created with bpy.ops primitives so the resulting object is a
      normal editable mesh (no ops when a primitive is not available).
"""

import os
import sys
import math
import argparse
import json

try:
    import bpy
except ImportError:  # allows `python create_model.py --help` outside Blender
    bpy = None

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

MODIFIER_KINDS = ("bevel", "mirror", "array", "solidify", "subdivision")

# ---------------------------------------------------------------------------
# (import panduan ditambahkan di bawah)
# ---------------------------------------------------------------------------


def emit(payload):
    """Print a JSON report between markers so the service can parse it."""
    sys.stdout.write("\n" + JSON_BEGIN + "\n")
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.write(JSON_END + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------------------
# argument parsing
# ---------------------------------------------------------------------------

KINDS = ("balok", "silinder", "bola", "kerucut", "papan", "tiang")

# building kinds for create_building
BUILDING_KINDS = ("rumah", "warung")

# per-kind appearance defaults: wall, roof, floor
BUILDING_COLORS = {
    "rumah": ((0.85, 0.82, 0.75), (0.45, 0.20, 0.15), (0.55, 0.52, 0.48)),
    "warung": ((0.78, 0.68, 0.50), (0.55, 0.30, 0.15), (0.50, 0.47, 0.42)),
}

BUILDING_DEFAULT_WALL_HEIGHT = {"rumah": 2.8, "warung": 2.6}

SIDES = ("x-", "x+", "y-", "y+")

# default size per kind (X, Y, Z) in Blender units
DEFAULT_SIZES = {
    "balok": (2.0, 2.0, 2.0),
    "silinder": (1.0, 1.0, 2.0),
    "bola": (1.0, 1.0, 1.0),
    "kerucut": (1.0, 1.0, 2.0),
    "papan": (4.0, 0.2, 3.0),
    "tiang": (0.4, 0.4, 4.0),
}


def _argv_after_separator(argv):
    """Return the script-level arguments (those after a bare '--')."""
    if "--" in argv:
        return argv[argv.index("--") + 1:]
    return []


def _parse_vec3(text, default):
    """Parse "1,2,3" / "1 2 3" / "1" into a 3-tuple of floats."""
    if text is None:
        return tuple(float(v) for v in default)
    raw = str(text).replace(" ", ",")
    parts = [p for p in raw.split(",") if p.strip() != ""]
    if not parts:
        return tuple(float(v) for v in default)
    try:
        values = [float(p) for p in parts]
    except ValueError:
        raise ValueError("not a number list: %r" % (text,))
    if len(values) == 1:
        values = values * 3
    if len(values) == 2:
        values = [values[0], values[1], values[1]]
    if len(values) != 3:
        raise ValueError("expected 1, 2 or 3 numbers, got %r" % (text,))
    return (values[0], values[1], values[2])


def _parse_bool(text, default=True):
    """Parse ya/tidak, true/false, 1/0 into a bool."""
    if text is None:
        return default
    raw = str(text).strip().lower()
    if raw in ("1", "true", "ya", "y", "yes", "on"):
        return True
    if raw in ("0", "false", "tidak", "no", "n", "off", ""):
        return False
    raise ValueError("bad boolean value: %r (use ya|tidak)" % (text,))


def _parse_opening(text, kind_label, default_z=None):
    """Parse 'SISI:LEBAR:TINGGI:POSISI[:Z]' into a dict of floats/strings.

    SISI   : x- | x+ | y- | y+  (sisi mana lubang itu berada)
    LEBAR  : lebar lubang sepanjang sisi (meter)
    TINGGI : tinggi lubang (meter)
    POSISI : titik tengah lubang sepanjang sisi itu; '' atau 'tengah' = tengah
    Z      : (opsional) tinggi ambang bawah lubang; default 0.0 utk pintu
    """
    if text is None:
        return None
    parts = [p.strip() for p in str(text).split(":")]
    if len(parts) < 3:
        raise ValueError(
            "%s: expected 'SISI:LEBAR:TINGGI:POSISI[:Z]', got %r"
            % (kind_label, text))
    while len(parts) < 5:
        parts.append("")
    side = parts[0].strip().lower()
    if side not in SIDES:
        raise ValueError("%s: unknown SISI %r (expected one of %s)"
                         % (kind_label, side, ", ".join(SIDES)))
    try:
        width = float(parts[1])
        height = float(parts[2])
        pos_text = parts[3].strip().lower()
        center = None if pos_text in ("", "tengah", "center", "c") \
            else float(parts[3])
        z_text = parts[4].strip()
        z = float(z_text) if z_text != "" else float(default_z or 0.0)
    except ValueError:
        raise ValueError("%s: bad number in %r" % (kind_label, text))
    return {
        "side": side,
        "width": abs(width),
        "height": abs(height),
        "center": center,
        "z": z,
    }


def _parse_color(text):
    """Parse "R,G,B" (0..1 or 0..255) or "#RRGGBB" into an (r,g,b) 0..1 tuple."""
    if text is None:
        return (0.8, 0.8, 0.8)
    raw = str(text).strip()
    if raw.startswith("#"):
        hexpart = raw[1:]
        if len(hexpart) == 3:
            hexpart = "".join(c * 2 for c in hexpart)
        if len(hexpart) != 6:
            raise ValueError("bad hex color: %r" % (text,))
        return tuple(int(hexpart[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    parts = [p for p in raw.replace(" ", ",").split(",") if p.strip() != ""]
    if not parts:
        return (0.8, 0.8, 0.8)
    try:
        values = [float(p) for p in parts]
    except ValueError:
        raise ValueError("bad color: %r" % (text,))
    if len(values) == 1:
        values = values * 3
    if len(values) != 3:
        raise ValueError("expected 3 color components, got %r" % (text,))
    if max(values) > 1.0:  # 0..255 input
        values = [v / 255.0 for v in values]
    return (values[0], values[1], values[2])


def build_parser():
    p = argparse.ArgumentParser(
        prog="create_model.py",
        description="Create a single primitive object in Blender.",
    )
    p.add_argument("--jenis", default="balok",
                   help="primitive kind: " + "|".join(KINDS))
    p.add_argument("--ukuran", default=None,
                   help='"X,Y,Z" size of the primitive (single number = uniform)')
    p.add_argument("--posisi", default="0,0,0",
                   help='"X,Y,Z" location in Blender units')
    p.add_argument("--rotasi", default="0,0,0",
                   help='"RX,RY,RZ" rotation in degrees')
    p.add_argument("--nama", default=None,
                   help="object name (default: jenis)")
    p.add_argument("--warna", default=None,
                   help='material color "R,G,B" (0..1) or "#RRGGBB"')
    p.add_argument("--output", action="append", default=None,
                   help="output file (.blend/.fbx/.glb); may be repeated")
    p.add_argument("--segments", type=int, default=32,
                   help="segment count for round primitives (default 32)")

    # ---- create_building -------------------------------------------------
    p.add_argument("--operasi", default=None,
                   help="opsional: 'create_primitive' (default) atau "
                        "'create_building' (alternatif dari --bangunan)")
    p.add_argument("--bangunan", default=None,
                   help="jenis bangunan: " + "|".join(BUILDING_KINDS) +
                        " (kehadiran flag ini memilih operasi create_building)")
    p.add_argument("--lebar", type=float, default=None,
                   help="UKURAN bangunan sepanjang sumbu X (default 4.0)")
    p.add_argument("--panjang", type=float, default=None,
                   help="UKURAN bangunan sepanjang sumbu Y (default 3.0)")
    p.add_argument("--tinggi-tembok", dest="tinggi_tembok", type=float,
                   default=None,
                   help="tinggi tembok (default 2.6 untuk warung, 2.8 rumah)")
    p.add_argument("--tebal-tembok", dest="tebal_tembok", type=float,
                   default=None, help="tebal tembok (default 0.15)")
    p.add_argument("--tebal-lantai", dest="tebal_lantai", type=float,
                   default=None, help="tebal lantai (default 0.1)")
    p.add_argument("--ada-atap", dest="ada_atap", default="ya",
                   help="ya|tidak -> bikin atap atau tidak (default ya)")
    p.add_argument("--bentuk-atap", dest="bentuk_atap", default=None,
                   help="pelana|datar (default pelana)")
    p.add_argument("--tinggi-atap", dest="tinggi_atap", type=float,
                   default=None, help="tinggi atap / overstek puncak "
                                       "(default lebar*0.25)")
    p.add_argument("--overstek", type=float, default=None,
                   help="overstek atap keluar dari tembok (default 0.3)")
    p.add_argument("--pintu", default=None, action="append", type=str,
                   help="lubang pintu 'SISI:LEBAR:TINGGI:POSISI' "
                        "(sisi = x-|x+|y-|y+, posisi = titik tengah sepanjang "
                        "sisi itu; kosongkan untuk tengah). Boleh diulang.")
    p.add_argument("--jendela", default=None, action="append", type=str,
                   help="lubang jendela 'SISI:LEBAR:TINGGI:POSISI[:Z]' "
                        "(Z opsional, default tinggi ambang 1.0). "
                        "Boleh diulang.")
    p.add_argument("--warna-tembok", dest="warna_tembok", default=None,
                   help="warna tembok (default mengikuti jenis bangunan)")
    p.add_argument("--warna-atap", dest="warna_atap", default=None,
                   help="warna atap (default mengikuti jenis bangunan)")
    p.add_argument("--warna-lantai", dest="warna_lantai", default=None,
                   help="warna lantai (default mengikuti jenis bangunan)")

    # ---- boolean_cut / modifier_set -------------------------------------
    p.add_argument("--input", dest="input_file", default=None,
                   help="file model masuk (.blend/.fbx/.glb/.obj) untuk "
                        "boolean_cut / modifier_set / import")
    p.add_argument("--skala", type=float, default=None,
                   help="opsional: faktor skala untuk operasi import "
                        "(default 1.0 = tidak diubah)")
    p.add_argument("--modifier", default=None,
                   help="jenis modifier: " + "|".join(MODIFIER_KINDS))
    p.add_argument("--apply", default="ya",
                   help="ya|tidak: apply modifier ke mesh (default ya). "
                        "apply=tidak hanya boleh output .blend")
    p.add_argument("--bevel-width", dest="bevel_width", type=float,
                   default=None, help="lebar bevel (meter, default 0.02)")
    p.add_argument("--bevel-segments", dest="bevel_segments", type=int,
                   default=None, help="segmen bevel (default 2)")
    p.add_argument("--mirror-axis", dest="mirror_axis", default=None,
                   help="sumbu mirror: x, y, z, atau 'x,z' (default x)")
    p.add_argument("--array-count", dest="array_count", type=int,
                   default=None, help="jumlah copy array (default 2)")
    p.add_argument("--array-offset", dest="array_offset", default=None,
                   help='offset tetap antar copy "X,Y,Z" (meter)')
    p.add_argument("--solidify-thickness", dest="solidify_thickness",
                   type=float, default=None,
                   help="tebal solidify (meter, default 0.05)")
    p.add_argument("--solidify-offset", dest="solidify_offset", type=float,
                   default=None, help="offset solidify -1..1 (default -1)")
    p.add_argument("--subdiv-levels", dest="subdiv_levels", type=int,
                   default=None, help="level subdivision (default 2)")
    return p


def parse_args(argv=None):
    if argv is None:
        argv = _argv_after_separator(sys.argv[1:])
    return build_parser().parse_args(argv)


# ---------------------------------------------------------------------------
# scene helpers
# ---------------------------------------------------------------------------

def reset_scene():
    """Remove all objects so the output contains only what we create."""
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    for block in (bpy.data.meshes, bpy.data.materials):
        for item in list(block):
            if item.users == 0:
                block.remove(item)


def ensure_material(name, color):
    """Create (or reuse) a simple Principled material with the given color."""
    mat = bpy.data.materials.get(name)
    if mat is None:
        mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF") if mat.node_tree else None
    if bsdf is not None:
        rgba = (color[0], color[1], color[2], 1.0)
        # Blender 4.x uses "Base Color", 3.x uses the same socket name.
        socket = bsdf.inputs.get("Base Color")
        if socket is not None:
            socket.default_value = rgba
    mat.diffuse_color = (color[0], color[1], color[2], 1.0)
    return mat


def _assign_material(obj, mat):
    if obj.data is not None and hasattr(obj.data, "materials"):
        obj.data.materials.clear()
        obj.data.materials.append(mat)


def _apply_rotation(obj, rot_deg):
    obj.rotation_mode = "XYZ"
    obj.rotation_euler = (
        math.radians(rot_deg[0]),
        math.radians(rot_deg[1]),
        math.radians(rot_deg[2]),
    )


def _ensure_uv_map(obj):
    """Give a mesh object a simple UV layer (smart/cube projection).

    Best effort: kalau unwrap gagal, layer "UVMap" tetap dibuat sehingga
    exporter tidak error dan Unity tetap menerima UV kosong-aman.
    """
    if bpy is None or obj is None or obj.type != "MESH":
        return
    mesh = obj.data
    if mesh is None or len(mesh.polygons) == 0:
        return

    prev_active = getattr(bpy.context.view_layer.objects, "active", None)
    prev_selected = [o for o in bpy.context.view_layer.objects
                     if o.select_get()]

    try:
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        try:
            bpy.ops.uv.smart_project(
                angle_limit=math.radians(66.0), island_margin=0.003)
        except TypeError:
            bpy.ops.uv.smart_project(island_margin=0.003)
        bpy.ops.object.mode_set(mode="OBJECT")
    except Exception as exc:  # noqa: BLE001 - unwrap best effort saja
        print("[create_model] UV smart_project gagal pada %r (%s); "
              "fallback cube_project" % (obj.name, exc))
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
        except Exception:  # noqa: BLE001
            pass
        try:
            if not mesh.uv_layers:
                mesh.uv_layers.new(name="UVMap")
            bpy.ops.object.select_all(action="DESELECT")
            bpy.context.view_layer.objects.active = obj
            obj.select_set(True)
            bpy.ops.object.mode_set(mode="EDIT")
            bpy.ops.mesh.select_all(action="SELECT")
            try:
                bpy.ops.uv.cube_project(cube_size=1.0, correct_aspect=True)
            except TypeError:
                bpy.ops.uv.cube_project()
            bpy.ops.object.mode_set(mode="OBJECT")
        except Exception as exc2:  # noqa: BLE001
            print("[create_model] UV cube_project juga gagal pada %r: %s"
                  % (obj.name, exc2))
            try:
                bpy.ops.object.mode_set(mode="OBJECT")
            except Exception:  # noqa: BLE001
                pass
            if not mesh.uv_layers:
                mesh.uv_layers.new(name="UVMap")

    # restore selection/active sebelumnya biar tidak mengejutkan caller
    try:
        bpy.ops.object.select_all(action="DESELECT")
        for o in prev_selected:
            try:
                o.select_set(True)
            except Exception:  # noqa: BLE001
                pass
        if prev_active is not None:
            bpy.context.view_layer.objects.active = prev_active
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# primitive creation
# ---------------------------------------------------------------------------

def create_primitive(jenis="balok", ukuran=None, posisi=(0.0, 0.0, 0.0),
                     rotasi=(0.0, 0.0, 0.0), nama=None, warna=None,
                     segments=32):
    """Create one primitive and return the created object.

    jenis   : balok | silinder | bola | kerucut | papan | tiang
    ukuran  : (x, y, z) full dimensions in Blender units
    posisi  : (x, y, z) location
    rotasi  : (rx, ry, rz) degrees
    nama    : object name (default: jenis)
    warna   : (r, g, b) in 0..1
    """
    kind = str(jenis or "balok").strip().lower()
    if kind not in KINDS:
        raise ValueError("unknown jenis %r (expected one of %s)"
                         % (jenis, ", ".join(KINDS)))

    size = ukuran if ukuran is not None else DEFAULT_SIZES[kind]
    size = tuple(float(v) for v in size)
    sx, sy, sz = (max(size[0], 1e-6), max(size[1], 1e-6), max(size[2], 1e-6))
    loc = tuple(float(v) for v in posisi)
    obj_name = nama or kind

    if kind in ("balok", "papan", "tiang"):
        # cube primitive with scale -> exact box dimensions
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=loc)
        obj = bpy.context.active_object
        obj.scale = (sx, sy, sz)
        # bake the scale so the mesh has real dimensions (export friendly)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    elif kind == "silinder":
        radius = max(sx, sy) / 2.0
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=max(int(segments), 3),
            radius=radius,
            depth=sz,
            location=loc,
        )
        obj = bpy.context.active_object
        obj.scale = (sx / (2.0 * radius), sy / (2.0 * radius), 1.0)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    elif kind == "bola":
        bpy.ops.mesh.primitive_uv_sphere_add(
            segments=max(int(segments), 3),
            ring_count=max(int(segments) // 2, 2),
            radius=0.5,
            location=loc,
        )
        obj = bpy.context.active_object
        obj.scale = (sx, sy, sz)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    elif kind == "kerucut":
        radius = max(sx, sy) / 2.0
        bpy.ops.mesh.primitive_cone_add(
            vertices=max(int(segments), 3),
            radius1=radius,
            radius2=0.0,
            depth=sz,
            location=loc,
        )
        obj = bpy.context.active_object
        obj.scale = (sx / (2.0 * radius), sy / (2.0 * radius), 1.0)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    else:  # pragma: no cover - guarded above
        raise ValueError("unsupported jenis %r" % (jenis,))

    obj.name = obj_name
    if obj.data is not None:
        obj.data.name = obj_name + "_mesh"

    _apply_rotation(obj, rotasi)

    color = tuple(warna) if warna is not None else (0.8, 0.8, 0.8)
    mat = ensure_material("MAT_" + obj_name, color)
    _assign_material(obj, mat)

    _ensure_uv_map(obj)
    return obj


# ---------------------------------------------------------------------------
# building creation (create_building)
# ---------------------------------------------------------------------------

def _make_box(name, size, center, warna, mat_prefix=None):
    """Create a plain box mesh object with exact dimensions (no ops needed)."""
    import bmesh

    sx, sy, sz = (max(float(v), 1e-6) for v in size)
    mesh = bpy.data.meshes.new(name + "_mesh")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    for v in bm.verts:
        v.co.x *= sx
        v.co.y *= sy
        v.co.z *= sz
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    obj.location = (float(center[0]), float(center[1]), float(center[2]))

    mat = ensure_material("MAT_" + (mat_prefix or name), warna)
    _assign_material(obj, mat)
    _ensure_uv_map(obj)
    return obj


def _side_frame(side, lebar, panjang):
    """Return (origin, along-axis unit vec, inward normal, side length).

    Positons are expressed in world space. The 'along' axis is the axis the
    side runs on; the wall plane sits at the given offset.
    """
    if side == "y-":
        return {"axis": "x", "len": lebar, "fixed_len": panjang,
                "fixed": -(panjang / 2.0), "outward": -1.0, "plane": "y"}
    if side == "y+":
        return {"axis": "x", "len": lebar, "fixed_len": panjang,
                "fixed": (panjang / 2.0), "outward": 1.0, "plane": "y"}
    if side == "x-":
        return {"axis": "y", "len": panjang, "fixed_len": lebar,
                "fixed": -(lebar / 2.0), "outward": -1.0, "plane": "x"}
    if side == "x+":
        return {"axis": "y", "len": panjang, "fixed_len": lebar,
                "fixed": (lebar / 2.0), "outward": 1.0, "plane": "x"}
    raise ValueError("unknown side %r" % (side,))


def _subtract_rects(full, holes):
    """Split a 2D rect into solid sub-rects with rectangular holes removed.

    full  : (u0, u1, v0, v1)
    holes : list of (hu0, hu1, hv0, hv1), clipped to full
    Returns list of (u0, u1, v0, v1) covering full minus holes (exact, non
    overlapping). Implemented as a grid decomposition so the result has no
    T-junction gaps.
    """
    u0, u1, v0, v1 = full
    clipped = []
    for h in holes:
        hu0, hu1, hv0, hv1 = h
        hu0 = max(hu0, u0)
        hu1 = min(hu1, u1)
        hv0 = max(hv0, v0)
        hv1 = min(hv1, v1)
        if hu1 - hu0 > 1e-6 and hv1 - hv0 > 1e-6:
            clipped.append((hu0, hu1, hv0, hv1))

    us = sorted({round(u0, 6), round(u1, 6)} |
                {round(c[0], 6) for c in clipped} |
                {round(c[1], 6) for c in clipped})
    vs = sorted({round(v0, 6), round(v1, 6)} |
                {round(c[2], 6) for c in clipped} |
                {round(c[3], 6) for c in clipped})

    rects = []
    for i in range(len(us) - 1):
        for j in range(len(vs) - 1):
            cu0, cu1 = us[i], us[i + 1]
            cv0, cv1 = vs[j], vs[j + 1]
            if cu1 - cu0 <= 1e-6 or cv1 - cv0 <= 1e-6:
                continue
            mid_u = (cu0 + cu1) / 2.0
            mid_v = (cv0 + cv1) / 2.0
            inside_hole = any(h[0] < mid_u < h[1] and h[2] < mid_v < h[3]
                              for h in clipped)
            if not inside_hole:
                rects.append((cu0, cu1, cv0, cv1))

    # merge neighbouring cells to keep the mesh simple
    changed = True
    while changed:
        changed = False
        merged = []
        used = [False] * len(rects)
        for a in range(len(rects)):
            if used[a]:
                continue
            au0, au1, av0, av1 = rects[a]
            for b in range(a + 1, len(rects)):
                if used[b]:
                    continue
                bu0, bu1, bv0, bv1 = rects[b]
                if abs(av0 - bv0) < 1e-6 and abs(av1 - bv1) < 1e-6 \
                        and abs(au1 - bu0) < 1e-6:
                    au1 = bu1
                    used[b] = True
                    changed = True
                    merged.append((au0, au1, av0, av1))
                    break
                if abs(au0 - bu0) < 1e-6 and abs(au1 - bu1) < 1e-6 \
                        and abs(av1 - bv0) < 1e-6:
                    av1 = bv1
                    used[b] = True
                    changed = True
                    merged.append((au0, au1, av0, av1))
                    break
            else:
                merged.append((au0, au1, av0, av1))
            used[a] = True
        rects = merged

    return sorted(rects)


def _wall_mesh_object(name, side, rects, thickness, lebar, panjang, warna):
    """Build a wall panel mesh (with real holes) as ONE object.

    rects are (u0, u1, v0, v1) in the plane of the side: u along the side
    axis, v vertical (z from 0).
    The panel is extruded inward by `thickness`.
    """
    import bmesh

    if not rects:
        return None

    frame = _side_frame(side, lebar, panjang)
    inward = -frame["outward"]  # extrude into the building
    fixed = frame["fixed"]
    plane = frame["plane"]
    # rects use local u in [0, side_len]; shift by half so the side is
    # centered on the origin axis (bbox stays centered at X=0 / Y=0).
    half_u = frame["len"] / 2.0

    mesh = bpy.data.meshes.new(name + "_mesh")
    bm = bmesh.new()
    verts_outer = {}
    verts_inner = {}

    def get_vert(store, u, v, offset):
        key = (round(u, 6), round(v, 6))
        if key in store:
            return store[key]
        if plane == "y":
            co = (u - half_u, fixed + offset, v)
        else:
            co = (fixed + offset, u - half_u, v)
        vert = bm.verts.new(co)
        store[key] = vert
        return vert

    def _edge_has_neighbor(u0, u1, v0, v1, tag):
        """True if another solid rect continues across the given edge."""
        for (ru0, ru1, rv0, rv1) in rects:
            if (ru0, ru1, rv0, rv1) == (u0, u1, v0, v1):
                continue
            v_overlap = min(rv1, v1) - max(rv0, v0)
            u_overlap = min(ru1, u1) - max(ru0, u0)
            if tag == "right" and abs(ru0 - u1) < 1e-6 and v_overlap > 1e-6:
                return True
            if tag == "left" and abs(ru1 - u0) < 1e-6 and v_overlap > 1e-6:
                return True
            if tag == "top" and abs(rv0 - v1) < 1e-6 and u_overlap > 1e-6:
                return True
            if tag == "bottom" and abs(rv1 - v0) < 1e-6 and u_overlap > 1e-6:
                return True
        return False

    for (u0, u1, v0, v1) in rects:
        quad_f = [get_vert(verts_outer, u, v, 0.0)
                  for (u, v) in ((u0, v0), (u1, v0), (u1, v1), (u0, v1))]
        quad_b = [get_vert(verts_inner, u, v, inward * thickness)
                  for (u, v) in ((u0, v0), (u0, v1), (u1, v1), (u1, v0))]
        bm.faces.new(quad_f)
        bm.faces.new(list(reversed(quad_b)))
        # close only edges that sit on the border of the solid region
        for (a, b), tag in zip(((0, 1), (1, 2), (2, 3), (3, 0)),
                               ("bottom", "right", "top", "left")):
            if _edge_has_neighbor(u0, u1, v0, v1, tag):
                continue
            face = [quad_f[a], quad_f[b],
                    quad_b[(4 - b) % 4 if b != 0 else 0],
                    quad_b[(4 - a) % 4 if a != 0 else 0]]
            try:
                bm.faces.new(face)
            except ValueError:
                pass

    bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=1e-5)
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    bm.normal_update()
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    obj.location = (0.0, 0.0, 0.0)

    mat = ensure_material("MAT_" + name, warna)
    _assign_material(obj, mat)
    _ensure_uv_map(obj)
    return obj


def create_building(jenis="warung", lebar=4.0, panjang=3.0, tinggi_tembok=None,
                    ada_atap=True, tebal_tembok=0.15, tebal_lantai=0.1,
                    bentuk_atap="pelana", tinggi_atap=None, overstek=0.3,
                    pintu=None, jendela=None, warna_tembok=None,
                    warna_atap=None, warna_lantai=None):
    """Create a building out of separate, clearly named objects.

    jenis         : rumah | warung
    lebar         : ukuran bangunan sepanjang X
    panjang       : ukuran bangunan sepanjang Y
    tinggi_tembok : tinggi dinding
    ada_atap      : True -> buat atap, False -> tanpa atap
    pintu/jendela : list dict {side,width,height,center,z} (lihat
                    _parse_opening). Lubangnya BENAR-BENAR bolong (geometri
                    dinding dipotong), bukan sekadar gambar.
    Returns list of created objects.
    """
    kind = str(jenis or "warung").strip().lower()
    if kind not in BUILDING_KINDS:
        raise ValueError("unknown bangunan %r (expected one of %s)"
                         % (jenis, ", ".join(BUILDING_KINDS)))

    lebar = max(float(lebar or 4.0), 0.2)
    panjang = max(float(panjang or 3.0), 0.2)
    if tinggi_tembok is None:
        tinggi_tembok = BUILDING_DEFAULT_WALL_HEIGHT.get(kind, 2.6)
    tinggi_tembok = max(float(tinggi_tembok), 0.2)
    tebal_tembok = max(float(tebal_tembok or 0.15), 0.01)
    tebal_lantai = max(float(tebal_lantai or 0.1), 0.01)
    overstek = max(float(overstek or 0.0), 0.0)

    base_wall, base_roof, base_floor = BUILDING_COLORS[kind]
    warna_tembok = tuple(warna_tembok) if warna_tembok else base_wall
    warna_atap = tuple(warna_atap) if warna_atap else base_roof
    warna_lantai = tuple(warna_lantai) if warna_lantai else base_floor

    pintu = list(pintu or [])
    jendela = list(jendela or [])

    created = []

    # ---- lantai ---------------------------------------------------------
    lantai = _make_box(
        "Lantai",
        (lebar, panjang, tebal_lantai),
        (0.0, 0.0, -tebal_lantai / 2.0),
        warna_lantai,
        mat_prefix="Lantai",
    )
    created.append(lantai)

    # ---- tembok (satu object per sisi, berlubang asli) -------------------
    half_t = tebal_tembok
    for side in SIDES:
        frame = _side_frame(side, lebar, panjang)
        side_len = frame["len"]
        holes = []
        for hole in pintu + jendela:
            if hole["side"] != side:
                continue
            center = hole["center"]
            if center is None:
                center = side_len / 2.0
            hu0 = center - hole["width"] / 2.0
            hu1 = center + hole["width"] / 2.0
            hv0 = hole["z"]
            hv1 = hole["z"] + hole["height"]
            holes.append((max(hu0, 0.0), min(hu1, side_len), hv0, hv1))

        rects = _subtract_rects(
            (0.0, side_len, 0.0, tinggi_tembok), holes)

        obj = _wall_mesh_object(
            "Tembok_" + side.replace("-", "Min").replace("+", "Plus"),
            side, rects, tebal_tembok, lebar, panjang, warna_tembok)
        if obj is not None:
            created.append(obj)

        # ---- kusen/ambang opsional: keep the hole readable in Unity ----
        # (frame pieces are separate objects so they can be hidden/removed)

    # ---- atap -----------------------------------------------------------
    if ada_atap:
        bentuk = str(bentuk_atap or "pelana").strip().lower()
        if tinggi_atap is None:
            tinggi_atap = min(lebar, panjang) * 0.25
        tinggi_atap = max(float(tinggi_atap), 0.05)

        roof_w = lebar + 2.0 * overstek
        roof_l = panjang + 2.0 * overstek
        roof_z0 = tinggi_tembok

        if bentuk == "datar":
            atap = _make_box(
                "Atap",
                (roof_w, roof_l, max(0.12, tebal_tembok * 0.8)),
                (0.0, 0.0, roof_z0 + max(0.12, tebal_tembok * 0.8) / 2.0),
                warna_atap,
                mat_prefix="Atap",
            )
            created.append(atap)
        else:
            # pelana: dua bidang miring (separate objects, clear names)
            slope_len = math.hypot(roof_w / 2.0, tinggi_atap)
            roof_thick = 0.10
            angle = math.degrees(math.atan2(tinggi_atap, roof_w / 2.0))
            for sign, tag in ((-1.0, "Kiri"), (1.0, "Kanan")):
                obj = _make_box(
                    "Atap_" + tag,
                    (slope_len, roof_l, roof_thick),
                    (sign * roof_w / 4.0, 0.0,
                     roof_z0 + tinggi_atap / 2.0 + roof_thick / 2.0),
                    warna_atap,
                    mat_prefix="Atap",
                )
                _apply_rotation(obj, (0.0, -sign * angle, 0.0))
                created.append(obj)

            # gable end walls (segitiga) -> separate objects
            import bmesh
            for sign, tag in ((-1.0, "yMin"), (1.0, "yPlus")):
                mesh = bpy.data.meshes.new("Atap_Segitiga_%s_mesh" % tag)
                bm = bmesh.new()
                z0 = roof_z0
                z1 = roof_z0 + tinggi_atap
                w0 = roof_w / 2.0
                y = sign * (panjang / 2.0)
                v_a = bm.verts.new((-w0, y, z0))
                v_b = bm.verts.new((w0, y, z0))
                v_c = bm.verts.new((0.0, y, z1))
                bm.faces.new((v_a, v_b, v_c))
                bm.normal_update()
                bm.to_mesh(mesh)
                bm.free()
                obj = bpy.data.objects.new("Atap_Segitiga_%s" % tag, mesh)
                bpy.context.collection.objects.link(obj)
                mat = ensure_material("MAT_Atap", warna_atap)
                _assign_material(obj, mat)
                _ensure_uv_map(obj)
                created.append(obj)

    print("[create_building] %s lebar=%.3f panjang=%.3f tinggi_tembok=%.3f "
          "objects=%d"
          % (kind, lebar, panjang, tinggi_tembok, len(created)))
    for obj in created:
        dims = tuple(round(v, 4) for v in obj.dimensions)
        loc = tuple(round(v, 4) for v in obj.location)
        print("[create_building]   %-22s dimensions=%s location=%s"
              % (obj.name, dims, loc))
    return created


# ---------------------------------------------------------------------------
# exporters
# ---------------------------------------------------------------------------

def export_outputs(paths):
    """Write the scene to each requested output path. Returns list of paths."""
    written = []
    for raw in paths or []:
        path = os.path.abspath(os.path.expanduser(str(raw)))
        folder = os.path.dirname(path)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder, exist_ok=True)
        ext = os.path.splitext(path)[1].lower()

        if ext in ("", ".blend"):
            if ext == "":
                path += ".blend"
            bpy.ops.wm.save_as_mainfile(filepath=path)
        elif ext == ".fbx":
            bpy.ops.export_scene.fbx(filepath=path, use_selection=False)
        elif ext in (".glb", ".gltf"):
            export_format = "GLB" if ext == ".glb" else "GLTF_SEPARATE"
            bpy.ops.export_scene.gltf(filepath=path, export_format=export_format)
        else:
            raise ValueError("unsupported output extension: %r" % (path,))

        written.append(path)
        print("[create_model] wrote %s" % path)
    return written


# ---------------------------------------------------------------------------
# model loading (boolean_cut / modifier_set)
# ---------------------------------------------------------------------------

def load_model_file(path):
    """Open a .blend or import .fbx/.glb/.gltf/.obj into a clean scene."""
    full = os.path.abspath(os.path.expanduser(str(path)))
    if not os.path.isfile(full):
        raise ValueError("file input tidak ditemukan: %s" % full)
    ext = os.path.splitext(full)[1].lower()
    if ext == ".blend":
        bpy.ops.wm.open_mainfile(filepath=full)
        return full
    if ext not in (".fbx", ".glb", ".gltf", ".obj"):
        raise ValueError(
            "format input %r tidak didukung (pakai .blend/.fbx/.glb/.obj)"
            % ext)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    if ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=full)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=full)
    else:
        bpy.ops.import_scene.gltf(filepath=full)
    return full


def import_model(input_file, skala=1.0):
    """Import .fbx/.glb/.obj/.blend then normalise (optional uniform scale).

    Returns a small report describing the imported scene.
    """
    if bpy is None:
        raise RuntimeError("import_model must run inside Blender")
    load_model_file(input_file)
    bpy.context.view_layer.update()

    objects = list(bpy.data.objects)
    mesh_objects = [o for o in objects if o.type == "MESH"]
    if not objects:
        raise ValueError("file %s tidak berisi object apa pun" % input_file)

    factor = 1.0 if skala in (None, "") else float(skala)
    if factor <= 0.0:
        raise ValueError("skala harus > 0, dapat %r" % (skala,))
    if abs(factor - 1.0) > 1e-9:
        for obj in objects:
            if obj.type in ("MESH", "EMPTY", "ARMATURE"):
                obj.scale = tuple(v * factor for v in obj.scale)
                obj.location = tuple(v * factor for v in obj.location)
        bpy.context.view_layer.update()

    from mathutils import Vector as _Vector
    bmin = None
    bmax = None
    for obj in mesh_objects:
        for corner in obj.bound_box:
            point = obj.matrix_world @ _Vector(corner)
            vals = [point.x, point.y, point.z]
            if bmin is None:
                bmin = list(vals)
                bmax = list(vals)
            else:
                bmin = [min(bmin[i], vals[i]) for i in range(3)]
                bmax = [max(bmax[i], vals[i]) for i in range(3)]

    report = {
        "operation": "import",
        "input": os.path.abspath(os.path.expanduser(str(input_file))),
        "skala": factor,
        "objects": [o.name for o in objects],
        "object_count": len(objects),
        "mesh_count": len(mesh_objects),
        "vertices": sum(len(o.data.vertices) for o in mesh_objects),
        "faces": sum(len(o.data.polygons) for o in mesh_objects),
    }
    if bmin is not None:
        report["bbox"] = {
            "min": [round(v, 4) for v in bmin],
            "max": [round(v, 4) for v in bmax],
            "size": [round(bmax[i] - bmin[i], 4) for i in range(3)],
        }
    print("[import] %s objects=%d meshes=%d scale=%s"
          % (report["input"], report["object_count"],
             report["mesh_count"], factor))
    return report


def _find_object(nama):
    """Find an object by name; raise a clear error listing available names."""
    target = str(nama or "").strip()
    available = [o.name for o in bpy.data.objects]
    if not target:
        raise ValueError(
            "nama object wajib diisi. Object yang ada: %s"
            % (", ".join(available) or "(kosong)"))
    obj = bpy.data.objects.get(target)
    if obj is None:
        raise ValueError(
            "object %r tidak ditemukan. Object yang ada: %s"
            % (target, ", ".join(available) or "(kosong)"))
    return obj


def _set_active(obj):
    for o in bpy.context.view_layer.objects:
        o.select_set(False)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def _mesh_stats(obj):
    mesh = obj.data
    return {
        "vertices": len(mesh.vertices),
        "faces": len(mesh.polygons),
        "triangles": sum(max(len(p.vertices) - 2, 0) for p in mesh.polygons),
    }


def boolean_cut(input_file, nama, ukuran=(1.0, 1.0, 4.0),
                posisi=(0.0, 0.0, 0.0), rotasi=(0.0, 0.0, 0.0)):
    """Cut a through hole in object ``nama`` of ``input_file``.

    A box cutter (size ``ukuran``) at ``posisi`` (rotation ``rotasi`` deg) is
    used with a boolean DIFFERENCE modifier that is applied. The cutter box
    is thickened along its thinnest axis so the hole goes all the way through
    the target object, then the cutter object is deleted (never exported).
    """
    if bpy is None:
        raise RuntimeError("boolean_cut must run inside Blender")
    load_model_file(input_file)
    obj = _find_object(nama)
    if obj.type != "MESH":
        raise ValueError(
            "object %r bukan mesh (type=%s); boolean_cut butuh mesh"
            % (obj.name, obj.type))

    before = _mesh_stats(obj)
    size = [max(float(v), 1e-6) for v in ukuran]
    pierce_axis = size.index(min(size))
    target_max = max(max(float(v), 1e-6) for v in obj.dimensions)
    size[pierce_axis] = max(size[pierce_axis], target_max * 4.0 + 1.0)

    cutter = create_primitive(
        jenis="balok",
        ukuran=tuple(size),
        posisi=posisi,
        rotasi=rotasi,
        nama="__boolean_cutter__",
    )

    mod = obj.modifiers.new(name="BooleanCut", type="BOOLEAN")
    mod.operation = "DIFFERENCE"
    mod.solver = "EXACT"
    mod.object = cutter

    _set_active(obj)
    try:
        bpy.ops.object.modifier_apply(modifier=mod.name)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            "gagal apply boolean modifier pada %r: %s" % (obj.name, exc))

    # delete cutter so it never reaches the exported file
    bpy.data.objects.remove(cutter, do_unlink=True)
    for mesh in list(bpy.data.meshes):
        if mesh.users == 0:
            bpy.data.meshes.remove(mesh)

    bpy.context.view_layer.update()
    after = _mesh_stats(obj)
    if after["faces"] == before["faces"]:
        raise RuntimeError(
            "boolean_cut tidak mengubah mesh %r (cutter tidak memotong); "
            "periksa posisi/ukuran lubang" % (obj.name,))

    report = {
        "operation": "boolean_cut",
        "object": obj.name,
        "hole_size": [round(v, 4) for v in size],
        "hole_position": [round(float(v), 4) for v in posisi],
        "hole_rotation": [round(float(v), 4) for v in rotasi],
        "pierce_axis": "xyz"[pierce_axis],
        "before": before,
        "after": after,
        "cutter_removed": bpy.data.objects.get("__boolean_cutter__") is None,
        "objects": [o.name for o in bpy.data.objects],
    }
    print("[boolean_cut] %s faces %d -> %d objects=%s"
          % (obj.name, before["faces"], after["faces"], report["objects"]))
    return report


def modifier_set(input_file, nama, modifier, settings=None, apply=True):
    """Add a modifier (bevel/mirror/array/solidify/subdivision) to an object."""
    if bpy is None:
        raise RuntimeError("modifier_set must run inside Blender")
    kind = str(modifier or "").strip().lower()
    if kind not in MODIFIER_KINDS:
        raise ValueError(
            "jenis modifier %r tidak didukung. Pilihan: %s"
            % (modifier, ", ".join(MODIFIER_KINDS)))
    load_model_file(input_file)
    obj = _find_object(nama)
    if obj.type != "MESH":
        raise ValueError(
            "object %r bukan mesh (type=%s); modifier_set butuh mesh"
            % (obj.name, obj.type))

    s = dict(settings or {})
    before = _mesh_stats(obj)
    mod = obj.modifiers.new(name="Mod_" + kind, type=kind.upper())
    applied_detail = {}
    if kind == "bevel":
        mod.width = float(s.get("width", 0.02) or 0.02)
        mod.segments = int(s.get("segments", 2) or 2)
        applied_detail = {"width": mod.width, "segments": mod.segments}
    elif kind == "mirror":
        axis_text = str(s.get("axis", "x") or "x").replace(" ", "")
        axes = [a for a in axis_text.split(",") if a]
        mod.use_axis[0] = "x" in axes
        mod.use_axis[1] = "y" in axes
        mod.use_axis[2] = "z" in axes
        if not any(mod.use_axis):
            mod.use_axis[0] = True
        applied_detail = {"axis": axis_text or "x"}
    elif kind == "array":
        mod.count = max(int(s.get("count", 2) or 2), 1)
        offset = s.get("offset")
        if offset is not None:
            mod.use_relative_offset = False
            mod.use_constant_offset = True
            mod.constant_offset_displace = tuple(offset)
            applied_detail = {"count": mod.count,
                              "offset": [round(float(v), 4) for v in offset]}
        else:
            applied_detail = {"count": mod.count, "offset": "relative default"}
    elif kind == "solidify":
        mod.thickness = float(s.get("thickness", 0.05) or 0.05)
        mod.offset = float(s.get("offset", -1.0))
        applied_detail = {"thickness": mod.thickness, "offset": mod.offset}
    else:  # subdivision
        mod.levels = int(s.get("levels", 2) or 2)
        mod.render_levels = mod.levels
        applied_detail = {"levels": mod.levels}

    modifiers_after = [m.name for m in obj.modifiers]
    if apply:
        _set_active(obj)
        try:
            bpy.ops.object.modifier_apply(modifier=mod.name)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "gagal apply modifier %s pada %r: %s"
                % (kind, obj.name, exc))
        bpy.context.view_layer.update()
        after = _mesh_stats(obj)
        modifiers_after = [m.name for m in obj.modifiers]
    else:
        after = before

    report = {
        "operation": "modifier_set",
        "object": obj.name,
        "modifier": kind,
        "settings": applied_detail,
        "applied": bool(apply),
        "before": before,
        "after": after,
        "modifiers": modifiers_after,
    }
    print("[modifier_set] %s %s applied=%s modifiers=%s"
          % (obj.name, kind, apply, modifiers_after))
    return report


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def main(argv=None):
    if bpy is None:
        raise RuntimeError("create_model.py must run inside Blender "
                           "(blender --background --python create_model.py -- ...)")

    args = parse_args(argv)
    operasi = (args.operasi or "").strip().lower()

    # ---- operasi boolean_cut --------------------------------------------
    if operasi == "boolean_cut":
        hole_size = _parse_vec3(args.ukuran, (1.0, 1.0, 4.0))
        hole_pos = _parse_vec3(args.posisi, (0.0, 0.0, 0.0))
        hole_rot = _parse_vec3(args.rotasi, (0.0, 0.0, 0.0))
        report = boolean_cut(
            input_file=args.input_file,
            nama=args.nama,
            ukuran=hole_size,
            posisi=hole_pos,
            rotasi=hole_rot,
        )
        report["outputs"] = export_outputs(args.output) if args.output else []
        emit({"ok": True, "report": report})
        return report

    # ---- operasi modifier_set -------------------------------------------
    if operasi == "modifier_set":
        kind = (args.modifier or "").strip().lower()
        if kind not in MODIFIER_KINDS:
            raise ValueError(
                "jenis modifier %r tidak didukung. Pilihan: %s"
                % (args.modifier, ", ".join(MODIFIER_KINDS)))
        apply_flag = _parse_bool(args.apply, True)
        if not apply_flag:
            bad = []
            for raw in (args.output or []):
                ext = os.path.splitext(str(raw))[1].lower()
                if ext not in ("", ".blend"):
                    bad.append(str(raw))
            if bad:
                raise ValueError(
                    "apply=tidak hanya boleh output .blend karena FBX/GLB "
                    "tidak menyimpan modifier: %s" % ", ".join(bad))
        settings = {}
        if kind == "bevel":
            settings = {"width": args.bevel_width,
                        "segments": args.bevel_segments}
        elif kind == "mirror":
            settings = {"axis": args.mirror_axis}
        elif kind == "array":
            settings = {"count": args.array_count}
            if args.array_offset:
                settings["offset"] = _parse_vec3(args.array_offset,
                                                (0.0, 0.0, 0.0))
        elif kind == "solidify":
            settings = {"thickness": args.solidify_thickness,
                        "offset": args.solidify_offset}
        else:  # subdivision
            settings = {"levels": args.subdiv_levels}
        for key in [k for k, v in settings.items() if v is None]:
            settings.pop(key)
        report = modifier_set(
            input_file=args.input_file,
            nama=args.nama,
            modifier=kind,
            settings=settings,
            apply=apply_flag,
        )
        report["outputs"] = export_outputs(args.output) if args.output else []
        emit({"ok": True, "report": report})
        return report

    # ---- operasi import --------------------------------------------------
    if operasi == "import":
        report = import_model(
            input_file=args.input_file,
            skala=args.skala if args.skala is not None else 1.0,
        )
        report["outputs"] = export_outputs(args.output) if args.output else []
        emit({"ok": True, "report": report})
        return report

    # ---- operasi create_building ----------------------------------------
    is_building = (args.operasi or "").strip().lower() == "create_building" \
        or args.bangunan is not None
    if is_building:
        bangunan = args.bangunan or args.jenis or "warung"
        pintu = [_parse_opening(t, "pintu", default_z=0.0)
                 for t in (args.pintu or [])]
        jendela = [_parse_opening(t, "jendela", default_z=1.0)
                   for t in (args.jendela or [])]
        warna_tembok = _parse_color(args.warna_tembok) \
            if args.warna_tembok else None
        warna_atap = _parse_color(args.warna_atap) \
            if args.warna_atap else None
        warna_lantai = _parse_color(args.warna_lantai) \
            if args.warna_lantai else None

        reset_scene()
        created = create_building(
            jenis=bangunan,
            lebar=args.lebar if args.lebar is not None else 4.0,
            panjang=args.panjang if args.panjang is not None else 3.0,
            tinggi_tembok=args.tinggi_tembok,
            ada_atap=_parse_bool(args.ada_atap, True),
            tebal_tembok=args.tebal_tembok if args.tebal_tembok is not None
            else 0.15,
            tebal_lantai=args.tebal_lantai if args.tebal_lantai is not None
            else 0.1,
            bentuk_atap=args.bentuk_atap or "pelana",
            tinggi_atap=args.tinggi_atap,
            overstek=args.overstek if args.overstek is not None else 0.3,
            pintu=pintu,
            jendela=jendela,
            warna_tembok=warna_tembok,
            warna_atap=warna_atap,
            warna_lantai=warna_lantai,
        )

        if args.output:
            export_outputs(args.output)
        report = {
            "operation": "create_building",
            "jenis": bangunan,
            "objects": [o.name for o in created],
            "object_count": len(created),
            "details": [
                {"name": o.name,
                 "dimensions": [round(v, 4) for v in o.dimensions],
                 "location": [round(v, 4) for v in o.location]}
                for o in created
            ],
        }
        emit({"ok": True, "report": report})
        return created

    ukuran = None
    if args.ukuran is not None:
        ukuran = _parse_vec3(args.ukuran, DEFAULT_SIZES.get(args.jenis, (2, 2, 2)))
    posisi = _parse_vec3(args.posisi, (0.0, 0.0, 0.0))
    rotasi = _parse_vec3(args.rotasi, (0.0, 0.0, 0.0))
    warna = _parse_color(args.warna)

    reset_scene()
    obj = create_primitive(
        jenis=args.jenis,
        ukuran=ukuran,
        posisi=posisi,
        rotasi=rotasi,
        nama=args.nama,
        warna=warna,
        segments=args.segments,
    )

    dims = tuple(round(v, 4) for v in obj.dimensions)
    print("[create_model] created %s jenis=%s dimensions=%s location=%s"
          % (obj.name, args.jenis, dims, tuple(round(v, 4) for v in obj.location)))

    if args.output:
        export_outputs(args.output)

    report = {
        "operation": "create_primitive",
        "jenis": args.jenis,
        "object": obj.name,
        "dimensions": [round(v, 4) for v in obj.dimensions],
        "location": [round(v, 4) for v in obj.location],
        "objects": [o.name for o in bpy.data.objects],
    }
    emit({"ok": True, "report": report})
    return obj


if __name__ == "__main__":
    try:
        main()
    except Exception as _exc:  # noqa: BLE001 - always emit a clear message
        emit({"ok": False, "error_type": type(_exc).__name__,
              "error": str(_exc)})
        sys.exit(1)
