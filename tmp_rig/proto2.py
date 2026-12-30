"""Prototype of the new geometry arm detector (profile + outboard mesh flood)."""
import bpy, sys, os, math
from mathutils import Vector

BINS = 100
OUTSIDE_FACTOR = 1.05

args = sys.argv[sys.argv.index("--") + 1:]
path = args[0]
ext = os.path.splitext(path)[1].lower()
bpy.ops.wm.read_factory_settings(use_empty=True)
if ext == ".blend":
    bpy.ops.wm.open_mainfile(filepath=path)
elif ext in (".glb", ".gltf"):
    bpy.ops.import_scene.gltf(filepath=path)
m = [o for o in bpy.data.objects if o.type == 'MESH'][0]
mw = m.matrix_world
pts = [mw @ v.co for v in m.data.vertices]
xs = [p.x for p in pts]; ys = [p.y for p in pts]; zs = [p.z for p in pts]
zmin, zmax = min(zs), max(zs); H = zmax - zmin
lr = 0 if (max(xs) - min(xs)) >= (max(ys) - min(ys)) else 1
centre = sorted(p[lr] for p in pts)[len(pts) // 2]


def quant(vals, f):
    if not vals:
        return 0.0
    o = sorted(vals)
    i = int(f * (len(o) - 1))
    return o[max(0, min(len(o) - 1, i))]


step = H / BINS
buckets = [[] for _ in range(BINS)]
for p in pts:
    i = max(0, min(BINS - 1, int((p.z - zmin) / step)))
    buckets[i].append(abs(p[lr] - centre))
profile = []
for i, offs in enumerate(buckets):
    profile.append({"zrel": (i + 0.5) / BINS,
                    "n": len(offs),
                    "p50": quant(offs, .5), "p98": quant(offs, .98)})
reach = [r["p98"] for r in profile]
smooth = [sum(reach[max(0, i - 1):i + 2]) / len(reach[max(0, i - 1):i + 2]) for i in range(BINS)]
for r, s in zip(profile, smooth):
    r["reach"] = s

lower = [r["reach"] for r in profile if 0.08 <= r["zrel"] <= 0.32 and r["n"] >= 3]
body_half = sorted(lower)[len(lower) // 2]
print("H", round(H, 4), "lr", lr, "centre", round(centre, 4), "body_half", round(body_half, 4))

cap = body_half * 1.20
for i, offs in enumerate(buckets):
    inside = [o for o in offs if o <= cap] or offs
    profile[i]["torso"] = quant(inside, 0.95)
vals = [r["torso"] for r in profile]
sm = [sum(vals[max(0, i - 2):i + 3]) / len(vals[max(0, i - 2):i + 3]) for i in range(BINS)]
for r, v in zip(profile, sm):
    r["torso"] = v


def torso_at(z):
    i = int((z - zmin) / step)
    i = max(0, min(BINS - 1, i))
    return max(profile[i]["torso"], 0.02 * H)


outside = [abs(p[lr] - centre) > torso_at(p.z) * OUTSIDE_FACTOR for p in pts]
print("outside verts", sum(outside), "of", len(pts))

adj = [[] for _ in pts]
for e in m.data.edges:
    a, b = e.vertices
    adj[a].append(b); adj[b].append(a)

for sign in (-1.0, 1.0):
    cand = [i for i in range(len(pts)) if outside[i] and (pts[i][lr] - centre) * sign > 0]
    if not cand:
        print("side", sign, "no outboard verts")
        continue
    seed = max(cand, key=lambda i: abs(pts[i][lr] - centre))
    seen = {seed}; stack = [seed]; cluster = []
    while stack:
        i = stack.pop(); cluster.append(i)
        for j in adj[i]:
            if j in seen or not outside[j]:
                continue
            if (pts[j][lr] - centre) * sign <= 0:
                continue
            seen.add(j); stack.append(j)
    czs = [pts[i].z for i in cluster]
    clats = [abs(pts[i][lr] - centre) for i in cluster]
    cys = [pts[i][ys and 1] for i in cluster]
    print("side", sign, "seed", (round(pts[seed].z, 3), round(abs(pts[seed][lr] - centre), 3)),
          "cluster", len(cluster),
          "z", round(min(czs), 3), round(max(czs), 3),
          "lat", round(min(clats), 3), round(max(clats), 3),
          "y", round(min(cys), 3), round(max(cys), 3),
          "zrelspan", round((max(czs) - min(czs)) / H, 3))
    # lateral-bin median z fit
    lo, hi = min(clats), max(clats)
    pts_fit = []
    for k in range(6):
        a = lo + (hi - lo) * k / 6.0
        b = lo + (hi - lo) * (k + 1) / 6.0
        sel = [pts[i].z for i in cluster if a <= abs(pts[i][lr] - centre) <= b]
        if len(sel) >= 3:
            pts_fit.append((sum((a, b)) / 2.0, sorted(sel)[len(sel) // 2], len(sel)))
    if len(pts_fit) >= 2:
        dz = pts_fit[-1][1] - pts_fit[0][1]
        dx = pts_fit[-1][0] - pts_fit[0][0]
        print("   bins", [(round(a, 3), round(b, 3), n) for a, b, n in pts_fit],
              "angle", round(math.degrees(math.atan2(dz, dx)), 2))
