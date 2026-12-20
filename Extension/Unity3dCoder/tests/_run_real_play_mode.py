"""Bukti NYATA tool ``unity3d.coder.play_mode`` di project Unity test.

Jalankan manual (BUKAN pytest, karena ini benar-benar membuka Unity batchmode):
    python Extension/Unity3dCoder/tests/_run_real_play_mode.py

Yg dibuktikan:
1. Play SampleScene 5 detik -> laporkan frame + error + screenshot akhir.
2. Jalur error: file script SEMENTARA memicu Debug.LogError + exception saat
   play -> tool menangkap dan melaporkannya; lalu file sementara dihapus dan
   project dibuktikan kembali sama seperti semula (tree Assets + hash scene).
3. Bukti bersih: tidak ada folder Assets/AetherPlayModeTemp, tidak ada
   Temp/UnityLockfile sisa, tidak ada file sementara lain.
"""

from __future__ import annotations

import hashlib
import json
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
SHOT_REL = "Assets/Screenshots/AetherProof_PlayEnd.png"

TEMP_ERR_SCRIPT_REL = "Assets/Scripts/AetherProofTempError.cs"


def _load_service():
    sys.path.insert(0, str(EXT_DIR / "services"))
    import unity_service  # noqa: F401

    return sys.modules["unity_service"].Unity3dCoderService()


def _load_tools():
    import play_mode_tools  # noqa: F401

    return sys.modules["play_mode_tools"]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assets_snapshot(root: Path):
    """Daftar relatif file di Assets/ (tanpa .meta) -> untuk bukti bersih."""
    assets = root / "Assets"
    files = []
    for path in sorted(assets.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel.endswith(".meta"):
            continue
        if rel == SCENE_REL or rel == SHOT_REL:
            continue  # scene diverifikasi lewat hash; screenshot memang hasil tool
        files.append(rel)
    return files


def _temp_leftovers(root: Path):
    leftovers = []
    if (root / "Assets" / "AetherPlayModeTemp").exists():
        leftovers.append("Assets/AetherPlayModeTemp")
    if (root / "Assets" / "AetherPlayModeTemp.meta").exists():
        leftovers.append("Assets/AetherPlayModeTemp.meta")
    if (root / "Temp" / "UnityLockfile").exists():
        leftovers.append("Temp/UnityLockfile")
    if (root / TEMP_ERR_SCRIPT_REL).exists():
        leftovers.append(TEMP_ERR_SCRIPT_REL)
    if (root / (TEMP_ERR_SCRIPT_REL + ".meta")).exists():
        leftovers.append(TEMP_ERR_SCRIPT_REL + ".meta")
    return leftovers


def main() -> int:
    service = _load_service()
    tools = _load_tools()
    root = Path(UNITY_PROJECT)
    scene_file = root / SCENE_REL
    shot_file = root / SHOT_REL
    tool = tools.PlayModeTool(service, root=UNITY_PROJECT)

    print("=" * 78)
    print("play_mode — bukti nyata di project Unity test")
    print(f"project : {UNITY_PROJECT}")
    print(f"scene   : {scene_file}")
    print("=" * 78)

    scene_sha_before = _sha(scene_file)
    scene_size_before = scene_file.stat().st_size
    assets_before = _assets_snapshot(root)
    print(f"[before] scene sha256 = {scene_sha_before}")
    print(f"[before] scene size   = {scene_size_before} bytes")
    print(f"[before] assets files = {len(assets_before)}")
    print(f"[before] leftovers    = {_temp_leftovers(root)}")

    # ------------------------------------------------------------------ STEP 1
    print()
    print("=" * 78)
    print("STEP 1 — Play SampleScene 5 detik + screenshot di akhir + check object")
    print("=" * 78)
    if shot_file.exists():
        shot_file.unlink()
    out1 = tool.execute(
        scene_path=SCENE_REL,
        duration_seconds=5,
        timeout_seconds=180,
        screenshot_path=SHOT_REL,
        check_objects=["Main Camera"],
        editor_path=UNITY_EXE,
    )
    print(json.dumps(out1, indent=2, default=str)[:4000])
    print()
    print(f">>> status        : {out1.get('status')}")
    print(f">>> played_seconds: {out1.get('played_seconds')}")
    print(f">>> frames        : {out1.get('frames')}")
    print(f">>> error_count   : {out1.get('error_count')}")
    print(f">>> errors        : {json.dumps(out1.get('errors'), indent=2)[:1500]}")
    print(f">>> object_checks : {json.dumps(out1.get('object_checks'))}")
    print(f">>> screenshot    : {out1.get('screenshot_path')} "
          f"({out1.get('screenshot_bytes')} bytes)")
    step1_ok = (
        out1.get("status") in ("ok", "played_with_errors")
        and int(out1.get("frames") or 0) > 0
        and float(out1.get("played_seconds") or 0) > 4.0
        and shot_file.is_file()
    )
    print(f">>> STEP 1 OK?    : {step1_ok}")

    # ------------------------------------------------------------------ STEP 2
    print()
    print("=" * 78)
    print("STEP 2 — jalur error: picu LogError + exception saat play (temporary)")
    print("=" * 78)
    err_script = root / TEMP_ERR_SCRIPT_REL
    err_script.parent.mkdir(parents=True, exist_ok=True)
    err_script.write_text(
        "using System;\n"
        "using UnityEngine;\n"
        "using UnityEngine.SceneManagement;\n"
        "// TEMPORARY proof script for AETHER play_mode error-path (deleted again).\n"
        "public static class AetherProofTempError\n"
        "{\n"
        "    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.BeforeSceneLoad)]\n"
        "    static void Boot()\n"
        "    {\n"
        "        SceneManager.sceneLoaded += OnSceneLoaded;\n"
        "    }\n"
        "\n"
        "    static void OnSceneLoaded(Scene scene, LoadSceneMode mode)\n"
        "    {\n"
        "        Debug.LogError(\"AETHER_PROOF_ERROR: sengaja dipicu untuk bukti play_mode\");\n"
        "        Debug.LogException(new InvalidOperationException(\n"
        "            \"AETHER_PROOF_EXCEPTION: sengaja dipicu untuk bukti play_mode\"));\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    print(f"[temp] wrote {err_script}")
    try:
        out2 = tool.execute(
            scene_path=SCENE_REL,
            duration_seconds=3,
            timeout_seconds=180,
            editor_path=UNITY_EXE,
        )
    finally:
        for path in (err_script, Path(str(err_script) + ".meta")):
            if path.is_file():
                path.unlink()
                print(f"[temp] removed {path}")
    print(json.dumps(out2, indent=2, default=str)[:4000])
    print()
    print(f">>> status      : {out2.get('status')}")
    print(f">>> error_count : {out2.get('error_count')}")
    errors2 = out2.get("errors") or []
    messages2 = [str(e.get("message") or "") for e in errors2 if isinstance(e, dict)]
    print(f">>> error msgs  : {messages2}")
    caught_error = any("AETHER_PROOF_ERROR" in m for m in messages2)
    caught_exception = any("AETHER_PROOF_EXCEPTION" in m for m in messages2)
    has_stack = any(str(e.get("stack_trace") or "").strip() for e in errors2
                    if isinstance(e, dict))
    step2_ok = (
        out2.get("status") == "played_with_errors"
        and caught_error
        and caught_exception
        and has_stack
    )
    print(f">>> caught LogError  : {caught_error}")
    print(f">>> caught Exception : {caught_exception}")
    print(f">>> has stack trace  : {has_stack}")
    print(f">>> STEP 2 OK?       : {step2_ok}")

    # ------------------------------------------------------------------ STEP 3
    print()
    print("=" * 78)
    print("STEP 3 — bukti bersih: scene & Assets kembali seperti semula")
    print("=" * 78)
    scene_sha_after = _sha(scene_file)
    scene_size_after = scene_file.stat().st_size
    assets_after = _assets_snapshot(root)
    leftovers = _temp_leftovers(root)
    print(f"[after] scene sha256 = {scene_sha_after}")
    print(f"[after] scene size   = {scene_size_after} bytes")
    print(f"[after] assets files = {len(assets_after)}")
    print(f"[after] leftovers    = {leftovers}")
    print()
    print(f">>> SCENE SHA256 SAMA : {scene_sha_before == scene_sha_after}")
    print(f">>> SCENE SIZE SAMA   : {scene_size_before == scene_size_after}")
    print(f">>> ASSETS SAMA       : {assets_before == assets_after}")
    print(f">>> NO LEFTOVERS      : {leftovers == []}")
    if assets_before != assets_after:
        print("   before-only:", sorted(set(assets_before) - set(assets_after)))
        print("   after-only :", sorted(set(assets_after) - set(assets_before)))
    clean_ok = (
        scene_sha_before == scene_sha_after
        and scene_size_before == scene_size_after
        and assets_before == assets_after
        and leftovers == []
    )

    print()
    print("=" * 78)
    print(f"RINGKASAN: step1={step1_ok} step2={step2_ok} clean={clean_ok}")
    print(f"  screenshot: {shot_file} ({shot_file.stat().st_size if shot_file.is_file() else 0} bytes)")
    print("=" * 78)
    return 0 if (step1_ok and step2_ok and clean_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
