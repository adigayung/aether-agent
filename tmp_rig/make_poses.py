"""Make A-pose / arms_down test inputs by rotating arm vertices about the shoulder.

Usage: blender -b --python tmp_rig/make_poses.py -- <src> <out.blend> <angle_deg> <arm_z_lo_pct> <arm_z_hi_pct> <arm_lat_frac_of_extent> <pivot_z_frac> <pivot_lat_frac>
"""
import bpy, sys, os, math
from mathutils import Vector

args = sys.argv[sys.argv.index("--") + 1:]
src, dst = args[0], args[1]
angle = math.radians(float(args[2]))
zlo_pct = float(args[3]); zhi_pct = float(args[4])
lat_frac = float(args[5]); pivot_z_pct = float(args[6]); pivot_lat_frac = float(args[7])

ext = os.path.splitext(src)[1].lower()
bpy.ops.wm.read_factory_settings(use_empty=True)
if ext == ".blend":
    bpy.ops.wm.open_mainfile(filepath=src)
elif ext in (".glb", ".gltf"):
    bpy.ops.import_scene.gltf(filepath=src)
elif ext == ".fbx":
    bpy.ops.import_scene.fbx(filepath=src)
# remove armatures if any, keep only the mesh
for o in list(bpy.data.objects):
    if o.type != "MESH":
        bpy.data.objects.remove(o, do_unlink=True)
m = [o for o in bpy.data.objects if o.type == "MESH"][0]
bpy.context.view_layer.objects.active = m
m.select_set(True)
bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

zs = [v.co.z for v in m.data.vertices]
xs = [v.co.x for v in m.data.vertices]
ys = [v.co.y for v in m.data.vertices]
zmin, zmax = min(zs), max(zs)
H = zmax - zmin
centre = sorted(xs)[len(xs) // 2]
half_ext = (max(xs) - min(xs)) / 2.0
pivot_z = zmin + pivot_z_pct * H
pivot_lat = pivot_lat_frac * half_ext
lat_min = lat_frac * half_ext
ymid = (min(ys) + max(ys)) / 2.0

moved = 0
for v in m.data.vertices:
    x, y, z = v.co.x, v.co.y, v.co.z
    zrel = (z - zmin) / H
    if not (zlo_pct <= zrel <= zhi_pct):
        continue
    off = x - centre
    if abs(off) <= lat_min:
        continue
    sign = 1.0 if off > 0 else -1.0
    # rotate in the XZ plane around the shoulder pivot (down = z decreases)
    px = centre + sign * pivot_lat
    dx = abs(x - px)
    dz = z - pivot_z
    ndx = dx * math.cos(angle) + dz * math.sin(angle)
    ndz = -dx * math.sin(angle) + dz * math.cos(angle)
    v.co.x = px + sign * ndx
    v.co.z = pivot_z + ndz
    moved += 1
print("ROTATED", moved, "angle", math.degrees(angle), "H", H)
bpy.ops.wm.save_as_mainfile(filepath=os.path.abspath(dst))
