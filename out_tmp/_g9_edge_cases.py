"""Edge-case proof headless: target hilang, image hilang, nama tabrakan."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SVC = ROOT / "Extension" / "BlenderCoder" / "services" / "blender_service.py"
OUT = ROOT / "out_tmp"

spec = importlib.util.spec_from_file_location("_svc_edge", str(SVC))
mod = importlib.util.module_from_spec(spec)
sys.modules["_svc_edge"] = mod
spec.loader.exec_module(mod)

svc = mod.BlenderCoderService(root=ROOT)
src = OUT / "warung_g7.glb"

# 1) texture_assign: target tidak ada -> error menyebutkan yang ada
out = svc.texture_assign(
    path=str(src), output_path=str(OUT / "_g9_edge_out.fbx"),
    target="TidakAdaObjek", image_path=str(OUT / "_g9_tex_tembok.png"),
)
print("MISSING TARGET:", out.get("status"), "|", out.get("reason", "")[:220])

# 2) texture_assign: file gambar tidak ada -> error jelas
out = svc.texture_assign(
    path=str(src), output_path=str(OUT / "_g9_edge_out.fbx"),
    target="Tembok_xMin", image_path=str(OUT / "_g9_tex_hilang.png"),
)
print("MISSING IMAGE:", out.get("status"), "|", out.get("reason", "")[:160])

# 3) object_rename: nama lama tidak ketemu dilaporkan, tidak diam
out = svc.object_rename(
    path=str(src), output_path=str(OUT / "_g9_edge_out.blend"),
    pairs=["ObjekHilang=Apapun", "Tembok_xMin=Tembok_xPlus"],
)
detail = out.get("detail") or {}
print("NOT FOUND:", detail.get("not_found"))
print("COLLISION RENAMED:", detail.get("renamed"))

# 4) bulk find/replace massal tetap jalan
out = svc.object_rename(
    path=str(src), output_path=str(OUT / "_g9_edge_bulk.blend"),
    find_text="Atap", replace_text="Roof",
)
detail = out.get("detail") or {}
print("BULK COUNT:", detail.get("renamed_count"),
      "| SAMPLE:", [r["final"] for r in (detail.get("renamed") or [])[:2]])
