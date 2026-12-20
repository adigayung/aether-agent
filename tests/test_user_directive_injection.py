"""Test parsial: fitur "Sisipkan Arahan" (arahan tambahan user ke task berjalan).

Cakupan HANYA bagian yang diubah/ditambahkan fitur ini (bukan full suite):

    1. `agent_ai.core.directives.DirectiveInbox` — kotak masuk per-task
       (FIFO, drain sekali pakai, isolasi antar task, thread-safe).
    2. `AgentOrchestrator._drain_directives` — arahan disisipkan sebagai pesan
       user BARU (awalan `[Arahan tambahan dari user]`) pada SAFE BOUNDARY
       (awal round, SEBELUM pemanggilan LLM berikutnya), sehingga tool yang
       sedang berjalan tidak dipotong.
    3. Gateway: `GatewayService.send_directive` / `pending_directives` —
       menerima arahan untuk task berjalan, menolak task terminal (409),
       memancarkan baris log aktivitas `user_directive_sent`.
    4. Event type baru `user_directive_sent` / `user_directive_injected`.

Jalankan:
    python -m pytest tests/test_user_directive_injection.py -q
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
for rel in ("src", "web/django_app"):
    path = str(PROJECT_ROOT / rel)
    if path not in sys.path:
        sys.path.insert(0, path)

from agent_ai.core.directives import (  # noqa: E402
    DIRECTIVE_PREFIX,
    DirectiveInbox,
    directive_log_preview,
    directive_message_text,
)
from agent_ai.core.executor import ToolExecutor  # noqa: E402
from agent_ai.core.models import AgentStatus  # noqa: E402
from agent_ai.core.orchestrator import AgentOrchestrator  # noqa: E402
from agent_ai.providers.base import GenerateOptions, GenerateResult  # noqa: E402
from agent_ai.providers.openai_compatible import (  # noqa: E402
    OpenAICompatibleProvider,
)
from agent_ai.session.events import EventType  # noqa: E402
from agent_ai.tools.base import BaseTool  # noqa: E402
from agent_ai.tools.registry import ToolRegistry  # noqa: E402


# --------------------------------------------------------------------------- #
# 1. DirectiveInbox (unit)
# --------------------------------------------------------------------------- #
def test_inbox_append_drain_is_one_shot() -> None:
    inbox = DirectiveInbox()
    inbox.append("task-1", "cek juga test di folder tests")
    assert inbox.pending_count("task-1") == 1
    drained = inbox.drain("task-1")
    assert [d.text for d in drained] == ["cek juga test di folder tests"]
    # Drain sekali pakai: round berikutnya tidak menyisipkan ulang.
    assert inbox.drain("task-1") == []
    assert inbox.pending_count("task-1") == 0


def test_inbox_isolated_per_task_and_fifo() -> None:
    inbox = DirectiveInbox()
    inbox.append("task-a", "pertama")
    inbox.append("task-a", "kedua")
    inbox.append("task-b", "punya task b")
    assert [d.text for d in inbox.drain("task-a")] == ["pertama", "kedua"]
    assert inbox.pending_count("task-a") == 0
    # Task lain tidak terpengaruh.
    assert [d.text for d in inbox.drain("task-b")] == ["punya task b"]


def test_directive_message_text_adds_prefix_once() -> None:
    assert directive_message_text("tolong lanjut") == (
        f"{DIRECTIVE_PREFIX} tolong lanjut"
    )
    # Awalan tidak digandakan.
    assert directive_message_text(f"{DIRECTIVE_PREFIX} sudah berawalan") == (
        f"{DIRECTIVE_PREFIX} sudah berawalan"
    )
    assert directive_message_text("   ") == ""


def test_directive_log_preview_bounded() -> None:
    long_text = "x" * 500
    preview = directive_log_preview(long_text, limit=40)
    assert len(preview) <= 40
    assert preview.endswith("…")


# --------------------------------------------------------------------------- #
# 2. Orchestrator: arahan masuk sebagai pesan user pada round berikutnya
# --------------------------------------------------------------------------- #
def _tool_call(call_id: str, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _tool_turn(text: str, calls: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "choices": [
            {
                "message": {"content": text, "tool_calls": calls},
                "finish_reason": "tool_calls",
            }
        ]
    }


def _final_turn(text: str) -> Dict[str, Any]:
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


class ScriptedProvider(OpenAICompatibleProvider):
    """Provider palsu deterministik (tanpa network) yang merekam messages."""

    name = "directive-scripted"

    def __init__(self, script: List[Any]) -> None:
        self.config = SimpleNamespace(model="directive-model")
        self.script = list(script)
        self.calls = 0
        self.requests: List[List[Any]] = []

    def generate(
        self,
        prompt: Optional[str] = None,
        messages: Optional[List[Any]] = None,
        options: Optional[GenerateOptions] = None,
        tools: Optional[List[Any]] = None,
        tool_choice: Optional[Any] = None,
    ) -> GenerateResult:
        self.requests.append(list(messages or []))
        idx = self.calls
        self.calls += 1
        item = self.script[idx] if idx < len(self.script) else self.script[-1]
        return GenerateResult(
            text="", model="directive-model", provider=self.name, raw=item
        )


class CountingEchoTool(BaseTool):
    def __init__(self, name: str = "echo") -> None:
        self.name = name
        self.description = "fake echo"
        self.input_schema = {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": [],
        }
        self.calls = 0
        self.inbox: Optional[DirectiveInbox] = None
        self.directive_added = False

    def execute(self, **arguments: Any) -> Dict[str, Any]:
        self.calls += 1
        # Simulasikan user mengirim arahan SAAT tool ini sedang berjalan.
        if self.inbox is not None and not self.directive_added:
            self.directive_added = True
            self.inbox.append("task-directive", "kerjakan juga bagian B")
        return {"content": f"echo:{arguments.get('value', '')}"}


def _make_orchestrator(
    provider: ScriptedProvider,
    tool: Optional[BaseTool] = None,
    *,
    inbox: Optional[DirectiveInbox] = None,
    events: Optional[List[Dict[str, Any]]] = None,
) -> AgentOrchestrator:
    registry = ToolRegistry()
    if tool is not None:
        registry.register(tool)
    sink = None
    if events is not None:
        sink = lambda et, payload: events.append({"type": et, **payload})  # noqa: E731
    return AgentOrchestrator(
        provider=provider,
        executor=ToolExecutor(registry=registry),
        options=GenerateOptions(model="directive-model"),
        system_prompt="Kamu adalah coding agent.",
        use_continuous_loop=True,
        event_sink=sink,
        task_id="task-directive",
        directive_inbox=inbox,
    )


def test_directive_injected_on_next_round_with_prefix() -> None:
    inbox = DirectiveInbox()
    tool = CountingEchoTool("echo")
    tool.inbox = inbox
    provider = ScriptedProvider(
        [
            _tool_turn("panggil echo", [_tool_call("c1", "echo", {"value": "x"})]),
            _final_turn("selesai"),
        ]
    )
    events: List[Dict[str, Any]] = []
    result = _make_orchestrator(provider, tool, inbox=inbox, events=events).run("task")

    assert result.status == AgentStatus.DONE, result.error
    # Tool selesai lebih dulu (tidak dipotong) — 1x eksekusi.
    assert tool.calls == 1
    # Round kedua menerima pesan user BARU berawalan kontrak.
    second_round = provider.requests[1]
    texts = [
        getattr(m, "content", "")
        if not isinstance(m, dict)
        else m.get("content", "")
        for m in second_round
    ]
    assert any(
        isinstance(t, str) and t.startswith(DIRECTIVE_PREFIX) for t in texts
    ), texts
    # Inbox sudah ter-drain: tidak ada sisa untuk round berikutnya.
    assert inbox.pending_count("task-directive") == 0
    # Event log aktivitas khusus (dengan nomor round) teremit.
    injected = [e for e in events if e["type"] == "user_directive_injected"]
    assert len(injected) == 1
    assert injected[0]["round"] == 2
    assert DIRECTIVE_PREFIX in injected[0]["text"]


def test_no_directive_keeps_history_unchanged() -> None:
    """Tanpa arahan: perilaku lama tidak berubah (tidak ada pesan tambahan)."""
    provider = ScriptedProvider([_final_turn("selesai")])
    result = _make_orchestrator(provider, inbox=None).run("task")
    assert result.status == AgentStatus.DONE, result.error
    assert provider.calls == 1
    texts = [
        getattr(m, "content", "") if not isinstance(m, dict) else m.get("content", "")
        for m in provider.requests[0]
    ]
    assert not any(
        isinstance(t, str) and DIRECTIVE_PREFIX in t for t in texts
    ), texts


# --------------------------------------------------------------------------- #
# 3. Gateway: send_directive / pending_directives + log aktivitas
# --------------------------------------------------------------------------- #
def _make_service():
    import os

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    try:
        import django

        django.setup()
    except Exception:
        pass
    from api.services import GatewayService

    return GatewayService(auto_execute=False)


def test_gateway_send_directive_accepts_running_task() -> None:
    service = _make_service()
    record = service.create_task("task awal")
    task_id = record["task_id"]
    service._update_task_status(task_id, "running")

    out = service.send_directive(task_id, "fokus ke modul X dulu")
    assert out["accepted"] is True
    assert out["pending_directives"] == 1

    pending = service.pending_directives(task_id)
    assert pending["pending_count"] == 1

    # Baris log aktivitas khusus untuk arahan terkirim.
    events = service.sessions.get_events(session_id=record["session_id"])
    kinds = [e.event_type.value for e in events]
    assert "user_directive_sent" in kinds, kinds
    sent = [e for e in events if e.event_type.value == "user_directive_sent"][0]
    assert sent.task_id == task_id
    assert "fokus ke modul X" in sent.payload.get("directive", "")
    assert sent.payload.get("pending_count") == 1

    # Inbox dipakai runtime -> drain mengosongkan antrean.
    drained = service._directives.drain(task_id)
    assert [d.text for d in drained] == ["fokus ke modul X dulu"]


def test_gateway_rejects_directive_for_finished_task() -> None:
    from api.services import ConflictError

    service = _make_service()
    record = service.create_task("task awal")
    task_id = record["task_id"]
    service._update_task_status(task_id, "completed", result="ok")

    try:
        service.send_directive(task_id, "terlambat")
    except ConflictError as exc:
        assert "selesai" in str(exc).lower()
    else:  # pragma: no cover - harus ditolak
        raise AssertionError("arahan ke task selesai harus ditolak (409)")
    # Antrean tidak bertambah dan dibersihkan saat task terminal.
    assert service.pending_directives(task_id)["pending_count"] == 0


def test_gateway_rejects_empty_directive_and_unknown_task() -> None:
    from api.services import NotFoundError, ValidationError

    service = _make_service()
    record = service.create_task("task awal")
    task_id = record["task_id"]
    service._update_task_status(task_id, "running")

    try:
        service.send_directive(task_id, "   ")
    except ValidationError:
        pass
    else:  # pragma: no cover
        raise AssertionError("arahan kosong harus ditolak")

    try:
        service.send_directive("task-tidak-ada", "halo")
    except NotFoundError:
        pass
    else:  # pragma: no cover
        raise AssertionError("task tidak dikenal harus NotFound")


# --------------------------------------------------------------------------- #
# 4. Event type baru terdaftar
# --------------------------------------------------------------------------- #
def test_event_types_registered() -> None:
    assert EventType("user_directive_sent") is EventType.USER_DIRECTIVE_SENT
    assert EventType("user_directive_injected") is EventType.USER_DIRECTIVE_INJECTED


if __name__ == "__main__":  # pragma: no cover - jalur manual
    import pytest

    raise SystemExit(pytest.main([__file__, "-q"]))
