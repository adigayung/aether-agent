import bpy, sys
from mathutils import Vector

path = sys.argv[sys.argv.index("--") + 1]
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=path)
for o in list(bpy.data.objects):
    if o.type == 'MESH' and o.parent and o.parent.type == 'ARMATURE':
        pass
meshes = [o for o in bpy.data.objects if o.type == 'MESH']
print("MESHES", [m.name for m in meshes])
m = meshes[0]
mw = m.matrix_world
pts = [mw @ v.co for v in m.data.vertices]
zs = [p.z for p in pts]
xs = [p.x for p in pts]
ys = [p.y for p in pts]
zmin, zmax = min(zs), max(zs)
H = zmax - zmin
print("BBOX x", min(xs), max(xs), "y", min(ys), max(ys), "z", zmin, zmax, "H", H)
N = 24
print("band zrel zlo zhi n xmin xmax ymin ymax")
for i in range(N):
    z0 = zmin + H * i / N
    z1 = zmin + H * (i + 1) / N
    b = [p for p in pts if z0 <= p.z <= z1]
    if not b:
        print(i, round((z0-zmin)/H,2), len(b))
        continue
    print(i, round((z0-zmin)/H, 2), round((z1-zmin)/H, 2), len(b),
          "x", round(min(p.x for p in b),4), round(max(p.x for p in b),4),
          "y", round(min(p.y for p in b),4), round(max(p.y for p in b),4))
print("tris", len(m.data.polygons))
