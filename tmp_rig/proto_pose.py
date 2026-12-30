"""Prototype: geometry-only arm pose detection (no rig). Diagnostics only."""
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

meshes = [o for o in bpy.data.objects if o.type == 'MESH']
print("MESHES", [m.name for m in meshes])
m = meshes[0]
mw = m.matrix_world
pts = [mw @ v.co for v in m.data.vertices]
xs = [p.x for p in pts]; ys = [p.y for p in pts]; zs = [p.z for p in pts]
zmin, zmax = min(zs), max(zs); H = zmax - zmin
ext_x, ext_y = max(xs) - min(xs), max(ys) - min(ys)
lr = "X" if ext_x >= ext_y else "Y"
lri = 0 if lr == "X" else 1
fwd = "Y" if lr == "X" else "X"
fwi = 1 - lri
print("H", round(H, 4), "lr", lr, "ext_x", round(ext_x, 3), "ext_y", round(ext_y, 3),
      "ratio", round(H / max(ext_x, ext_y), 3))

vals = sorted(p[lri] for p in pts)
centre = vals[len(vals) // 2]

def band(lo, hi):
    return [p for p in pts if lo <= p.z < hi]

N = 60
step = H / N
prof = []
for i in range(N):
    b = band(zmin + i * step, zmin + (i + 1) * step)
    if not b:
        prof.append(0.0); continue
    ax = sorted(abs(p[lri] - centre) for p in b)
    prof.append(ax[min(len(ax) - 1, int(len(ax) * 0.98))])

def zrel(i): return i / float(N)

print("profile (zrel: halfwidth)")
for i in range(N):
    print("  %.2f %.4f" % (zrel(i), prof[i]))

# smooth
sm = [sum(prof[max(0, i - 2):i + 3]) / len(prof[max(0, i - 2):i + 3]) for i in range(N)]
lo_i = int(0.45 * N); hi_i = int(0.95 * N)
cands = sorted(range(lo_i, hi_i), key=lambda i: sm[i])
neck_i = cands[0]
print("NECK candidate zrel", round(zrel(neck_i), 3), "half", round(sm[neck_i], 4),
      "next3", [round(zrel(i), 2) for i in cands[:4]])

core_b = [p for p in pts if zmin + 0.10 * H <= p.z <= zmin + 0.28 * H]
ax = sorted(abs(p[lri] - centre) for p in core_b)
core_half = ax[min(len(ax) - 1, int(len(ax) * 0.95))]
print("CORE half", round(core_half, 4), "n", len(core_b))

neck_z = zmin + neck_i * step
arm_cand = [p for p in pts
            if zmin + 0.12 * H <= p.z < neck_z - 0.005 * H
            and abs(p[lri] - centre) > core_half * 1.05]
print("ARM candidates", len(arm_cand))

for sign in (-1.0, 1.0):
    side = [p for p in arm_cand if (p[lri] - centre) * sign > 0]
    if not side:
        print("side", sign, "empty"); continue
    lats = [abs(p[lri] - centre) for p in side]
    lo, hi = min(lats), max(lats)
    nb = 6
    bins = []
    for k in range(nb):
        a = lo + (hi - lo) * k / nb
        b = lo + (hi - lo) * (k + 1) / nb
        s = [p for p in side if a <= abs(p[lri] - centre) <= b]
        if len(s) < 3:
            continue
        bins.append({
            "lat": sum(abs(p[lri] - centre) for p in s) / len(s),
            "z": sorted(p.z for p in s)[len(s) // 2],
            "fwd": sorted(p[fwi] for p in s)[len(s) // 2],
            "n": len(s),
            "zr": (round(min(p.z for p in s), 3), round(max(p.z for p in s), 3)),
            "fr": (round(min(p[fwi] for p in s), 3), round(max(p[fwi] for p in s), 3)),
        })
    print("side", sign, "lat range", round(lo, 3), round(hi, 3), "bins", len(bins))
    for b in bins:
        print("   ", {k: (round(v, 4) if isinstance(v, float) else v) for k, v in b.items()})
    if len(bins) >= 2:
        dz = bins[-1]["z"] - bins[0]["z"]
        dx = bins[-1]["lat"] - bins[0]["lat"]
        ang = math.degrees(math.atan2(dz, dx))
        print("   CENTRELINE angle from horizontal", round(ang, 2),
              "dz", round(dz, 4), "dx", round(dx, 4))
        allz = [p.z for p in side]
        print("   z span", round(min(allz), 3), round(max(allz), 3),
              "zrel", round((min(allz)-zmin)/H, 3), round((max(allz)-zmin)/H, 3))
