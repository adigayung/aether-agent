"""Partial tests: AKUMULASI komposisi token selama satu task (pencatatan murni).

Menguji dua hal saja:
  1. Dua round dijumlahkan benar (total antar-round + komposisi round terakhir
     apa adanya + rounds + total context_read_duplicates_shrunk per nama tool).
  2. Akumulasi direset di awal task baru (tidak bercampur antar task).

Jalankan hanya file ini:
    python -m pytest tests/test_context_composition_accumulation.py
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

from agent_ai.core.executor import ToolExecutor  # noqa: E402
from agent_ai.core.orchestrator import AgentOrchestrator  # noqa: E402
from agent_ai.providers.base import GenerateOptions, GenerateResult  # noqa: E402
from agent_ai.providers.openai_compatible import (  # noqa: E402
    OpenAICompatibleProvider,
)
from agent_ai.tools.base import BaseTool  # noqa: E402
from agent_ai.tools.registry import ToolRegistry  # noqa: E402


def _tool_call(call_id: str, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _tool_turn(calls: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "choices": [
            {
                "message": {"content": "", "tool_calls": calls},
                "finish_reason": "tool_calls",
            }
        ]
    }


def _final_turn(text: str) -> Dict[str, Any]:
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


class _ScriptedProvider(OpenAICompatibleProvider):
    """Provider palsu: respons skrip berurutan (tanpa network)."""

    name = "scripted"

    def __init__(self, script: List[Dict[str, Any]]) -> None:
        self.config = SimpleNamespace(model="scripted-model", context_window=0)
        self.script = list(script)
        self.calls = 0

    def generate(self, prompt=None, messages=None, options=None, tools=None, tool_choice=None):
        idx = self.calls
        self.calls += 1
        raw = self.script[idx] if idx < len(self.script) else _final_turn("(default)")
        return GenerateResult(text="", model="scripted-model", provider=self.name, raw=raw)


class _AnyTool:
    """Tool minimal (tidak pernah dieksekusi karena executor di-stub)."""

    def __init__(self, name: str) -> None:
        self.name = name

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "description": "sch " * 20, "parameters": {}}


class _NoopTool(BaseTool):
    """Tool yang selalu sukses tanpa efek apa pun."""

    name = "noop"
    description = "tidak melakukan apa pun (test)"
    input_schema = {"type": "object", "properties": {}, "required": []}

    def execute(self, **arguments: Any) -> Dict[str, Any]:
        return {"ok": True}


def _orch(script: List[Dict[str, Any]], *, tools: List[Any] | None = None) -> AgentOrchestrator:
    provider = _ScriptedProvider(script)
    registry = ToolRegistry()
    for name in ("read_file", "run_command", "search_code"):
        tool = _NoopTool()
        tool.name = name
        registry.register(tool)
    orch = AgentOrchestrator(
        provider=provider,
        executor=ToolExecutor(registry=registry),
        system_prompt="agent",
        context_budget_tokens=None,
        options=GenerateOptions(model="scripted-model"),
        use_continuous_loop=True,
    )
    orch._tool_definitions = lambda: list(tools or [])  # type: ignore[method-assign]
    return orch


# --------------------------------------------------------------------------- #
# 1. Dua round dijumlahkan benar
# --------------------------------------------------------------------------- #
def test_two_rounds_summed_and_last_round_kept() -> None:
    round1 = {
        "context_composition": {
            "system": 100,
            "tool_schemas": 10,
            "user": 20,
            "assistant": 5,
            "tool_results": 40,
            "tool_results_by_tool": {"read_file": 30, "search_code": 10},
        },
        "context_composition_estimator": "heuristic_chars_div_4",
        "context_message_count": 4,
        "context_tool_result_count": 2,
        "context_read_duplicates_shrunk": 2,
    }
    round2 = {
        "context_composition": {
            "system": 100,
            "tool_schemas": 10,
            "user": 25,
            "assistant": 7,
            "tool_results": 60,
            "tool_results_by_tool": {"read_file": 45, "run_command": 15},
        },
        "context_composition_estimator": "heuristic_chars_div_4",
        "context_message_count": 6,
        "context_tool_result_count": 3,
        "context_read_duplicates_shrunk": 3,
    }
    stats_iter = iter([round1, round2])

    def fake_compile(history, tools):  # noqa: ANN001
        stats = next(stats_iter)
        return [{"role": "user", "content": "x"}], dict(stats)

    script = [
        _tool_turn([_tool_call("c1", "read_file", {"path": "a.py"})]),
        _final_turn("selesai"),
    ]
    orch = _orch(script)
    orch._compile_context_messages = fake_compile  # type: ignore[method-assign]

    result = orch.run_continuous_loop("uji dua round")

    comp = result.context_composition
    assert comp is not None, "akumulasi komposisi harus terkumpul"
    # Penjumlahan antar-round.
    assert comp["system"] == 200
    assert comp["tool_schemas"] == 20
    assert comp["user"] == 45
    assert comp["assistant"] == 12
    assert comp["tool_results"] == 100
    assert comp["tool_results_by_tool"] == {
        "read_file": 75,
        "search_code": 10,
        "run_command": 15,
    }
    assert comp["rounds"] == 2
    # context_read_duplicates_shrunk dijumlahkan SELAMA task (2 + 3).
    assert comp["duplicates_shrunk"] == 5
    # Komposisi round TERAKHIR disimpan apa adanya.
    assert comp["last"] == round2["context_composition"]
    # Ringkasan pendek satu baris.
    summary = comp["summary"]
    assert summary.startswith("Token composition (estimate): ")
    assert "rounds 2" in summary
    assert "duplicates_shrunk total 5" in summary
    assert "read_file 75" in summary


# --------------------------------------------------------------------------- #
# 2. Reset antar task
# --------------------------------------------------------------------------- #
def test_accumulation_resets_between_tasks() -> None:
    def session_for(value: int) -> Dict[str, Any]:
        return {
            "context_composition": {
                "system": value,
                "tool_schemas": value,
                "user": value,
                "assistant": value,
                "tool_results": value,
                "tool_results_by_tool": {"read_file": value},
            },
            "context_message_count": 1,
            "context_tool_result_count": 1,
            "context_read_duplicates_shrunk": value,
        }

    script = [
        _final_turn("selesai"),
        _final_turn("selesai lagi"),
    ]
    orch = _orch(script)

    stats_iter = iter([session_for(11), session_for(3)])

    def fake_compile(history, tools):  # noqa: ANN001
        return [{"role": "user", "content": "x"}], dict(next(stats_iter))

    orch._compile_context_messages = fake_compile  # type: ignore[method-assign]

    first = orch.run_continuous_loop("task satu")
    second = orch.run_continuous_loop("task dua")

    assert first.context_composition["rounds"] == 1
    assert first.context_composition["system"] == 11
    assert first.context_composition["duplicates_shrunk"] == 11

    # Task kedua TIDAK mewarisi angka task pertama.
    assert second.context_composition["rounds"] == 1
    assert second.context_composition["system"] == 3
    assert second.context_composition["tool_results_by_tool"] == {"read_file": 3}
    assert second.context_composition["duplicates_shrunk"] == 3
