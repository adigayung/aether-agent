"""Tool Output Gate — potong tool output di PINTU MASUK history.

Tujuan (Tahap 1 penghematan token AETHER)
-----------------------------------------
Tool output besar (mis. `run_command` sampai 100.000 char, diff `edit_file`
12.000 char, `read_file` sampai 1 MB) saat ini masuk history MENTAH melalui
`AgentOrchestrator._record_tool_result`. History itu dikirim ulang ke LLM pada
setiap round, sehingga output besar membebani konteks berulang kali.

Modul ini melakukan SATU hal saja: MENYARING tool output SEBELUM masuk history.

    output mentah (dari tool)
        |
        +-- panjang <= max_chars  -> masuk history APA ADANYA (locator None)
        |
        +-- panjang >  max_chars  -> output mentah DISIMPAN ke file cache
                                     (sumber kebenaran), dan history hanya
                                     menerima RINGKASAN + LOCATOR file.

Aturan penting (batas modul):
    * TIDAK mengubah isi file cache. File cache = sumber kebenaran.
    * TIDAK mengubah compaction di `core/history.py` (modul lain).
    * TIDAK menyentuh keputusan selesai/berhenti Agent (DONE/FAILED/max_steps).
    * Output kecil TIDAK diganggu: pytest / error kecil tetap mentah.
    * Output `run_command` yang memuat `FAILED` / `Error` / `Traceback`
      TIDAK dipangkas (tetap mentah di history) — tetapi salinan penuhnya tetap
      disimpan ke file cache. Ini menjaga bukti kegagalan/validasi tidak
      hilang dari konteks Agent.

Lokasi cache: ``<root>/.aether/cache/tool_output/<task_id>_<tool>_<timestamp>.md``
dengan ``<root>`` = root project target (bila tidak diketahui, jatuh ke
``Path.cwd()`` agar gate TIDAK fail-open — lihat `_fallback_root`).

PENGECUALIAN (dikunci test, bukan kebetulan)
--------------------------------------------
Output tool retrieval terstruktur (`read_file`, `search_code`, `list_files`)
TIDAK dipangkas. Payload JSON ketiga tool itu di-parse runtime retrieval-dedup
(`_read_result_span` / `_search_result_key` / `_listing_result_key`) untuk
mengetahui isi mana yang MASIH ada di konteks; memangkasnya membuat runtime
tidak dapat melepas dedup saat isi terbuang sehingga Agent hanya menerima stub
dan tidak pernah memperoleh datanya. Lihat `RETRIEVAL_STRUCTURED_TOOLS`.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, Sequence, Tuple

#: Ambang default panjang output yang masih boleh masuk history mentah.
DEFAULT_MAX_CHARS = 4000
#: Directory cache default (relatif terhadap root project target).
DEFAULT_CACHE_DIR = ".aether/cache/tool_output"
#: Jumlah baris pertama yang diringkas ke history.
SUMMARY_LINES = 20

#: Penanda kegagalan yang membuat output `run_command` TIDAK boleh dipangkas.
RAW_PASSTHROUGH_MARKERS: Tuple[str, ...] = ("FAILED", "Error", "Traceback")
#: Tool yang outputnya bisa memuat bukti kegagalan/validasi.
RAW_PASSTHROUGH_TOOL = "run_command"

#: Tool hasil RETRIEVAL TERSTRUKTUR yang outputnya adalah PAYLOAD JSON yang
#: di-parse runtime retrieval-dedup (`AgentOrchestrator._read_result_span` /
#: `_search_result_key` / `_listing_result_key`, dipakai
#: `_sync_retrieval_cache`) untuk menjaga koherensi "isi masih ada di konteks".
#: Memangkas output tool ini membuat runtime TIDAK dapat mengenali hasil
#: retrieval (json.loads gagal) sehingga dedup menganggap isi "sudah tersedia"
#: terus-menerus -> Agent hanya menerima stub dan tidak pernah memperoleh
#: datanya (regresi yang dikunci `tests/test_context_continuity.py` dan
#: `tests/test_repeated_read_eviction.py`). Karena itu output tool ini TIDAK
#: dipangkas di gate; tekanan tokennya sudah ditangani compaction deterministik
#: existing + dedup retrieval. Tool lain (mis. `run_command`, diff `edit_file`)
#: TETAP dipangkas.
RETRIEVAL_STRUCTURED_TOOLS: Tuple[str, ...] = ("read_file", "search_code", "list_files")

#: Atribut root yang mungkin dipakai objek brain/intelligence (best-effort).
_ROOT_ATTRS: Tuple[str, ...] = ("root", "project_root", "root_dir", "project_dir")

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def _config() -> Tuple[bool, int, str]:
    """Ambil (enabled, max_chars, cache_dir) dari `data/settings.json`.

    Selalu mengembalikan nilai valid: bila config tidak tersedia/korup, jatuh
    ke default aman (enabled=True, max_chars=4000, cache_dir default).
    """
    try:
        from agent_ai.config.settings import tool_output_gate_config

        cfg = tool_output_gate_config()
        return bool(cfg.enabled), int(cfg.max_chars), str(cfg.cache_dir)
    except Exception:  # noqa: BLE001 - config tidak boleh menggagalkan loop
        return True, DEFAULT_MAX_CHARS, DEFAULT_CACHE_DIR


def _fallback_root() -> Path:
    """Root fallback saat root project target TIDAK diketahui: `Path.cwd()`.

    Gate TIDAK boleh fail-open (output besar masuk history mentah). Dengan
    fallback ini `cache_path` menjadi ``<cwd>/.aether/cache/tool_output/<file>``
    sehingga pemangkasan + locator tetap bekerja walau pemanggil tidak mengisi
    `project_root`.
    """
    return Path.cwd()


def _resolve_root(root: Any = None, brain: Any = None) -> Optional[Path]:
    """Tentukan root project target (best-effort, tidak pernah melempar).

    Urutan: argumen `root` -> atribut root pada `brain`/`brain.intelligence`.

    ``None`` = root project target tidak diketahui; pemakai (`cache_path`)
    jatuh ke `_fallback_root()` (cwd), BUKAN fail-open. `root` kosong /
    whitespace diperlakukan sama dengan tidak diketahui.
    """
    if root is not None:
        try:
            candidate = str(root).strip()
        except Exception:  # noqa: BLE001 - objek root aneh -> anggap tidak ada
            candidate = ""
        if candidate:
            try:
                return Path(candidate)
            except (TypeError, ValueError):
                pass

    candidates = []
    if brain is not None:
        candidates.append(brain)
        intelligence = getattr(brain, "intelligence", None)
        if intelligence is not None:
            candidates.append(intelligence)
    for obj in candidates:
        for attr in _ROOT_ATTRS:
            value = getattr(obj, attr, None)
            if not value:
                continue
            try:
                return Path(value)
            except (TypeError, ValueError):
                continue
    return None


def _safe_name(value: Any, default: str = "tool") -> str:
    """Bersihkan nilai agar aman dipakai sebagai bagian nama file."""
    text = str(value or "").strip()
    text = _SAFE_NAME.sub("_", text).strip("._")
    return text[:120] or default


def cache_path(
    task_id: Any,
    tool_name: str,
    *,
    root: Any = None,
    brain: Any = None,
    cache_dir: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> Optional[Path]:
    """Path file cache untuk satu tool output.

    Format: ``<root>/<cache_dir>/<task_id>_<tool_name>_<timestamp>.md``.

    Bila root project target tidak dapat ditentukan (``root=None`` / kosong dan
    brain tidak menyimpan root), root JATUH ke `_fallback_root()` (= cwd) agar
    gate TIDAK fail-open; lokasinya menjadi
    ``<cwd>/.aether/cache/tool_output/<file>``. Directory cache dibuat bila
    belum ada. ``None`` hanya dikembalikan bila directory tidak dapat dibuat.
    """
    if not cache_dir:
        cache_dir = _config()[2]
    base = _resolve_root(root, brain)
    if base is None:
        try:
            base = _fallback_root()
        except Exception:  # noqa: BLE001 - cwd tidak dapat ditentukan
            return None
    stamp = timestamp or datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    name = f"{_safe_name(task_id, 'task')}_{_safe_name(tool_name)}_{stamp}.md"
    directory = base / str(cache_dir)
    try:
        # Pastikan directory cache ADA (termasuk directory fallback cwd).
        directory.mkdir(parents=True, exist_ok=True)
    except Exception:  # noqa: BLE001 - disk penuh/izin -> pemanggil fail-open
        return None
    return directory / name


def _write_cache(path: Path, output_text: str) -> bool:
    """Tulis output mentah ke file cache (isi PERSIS sama). True bila sukses.

    Kegagalan menulis cache ditelan: pemanggil akan memakai output mentah.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(output_text, encoding="utf-8")
        return True
    except Exception:  # noqa: BLE001 - disk penuh/izin -> jangan crash loop
        return False


def _summary_head(output_text: str, max_chars: int) -> str:
    """20 baris pertama output; dibatasi `max_chars` agar tetap hemat token."""
    head = "\n".join(output_text.splitlines()[:SUMMARY_LINES])
    if max_chars > 0 and len(head) > max_chars:
        head = head[:max_chars] + "\n[... ringkasan dipotong ...]"
    return head


def _is_raw_passthrough(tool_name: str, output_text: str) -> bool:
    """True bila output WAJIB tetap mentah di history (bukti kegagalan)."""
    if str(tool_name or "") != RAW_PASSTHROUGH_TOOL:
        return False
    return any(marker in output_text for marker in RAW_PASSTHROUGH_MARKERS)


def gate_tool_output(
    tool_name: str,
    output_text: Any,
    *,
    task_id: Any = None,
    root: Any = None,
    brain: Any = None,
    max_chars: Optional[int] = None,
    cache_dir: Optional[str] = None,
    enabled: Optional[bool] = None,
    raw_tools: Optional[Sequence[str]] = None,
) -> Tuple[str, Optional[str]]:
    """Saring tool output SEBELUM masuk history.

    Args:
        tool_name: nama tool yang menghasilkan output.
        output_text: output tool (string; nilai non-string dikonversi aman).
        task_id: id task (dipakai pada nama file cache).
        root: root project target (default: ditentukan best-effort).
        brain: objek brain opsional (fallback sumber root).
        max_chars: override ambang (default dari `data/settings.json`).
        cache_dir: override directory cache (relatif terhadap root).
        enabled: override ON/OFF gate.
        raw_tools: override daftar tool yang TIDAK dipangkas
            (default `RETRIEVAL_STRUCTURED_TOOLS`).

    Returns:
        ``(history_text, locator_path_or_None)``

        * output <= ambang  -> ``(output apa adanya, None)``
        * output >  ambang  -> ``(ringkasan + locator, "<path file cache>")``
        * `run_command` yang memuat ``FAILED`` / ``Error`` / ``Traceback`` ->
          ``(output apa adanya, "<path file cache>")`` (file cache tetap ditulis)
        * tool retrieval terstruktur (`RETRIEVAL_STRUCTURED_TOOLS`) ->
          ``(output apa adanya, None)`` (payload JSON-nya adalah kontrak
          retrieval-dedup runtime; lihat komentar konstanta)

    Fungsi ini TIDAK pernah melempar: kegagalan menulis cache membuat output
    dikembalikan mentah (perilaku lama).
    """
    text = "" if output_text is None else str(output_text)

    cfg_enabled, cfg_max_chars, cfg_cache_dir = _config()
    if enabled is None:
        enabled = cfg_enabled
    if not max_chars or max_chars <= 0:
        max_chars = cfg_max_chars
    if not cache_dir:
        cache_dir = cfg_cache_dir

    if not enabled:
        return text, None
    if len(text) <= max_chars:
        return text, None

    exempt = RETRIEVAL_STRUCTURED_TOOLS if raw_tools is None else tuple(raw_tools)
    if str(tool_name or "") in exempt:
        return text, None

    path = cache_path(
        task_id, tool_name, root=root, brain=brain, cache_dir=cache_dir
    )
    if path is None:
        # Directory cache TIDAK dapat dibuat (disk/izin) -> jangan bohongi Agent
        # dengan locator palsu. Root yang tidak diketahui TIDAK sampai ke sini:
        # `cache_path` sudah jatuh ke `_fallback_root()` (cwd).
        return text, None
    if not _write_cache(path, text):
        # Cache gagal ditulis -> jangan bohongi Agent dengan locator palsu.
        return text, None

    if _is_raw_passthrough(tool_name, text):
        # Bukti kegagalan/validasi tetap mentah di history; salinan penuh sudah
        # tersimpan di file cache.
        return text, str(path)

    head = _summary_head(text, max_chars)
    history_text = (
        f"[TOOL OUTPUT DIPANGKAS] tool={tool_name} panjang_asli={len(text)} char, "
        f"disimpan di {path}. Ringkasan {SUMMARY_LINES} baris pertama:\n"
        f"{head}\n"
        f"[Untuk detail, baca file di {path} dengan read_file]"
    )
    return history_text, str(path)
