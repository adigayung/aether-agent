"""Partial tests: komposisi perkiraan token per round (`_context_token_composition`).

Fungsi murni observability: menghitung perkiraan token per bagian pesan yang
AKAN dikirim ke provider (system, skema tool, user/task, assistant, tool
result + rincian per nama tool), plus jumlah pesan dan jumlah tool result.
TIDAK mengubah urutan/isi pesan yang dikirim.

Jalankan hanya file ini:
    python -m pytest tests/test_context_token_composition.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from agent_ai.core.history import ConversationHistory  # noqa: E402
from agent_ai.core.orchestrator import AgentOrchestrator  # noqa: E402
from agent_ai.core.types import ChatMessage  # noqa: E402


def _orch() -> AgentOrchestrator:
    orch = AgentOrchestrator(
        provider=SimpleNamespace(name="dummy", config=SimpleNamespace(model="x")),
        system_prompt="agent",
        context_budget_tokens=None,
    )
    orch.executor = SimpleNamespace(registry=None)
    return orch


def _history() -> ConversationHistory:
    history = ConversationHistory()
    history.append_system_message("instruksi sistem " * 10)
    history.append_user_message("tolong kerjakan task ini " * 5)
    history.append_assistant_message(
        content="mari saya baca",
        tool_calls=[
            {"id": "c1", "type": "function",
             "function": {"name": "read_file", "arguments": json.dumps({"path": "a.py"})}},
            {"id": "c2", "type": "function",
             "function": {"name": "run_command", "arguments": json.dumps({"command": "ls"})}},
        ],
    )
    history.append_tool_result("c1", "read_file", json.dumps({"path": "a.py", "content": "x" * 400}))
    history.append_tool_result("c2", "run_command", json.dumps({"exit_code": 0, "stdout": "y" * 200}))
    history.append_tool_result("c3", "search_code", json.dumps({"query": "q", "matches": []}))
    return history


def test_composition_breakdown_by_role_and_tool() -> None:
    orch = _orch()
    comp = orch._context_token_composition(_history().messages, tools=[])

    c = comp["context_composition"]
    assert comp["context_composition_estimator"] == "heuristic_chars_div_4"
    # Semua bagian terisi positif.
    assert c["system"] > 0
    assert c["user"] > 0
    assert c["assistant"] > 0
    assert c["tool_results"] > 0
    assert c["tool_schemas"] == 0  # tools kosong
    # Rincian per nama tool berisi 3 tool result yang berbeda.
    by_tool: Dict[str, int] = c["tool_results_by_tool"]
    assert set(by_tool) == {"read_file", "run_command", "search_code"}
    assert by_tool["read_file"] > by_tool["run_command"]
    # Jumlah tool result = total per nama tool.
    assert sum(by_tool.values()) == c["tool_results"]
    # Jumlah pesan & tool result ikut dicatat.
    assert comp["context_message_count"] == 6
    assert comp["context_tool_result_count"] == 3


def test_composition_counts_tool_schema_tokens() -> None:
    class _Tool:
        def __init__(self, name: str) -> None:
            self.name = name

        def to_dict(self) -> Dict[str, Any]:
            return {"name": self.name, "description": "sch " * 20, "parameters": {}}

    orch = _orch()
    comp = orch._context_token_composition([], tools=[_Tool("read_file"), _Tool("edit_file")])
    assert comp["context_composition"]["tool_schemas"] > 0
    assert comp["context_message_count"] == 0
    assert comp["context_tool_result_count"] == 0
    assert comp["context_composition"]["tool_results_by_tool"] == {}


def test_composition_does_not_mutate_messages() -> None:
    orch = _orch()
    messages: List[ChatMessage] = list(_history().messages)
    before = [m.to_provider_dict() for m in messages]
    orch._context_token_composition(messages, tools=[])
    after = [m.to_provider_dict() for m in messages]
    assert before == after, "pencatatan tidak boleh mengubah isi/urutan pesan"


def test_compile_context_attaches_composition(monkeypatch) -> None:
    import agent_ai.config.settings as settings

    monkeypatch.setattr(settings, "compression_enabled", lambda: True)
    orch = _orch()
    orch._context_budget_decision = lambda: (200000, "test")  # type: ignore[method-assign]
    compiled, stats = orch._compile_context_messages(_history(), tools=[])

    assert stats["context_composition_estimator"] == "heuristic_chars_div_4"
    assert stats["context_message_count"] == len(compiled) == 6
    assert stats["context_tool_result_count"] == 3
    assert "read_file" in stats["context_composition"]["tool_results_by_tool"]
    # Key dedup read_file tetap ada (dari dup_stats).
    assert "context_read_duplicates_shrunk" in stats


def test_compile_context_attaches_composition_when_compression_off(monkeypatch) -> None:
    import agent_ai.config.settings as settings

    monkeypatch.setattr(settings, "compression_enabled", lambda: False)
    orch = _orch()
    history = _history()
    full = history.to_provider_format()
    compiled, stats = orch._compile_context_messages(history, tools=[])

    # Pesan yang dikirim IDENTIK dengan riwayat penuh (tidak ada perubahan).
    assert compiled == full
    assert stats["context_message_count"] == len(full)
    assert stats["context_tool_result_count"] == 3
