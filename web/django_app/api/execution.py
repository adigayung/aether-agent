"""Execution bridge: Django Gateway -> AETHER Runtime (#55 wiring).

Django HANYA menjadi gateway/orchestration boundary. Modul ini TIDAK
mendefinisikan Runtime/Orchestrator/Loop/Planning/Tool baru: ia hanya
MERAKIT komponen AETHER yang sudah ada dan menjalankannya.

Alur:
    PreparedTask
        -> AgentRuntime (AETHER, existing)
             -> AgentOrchestrator -> ToolExecutor(permission_manager=...)
                  -> PermissionManager (#54) -> ToolRegistry -> Tools
        -> TaskLifecycle (AETHER, existing) -> status lifecycle
        -> SessionStore (AETHER, existing) -> events -> SSE (#51)

Eksekusi dijalankan di background thread daemon (minimal, tanpa dependency
baru). Ini BUKAN Task Queue subsystem / worker framework: hanya satu thread
per task agar request HTTP tidak blocking. Technical debt dicatat di laporan.

Sumber konfigurasi provider (provider-agnostic):
    1. KONFIGURASI TERSIMPAN (SQLite): `provider_instance_id` + `model_id`.
       Provider dirakit dari api_url/api_key/model instance lewat
       `agent_ai.providers.factory`; `model_name` diabaikan karena model
       berasal dari konfigurasi tersimpan. Ini sumber tunggal provider aktif.
    2. KATALOG REGISTRY (fallback eksplisit): `provider_name` + `model_name`
       dari ProviderRegistry AETHER. Dipakai hanya bila `provider_name`
       diberikan eksplisit (mis. verifier); TIDAK ada default dari .env.

Bila provider tidak tersedia (mis. tidak ada API key / server lokal mati),
task ditandai FAILED dengan error jelas (tidak crash).
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Optional

from agent_ai.core.executor import ToolExecutor
from agent_ai.permission.manager import PermissionManager
from agent_ai.permission.policy import PermissionPolicy
from agent_ai.runtime.models import RuntimeStatus
from agent_ai.runtime.runtime import AgentRuntime
from agent_ai.session.events import EventType, make_event
from agent_ai.session.store import SessionStore
from agent_ai.task.models import PreparedTask
from agent_ai.tasks.lifecycle import TaskLifecycle
from agent_ai.tasks.models import TaskStatus


def _normalize_change_path(path: Any) -> str:
    """Normalisasi path perubahan menjadi relative posix (untuk dedup event).

    Hanya menyamakan bentuk path (backslash -> slash, buang './'); TIDAK
    mengubah makna path. Dipakai agar event live (dari tool) dan event
    consistency-check (ChangeTracker) tidak duplikat untuk file yang sama.
    """
    if not path:
        return ""
    text = str(path).replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.strip()


#: Kunci payload sink internal yang membawa byte mentah file (self-aware sync).
#: Kunci ini dipakai proses untuk menandai mutasi pada cache fingerprint
#: ChangeTracker; TIDAK boleh dipersist/di-emit ke Task Log/SSE (payload
#: perubahan hanya memuat metadata ringkas: path/kind/size/diff).
_INTERNAL_CHANGE_KEYS = ("before_bytes", "after_bytes")


def _sanitize_change_payload(payload: Any) -> Dict[str, Any]:
    """Salin payload perubahan TANPA kunci internal (byte mentah) bila dict."""
    if not isinstance(payload, dict):
        return {}
    return {
        key: value
        for key, value in payload.items()
        if key not in _INTERNAL_CHANGE_KEYS
    }


class TaskExecutor:
    """Merakit & menjalankan AETHER Runtime untuk sebuah PreparedTask.

    Args:
        session_store: SessionStore AETHER (event system existing).
        provider_factory: callable `() -> BaseProvider` opsional. Bila None,
            provider diambil dari ProviderRegistry AETHER berdasarkan nama
            eksplisit. Disediakan agar verifier dapat menyuntikkan provider fake.
        permission_manager: PermissionManager opsional (#54). Bila None,
            dibuat default (dari settings) sehingga policy tetap terpasang.
        runtime_factory: callable opsional untuk membangun AgentRuntime
            (disediakan agar verifier dapat menyuntikkan runtime terkontrol).
        llm_config_service: LLMConfigService opsional (konfigurasi LLM tersimpan).
            Bila None, dibuat lazy (database GLOBAL `data/aether.db`). Dipakai
            untuk merakit provider dari provider instance + model yang dipilih
            di UI konfigurasi LLM (SQLite-driven), bukan hanya dari settings.
    """

    def __init__(
        self,
        session_store: SessionStore,
        *,
        provider_factory: Optional[Callable[[], Any]] = None,
        permission_manager: Optional[PermissionManager] = None,
        runtime_factory: Optional[Callable[..., AgentRuntime]] = None,
        llm_config_service: Optional[Any] = None,
        approval_gate: Optional[Callable[[Dict[str, Any]], bool]] = None,
    ) -> None:
        self.sessions = session_store
        self._provider_factory = provider_factory
        self.permission_manager = permission_manager or PermissionManager()
        self._runtime_factory = runtime_factory
        self._llm_config_service = llm_config_service
        # Gate approval ASK opsional (dipasang di execution path produksi).
        # Bila None, action ASK diperlakukan seperti sebelumnya (tidak dijalankan).
        self.approval_gate = approval_gate

    @property
    def llm_config_service(self) -> Any:
        """LLMConfigService efektif (lazy; database GLOBAL `data/aether.db`)."""
        if self._llm_config_service is None:
            from agent_ai.llm_config import LLMConfigService

            self._llm_config_service = LLMConfigService()
        return self._llm_config_service

    # ------------------------------------------------------------------ #
    # Provider
    # ------------------------------------------------------------------ #
    def _resolve_provider_config(
        self,
        provider_instance_id: Optional[str],
        *,
        model_id: Optional[str] = None,
        model_name: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Baca konfigurasi provider instance + model dari SQLite (bila dipilih).

        Returns:
            dict hasil `resolve_runtime_config(...)` atau None bila tidak ada
            provider instance yang dipilih (jalur registry eksplisit).

        Raises:
            LLMConfigError: instance/model tidak ditemukan atau tidak valid.
        """
        if not provider_instance_id:
            return None
        return self.llm_config_service.resolve_runtime_config(
            provider_instance_id,
            model_id=model_id,
            model_name=model_name,
            include_api_key=True,
        )

    def _build_provider(
        self,
        provider_name: Optional[str] = None,
        *,
        resolved_config: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """Bangun provider AETHER (provider-agnostic).

        Args:
            provider_name: nama provider eksplisit (mis. "deepseek", "ollama").
                WAJIB diisi bila `resolved_config` tidak diberikan (tidak ada
                default dari .env).
            resolved_config: konfigurasi provider instance dari SQLite. Bila
                diisi, provider dirakit dari api_url/api_key/model tersimpan,
                lewat `providers.factory`.
        """
        if self._provider_factory is not None:
            return self._provider_factory()
        if resolved_config is not None:
            from agent_ai.providers.factory import build_provider_from_config

            return build_provider_from_config(resolved_config)
        from agent_ai.providers.registry import get_provider

        return get_provider(provider_name)

    # ------------------------------------------------------------------ #
    # Runtime
    # ------------------------------------------------------------------ #
    def _build_runtime(
        self,
        provider: Any,
        session_id: Optional[str] = None,
        workspace_root: Optional[str] = None,
        model_name: Optional[str] = None,
        cancel_token: Optional[Any] = None,
        change_sink: Optional[Callable[[Dict[str, Any]], None]] = None,
        permission_manager: Optional[PermissionManager] = None,
        project_matrix: Optional[Any] = None,
        approval_gate: Optional[Callable[[Dict[str, Any]], bool]] = None,
        requested_mode: Optional[str] = None,
        change_tracker: Optional[Any] = None,
        change_evidence: Optional[Any] = None,
        directive_inbox: Optional[Any] = None,
    ) -> AgentRuntime:
        """Rakit AgentRuntime dengan ToolExecutor yang punya PermissionManager.

        PermissionManager (#54) DIPASANG di sini sehingga policy benar-benar
        aktif pada execution path produksi: action yang ditolak tidak sampai
        dieksekusi oleh tool.

        SessionStore + session_id (#55) diteruskan agar event observability
        (tool/provider/validation) tercatat ke Session/Event System existing.

        workspace_root: bila diisi (active project root), tool filesystem/
        workspace diarahkan ke root tersebut sehingga write/edit relatif
        terhadap project aktif (bukan root AETHER). Bila None, memakai
        registry global (backward compatible).

        model_name: nama model eksplisit dari pilihan UI. Bila diisi, dipakai
        sebagai GenerateOptions.model sehingga provider memakai model tersebut
        (bukan model default provider). Bila None, provider memakai default.

        change_sink: callback opsional `(payload) -> None` yang diteruskan ke
        tool mutasi workspace (write/edit/delete/move). Dipakai untuk live
        filesystem event SEGERA setelah operasi file berhasil (Explorer/
        Changes), tanpa menunggu task selesai. Bila None, tidak ada event live
        (backward compatible).

        permission_manager: PermissionManager efektif opsional. Bila None,
        memakai `self.permission_manager` (perilaku existing). Dipakai untuk
        memasang policy project-local
        (`<root>/.aether/settings/permissions.json`) pada
        perintah task project tertentu TANPA mengubah jalur lain.

        project_matrix: Project Permission Matrix project-local opsional.
        Diteruskan ke ToolExecutor agar matrix (aksi x inside/outside) benar-
        benar berlaku. Bila None, perilaku existing tidak berubah.

        approval_gate: gate approval ASK opsional (dari gateway). Diteruskan ke
        ToolExecutor agar action yang butuh approval (ASK) DITAHAN lalu dimintakan
        keputusan user. Bila None, ASK diperlakukan seperti sebelumnya.

        requested_mode: mode Agent Execution Policy (fast/balanced/deep) yang
        diminta task (dari metadata). OPSIONAL & metadata-only: diteruskan ke
        AgentRuntime sebagai preferensi strategi kerja; TIDAK mengubah keputusan
        loop LLM. Bila None, runtime memakai default 'balanced' hanya bila
        metadata task memang membawa mode.
        """
        effective_pm = permission_manager or self.permission_manager
        matrix = project_matrix
        gate = approval_gate if approval_gate is not None else self.approval_gate
        if workspace_root:
            from agent_ai.tools.registry import build_registry

            try:
                from agent_ai.extensions.agent_bridge import ensure_agent_extensions_loaded

                ensure_agent_extensions_loaded()
            except Exception:
                pass

            # cancel_token diteruskan ke run_command agar proses command yang
            # sedang berjalan benar-benar dihentikan saat user menekan Stop
            # (bukan hanya menunggu timeout). Ini membuat slot queue cepat
            # bebas dan mencegah queue "tersangkut" pada command panjang.
            registry = build_registry(
                root=workspace_root,
                change_sink=change_sink,
                cancel_token=cancel_token,
            )
            executor = ToolExecutor(
                registry=registry,
                permission_manager=effective_pm,
                workspace_root=workspace_root,
                project_matrix=matrix,
                approval_gate=gate,
            )
        else:
            executor = ToolExecutor(
                permission_manager=effective_pm,
                project_matrix=matrix,
                approval_gate=gate,
            )

        options = None
        if model_name:
            from agent_ai.providers.base import GenerateOptions

            options = GenerateOptions(model=model_name)

        # Provider Fallback pada JALUR AKTIF (continuous loop): rakit
        # (fallback_manager, provider_factory) dari konfigurasi LLM tersimpan
        # (Provider Instance + Model) memakai subsistem fallback EXISTING.
        # Ini yang membuat AgentRuntime (jalur produksi) dapat berpindah
        # provider saat provider utama gagal. Bila konfigurasi tidak punya
        # kandidat, fallback tidak dipasang (perilaku lama dipertahankan).
        fallback_manager = None
        fallback_provider_factory = None
        if self._provider_factory is None:
            try:
                from agent_ai.runtime.provider_fallback import build_runtime_fallback

                wiring = build_runtime_fallback(self.llm_config_service)
            except Exception:  # noqa: BLE001 - wiring gagal -> tanpa fallback
                wiring = None
            if wiring:
                fallback_manager = wiring.get("fallback_manager")
                fallback_provider_factory = wiring.get("provider_factory")

        if self._runtime_factory is not None:
            # Backward compatible: hanya teruskan `options` bila diisi, agar
            # runtime_factory lama (tanpa parameter options) tetap bekerja.
            if options is not None:
                return self._runtime_factory(
                    provider=provider,
                    executor=executor,
                    session_id=session_id,
                    options=options,
                )
            return self._runtime_factory(
                provider=provider,
                executor=executor,
                session_id=session_id,
            )
        return AgentRuntime(
            provider=provider,
            executor=executor,
            session_store=self.sessions,
            session_id=session_id,
            options=options,
            fallback_manager=fallback_manager,
            provider_factory=fallback_provider_factory,
            # ChangeTracker + change evidence milik task ini (dibangun di gate
            # `run` dengan task_id yang benar). Keduanya OPSIONAL: bila None,
            # runtime berperilaku seperti sebelumnya (backward compatible).
            change_tracker=change_tracker,
            change_evidence=change_evidence,
            # Project-local storage (Task 5): root project target -> Task Log
            # (`.aether/log/<task_id>.log`) + AI Project Bible
            # (`.aether/bible`). Bila None, storage project-local dilewati.
            project_root=workspace_root,
            # Cooperative cancellation: token dibagikan gateway -> runtime ->
            # orchestrator agar loop berhenti di safe boundary saat user Stop.
            cancel_token=cancel_token,
            # Agent Execution Policy (fast/balanced/deep): mode yang diminta
            # task (metadata) sebagai preferensi strategi kerja. Metadata-only:
            # TIDAK mengubah keputusan loop LLM.
            requested_mode=requested_mode,
            # Kotak masuk arahan user ("Kirim Arahan"): diteruskan ke
            # AgentRuntime -> AgentOrchestrator agar arahan yang dikirim ke
            # task yang sedang berjalan disisipkan pada SAFE BOUNDARY (sebelum
            # pemanggilan LLM round berikutnya), tanpa memotong tool yang
            # sedang berjalan. None = perilaku lama (tidak berubah).
            directive_inbox=directive_inbox,
        )

    # ------------------------------------------------------------------ #
    # Event helpers (memakai SessionStore AETHER; tanpa event bus baru)
    # ------------------------------------------------------------------ #
    def _emit(
        self,
        session_id: str,
        event_type: EventType,
        *,
        task_id: Optional[str],
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        try:
            event = make_event(
                session_id=session_id,
                event_type=event_type,
                task_id=task_id,
                payload=payload or {},
            )
            self.sessions.append_event(event)
        except Exception:  # noqa: BLE001 - event emission tidak boleh crash
            return

    # ------------------------------------------------------------------ #
    # Execution
    # ------------------------------------------------------------------ #
    def run(
        self,
        prepared: PreparedTask,
        *,
        session_id: str,
        task_id: str,
        on_status: Optional[Callable[[str, Optional[str], Optional[str]], None]] = None,
        workspace_root: Optional[str] = None,
        provider_name: Optional[str] = None,
        model_name: Optional[str] = None,
        provider_instance_id: Optional[str] = None,
        model_id: Optional[str] = None,
        cancel_token: Optional[Any] = None,
        user_parts: Optional[List[Dict[str, Any]]] = None,
        project_permission_config: Optional[Any] = None,
        project_permission_matrix: Optional[Any] = None,
        approval_gate: Optional[Callable[[Dict[str, Any]], bool]] = None,
        requested_mode: Optional[str] = None,
        change_tracker: Optional[Any] = None,
        change_evidence: Optional[Any] = None,
        directive_inbox: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Jalankan PreparedTask lewat AETHER Runtime (synchronous).

        Args:
            prepared: PreparedTask (task + context + plan).
            session_id: session AETHER untuk event.
            task_id: id task (untuk lifecycle + event).
            on_status: callback opsional `(status, result, error)` dipanggil
                saat status berubah (dipakai gateway untuk update TaskRecord).
            workspace_root: active project root opsional. Bila diisi, tool
                filesystem/workspace diarahkan ke root tersebut sehingga
                write/edit relatif terhadap project aktif.
            provider_name: nama provider eksplisit dari pilihan UI (mis.
                "deepseek", "ollama"). Bila None, memakai default AETHER.
            model_name: nama model eksplisit dari pilihan UI. Bila None,
                provider memakai model default-nya.
            provider_instance_id: id provider instance dari konfigurasi LLM
                tersimpan (SQLite). Bila diisi, provider + api_url + api_key +
                model diambil dari konfigurasi ini (mengalahkan provider_name).
            model_id: id model spesifik (dari konfigurasi LLM tersimpan) yang
                harus dipakai. Hanya relevan bila provider_instance_id diisi.
            cancel_token: token pembatalan kooperatif (opsional). Bila diisi,
                runtime/orchestrator berhenti di safe boundary saat token
                diminta dan task dilaporkan CANCELLED (bukan FAILED).
            user_parts: content blocks opsional untuk pesan user awal (mis.
                image, format internal AETHER provider-agnostic). Diteruskan ke
                AgentRuntime -> AgentOrchestrator (user_parts). Kosong (default)
                = text-only tidak berubah.
            project_permission_config: PermissionConfig project-local opsional
                (dari `<root>/.aether/settings/permissions.json`). Bila diisi, policy
                di-enforce oleh PermissionManager EXISTING untuk task project
                ini saja (project lain tidak terpengaruh). Bila None, perilaku
                default tidak berubah.
            project_permission_matrix: Project Permission Matrix project-local
                opsional (dari `<root>/.aether/settings/permissions.json`). Bila
                diisi, matrix (aksi x inside/outside) di-enforce pada execution
                path: DENY menahan eksekusi, ASK menahan + butuh approval. Matrix
                berlaku untuk project task ini saja. Bila None, perilaku
                default tidak berubah.
            approval_gate: gate approval ASK opsional `(context) -> bool`. Bila
                diisi, action yang butuh approval (ASK) DITAHAN lalu dimintakan
                keputusan user; True -> dilanjutkan, False -> dibatalkan dan
                hasil penolakan dikembalikan ke Agent. Bila None, ASK
                diperlakukan seperti sebelumnya (tidak dijalankan).
            requested_mode: mode Agent Execution Policy (fast/balanced/deep)
                yang diminta task. OPSIONAL; metadata/strategi saja dan TIDAK
                mengubah keputusan loop LLM. Bila None, tidak ada policy yang
                dipaksa (perilaku task lama tidak berubah).

        Returns:
            Ringkasan hasil: {"status", "result", "error", "iterations"}.
        """
        lifecycle = TaskLifecycle(task=prepared.task, task_id=task_id)

        # Catatan: event task_started diemit oleh AgentRuntime (sumber tunggal
        # observability) saat eksekusi dimulai. Di sini hanya update status.
        if on_status is not None:
            on_status(TaskStatus.RUNNING.value, None, None)

        # Change Tracker AETHER (existing): snapshot SEBELUM eksekusi, lalu
        # deteksi perubahan SETELAH eksekusi. Read-only terhadap project.
        # Ini menjadi CONSISTENCY CHECK akhir (mis. perubahan lewat
        # run_command), BUKAN lagi satu-satunya sumber update UI: event live
        # dipancarkan SEGERA setelah tiap operasi file berhasil (change_sink).
        #
        # Bila caller sudah menyediakan tracker/evidence (mis. verifier yang
        # ingin menginspeksi perubahan task), keduanya dipakai apa adanya:
        # TIDAK ada tracker atau change index kedua.
        if change_evidence is None and change_tracker is not None:
            try:
                from agent_ai.changes.task_evidence import TaskChangeEvidence

                change_evidence = TaskChangeEvidence(change_tracker, task_id=task_id)
            except Exception:  # noqa: BLE001 - tracking tidak boleh crash task
                change_evidence = None
        if change_tracker is None and workspace_root:
            try:
                from pathlib import Path as _Path

                from agent_ai.changes.task_evidence import TaskChangeEvidence
                from agent_ai.changes.tracker import ChangeTracker

                change_tracker = ChangeTracker(root=_Path(workspace_root))
                change_tracker.start(task_id)
                # TIDAK ADA snapshot workspace di sini (TASK: hilangkan
                # full-workspace snapshot sebelum LLM pertama). Baseline
                # kondisi "sebelum" diambil LAZY, hanya untuk path yang
                # benar-benar disentuh task:
                #   * tool filesystem -> snapshot per-path dari argumen tool
                #     (hash + size), sehingga created/modified/deleted akurat;
                #   * `run_command`    -> hanya sinyal `fs_may_have_changed()`,
                #     lalu deteksi terarah dijalankan SETELAH command selesai.
                # Task yang tidak memutasi file tidak membayar pemindaian apa
                # pun, sehingga `provider_request` pertama tidak lagi tertahan
                # oleh penelusuran/hashing seluruh workspace (terukur ratusan
                # detik pada workspace puluhan ribu file). Lihat catatan batas
                # akurasi pada docstring `agent_ai.changes.task_evidence`.
                #
                # Evidence terikat ke task_id task ini (isolasi antar-task):
                # SATU tracker existing + adapter tipis di atasnya, dipakai
                # runtime untuk deteksi perubahan bounded pada titik mutasi.
                change_evidence = TaskChangeEvidence(
                    change_tracker, task_id=task_id
                )
            except Exception:  # noqa: BLE001 - tracking tidak boleh crash task
                change_tracker = None
                change_evidence = None

        # Path yang sudah diemit LIVE oleh tool (write/edit/delete/move).
        # Dipakai untuk dedup: consistency-check akhir tidak mengemit ulang
        # file yang sama (satu operasi sukses = satu logical change event).
        live_changed: set = set()

        # Task Log project-local untuk PERSISTENSI event `change_detected`.
        # Event perubahan tidak cukup hanya di-emit ke SessionStore in-memory
        # (untuk SSE live) — bila tidak ikut ditulis ke `.aether/log/<task_id>.log`
        # (sumber Activity API), daftar Changes akan HILANG begitu task selesai /
        # dibuka kembali (Activity API hanya membaca Task Log, bukan SessionStore).
        # Best-effort: kegagalan logging TIDAK boleh menggagalkan task.
        change_log = None
        if workspace_root:
            try:
                from agent_ai.projects.aether_store import TaskLog

                change_log = TaskLog(workspace_root, task_id=task_id)
            except Exception:  # noqa: BLE001 - logging tidak boleh crash task
                change_log = None

        def _persist_change(payload: Dict[str, Any]) -> None:
            """Tulis satu event perubahan ke Task Log project-local (best-effort)."""
            log = change_log
            if log is None:
                return
            try:
                log.append(
                    EventType.CHANGE_DETECTED.value, _sanitize_change_payload(payload)
                )
            except Exception:  # noqa: BLE001 - logging tidak boleh crash task
                return

        def _change_sink(payload: Dict[str, Any]) -> None:
            """Catat & emit change_detected SEGERA (sink dari tool filesystem).

            Urutan PERSIST -> EMIT penting: Task Log ditulis lebih dulu sehingga
            saat event SSE tiba di UI, sumber rekonstruksi (Activity API) sudah
            memuat perubahan yang sama. Ini mencegah daftar Changes sesaat
            "mundur" saat task sedang berjalan dibuka ulang.
            """
            try:
                rel = _normalize_change_path(payload.get("path"))
                if rel:
                    live_changed.add(rel)
                old = _normalize_change_path(payload.get("old_path"))
                if old:
                    # Move: tandai source juga agar tracker akhir tidak
                    # mengemit 'deleted' untuk file yang hanya dipindah.
                    live_changed.add(old)
                _persist_change(payload)
                self._emit(
                    session_id,
                    EventType.CHANGE_DETECTED,
                    task_id=task_id,
                    payload=_sanitize_change_payload(payload),
                )
            except Exception:  # noqa: BLE001 - event tidak boleh crash task
                pass

        try:
            # Konfigurasi LLM tersimpan (SQLite) mengalahkan jalur registry
            # default: provider + api_url + api_key + model dari instance.
            resolved_config = self._resolve_provider_config(
                provider_instance_id, model_id=model_id, model_name=model_name
            )
            effective_model = (resolved_config or {}).get("model") or model_name
            provider = self._build_provider(
                provider_name, resolved_config=resolved_config
            )
            # Policy project-local (bila ada) di-enforce oleh PermissionManager
            # EXISTING. Dibangun hanya untuk task ini; project lain tidak
            # terpengaruh (policy default tetap dipakai bila None).
            permissions = self.permission_manager
            if project_permission_config is not None or project_permission_matrix is not None:
                try:
                    base_config = project_permission_config
                    if base_config is None:
                        # Hanya matrix yang diberikan -> ambil config dari manager
                        # efektif (aksi di luar matrix memakai policy existing).
                        base_config = self.permission_manager.policy.config
                    permissions = PermissionManager(
                        policy=PermissionPolicy(
                            config=base_config,
                            matrix=project_permission_matrix,
                        )
                    )
                except Exception:  # noqa: BLE001 - fallback ke policy default
                    permissions = self.permission_manager
            runtime = self._build_runtime(
                provider,
                session_id=session_id,
                workspace_root=workspace_root,
                model_name=effective_model,
                cancel_token=cancel_token,
                change_sink=_change_sink,
                permission_manager=permissions,
                project_matrix=project_permission_matrix,
                approval_gate=approval_gate,
                requested_mode=requested_mode,
                change_tracker=change_tracker,
                change_evidence=change_evidence,
                directive_inbox=directive_inbox,
            )
            result = runtime.run(
                prepared,
                lifecycle=lifecycle,
                **({"user_parts": user_parts} if user_parts else {}),
            )
        except Exception as exc:  # noqa: BLE001 - provider/runtime error -> FAILED
            error = f"{type(exc).__name__}: {exc}"
            self._emit(
                session_id,
                EventType.TASK_FAILED,
                task_id=task_id,
                payload={"error": error},
            )
            if on_status is not None:
                on_status(TaskStatus.FAILED.value, None, error)
            return {"status": TaskStatus.FAILED.value, "result": None, "error": error, "iterations": 0}

        # Consistency check AKHIR via Change Tracker AETHER (existing) dan emit
        # event change_detected (event system existing) untuk perubahan yang
        # TIDAK tercakup event live (mis. file dibuat lewat run_command).
        # File yang sudah diemit live di-skip (hindari duplicate event).
        #
        # TASK (hilangkan full-workspace snapshot): pemindaian SELURUH workspace
        # di sini hanya dijalankan bila memang ADA alasan untuk percaya workspace
        # berubah lewat jalur yang tidak melaporkan path:
        #   (a) task menjalankan `run_command` (shell bisa memutasi apa saja) —
        #       dilaporkan evidence lewat `fs_may_have_changed()`; dan
        #   (b) task sudah punya kandidat path, sehingga ada sesuatu yang layak
        #       dibandingkan.
        # Task yang tidak memutasi file (dan tidak menjalankan command) tidak
        # membayar pemindaian penuh di akhir, dan tidak pernah membayarnya
        # sebelum request LLM pertama.
        should_scan_workspace = False
        if change_tracker is not None:
            evidence_flags = change_evidence
            try:
                may_changed = bool(
                    evidence_flags is not None
                    and evidence_flags.fs_may_have_changed(task_id)
                )
                has_candidates = bool(
                    evidence_flags is not None
                    and evidence_flags.has_candidates(task_id)
                )
                should_scan_workspace = may_changed and has_candidates
            except Exception:  # noqa: BLE001 - keputusan scan tidak boleh crash
                should_scan_workspace = False
        if change_tracker is not None and should_scan_workspace:
            try:
                records = None
                if change_evidence is not None:
                    # SCOPE KANDIDAT (bukan seluruh workspace): file baru yang
                    # dibuat lewat `run_command` hanya dicari di direktori yang
                    # MEMANG sudah menjadi scope task, lalu dideteksi per
                    # kandidat. Pemindaian root `.` TIDAK dipakai lagi karena
                    # tanpa baseline per-file ia mengklaim seluruh isi project
                    # sebagai perubahan task (panel Changes melompat ke ribuan
                    # file begitu task selesai).
                    change_evidence.discover_from_candidates(task_id)
                    change_evidence.adopt_candidates(task_id)
                    records = change_evidence.detect(task_id)
                    change_evidence.finish(task_id)
                if records is None:
                    # Fallback tetap aman: `detect_changes` hanya melaporkan
                    # path yang punya baseline / berada di scope task.
                    records = change_tracker.detect_changes(task_id, path=".")
                    change_tracker.finish(task_id)
                for rec in records:
                    rel = _normalize_change_path(rec.path)
                    if rel in live_changed:
                        continue
                    payload = {
                        "path": rel,
                        "kind": rec.change_type.value,
                        "before_size": rec.before_size,
                        "after_size": rec.after_size,
                    }
                    # Persist lebih dulu (sumber Activity API) lalu emit live.
                    _persist_change(payload)
                    self._emit(
                        session_id,
                        EventType.CHANGE_DETECTED,
                        task_id=task_id,
                        payload=payload,
                    )
            except Exception:  # noqa: BLE001 - deteksi tidak boleh crash task
                pass

        # Change evidence task ini (fakta filesystem yang benar-benar
        # terdeteksi). Dipakai sebagai ringkasan evidence untuk review/laporan;
        # TIDAK mengubah status, hasil, maupun keputusan completion.
        runtime_evidence = getattr(result, "evidence", None)
        detected_changes = None
        if isinstance(runtime_evidence, dict):
            detected_changes = runtime_evidence.get("changed_files")
        elif change_evidence is not None:
            try:
                detected_changes = change_evidence.summary(task_id)
            except Exception:  # noqa: BLE001 - evidence tidak boleh crash task
                detected_changes = None

        # Sinkronkan status akhir dari runtime ke record gateway.
        # Catatan: event terminal (task_completed/task_failed/task_cancelled)
        # diemit oleh AgentRuntime (sumber tunggal observability). Di sini hanya
        # update status record gateway.
        runtime_status = getattr(result, "status", None)
        if runtime_status == RuntimeStatus.CANCELLED:
            # Dibatalkan secara kooperatif: CANCELLED, bukan FAILED (tanpa retry).
            status = TaskStatus.CANCELLED.value
        elif runtime_status == RuntimeStatus.COMPLETED:
            status = TaskStatus.COMPLETED.value
        elif runtime_status == RuntimeStatus.FAILED:
            status = TaskStatus.FAILED.value
        else:
            # Backward compatible: hasil runtime yang tidak mengekspos `.status`
            # (mis. runtime/fake verifier) memakai flag `.success` seperti dulu.
            status = (
                TaskStatus.COMPLETED.value
                if getattr(result, "success", False)
                else TaskStatus.FAILED.value
            )

        if on_status is not None:
            on_status(status, result.result, result.error)

        # Ringkasan execution policy (INFO/strategi) bila runtime menyediakannya.
        # Additive: runtime/fake lama tanpa `.policy` tetap mengembalikan bentuk
        # respons yang sama seperti sebelumnya (kunci `policy` = None).
        policy_summary = getattr(result, "policy", None)
        return {
            "status": status,
            "result": result.result,
            "error": result.error,
            "iterations": result.iterations,
            "policy": policy_summary if isinstance(policy_summary, dict) else None,
            # Ringkasan perubahan file NYATA task ini (additive; None bila tidak
            # ada evidence). Bentuknya sama dengan payload `change_detected`
            # (path/kind/size), sehingga konsumen review dapat memakainya.
            "changes": detected_changes,
        }


def run_in_background(target: Callable[[], Any]) -> threading.Thread:
    """Jalankan `target` di background thread daemon (minimal, tanpa queue).

    Ini BUKAN worker framework / Task Queue subsystem: hanya satu thread
    daemon per task agar request HTTP tidak blocking. Technical debt: tidak ada
    retry/persistence/backpressure (lihat laporan).
    """
    thread = threading.Thread(target=target, daemon=True, name="aether-task-exec")
    thread.start()
    return thread
