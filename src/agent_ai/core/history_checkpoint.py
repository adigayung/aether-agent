"""Checkpoint history ke disk (Tahap 1 penghematan token AETHER).

Masalah
-------
`ConversationHistory` pada continuous loop hanya hidup di RAM
(`AgentOrchestrator.run_continuous_loop` -> `history = ConversationHistory()`).
Begitu task berhenti di tengah (cancel/stop), seluruh riwayat percakapan
hilang: task yang dilanjutkan harus mengulang semua inspeksi dari nol, artinya
semua tool output besar dibaca dan dikirim ulang ke LLM (boros token).

Modul ini menyimpan SNAPSHOT history ke disk secara berkala (setelah tiap tool
call selesai) dan menyediakan pembacaannya kembali, sehingga runtime dapat
melanjutkan percakapan yang sama bila pemanggil meminta `resume=True`.

Batas modul
-----------
    * TIDAK menyentuh compaction di `core/history.py`.
    * TIDAK menyentuh keputusan selesai/berhenti Agent (DONE/FAILED/max_steps).
    * TIDAK tersambung ke Gateway/UI di tahap ini (murni fungsi + parameter).

Lokasi file: ``<root>/.aether/log/<task_id>_history.jsonl`` (SATU file per
task, DI-TIMPA tiap save — bukan append — agar tidak membengkak). Format isi:
satu objek JSON per baris (JSON Lines), tiap baris = satu pesan
``{"role": ..., "content": ..., "tool_calls": ...}``.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

#: Directory checkpoint (relatif terhadap root project target).
DEFAULT_CHECKPOINT_DIR = ".aether/log"
#: Suffix file checkpoint.
CHECKPOINT_SUFFIX = "_history.jsonl"

#: Atribut root yang mungkin dipakai objek brain/intelligence (best-effort).
_ROOT_ATTRS: Tuple[str, ...] = ("root", "project_root", "root_dir", "project_dir")

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_name(value: Any, default: str = "task") -> str:
    """Bersihkan task_id agar aman dipakai sebagai bagian nama file."""
    text = _SAFE_NAME.sub("_", str(value or "").strip()).strip("._")
    return text[:120] or default


def _fallback_root() -> Path:
    """Root fallback saat root project target TIDAK diketahui: `Path.cwd()`.

    Checkpoint TIDAK boleh hilang diam-diam (fail-open). Dengan fallback ini
    file checkpoint jatuh ke ``<cwd>/.aether/log/<task_id>_history.jsonl``.
    """
    return Path.cwd()


def _resolve_root(root: Any = None, brain: Any = None) -> Optional[Path]:
    """Tentukan root project target (best-effort, tidak pernah melempar).

    ``None`` = root tidak diketahui; pemakai (`checkpoint_path`) jatuh ke
    `_fallback_root()` (cwd) — BUKAN melewati checkpoint. `root` kosong /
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


def checkpoint_path(
    task_id: Any,
    *,
    root: Any = None,
    brain: Any = None,
    checkpoint_dir: Optional[str] = None,
) -> Optional[Path]:
    """Path file checkpoint: ``<root>/<dir>/<task_id>_history.jsonl``.

    Bila root project target tidak dapat ditentukan (``root=None`` / kosong dan
    brain tidak menyimpan root), root JATUH ke `_fallback_root()` (= cwd) agar
    checkpoint tidak hilang diam-diam; lokasinya menjadi
    ``<cwd>/.aether/log/<task_id>_history.jsonl`` (directory dibuat saat
    penulisan oleh `_atomic_write`).
    """
    base = _resolve_root(root, brain)
    if base is None:
        try:
            base = _fallback_root()
        except Exception:  # noqa: BLE001 - cwd tidak dapat ditentukan
            return None
    directory = checkpoint_dir or DEFAULT_CHECKPOINT_DIR
    return base / str(directory) / f"{_safe_name(task_id)}{CHECKPOINT_SUFFIX}"


def _message_to_dict(message: Any) -> Dict[str, Any]:
    """Serialisasi satu pesan menjadi dict ``{role, content, tool_calls, ...}``.

    Memakai ``message.to_dict()`` bila tersedia; bila tidak (objek duck-typed),
    disusun manual agar tetap dapat dibaca kembali.
    """
    to_dict = getattr(message, "to_dict", None)
    if callable(to_dict):
        try:
            data = to_dict()
            if isinstance(data, dict) and "role" in data:
                return data
        except Exception:  # noqa: BLE001 - fallback ke serialisasi manual
            pass

    data: Dict[str, Any] = {
        "role": str(getattr(message, "role", "") or ""),
        "content": getattr(message, "content", None),
    }
    tool_calls = getattr(message, "tool_calls", None)
    if tool_calls:
        serialized: List[Any] = []
        for tc in tool_calls:
            tc_to_dict = getattr(tc, "to_dict", None)
            if callable(tc_to_dict):
                try:
                    serialized.append(tc_to_dict())
                    continue
                except Exception:  # noqa: BLE001
                    pass
            serialized.append(tc)
        data["tool_calls"] = serialized
    name = getattr(message, "name", None)
    if name is not None:
        data["name"] = name
    tool_call_id = getattr(message, "tool_call_id", None)
    if tool_call_id is not None:
        data["tool_call_id"] = tool_call_id
    parts = getattr(message, "parts", None)
    if parts:
        data["parts"] = [dict(p) for p in parts]
    return data


def _serialize_history(history: Any) -> List[Dict[str, Any]]:
    """Ubah history menjadi daftar dict pesan.

    Urutan: ``history.to_dict()`` -> daftar ``ChatMessage`` -> iterable apa pun
    yang bisa diserialisasi manual.
    """
    to_dict = getattr(history, "to_dict", None)
    if callable(to_dict):
        try:
            data = to_dict()
        except Exception:  # noqa: BLE001 - lanjut ke jalur manual
            data = None
        if isinstance(data, list):
            result: List[Dict[str, Any]] = []
            ok = True
            for item in data:
                if isinstance(item, dict):
                    result.append(item)
                else:
                    ok = False
                    break
            if ok:
                return result

    messages = getattr(history, "messages", None)
    if messages is None:
        messages = history
    return [_message_to_dict(message) for message in (messages or [])]


def _atomic_write(path: Path, text: str) -> None:
    """Tulis file secara atomik (temp + os.replace) agar tidak ada file parsial."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".aether_tmp_", suffix=".swp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.remove(tmp_name)
        except OSError:
            pass
        raise


def save_checkpoint(
    task_id: Any,
    history: Any,
    *,
    root: Any = None,
    brain: Any = None,
    checkpoint_dir: Optional[str] = None,
) -> Optional[Path]:
    """Simpan snapshot history ke disk (OVERWRITE, bukan append).

    Args:
        task_id: id task (nama file checkpoint).
        history: `ConversationHistory` (atau objek duck-typed apa pun yang
            punya `to_dict()` / `messages`).
        root: root project target (default: ditentukan best-effort).
        brain: objek brain opsional (fallback sumber root).
        checkpoint_dir: override directory checkpoint (relatif terhadap root).

    Returns:
        Path file checkpoint, atau ``None`` bila penulisan gagal / root project
        target tidak diketahui. Fungsi ini TIDAK pernah melempar: checkpoint
        tidak boleh menggagalkan task.
    """
    try:
        path = checkpoint_path(
            task_id, root=root, brain=brain, checkpoint_dir=checkpoint_dir
        )
        if path is None:
            return None
        messages = _serialize_history(history)
        lines = []
        for item in messages:
            try:
                lines.append(json.dumps(item, ensure_ascii=False, default=str))
            except Exception:  # noqa: BLE001 - item tidak bisa diserialisasi
                lines.append(json.dumps({"role": "user", "content": str(item)}))
        text = "\n".join(lines)
        if text:
            text += "\n"
        _atomic_write(path, text)
        return path
    except Exception:  # noqa: BLE001 - checkpoint tidak boleh menggagalkan task
        return None


def load_checkpoint(
    task_id: Any,
    *,
    root: Any = None,
    brain: Any = None,
    checkpoint_dir: Optional[str] = None,
) -> Optional[Any]:
    """Muat checkpoint history untuk `task_id`.

    Returns:
        `ConversationHistory` berisi pesan yang tersimpan, atau ``None`` bila
        file tidak ada / kosong / korup / tidak dapat direkonstruksi. Fungsi ini
        TIDAK pernah melempar.
    """
    try:
        path = checkpoint_path(
            task_id, root=root, brain=brain, checkpoint_dir=checkpoint_dir
        )
        if path is None or not path.is_file():
            return None
        text = path.read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001 - file tidak terbaca -> anggap tidak ada
        return None

    payloads: List[Dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except Exception:  # noqa: BLE001 - baris korup -> checkpoint tidak valid
            return None
        if not isinstance(item, dict) or not item.get("role"):
            return None
        payloads.append(item)
    if not payloads:
        return None

    try:
        from agent_ai.core.history import ConversationHistory
        from agent_ai.core.types import ChatMessage
    except Exception:  # noqa: BLE001 - modul inti tidak tersedia
        return None

    try:
        messages = [ChatMessage(**payload) for payload in payloads]
        return ConversationHistory(messages)
    except Exception:  # noqa: BLE001 - pesan tidak valid -> checkpoint korup
        return None
