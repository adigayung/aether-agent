"""Identitas sandbox AETHER (cookie browser + tab ID) — TAHAP 1 (fondasi).

Model identitas:

    sandbox = COOKIE browser (browser_id) + TAB ID (tab_id)

Konsekuensi yang diinginkan:
    * tab berbeda di browser yang sama -> sandbox BERBEDA (tab_id berbeda),
    * refresh tab -> sandbox SAMA (cookie sama + sessionStorage tab_id sama),
    * tutup tab -> heartbeat berhenti -> sandbox dibersihkan setelah grace,
    * browser lain / incognito -> cookie berbeda -> sandbox BARU.

Modul ini SENGAJA kecil dan mengikuti pola ``ConsultantSessionStore``
(``agent_ai.consultant.store``): JSON file tunggal, write-through, atomic
write, lock, load-on-init, dan path INJECTABLE untuk test. TIDAK memakai
``django.contrib.sessions`` dan TIDAK menambah dependency baru (stdlib saja).

Batas tahap 1 (SENGAJA BELUM dikerjakan):
    * TIDAK memfilter list task / queue / activity / report / history / SSE
      berdasarkan sandbox. Semua endpoint tetap menampilkan global seperti
      sebelumnya. Sandbox saat ini hanya DICATAT (identitas + last activity)
      dan dipakai sebagai pemilik task (field tambahan pada TaskRecord).

Storage layout (repo-local, gitignored bersama ``.aether/``):

    .aether/sandbox/sandboxes.json
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

#: Nama cookie identitas BROWSER (server-side, HttpOnly).
SANDBOX_COOKIE_NAME = "aether_sandbox_sid"

#: Header untuk identitas TAB (dikirim frontend di setiap request API).
TAB_ID_HEADER_NAME = "X-Aether-Tab-Id"

#: Query param untuk SSE/EventSource (tidak bisa mengirim header custom).
TAB_ID_QUERY_PARAM = "tab_id"

#: Path endpoint heartbeat (frontend mengirim heartbeat berkala ke sini).
HEARTBEAT_PATH = "/api/sandbox/heartbeat"

#: Sliding expiration cookie + session: 2 jam sejak aktivitas terakhir.
DEFAULT_TTL_SECONDS = 2 * 60 * 60

#: Grace period: heartbeat berhenti lebih dari ini -> sandbox dianggap MATI.
DEFAULT_HEARTBEAT_GRACE_SECONDS = 2 * 60

#: Interval minimum antar penulisan file untuk update "biasa" (bukan heartbeat
#: / bukan pembuatan sandbox baru). Menjaga agar setiap request API tidak
#: menulis ulang JSON (write-through tetap, hanya di-throttle untuk update
#: yang tidak mengubah keanggotaan sandbox). Heartbeat + prune + create SELALU
#: langsung ditulis.
MIN_SAVE_INTERVAL_SECONDS = 2.0

#: Lokasi file store relatif terhadap root repo.
SANDBOX_STORE_RELPATH = (".aether", "sandbox", "sandboxes.json")

_TAB_ID_RE = re.compile(r"[^A-Za-z0-9._-]")
_BROWSER_ID_RE = re.compile(r"[^A-Za-z0-9]")


def default_sandbox_store_path() -> Path:
    """Path default store sandbox: ``<repo>/.aether/sandbox/sandboxes.json``."""
    # api/sandbox.py -> api/ -> django_app/ -> web/ -> repo root
    repo_root = Path(__file__).resolve().parents[3]
    return repo_root.joinpath(*SANDBOX_STORE_RELPATH)


def normalize_browser_id(value: Any) -> Optional[str]:
    """Normalisasi nilai cookie browser; None bila tidak valid/kosong."""
    if not isinstance(value, str):
        return None
    cleaned = _BROWSER_ID_RE.sub("", value.strip())
    if not cleaned:
        return None
    return cleaned[:64]


def normalize_tab_id(value: Any) -> Optional[str]:
    """Normalisasi tab ID dari header/query; None bila tidak valid/kosong."""
    if not isinstance(value, str):
        return None
    cleaned = _TAB_ID_RE.sub("", value.strip())
    if not cleaned:
        return None
    return cleaned[:128]


def make_sandbox_id(browser_id: str, tab_id: str) -> str:
    """Sandbox ID deterministik = gabungan cookie browser + tab ID.

    Deterministik supaya REFRESH tab (cookie sama + tab id sama dari
    sessionStorage) menghasilkan sandbox yang SAMA.
    """
    return f"{browser_id}.{tab_id}"


def sandbox_hash(sandbox_id: Any) -> Optional[str]:
    """Hash pendek sandbox_id untuk penanda UI (TAHAP 2).

    Frontend TIDAK boleh menerima sandbox_id mentah (berisi browser_id +
    tab_id asli). Bila UI butuh penanda, pakai versi hash ini.
    """
    if not isinstance(sandbox_id, str) or not sandbox_id:
        return None
    import hashlib

    return hashlib.sha256(sandbox_id.encode("utf-8")).hexdigest()[:16]


class SandboxStore:
    """JSON-backed store catatan sandbox (cookie + tab id + aktivitas).

    Thread-safe (lock), write-through (atomic write), load-on-init — pola sama
    dengan ``ConsultantSessionStore``.

    Args:
        path: lokasi file JSON (default: None -> wajib ``ephemeral=True``).
        ephemeral: True = in-memory saja (tanpa disk), dipakai test.
        ttl_seconds: sliding expiration cookie/session (default 2 jam).
        grace_seconds: batas tanpa heartbeat sebelum sandbox dibersihkan.
        clock: callable ``() -> float`` (default ``time.time``), injectable
            agar test dapat memajukan waktu tanpa sleep.
    """

    def __init__(
        self,
        path: Optional[Any] = None,
        *,
        ephemeral: bool = False,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        grace_seconds: int = DEFAULT_HEARTBEAT_GRACE_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._ephemeral = bool(ephemeral)
        if path is None and not self._ephemeral:
            raise ValueError(
                "SandboxStore butuh path eksplisit atau ephemeral=True."
            )
        self._path = Path(path) if path is not None else None
        self.ttl_seconds = int(ttl_seconds)
        self.grace_seconds = int(grace_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        #: sandbox_id -> record dict
        self._sandboxes: Dict[str, Dict[str, Any]] = {}
        #: sandbox_id -> active_project_id (DIPISAH dari record hidup, agar
        #: prune record karena heartbeat berhenti TIDAK menghapus pilihan
        #: project sandbox. Tab yang aktif kembali memakai sandbox_id sama.)
        self._active_projects: Dict[str, str] = {}
        #: timestamp penulisan terakhir (untuk throttle update non-heartbeat).
        self._last_save_at: float = 0.0
        if not self._ephemeral:
            self._load()

    # ------------------------------------------------------------------ #
    # Persistence (pola ConsultantSessionStore)
    # ------------------------------------------------------------------ #
    def _load(self) -> None:
        if self._path is None or not self._path.exists():
            return
        try:
            with self._path.open("r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            # File rusak / tidak terbaca -> mulai dari kosong (best effort).
            return
        if not isinstance(data, dict):
            return
        items = data.get("sandboxes")
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                sid = item.get("sandbox_id")
                if not isinstance(sid, str) or not sid:
                    continue
                self._sandboxes[sid] = item
                active_pid = item.get("active_project_id")
                if isinstance(active_pid, str) and active_pid:
                    self._active_projects.setdefault(sid, active_pid)
        active_map = data.get("active_projects")
        if isinstance(active_map, dict):
            for sid, pid in active_map.items():
                if isinstance(sid, str) and isinstance(pid, str) and pid:
                    self._active_projects[sid] = pid

    def _save_locked(self, now: Optional[float] = None) -> None:
        """Persist seluruh catatan ke JSON (atomic write). Wajib di dalam lock."""
        if self._ephemeral or self._path is None:
            return
        if now is not None:
            self._last_save_at = now
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self._path.with_suffix(".tmp")
        try:
            with tmp_path.open("w", encoding="utf-8") as f:
                json.dump(
                    {
                        "sandboxes": list(self._sandboxes.values()),
                        "active_projects": dict(self._active_projects),
                    },
                    f,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            tmp_path.replace(self._path)
        except OSError:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    # ------------------------------------------------------------------ #
    # Public API (thread-safe)
    # ------------------------------------------------------------------ #
    def touch(
        self,
        browser_id: Any,
        tab_id: Any,
        *,
        heartbeat: bool = False,
        now: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """Catat/perbarui sandbox untuk (browser_id, tab_id).

        Setiap sentuhan memperpanjang umur sandbox (sliding expiration) sebesar
        ``ttl_seconds`` dari ``now``. ``heartbeat=True`` juga memperbarui
        ``last_heartbeat_at`` + ``heartbeat_count``.

        Sebelum menyentuh, catatan mati dibersihkan (``_prune_locked``) supaya
        pembersihan terjadi tanpa job/timer terpisah.

        Returns:
            Record sandbox (dict) atau None bila browser_id/tab_id tidak valid.
        """
        bid = normalize_browser_id(browser_id)
        tid = normalize_tab_id(tab_id)
        if not bid or not tid:
            return None
        ts = float(now) if now is not None else float(self._clock())
        sandbox_id = make_sandbox_id(bid, tid)
        with self._lock:
            self._prune_locked(ts)
            record = self._sandboxes.get(sandbox_id)
            created = record is None
            if created:
                record = {
                    "sandbox_id": sandbox_id,
                    "browser_id": bid,
                    "tab_id": tid,
                    "created_at": ts,
                    "last_seen_at": ts,
                    "last_heartbeat_at": None,
                    "last_activity_at": ts,
                    "expires_at": ts + self.ttl_seconds,
                    "request_count": 0,
                    "heartbeat_count": 0,
                    "active_project_id": self._active_projects.get(sandbox_id),
                }
                self._sandboxes[sandbox_id] = record
            record["last_seen_at"] = ts
            record["last_activity_at"] = ts
            record["expires_at"] = ts + self.ttl_seconds
            record["request_count"] = int(record.get("request_count", 0)) + 1
            if heartbeat:
                record["last_heartbeat_at"] = ts
                record["heartbeat_count"] = int(record.get("heartbeat_count", 0)) + 1
            # Write-through: sandbox BARU + heartbeat selalu ditulis langsung.
            # Update biasa di-throttle (MIN_SAVE_INTERVAL_SECONDS) agar setiap
            # request API tidak menulis ulang file JSON.
            if created or heartbeat or (ts - self._last_save_at) >= MIN_SAVE_INTERVAL_SECONDS:
                self._save_locked(ts)
            return dict(record)

    def get(
        self, sandbox_id: Any, *, now: Optional[float] = None
    ) -> Optional[Dict[str, Any]]:
        """Ambil record sandbox yang MASIH hidup (None bila tidak ada/mati)."""
        if not isinstance(sandbox_id, str) or not sandbox_id:
            return None
        ts = float(now) if now is not None else float(self._clock())
        with self._lock:
            self._prune_locked(ts)
            record = self._sandboxes.get(sandbox_id)
            return dict(record) if record is not None else None

    def list_sandboxes(self, *, now: Optional[float] = None) -> List[Dict[str, Any]]:
        """Daftar sandbox yang masih hidup (terbaru aktif lebih dulu)."""
        ts = float(now) if now is not None else float(self._clock())
        with self._lock:
            self._prune_locked(ts)
            records = [dict(r) for r in self._sandboxes.values()]
        records.sort(key=lambda r: r.get("last_activity_at", 0), reverse=True)
        return records

    def prune(self, *, now: Optional[float] = None) -> int:
        """Bersihkan sandbox mati; returns jumlah record yang dihapus."""
        ts = float(now) if now is not None else float(self._clock())
        with self._lock:
            removed = self._prune_locked(ts)
            return removed

    # ------------------------------------------------------------------ #
    # Active project per sandbox (TAHAP 2)
    # ------------------------------------------------------------------ #
    def set_active_project_id(
        self, sandbox_id: Any, project_id: Optional[str]
    ) -> Optional[str]:
        """Simpan active project pilihan satu sandbox.

        Disimpan TERPISAH dari record hidup, sehingga pembersihan record
        karena heartbeat berhenti (``_prune_locked``) TIDAK menghapus pilihan
        project. ``project_id`` None/"" = clear (Close Project).

        Returns:
            project_id yang tersimpan (atau None bila di-clear).
        """
        if not isinstance(sandbox_id, str) or not sandbox_id:
            return None
        pid = project_id if isinstance(project_id, str) and project_id else None
        ts = float(self._clock())
        with self._lock:
            if pid:
                self._active_projects[sandbox_id] = pid
            else:
                self._active_projects.pop(sandbox_id, None)
            record = self._sandboxes.get(sandbox_id)
            if record is not None:
                record["active_project_id"] = pid
            self._save_locked(ts)
        return pid

    def get_active_project_id(self, sandbox_id: Any) -> Optional[str]:
        """Ambil active project milik sandbox (None bila belum dipilih)."""
        if not isinstance(sandbox_id, str) or not sandbox_id:
            return None
        with self._lock:
            record = self._sandboxes.get(sandbox_id)
            if record is not None and "active_project_id" in record:
                pid = record.get("active_project_id")
                if pid:
                    return str(pid)
            return self._active_projects.get(sandbox_id)

    def _prune_locked(self, now: float) -> int:
        """Hapus semua record mati. Wajib dipanggil di dalam lock.

        CATATAN TAHAP 2: pilihan active project per sandbox TIDAK ikut
        dihapus di sini. Record hidup hanya tracking heartbeat; tab yang
        kembali aktif memakai sandbox_id sama sehingga task & project-nya
        kembali terlihat.
        """

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def _is_dead(self, record: Dict[str, Any], now: float) -> bool:
        """Sandbox mati bila: TTL habis ATAU heartbeat diam > grace period."""
        expires_at = record.get("expires_at")
        if isinstance(expires_at, (int, float)) and now >= float(expires_at):
            return True
        last_activity = record.get("last_activity_at")
        if last_activity is None:
            last_activity = record.get("last_seen_at")
        if isinstance(last_activity, (int, float)) and (
            now - float(last_activity) > self.grace_seconds
        ):
            return True
        return False

    def _prune_locked(self, now: float) -> int:
        """Hapus semua record mati. Wajib dipanggil di dalam lock."""
        dead = [sid for sid, rec in self._sandboxes.items() if self._is_dead(rec, now)]
        if not dead:
            return 0
        for sid in dead:
            self._sandboxes.pop(sid, None)
        self._save_locked(now)
        return len(dead)


# --------------------------------------------------------------------------- #
# Instance default (dipakai middleware). Lazy agar mudah di-override test.
# --------------------------------------------------------------------------- #
_default_store: Optional[SandboxStore] = None


def get_sandbox_store() -> SandboxStore:
    """Ambil SandboxStore default (lazy singleton).

    TTL/grace dapat dioverride lewat Django settings
    (``AETHER_SANDBOX_TTL_SECONDS`` / ``AETHER_SANDBOX_HEARTBEAT_GRACE_SECONDS``).
    Import Django dilakukan lazy supaya modul store tetap Django-free.
    """
    global _default_store
    if _default_store is None:
        ttl = DEFAULT_TTL_SECONDS
        grace = DEFAULT_HEARTBEAT_GRACE_SECONDS
        try:
            from django.conf import settings as _settings

            ttl = int(getattr(_settings, "AETHER_SANDBOX_TTL_SECONDS", ttl))
            grace = int(
                getattr(_settings, "AETHER_SANDBOX_HEARTBEAT_GRACE_SECONDS", grace)
            )
        except Exception:  # noqa: BLE001 - tanpa Django -> pakai default modul
            pass
        _default_store = SandboxStore(
            default_sandbox_store_path(), ttl_seconds=ttl, grace_seconds=grace
        )
    return _default_store


# --------------------------------------------------------------------------- #
# Middleware: baca/buat cookie browser, baca tab ID, catat sandbox.
# --------------------------------------------------------------------------- #
class SandboxMiddleware:
    """Identitas sandbox per request ``/api/*`` (TIDAK memfilter apa pun).

    Yang dilakukan HANYA:
        1. membaca cookie ``aether_sandbox_sid``; bila belum ada -> BUAT baru,
        2. membaca tab ID (header ``X-Aether-Tab-Id`` ATAU query ``tab_id``
           untuk SSE/EventSource yang tidak bisa mengirim header),
        3. mencatat sandbox (cookie + tab ID) + waktu aktif terakhirnya,
        4. mengirim ulang cookie (sliding expiration 2 jam) di response.

    Middleware TIDAK mengakses/mengubah list task, queue, activity, report,
    history, active project, scheduler, approval, atau SSE filter: semua
    endpoint tetap berperilaku persis seperti sebelumnya.
    """

    def __init__(self, get_response: Callable[[Any], Any]) -> None:
        self.get_response = get_response

    def __call__(self, request: Any) -> Any:
        path = getattr(request, "path", "") or ""
        if not path.startswith("/api/"):
            return self.get_response(request)

        store = get_sandbox_store()

        browser_id = normalize_browser_id(
            (getattr(request, "COOKIES", None) or {}).get(SANDBOX_COOKIE_NAME)
        )
        if not browser_id:
            # Browser belum punya identitas (browser lain/incognito/first hit).
            browser_id = uuid.uuid4().hex

        headers = getattr(request, "headers", None)
        header_tab = headers.get(TAB_ID_HEADER_NAME) if headers is not None else None
        if header_tab is None:
            meta = getattr(request, "META", None) or {}
            header_tab = meta.get("HTTP_X_AETHER_TAB_ID")
        query_tab = None
        get_params = getattr(request, "GET", None)
        if get_params is not None:
            query_tab = get_params.get(TAB_ID_QUERY_PARAM)
        tab_id = normalize_tab_id(header_tab) or normalize_tab_id(query_tab)

        is_heartbeat = path.rstrip("/") == HEARTBEAT_PATH
        sandbox = None
        if tab_id:
            sandbox = store.touch(browser_id, tab_id, heartbeat=is_heartbeat)

        # Ditempel ke request agar view (mis. POST /api/tasks) dapat mencatat
        # pemilik sandbox tanpa mengubah kontrak endpoint.
        request.aether_browser_id = browser_id
        request.aether_tab_id = tab_id
        request.aether_sandbox = sandbox
        request.aether_sandbox_id = sandbox["sandbox_id"] if sandbox else None

        response = self.get_response(request)
        self._apply_cookie(response, browser_id, store)
        return response

    def _apply_cookie(self, response: Any, browser_id: str, store: SandboxStore) -> None:
        """Set cookie identitas browser dengan sliding expiration (2 jam)."""
        if response is None or not hasattr(response, "set_cookie"):
            return
        try:
            from django.conf import settings as _settings

            secure = bool(getattr(_settings, "SESSION_COOKIE_SECURE", False))
        except Exception:  # noqa: BLE001
            secure = False
        response.set_cookie(
            SANDBOX_COOKIE_NAME,
            browser_id,
            max_age=store.ttl_seconds,
            path="/",
            httponly=True,
            samesite="Lax",
            secure=secure,
        )
