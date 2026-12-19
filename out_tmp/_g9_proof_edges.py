"""Edge proof: name collision suffix, missing name report, normal map node."""
import importlib.util, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
SVC = ROOT / "Extension" / "BlenderCoder" / "services" / "blender_service.py"
spec = importlib.util.spec_from_file_location("_svc_edge", str(SVC))
mod = importlib.util.module_from_spec(spec); sys.modules["_svc_edge"] = mod
spec.loader.exec_module(mod)
svc = mod.BlenderCoderService(root=ROOT)
OUT = ROOT / "out_tmp"

# collision: rename Tembok_yMin -> Lantai (Lantai exists) + missing name
out = svc.object_rename(
    path=str(OUT / "_g9_warung_renamed.blend"),
    output_path=str(OUT / "_g9_collision.blend"),
    overwrite=True,
    pairs=["Tembok_yMin=Lantai", "TidakAda=Nama"],
)
d = out.get("detail") or {}
print("COLLISION status:", out.get("status"), out.get("reason", ""))
print("  renamed:", d.get("renamed"))
print("  not_found:", d.get("not_found"))

# normal map through Normal Map node, matched by material name
out2 = svc.texture_assign(
    path=str(OUT / "_g9_collision.blend"),
    output_path=str(OUT / "_g9_normal.blend"),
    overwrite=True,
    target="MAT_Tembok_xPlus",
    image_path=str(OUT / "_g9_tex_tembok.png"),
    map_type="normal",
)
d2 = out2.get("detail") or {}
print("NORMAL status:", out2.get("status"), out2.get("reason", ""))
print("  material:", d2.get("material_name"), "matched_by:", d2.get("matched_by"))
print("  added_nodes:", d2.get("added_nodes"), "linked:", d2.get("linked_input"),
      "principled_created:", d2.get("principled_created"))

# missing object/material -> error listing what exists
out3 = svc.texture_assign(
    path=str(OUT / "_g9_collision.blend"),
    output_path=str(OUT / "_g9_missing.blend"),
    overwrite=True,
    target="NggakAda",
    image_path=str(OUT / "_g9_tex_tembok.png"),
)
print("MISSING status:", out3.get("status"))
print("  reason:", (out3.get("reason") or "")[:400])
