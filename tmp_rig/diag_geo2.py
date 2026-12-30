import bpy, sys
from mathutils import Vector

path = sys.argv[sys.argv.index("--") + 1]
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=path)
meshes = [o for o in bpy.data.objects if o.type == 'MESH']
m = meshes[0]
mw = m.matrix_world
pts = [mw @ v.co for v in m.data.vertices]
zs = [p.z for p in pts]
zmin, zmax = min(zs), max(zs)
H = zmax - zmin
print("H", H, "zmin", zmin)
print("zrel  n   maxax  p95ax  beyond0.30: n ymin ymax zmin zmax")
for i in range(12, 30):
    z0 = zmin + H * i * 0.02
    z1 = z0 + H * 0.02
    b = [p for p in pts if z0 <= p.z < z1]
    if not b:
        continue
    ax = sorted(abs(p.x) for p in b)
    p95 = ax[int(len(ax) * 0.95)]
    far = [p for p in b if abs(p.x) > 0.30]
    print(round(0.02 * i, 2), len(b), round(ax[-1], 3), round(p95, 3),
          len(far),
          (round(min(p.y for p in far), 3), round(max(p.y for p in far), 3),
           round(min(p.z for p in far), 3), round(max(p.z for p in far), 3)) if far else "")
# arm cluster near x>0.2: per x slice y/z ranges
print("per |x| slice (right side):")
for i in range(6):
    lo = 0.14 + i * 0.05
    hi = lo + 0.05
    s = [p for p in pts if lo <= p.x < hi and 0.30 < p.z < 0.70]
    if s:
        print(round(lo, 2), len(s),
              "z", round(min(p.z for p in s), 3), round(max(p.z for p in s), 3),
              "y", round(min(p.y for p in s), 3), round(max(p.y for p in s), 3))
# head bottom: width per z around 0.50-0.65 with y near center
print("y profile at high z:")
for i in range(24, 34):
    z0 = zmin + H * i * 0.02
    z1 = z0 + H * 0.02
    b = [p for p in pts if z0 <= p.z < z1]
    if b:
        print(round(0.02*i,2), len(b),
              "y", round(min(p.y for p in b),3), round(max(p.y for p in b),3),
              "x", round(min(p.x for p in b),3), round(max(p.x for p in b),3))
