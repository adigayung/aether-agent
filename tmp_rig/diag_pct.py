import bpy, sys, math, os
from mathutils import Vector

path = sys.argv[sys.argv.index("--") + 1]
ext = os.path.splitext(path)[1].lower()
bpy.ops.wm.read_factory_settings(use_empty=True)
if ext == ".blend":
    bpy.ops.wm.open_mainfile(filepath=path)
elif ext in (".glb", ".gltf"):
    bpy.ops.import_scene.gltf(filepath=path)
elif ext == ".fbx":
    bpy.ops.import_scene.fbx(filepath=path)
m = [o for o in bpy.data.objects if o.type == 'MESH'][0]
mw = m.matrix_world
pts = [mw @ v.co for v in m.data.vertices]
zs = [p.z for p in pts]; xs = [p.x for p in pts]; ys = [p.y for p in pts]
zmin, zmax = min(zs), max(zs); H = zmax - zmin
lri = 0 if (max(xs) - min(xs)) >= (max(ys) - min(ys)) else 1
vals = sorted(p[lri] for p in pts); centre = vals[len(vals) // 2]
N = 50
step = H / N
print("zrel  n  p50    p75    p90    p98    max   | p98/p50")
for i in range(N):
    b = [p for p in pts if zmin + i * step <= p.z < zmin + (i + 1) * step]
    if not b:
        continue
    off = sorted(abs(p[lri] - centre) for p in b)
    n = len(off)
    def q(f): return off[min(n - 1, int(n * f))]
    p50 = q(0.50); p98 = q(0.98)
    print("%.3f %4d %.4f %.4f %.4f %.4f %.4f  %.2f" % (
        i * step / H, n, p50, q(0.75), q(0.90), p98, off[-1],
        (p98 / p50) if p50 > 1e-6 else 0))
