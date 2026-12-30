import bpy, sys, os, math
from mathutils import Vector

path = sys.argv[sys.argv.index("--") + 1]
ext = os.path.splitext(path)[1].lower()
bpy.ops.wm.read_factory_settings(use_empty=True)
if ext == ".blend":
    bpy.ops.wm.open_mainfile(filepath=path)
elif ext in (".glb", ".gltf"):
    bpy.ops.import_scene.gltf(filepath=path)
m = [o for o in bpy.data.objects if o.type == 'MESH'][0]
mw = m.matrix_world
pts = [mw @ v.co for v in m.data.vertices]
H = max(p.z for p in pts) - min(p.z for p in pts)
zmin = min(p.z for p in pts)

def seg_dist(p, a, b):
    ab = b - a
    t = max(0.0, min(1.0, (p - a).dot(ab) / ab.length_squared))
    return (p - (a + ab * t)).length

# right side arm axis guess from data: shoulder (0.26, 0.0, 0.50) -> tip (0.458, 0.0, 0.49)
A = Vector((0.26, 0.0, 0.50)); B = Vector((0.458, 0.0, 0.49))
print("H", H, "zmin", zmin)
print("For |x| slices on +X side: z vs y grid occupancy (counts)")
for i in range(8):
    x0 = 0.26 + i * 0.025
    x1 = x0 + 0.025
    s = [p for p in pts if x0 <= p.x < x1]
    print("x", round(x0, 3), "n", len(s))
    # y bins
    for j in range(6):
        y0 = -0.24 + j * 0.08
        y1 = y0 + 0.08
        t = [p for p in s if y0 <= p.y < y1]
        if t:
            print("   y", round(y0, 2), "n", len(t),
                  "z", round(min(p.z for p in t), 3), round(max(p.z for p in t), 3))
# check capsule radius effect
for R in (0.08, 0.10, 0.112, 0.13):
    in_c = [p for p in pts if seg_dist(p, A, B) < R]
    hi = [p for p in in_c if p.z > zmin + 0.545 * H]
    print("R", R, "n", len(in_c), "above zrel0.545:", len(hi),
          "xrange", (round(min(p.x for p in hi),3), round(max(p.x for p in hi),3)) if hi else None,
          "yrange", (round(min(p.y for p in hi),3), round(max(p.y for p in hi),3)) if hi else None)
# list a few vertices in capsule above 0.545H with |x|<0.36
for p in pts:
    if seg_dist(p, A, B) < 0.112 and p.z > zmin + 0.545 * H and 0.25 < p.x < 0.37:
        pass
# Are there vertices in the "gap" between arm and head? check surface at x 0.30..0.36 z 0.50..0.62 y within +-0.1
g = [p for p in pts if 0.30 <= p.x < 0.36 and 0.52 <= p.z <= 0.62 and abs(p.y) < 0.1]
print("gap verts x.30-.36 z.52-.62 |y|<.1:", len(g))
for p in g[:20]:
    print("   ", round(p.x,3), round(p.y,3), round(p.z,3), round(seg_dist(p, A, B),3))
