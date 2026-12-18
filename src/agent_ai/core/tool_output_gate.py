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

import json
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
#: Ambang default (baris) untuk stub read_file file besar (fail-safe bila config
#: tidak tersedia). Nilai efektif dibaca dari `data/settings.json`.
DEFAULT_READ_FILE_STUB_MIN_LINES = 800
#: Batas default match search_code yang masuk history.
DEFAULT_SEARCH_CODE_MAX_MATCHES = 25
#: Jumlah baris outline maksimum di dalam stub (agar stub tetap hemat token).
_OUTLINE_MAX_ROWS = 120

#: Tool yang output-nya payload JSON retrieval terstruktur (di-parse dedup).
RETRIEVAL_STRUCTURED_TOOLS: Tuple[str, ...] = ("read_file", "search_code", "list_files")
#: Tool MUTASI: output-nya SELALU lewat utuh (diff/hasil edit tidak boleh
#: dipangkas/di-stub karena dipakai model untuk verifikasi perubahan).
MUTATING_TOOLS: Tuple[str, ...] = (
    "edit_file",
    "write_file",
    "delete_file",
    "move_file",
)
#: Tool MULTIMODAL: output-nya SELALU lewat utuh (part gambar tidak boleh
#: dipangkas/di-stub agar Agent benar-benar melihat gambar).
MULTIMODAL_TOOLS: Tuple[str, ...] = ("view_image",)

#: Penanda kegagalan yang membuat output `run_command` TIDAK boleh dipangkas.
RAW_PASSTHROUGH_MARKERS: Tuple[str, ...] = ("FAILED", "Error", "Traceback")
#: Tool yang outputnya bisa memuat bukti kegagalan/validasi.
RAW_PASSTHROUGH_TOOL = "run_command"

#: Tool hasil RETRIEVAL TERSTRUKTUR (lihat `RETRIEVAL_STRUCTURED_TOOLS` di atas):
#: payload JSON-nya adalah kontrak retrieval-dedup runtime. SEBELUMNYA ketiga
#: tool ini sepenuhnya dikecualikan dari gate; sekarang penekanan tokennya
#: ditangani SELEKTIF tanpa merusak kontrak JSON:
#:   - `read_file` file BESAR yang dibaca UTUH -> `content` diganti STUB outline
#:     (JSON tetap sama + metadata path/span/hash/total_lines tetap ada);
#:     read rentang baris SELALU lewat utuh; baca ulang identik -> stub pendek.
#:   - `search_code` hasil kebanyakan -> match dibatasi + total_match_asli +
#:     `files` dilaporkan (tidak potong diam-diam).
#:   - `list_files` tetap lewat utuh.
#: Error, tool mutasi, multimodal, `run_command` yang memuat penanda kegagalan
#: TETAP lewat utuh (passthrough lama dipertahankan).

#: Atribut root yang mungkin dipakai objek brain/intelligence (best-effort).
_ROOT_ATTRS: Tuple[str, ...] = ("root", "project_root", "root_dir", "project_dir")

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def _config() -> Tuple[bool, int, str, bool, int, int]:
    """Ambil konfigurasi gate dari `data/settings.json`.

    Selalu mengembalikan nilai valid: bila config tidak tersedia/korup, jatuh
    ke default aman (enabled=True, max_chars=4000, cache_dir default, stub
    read_file aktif dengan ambang 800 baris, search_code 25 match).
    """
    try:
        from agent_ai.config.settings import tool_output_gate_config

        cfg = tool_output_gate_config()
        return (
            bool(cfg.enabled),
            int(cfg.max_chars),
            str(cfg.cache_dir),
            bool(getattr(cfg, "read_file_stub_enabled", True)),
            int(
                getattr(
                    cfg,
                    "read_file_stub_min_lines",
                    DEFAULT_READ_FILE_STUB_MIN_LINES,
                )
            ),
            int(
                getattr(
                    cfg,
                    "search_code_max_matches",
                    DEFAULT_SEARCH_CODE_MAX_MATCHES,
                )
            ),
        )
    except Exception:  # noqa: BLE001 - config tidak boleh menggagalkan loop
        return (
            True,
            DEFAULT_MAX_CHARS,
            DEFAULT_CACHE_DIR,
            True,
            DEFAULT_READ_FILE_STUB_MIN_LINES,
            DEFAULT_SEARCH_CODE_MAX_MATCHES,
        )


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


# --------------------------------------------------------------------------- #
# Retrieval structuring (read_file / search_code) — pengganti pengecualian buta
# --------------------------------------------------------------------------- #
def _sha1(text: str) -> str:
    """Hash pendek (sha1 hex) untuk metadata konten; tidak pernah melempar."""
    import hashlib

    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()


def _ast_python_outline(source: str) -> str:
    """Outline class/function + nomor baris via `ast` (khusus file .py)."""
    import ast

    try:
        tree = ast.parse(source)
    except Exception:  # noqa: BLE001 - source tidak valid -> outline kosong
        return ""

    rows: list[str] = []

    def _walk(nodes, indent: str) -> None:
        for node in nodes:
            if isinstance(node, ast.ClassDef):
                rows.append(f"{indent}class {node.name}  line {node.lineno}")
                _walk(node.body, indent + "  ")
            elif isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                rows.append(f"{indent}{node.name}  line {node.lineno}")
                _walk(node.body, indent + "  ")

    try:
        _walk(tree.body, "")
    except Exception:  # noqa: BLE001
        return ""
    return "\n".join(rows)


def _outline_text(path: str, source: str, total_lines: int) -> str:
    """Outline ringkas file (class/function + nomor baris), deterministik.

    Memakai helper symbol existing (`source_symbols`); untuk `.py` jatuh ke
    `ast` bila helper tidak menghasilkan apa pun. Output dibatasi agar stub
    tetap hemat token. Mengembalikan "" bila outline tidak dapat dibuat.
    """
    outline = ""
    try:
        from agent_ai.tools.source_symbols import build_outline, extract_symbols

        spans = extract_symbols(path, source)
        outline = build_outline(spans) if spans else ""
    except Exception:  # noqa: BLE001 - fail-open: coba ast lalu kosong
        outline = ""
    if not outline and str(path or "").lower().endswith(".py"):
        try:
            outline = _ast_python_outline(source)
        except Exception:  # noqa: BLE001
            outline = ""
    if not outline:
        return ""
    rows = outline.splitlines()
    if len(rows) > _OUTLINE_MAX_ROWS:
        extra = len(rows) - _OUTLINE_MAX_ROWS
        rows = rows[:_OUTLINE_MAX_ROWS] + [
            f"... (+{extra} symbol lain; pakai read_file(patch rentang baris) "
            "atau read_file(mode='structure') untuk daftar penuh)"
        ]
    return "\n".join(rows)


def _stub_hint(path: str, total_lines: int) -> str:
    """Petunjuk jelas cara mengambil bagian tertentu (teks persis)."""
    return (
        f"Cara ambil isi: read_file(path='{path}', start_line=<awal>, "
        f"end_line=<akhir>) -> mengembalikan teks PERSIS baris tersebut "
        f"(1-{total_lines}); pembacaan rentang baris SELALU dikirim utuh. "
        "read_file(path, symbol='Nama') juga dapat dipakai untuk satu "
        "fungsi/class."
    )


def _stub_content(path: str, total_lines: int, outline: str) -> str:
    """Teks pengganti `content` untuk full-read file besar."""
    if outline:
        outline_block = f"OUTLINE (class/function + nomor baris):\n{outline}"
    else:
        outline_block = (
            "OUTLINE: tidak tersedia (format tidak dikenali / tidak ada "
            "deklarasi). Gunakan read_file(path='%s', mode='structure') atau "
            "baca rentang baris." % path
        )
    return (
        f"[READ_FILE STUB] '{path}' ({total_lines} baris) dibaca utuh: isi "
        "penuh TIDAK dimasukkan ke history agar hemat token. File TIDAK "
        "berubah dan masih dapat dibaca per bagian.\n"
        f"{outline_block}\n"
        f"{_stub_hint(path, total_lines)}"
    )


def _shape_read_file(
    data: dict,
    *,
    stub_enabled: bool,
    min_lines: int,
    root: Any,
) -> Optional[dict]:
    """Stub payload read_file bila perlu (JSON tetap bentuk yang sama).

    Kasus yang ditangani:
        * full-read file besar (`content` ada, tanpa start/end/symbol, total
          baris >= `min_lines`) -> `content` diganti stub outline; metadata
          path/total_lines tetap; ditambah `content_hash`.
        * stub `already_available` untuk file besar -> dilengkapi `outline`
          (hash + petunjuk) agar bacaan kedua TIDAK kehilangan peta.
        * baca rentang baris / symbol -> TIDAK disentuh (selalu utuh persis).
    Mengembalikan None bila payload tidak perlu diubah.
    """
    if not stub_enabled:
        return None
    path = data.get("path")
    if not path:
        return None
    total = data.get("total_lines")
    if not isinstance(total, int) or total <= 0:
        return None

    # --- stub already_available / already_read ---------------------------- #
    if not data.get("content") and (
        data.get("already_available") or data.get("already_read")
    ):
        if total < min_lines:
            return None
        hint = _stub_hint(str(path), total)
        # Bacaan kedua untuk file besar: tetap berikan outline (jangan pikun).
        source, resolved = _read_source_from_root(str(path), root)
        if source is None:
            # Fail-open: file tak terbaca -> cukup tambahkan petunjuk tanpa
            # mengaku punya data.
            changed = dict(data)
            changed["content_stub"] = True
            changed["hint"] = hint
            return changed
        outline = _outline_text(str(path), source, total)
        changed = dict(data)
        changed["content_stub"] = True
        changed["content_hash"] = _sha1(source)
        if outline:
            changed["outline"] = outline
        changed["hint"] = hint
        return changed

    # --- full-read file besar --------------------------------------------- #
    content = data.get("content")
    if not isinstance(content, str):
        return None
    if "start_line" in data or "end_line" in data or data.get("symbol"):
        # Rentang baris / symbol -> SELALU utuh persis, jangan di-stub.
        return None
    if total < min_lines:
        return None

    outline = _outline_text(str(path), content, total)
    changed = dict(data)
    changed["content"] = _stub_content(str(path), total, outline)
    if "content_numbered" in changed:
        changed["content_numbered"] = (
            "[read_file stub] content_numbered tidak dikirim untuk file besar; "
            + _stub_hint(str(path), total)
        )
    changed["content_stub"] = True
    changed["content_hash"] = _sha1(content)
    changed["stub_note"] = (
        "Isi penuh file besar diganti outline. Baca rentang baris "
        "(start_line/end_line) untuk teks PERSIS."
    )
    if outline:
        changed["outline"] = outline
    return changed


def _read_source_from_root(path: str, root: Any) -> Tuple[Optional[str], Optional[Path]]:
    """Baca source file (best-effort) dari root project; fail-open -> (None, None)."""
    try:
        base = _resolve_root(root, None)
        if base is None:
            base = _fallback_root()
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = Path(base) / candidate
        resolved = candidate.resolve()
        base_resolved = Path(base).resolve()
        if resolved != base_resolved and base_resolved not in resolved.parents:
            return None, None
        if not resolved.is_file():
            return None, None
        return resolved.read_text(encoding="utf-8", errors="replace"), resolved
    except Exception:  # noqa: BLE001 - fail-open
        return None, None


def _shape_search_code(data: dict, *, max_matches: int) -> Optional[dict]:
    """Batasi match search_code yang masuk history, TANPA potong diam-diam.

    JSON tetap bentuk yang sama (`matches` tetap ada -> dedup `_search_result_key`
    tetap mengenali hasil ini). Ditambahkan: `matches_total` (total asli),
    `matches_shown`, `files` (semua file yang match), dan petunjuk.
    """
    matches = data.get("matches")
    if not isinstance(matches, list) or not matches:
        return None
    if max_matches <= 0 or len(matches) <= max_matches:
        return None
    files: list[str] = []
    for match in matches:
        if isinstance(match, dict):
            file = match.get("file")
            if file and file not in files:
                files.append(str(file))
    changed = dict(data)
    changed["matches"] = matches[:max_matches]
    changed["matches_total"] = len(matches)
    changed["matches_shown"] = max_matches
    changed["matches_omitted"] = len(matches) - max_matches
    changed["files"] = files
    changed["truncated_by_gate"] = True
    changed["gate_note"] = (
        f"search_code: {len(matches)} match ditemukan, hanya {max_matches} "
        f"match pertama ditampilkan; {len(matches) - max_matches} match lain "
        f"tidak ditampilkan. File yang match ({len(files)}): {', '.join(files[:20])}"
        + (" ..." if len(files) > 20 else "")
        + ". Perkecil scope path, perketat query, atau naikkan max_results."
    )
    return changed


def _retrieval_shape(
    tool_name: str,
    text: str,
    *,
    stub_enabled: bool,
    min_lines: int,
    max_matches: int,
    root: Any,
) -> Optional[str]:
    """Terapkan shaping retrieval pada payload JSON. None = tidak diubah.

    * Hanya untuk `read_file` / `search_code` yang payload-nya objek JSON.
    * Payload error (kunci `error` / `status` error) dan non-JSON -> None
      (lewat utuh; error selalu utuh).
    * Semua kegagalan -> None (fail-open: output asli lewat).
    """
    name = str(tool_name or "")
    if name not in ("read_file", "search_code"):
        return None
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    # Error selalu lewat utuh.
    if data.get("error") or data.get("is_error") or data.get("success") is False:
        return None
    try:
        changed: Optional[dict] = None
        if name == "read_file":
            changed = _shape_read_file(
                data, stub_enabled=stub_enabled, min_lines=min_lines, root=root
            )
        else:
            changed = _shape_search_code(data, max_matches=max_matches)
        if changed is None:
            return None
        return json.dumps(changed, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001 - fail-open: gate tidak boleh gagal task
        return None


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
        * tool MUTASI (`MUTATING_TOOLS`) -> ``(output apa adanya, None)``
        * `read_file` / `search_code` (payload JSON retrieval) -> payload
          dibentuk ULANG secara selektif (stub outline untuk full-read file
          besar, stub already_available dilengkapi outline, match search_code
          dibatasi + total asli + daftar file). Bentuk JSON & metadata dedup
          (path/start_line/end_line/total_lines/hash) dipertahankan.
          Rentang baris, error, `list_files`, dan payload non-JSON tetap utuh.
        * kegagalan apa pun di shaping -> output asli lewat (fail-open).

    Fungsi ini TIDAK pernah melempar: kegagalan menulis cache membuat output
    dikembalikan mentah (perilaku lama).
    """
    text = "" if output_text is None else str(output_text)

    (
        cfg_enabled,
        cfg_max_chars,
        cfg_cache_dir,
        cfg_stub_enabled,
        cfg_stub_min_lines,
        cfg_search_max_matches,
    ) = _config()
    if enabled is None:
        enabled = cfg_enabled
    if not max_chars or max_chars <= 0:
        max_chars = cfg_max_chars
    if not cache_dir:
        cache_dir = cfg_cache_dir

    if not enabled:
        return text, None

    # Tool MUTASI & output MULTIMODAL selalu lewat utuh (diff edit/write,
    # hasil `view_image` yang membawa part gambar, dsb).
    if str(tool_name or "") in MUTATING_TOOLS or str(tool_name or "") in MULTIMODAL_TOOLS:
        return text, None

    # Retrieval terstruktur: shaping selektif (bukan pengecualian buta lagi).
    exempt = RETRIEVAL_STRUCTURED_TOOLS if raw_tools is None else tuple(raw_tools)
    if str(tool_name or "") in exempt:
        if str(tool_name or "") not in RETRIEVAL_STRUCTURED_TOOLS:
            # Override pemanggil: tool lain yang dikecualikan tetap lewat utuh.
            return text, None
        try:
            reshaped = _retrieval_shape(
                tool_name,
                text,
                stub_enabled=bool(cfg_stub_enabled),
                min_lines=int(cfg_stub_min_lines),
                max_matches=int(cfg_search_max_matches),
                root=root,
            )
        except Exception:  # noqa: BLE001 - fail-open
            reshaped = None
        if reshaped is None:
            return text, None
        return reshaped, None
    # Bila pemanggil meng-override `raw_tools` sehingga tool retrieval tidak lagi
    # dikecualikan, ia diperlakukan seperti tool biasa (dipangkas + cache) di bawah.

    if len(text) <= max_chars:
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
