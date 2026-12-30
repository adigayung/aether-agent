"""Approval classifier: `enable_tool_group` + action inti aman lain (partial check).

Kontrak yang dibuktikan (lewat PermissionManager DAN lewat ToolExecutor):
  1. `enable_tool_group(group="blender")` -> ALLOW tanpa prompt approval.
  2. `enable_tool_group(group="unity")`   -> ALLOW tanpa prompt approval.
     (Keduanya hanya menyalakan state grup tool per-task di memori proses:
      tidak menulis/menghapus file, tidak menjalankan command, tidak network.)
  3. `ActionClassifier` mengklasifikasi `enable_tool_group` sebagai READ_ONLY
     (bukan UNKNOWN) -> tidak lagi jatuh ke `unknown = require_approval`.
  4. Action yang MEMANG harus approval (action UNKNOWN bawaan, tool Extension
     yang tidak di-exempt) TETAP minta approval — approval tidak dimatikan
     secara global dan `exempt_extensions` tidak diubah.
  5. Tool baca lain yang sebelumnya UNKNOWN (`diff_file`, `review_changes`)
     ikut READ_ONLY; tool yang MENULIS (`update_project_bible`,
     `refresh_project_map`) TIDAK dijadikan ALLOW.

Jalankan:
    python -m pytest tests/test_enable_tool_group_approval.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from agent_ai.permission import (  # noqa: E402
    PermissionConfig,
    PermissionManager,
    PermissionPolicy,
)
from agent_ai.permission.classifier import ActionClassifier  # noqa: E402
from agent_ai.permission.models import ActionClass  # noqa: E402


def _manager() -> PermissionManager:
    return PermissionManager(policy=PermissionPolicy(PermissionConfig()))


# --------------------------------------------------------------------------- #
# 1. Klasifikasi: enable_tool_group = READ_ONLY (bukan UNKNOWN)
# --------------------------------------------------------------------------- #
def test_classifier_marks_enable_tool_group_as_read_only():
    action_class = ActionClassifier().classify("enable_tool_group", {"group": "unity"})
    assert action_class is ActionClass.READ_ONLY
    assert action_class is not ActionClass.UNKNOWN


@pytest.mark.parametrize("group", ["blender", "unity", "playwright"])
def test_enable_tool_group_allowed_without_approval_for_every_group(group):
    d = _manager().check("enable_tool_group", {"group": group})
    assert d.allowed is True, d.reason
    assert d.requires_approval is False
    assert d.action_class is ActionClass.READ_ONLY


def test_enable_tool_group_mixed_groups_allowed_without_approval():
    d = _manager().check("enable_tool_group", {"group": ["blender", "unity"]})
    assert d.allowed is True, d.reason
    assert d.requires_approval is False


# --------------------------------------------------------------------------- #
# 2. Action inti aman yang sebelumnya UNKNOWN -> READ_ONLY
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("tool_name", ["diff_file", "review_changes"])
def test_read_only_core_tools_classified_read_only(tool_name):
    assert ActionClassifier().classify(tool_name) is ActionClass.READ_ONLY
    d = _manager().check(tool_name, {"path": "a.txt"})
    assert d.requires_approval is False


# --------------------------------------------------------------------------- #
# 3. Yang MEMANG harus approval TETAP minta approval
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "tool_name",
    [
        "tool_ajaib_tanpa_kategori",
        "some.totally_unknown_tool",
        "unity3d.coder.project_scan",
        "aether.playwright.browser_launch",
    ],
)
def test_action_that_must_require_approval_still_requires_approval(tool_name):
    d = _manager().check(tool_name, {"path": "x"})
    assert d.allowed is False
    assert d.requires_approval is True


def test_write_tools_are_not_turned_into_allow_by_this_change():
    classifier = ActionClassifier()
    assert classifier.classify("update_project_bible") is ActionClass.UNKNOWN
    assert classifier.classify("write_file") is ActionClass.WORKSPACE_WRITE
    assert classifier.classify("delete_file") is ActionClass.DELETE_MOVE
    assert classifier.classify("run_command") is ActionClass.COMMAND_EXECUTION


# --------------------------------------------------------------------------- #
# 4. Bukti lewat EXECUTOR: approval gate TIDAK dipanggil untuk enable_tool_group,
#    TAPI dipanggil untuk action yang memang harus approval.
# --------------------------------------------------------------------------- #
def _executor(gate):
    from agent_ai.core.executor import ToolExecutor
    from agent_ai.tools.registry import build_registry

    registry = build_registry(root=str(PROJECT_ROOT))
    return ToolExecutor(
        registry=registry,
        permission_manager=_manager(),
        workspace_root=str(PROJECT_ROOT),
        approval_gate=gate,
    )


def test_executor_enable_tool_group_blender_and_unity_do_not_prompt_approval():
    from agent_ai.core.types import ToolCall

    gate_calls = []

    def gate(context):
        gate_calls.append(context)
        return False

    executor = _executor(gate)

    executor.execute_tool_call(ToolCall.create("enable_tool_group", {"group": "blender"}))
    assert gate_calls == [], f"enable_tool_group(blender) tidak boleh minta approval: {gate_calls}"

    executor.execute_tool_call(ToolCall.create("enable_tool_group", {"group": "unity"}))
    assert gate_calls == [], f"enable_tool_group(unity) tidak boleh minta approval: {gate_calls}"


def test_executor_tool_that_must_ask_approval_still_prompts():
    from agent_ai.core.types import ToolCall

    gate_calls = []

    def gate(context):
        gate_calls.append(context)
        return False

    executor = _executor(gate)

    payload = executor.execute_tool_call(
        ToolCall.create("tool_ajaib_tanpa_kategori", {})
    )
    assert len(gate_calls) == 1
    assert gate_calls[0].get("tool") == "tool_ajaib_tanpa_kategori"
    assert "Approval Required" in str(payload.output)
    assert payload.is_success is False
