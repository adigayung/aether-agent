"""Unit test Tool Output Gate (Tahap 1 penghematan token AETHER).

Kontrak yang diuji (`agent_ai.core.tool_output_gate.gate_tool_output`):

    * output <= max_chars (4000) -> masuk history APA ADANYA, locator None
    * output >  max_chars        -> ringkasan + locator; file cache ditulis dan
                                   isinya PERSIS sama dengan output asli
    * `run_command` yang memuat FAILED/Error/Traceback -> tetap MENTAH di
      history, tetapi salinan penuh tetap ditulis ke file cache
    * batas: 4001 kena gate, 3999 tidak
    * PENGECUALIAN: output tool retrieval terstruktur (`read_file`,
      `search_code`, `list_files`) TIDAK dipangkas karena payload JSON-nya
      adalah kontrak retrieval-dedup runtime (lihat RETRIEVAL_STRUCTURED_TOOLS)

Catatan: tool yang dipakai untuk menguji pemangkasan adalah tool NON-retrieval
dan NON-mutasi (mis. `diff_file`, `run_command`), karena `read_file` /
`search_code` / `list_files` kini di-shape selektif (bukan dipangkas buta) dan
tool MUTASI (`edit_file`, `write_file`, `delete_file`, `move_file`) serta
output multimodal (`view_image`) SELALU lewat utuh.

Jalankan:
    python -m pytest tests/test_tool_output_gate.py
"""

from __future__ import annotations

from pathlib import Path

from agent_ai.core.tool_output_gate import (
    DEFAULT_MAX_CHARS,
    RETRIEVAL_STRUCTURED_TOOLS,
    SUMMARY_LINES,
    cache_path,
    gate_tool_output,
)


def _lines(count: int, prefix: str = "baris") -> str:
    """Output multi-baris dengan panjang > 4000 char."""
    return "\n".join(f"{prefix} {i:04d} lorem ipsum dolor sit amet" for i in range(count))


#: Tool NON-retrieval & NON-mutasi untuk menguji pemangkasan panjang.
_GATED_TOOL = "diff_file"


def test_small_output_returns_raw_and_no_locator(tmp_path: Path) -> None:
    """Output 500 char -> kembali mentah, locator None, tidak ada file cache."""
    output = "x" * 500
    history_text, locator = gate_tool_output(_GATED_TOOL, output, task_id="t1", root=tmp_path)

    assert history_text == output
    assert locator is None
    assert not (tmp_path / ".aether").exists()


def test_large_output_is_gated_and_cache_holds_full_output(tmp_path: Path) -> None:
    """Output 10.000 char -> ringkasan + locator; file cache berisi output asli."""
    output = _lines(400)  # ~ 15.000 char
    assert len(output) > 10_000

    history_text, locator = gate_tool_output(_GATED_TOOL, output, task_id="t1", root=tmp_path)

    assert locator is not None
    cache_file = Path(locator)
    assert cache_file.is_file()
    # File cache = sumber kebenaran: isinya PERSIS sama dengan output asli.
    assert cache_file.read_text(encoding="utf-8") == output
    # Lokasi cache sesuai spesifikasi: <root>/.aether/cache/tool_output/...
    assert cache_file.parent == tmp_path / ".aether" / "cache" / "tool_output"
    assert cache_file.name.startswith("t1_diff_file_")
    assert cache_file.suffix == ".md"

    # Format history_text persis seperti kontrak.
    head = "\n".join(output.splitlines()[:SUMMARY_LINES])
    expected = (
        f"[TOOL OUTPUT DIPANGKAS] tool=diff_file panjang_asli={len(output)} char, "
        f"disimpan di {cache_file}. Ringkasan {SUMMARY_LINES} baris pertama:\n"
        f"{head}\n"
        f"[Untuk detail, baca file di {cache_file} dengan read_file]"
    )
    assert history_text == expected
    # History jauh lebih kecil dari output asli (hemat token).
    assert len(history_text) < len(output)


def test_run_command_large_output_is_gated(tmp_path: Path) -> None:
    """run_command sukses (tanpa marker kegagalan) > 4000 char -> dipangkas."""
    output = _lines(400)
    history_text, locator = gate_tool_output("run_command", output, task_id="t1", root=tmp_path)

    assert locator is not None and Path(locator).is_file()
    assert history_text.startswith("[TOOL OUTPUT DIPANGKAS] tool=run_command ")


def test_run_command_failure_output_stays_raw_but_cache_is_written(tmp_path: Path) -> None:
    """run_command dengan FAILED -> mentah di history, file cache tetap ada."""
    output = _lines(400) + "\nFAILED tests/test_example.py::test_something"
    assert len(output) > 10_000

    history_text, locator = gate_tool_output("run_command", output, task_id="t1", root=tmp_path)

    assert history_text == output
    assert locator is not None
    cache_file = Path(locator)
    assert cache_file.is_file()
    assert cache_file.read_text(encoding="utf-8") == output


def test_run_command_error_and_traceback_markers_are_raw(tmp_path: Path) -> None:
    """Marker Error/Traceback juga membuat output run_command tetap mentah."""
    for marker in ("Error", "Traceback (most recent call last)"):
        output = _lines(400) + f"\n{marker}"
        history_text, locator = gate_tool_output(
            "run_command", output, task_id="t1", root=tmp_path
        )
        assert history_text == output
        assert locator is not None and Path(locator).is_file()


def test_threshold_boundary_4001_gated_3999_not(tmp_path: Path) -> None:
    """Ambang default 4000 char: 4001 kena gate, 3999 tidak."""
    assert DEFAULT_MAX_CHARS == 4000

    big = "a" * 4001
    history_text, locator = gate_tool_output(_GATED_TOOL, big, task_id="t1", root=tmp_path)
    assert locator is not None
    assert history_text.startswith(
        f"[TOOL OUTPUT DIPANGKAS] tool={_GATED_TOOL} panjang_asli=4001 char"
    )

    small = "a" * 3999
    history_text_small, locator_small = gate_tool_output(
        _GATED_TOOL, small, task_id="t1", root=tmp_path
    )
    assert locator_small is None
    assert history_text_small == small


def test_retrieval_structured_tools_are_not_gated(tmp_path: Path) -> None:
    """PENGECUALIAN: read_file/search_code/list_files tidak dipangkas.

    Payload JSON ketiga tool itu di-parse runtime retrieval-dedup
    (`_read_result_span` / `_search_result_key` / `_listing_result_key`).
    Bila dipangkas, runtime tidak dapat melepas dedup saat isi terbuang ->
    Agent hanya menerima stub dan tidak pernah memperoleh datanya.
    """
    assert set(RETRIEVAL_STRUCTURED_TOOLS) == {"read_file", "search_code", "list_files"}

    for tool_name in RETRIEVAL_STRUCTURED_TOOLS:
        output = _lines(400)
        history_text, locator = gate_tool_output(
            tool_name, output, task_id="t1", root=tmp_path
        )
        assert history_text == output, tool_name
        assert locator is None, tool_name
    # Tidak ada file cache yang ditulis untuk output yang tidak dipangkas.
    assert not (tmp_path / ".aether").exists()


def test_gate_reports_locator_for_10k_output_format(tmp_path: Path) -> None:
    """Contoh history_text untuk output 10.000 char (dokumentasi kontrak)."""
    output = ("x" * 99 + "\n") * 100  # 10.000 char, 100 baris
    assert len(output) == 10_000

    history_text, locator = gate_tool_output(_GATED_TOOL, output, task_id="t1", root=tmp_path)

    assert locator is not None
    lines = history_text.splitlines()
    assert lines[0].startswith(
        f"[TOOL OUTPUT DIPANGKAS] tool={_GATED_TOOL} panjang_asli=10000 char, "
    )
    assert lines[0].endswith(f"Ringkasan {SUMMARY_LINES} baris pertama:")
    # 20 baris pertama output asli ada di ringkasan.
    assert len(lines) == 1 + SUMMARY_LINES + 1
    assert lines[1:-1] == output.splitlines()[:SUMMARY_LINES]
    assert lines[-1] == f"[Untuk detail, baca file di {locator} dengan read_file]"
    # Hemat token: 10.000 char -> ~2.500 char.
    assert len(history_text) < 3000


def test_cache_path_format(tmp_path: Path) -> None:
    """Nama file cache: <task_id>_<tool_name>_<timestamp>.md di cache dir."""
    path = cache_path("task-abc", "run_command", root=tmp_path, timestamp="20240101-000000")
    assert path == (
        tmp_path / ".aether" / "cache" / "tool_output" / "task-abc_run_command_20240101-000000.md"
    )


def test_gate_never_raises_on_unwritable_cache(tmp_path: Path) -> None:
    """Cache gagal ditulis -> output dikembalikan mentah (tanpa locator palsu)."""
    blocker = tmp_path / ".aether"
    blocker.write_text("bukan directory", encoding="utf-8")  # file, bukan folder

    output = "b" * 9000
    history_text, locator = gate_tool_output(_GATED_TOOL, output, task_id="t1", root=tmp_path)

    assert history_text == output
    assert locator is None


def test_gate_can_be_disabled(tmp_path: Path) -> None:
    """enabled=False -> gate tidak memangkas apa pun."""
    output = "c" * 9000
    history_text, locator = gate_tool_output(
        _GATED_TOOL, output, task_id="t1", root=tmp_path, enabled=False
    )
    assert history_text == output
    assert locator is None


def test_gate_falls_back_to_cwd_when_project_root_unknown(tmp_path: Path, monkeypatch) -> None:
    """Root tidak diketahui -> gate TIDAK fail-open: jatuh ke `<cwd>/.aether/cache/tool_output`.

    Regresi: dulu `_resolve_root` -> None membuat `cache_path` -> None sehingga
    output 10.000 char masuk history MENTAH (gate tampak tidak aktif).
    """
    monkeypatch.chdir(tmp_path)

    output = ("x" * 99 + "\n") * 100  # 10.000 char, 100 baris
    assert len(output) == 10_000

    for root in (None, ""):
        history_text, locator = gate_tool_output(
            _GATED_TOOL, output, task_id="t-noroot", root=root, brain=None
        )
        # TIDAK boleh mentah: harus ringkasan + locator.
        assert history_text != output, f"root={root!r} masih mengembalikan output mentah"
        assert history_text.startswith(
            f"[TOOL OUTPUT DIPANGKAS] tool={_GATED_TOOL} panjang_asli=10000 char"
        ), f"root={root!r}"
        assert locator is not None, f"root={root!r} tidak punya locator"
        cache_file = Path(locator)
        assert cache_file.is_file(), f"root={root!r} cache tidak dibuat"
        # File cache ada di directory fallback: <cwd>/.aether/cache/tool_output.
        assert cache_file.parent == Path.cwd() / ".aether" / "cache" / "tool_output"
        assert cache_file.read_text(encoding="utf-8") == output
