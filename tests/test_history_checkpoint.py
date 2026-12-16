"""Unit test checkpoint history (Tahap 1 penghematan token AETHER).

Kontrak yang diuji (`agent_ai.core.history_checkpoint`):

    * save_checkpoint(task_id, history) -> path
      `<root>/.aether/log/<task_id>_history.jsonl`, OVERWRITE tiap save.
    * load_checkpoint(task_id) -> ConversationHistory atau None
      - file tidak ada      -> None (tidak crash)
      - file korup          -> None (tidak crash)
    * save 2x -> file kedua MENIMPA yang pertama (bukan dobel/append)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from agent_ai.core.history import ConversationHistory
from agent_ai.core.history_checkpoint import (
    checkpoint_path,
    load_checkpoint,
    save_checkpoint,
)
from agent_ai.core.types import ToolCall


def _history() -> ConversationHistory:
    history = ConversationHistory()
    history.append_system_message("system prompt")
    history.append_user_message("kerjakan task ini")
    history.append_assistant_message(
        content=None,
        tool_calls=[
            ToolCall(
                id="call_1",
                function={"name": "read_file", "arguments": {"path": "a.py"}},
            )
        ],
    )
    history.append_tool_result("call_1", "read_file", "isi file a.py")
    history.append_assistant_message(content="selesai")
    return history


def test_save_then_load_returns_same_messages(tmp_path: Path) -> None:
    """save -> load balik lagi, isi message sama."""
    history = _history()

    path = save_checkpoint("task-1", history, root=tmp_path)
    assert path is not None and Path(path).is_file()
    # Lokasi file checkpoint sesuai spesifikasi.
    assert Path(path) == tmp_path / ".aether" / "log" / "task-1_history.jsonl"

    loaded = load_checkpoint("task-1", root=tmp_path)
    assert isinstance(loaded, ConversationHistory)
    assert len(loaded) == len(history)
    assert loaded.to_dict() == history.to_dict()
    # Isi pesan kunci benar-benar kembali.
    messages = loaded.messages
    assert messages[1].role == "user"
    assert messages[1].content == "kerjakan task ini"
    assert messages[2].role == "assistant"
    assert messages[2].tool_calls[0].id == "call_1"
    assert messages[2].tool_calls[0].name == "read_file"
    assert messages[3].role == "tool"
    assert messages[3].tool_call_id == "call_1"
    assert messages[3].content == "isi file a.py"
    assert messages[4].content == "selesai"


def test_load_missing_task_returns_none_without_crash(tmp_path: Path) -> None:
    """Task yang tidak ada checkpoint-nya -> None, tidak crash."""
    assert load_checkpoint("task-yang-tidak-ada", root=tmp_path) is None


def test_load_corrupt_file_returns_none_without_crash(tmp_path: Path) -> None:
    """File checkpoint korup -> None, tidak crash."""
    path = checkpoint_path("task-rusak", root=tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    # JSON tidak valid.
    path.write_text("{ini bukan json\n", encoding="utf-8")
    assert load_checkpoint("task-rusak", root=tmp_path) is None

    # JSON valid tetapi bukan pesan (tanpa role).
    path.write_text(json.dumps({"foo": "bar"}) + "\n", encoding="utf-8")
    assert load_checkpoint("task-rusak", root=tmp_path) is None

    # Pesan role "tool" tanpa tool_call_id -> tidak dapat direkonstruksi.
    path.write_text(json.dumps({"role": "tool", "content": "x"}) + "\n", encoding="utf-8")
    assert load_checkpoint("task-rusak", root=tmp_path) is None

    # File kosong.
    path.write_text("", encoding="utf-8")
    assert load_checkpoint("task-rusak", root=tmp_path) is None


def test_second_save_overwrites_first_not_appending(tmp_path: Path) -> None:
    """save 2x -> file kedua menimpa pertama, bukan dobel."""
    first = ConversationHistory()
    first.append_user_message("percobaan pertama")
    path = save_checkpoint("task-2", first, root=tmp_path)
    assert path is not None

    second = ConversationHistory()
    second.append_user_message("percobaan kedua")
    second.append_assistant_message(content="jawaban kedua")
    save_checkpoint("task-2", second, root=tmp_path)

    content = Path(path).read_text(encoding="utf-8")
    lines = [line for line in content.splitlines() if line.strip()]
    # Hanya pesan dari save TERAKHIR (tidak ada sisa save pertama).
    assert len(lines) == 2
    assert "percobaan pertama" not in content
    assert "percobaan kedua" in content

    loaded = load_checkpoint("task-2", root=tmp_path)
    assert loaded is not None
    assert [m.content for m in loaded.messages] == [
        "percobaan kedua",
        "jawaban kedua",
    ]


def test_checkpoint_path_is_sanitized_and_in_aether_log(tmp_path: Path) -> None:
    """Path checkpoint: <root>/.aether/log/<task_id>_history.jsonl."""
    path = checkpoint_path("task/aneh 01", root=tmp_path)
    assert path.parent == tmp_path / ".aether" / "log"
    assert path.name == "task_aneh_01_history.jsonl"


def test_save_checkpoint_never_raises_on_bad_history(tmp_path: Path) -> None:
    """Checkpoint best-effort: input aneh tidak boleh menggagalkan task."""

    class Weird:
        def to_dict(self):
            raise RuntimeError("boom")

        @property
        def messages(self):
            return [
                {"role": "user", "content": "manual"},
            ]

    class Bad:
        def to_dict(self):
            raise RuntimeError("boom")

        @property
        def messages(self):
            raise RuntimeError("boom")

    # Jalur fallback manual (to_dict gagal -> messages dipakai).
    path = save_checkpoint("task-3", Weird(), root=tmp_path)
    assert path is not None and Path(path).is_file()

    # Objek yang benar-benar rusak -> None, bukan exception.
    assert save_checkpoint("task-4", Bad(), root=tmp_path) is None


# --------------------------------------------------------------------------- #
# Integrasi runtime: gate di pintu masuk + checkpoint setelah tool call +
# parameter resume. Memakai fake provider/tool lokal (tanpa network).
# --------------------------------------------------------------------------- #
def _make_orchestrator(tmp_path: Path, provider: Any, task_id: str) -> Any:
    """Bangun AgentOrchestrator dengan root project = tmp_path (via brain palsu)."""
    from types import SimpleNamespace

    from agent_ai.core.executor import ToolExecutor
    from agent_ai.core.orchestrator import AgentOrchestrator
    from agent_ai.providers.base import GenerateOptions
    from agent_ai.tools.base import BaseTool
    from agent_ai.tools.registry import ToolRegistry

    class BigTool(BaseTool):
        """Tool NON-retrieval yang mengembalikan output besar (> 4000 char)."""

        def __init__(self) -> None:
            self.name = "big_tool"
            self.description = "fake big output"
            self.input_schema = {"type": "object", "properties": {}, "required": []}

        def execute(self, **arguments: Any) -> str:
            return "\n".join(f"baris {i:04d} " + "z" * 40 for i in range(200))

    registry = ToolRegistry()
    registry.register(BigTool())
    return AgentOrchestrator(
        provider=provider,
        executor=ToolExecutor(registry=registry),
        options=GenerateOptions(model="scripted-model"),
        system_prompt="Kamu adalah coding agent.",
        use_continuous_loop=True,
        brain=SimpleNamespace(root=str(tmp_path)),
        task_id=task_id,
        project_root=str(tmp_path),
    )


def _scripted_provider(script: List[Dict[str, Any]]) -> Any:
    from types import SimpleNamespace

    from agent_ai.providers.base import GenerateResult
    from agent_ai.providers.openai_compatible import OpenAICompatibleProvider

    class ScriptedProvider(OpenAICompatibleProvider):
        name = "scripted"

        def __init__(self) -> None:
            self.config = SimpleNamespace(model="scripted-model")
            self.script = list(script)
            self.calls = 0
            self.requests: List[List[Dict[str, Any]]] = []

        def generate(
            self, prompt=None, messages=None, options=None, tools=None, tool_choice=None
        ):
            self.requests.append(
                [dict(m) if isinstance(m, dict) else m for m in (messages or [])]
            )
            idx = self.calls
            self.calls += 1
            raw = (
                self.script[idx]
                if idx < len(self.script)
                else _final_turn("(default)")
            )
            return GenerateResult(
                text="", model="scripted-model", provider=self.name, raw=raw
            )

    return ScriptedProvider()


def _tool_turn(call_id: str, name: str) -> Dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "content": "pakai tool",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps({})},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ]
    }


def _final_turn(text: str) -> Dict[str, Any]:
    return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


def test_orchestrator_gates_big_tool_output_and_writes_checkpoint(tmp_path: Path) -> None:
    """End-to-end: output besar dipangkas di pintu masuk + checkpoint ditulis."""
    provider = _scripted_provider(
        [_tool_turn("call-1", "big_tool"), _final_turn("selesai")]
    )
    orchestrator = _make_orchestrator(tmp_path, provider, task_id="task-int")

    result = orchestrator.run("kerjakan sesuatu")
    assert result.status.value == "done", result.error

    # (1) GATE: pesan role "tool" yang dikirim ke provider = ringkasan + locator.
    second_request = provider.requests[1]
    tool_messages = [m for m in second_request if m.get("role") == "tool"]
    assert tool_messages, "tidak ada pesan tool yang terkirim"
    tool_content = tool_messages[0]["content"]
    assert tool_content.startswith("[TOOL OUTPUT DIPANGKAS] tool=big_tool ")
    cache_dir = tmp_path / ".aether" / "cache" / "tool_output"
    cache_files = list(cache_dir.glob("task-int_big_tool_*.md"))
    assert len(cache_files) == 1
    # File cache menyimpan output mentah UTUH.
    cached = cache_files[0].read_text(encoding="utf-8")
    assert len(cached) > 4000
    assert "baris 0199" in cached

    # (2) CHECKPOINT: file checkpoint ada setelah tool call selesai.
    checkpoint = tmp_path / ".aether" / "log" / "task-int_history.jsonl"
    assert checkpoint.is_file()
    lines = [
        line for line in checkpoint.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    assert len(lines) >= 4

    # (3) resume=True -> history dilanjutkan (bukan mulai dari nol).
    provider2 = _scripted_provider([_final_turn("lanjut selesai")])
    orchestrator2 = _make_orchestrator(tmp_path, provider2, task_id="task-int")
    result2 = orchestrator2.run_continuous_loop("kerjakan sesuatu", resume=True)
    assert result2.status.value == "done", result2.error

    first_request = provider2.requests[0]
    roles = [m.get("role") for m in first_request]
    assert "tool" in roles, "history checkpoint tidak dipakai (mulai dari nol)"
    tool_contents = [
        str(m.get("content") or "") for m in first_request if m.get("role") == "tool"
    ]
    assert any("TOOL OUTPUT DIPANGKAS" in c for c in tool_contents)

    # (4) resume=False (default) -> checkpoint DIABAIKAN, history baru.
    provider3 = _scripted_provider([_final_turn("mulai baru")])
    orchestrator3 = _make_orchestrator(tmp_path, provider3, task_id="task-int")
    result3 = orchestrator3.run("kerjakan sesuatu")
    assert result3.status.value == "done", result3.error
    fresh_roles = [m.get("role") for m in provider3.requests[0]]
    assert "tool" not in fresh_roles, "resume=False seharusnya mulai dari history baru"


def test_checkpoint_and_cache_fall_back_to_cwd_when_root_is_unknown(
    tmp_path: Path, monkeypatch
) -> None:
    """Root project tidak diketahui -> artefak JATUH ke cwd (`<cwd>/.aether/...`).

    Bukan fail-open: gate TETAP memangkas output besar dan checkpoint TETAP
    ditulis, hanya root-nya fallback ke `Path.cwd()`. (Perilaku lama: tanpa root
    gate mengembalikan output mentah dan checkpoint dilewati.)
    """
    from agent_ai.core.orchestrator import AgentOrchestrator

    monkeypatch.chdir(tmp_path)

    # Path checkpoint fallback = <cwd>/.aether/log/<task_id>_history.jsonl
    fallback = Path.cwd() / ".aether" / "log" / "task-x_history.jsonl"
    assert checkpoint_path("task-x", root=None, brain=None) == fallback
    saved = save_checkpoint("task-x", _history(), root=None, brain=None)
    assert saved is not None and Path(saved) == fallback and fallback.is_file()
    loaded = load_checkpoint("task-x", root=None, brain=None)
    assert loaded is not None and len(loaded) == len(_history())

    provider = _scripted_provider(
        [_tool_turn("call-1", "big_tool"), _final_turn("selesai")]
    )
    from agent_ai.core.executor import ToolExecutor
    from agent_ai.providers.base import GenerateOptions
    from agent_ai.tools.base import BaseTool
    from agent_ai.tools.registry import ToolRegistry

    class BigTool(BaseTool):
        def __init__(self) -> None:
            self.name = "big_tool"
            self.description = "fake big output"
            self.input_schema = {"type": "object", "properties": {}, "required": []}

        def execute(self, **arguments: Any) -> str:
            return "\n".join(f"baris {i:04d} " + "z" * 40 for i in range(200))

    registry = ToolRegistry()
    registry.register(BigTool())
    orchestrator = AgentOrchestrator(
        provider=provider,
        executor=ToolExecutor(registry=registry),
        options=GenerateOptions(model="scripted-model"),
        system_prompt="Kamu adalah coding agent.",
        use_continuous_loop=True,
        task_id="task-noroot",
    )
    result = orchestrator.run("kerjakan sesuatu")
    assert result.status.value == "done", result.error
    # Tanpa root: gate TETAP memangkas (fallback root = cwd), BUKAN fail-open.
    tool_messages = [m for m in provider.requests[1] if m.get("role") == "tool"]
    assert tool_messages and str(tool_messages[0]["content"]).startswith(
        "[TOOL OUTPUT DIPANGKAS]"
    )
    # Artefak jatuh ke <cwd>/.aether/... (cwd = tmp_path), bukan ke instalasi AETHER.
    assert (Path.cwd() / ".aether" / "log" / "task-noroot_history.jsonl").is_file()
    assert list((Path.cwd() / ".aether" / "cache" / "tool_output").glob("task-noroot_*"))
    from agent_ai.config.settings import PROJECT_ROOT

    assert not (PROJECT_ROOT / ".aether" / "log" / "task-noroot_history.jsonl").exists()
    assert not list((PROJECT_ROOT / ".aether" / "cache" / "tool_output").glob("task-noroot_*"))
