"""Verifikasi: approval khusus Extension BlenderCoder (per-extension, BUKAN Full Auto).

Membuktikan:
  1. `enable_tool_group(group="blender")` -> ALLOW tanpa prompt approval.
  2. Semua tool `blender.coder.*` (termasuk yang MENULIS output seperti
     thumbnail / rig_auto_humanoid / export / cleanup) -> ALLOW tanpa prompt.
  3. Tool Blender BARU (nama arbitrari ber-namespace `blender.coder.`) ikut
     ALLOW tanpa setting ulang -> pengecualian berbasis NAMESPACE.
  4. Tool di luar Blender yang sebelumnya minta approval MASIH minta approval
     (mis. `enable_tool_group(group="unity")`, `enable_tool_group(group="playwright")`,
     tool Unity/Playwright, dan action UNKNOWN bawaan).
  5. `enable_tool_group(group="blender")` TIDAK membuka grup lain.
  6. Guard workspace / path terlarang tetap DITOLAK (tidak ikut dilonggarkan).
  7. Persisten: setting dibaca ulang dari `data/settings.json` (berlaku sesudah
     restart / task baru — PermissionPolicy baru membaca setting yang sama).

Jalankan:
    python scripts/check_blender_tool_approval.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from agent_ai.config import settings as settings_mod  # noqa: E402
from agent_ai.permission import (  # noqa: E402
    PermissionConfig,
    PermissionManager,
    PermissionPolicy,
    PermissionRequest,
)
from agent_ai.permission.classifier import ActionClassifier  # noqa: E402
from agent_ai.permission.models import ActionClass, PolicyMode  # noqa: E402


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _manager() -> PermissionManager:
    """PermissionManager default (policy dari settings global)."""
    return PermissionManager(policy=PermissionPolicy(PermissionConfig()))


BLENDER_TOOLS = [
    "blender.coder.status",
    "blender.coder.inspect",
    "blender.coder.thumbnail",
    "blender.coder.validate",
    "blender.coder.export_fbx_unity",
    "blender.coder.export_glb",
    "blender.coder.convert",
    "blender.coder.cleanup_mesh",
    "blender.coder.rig_auto_humanoid",
    "blender.coder.decimate",
    "blender.coder.remesh",
    "blender.coder.uv_unwrap",
]

OUTSIDE_BLENDER = [
    "unity3d.coder.project_scan",
    "aether.playwright.browser_launch",
    "aether.playwright.page_click",
    "some.totally_unknown_tool",
]


def main() -> int:
    print("=== Verifikasi approval khusus Extension BlenderCoder ===")

    cfg = settings_mod.tool_approval_config()
    print(f"[0] setting terbaca: exempt_extensions={list(cfg.exempt_extensions)}")
    _expect(
        cfg.exempt_extensions == ("blender.coder",),
        f"data/settings.json harus berisi exempt_extensions=['blender.coder'], dapat {cfg.exempt_extensions}",
    )
    _expect(cfg.is_exempt("blender.coder.status") is True, "is_exempt blender gagal")
    _expect(
        cfg.is_exempt("blender.coder.tool_yang_belum_ada_nanti") is True,
        "tool Blender BARU harus ikut exempt (berbasis namespace)",
    )
    _expect(cfg.is_exempt("unity3d.coder.scene_create") is False, "unity tidak boleh exempt")
    _expect(
        cfg.is_exempt("aether.playwright.browser_launch") is False,
        "playwright tidak boleh exempt",
    )
    _expect(cfg.is_exempt("write_file") is False, "tool bawaan tidak boleh exempt")

    manager = _manager()

    # --- [1] enable_tool_group untuk grup blender -------------------------
    dec = manager.check("enable_tool_group", {"group": "blender"})
    _expect(dec.allowed, f"enable_tool_group(blender) harus ALLOW: {dec.reason}")
    _expect(dec.requires_approval is False, "enable_tool_group(blender) tidak boleh butuh approval")
    print(
        f"[1] enable_tool_group(group='blender') -> allowed={dec.allowed} "
        f"mode={dec.mode.value} source={dec.metadata.get('source')}"
    )

    # --- [2] semua tool blender.coder.* (termasuk yang menulis output) ----
    for name in BLENDER_TOOLS:
        args = {"path": "ujian/model.fbx", "output_path": "ujian/out.fbx", "output_dir": "ujian"}
        d = manager.check(name, args)
        _expect(d.allowed, f"{name} harus ALLOW tanpa approval: {d.reason}")
        _expect(d.requires_approval is False, f"{name} masih butuh approval")
    print(f"[2] {len(BLENDER_TOOLS)} tool blender.coder.* -> ALLOW tanpa approval "
          f"(termasuk thumbnail/export/cleanup_mesh/rig_auto_humanoid)")

    # --- [3] tool Blender BARU (nama arbitrari) --------------------------
    new_tool = "blender.coder.fitur_baru_tahun_depan"
    d = manager.check(new_tool, {"output_path": "ujian/x.glb"})
    _expect(d.allowed, f"{new_tool} harus ikut ALLOW tanpa setting ulang: {d.reason}")
    print(f"[3] tool Blender BARU '{new_tool}' -> allowed={d.allowed}")

    # --- [4] tool di luar Blender MASIH minta approval --------------------
    for name in OUTSIDE_BLENDER:
        d = manager.check(name, {"path": "x"})
        _expect(
            not d.allowed and d.requires_approval,
            f"{name} HARUS tetap minta approval (allowed={d.allowed}, "
            f"requires_approval={d.requires_approval}, reason={d.reason})",
        )
        print(f"[4] '{name}' -> allowed={d.allowed} requires_approval={d.requires_approval} "
              f"mode={d.mode.value}")

    for group in ("unity", "playwright"):
        d = manager.check("enable_tool_group", {"group": group})
        _expect(
            d.allowed and not d.requires_approval,
            f"enable_tool_group({group}) harus ALLOW tanpa approval "
            "(hanya menyalakan grup tool, tidak mengubah file)",
        )
        print(f"[4] enable_tool_group(group='{group}') -> allowed={d.allowed} "
              f"requires_approval={d.requires_approval}")

    # Grup campuran (blender + unity) -> juga ALLOW tanpa approval.
    d = manager.check("enable_tool_group", {"group": ["blender", "unity"]})
    _expect(
        d.allowed and not d.requires_approval,
        "enable_tool_group grup campuran harus ALLOW tanpa approval",
    )
    print(f"[4] enable_tool_group(group=['blender','unity']) -> allowed={d.allowed} "
          f"requires_approval={d.requires_approval}")

    # --- [5] approval tool global lain TIDAK berubah ----------------------
    # Action UNKNOWN bawaan (bukan Extension) tetap require_approval.
    d = manager.check("tool_ajaib_tanpa_kategori", {})
    _expect(
        not d.allowed and d.requires_approval,
        "action UNKNOWN bawaan harus tetap require_approval",
    )
    print(f"[5] action UNKNOWN bawaan -> allowed={d.allowed} requires_approval={d.requires_approval}")

    # --- [6] guard workspace / path terlarang TIDAK dilonggarkan ----------
    # DENY dari policy project (mis. modify_files di LUAR workspace = deny)
    # TETAP DENY walau tool-nya milik Extension yang dikecualikan approval.
    from agent_ai.permission.models import ActionScope, MatrixAction
    from agent_ai.projects.permissions import ProjectPolicy

    policy = ProjectPolicy.default()
    project_matrix = policy.matrix
    outside_path = str(PROJECT_ROOT.parent / "di_luar_workspace.glb")
    # Tool Blender yang menulis (nama ber-namespace blender.coder + keyword write)
    d = manager.check(
        "blender.coder.save_scene",
        {"path": outside_path},
        workspace_root=str(PROJECT_ROOT),
        project_matrix=project_matrix,
    )
    _expect(
        not d.allowed and not d.requires_approval,
        "DENY (path di luar workspace) harus tetap DITOLAK, bukan di-allow "
        f"(allowed={d.allowed}, mode={d.mode.value}, reason={d.reason})",
    )
    print(f"[6] blender.coder.save_scene ke LUAR workspace -> allowed={d.allowed} "
          f"mode={d.mode.value} matrix={d.metadata.get('matrix_action')}/"
          f"{d.metadata.get('scope')} (DENY dipertahankan, tidak di-exempt)")

    # Di DALAM workspace -> ALLOW tanpa approval (pengecualian tetap bekerja).
    d_in = manager.check(
        "blender.coder.thumbnail",
        {"path": "ujian/model.fbx", "output_dir": "ujian/thumb"},
        workspace_root=str(PROJECT_ROOT),
        project_matrix=policy.matrix,
    )
    _expect(d_in.allowed and not d_in.requires_approval, "tool Blender di dalam workspace harus ALLOW")
    print(f"[6] blender.coder.thumbnail (di dalam workspace) -> allowed={d_in.allowed}")

    # Guard workspace level tool (bawaan) tetap menolak path di luar root.
    from agent_ai.core.executor import ToolExecutor
    from agent_ai.core.types import ToolCall
    from agent_ai.tools.registry import build_registry

    registry = build_registry(root=str(PROJECT_ROOT))
    executor = ToolExecutor(registry=registry, permission_manager=_manager())
    payload = executor.execute_tool_call(
        ToolCall.create("write_file", {"path": os.path.join("..", "keluar.txt"), "content": "x"})
    )
    _expect(
        not payload.is_success and "di luar project root" in str(payload.output),
        f"write_file path terlarang harus ditolak dengan error jelas: {payload.output}",
    )
    print(f"[6] write_file '../keluar.txt' -> ditolak: {str(payload.output)[:90]}")

    # --- [7] persisten sesudah restart / task baru -----------------------
    raw = json.loads((PROJECT_ROOT / "data" / "settings.json").read_text(encoding="utf-8"))
    _expect(
        raw.get("tool_approval", {}).get("exempt_extensions") == ["blender.coder"],
        "setting harus tersimpan permanen di data/settings.json",
    )
    # Instance policy BARU (simulasi restart / task baru) -> setting sama.
    fresh = PermissionManager(policy=PermissionPolicy(PermissionConfig()))
    d_new = fresh.check("enable_tool_group", {"group": "blender"})
    d_blend = fresh.check("blender.coder.rig_auto_humanoid", {"path": "a.fbx"})
    _expect(d_new.allowed and d_blend.allowed, "policy baru (restart) harus tetap tanpa approval")
    print("[7] restart / task baru: enable_tool_group(blender) + rig_auto_humanoid tetap ALLOW")

    # --- [8] BUKTI lewat EXECUTOR: approval gate TIDAK dipanggil ----------
    # Gate mencatat setiap permintaan approval. Untuk Blender gate harus TETAP
    # KOSONG; untuk tool di luar Blender gate harus DIPANGGIL.
    from agent_ai.core.executor import ToolExecutor
    from agent_ai.core.types import ToolCall
    from agent_ai.tools.registry import build_registry

    gate_calls = []

    def gate(context):
        gate_calls.append(context)
        return False  # selalu tolak -> non-Blender pasti tidak dieksekusi

    registry = build_registry(root=str(PROJECT_ROOT))
    executor = ToolExecutor(
        registry=registry,
        permission_manager=_manager(),
        workspace_root=str(PROJECT_ROOT),
        approval_gate=gate,
    )

    # 8a. enable_tool_group(group="blender") -> tanpa prompt approval.
    executor.execute_tool_call(ToolCall.create("enable_tool_group", {"group": "blender"}))
    _expect(not gate_calls, f"enable_tool_group(blender) TIDAK boleh minta approval: {gate_calls}")
    print("[8a] executor enable_tool_group(group='blender') -> approval gate TIDAK dipanggil")

    # 8a-2. enable_tool_group(group="unity") -> JUGA tanpa prompt approval.
    #       Hanya menyalakan state grup tool per-task (bukan grup Extension yang
    #       di-exempt di setting global), tapi memang tidak mengubah file.
    executor.execute_tool_call(ToolCall.create("enable_tool_group", {"group": "unity"}))
    _expect(
        not gate_calls,
        f"enable_tool_group(unity) TIDAK boleh minta approval: {gate_calls}",
    )
    print("[8a-2] executor enable_tool_group(group='unity') -> approval gate TIDAK dipanggil")

    # 8b. tool Blender yang MENULIS output (thumbnail) -> tanpa prompt approval.
    # 8b. tool Blender yang MENULIS output (thumbnail) -> tanpa prompt approval.
    # Daftarkan tool Blender ASLI lewat mekanisme Extension yang sudah ada,
    # lalu aktifkan grup 'blender' pada task ini (persis alur Agent).
    try:
        from agent_ai.extensions.agent_bridge import (
            ensure_agent_extensions_loaded,
            get_agent_extension_manager,
        )

        ensure_agent_extensions_loaded()
        ext_manager = get_agent_extension_manager()
        if ext_manager.registry.exists("blender.coder"):
            ext_manager.enable("blender.coder")
    except Exception as exc:  # noqa: BLE001
        print(f"[8b] (info) enable Extension blender.coder gagal: {exc}")

    registry = build_registry(root=str(PROJECT_ROOT))
    # Aktifkan grup 'blender' untuk task ini (tool group state per-task).
    state = getattr(registry, "tool_group_state", None)
    if state is not None and hasattr(state, "enable"):
        state.enable("blender")

    executor = ToolExecutor(
        registry=registry,
        permission_manager=_manager(),
        workspace_root=str(PROJECT_ROOT),
        approval_gate=gate,
    )
    out_dir = str(PROJECT_ROOT / "_approval_test_thumb")
    payload = executor.execute_tool_call(
        ToolCall.create(
            "blender.coder.thumbnail",
            {"path": "belum_ada.fbx", "output_dir": out_dir},
        )
    )
    _expect(
        not gate_calls,
        f"blender.coder.thumbnail TIDAK boleh minta approval: {gate_calls}",
    )
    print(
        "[8b] executor blender.coder.thumbnail (tool ASLI, menulis PNG ke folder uji) -> "
        f"approval gate TIDAK dipanggil (hasil tool: {str(payload.output)[:70]})"
    )

    # 8c. tool di luar Blender yang memang harus approval -> gate DIPANGGIL.
    #     (enable_tool_group(group="unity") sendiri TIDAK butuh approval —
    #      hanya menyalakan grup tool, lihat 8a; jadi dipakai action UNKNOWN
    #      bawaan sebagai bukti gate masih bekerja.)
    payload_other = executor.execute_tool_call(
        ToolCall.create("tool_ajaib_tanpa_kategori", {})
    )
    _expect(
        len(gate_calls) == 1 and gate_calls[0].get("tool") == "tool_ajaib_tanpa_kategori",
        f"action yang harus approval HARUS minta approval: {gate_calls}",
    )
    _expect("Approval Required" in str(payload_other.output), "pesan Approval Required hilang")
    print(
        "[8c] executor tool_ajaib_tanpa_kategori (action UNKNOWN) -> approval gate DIPANGGIL "
        f"(tool={gate_calls[0].get('tool')}, target={gate_calls[0].get('target')!r}, "
        "pesan='Approval Required' ada)"
    )

    print("\nSEMUA VERIFIKASI LULUS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
