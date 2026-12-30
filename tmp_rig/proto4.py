"""Proto 4: geometry measurements for the new arm/head model (calibration only)."""
import bpy, sys, os, math
from mathutils import Vector

BINS = 80
args = sys.argv[sys.argv.index("--") + 1:]
path = args[0]
label = args[1] if len(args) > 1 else os.path.basename(path)
ext = os.path.splitext(path)[1].lower()
bpy.ops.wm.read_factory_settings(use_empty=True)
if ext == ".blend":
    bpy.ops.wm.open_mainfile(filepath=path)
elif ext in (".glb", ".gltf"):
    bpy.ops.import_scene.gltf(filepath=path)
elif ext == ".fbx":
    bpy.ops.import_scene.fbx(filepath=path)
for o in list(bpy.data.objects):
    if o.type != "MESH":
        bpy.data.objects.remove(o, do_unlink=True)
m = [o for o in bpy.data.objects if o.type == 'MESH'][0]
mw = m.matrix_world
pts = [mw @ v.co for v in m.data.vertices]
xs = [p.x for p in pts]; ys = [p.y for p in pts]; zs = [p.z for p in pts]
zmin, zmax = min(zs), max(zs); H = zmax - zmin

# --- axis: biggest horizontal extent, tie-break by symmetry -----------------
def symmetry(vals, centre):
    left = centre - min(vals); right = max(vals) - centre
    return abs(left - right) / max(left + right, 1e-9)

ex = {"X": max(xs) - min(xs), "Y": max(ys) - min(ys)}
cx = sorted(xs)[len(xs) // 2]; cy = sorted(ys)[len(ys) // 2]
if ex["X"] >= 1.15 * ex["Y"]:
    lr = "X"
elif ex["Y"] >= 1.15 * ex["X"]:
    lr = "Y"
else:
    lr = "X" if symmetry(xs, cx) <= symmetry(ys, cy) else "Y"
lri = 0 if lr == "X" else 1
fwi = 1 - lri
centre = cx if lri == 0 else cy


def q(vals, f):
    o = sorted(vals)
    if not o:
        return 0.0
    return o[max(0, min(len(o) - 1, int(round(f * (len(o) - 1)))))]


step = H / BINS
buckets = [[] for _ in range(BINS)]
for p in pts:
    buckets[max(0, min(BINS - 1, int((p.z - zmin) / step)))].append(p)
lower = [q([abs(p[lri] - centre) for p in buckets[i]], 0.98)
         for i in range(BINS) if 0.08 <= (i + 0.5) / BINS <= 0.34 and buckets[i]]
body_half = sorted(lower)[len(lower) // 2]
cap = body_half * 1.25


def torso_at(z):
    i = max(0, min(BINS - 1, int((z - zmin) / step)))
    offs = [abs(p[lri] - centre) for p in buckets[i]] or [0.0]
    inner = [o for o in offs if o <= cap]
    if not inner:
        inner = offs
    return max(q(inner, 0.95), 0.02 * H)


print("[%s] H=%.4f lr=%s centre=%.4f body_half=%.4f cap=%.4f" % (
    label, H, lr, centre, body_half, cap))
print(" zrel  n  torso  bodyRef  outboard  armCand")
torso = [torso_at(zmin + (i + 0.5) * step) for i in range(BINS)]
for i in range(BINS):
    b = buckets[i]
    if not b:
        continue
    z = zmin + (i + 0.5) * step
    out = [p for p in b if abs(p[lri] - centre) > torso[i] * 1.10]
    zr = (i + 0.5) / BINS
    if 0.0 <= zr <= 1.0 and (i % 2 == 0):
        print(" %.2f %5d %.4f %.4f %6d %6d" % (
            zr, len(b), torso[i], q([abs(p[lri] - centre) for p in b], 0.98),
            len(out), len([p for p in out if p.z > zmin + 0.10 * H])))

# --- arm band: contiguous bins with enough outboard vertices -----------------
counts = []
for i in range(BINS):
    b = buckets[i]
    out = [p for p in b if abs(p[lri] - centre) > torso[i] * 1.10]
    counts.append(len(out) if len(out) >= 3 else 0)
best = max(range(BINS), key=lambda i: counts[i])
lo = hi = best
while lo > 0 and counts[lo - 1] > 0:
    lo -= 1
while hi < BINS - 1 and counts[hi + 1] > 0:
    hi += 1
print("arm band bins %d..%d (zrel %.3f..%.3f) counts %s" % (
    lo, hi, lo / BINS, (hi + 1) / BINS, counts[lo:hi + 1]))
band_lo = zmin + lo * step
band_hi = zmin + (hi + 1) * step
arm_pts = [p for p in pts if band_lo - 0.01 * H <= p.z <= band_hi + 0.01 * H
           and abs(p[lri] - centre) > torso_at(p.z) * 1.10]
print("arm pts", len(arm_pts))

for sign in (-1.0, 1.0):
    side = [p for p in arm_pts if (p[lri] - centre) * sign > 0]
    if len(side) < 6:
        print("side %+d too few (%d)" % (sign, len(side)))
        continue
    lats = sorted(abs(p[lri] - centre) for p in side)
    lat_in = lats[int(0.05 * (len(lats) - 1))]
    inboard = [p for p in side if abs(p[lri] - centre) <= lat_in + 0.05 * (lats[-1] - lat_in)]
    sz = q([p.z for p in inboard], 0.5)
    sf = q([p[fwi] for p in inboard], 0.5)
    sl = q([abs(p[lri] - centre) for p in inboard], 0.5)
    S = Vector((0.0, 0.0, 0.0)); S[lri] = centre + sign * sl; S.z = sz; S[fwi] = sf
    # PCA in lateral-z plane relative to S
    n = float(len(side))
    ml = sum(abs(p[lri] - centre) * sign for p in side) / n
    mz = sum(p.z for p in side) / n
    sll = sum((abs(p[lri] - centre) * sign - ml) ** 2 for p in side)
    szz = sum((p.z - mz) ** 2 for p in side)
    slz = sum((abs(p[lri] - centre) * sign - ml) * (p.z - mz) for p in side)
    ang_pca = 0.5 * math.atan2(2 * slz, sll - szz)
    if abs(ang_pca) > math.pi / 2:
        ang_pca += math.pi if ang_pca < 0 else -math.pi
    u = Vector((0.0, 0.0, 0.0))
    u[lri] = sign * math.cos(ang_pca)
    u.z = math.sin(ang_pca)
    proj = [((p - S).dot(u), p) for p in side]
    tmax = max(t for t, _ in proj)
    print(" side %+d n=%d S=(lat %.3f z %.3f fwd %.3f) pca=%.1fdeg tmax=%.3f" % (
        sign, len(side), sl, sz, sf, math.degrees(ang_pca), tmax))
    stations = []
    nb = 6
    for k in range(nb):
        a = tmax * k / nb
        b = tmax * (k + 1) / nb
        sel = [p for t, p in proj if a <= t <= b]
        if len(sel) < 4:
            continue
        stations.append({
            "t": (a + b) / 2,
            "lat": q([abs(p[lri] - centre) for p in sel], 0.5),
            "z": q([p.z for p in sel], 0.5),
            "fwd": q([p[fwi] for p in sel], 0.5),
            "thick": (max(p.z for p in sel) - min(p.z for p in sel)) / 2.0,
            "n": len(sel),
        })
    for s in stations:
        print("     t=%.3f lat=%.3f z=%.3f fwd=%+.3f thick=%.3f n=%d" % (
            s["t"], s["lat"], s["z"], s["fwd"], s["thick"], s["n"]))
    if stations:
        tip = stations[-1]
        dz = tip["z"] - stations[0]["z"]
        dl = tip["lat"] - stations[0]["lat"]
        print("     tip-angle=%.1f thick_med=%.3f" % (
            math.degrees(math.atan2(dz, dl)), q([s["thick"] for s in stations], 0.5)))
