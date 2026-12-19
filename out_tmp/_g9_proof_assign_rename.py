"""Headless proof for texture_assign + object_rename on the warung model."""
import importlib.util
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SVC = ROOT / "Extension" / "BlenderCoder" / "services" / "blender_service.py"
OUT = ROOT / "out_tmp"

spec = importlib.util.spec_from_file_location("_svc_proof", str(SVC))
mod = importlib.util.module_from_spec(spec)
sys.modules["_svc_proof"] = mod
spec.loader.exec_module(mod)


def make_png(path: Path, size: int = 8, rgba=(200, 120, 60, 255)) -> Path:
    def chunk(tag, data):
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    raw = b"".join(
        b"\x00" + bytes(rgba) * size for _ in range(size)
    )
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png)
    return path


svg_src = OUT / "warung_g7.glb"
tex = make_png(OUT / "_g9_tex_tembok.png")

svc = mod.BlenderCoderService(root=ROOT)

# 1. rename Tembok_xMin -> Dinding_Kiri
out1 = svc.object_rename(
    path=str(svg_src),
    output_path=str(OUT / "_g9_warung_renamed.blend"),
    overwrite=True,
    pairs=["Tembok_xMin=Dinding_Kiri"],
)
print("RENAME:", out1.get("status"), out1.get("reason", ""))
detail1 = out1.get("detail") or {}
print("  renamed:", detail1.get("renamed") or out1.get("renamed"))
print("  not_found:", detail1.get("not_found") or out1.get("not_found"))
print("  object_names:", detail1.get("object_names") or out1.get("object_names"))

# 2. assign PNG as base_color to material of the renamed wall
out2 = svc.texture_assign(
    path=str(OUT / "_g9_warung_renamed.blend"),
    output_path=str(OUT / "_g9_warung_textured.fbx"),
    outputs=[str(OUT / "_g9_warung_textured.blend")],
    overwrite=True,
    target="Dinding_Kiri",
    image_path=str(tex),
    map_type="base_color",
)
print("ASSIGN:", out2.get("status"), out2.get("reason", ""))
detail2 = out2.get("detail") or {}
print("  material_name:", detail2.get("material_name") or out2.get("material_name"))
print("  matched_by:", detail2.get("matched_by") or out2.get("matched_by"))
print("  added_nodes:", detail2.get("added_nodes") or out2.get("added_nodes"))
print("  linked_input:", detail2.get("linked_input") or out2.get("linked_input"))
print("  node_names:", detail2.get("node_names") or out2.get("node_names"))
print("  outputs:", out2.get("output_path"), out2.get("outputs"))

# 3. inspect the exported FBX again via our own script (no service inspect needed)
inspect_script = r'''
import bpy, sys, json
args = sys.argv[sys.argv.index("--") + 1:]
path = args[0]
if path.lower().endswith(".fbx"):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=path)
else:
    bpy.ops.wm.open_mainfile(filepath=path)
objs = sorted(o.name for o in bpy.data.objects)
mats = sorted(m.name for m in bpy.data.materials)
tex_info = []
for m in bpy.data.materials:
    if not m.use_nodes:
        continue
    for n in m.node_tree.nodes:
        if n.type == "TEX_IMAGE" and n.image is not None:
            links = [l.to_socket.name for l in m.node_tree.links if l.from_node == n]
            tex_info.append({"material": m.name, "node": n.name,
                             "image": n.image.name, "to": links})
print("<<<BLENDERCODER_JSON_BEGIN>>>")
print(json.dumps({"objects": objs, "materials": mats, "textures": tex_info}))
print("<<<BLENDERCODER_JSON_END>>>")
'''
(OUT / "_g9_inspect.py").write_text(inspect_script, encoding="utf-8")

for target in (OUT / "_g9_warung_textured.fbx", OUT / "_g9_warung_textured.blend"):
    res = svc.run_script(str(OUT / "_g9_inspect.py"), arguments=[str(target)])
    print("INSPECT", target.name, "ok=", res.get("ok"),
          res.get("reason", ""))
    payload = res.get("payload") or {}
    print("  objects:", payload.get("objects"))
    print("  materials:", payload.get("materials"))
    print("  textures:", payload.get("textures"))
