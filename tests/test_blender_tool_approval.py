"""Regresi: approval khusus Extension BlenderCoder (per-extension, bukan Full Auto).

Kontrak yang diuji:
  1. `data/settings.json` -> `tool_approval.exempt_extensions` memuat
     `blender.coder` (setting global yang SUDAH ADA, bukan sistem approval baru).
  2. `enable_tool_group(group="blender")` + semua `blender.coder.*` (termasuk
     yang menulis output seperti thumbnail/export/cleanup_mesh/rig_auto_humanoid)
     -> ALLOW tanpa approval.
  3. Tool Blender BARU (nama arbitrari ber-namespace `blender.coder.`) ikut
     ALLOW tanpa setting ulang (pengecualian berbasis namespace).
  4. Tool di luar Blender + action UNKNOWN bawaan -> TETAP require_approval.
     (`enable_tool_group` sendiri AMAN untuk SEMUA grup: hanya menyalakan
     state grup tool per-task, tidak menulis file.)
  5. Guard workspace / path terlarang TIDAK dilonggarkan (DENY tetap DENY).
  6. Persisten: policy baru (restart / task baru) membaca setting yang sama.

Jalankan:
    python -m pytest tests/test_blender_tool_approval.py -q
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from agent_ai.config import settings as settings_mod  # noqa: E402
from agent_ai.permission import (  # noqa: E402
    PermissionConfig,
    PermissionManager,
    PermissionPolicy,
)
from agent_ai.permission.models import (  # noqa: E402
    ActionClass,
    ActionScope,
    MatrixAction,
    PolicyMode,
)

SETTINGS_FILE = PROJECT_ROOT / "data" / "settings.json"


def _manager() -> PermissionManager:
    return PermissionManager(policy=PermissionPolicy(PermissionConfig()))


# --------------------------------------------------------------------------- #
# 1. Setting global (per-extension)
# --------------------------------------------------------------------------- #
def test_setting_is_per_extension_in_global_settings_file():
    raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    assert raw.get("tool_approval", {}).get("exempt_extensions") == ["blender.coder"]

    cfg = settings_mod.tool_approval_config()
    assert cfg.exempt_extensions == ("blender.coder",)
    assert cfg.is_exempt("blender.coder.status") is True
    # Bukan Full Auto global: Extension lain tidak dikecualikan.
    assert cfg.is_exempt("unity3d.coder.project_scan") is False
    assert cfg.is_exempt("aether.playwright.browser_launch") is False
    assert cfg.is_exempt("write_file") is False


def test_setting_is_namespace_based_so_new_blender_tools_follow():
    cfg = settings_mod.tool_approval_config()
    assert cfg.is_exempt("blender.coder.fitur_baru_tahun_depan") is True


# --------------------------------------------------------------------------- #
# 2. enable_tool_group(blender) + semua tool blender.coder.*
# --------------------------------------------------------------------------- #
def test_enable_tool_group_blender_allowed_without_approval():
    d = _manager().check("enable_tool_group", {"group": "blender"})
    assert d.allowed is True
    assert d.requires_approval is False


@pytest.mark.parametrize(
    "tool_name",
    [
        "blender.coder.status",
        "blender.coder.inspect",
        "blender.coder.thumbnail",
        "blender.coder.export_glb",
        "blender.coder.cleanup_mesh",
        "blender.coder.rig_auto_humanoid",
        "blender.coder.fitur_baru_tahun_depan",
    ],
)
def test_blender_tools_allowed_without_approval(tool_name):
    d = _manager().check(
        tool_name,
        {"path": "ujian/model.fbx", "output_path": "ujian/out.glb", "output_dir": "ujian"},
    )
    assert d.allowed is True, d.reason
    assert d.requires_approval is False


# --------------------------------------------------------------------------- #
# 3. Di luar Blender: tetap seperti semula (minta approval)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "tool_name",
    [
        "unity3d.coder.project_scan",
        "aether.playwright.browser_launch",
        "some.totally_unknown_tool",
        "tool_ajaib_tanpa_kategori",
    ],
)
def test_non_blender_tools_still_require_approval(tool_name):
    d = _manager().check(tool_name, {"path": "x"})
    assert d.allowed is False
    assert d.requires_approval is True


@pytest.mark.parametrize("group", ["blender", "unity", "playwright"])
def test_enable_tool_group_never_requires_approval(group):
    """`enable_tool_group` hanya menyalakan state grup tool per-task (tidak
    menulis file / tidak menjalankan command) -> ALLOW tanpa approval untuk
    SEMUA grup, bukan hanya grup Extension yang di-exempt."""
    d = _manager().check("enable_tool_group", {"group": group})
    assert d.allowed is True, d.reason
    assert d.requires_approval is False
    assert d.action_class is ActionClass.READ_ONLY


def test_enable_tool_group_mixed_group_no_approval():
    d = _manager().check("enable_tool_group", {"group": ["blender", "unity"]})
    assert d.allowed is True
    assert d.requires_approval is False


# --------------------------------------------------------------------------- #
# 4. Guard workspace / path terlarang TIDAK dilonggarkan
# --------------------------------------------------------------------------- #
def test_workspace_guard_deny_is_not_exempted():
    from agent_ai.projects.permissions import ProjectPolicy

    policy = ProjectPolicy.default()
    matrix = policy.matrix
    # modify_files di LUAR workspace = DENY (default AETHER).
    assert matrix.rules[MatrixAction.MODIFY_FILES.value][ActionScope.OUTSIDE.value] is (
        PolicyMode.DENY
    )
    outside = str(PROJECT_ROOT.parent / "di_luar_workspace.glb")
    d = _manager().check(
        "blender.coder.save_scene",
        {"path": outside},
        workspace_root=str(PROJECT_ROOT),
        project_matrix=matrix,
    )
    # Tool dikecualikan approval, TAPI DENY tetap DENY.
    assert d.allowed is False
    assert d.requires_approval is False
    assert d.mode is PolicyMode.DENY


def test_write_file_forbidden_path_still_rejected_with_clear_error():
    from agent_ai.core.executor import ToolExecutor
    from agent_ai.core.types import ToolCall
    from agent_ai.tools.registry import build_registry

    registry = build_registry(root=str(PROJECT_ROOT))
    executor = ToolExecutor(registry=registry, permission_manager=_manager())
    payload = executor.execute_tool_call(
        ToolCall.create("write_file", {"path": "../keluar.txt", "content": "x"})
    )
    assert payload.is_success is False
    assert "di luar project root" in str(payload.output)


# --------------------------------------------------------------------------- #
# 5. Persisten sesudah restart / task baru
# --------------------------------------------------------------------------- #
def test_setting_persists_across_new_policy_instance():
    fresh = PermissionManager(policy=PermissionPolicy(PermissionConfig()))
    assert fresh.check("enable_tool_group", {"group": "blender"}).allowed is True
    assert fresh.check("blender.coder.rig_auto_humanoid", {"path": "a.fbx"}).allowed is True
    assert fresh.check("enable_tool_group", {"group": "unity"}).requires_approval is False
