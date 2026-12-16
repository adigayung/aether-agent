"""Bukti nyata: unity_tools.py hasil pecah jalan lewat extension.py di Unity project.

Bukan pytest -- dijalankan sebagai script: python test_unity_real.py [unity_project]

Jalur yang diuji = jalur AETHER beneran:
  extension.py -> Unity3dCoderExtension.enable(context) -> _register_tools()
  -> _load_local("tools/unity_tools.py") -> build_unity_tools / builder lain
  -> context.tools.register(tool) -> ToolRegistry.execute(...)
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent          # Extension/Unity3dCoder/tools
EXT_DIR = HERE.parent                           # Extension/Unity3dCoder

# modul pecahan diimpor dengan nama top-level (scene_tools, prefab_tools, ...)
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from agent_ai.tools.registry import ToolRegistry  # noqa: E402


def load_extension_module():
    spec = importlib.util.spec_from_file_location(
        "_aether_unity3d_coder_extension", str(EXT_DIR / "extension.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _Config:
    def __init__(self, values):
        self._v = dict(values)

    def get(self, key, default=None):
        return self._v.get(key, default)


class _Tools:
    """Minimal padanan ToolsFacade: kumpulkan tool yang di-register."""

    def __init__(self):
        self.registered = []

    def register(self, tool):
        self.registered.append(tool)
        return tool


class _Context:
    def __init__(self, editor_path):
        self.tools = _Tools()
        self.config = _Config({"editor_path": editor_path})
        self.storage = None


def load_tools_via_extension(editor_path: str, root: str | None = None):
    ext_mod = load_extension_module()
    ext = ext_mod.Unity3dCoderExtension()
    ctx = _Context(editor_path)
    # root di-inject dari registry AETHER (build_registry(root=...)), sama seperti
    # jalur nyata; tanpa ini guard memakai default root AETHER.
    ext.enable(ctx, root=root)
    return ext, ctx


def main() -> int:
    unity_project = Path(
        sys.argv[1] if len(sys.argv) > 1 else r"I:\Projek_Simulator\My project"
    )
    editor_path = sys.argv[2] if len(sys.argv) > 2 else (
        r"C:\Program Files\Unity\Hub\Editor\2022.3.20f1\Editor\Unity.exe"
    )

    print("=" * 72)
    print("STEP 1 — jumlah tool yang ke-load lewat extension.py (jalur AETHER)")
    print("=" * 72)
    ext, ctx = load_tools_via_extension(editor_path, root=str(unity_project))
    names = [getattr(t, "name", "<no-name>") for t in ctx.tools.registered]
    print(f"TOTAL ter-register lewat context.tools.register = {len(names)}")
    for i, n in enumerate(names, 1):
        print(f"  {i:>2}. {n}   [{type(ctx.tools.registered[i-1]).__module__}]")

    # hitung per kelompok berdasarkan daftar kelas di unity_tools
    import unity_tools as u  # noqa: E402

    core = [c.__name__ for c in u.TOOL_CLASSES]
    extra = [c.__name__ for c in u.EXTRA_TOOL_CLASSES]
    setting = [c.__name__ for c in u.SETTING_TOOL_CLASSES]
    print(f"\nTOOL_CLASSES={len(core)} EXTRA_TOOL_CLASSES={len(extra)} "
          f"SETTING_TOOL_CLASSES={len(setting)} -> total kontrak = "
          f"{len(core) + len(extra) + len(setting)}")
    reg_types = {type(t).__name__ for t in ctx.tools.registered}
    missing = [c for c in core + extra + setting if c not in reg_types]
    print(f"KELAS YANG HILANG dari registry: {missing or 'TIDAK ADA'}")

    print()
    print("=" * 72)
    print("STEP 2a — ProjectScanTool (baca/scane project Unity nyata)")
    print("=" * 72)
    registry = ToolRegistry()
    tools_by_name = {t.name: t for t in ctx.tools.registered}
    scan = tools_by_name["unity3d.coder.project_scan"]
    scan.with_root(str(unity_project))
    registry.register(scan)
    scan_out = registry.execute(
        "unity3d.coder.project_scan", {"project_root": str(unity_project)}
    )
    print(json.dumps(scan_out, indent=2)[:2500])

    print()
    print("=" * 72)
    print("STEP 2b — TerrainCreateTool (bikin 1 objek Terrain di scene)")
    print("=" * 72)

    # --- BUKTI BUG IMPORT (in-memory only, file TIDAK diubah) -------------
    # prefab_tools.py memakai _require_path_argument (baris 657),
    # _scene_name_candidates (baris 662) dan DEFAULT_SCENE_REL (baris 640)
    # tanpa pernah mengimpornya -> NameError saat tool scene/prefab/terrain
    # dijalankan. Di sini nama itu disuntik di MEMORI saja (file tidak diubah)
    # supaya pembuktian tool di Unity tetap bisa dilanjutkan.
    import prefab_tools as _pf
    import scene_tools as _st
    import ui_build_save_tools as _ub
    _patched = []
    for _n, _v in (
        ("_require_path_argument", _st._require_path_argument),
        ("_scene_name_candidates", u._scene_name_candidates),
        ("DEFAULT_SCENE_REL", _ub.DEFAULT_SCENE_REL),
    ):
        if not hasattr(_pf, _n):
            setattr(_pf, _n, _v)
            _patched.append(_n)
    print(f"[in-memory patch prefab_tools] {_patched} "
          "(dibutuhkan hanya karena BUG IMPORT di prefab_tools.py)")


    scene_file = unity_project / "Assets" / "Scenes" / "SampleScene.unity"
    before = scene_file.stat().st_size if scene_file.exists() else None
    terrain = tools_by_name["unity3d.coder.terrain_create"]
    terrain.with_root(str(unity_project))
    registry.register(terrain)
    terrain_name = "Terrain_AetherProof"
    terrain_out = registry.execute(
        "unity3d.coder.terrain_create",
        {
            "scene_name": "Assets/Scenes/SampleScene.unity",
            "terrain_name": terrain_name,
            "width": 50,
            "length": 50,
            "height_max": 5,
            "editor_path": editor_path,
        },
    )
    print(json.dumps(terrain_out, indent=2)[:4000])

    after = scene_file.stat().st_size if scene_file.exists() else None
    print(f"\nSampleScene.unity size: before={before} after={after}")
    if terrain_out.get("log_path"):
        log = Path(terrain_out["log_path"])
        print(f"log Unity: {log} exists={log.exists()}")
        if log.exists():
            hits = [
                ln for ln in log.read_text(errors="replace").splitlines()
                if "Terrain" in ln or "AetherTools_TerrainCreate" in ln
                or "error" in ln.lower()
            ]
            print("--- potongan log ---")
            for ln in hits[:25]:
                print("   ", ln)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
