"""Partial tests: penyusutan duplikat read_file di konteks compiled.

Fungsi: `AgentOrchestrator._shrink_duplicate_read_file_spans` +
`_read_content_identity`, dipanggil di `_compile_context_messages` SEBELUM
`_sync_retrieval_cache`. Yang dikunci:

    A. isi sama -> bacaan lama disusutkan jadi stub "duplikat", terbaru utuh.
    B. isi beda (sesudah edit) -> stub lama bilang "basi karena file berubah".
    C. rentang yang hanya beririsan sebagian TIDAK disusutkan.
    D. outline hasil gate berulang (path + content_hash sama) ikut disusutkan.
    E. stub `already_available` (tanpa content) tidak dianggap bacaan isi dan
       tidak mengalahkan bacaan berisi.
    F. tool_call_id, role, name, dan pasangan assistant tool_calls utuh;
       history asli tidak diubah; stat counter terisi.

Deterministik, tanpa network/LLM asli. Jalankan hanya file ini:
    python -m pytest tests/test_read_file_context_dedup.py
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
    """Orchestrator minimal; budget provider di-patch per test."""
    orch = AgentOrchestrator(
        provider=SimpleNamespace(name="dummy", config=SimpleNamespace(model="x")),
        system_prompt="agent",
        context_budget_tokens=None,
    )
    # Tanpa registry/read_cache -> _sync_retrieval_cache no-op.
    orch.executor = SimpleNamespace(registry=None)
    return orch


def _read_payload(path: str, start: int, end: int, content: str) -> str:
    return json.dumps(
        {
            "path": path,
            "start_line": start,
            "end_line": end,
            "total_lines": 500,
            "content": content,
        }
    )


def _history_with_reads(reads: List[Dict[str, Any]]) -> ConversationHistory:
    """Bikin history: user task + per-read (assistant tool_calls + tool result)."""
    history = ConversationHistory()
    history.append_user_message("inspeksi")
    for idx, item in enumerate(reads):
        call_id = item["id"]
        history.append_assistant_message(
            content=None,
            tool_calls=[
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps({"path": item["path"]}),
                    },
                }
            ],
        )
        history.append_tool_result(call_id, "read_file", item["content"])
    return history


def _compile(orch: AgentOrchestrator, history: ConversationHistory) -> Any:
    orch._context_budget_decision = lambda: (200000, "test")  # type: ignore[method-assign]
    compiled, stats = orch._compile_context_messages(history, tools=[])
    return compiled, stats


def _enable_compression(monkeypatch: Any) -> None:
    import agent_ai.config.settings as settings

    monkeypatch.setattr(settings, "compression_enabled", lambda: True)


def _tool_messages(compiled: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [m for m in compiled if m.get("role") == "tool"]


# --------------------------------------------------------------------------- #
# A. isi sama -> yang lama disusutkan jadi duplikat, terbaru utuh.
# --------------------------------------------------------------------------- #
def test_duplicate_same_content_shrunk(monkeypatch) -> None:
    _enable_compression(monkeypatch)
    body = "\n".join(f"line {i}" for i in range(1, 30))
    history = _history_with_reads(
        [
            {"id": "c1", "path": "a.py", "content": _read_payload("a.py", 10, 40, body)},
            {"id": "c2", "path": "a.py", "content": _read_payload("a.py", 10, 40, body)},
        ]
    )
    before_contents = [m.content for m in history.messages]

    compiled, stats = _compile(_orch(), history)
    tools = _tool_messages(compiled)
    assert len(tools) == 2
    # Yang lama (c1) jadi stub pendek, yang baru (c2) tetap utuh.
    assert "duplikat" in tools[0]["content"].lower()
    assert "a.py" in tools[0]["content"]
    assert "10-40" in tools[0]["content"]
    assert len(tools[0]["content"]) < len(tools[1]["content"])
    assert json.loads(tools[1]["content"])["content"] == body
    assert stats["context_read_duplicates_shrunk"] == 1

    # History asli tidak disentuh.
    assert [m.content for m in history.messages] == before_contents
    # role/name/tool_call_id utuh.
    assert tools[0]["tool_call_id"] == "c1"
    assert tools[1]["tool_call_id"] == "c2"
    assert tools[0]["name"] == "read_file"
    assert tools[1]["name"] == "read_file"


# --------------------------------------------------------------------------- #
# B. isi beda sesudah edit -> stub bilang basi karena file berubah.
# --------------------------------------------------------------------------- #
def test_duplicate_changed_content_marks_stale(monkeypatch) -> None:
    _enable_compression(monkeypatch)
    old_body = "\n".join(f"old {i}" for i in range(1, 30))
    new_body = "\n".join(f"new {i}" for i in range(1, 30))
    history = _history_with_reads(
        [
            {"id": "c1", "path": "a.py", "content": _read_payload("a.py", 1, 29, old_body)},
            {"id": "c2", "path": "a.py", "content": _read_payload("a.py", 1, 29, new_body)},
        ]
    )
    compiled, stats = _compile(_orch(), history)
    tools = _tool_messages(compiled)
    assert "basi" in tools[0]["content"].lower()
    assert "berubah" in tools[0]["content"].lower()
    assert json.loads(tools[1]["content"])["content"] == new_body
    assert stats["context_read_duplicates_shrunk"] == 1


# --------------------------------------------------------------------------- #
# C. rentang beririsan sebagian TIDAK disusutkan.
# --------------------------------------------------------------------------- #
def test_partial_overlap_not_shrunk(monkeypatch) -> None:
    _enable_compression(monkeypatch)
    history = _history_with_reads(
        [
            {"id": "c1", "path": "a.py", "content": _read_payload("a.py", 1, 60, "A" * 200)},
            {"id": "c2", "path": "a.py", "content": _read_payload("a.py", 40, 90, "A" * 200)},
        ]
    )
    compiled, stats = _compile(_orch(), history)
    tools = _tool_messages(compiled)
    assert json.loads(tools[0]["content"])["content"] == "A" * 200
    assert json.loads(tools[1]["content"])["content"] == "A" * 200
    assert stats["context_read_duplicates_shrunk"] == 0


# --------------------------------------------------------------------------- #
# D. outline hasil gate berulang (path + content_hash sama) ikut disusutkan.
# --------------------------------------------------------------------------- #
def test_repeated_gate_outline_shrunk(monkeypatch) -> None:
    _enable_compression(monkeypatch)
    outline = "class Orchestrator line 1\n  run line 10"
    payload = json.dumps(
        {
            "path": "src/orchestrator.py",
            "total_lines": 4000,
            "content_stub": True,
            "content_hash": "deadbeef" * 4,
            "outline": outline,
            "hint": "baca rentang baris",
        }
    )
    history = _history_with_reads(
        [{"id": f"o{i}", "path": "src/orchestrator.py", "content": payload} for i in range(4)]
    )
    compiled, stats = _compile(_orch(), history)
    tools = _tool_messages(compiled)
    # Terbaru (o3) utuh; tiga sebelumnya jadi stub duplikat.
    assert json.loads(tools[3]["content"])["outline"] == outline
    for i in range(3):
        assert "duplikat" in tools[i]["content"].lower()
        assert "src/orchestrator.py" in tools[i]["content"]
        assert "outline" in tools[i]["content"].lower()
    assert stats["context_read_duplicates_shrunk"] == 3


# --------------------------------------------------------------------------- #
# E. stub already_available (tanpa content) tidak mengalahkan bacaan berisi.
# --------------------------------------------------------------------------- #
def test_already_available_stub_not_preserved_over_content(monkeypatch) -> None:
    _enable_compression(monkeypatch)
    body = "\n".join(f"line {i}" for i in range(1, 40))
    stub = json.dumps(
        {
            "path": "a.py",
            "start_line": 1,
            "end_line": 39,
            "total_lines": 500,
            "already_read": True,
            "already_available": True,
            "cache_hit": True,
            "message": "ALREADY_AVAILABLE",
        }
    )
    # Urutan: bacaan berisi DULU, lalu stub already_available (terbaru).
    history = _history_with_reads(
        [
            {"id": "c1", "path": "a.py", "content": _read_payload("a.py", 1, 39, body)},
            {"id": "c2", "path": "a.py", "content": stub},
        ]
    )
    compiled, stats = _compile(_orch(), history)
    tools = _tool_messages(compiled)
    # Bacaan berisi TETAP utuh (stub tidak dianggap bacaan isi).
    assert json.loads(tools[0]["content"])["content"] == body
    # Stub asli dibiarkan apa adanya (bukan entri yang dipertahankan).
    assert json.loads(tools[1]["content"]).get("already_available") is True
    assert stats["context_read_duplicates_shrunk"] == 0


# --------------------------------------------------------------------------- #
# F. assistant tool_calls pasangan tidak disentuh + tool_call_id utuh.
# --------------------------------------------------------------------------- #
def test_assistant_tool_calls_untouched_and_ids_intact(monkeypatch) -> None:
    _enable_compression(monkeypatch)
    body = "\n".join(f"line {i}" for i in range(1, 25))
    history = _history_with_reads(
        [
            {"id": "c1", "path": "a.py", "content": _read_payload("a.py", 5, 28, body)},
            {"id": "c2", "path": "a.py", "content": _read_payload("a.py", 5, 28, body)},
            {"id": "c3", "path": "a.py", "content": _read_payload("a.py", 5, 28, body)},
        ]
    )
    compiled, stats = _compile(_orch(), history)
    assert [m["tool_call_id"] for m in _tool_messages(compiled)] == ["c1", "c2", "c3"]
    assistants = [m for m in compiled if m.get("role") == "assistant"]
    assert len(assistants) == 3
    assert [a["tool_calls"][0]["id"] for a in assistants] == ["c1", "c2", "c3"]
    assert json.loads(_tool_messages(compiled)[2]["content"])["content"] == body
    assert stats["context_read_duplicates_shrunk"] == 2


# --------------------------------------------------------------------------- #
# G. bacaan UTUH: identitas (path) saja -> 1-766 lama menyusut oleh 1-780 baru.
# --------------------------------------------------------------------------- #
def _read_payload_total(path: str, start: int, end: int, total: int, content: str) -> str:
    return json.dumps(
        {
            "path": path,
            "start_line": start,
            "end_line": end,
            "total_lines": total,
            "content": content,
        }
    )


def test_full_read_identity_ignores_line_count_change(monkeypatch) -> None:
    _enable_compression(monkeypatch)
    old_body = "\n".join(f"old {i}" for i in range(1, 767))
    new_body = "\n".join(f"new {i}" for i in range(1, 781))
    history = _history_with_reads(
        [
            {"id": "c1", "path": "a.py", "content": _read_payload_total("a.py", 1, 766, 766, old_body)},
            {"id": "c2", "path": "a.py", "content": _read_payload_total("a.py", 1, 780, 780, new_body)},
        ]
    )
    compiled, stats = _compile(_orch(), history)
    tools = _tool_messages(compiled)
    # Bacaan utuh lama (1-766) disusutkan sebagai BASI oleh bacaan utuh baru.
    assert "read_file duplikat" in tools[0]["content"].lower()
    assert "basi" in tools[0]["content"].lower()
    assert "berubah" in tools[0]["content"].lower()
    assert "a.py" in tools[0]["content"]
    assert len(tools[0]["content"]) < len(tools[1]["content"])
    # Bacaan utuh terbaru (1-780) tetap utuh.
    assert json.loads(tools[1]["content"])["content"] == new_body
    assert stats["context_read_duplicates_shrunk"] == 1
    # history asli tidak disentuh.
    assert history.messages[-1].content == _read_payload_total(
        "a.py", 1, 780, 780, new_body
    )


def test_full_read_without_explicit_bounds_is_full(monkeypatch) -> None:
    _enable_compression(monkeypatch)
    # Payload tanpa start_line/end_line sama sekali -> dianggap bacaan utuh.
    old_body = "\n".join(f"old {i}" for i in range(1, 21))
    new_body = "\n".join(f"new {i}" for i in range(1, 31))
    history = _history_with_reads(
        [
            {"id": "c1", "path": "a.py", "content": json.dumps({"path": "a.py", "total_lines": 20, "content": old_body})},
            {"id": "c2", "path": "a.py", "content": json.dumps({"path": "a.py", "total_lines": 30, "content": new_body})},
        ]
    )
    compiled, stats = _compile(_orch(), history)
    tools = _tool_messages(compiled)
    assert "basi" in tools[0]["content"].lower()
    assert json.loads(tools[1]["content"])["content"] == new_body
    assert stats["context_read_duplicates_shrunk"] == 1


# --------------------------------------------------------------------------- #
# H. outline: identitas (path) saja -> outline hash lama menyusut oleh hash baru.
# --------------------------------------------------------------------------- #
def test_outline_identity_ignores_content_hash(monkeypatch) -> None:
    _enable_compression(monkeypatch)
    old_outline = "class A line 1\n  run line 10"
    new_outline = "class A line 1\n  run line 10\nclass B line 40"
    old_payload = json.dumps(
        {
            "path": "src/orchestrator.py",
            "total_lines": 400,
            "content_stub": True,
            "content_hash": "a" * 40,
            "outline": old_outline,
        }
    )
    new_payload = json.dumps(
        {
            "path": "src/orchestrator.py",
            "total_lines": 460,
            "content_stub": True,
            "content_hash": "b" * 40,
            "outline": new_outline,
        }
    )
    history = _history_with_reads(
        [
            {"id": "o1", "path": "src/orchestrator.py", "content": old_payload},
            {"id": "o2", "path": "src/orchestrator.py", "content": new_payload},
        ]
    )
    compiled, stats = _compile(_orch(), history)
    tools = _tool_messages(compiled)
    assert "read_file duplikat" in tools[0]["content"].lower()
    assert "basi" in tools[0]["content"].lower()
    assert "outline" in tools[0]["content"].lower()
    assert "src/orchestrator.py" in tools[0]["content"]
    assert json.loads(tools[1]["content"])["outline"] == new_outline
    assert stats["context_read_duplicates_shrunk"] == 1


# --------------------------------------------------------------------------- #
# I. bacaan utuh + bacaan rentang sebagian file sama -> dua-duanya utuh.
# --------------------------------------------------------------------------- #
def test_full_read_and_partial_range_coexist(monkeypatch) -> None:
    _enable_compression(monkeypatch)
    body = "\n".join(f"line {i}" for i in range(1, 51))
    history = _history_with_reads(
        [
            {"id": "c1", "path": "a.py", "content": _read_payload_total("a.py", 1, 50, 50, body)},
            {"id": "c2", "path": "a.py", "content": _read_payload_total("a.py", 10, 20, 50, "B" * 120)},
        ]
    )
    compiled, stats = _compile(_orch(), history)
    tools = _tool_messages(compiled)
    assert json.loads(tools[0]["content"])["content"] == body
    assert json.loads(tools[1]["content"])["content"] == "B" * 120
    assert stats["context_read_duplicates_shrunk"] == 0


# --------------------------------------------------------------------------- #
# J. compression MATI -> dedup rentang tetap jalan.
# --------------------------------------------------------------------------- #
def _disable_compression(monkeypatch: Any) -> None:
    import agent_ai.config.settings as settings

    monkeypatch.setattr(settings, "compression_enabled", lambda: False)


def test_compression_off_still_dedups_covering_read(monkeypatch) -> None:
    _disable_compression(monkeypatch)
    body = "\n".join(f"line {i}" for i in range(1, 121))
    history = _history_with_reads(
        [
            {"id": "c1", "path": "a.py", "content": _read_payload_total("a.py", 1, 120, 120, body)},
            {"id": "c2", "path": "a.py", "content": _read_payload_total("a.py", 1, 120, 120, body)},
        ]
    )
    compiled, stats = _compile(_orch(), history)
    tools = _tool_messages(compiled)
    assert len(tools) == 2
    # Bacaan pertama disusutkan (duplikat identik: yang terbaru dipertahankan
    # pada tahap identitas), stat terisi, history asli utuh.
    assert stats["context_read_duplicates_shrunk"] >= 1
    assert "duplikat" in tools[0]["content"].lower()
    assert json.loads(tools[1]["content"])["content"] == body


def test_compression_off_covering_subrange_becomes_stub(monkeypatch) -> None:
    _disable_compression(monkeypatch)
    lines = [f"line {i}" for i in range(1, 201)]
    body = "\n".join(lines)
    history = _history_with_reads(
        [
            {"id": "c1", "path": "a.py", "content": _read_payload_total("a.py", 1, 200, 200, body)},
            {
                "id": "c2",
                "path": "a.py",
                "content": _read_payload_total("a.py", 50, 150, 200, "\n".join(lines[49:150])),
            },
        ]
    )
    compiled, stats = _compile(_orch(), history)
    tools = _tool_messages(compiled)
    # Bacaan pertama TETAP utuh.
    assert json.loads(tools[0]["content"])["content"] == body
    # Bacaan kedua (rentang tercakup penuh) jadi stub pendek.
    assert "duplikat" in tools[1]["content"].lower()
    assert "a.py" in tools[1]["content"]
    assert "50-150" in tools[1]["content"]
    assert "sudah tersedia" in tools[1]["content"].lower()
    assert len(tools[1]["content"]) < 400
    assert stats["context_read_duplicates_shrunk"] == 1


# --------------------------------------------------------------------------- #
# K. rentang tercakup penuh -> stub; overlap sebagian -> bagian baru tetap ada.
# --------------------------------------------------------------------------- #
def test_covered_range_stub_and_partial_overlap_keeps_new_part(monkeypatch) -> None:
    _enable_compression(monkeypatch)
    lines = [f"line {i}" for i in range(1, 101)]
    body = "\n".join(lines[:80])
    history = _history_with_reads(
        [
            {"id": "c1", "path": "a.py", "content": _read_payload_total("a.py", 1, 80, 100, body)},
            {
                "id": "c2",
                "path": "a.py",
                "content": _read_payload_total("a.py", 41, 60, 100, "\n".join(lines[40:60])),
            },
            {
                "id": "c3",
                "path": "a.py",
                "content": _read_payload_total("a.py", 60, 100, 100, "\n".join(lines[59:100])),
            },
        ]
    )
    compiled, stats = _compile(_orch(), history)
    tools = _tool_messages(compiled)
    # c1 utuh.
    assert json.loads(tools[0]["content"])["content"] == body
    # c2: rentang 41-60 tercakup penuh oleh c1 -> stub.
    assert "duplikat" in tools[1]["content"].lower()
    assert "41-60" in tools[1]["content"]
    # c3: 60-100 hanya beririsan sebagian (baris 81-100 baru) -> TIDAK disusutkan,
    # bagian baru tetap dikirim.
    c3_body = json.loads(tools[2]["content"])["content"]
    assert c3_body == "\n".join(lines[59:100])
    assert "line 100" in c3_body
    assert stats["context_read_duplicates_shrunk"] == 1


# --------------------------------------------------------------------------- #
# L. file berubah sesudah bacaan pertama -> bacaan berikutnya TIDAK di-dedup.
# --------------------------------------------------------------------------- #
def test_changed_file_covering_range_not_deduped(monkeypatch) -> None:
    _enable_compression(monkeypatch)
    old_body = "\n".join(f"old {i}" for i in range(1, 61))
    new_body = "\n".join(f"new {i}" for i in range(1, 61))
    history = _history_with_reads(
        [
            {"id": "c1", "path": "a.py", "content": _read_payload_total("a.py", 1, 60, 60, old_body)},
            {"id": "c2", "path": "a.py", "content": _read_payload_total("a.py", 10, 30, 60, new_body[:100])},
        ]
    )
    compiled, stats = _compile(_orch(), history)
    tools = _tool_messages(compiled)
    # Isi sesudah edit berbeda -> bacaan kedua tidak boleh jadi stub.
    assert json.loads(tools[0]["content"])["content"] == old_body
    assert json.loads(tools[1]["content"])["content"] == new_body[:100]
    assert stats["context_read_duplicates_shrunk"] == 0


def test_outline_does_not_shrink_content_read(monkeypatch) -> None:
    _enable_compression(monkeypatch)
    outline_payload = json.dumps(
        {
            "path": "a.py",
            "total_lines": 60,
            "content_stub": True,
            "content_hash": "c" * 40,
            "outline": "class A line 1",
        }
    )
    body = "\n".join(f"line {i}" for i in range(1, 61))
    history = _history_with_reads(
        [
            {"id": "o1", "path": "a.py", "content": outline_payload},
            {"id": "c1", "path": "a.py", "content": _read_payload_total("a.py", 1, 60, 60, body)},
        ]
    )
    compiled, stats = _compile(_orch(), history)
    tools = _tool_messages(compiled)
    assert json.loads(tools[0]["content"])["outline"] == "class A line 1"
    assert json.loads(tools[1]["content"])["content"] == body
    assert stats["context_read_duplicates_shrunk"] == 0

