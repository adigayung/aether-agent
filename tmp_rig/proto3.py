"""Prototype 3: profile -> torso ref -> head/neck -> arm candidates -> pose angle.

Prints candidate metrics for several poses so thresholds can be chosen from data
(no hardcoded per-model numbers).
"""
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
### axis choice: mesh width including outstretched arms can beat depth -> use the
### axis with the larger extent only as a *guess*, then the "lateral" axis is the
### one where the outer lobes are symmetric around the median.
lri = 0 if (max(xs) - min(xs)) >= (max(ys) - min(ys)) else 1
fwi = 1 - lri
centre = sorted(p[lri] for p in pts)[len(pts) // 2]


def q(values, f):
    o = sorted(values)
    if not o:
        return 0.0
    return o[max(0, min(len(o) - 1, int(f * (len(o) - 1))))]


step = H / BINS
buckets = [[] for _ in range(BINS)]
for p in pts:
    i = max(0, min(BINS - 1, int((p.z - zmin) / step)))
    buckets[i].append(p)
reach = []
for b in buckets:
    reach.append(q([abs(p[lri] - centre) for p in b], 0.98) if b else 0.0)
smooth = [sum(reach[max(0, i - 1):i + 2]) / len(reach[max(0, i - 1):i + 2]) for i in range(BINS)]

lower = [smooth[i] for i in range(BINS) if 0.08 <= (i + 0.5) / BINS <= 0.34 and buckets[i]]
torso_ref = sorted(lower)[len(lower) // 2] if lower else 0.12 * H
print("[%s] H=%.4f lr=%d centre=%.4f torso_ref=%.4f ratioH/ref=%.2f" % (
    label, H, lri, centre, torso_ref, H / max(torso_ref, 1e-6)))

# ---- head base / neck dip --------------------------------------------------
g = max(range(int(0.40 * BINS), BINS), key=lambda i: smooth[i])
head_base_i = None
for i in range(g - 1, int(0.30 * BINS), -1):
    if smooth[i] <= 0.93 * smooth[g]:
        window = range(i + 1, min(BINS, i + int(0.08 * BINS) + 2))
        if any(smooth[j] >= 1.10 * smooth[i] for j in window):
            head_base_i = i
            break
neck_zrel = (head_base_i + 0.5) / BINS if head_base_i is not None else 0.845
print("   global widest zrel=%.3f reach=%.4f ; neck dip zrel=%s" % (
    (g + 0.5) / BINS, smooth[g], round(neck_zrel, 3) if head_base_i is not None else "none"))
neck_z = zmin + neck_zrel * H
neck_z = min(neck_z, zmin + 0.845 * H)

# ---- arm candidates -------------------------------------------------------
band = [p for p in pts if zmin + 0.10 * H <= p.z < neck_z]
cands = [p for p in band if abs(p[lri] - centre) > torso_ref * 1.02]
print("   candidates=%d band=%d neck_z=%.4f (zrel %.3f)" % (
    len(cands), len(band), neck_z, (neck_z - zmin) / H))
if not cands:
    print("   no candidates")
    raise SystemExit


def pca_deg(group):
    n = float(len(group))
    if n < 3:
        return None
    ml = sum(p[lri] for p in group) / n
    mz = sum(p.z for p in group) / n
    sll = sum((p[lri] - ml) ** 2 for p in group)
    szz = sum((p.z - mz) ** 2 for p in group)
    slz = sum((p[lri] - ml) * (p.z - mz) for p in group)
    if sll + szz <= 1e-12:
        return None
    ang = 0.5 * math.atan2(2 * slz, sll - szz)
    deg = abs(math.degrees(ang))
    return 180.0 - deg if deg > 90.0 else deg


mz_all = q([p.z for p in cands], 0.5)
ml_all = q([abs(p[lri] - centre) for p in cands], 0.5)
for label_variant, cond in (
    ("raw", lambda p: True),
    ("lat>1.05ref", lambda p: abs(p[lri] - centre) > torso_ref * 1.05),
    ("lat>1.15ref", lambda p: abs(p[lri] - centre) > torso_ref * 1.15),
    ("window", lambda p: abs(p.z - mz_all) <= 0.10 * H),
    ("lat1.05+win", lambda p: abs(p[lri] - centre) > torso_ref * 1.05 and abs(p.z - mz_all) <= 0.10 * H),
    ("lat1.10+win2", lambda p: abs(p[lri] - centre) > torso_ref * 1.10 and abs(p.z - mz_all) <= 0.14 * H),
):
    per_side = []
    for sign in (-1.0, 1.0):
        group = [p for p in cands if (p[lri] - centre) * sign > 0 and cond(p)]
        d = pca_deg(group)
        if d is not None:
            per_side.append((round(d, 1), len(group)))
    print("   PCA %-13s %s" % (label_variant, per_side))

# ---- station medians (arm centre per lateral station) ---------------------
for sign in (-1.0, 1.0):
    side = [p for p in cands if (p[lri] - centre) * sign > 0]
    lats = sorted(abs(p[lri] - centre) for p in side)
    lo, hi = lats[int(0.02 * len(lats))], lats[-1]
    stations = []
    n = 8
    for k in range(n):
        a = lo + (hi - lo) * k / n
        b = lo + (hi - lo) * (k + 1) / n
        s = [p for p in side if a <= abs(p[lri] - centre) <= b]
        if len(s) < 5:
            continue
        stations.append({
            "lat": (a + b) / 2,
            "z50": q([p.z for p in s], 0.5),
            "zmin": min(p.z for p in s),
            "z90": q([p.z for p in s], 0.90),
            "n": len(s),
            "fwd": q([p[fwi] for p in s], 0.5),
        })
    print("   side %+d stations %d" % (sign, len(stations)))
    for s in stations:
        print("      lat=%.3f z50=%.3f zmin=%.3f z90=%.3f fwd=%+.3f n=%d" % (
            s["lat"], s["z50"], s["zmin"], s["z90"], s["fwd"], s["n"]))
    if len(stations) >= 3:
        for key in ("z50", "zmin"):
            use = [s for s in stations if s["lat"] >= torso_ref * 1.10]
            if len(use) < 2:
                use = stations
            dx = use[-1]["lat"] - use[0]["lat"]
            dz = use[-1][key] - use[0][key]
            print("      axis(%s, lat>=1.10ref, n=%d): dz=%.3f dx=%.3f angle=%.1f" % (
                key, len(use), dz, dx, math.degrees(math.atan2(dz, dx))))
