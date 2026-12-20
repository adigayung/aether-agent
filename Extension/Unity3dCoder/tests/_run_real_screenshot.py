"""Bukti NYATA tool ``unity3d.coder.screenshot`` di project Unity test.

Jalankan manual (BUKAN pytest, karena ini benar-benar membuka Unity batchmode):
    python Extension/Unity3dCoder/tests/_run_real_screenshot.py

Yg dibuktikan:
1. Screenshot SampleScene dari Main Camera (default kamera utama) -> PNG di
   Assets/Screenshots/... ; dilaporkan path file, ukuran pixel (dibaca dari
   header PNG), dan ukuran file.
2. Screenshot kedua dengan ``position``/``rotation`` bebas (kamera SEMENTARA)
   -> sudut lain; dibuktikan Main Camera TIDAK berubah nilainya (transform +
   field kamera dibaca sebelum & sesudah lewat scene_parse read-only).
3. File scene ``SampleScene.unity`` TIDAK berubah (hash/ukuran sebelum == sesudah).
"""

from __future__ import annotations

import hashlib
import json
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXT_DIR = HERE.parent
REPO_ROOT = HERE.parents[2]

sys.path.insert(0, str(EXT_DIR / "tools"))
sys.path.insert(0, str(REPO_ROOT / "src"))

UNITY_PROJECT = r"I:\Projek_Simulator\My project"
UNITY_EXE = r"C:\Program Files\Unity\Hub\Editor\2022.3.20f1\Editor\Unity.exe"

SCENE_REL = "Assets/Scenes/SampleScene.unity"
SHOT_MAIN_REL = "Assets/Screenshots/AetherProof_MainCamera.png"
SHOT_FREE_REL = "Assets/Screenshots/AetherProof_FreePosition.png"


def _load_service():
    sys.path.insert(0, str(EXT_DIR / "services"))
    import unity_service  # noqa: F401

    return sys.modules["unity_service"].Unity3dCoderService()


def _load_tools():
    import screenshot_tools  # noqa: F401

    return sys.modules["screenshot_tools"]


def _png_size(path: Path):
    """Baca (width, height) dari header PNG (IHDR)."""
    data = path.read_bytes()[:24]
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _main_camera_state(service):
    """State Main Camera read-only: transform + field Camera (scene_parse)."""
    scene_path = Path(UNITY_PROJECT) / SCENE_REL
    parsed = service.scene_parse(str(scene_path))
    if parsed.get("status") != "ok":
        return {"error": parsed.get("reason")}
    state = {"found": False}
    for item in parsed.get("game_objects", []):
        if str(item.get("name", "")).strip() == "Main Camera":
            state["found"] = True
            state["file_id"] = item.get("file_id")
            state["components"] = list(item.get("components") or [])
    # Baca bagian YAML mentah objek Main Camera (Transform + Camera) apa adanya.
    import re

    text = scene_path.read_text(encoding="utf-8", errors="replace")
    docs = re.split(r"^--- !u!", text, flags=re.MULTILINE)
    captured = {}
    for doc in docs:
        if "\nGameObject:" in doc and "m_Name: Main Camera" in doc:
            go_id = doc.split("\n", 1)[0]
            captured["game_object_doc"] = go_id.split()[0]
            continue
    go_file_id = captured.get("game_object_doc", "")
    if go_file_id:
        for doc in docs:
            head = doc.split("\n", 1)[0]
            if "m_GameObject: {fileID: " + go_file_id + "}" not in doc:
                continue
            if doc.startswith("4 ") or "\nTransform:" in doc or "\nCamera:" in doc:
                lines = [
                    ln.strip()
                    for ln in doc.splitlines()
                    if ln.strip() and not ln.strip().startswith("m_ObjectHideFlags")
                ]
                key = "Transform" if "Transform:" in doc else "Camera"
                captured[key] = lines
    state["raw"] = captured
    return state


def main() -> int:
    service = _load_service()
    tools = _load_tools()
    scene_file = Path(UNITY_PROJECT) / SCENE_REL

    print("=" * 78)
    print("Screenshot tool — bukti nyata di project Unity test")
    print(f"project : {UNITY_PROJECT}")
    print(f"scene   : {scene_file}")
    print("=" * 78)

    sha_before = _sha(scene_file)
    size_before = scene_file.stat().st_size
    camera_before = _main_camera_state(service)
    print(f"[before] scene sha256 = {sha_before}")
    print(f"[before] scene size   = {size_before} bytes")
    print(f"[before] Main Camera  = {json.dumps(camera_before)[:1200]}")

    tool = tools.ScreenshotTool(service, root=UNITY_PROJECT)

    # --- 1. screenshot default (Main Camera) --------------------------------
    print()
    print("=" * 78)
    print("STEP 1 — screenshot SampleScene / Main Camera (default, kamera utama)")
    print("=" * 78)
    out_main = tool.execute(
        scene_path=SCENE_REL,
        output_path=SHOT_MAIN_REL,
        width=640,
        height=360,
        camera_name="Main Camera",
        editor_path=UNITY_EXE,
    )
    print(json.dumps(out_main, indent=2)[:3000])
    if out_main.get("status") != "ok":
        return 1
    main_png = Path(UNITY_PROJECT) / SHOT_MAIN_REL
    w, h = _png_size(main_png)
    print()
    print(f">>> PATH       : {main_png}")
    print(f">>> PIXEL      : {w} x {h}")
    print(f">>> FILE SIZE  : {main_png.stat().st_size} bytes")

    # --- 2. screenshot dengan kamera SEMENTARA (posisi bebas) ----------------
    print()
    print("=" * 78)
    print("STEP 2 — screenshot posisi bebas (kamera SEMENTARA, sudut lain)")
    print("=" * 78)
    out_free = tool.execute(
        scene_path=SCENE_REL,
        output_path=SHOT_FREE_REL,
        width=640,
        height=360,
        position={"x": 12.0, "y": 8.0, "z": -12.0},
        rotation={"x": 20.0, "y": 40.0, "z": 0.0},
        fov=55,
        editor_path=UNITY_EXE,
    )
    print(json.dumps(out_free, indent=2)[:3000])
    if out_free.get("status") != "ok":
        return 1
    free_png = Path(UNITY_PROJECT) / SHOT_FREE_REL
    fw, fh = _png_size(free_png)
    print()
    print(f">>> PATH       : {free_png}")
    print(f">>> PIXEL      : {fw} x {fh}")
    print(f">>> FILE SIZE  : {free_png.stat().st_size} bytes")
    print(f">>> TEMP CAMERA USED : {out_free.get('used_temporary_camera')}")
    print(f">>> CAMERA POSE      : {out_free.get('camera_position')} rot={out_free.get('camera_rotation')}")

    # --- 3. snapshot perbandingan ------------------------------------------
    print()
    print("=" * 78)
    print("STEP 3 — verifikasi: scene TIDAK berubah, Main Camera TIDAK berubah")
    print("=" * 78)
    sha_after = _sha(scene_file)
    size_after = scene_file.stat().st_size
    camera_after = _main_camera_state(service)
    print(f"[after] scene sha256 = {sha_after}")
    print(f"[after] scene size   = {size_after} bytes")
    print(f"[after] Main Camera  = {json.dumps(camera_after)[:1200]}")
    print()
    print(f">>> SCENE SHA256 SAMA  : {sha_before == sha_after}")
    print(f">>> SCENE SIZE SAMA    : {size_before == size_after}")
    print(f">>> MAIN CAMERA SAMA   : {camera_before == camera_after}")
    print()
    print("Ringkasan:")
    print(f" 1) {main_png}  {w}x{h}px  {main_png.stat().st_size} bytes")
    print(f" 2) {free_png}  {fw}x{fh}px  {free_png.stat().st_size} bytes")
    if not (sha_before == sha_after and size_before == size_after):
        print("!! SCENE BERUBAH !!")
        return 1
    if camera_before != camera_after:
        print("!! MAIN CAMERA BERUBAH !!")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
