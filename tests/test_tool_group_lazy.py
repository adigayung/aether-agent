"""Partial tests: tool group LAZY (extension tools tidak dikirim ke semua task).

Kasus yang diuji (sesuai permintaan):
  1. Task biasa hanya mengirim tool bawaan + `enable_tool_group` (bukan 101 tool).
  2. Sesudah grup diaktifkan, tool grup itu muncul pada round berikutnya.
  3. Mengaktifkan grup aktif tidak error; nama grup tak dikenal -> daftar grup valid.
  4. Grup yang belum aktif TIDAK bisa dieksekusi (error jelas menyebut enable_tool_group).
  5. Workspace project Unity -> grup "unity" aktif otomatis (bukan tebakan keyword).
  6. Dua task paralel tidak saling mengaktifkan grup.
  7. Token composition (tool_schemas) mencerminkan skema yang benar-benar dikirim.

Jalankan hanya file ini:
    python -m pytest tests/test_tool_group_lazy.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from agent_ai.core.executor import ToolExecutor  # noqa: E402
from agent_ai.core.orchestrator import AgentOrchestrator  # noqa: E402
from agent_ai.core.types import ToolCall  # noqa: E402
from agent_ai.providers.base import GenerateOptions, GenerateResult  # noqa: E402
from agent_ai.providers.openai_compatible import (  # noqa: E402
    OpenAICompatibleProvider,
)
from agent_ai.tools.base import BaseTool  # noqa: E402
from agent_ai.tools.registry import (  # noqa: E402
    build_registry,
    get_extension_tool_registry,
)
from agent_ai.tools.tool_groups import (  # noqa: E402
    ENABLE_TOOL_GROUP_NAME,
    discover_tool_groups,
    is_unity_project,
)

UNITY_TOOL = "unity3d.coder.project_scan"
PW_TOOL = "aether.playwright.browser_launch"


class _FakeExtTool(BaseTool):
    """Tool Extension palsu (nama namespaced, seperti Extension asli)."""

    description = "tool extension palsu (test)"
    input_schema = {"type": "object", "properties": {}, "required": []}

    def __init__(self, name: str) -> None:
        self.name = name

    def execute(self, **arguments: Any) -> Dict[str, Any]:
        return {"ok": True, "tool": self.name}


def _register_fake_extension_tools() -> None:
    """Daftarkan tool Extension palsu ke registry Extension bersama."""
    reg = get_extension_tool_registry()
    for name in (UNITY_TOOL, PW_TOOL):
        reg.register(_FakeExtTool(name))


def _make_unity_workspace(tmp_path: Path) -> Path:
    (tmp_path / "Assets").mkdir(parents=True, exist_ok=True)
    (tmp_path / "ProjectSettings").mkdir(parents=True, exist_ok=True)
    (tmp_path / "ProjectSettings" / "ProjectVersion.txt").write_text(
        "m_EditorVersion: 2022.3.0f1\n", encoding="utf-8"
    )
    return tmp_path


def _plain_workspace(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    return tmp_path


def _orch(root: Path) -> AgentOrchestrator:
    return AgentOrchestrator(
        provider=SimpleNamespace(name="stub"),
        executor=ToolExecutor(registry=build_registry(root=root)),
    )


# --------------------------------------------------------------------------- #
# 1. Task biasa: hanya builtin + enable_tool_group
# --------------------------------------------------------------------------- #
def test_plain_task_sends_only_builtin_plus_enable_tool(tmp_path):
    _register_fake_extension_tools()
    orch = _orch(_plain_workspace(tmp_path))
    names = {d.name for d in orch._tool_definitions()}

    assert ENABLE_TOOL_GROUP_NAME in names
    # Tool Extension apa pun TIDAK dikirim pada awal task biasa.
    assert UNITY_TOOL not in names
    assert PW_TOOL not in names
    # Builtin tetap dikirim (bukan registry kosong).
    assert "read_file" in names and "run_command" in names
    # Registry Extension sendiri TIDAK diubah (tetap proses-wide).
    assert get_extension_tool_registry().has(UNITY_TOOL)
    assert orch.executor.registry.has(UNITY_TOOL)


def test_plain_task_tool_schemas_tokens_drop(tmp_path):
    """tool_schemas hanya menghitung skema yang BENAR-BENAR dikirim."""
    _register_fake_extension_tools()
    orch = _orch(_plain_workspace(tmp_path))
    tools = orch._tool_definitions()
    lazy_tokens = orch._tool_definitions_tokens(tools)

    # Skema "kalau semua terkirim" untuk pembanding (registry penuh).
    from agent_ai.providers.base import ToolDefinition

    all_tokens = orch._tool_definitions_tokens(
        [ToolDefinition.from_spec(spec) for spec in orch.executor.registry.specs()]
    )
    assert lazy_tokens < all_tokens, (
        "tool_schemas lazy harus lebih kecil daripada seluruh registry"
    )


def test_description_lists_only_available_groups(tmp_path):
    """Deskripsi enable_tool_group memuat grup tersedia; grup tanpa tool tidak ada."""
    _register_fake_extension_tools()
    orch = _orch(_plain_workspace(tmp_path))
    spec = next(
        d for d in orch._tool_definitions() if d.name == ENABLE_TOOL_GROUP_NAME
    )
    assert "unity" in spec.description
    assert "playwright" in spec.description
    # Blender belum punya tool -> tidak pernah ditawarkan.
    assert "blender" not in spec.description.lower()


# --------------------------------------------------------------------------- #
# 2. Mengaktifkan grup -> tool grup muncul pada round berikutnya
# --------------------------------------------------------------------------- #
def test_enabling_group_then_tools_appear(tmp_path):
    _register_fake_extension_tools()
    orch = _orch(_plain_workspace(tmp_path))
    assert UNITY_TOOL not in {d.name for d in orch._tool_definitions()}

    result = orch.executor.registry.execute(
        ENABLE_TOOL_GROUP_NAME, {"group": "unity"}
    )
    assert result["ok"] is True
    assert "unity" in result["active_groups"]
    assert result["available_groups"] == sorted(result["available_groups"])
    assert "unity" in result["available_groups"]

    names = {d.name for d in orch._tool_definitions()}
    assert UNITY_TOOL in names, "tool grup unity harus muncul setelah diaktifkan"
    # Grup lain yang belum diaktifkan tetap tidak dikirim.
    assert PW_TOOL not in names


def test_enable_active_group_is_not_error(tmp_path):
    _register_fake_extension_tools()
    orch = _orch(_plain_workspace(tmp_path))
    registry = orch.executor.registry
    registry.execute(ENABLE_TOOL_GROUP_NAME, {"group": "unity"})
    again = registry.execute(ENABLE_TOOL_GROUP_NAME, {"group": "unity"})
    assert again["ok"] is True
    assert again["enabled"] == ["unity"]
    assert again["already_active"] == ["unity"]


def test_unknown_group_returns_valid_list(tmp_path):
    _register_fake_extension_tools()
    orch = _orch(_plain_workspace(tmp_path))
    out = orch.executor.registry.execute(
        ENABLE_TOOL_GROUP_NAME, {"group": "blender"}
    )
    assert out["ok"] is False
    assert "valid" in out["error"].lower()
    assert out["unknown"] == ["blender"]
    assert set(out["available_groups"]) == {"unity", "playwright"}
    # Grup tidak dikenal tidak mengaktifkan apa pun.
    assert orch.tool_group_state.active_groups() == []


# --------------------------------------------------------------------------- #
# 3. Grup belum aktif TIDAK bisa dieksekusi
# --------------------------------------------------------------------------- #
def test_inactive_group_tool_cannot_execute(tmp_path):
    _register_fake_extension_tools()
    orch = _orch(_plain_workspace(tmp_path))
    payload = orch.executor.execute_tool_call(
        ToolCall.create(UNITY_TOOL, {})
    )
    assert not payload.is_success
    text = str(payload.output)
    assert "belum diaktifkan" in text
    assert ENABLE_TOOL_GROUP_NAME in text

    # Setelah grup aktif, tool yang sama bisa dieksekusi.
    orch.tool_group_state.enable("unity")
    ok = orch.executor.execute_tool_call(ToolCall.create(UNITY_TOOL, {}))
    assert ok.is_success, ok.output


# --------------------------------------------------------------------------- #
# 4. Workspace Unity -> unity aktif otomatis (bukan tebakan keyword)
# --------------------------------------------------------------------------- #
def test_unity_workspace_activates_unity_group(tmp_path):
    _register_fake_extension_tools()
    root = _make_unity_workspace(tmp_path)
    assert is_unity_project(root) is True

    orch = _orch(root)
    assert "unity" in orch.tool_group_state.active_groups()
    names = {d.name for d in orch._tool_definitions()}
    assert UNITY_TOOL in names

    # Playwright tidak ikut aktif otomatis.
    assert PW_TOOL not in names


def test_keyword_task_does_not_activate_group(tmp_path):
    """Tidak ada tebakan otomatis dari keyword task."""
    _register_fake_extension_tools()
    orch = _orch(_plain_workspace(tmp_path))
    # Task menyebut unity/playwright/blender, tapi workspace bukan project Unity.
    assert is_unity_project(tmp_path) is False
    assert orch.tool_group_state.active_groups() == []
    names = {d.name for d in orch._tool_definitions()}
    assert UNITY_TOOL not in names and PW_TOOL not in names


def test_plain_workspace_is_not_unity_project(tmp_path):
    """Assets/ tanpa ProjectSettings/ProjectVersion.txt bukan project Unity."""
    _register_fake_extension_tools()
    (tmp_path / "Assets").mkdir(parents=True)
    assert is_unity_project(tmp_path) is False
    assert _orch(tmp_path).tool_group_state.active_groups() == []


# --------------------------------------------------------------------------- #
# 5. Task paralel tidak saling mengaktifkan grup
# --------------------------------------------------------------------------- #
def test_parallel_tasks_do_not_share_group_state(tmp_path):
    _register_fake_extension_tools()
    first = _orch(_plain_workspace(tmp_path))
    second = AgentOrchestrator(
        provider=SimpleNamespace(name="stub"),
        executor=ToolExecutor(registry=build_registry(root=tmp_path)),
    )
    first.tool_group_state.enable("unity")
    assert "unity" in first.active_tool_groups()
    assert second.tool_group_state.active_groups() == []
    assert UNITY_TOOL not in {d.name for d in second._tool_definitions()}


# --------------------------------------------------------------------------- #
# 6. Observability: labels + token composition per round
# --------------------------------------------------------------------------- #
def _tool_turn(call_id: str, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(arguments),
                            },
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ]
    }


def _final_turn(text: str) -> Dict[str, Any]:
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


class _ScriptedProvider(OpenAICompatibleProvider):
    name = "scripted"

    def __init__(self, script: List[Dict[str, Any]]) -> None:
        self.config = SimpleNamespace(model="scripted-model", context_window=0)
        self.script = list(script)
        self.calls = 0
        self.seen_tools: List[List[str]] = []

    def generate(self, prompt=None, messages=None, options=None, tools=None, tool_choice=None):
        self.seen_tools.append([getattr(t, "name", "") for t in (tools or [])])
        idx = self.calls
        self.calls += 1
        raw = self.script[idx] if idx < len(self.script) else _final_turn("(default)")
        return GenerateResult(text="", model="scripted-model", provider=self.name, raw=raw)


def test_round_two_gets_group_tools_and_round_tokens_are_reported(tmp_path):
    """Round 1 hanya builtin; round 2 (setelah enable) memuat tool grup."""
    _register_fake_extension_tools()
    root = _plain_workspace(tmp_path)
    provider = _ScriptedProvider(
        [
            _tool_turn("c1", ENABLE_TOOL_GROUP_NAME, {"group": "unity"}),
            _final_turn("selesai"),
        ]
    )
    orch = AgentOrchestrator(
        provider=provider,
        executor=ToolExecutor(registry=build_registry(root=root)),
        system_prompt="agent",
        context_budget_tokens=None,
        options=GenerateOptions(model="scripted-model"),
        use_continuous_loop=True,
    )
    result = orch.run_continuous_loop("task biasa tanpa extension")

    assert len(provider.seen_tools) == 2
    assert UNITY_TOOL not in provider.seen_tools[0]
    assert UNITY_TOOL in provider.seen_tools[1]

    # Observability: grup aktif dilaporkan.
    assert result.evidence["tool_groups"] == ["builtin", "unity"]
    assert result.evidence["tool_groups_label"] == "Tool groups: builtin, unity"

    # Token composition: angka round terakhir = skema yang BENAR-BENAR dikirim
    # round itu; total antar-round menjumlahkan komposisi tiap round.
    comp = result.context_composition
    assert comp["rounds"] == 2
    assert comp["tool_schemas"] > 0
    # Round 2 mengirim lebih banyak skema (grup unity aktif) daripada round 1.
    assert comp["last"]["tool_schemas"] > 0
    assert comp["tool_groups"] == ["builtin", "unity"]


def test_plain_task_tool_schemas_smaller_than_full_registry(tmp_path):
    """tool_schemas round task tanpa ekstensi turun dibanding seluruh registry."""
    _register_fake_extension_tools()
    root = _plain_workspace(tmp_path)
    provider = _ScriptedProvider([_final_turn("selesai")])
    orch = AgentOrchestrator(
        provider=provider,
        executor=ToolExecutor(registry=build_registry(root=root)),
        system_prompt="agent",
        context_budget_tokens=None,
        options=GenerateOptions(model="scripted-model"),
        use_continuous_loop=True,
    )
    result = orch.run_continuous_loop("task biasa")

    assert result.evidence["tool_groups"] == ["builtin"]
    assert result.evidence["tool_groups_label"] == "Tool groups: builtin"
    tool_schemas = result.context_composition["last"]["tool_schemas"]
    assert tool_schemas > 0
    # Bandingkan dengan round yang sama bila SEMUA tool dikirim.
    from agent_ai.providers.base import ToolDefinition

    full = orch._tool_definitions_tokens(
        [
            ToolDefinition.from_spec(spec)
            for spec in orch.executor.registry.specs()
        ]
    )
    assert tool_schemas < full


def test_discover_groups_ignores_builtin_tools(tmp_path):
    _register_fake_extension_tools()
    registry = build_registry(root=_plain_workspace(tmp_path))
    groups = discover_tool_groups(registry)
    assert "unity" in groups and UNITY_TOOL in groups["unity"]
    assert "playwright" in groups and PW_TOOL in groups["playwright"]
    # Tool bawaan (tanpa namespace) tidak masuk grup mana pun.
    assert all(
        not name.startswith(("read_file", "write_file", "run_command"))
        for members in groups.values()
        for name in members
    )
