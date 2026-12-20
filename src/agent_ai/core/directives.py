"""Kotak masuk arahan user untuk task yang SEDANG berjalan.

Fitur: user dapat menyisipkan arahan tambahan ke task yang sedang berjalan
tanpa memotong tool yang sedang dieksekusi. Arahan disimpan di antrean per
task (in-memory, satu objek per task) lalu DIAMBIL oleh AgentOrchestrator pada
SAFE BOUNDARY: tepat SEBELUM memanggil LLM pada round berikutnya. Dengan begitu
tool call yang sudah dimulai selalu selesai lebih dulu.

Modul ini TIDAK membuat event bus/queue subsystem kedua: ia hanya:

    * menampung arahan (append) dari gateway (HTTP) — thread request,
    * mengambil arahan yang menunggu (drain) dari orchestrator — thread
      eksekusi, tepat sebelum pemanggilan LLM berikutnya,
    * menandai arahan yang sudah masuk ke percakapan (mark_applied).

Semua operasi dilindungi lock: penulis (thread HTTP) dan pembaca (thread
eksekusi) berjalan bersamaan.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

#: Awalan yang diberikan pada pesan user hasil sisipan arahan. Kontrak ini
#: dipakai backend (pesan yang dilihat LLM) DAN tampilan log aktivitas.
DIRECTIVE_PREFIX = "[Arahan tambahan dari user]"


@dataclass
class PendingDirective:
    """Satu arahan user yang menunggu round LLM berikutnya.

    Attributes:
        text: teks arahan APA ADANYA dari user (tanpa awalan).
        created_at: epoch detik saat arahan diterima gateway.
        directive_id: identifier unik arahan (untuk penanda UI/log).
        images: image content parts opsional (attachment multimodal), SUDAH
            dipreprocess di gateway (bentuk internal AETHER).
    """

    text: str
    created_at: float = field(default_factory=time.time)
    directive_id: str = ""
    images: Optional[List[Dict[str, Any]]] = None

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "directive_id": self.directive_id,
            "text": self.text,
            "created_at": self.created_at,
        }
        if self.images:
            # Hanya jumlah gambar — base64 TIDAK pernah dikirim balik ke API.
            out["images"] = len(self.images)
        return out


class DirectiveInbox:
    """Antrean arahan per task (in-memory).

    Aman dipakai lintas thread (lock internal). Setiap task memiliki antrean
    FIFO-nya sendiri; arahan tidak pernah tercampur antar task.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: Dict[str, List[PendingDirective]] = {}

    # ------------------------------------------------------------------ #
    # Producer (thread HTTP / gateway)
    # ------------------------------------------------------------------ #
    def append(
        self,
        task_id: str,
        text: str,
        *,
        images: Optional[List[Dict[str, Any]]] = None,
        directive_id: str = "",
    ) -> PendingDirective:
        """Tambahkan satu arahan untuk `task_id`.

        Args:
            task_id: id task tujuan (wajib).
            text: teks arahan (diasumsikan sudah divalidasi non-kosong).
            images: image content parts opsional.
            directive_id: id unik arahan (dibuat pemanggil bila kosong).

        Returns:
            PendingDirective yang ditambahkan.
        """
        directive = PendingDirective(
            text=str(text),
            created_at=time.time(),
            directive_id=str(directive_id or ""),
            images=list(images) if images else None,
        )
        with self._lock:
            self._pending.setdefault(str(task_id), []).append(directive)
        return directive

    def pending(self, task_id: str) -> List[PendingDirective]:
        """Salinan arahan yang masih menunggu (read-only, untuk API/UI)."""
        with self._lock:
            items = self._pending.get(str(task_id)) or []
            return list(items)

    def pending_count(self, task_id: str) -> int:
        with self._lock:
            return len(self._pending.get(str(task_id)) or [])

    # ------------------------------------------------------------------ #
    # Consumer (thread eksekusi / orchestrator)
    # ------------------------------------------------------------------ #
    def drain(self, task_id: str) -> List[PendingDirective]:
        """Ambil SEMUA arahan yang menunggu untuk `task_id` (FIFO).

        Dipanggil AgentOrchestrator tepat sebelum memanggil LLM pada round
        berikutnya (safe boundary). Arahan yang sudah diambil tidak akan
        dikembalikan lagi.
        """
        if not task_id:
            return []
        with self._lock:
            items = self._pending.pop(str(task_id), None)
        return list(items or [])

    def clear(self, task_id: str) -> None:
        """Buang arahan yang menunggu untuk satu task (mis. task dibatalkan)."""
        with self._lock:
            self._pending.pop(str(task_id), None)


# --------------------------------------------------------------------------- #
# Helper pesan arahan (dipakai orchestrator + log aktivitas)
# --------------------------------------------------------------------------- #
def directive_message_text(text: str) -> str:
    """Bangun isi pesan user untuk sebuah arahan.

    Awalan `[Arahan tambahan dari user]` selalu ditambahkan agar LLM (dan
    pembaca log) dapat membedakan arahan sisipan dari permintaan awal task.
    """
    body = str(text or "").strip()
    if not body:
        return ""
    if body.startswith(DIRECTIVE_PREFIX):
        return body
    return f"{DIRECTIVE_PREFIX} {body}"


def directive_log_preview(text: str, limit: int = 200) -> str:
    """Ringkasan satu baris arahan untuk log aktivitas (bounded)."""
    flat = " ".join(str(text or "").split())
    if len(flat) <= limit:
        return flat
    return flat[: limit - 1].rstrip() + "…"


#: Inbox default proses (dipakai gateway + runtime). Satu inbox per proses:
#: kunci antreannya `task_id`, sehingga tidak ada antrean kedua/ketiga.
_default_inbox: Optional[DirectiveInbox] = None
_default_lock = threading.Lock()


def get_directive_inbox() -> DirectiveInbox:
    """Inbox arahan default (lazy singleton, aman thread)."""
    global _default_inbox
    if _default_inbox is None:
        with _default_lock:
            if _default_inbox is None:
                _default_inbox = DirectiveInbox()
    return _default_inbox


def reset_directive_inbox() -> None:
    """Buang seluruh antrean (dipakai test untuk isolasi)."""
    global _default_inbox
    with _default_lock:
        if _default_inbox is not None:
            _default_inbox = DirectiveInbox()
