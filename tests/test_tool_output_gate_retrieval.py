"""Unit test Tool Output Gate — shaping retrieval (read_file / search_code).

Kontrak yang diuji (`agent_ai.core.tool_output_gate.gate_tool_output`):

    1. read_file file BESAR yang dibaca utuh -> stub berisi OUTLINE (ast untuk
       .py) + total baris + petunjuk read_file rentang baris. JSON tetap bentuk
       sama: `path` + `total_lines` + `content` (kini stub) + `content_hash`.
    2. read_file file KECIL (< 800 baris) -> lewat UTUH apa adanya.
    3. read_file RENTANG BARIS -> SELALU lewat utuh persis, berapa pun besar
       file / panjang rentang.
    4. Baca file sama dua kali: (a) baca kedua = stub `already_available`
       -> dilengkapi `outline` + `content_hash` + `hint` (tidak pikun);
       (b) baca dua kali full-read file besar -> `content` tetap stub
       (tidak pernah kirim isi utuh lagi).
    5. search_code kebanyakan -> match dibatasi, `matches_total` (asli),
       `matches_shown`, `matches_omitted`, `files` dilaporkan.
    6. Passthrough: error, tool mutasi, multimodal, payload non-JSON.
    7. Fail-open: outline gagal / payload rusak -> output asli lewat apa adanya.
    8. Gate dimatikan dari `data/settings.json` -> perilaku kembali seperti
       semula (retrieval tidak diubah sama sekali).

Jalankan:
    python -m pytest tests/test_tool_output_gate_retrieval.py -q
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_ai import config as config_pkg
from agent_ai.core import tool_output_gate as gate_module
from agent_ai.core.tool_output_gate import (
    DEFAULT_READ_FILE_STUB_MIN_LINES,
    DEFAULT_SEARCH_CODE_MAX_MATCHES,
    gate_tool_output,
)


# --------------------------------------------------------------------------- #
# Helper
# --------------------------------------------------------------------------- #
def _py_source(n_funcs: int) -> str:
    """Source Python valid dengan `n_funcs` fungsi (tiap fungsi 3 baris)."""
    parts = ["import os", "", ""]
    for i in range(n_funcs):
        parts.append(f"def func_{i:03d}(value):")
        parts.append(f"    return value + {i}")
        parts.append("")
    return "\n".join(parts)


def _read_payload_payload(source: str, path: str = "big.py") -> str:
    """Payload full-read read_file seperti produksi (`path`, `total_lines`, `content`)."""
    return json.dumps(
        {
            "path": path,
            "total_lines": len(source.splitlines()),
            "content": source,
        },
        ensure_ascii=False,
    )


def _big_file(tmp_path: Path, name: str = "big.py", n_funcs: int = 300) -> str:
    source = _py_source(n_funcs)  # ~ 900+ baris
    (tmp_path / name).write_text(source, encoding="utf-8")
    assert len(source.splitlines()) >= DEFAULT_READ_FILE_STUB_MIN_LINES
    return source


# --------------------------------------------------------------------------- #
# 1. File besar dibaca utuh -> stub berisi outline
# --------------------------------------------------------------------------- #
def test_big_full_read_becomes_outline_stub(tmp_path: Path) -> None:
    source = _big_file(tmp_path)
    total = len(source.splitlines())
    payload = _read_payload_payload(source)

    history_text, locator = gate_tool_output(
        "read_file", payload, task_id="t1", root=tmp_path
    )

    assert locator is None  # gate retrieval tidak menulis file cache
    data = json.loads(history_text)
    # Bentuk JSON SAMA: path + total_lines + content tetap ada (metadata dedup)
    assert data["path"] == "big.py"
    assert data["total_lines"] == total
    assert isinstance(data["content"], str) and "content" in data
    # Content diganti stub: menyebut total baris + petunjuk rentang baris
    assert "READ_FILE STUB" in data["content"]
    assert f"{total} baris" in data["content"]
    assert "start_line" in data["content"] and "end_line" in data["content"]
    assert "read_file" in data["content"]
    # Outline berisi class/function + nomor baris (dari helper symbol existing)
    assert "outline" in data
    assert "func_000" in data["outline"] and "line 4" in data["outline"]
    assert "func_005" in data["outline"]
    # Outline dibatasi jumlah barisnya agar stub tetap hemat token.
    assert "symbol lain" in data["outline"] or len(data["outline"].splitlines()) <= 120
    # Metadata dedup tambahan
    assert data["content_stub"] is True
    assert isinstance(data["content_hash"], str) and len(data["content_hash"]) == 40
    # Isi penuh TIDAK masuk history (hemat token)
    assert "return value + 299" not in history_text
    assert len(history_text) < len(payload)


def test_big_full_read_with_code_body_saves_most_tokens(tmp_path: Path) -> None:
    """File besar berisi kode nyata -> stub jauh lebih kecil dari isi penuh."""
    lines: list[str] = []
    for i in range(60):
        lines.append(f"def handler_{i:03d}(payload, options):")
        lines.extend(
            f"    value_{j} = payload.get('key_{j}', {j})  # komentar penjelas panjang"
            for j in range(20)
        )
        lines.append("    return value_0")
        lines.append("")
    source = "\n".join(lines)
    (tmp_path / "big.py").write_text(source, encoding="utf-8")
    total = len(source.splitlines())
    assert total >= DEFAULT_READ_FILE_STUB_MIN_LINES
    payload = _read_payload_payload(source)

    history_text, _ = gate_tool_output(
        "read_file", payload, task_id="t1", root=tmp_path
    )
    data = json.loads(history_text)
    assert "READ_FILE STUB" in data["content"]
    assert "handler_000" in data.get("outline", "")
    # Stub < 15% ukuran payload asli (target utama: hemat token).
    assert len(history_text) < len(payload) * 0.15


# --------------------------------------------------------------------------- #
# 2. File kecil -> lewat utuh
# --------------------------------------------------------------------------- #
def test_small_full_read_passes_through_untouched(tmp_path: Path) -> None:
    source = _py_source(5)  # jauh di bawah 800 baris
    (tmp_path / "small.py").write_text(source, encoding="utf-8")
    payload = _read_payload_payload(source, path="small.py")

    history_text, locator = gate_tool_output(
        "read_file", payload, task_id="t1", root=tmp_path
    )

    assert history_text == payload
    assert locator is None


def test_threshold_is_800_lines_by_default() -> None:
    assert DEFAULT_READ_FILE_STUB_MIN_LINES == 800


# --------------------------------------------------------------------------- #
# 3. Rentang baris SELALU utuh persis
# --------------------------------------------------------------------------- #
def test_line_range_read_always_passes_through_exactly(tmp_path: Path) -> None:
    source = _big_file(tmp_path)
    total = len(source.splitlines())
    lines = source.splitlines()
    start, end = 1, total  # rentang SANGAT besar pada file besar
    content = "\n".join(lines[start - 1 : end])
    payload = json.dumps(
        {
            "path": "big.py",
            "start_line": start,
            "end_line": end,
            "total_lines": total,
            "content": content,
            "content_numbered": "fake-numbered",
        },
        ensure_ascii=False,
    )

    history_text, locator = gate_tool_output(
        "read_file", payload, task_id="t1", root=tmp_path
    )

    assert history_text == payload  # persis, tidak di-stub
    assert locator is None
    data = json.loads(history_text)
    assert data["content"] == content
    assert "return value + 299" in data["content"]


def test_symbol_read_passes_through_exactly(tmp_path: Path) -> None:
    source = _big_file(tmp_path)
    payload = json.dumps(
        {
            "path": "big.py",
            "symbol": {"name": "func_005", "start_line": 18, "end_line": 19},
            "start_line": 18,
            "end_line": 19,
            "total_lines": len(source.splitlines()),
            "content": "def func_005(value):\n    return value + 5",
        },
        ensure_ascii=False,
    )
    history_text, _ = gate_tool_output(
        "read_file", payload, task_id="t1", root=tmp_path
    )
    assert history_text == payload


# --------------------------------------------------------------------------- #
# 4a. Baca dua kali: stub already_available dilengkapi outline
# --------------------------------------------------------------------------- #
def test_second_read_stub_gets_outline_not_bare_already_available(
    tmp_path: Path,
) -> None:
    _big_file(tmp_path)
    stub = json.dumps(
        {
            "path": "big.py",
            "start_line": 1,
            "end_line": 900,
            "total_lines": 900,
            "already_read": True,
            "already_available": True,
            "cache_hit": True,
            "message": "ALREADY_AVAILABLE: ...",
        },
        ensure_ascii=False,
    )

    history_text, locator = gate_tool_output(
        "read_file", stub, task_id="t1", root=tmp_path
    )

    assert locator is None
    data = json.loads(history_text)
    # Tetap stub (tidak mengirim isi), tapi TIDAK kehilangan peta.
    assert data["already_available"] is True
    assert "content" not in data
    assert data["content_stub"] is True
    assert "func_000" in data.get("outline", "")
    assert isinstance(data.get("content_hash"), str)
    assert "read_file" in data.get("hint", "")
    assert data["message"].startswith("ALREADY_AVAILABLE")


def test_second_small_read_stub_untouched(tmp_path: Path) -> None:
    (tmp_path / "small.py").write_text(_py_source(3), encoding="utf-8")
    stub = json.dumps(
        {
            "path": "small.py",
            "start_line": 1,
            "end_line": 11,
            "total_lines": 11,
            "already_read": True,
            "already_available": True,
            "cache_hit": True,
            "message": "ALREADY_AVAILABLE: ...",
        },
        ensure_ascii=False,
    )
    history_text, _ = gate_tool_output(
        "read_file", stub, task_id="t1", root=tmp_path
    )
    assert history_text == stub


# --------------------------------------------------------------------------- #
# 4b. Baca dua kali full-read file besar -> tidak pernah kirim isi utuh
# --------------------------------------------------------------------------- #
def test_repeated_full_read_never_sends_full_content_again(tmp_path: Path) -> None:
    source = _big_file(tmp_path)
    payload = _read_payload_payload(source)

    first, _ = gate_tool_output("read_file", payload, task_id="t1", root=tmp_path)
    second, _ = gate_tool_output("read_file", payload, task_id="t1", root=tmp_path)

    for text in (first, second):
        data = json.loads(text)
        assert "READ_FILE STUB" in data["content"]
        assert "return value + 299" not in text
    # Stub deterministik untuk isi yang sama.
    assert first == second


# --------------------------------------------------------------------------- #
# 5. search_code kebanyakan -> dibatasi + total asli + daftar file
# --------------------------------------------------------------------------- #
def test_search_code_many_matches_is_bounded_but_reports_totals(
    tmp_path: Path,
) -> None:
    matches = [
        {"file": f"src/f{i % 4}.py", "line": i + 1, "text": f"needle {i}"}
        for i in range(DEFAULT_SEARCH_CODE_MAX_MATCHES + 35)
    ]
    payload = json.dumps(
        {
            "query": "needle",
            "path": ".",
            "count": len(matches),
            "truncated": False,
            "matches": matches,
        },
        ensure_ascii=False,
    )

    history_text, locator = gate_tool_output(
        "search_code", payload, task_id="t1", root=tmp_path
    )

    assert locator is None
    data = json.loads(history_text)
    # Kontrak dedup `_search_result_key` tetap terpenuhi.
    assert data["query"] == "needle"
    assert data["path"] == "."
    assert isinstance(data["matches"], list)
    assert len(data["matches"]) == DEFAULT_SEARCH_CODE_MAX_MATCHES
    # Tidak potong diam-diam: total asli + daftar file dilaporkan.
    assert data["matches_total"] == len(matches)
    assert data["matches_shown"] == DEFAULT_SEARCH_CODE_MAX_MATCHES
    assert data["matches_omitted"] == len(matches) - DEFAULT_SEARCH_CODE_MAX_MATCHES
    assert data["files"] == ["src/f0.py", "src/f1.py", "src/f2.py", "src/f3.py"]
    assert data["truncated_by_gate"] is True
    assert "match" in data["gate_note"]
    assert len(history_text) < len(payload)


def test_search_code_few_matches_passes_through(tmp_path: Path) -> None:
    payload = json.dumps(
        {
            "query": "needle",
            "path": ".",
            "count": 2,
            "truncated": False,
            "matches": [
                {"file": "a.py", "line": 1, "text": "needle"},
                {"file": "b.py", "line": 2, "text": "needle"},
            ],
        },
        ensure_ascii=False,
    )
    history_text, _ = gate_tool_output(
        "search_code", payload, task_id="t1", root=tmp_path
    )
    assert history_text == payload


# --------------------------------------------------------------------------- #
# 6. Passthrough: error, tool mutasi, multimodal, non-JSON
# --------------------------------------------------------------------------- #
def test_error_payload_passes_through_untouched(tmp_path: Path) -> None:
    error_payload = json.dumps(
        {"path": "big.py", "error": "File terlalu besar", "total_lines": 9000},
        ensure_ascii=False,
    )
    history_text, locator = gate_tool_output(
        "read_file", error_payload, task_id="t1", root=tmp_path
    )
    assert history_text == error_payload
    assert locator is None

    # Error string biasa (bukan JSON) juga lewat utuh.
    plain = "ToolExecutionError: File tidak ditemukan: big.py"
    history_text2, _ = gate_tool_output(
        "read_file", plain, task_id="t1", root=tmp_path
    )
    assert history_text2 == plain


def test_mutating_tools_pass_through_untouched(tmp_path: Path) -> None:
    diff = "--- a/x.py\n+++ b/x.py\n" + ("+baris baru\n" * 5000)
    for tool_name in ("edit_file", "write_file", "delete_file", "move_file"):
        history_text, locator = gate_tool_output(
            tool_name, diff, task_id="t1", root=tmp_path
        )
        assert history_text == diff, tool_name
        assert locator is None, tool_name


def test_other_multimodal_output_passes_through_untouched(tmp_path: Path) -> None:
    multimodal = json.dumps(
        {"path": "./p.png", "result": "x" * 9000, "images": [{"data": "AAA"}]}
    )
    history_text, _ = gate_tool_output(
        "view_image", multimodal, task_id="t1", root=tmp_path
    )
    assert history_text == multimodal


# --------------------------------------------------------------------------- #
# 7. Fail-open
# --------------------------------------------------------------------------- #
def test_fail_open_when_outline_raises(tmp_path: Path, monkeypatch) -> None:
    source = _big_file(tmp_path)
    payload = _read_payload_payload(source)

    def boom(*args, **kwargs):
        raise RuntimeError("outline gagal")

    monkeypatch.setattr(gate_module, "_outline_text", boom)

    # Fail-open: gate TIDAK melempar dan TIDAK merusak payload.
    history_text, locator = gate_tool_output(
        "read_file", payload, task_id="t1", root=tmp_path
    )
    assert locator is None
    data = json.loads(history_text)
    assert data["path"] == "big.py" and data["total_lines"] == len(source.splitlines())
    assert isinstance(data["content"], str)


def test_stub_without_outline_still_explains_how_to_read(
    tmp_path: Path, monkeypatch
) -> None:
    source = _big_file(tmp_path)
    payload = _read_payload_payload(source)

    monkeypatch.setattr(gate_module, "_outline_text", lambda *a, **k: "")

    history_text, _ = gate_tool_output(
        "read_file", payload, task_id="t1", root=tmp_path
    )
    data = json.loads(history_text)
    # Stub tetap diberikan: total baris + petunjuk rentang baris.
    assert "READ_FILE STUB" in data["content"]
    assert "start_line" in data["content"]
    assert "tidak tersedia" in data["content"]
    assert "return value + 299" not in history_text


def test_fail_open_when_gate_internals_raise(tmp_path: Path, monkeypatch) -> None:
    source = _big_file(tmp_path)
    payload = _read_payload_payload(source)

    def boom(*args, **kwargs):
        raise RuntimeError("internal error")

    monkeypatch.setattr(gate_module, "_retrieval_shape", boom)

    history_text, locator = gate_tool_output(
        "read_file", payload, task_id="t1", root=tmp_path
    )
    assert history_text == payload  # output asli lewat apa adanya
    assert locator is None


def test_broken_json_passes_through(tmp_path: Path) -> None:
    broken = '{"path": "big.py", "content": "x' + ("y" * 8000)
    history_text, _ = gate_tool_output(
        "read_file", broken, task_id="t1", root=tmp_path
    )
    assert history_text == broken


# --------------------------------------------------------------------------- #
# 8. Gate dimatikan dari settings -> balik seperti semula
# --------------------------------------------------------------------------- #
def test_gate_disabled_via_settings_restores_previous_behavior(
    tmp_path: Path, monkeypatch
) -> None:
    source = _big_file(tmp_path)
    payload = _read_payload_payload(source)

    settings_file = tmp_path / "settings.json"
    settings_file.write_text(
        json.dumps({"tool_output_gate": {"enabled": False}}), encoding="utf-8"
    )
    monkeypatch.setattr(config_pkg.settings, "SETTINGS_PATH", settings_file)

    history_text, locator = gate_tool_output(
        "read_file", payload, task_id="t1", root=tmp_path
    )
    assert history_text == payload  # tidak di-stub sama sekali
    assert locator is None
    assert not (tmp_path / ".aether").exists()


def test_stub_switch_and_threshold_read_from_settings(
    tmp_path: Path, monkeypatch
) -> None:
    source = _big_file(tmp_path)
    payload = _read_payload_payload(source)

    settings_file = tmp_path / "settings.json"
    settings_file.write_text(
        json.dumps(
            {
                "tool_output_gate": {
                    "read_file_stub_enabled": False,
                    "read_file_stub_min_lines": 100000,
                    "search_code_max_matches": 3,
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_pkg.settings, "SETTINGS_PATH", settings_file)

    # Stub dimatikan -> full-read file besar lewat utuh.
    history_text, _ = gate_tool_output(
        "read_file", payload, task_id="t1", root=tmp_path
    )
    assert history_text == payload

    # Ambang & batas match juga dibaca dari settings.
    cfg = config_pkg.settings.tool_output_gate_config()
    assert cfg.read_file_stub_enabled is False
    assert cfg.read_file_stub_min_lines == 100000
    assert cfg.search_code_max_matches == 3


def test_search_code_max_matches_read_from_settings(
    tmp_path: Path, monkeypatch
) -> None:
    matches = [{"file": "a.py", "line": i + 1, "text": "x"} for i in range(10)]
    payload = json.dumps(
        {"query": "x", "path": ".", "count": len(matches), "matches": matches}
    )
    settings_file = tmp_path / "settings.json"
    settings_file.write_text(
        json.dumps({"tool_output_gate": {"search_code_max_matches": 4}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_pkg.settings, "SETTINGS_PATH", settings_file)

    history_text, _ = gate_tool_output(
        "search_code", payload, task_id="t1", root=tmp_path
    )
    data = json.loads(history_text)
    assert len(data["matches"]) == 4
    assert data["matches_total"] == 10


# --------------------------------------------------------------------------- #
# Stub vs dedup: baca rentang setelah full-read file besar HARUS teks persis
# --------------------------------------------------------------------------- #
def test_stub_full_read_releases_covered_claim_for_range_read(tmp_path: Path) -> None:
    """Full-read besar di-stub -> read rentang berikutnya TIDAK dijawab stub."""
    from agent_ai.tools.filesystem import ReadFileTool
    from agent_ai.tools.read_cache import ToolReadCache

    source = _big_file(tmp_path)
    cache = ToolReadCache()
    tool = ReadFileTool(root=tmp_path, read_cache=cache)

    full = tool.execute(path="big.py")
    payload = json.dumps(full, ensure_ascii=False)
    gated, _ = gate_tool_output("read_file", payload, task_id="t1", root=tmp_path)
    assert json.loads(gated).get("content_stub") is True

    # Runtime melepas klaim rentang untuk path yang di-stub gate.
    cache.forget_path("big.py")

    # Rentang baris berikutnya harus berisi teks PERSIS, bukan stub.
    part = tool.execute(path="big.py", start_line=1, end_line=5)
    assert "content" in part
    assert part["content"] == "\n".join(source.splitlines()[:5])
    assert part.get("already_available") is not True


def test_invalidate_stub_read_cache_helper(tmp_path: Path) -> None:
    """Helper orchestrator melepas klaim rentang untuk hasil stub gate saja."""
    from agent_ai.core.orchestrator import AgentOrchestrator
    from agent_ai.tools.filesystem import ReadFileTool
    from agent_ai.tools.read_cache import ToolReadCache
    from agent_ai.tools.registry import build_registry

    source = _big_file(tmp_path)
    cache = ToolReadCache()
    tool = ReadFileTool(root=tmp_path, read_cache=cache)
    full = tool.execute(path="big.py")
    payload = json.dumps(full, ensure_ascii=False)
    gated, _ = gate_tool_output("read_file", payload, task_id="t1", root=tmp_path)

    class _Executor:
        def __init__(self, registry):
            self.registry = registry

    registry = build_registry(root=tmp_path)
    registry.read_cache = cache
    orch = object.__new__(AgentOrchestrator)
    orch.executor = _Executor(registry)

    # Hasil stub gate -> klaim rentang dilepas.
    orch._invalidate_stub_read_cache("read_file", gated)
    assert cache.covered("big.py", 1, 5, (1, 1)) is None
    part = tool.execute(path="big.py", start_line=1, end_line=5)
    assert part["content"] == "\n".join(source.splitlines()[:5])

    # Hasil read biasa (bukan stub) -> TIDAK dilepas.
    tool2 = ReadFileTool(root=tmp_path, read_cache=cache)
    plain = {"path": "big.py", "start_line": 1, "end_line": 5, "total_lines": 5, "content": "x"}
    orch._invalidate_stub_read_cache("read_file", json.dumps(plain))
    assert len(cache) >= 1


# --------------------------------------------------------------------------- #
# Dedup compatibility: payload hasil stub tetap dapat di-parse dedup runtime
# --------------------------------------------------------------------------- #
def test_stub_payload_keeps_dedup_metadata(tmp_path: Path) -> None:
    from agent_ai.core.orchestrator import AgentOrchestrator

    source = _big_file(tmp_path)
    total = len(source.splitlines())
    payload = _read_payload_payload(source)

    history_text, _ = gate_tool_output(
        "read_file", payload, task_id="t1", root=tmp_path
    )

    span = AgentOrchestrator._read_result_span(history_text)
    assert span == ("big.py", 1, total)

    # search_code hasil terbatas tetap dikenali oleh dedup.
    matches = [
        {"file": "a.py", "line": i + 1, "text": "x"}
        for i in range(DEFAULT_SEARCH_CODE_MAX_MATCHES + 5)
    ]
    search_payload = json.dumps(
        {
            "query": "x",
            "path": "src",
            "count": len(matches),
            "matches": matches,
            "context_lines": 2,
        }
    )
    search_out, _ = gate_tool_output(
        "search_code", search_payload, task_id="t1", root=tmp_path
    )
    key = AgentOrchestrator._search_result_key(search_out)
    assert key == ("x", "src", 2)
