"""Agent Orchestrator: iterative agent loop.

Menghubungkan Agent/provider, AgentLoop, ToolExecutor, dan LLMResponse menjadi
satu siklus iteratif:

    Task -> LLM -> LLMResponse
        -> FINAL      : selesai (result)
        -> TOOL_CALL  : ToolExecutor -> AgentObservation
                        -> observation dikirim kembali ke LLM -> ulangi
    sampai FINAL atau max_iterations.

Prinsip:
    - Provider hanya dipakai lewat abstraction (BaseProvider.generate +
      normalize_response). Tidak ada format tool-call provider baru.
    - LLMResponse adalah protocol internal.
    - Tool error dikirim kembali sebagai observation (loop tidak crash).
    - Hormati max_iterations via AgentLoop sebagai SAFETY LIMIT, bukan target.
    - Completion detection: sinyal final dari model adalah source of truth;
      loop berhenti saat final muncul. Selain itu, setelah setiap observation
      loop memeriksa bukti langkah (implementasi + requirement task terpenuhi,
      tanpa error aktif) dan berhenti lebih awal bila task terdeteksi selesai.
      Verification hanya diwajibkan bila task menuntutnya; mutasi sukses +
      requirement terpenuhi dapat menjadi completion. Bila iteration limit
      tercapai, bukti langkah yang sama dipakai untuk memutuskan Completed vs
      Failed, sehingga task yang sudah selesai tidak salah ditandai Failed
      hanya karena model terus memanggil tool.
    - Blok heuristic di atas berlaku HANYA untuk LOOP LAMA. Jalur continuous
      (`run_continuous_loop`, `use_continuous_loop=True`) TIDAK memakai
      heuristic completion apa pun: keputusan selesai murni dari response LLM
      yang tidak memiliki tool call (LLM Final -> DONE).
    - ProjectBrain (opsional) dipakai untuk membaca context sebelum task dan
      menyimpan learning setelah selesai. Orchestrator tidak tahu detail
      IntelligenceContext/Learner (hanya lewat facade ProjectBrain).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Mapping, Optional, Tuple

from agent_ai.core.bible_lifecycle import (
    BibleContextState,
    bible_source_revision,
    fingerprint_text,
    resolve_bible_root,
)
from agent_ai.core.cancel import CancellationToken
from agent_ai.core.coding import CodingTask
from agent_ai.core.executor import ToolExecutor
from agent_ai.core.history import ConversationHistory
from agent_ai.core.loop import AgentLoop, MaxIterationsExceeded
from agent_ai.core.models import AgentObservation, AgentStatus
from agent_ai.core.observability import EventSink, emit as emit_event
from agent_ai.core.response import ActionType, LLMResponse
from agent_ai.core.types import ToolCall, ToolResultPayload
from agent_ai.providers.base import (
    BaseProvider,
    GenerateOptions,
    Message,
    ToolChoice,
    ToolDefinition,
)
from agent_ai.reliability.manager import ReliabilityManager
from agent_ai.reliability.models import (
    DecisionAction,
    ProgressSnapshot,
    ReliabilityDecision,
)

if TYPE_CHECKING:  # pragma: no cover - hanya untuk type hint, hindari import cycle
    from agent_ai.projects.brain import ProjectBrain


# Dipertahankan untuk KOMPATIBILITAS API (default parameter yang diimpor
# sebagian verifier). Nilainya BUKAN limit behavior agent: continuous loop
# TIDAK di-FAIL karena jumlah step. Loop berhenti ketika LLM memberi response
# final TANPA tool call, user cancel, batas truncation recovery tercapai
# (`_MAX_TRUNCATION_RECOVERIES`), atau fatal error nyata. Agent task dapat
# berjalan selama diperlukan.
_CONTINUOUS_SAFETY_MAX_STEPS = 1000

#: Estimasi kasar karakter per token, dipakai untuk mengubah anggaran token
#: provider (mis. context window default provider) menjadi anggaran karakter konteks
#: pengetahuan. Heuristik sederhana tanpa tokenizer eksternal.
_KNOWLEDGE_CHARS_PER_TOKEN = 4

#: Total attempt DEFAULT untuk SATU pemanggilan logis LLM/provider bila
#: konfigurasi retry request API (`data/settings.json` -> `api_retry`) tidak
#: tersedia: 1 attempt awal + 3 pengulangan = 4 attempt. Nilai AKTUAL dihitung
#: dari `api_retry.failed_count` + 1 attempt awal (lihat `_api_retry_policy`),
#: sehingga jumlah pengulangan TIDAK lagi di-hardcode di sini.
#:
#: Ini resilience layer GENERIK di atas mekanisme provider/model yang ada
#: (infrastructure retry 429/5xx tetap berlaku DI DALAM satu attempt). Retry di
#: sini HANYA mengulang LLM/provider call yang gagal pada iterasi berjalan —
#: TIDAK mengulang tool, plan, langkah, atau lifecycle yang sudah berhasil, dan
#: TIDAK meng-hardcode provider/model/endpoint/backend tertentu. Dipakai Agent
#: maupun Consultant karena keduanya melewati `run_continuous_loop`.
_DEFAULT_MAX_PROVIDER_ATTEMPTS = 4

#: BOUNDED truncation recovery untuk `run_continuous_loop`: jumlah MAKSIMUM
#: response provider yang TERPOTONG (`finish_reason=length`) — baik response
#: dengan tool-call lengkap yang tetap perlu dilanjutkan maupun response tanpa
#: tool call — yang boleh dipulihkan/diminta ulang dalam SATU task, BERTURUT-
#: TURUT tanpa satu pun response valid di antaranya. Ini proteksi runaway
#: INFRASTRUKTUR (bukan keputusan "task selesai"): bila provider terus memotong
#: output, loop DIHENTIKAN deterministik sebagai FAILED dengan alasan jelas,
#: TIDAK dibiarkan berputar tanpa batas. Mengikuti besaran resilience layer
#: provider (`_DEFAULT_MAX_PROVIDER_ATTEMPTS` = 4) agar kebijakan "seberapa
#: sering kita mengulang hal yang sama" konsisten di seluruh orchestrator, dan
#: cukup kecil agar biaya maksimum saat provider rusak tetap terbatas.
_MAX_TRUNCATION_RECOVERIES = 4

#: BOUNDED verification recovery untuk `run_continuous_loop` (BUG-4): jumlah
#: MAKSIMUM verification nudge yang boleh dikirim dalam SATU task ketika
#: completion gate menahan DONE karena bukti validasi belum ada/gagal. Nudge
#: TIDAK mengeksekusi tool apa pun (hanya memberi LLM kesempatan menjalankan
#: validasi pada round berikutnya) sehingga tidak menambah eksekusi di luar
#: `max_steps`; ia hanya menjaga loop tetap berakhir (tidak infinite). Setelah
#: batas ini tercapai tanpa bukti validasi sukses, task dihentikan sebagai
#: NON-SUKSES (FAILED) — bukan DONE palsu.
_MAX_VERIFICATION_RECOVERIES = 3

#: BOUNDED tool-call metadata pada event `provider_response` (telemetry usage):
#: jumlah MAKSIMUM nama tool yang disertakan per respons. Hanya observability
#: (payload event tidak membengkak); TIDAK mengubah alur eksekusi.
_MAX_RESPONSE_TOOL_NAMES = 20

#: Pola credential yang disamarkan dari teks error provider sebelum dikirim ke
#: telemetry/activity (jaring pengaman agar secret tidak bocor ke log/UI).
_CREDENTIAL_PATTERNS = re.compile(
    r"(?i)("
    r"bearer\s+[A-Za-z0-9._\-]+"
    r"|sk-[A-Za-z0-9]{8,}"
    r"|api[_-]?key['\"]?\s*[:=]\s*['\"]?[A-Za-z0-9._\-]+"
    r")"
)


def _redact_credentials(text: Any) -> str:
    """Samarkan pola credential pada teks (untuk telemetry/activity).

    Best-effort & deterministik: menyasar pola umum (header ``Bearer <token>``,
    prefix kunci ``sk-...``, dan ``api_key=...``). Provider AETHER tidak pernah
    menambahkan header/API key ke detail error; fungsi ini sekadar jaring
    pengaman agar retry telemetry tidak pernah membocorkan secret.
    """
    if text is None:
        return ""
    return _CREDENTIAL_PATTERNS.sub("[redacted]", str(text))


def _extract_partial_response(error: BaseException) -> Optional[str]:
    """Ambil partial response terakhir yang sudah diterima sebelum error.

    Defensif & provider-agnostic: mencoba atribut diagnostik yang lazim dipakai
    provider AETHER (`ProviderAPIError.response_body` memuat potongan body yang
    benar-benar diterima; beberapa error lain dapat memuat `partial`/`body`).
    Bila tidak ada partial yang tersedia (mis. connection error murni tanpa
    body) -> None. Selalu disanitasi dari credential.
    """
    for attr in ("response_body", "partial_response", "partial", "body"):
        value = getattr(error, attr, None)
        if isinstance(value, str) and value.strip():
            return _redact_credentials(value)
        if isinstance(value, (bytes, bytearray)):
            try:
                decoded = bytes(value).decode("utf-8", errors="replace")
            except Exception:  # noqa: BLE001 - diagnostik tidak boleh crash
                continue
            if decoded.strip():
                return _redact_credentials(decoded)
    return None


@dataclass
class OrchestratorResult:
    """Hasil akhir orkestrasi."""

    status: AgentStatus
    result: Optional[str] = None
    error: Optional[str] = None
    iterations: int = 0
    steps: List[Dict[str, Any]] = field(default_factory=list)
    learning: Optional[Dict[str, Any]] = None
    # True bila kegagalan berasal dari provider (bukan tool/command).
    # Dipakai oleh Provider Fallback (#45) untuk memutuskan perpindahan provider.
    provider_error: bool = False
    # Evidence-Based Self-Verification (continuous loop): ringkasan evidence
    # terstruktur (fakta langkah, BUKAN keputusan). None di jalur legacy/tanpa
    # evidence. Additive: tidak mengubah teks `result` maupun kontrak `status`.
    evidence: Optional[Dict[str, Any]] = None
    # Akumulasi komposisi token (estimate) SELAMA satu task (pencatatan murni).
    # Berisi total antar-round + komposisi round terakhir + jumlah round +
    # total context_read_duplicates_shrunk. None bila tidak terkumpul.
    context_composition: Optional[Dict[str, Any]] = None

    @property
    def success(self) -> bool:
        return self.status == AgentStatus.DONE


class AgentOrchestrator:
    """Menjalankan iterative agent loop di atas provider + tools.

    Args:
        provider: instance BaseProvider (abstraction).
        executor: ToolExecutor. Default: ToolExecutor() dengan registry global.
        max_iterations: batas iterasi (anti infinite loop).
        options: GenerateOptions default untuk setiap pemanggilan LLM.
        system_prompt: prompt sistem opsional.
        brain: ProjectBrain opsional. Bila diisi, context Project Intelligence
            disisipkan sebelum task dan learning disimpan setelah selesai.
        brain_learning: bila False, context brain tetap dipakai tetapi learning
            tidak dijalankan di akhir run (dikelola pemanggil, mis. Runtime).
        use_continuous_loop: bila True, `run()` memakai continuous loop Native
            Tool Calling (satu percakapan kontinu) menggantikan loop lama.
            Default True: continuous loop adalah jalur eksekusi NORMAL; loop
            lama hanya dipakai bila pemanggil memberi eksplisit `False`
            (kompatibilitas/uji).
        environment_context: Environment Context project-local (markdown dari
            `.aether/ENVIRONMENT.md`). Bila diisi, disisipkan sebagai system
            message pada awal session continuous loop. Disiapkan pemanggil.
        context_budget_tokens: anggaran token untuk konteks percakapan
            (system + task + history) pada continuous loop. Bila None, anggaran
            diturunkan dari provider (`knowledge_budget_tokens`) atau config
            context yang ada. Riwayat yang melebihi anggaran dipadatkan secara
            DETERMINISTIK (tanpa LLM); task pendek tidak berubah.
    """

    def __init__(
        self,
        provider: BaseProvider,
        executor: Optional[ToolExecutor] = None,
        max_iterations: int = 10,
        options: Optional[GenerateOptions] = None,
        system_prompt: Optional[str] = None,
        brain: Optional["ProjectBrain"] = None,
        brain_learning: bool = True,
        use_tools: bool = True,
        tool_choice: Optional[ToolChoice] = None,
        reliability: Optional[ReliabilityManager] = None,
        event_sink: Optional[EventSink] = None,
        use_continuous_loop: bool = True,
        environment_context: Optional[str] = None,
        cancel_token: Optional[CancellationToken] = None,
        context_budget_tokens: Optional[int] = None,
        response_log: Optional[Any] = None,
        execution_policy: Optional[Dict[str, Any]] = None,
        policy_escalator: Optional[Callable[[str, str | None], Any]] = None,
        working_state_provider: Optional[Callable[[], str]] = None,
        provider_fallback_resolver: Optional[Callable[[BaseException], Any]] = None,
        change_evidence: Optional[Any] = None,
        task_id: Optional[str] = None,
        project_root: Optional[str] = None,
        directive_inbox: Optional[Any] = None,
    ) -> None:
        self.provider = provider
        self.executor = executor or ToolExecutor()
        self.max_iterations = max_iterations
        self.options = options
        self.system_prompt = system_prompt
        self.brain = brain
        # task_id / project_root opsional (dari pemanggil, mis. AgentRuntime).
        # Dipakai HANYA sebagai nama + lokasi artefak per-task di `.aether/`
        # (cache Tool Output Gate dan checkpoint history). None = artefak
        # dilewati (tidak menulis ke directory instalasi AETHER). Tidak
        # memengaruhi reasoning/loop/provider.
        self.task_id = task_id
        self.project_root = project_root
        # Environment Context (project-local, opsional). Bila diisi (teks
        # markdown dari `.aether/ENVIRONMENT.md`), disisipkan sebagai system
        # message pada awal session continuous loop. Disiapkan oleh pemanggil
        # (mis. AgentRuntime) agar tidak menulis file di sini.
        self.environment_context = environment_context
        # Bila False, orchestrator tetap membaca context brain tetapi TIDAK
        # melakukan learning di akhir run (learning dikelola pemanggil, mis.
        # sekali per task di Runtime). Default True (perilaku lama).
        self.brain_learning = brain_learning
        # Native tool calling: kirim definisi tool dari registry ke provider.
        # Default aktif; tool_choice default None (tidak dipaksa).
        self.use_tools = use_tools
        self.tool_choice = tool_choice
        # Reliability Layer (opsional). Bila None, loop berjalan seperti biasa.
        self.reliability = reliability
        # Observability (#55): sink event opsional. Bila None, tidak ada event
        # yang diemit (backward compatible). Sink menerima (event_type, payload)
        # dan payload sudah disanitasi (tanpa secret).
        self.event_sink = event_sink
        # Jalur execution baru (Native Tool Calling, satu percakapan kontinu).
        # Default False -> `run()` memakai loop lama (backward compatible).
        self.use_continuous_loop = use_continuous_loop
        # Cooperative cancellation (opsional). Bila diisi, loop memeriksa token
        # ini pada SAFE BOUNDARY (sebelum iteration LLM berikutnya dan sebelum
        # setiap tool call) dan berhenti sebagai CANCELLED tanpa tool call baru.
        # Bukan sistem cancellation kedua: satu token dibagikan lintas layer.
        self.cancel_token = cancel_token
        # Working State provider (opsional): callable yang mengembalikan
        # Working State sebagai teks untuk sistem message setiap round.
        self.working_state_provider = working_state_provider
        # Anggaran token untuk konteks percakapan (system + task + history).
        # Bila None, anggaran diturunkan dari provider (context window) atau
        # config context yang sudah ada; lihat `_context_budget_tokens()`.
        # Dipakai runtime compaction continuous loop agar riwayat lama tidak
        # dikirim mentah setiap round. None + fallback None = tanpa batas
        # (perilaku lama).
        self.context_budget_tokens = context_budget_tokens
        # Log response API LLM (opsional, dari `data/settings.json` ->
        # `write_log_response_api`). Bila diisi (objek duck-typed dengan
        # `append(record)`), SETIAP response mentah yang benar-benar diterima
        # AETHER dari provider dicatat per round ke
        # `.aether/log/response/<task_id>.json`. Bila None (default), TIDAK ada
        # penulisan apa pun (AETHER berjalan seperti sekarang). Ini murni
        # observability: TIDAK mengubah loop/lifecycle/provider.
        self.response_log = response_log
        # Counter round LLM (per task; satu orchestrator = satu task). Dipakai
        # sebagai nomor `round` pada log response agar tiap request LLM dalam
        # task dapat diurutkan.
        self._llm_round = 0
        # Agent Execution Policy (fast/balanced/deep) — INFORMASI/strategi kerja,
        # BUKAN hard limit dan BUKAN penggerak keputusan loop. Berisi
        # ExecutionPolicyState.to_dict() (requested_mode/effective_mode/reason).
        # None (default) = policy tidak aktif -> perilaku persis seperti
        # sebelumnya (Agent & Consultant; consultant TIDAK mengirim policy).
        self.execution_policy = dict(execution_policy) if execution_policy else None
        # Callback escalation opsional `(reason, target_mode) -> Any` yang
        # disediakan pemanggil (runtime). Bila None, orchestrator tidak dapat
        # memicu escalation (mekanisme tetap ada di runtime/gateway).
        self.policy_escalator = policy_escalator
        # Provider fallback resolver opsional (disuntikkan runtime).
        # Callable `(error) -> Optional[BaseProvider]`. Dipanggil di
        # `_generate_with_retry` HANYA setelah seluruh retry provider aktif
        # habis. Bila mengembalikan provider alternatif, orchestrator berpindah
        # provider dan mengulang PEMANGGILAN YANG SAMA (riwayat percakapan, tool
        # calling, dan state loop tetap utuh). Bila None (default), perilaku
        # persis seperti sebelumnya: seluruh attempt gagal -> loop FAILED.
        #
        # IMPORTANT (boundary): Agent Core TIDAK mengimpor subsistem fallback
        # provider. Keputusan/kandidat provider tetap MILIK runtime lewat
        # callback ini; orchestrator hanya memakainya secara generik
        # (provider-agnostic), sesuai prinsip Core yang provider-agnostic.
        self.provider_fallback_resolver = provider_fallback_resolver
        # Change evidence per task (OPSIONAL, duck-typed). Bila diisi (mis.
        # `TaskChangeEvidence` dari runtime), orchestrator dapat memakai DAFTAR
        # PERUBAHAN FILE YANG BENAR-BENAR TERDETEKSI sebagai evidence tambahan
        # untuk mekanisme yang SUDAH ADA (verification nudge + ringkasan
        # evidence hasil run). Tidak ada evaluator completion baru: keputusan
        # selesai tetap MURNI dari response LLM tanpa tool call. Orchestrator
        # tidak mengimpor subsistem changes (Core tetap provider-agnostic).
        self.change_evidence = change_evidence
        # Kotak masuk arahan user (opsional, duck-typed: butuh `drain(task_id)`).
        # Dipakai untuk fitur "Kirim Arahan": arahan yang dikirim ke task yang
        # SEDANG berjalan diambil pada SAFE BOUNDARY (sebelum pemanggilan LLM
        # round berikutnya) lalu disisipkan sebagai pesan user baru dengan
        # awalan `[Arahan tambahan dari user]`. Bila None (default), perilaku
        # persis seperti sebelumnya. Agent Core TIDAK mengimpor subsystem
        # gateway: cukup objek dengan method `drain`.
        self.directive_inbox = directive_inbox
        # Tool-group LAZY (per-task): state grup IKUT registry per-task bila
        # registry itu punya (`build_registry()`), sehingga daftar tool yang
        # dikirim ke model = tool bawaan + grup yang aktif pada TASK INI. Bila
        # registry generik/uji (tanpa `tool_group_state`), tidak ada filter dan
        # perilakunya sama seperti sebelumnya (semua tool terkirim).
        self.tool_group_state = getattr(self.executor.registry, "tool_group_state", None)

    # ------------------------------------------------------------------ #
    # Tool definitions
    # ------------------------------------------------------------------ #
    def _tool_definitions(self) -> List[ToolDefinition]:
        """Bangun ToolDefinition (provider-agnostic) dari ToolRegistry.specs().

        LAZY (hemat token): di awal task hanya tool bawaan + tool
        `enable_tool_group` yang dikirim ke model. Tool Extension baru ikut
        dikirim setelah agent mengaktifkan grupnya lewat `enable_tool_group`.
        Filter HANYA menyaring daftar yang dikirim; registry Extension tetap
        proses-wide (tidak diubah menjadi per-task).
        """
        if not self.use_tools:
            return []
        state = self.tool_group_state
        specs = self.executor.registry.specs()
        specs = [
            spec
            for spec in specs
            if state is None or state.is_tool_allowed(str(spec.get("name") or ""))
        ]
        return [ToolDefinition.from_spec(spec) for spec in specs]

    def active_tool_groups(self) -> List[str]:
        """Grup tool yang AKTIF pada task ini (observability/activity/log).

        Contoh nilai: ``["builtin", "unity"]``. "builtin" selalu ada karena
        tool bawaan selalu dikirim ke model.
        """
        from agent_ai.tools.tool_groups import BUILTIN_GROUP_LABEL

        state = self.tool_group_state
        groups = list(state.active_groups()) if state is not None else []
        return [BUILTIN_GROUP_LABEL, *groups]

    def _tool_groups_label(self) -> str:
        """Baris observability: ``Tool groups: builtin, unity``."""
        return "Tool groups: " + ", ".join(self.active_tool_groups())

    # ------------------------------------------------------------------ #
    # Agent Execution Policy (fast/balanced/deep)
    # ------------------------------------------------------------------ #
    @property
    def effective_mode(self) -> Optional[str]:
        """Mode policy efektif saat ini (None bila policy tidak aktif)."""
        if not isinstance(self.execution_policy, Mapping):
            return None
        value = self.execution_policy.get("effective_mode")
        return str(value) if value else None

    @property
    def requested_mode(self) -> Optional[str]:
        """Mode policy yang diminta user/metadata (None bila tidak aktif)."""
        if not isinstance(self.execution_policy, Mapping):
            return None
        value = self.execution_policy.get("requested_mode")
        return str(value) if value else None

    def request_policy_escalation(
        self,
        reason: str,
        target_mode: Optional[str] = None,
    ) -> Any:
        """Minta escalation policy kepada pemanggil (mekanisme, bukan rule).

        Orkestrator TIDAK memutuskan escalation dan TIDAK membaca keyword task:
        ia hanya menyediakan jalur agar keputusan Agent/LLM (atau pemanggil)
        dapat MENAIKKAN mode. Bila pemanggil tidak menyediakan `policy_escalator`
        atau policy tidak aktif, hasilnya None (no-op; loop tidak terpengaruh).

        Args:
            reason: alasan escalation (wajib non-kosong).
            target_mode: mode tujuan opsional (default: satu tingkat di atas).

        Returns:
            Hasil dari escalator pemanggil (mis. state policy terbaru), atau
            None bila mekanisme tidak tersedia.
        """
        callback = self.policy_escalator
        if callback is None:
            return None
        result = callback(reason, target_mode)
        # Segarkan snapshot policy lokal agar informasi yang dipegang
        # orchestrator (effective_mode) mengikuti escalation terbaru. Ini
        # murni metadata: TIDAK mengubah keputusan loop.
        try:
            to_dict = getattr(result, "to_dict", None)
            if callable(to_dict):
                self.execution_policy = dict(to_dict())
        except Exception:  # noqa: BLE001 - metadata tidak boleh menggagalkan task
            pass
        return result

    def _policy_event_fields(self) -> Dict[str, Any]:
        """Field policy untuk event (kosong bila policy tidak aktif).

        Additive & aman: hanya menambahkan kunci bila policy aktif, sehingga
        payload/event lama TIDAK berubah bentuknya. Nilai murni metadata.
        """
        if not isinstance(self.execution_policy, Mapping):
            return {}
        fields: Dict[str, Any] = {}
        for key in ("requested_mode", "effective_mode"):
            value = self.execution_policy.get(key)
            if value:
                fields[key] = str(value)
        escalated = self.execution_policy.get("escalated")
        if escalated is not None:
            fields["policy_escalated"] = bool(escalated)
        return fields

    # ------------------------------------------------------------------ #
    # Cooperative cancellation (safe boundary)
    # ------------------------------------------------------------------ #
    def _cancel_requested(self) -> bool:
        """True bila pembatalan (user stop) sudah diminta.

        Dibaca pada SAFE BOUNDARY saja (sebelum memanggil LLM lagi / sebelum
        tool call berikutnya). Tidak memaksa menghentikan operasi yang sedang
        blocking; operasi tersebut diselesaikan dulu lalu loop berhenti.
        """
        token = self.cancel_token
        return token is not None and token.is_cancelled()

    def _cancel_reason(self) -> str:
        """Alasan pembatalan (fallback generik) untuk pesan status."""
        token = self.cancel_token
        reason = getattr(token, "reason", None) if token is not None else None
        return reason or "Task dibatalkan (user stop)."

    # ------------------------------------------------------------------ #
    # History helpers
    # ------------------------------------------------------------------ #
    def _build_messages(
        self,
        task: str,
        history: List[Message],
        user_parts: Optional[List[Dict[str, Any]]] = None,
    ) -> List[Message]:
        """Bangun daftar pesan untuk LLM: system + task + history.

        `user_parts` (opsional) = content blocks untuk pesan user awal (mis.
        image). None (default) = perilaku text-only tidak berubah.
        """
        messages: List[Message] = []
        if self.system_prompt:
            messages.append(Message(role="system", content=self.system_prompt))
        # Environment context (opsional): disisipkan sebelum task.
        environment = self._environment_context_message()
        if environment is not None:
            messages.append(environment)
        messages.append(Message(role="user", content=task, parts=user_parts))
        messages.extend(history)
        return messages

    def _brain_context_message(self, query: str = "") -> Optional[Message]:
        """Ambil context Project Intelligence sebagai system message (opsional).

        Error dari brain diisolasi: bila gagal, kembalikan None tanpa
        menggagalkan task utama.

        Project Bible TIDAK dikirim UTUH secara default: knowledge dipilih
        berdasarkan relevance terhadap `query` (task/pertanyaan) oleh
        `BibleRetriever`, lalu dibatasi token budget provider sebagai batas
        AKHIR. Bible tetap sumber kebenaran knowledge yang lengkap — retrieval
        hanya memilih subset untuk satu request (read-only).

        Bila retrieval tidak tersedia (mis. brain duck-typed tanpa akses
        terstruktur), jalur lama dipakai: `brain.get_context()` + pemotongan
        pada batas baris sesuai anggaran provider (perilaku backward
        compatible).
        """
        if self.brain is None:
            return None
        text = self._retrieve_knowledge_context(query)
        text = self._fit_knowledge_context(text)
        if not text.strip():
            return None
        return Message(role="system", content=text)

    # ------------------------------------------------------------------
    # Bible Context Lifecycle (Task 4)
    # ------------------------------------------------------------------
    # Tujuan: context Project Bible (hasil retrieval existing) tidak dikirim
    # ULANG ke provider pada round-round berikutnya selama task yang sama dan
    # selama isi Bible belum berubah. State bersifat TASK-SCOPED (instance
    # runtime), bukan cache global lintas task.
    def bible_context_state(self) -> BibleContextState:
        """State Bible context untuk scope task yang sedang berjalan."""
        state = getattr(self, "_bible_context_state", None)
        if state is None:
            state = BibleContextState()
            self._bible_context_state = state
        return state

    def begin_bible_context_scope(self, scope: str = "") -> BibleContextState:
        """Mulai scope task baru: Bible dianggap BELUM pernah dikirim.

        Dipanggil sekali di awal task (Agent continuous loop maupun legacy
        run) sehingga task lain tidak mewarisi state task sebelumnya.
        """
        state = BibleContextState(scope=scope or "")
        self._bible_context_state = state
        return state

    def invalidate_bible_context(self, reason: str = "") -> BibleContextState:
        """Tandai context Bible pada scope ini TIDAK valid lagi.

        Setelahnya retrieval existing boleh mengirim context Bible kembali
        (dipakai bila Bible berubah di tengah task / invalidation eksplisit).
        """
        return self.bible_context_state().invalidate(reason)

    def bible_context_state_dict(self) -> Dict[str, Any]:
        """Ringkasan state (observability/verifikasi), tanpa isi konteks."""
        return self.bible_context_state().to_dict()

    def _bible_sources_revision(self) -> Optional[str]:
        """Revision murah sumber Bible (nama+size+mtime tiap kategori)."""
        try:
            return bible_source_revision(resolve_bible_root(getattr(self, "brain", None)))
        except Exception:
            return None

    def _mark_bible_context_sent(
        self,
        state: BibleContextState,
        text: str,
        revision: Optional[str],
        query: str,
    ) -> bool:
        """Catat context Bible yang dikirim. False = isi identik (jangan kirim)."""
        fingerprint = fingerprint_text(text or "")
        return state.mark_injected(fingerprint, revision, query=query)

    def _bible_context_message_for_task(self, task: str = "") -> Optional[Message]:
        """Retrieval existing + lifecycle gate untuk satu task.

        Return None bila context Bible untuk task ini SUDAH dikirim dan isi
        Bible belum berubah (duplicate prevention). Retrieval tetap memakai
        mekanisme existing (_brain_context_message -> _retrieve_knowledge_context).
        """
        state = self.bible_context_state()
        revision = self._bible_sources_revision()
        if not state.needs_retrieval(revision):
            state.record_skip()
            return None
        message = self._brain_context_message(task)
        if message is None:
            return None
        if not self._mark_bible_context_sent(state, message.content, revision, task):
            # Isi identik dengan yang sudah pernah dikirim pada task ini.
            state.record_skip()
            return None
        return message

    def _refresh_bible_context(self, history: ConversationHistory, task: str = "") -> bool:
        """Cek per round (murah): sisipkan context Bible HANYA bila berubah.

        Return True bila context baru benar-benar disisipkan ke riwayat.
        """
        if history is None:
            return False
        message = self._bible_context_message_for_task(task)
        if message is None:
            return False
        try:
            history.append_system_message(message.content)
        except Exception:
            return False
        return True

    def _directive_message_text(self, text: Any) -> str:
        """Isi pesan user untuk arahan sisipan (dengan awalan kontrak)."""
        try:
            from agent_ai.core.directives import directive_message_text

            return directive_message_text(str(text or ""))
        except Exception:  # noqa: BLE001 - fallback: awalan minimal
            body = str(text or "").strip()
            if not body:
                return ""
            if body.startswith("[Arahan tambahan dari user]"):
                return body
            return f"[Arahan tambahan dari user] {body}"

    def _drain_directives(self, history: ConversationHistory) -> List[str]:
        """Sisipkan arahan user yang menunggu sebagai pesan user BARU.

        Dipanggil pada SAFE BOUNDARY (awal tiap round, SEBELUM pemanggilan LLM
        berikutnya) sehingga tool call yang sedang berjalan TIDAK dipotong:
        arahan baru terlihat oleh LLM pada round berikutnya.

        Kontrak:
            - Pesan disisipkan sebagai role "user" dengan awalan
              `[Arahan tambahan dari user]` (tanpa mengubah pesan user awal).
            - Arahan yang diambil TIDAK dikembalikan lagi oleh inbox (drain).
            - Bila inbox tidak tersedia / error, tidak ada yang disisipkan
              (perilaku lama tidak berubah; kegagalan inbox tidak boleh crash).

        Returns:
            Daftar teks pesan (sudah berawalan) yang benar-benar disisipkan.
        """
        inbox = self.directive_inbox
        if inbox is None or history is None:
            return []
        task_id = self.task_id
        if not task_id:
            return []
        try:
            drain = getattr(inbox, "drain", None)
            if not callable(drain):
                return []
            pending = drain(task_id) or []
        except Exception:  # noqa: BLE001 - inbox tidak boleh crash task
            return []
        applied: List[str] = []
        for item in pending:
            text = item.get("text") if isinstance(item, dict) else getattr(item, "text", "")
            images = item.get("images") if isinstance(item, dict) else getattr(item, "images", None)
            content = self._directive_message_text(text)
            if not content:
                continue
            try:
                history.append_user_message(content, parts=images or None)
            except Exception:  # noqa: BLE001 - append tidak boleh crash
                continue
            applied.append(content)
            emit_event(
                self.event_sink,
                "user_directive_injected",
                {
                    "round": int(self._llm_round) + 1,
                    "iteration": len(applied),
                    "text": content[:200],
                },
            )
        return applied

    def _refresh_working_state_context(self, history: ConversationHistory) -> bool:
        """Sisipkan Working State sebagai system message HANYA bila berubah.

        Working State adalah pemahaman kerja internal yang menjaga konsistensi
        Agent antar round. Seperti Bible context, working state disisipkan
        sebagai system message tambahan setiap kali isinya berubah; bila
        identik dengan sisipan terakhir, di-skip agar tidak memenuhi context
        window. Tidak mengubah keputusan loop maupun completion.
        """
        if history is None:
            return False
        provider = self.working_state_provider
        if provider is None:
            return False
        try:
            text = provider()
        except Exception:  # noqa: BLE001 - provider error tidak boleh crash
            return False
        if not text:
            return False
        # Hindari duplikat: bila isi sama persis dengan yang sudah dikirim
        # sebelumnya, tidak perlu disisipkan ulang.
        if text == getattr(self, "_last_working_state_text", None):
            return False
        try:
            history.append_system_message(text)
        except Exception:  # noqa: BLE001 - append history tidak boleh crash
            return False
        self._last_working_state_text = text
        return True

    def _knowledge_budget_tokens(self) -> Optional[int]:
        """Anggaran token konteks pengetahuan dari provider (bila dilaporkan)."""
        getter = getattr(self.provider, "knowledge_budget_tokens", None)
        if getter is None:
            return None
        try:
            tokens = getter()
        except Exception:  # noqa: BLE001 - hint provider tidak boleh menggagalkan task
            return None
        if not tokens or int(tokens) <= 0:
            return None
        return int(tokens)

    def _knowledge_budget_chars(self) -> Optional[int]:
        """Anggaran karakter untuk konteks pengetahuan (dari provider).

        Memakai anggaran PROVIDER apa adanya (`_knowledge_budget_tokens`), TANPA
        batas tambahan: jalur ini adalah FALLBACK saat retrieval terstruktur
        tidak tersedia, dan kontraknya adalah "kirim konteks apa adanya bila
        provider tidak melaporkan anggaran".

        Returns:
            Anggaran karakter, atau None bila anggaran tidak diketahui
            (context window tidak diketahui -> tanpa pemotongan).
        """
        tokens = self._knowledge_budget_tokens()
        if tokens is None:
            return None
        return tokens * _KNOWLEDGE_CHARS_PER_TOKEN

    def _retrieve_knowledge_context(self, query: str = "") -> str:
        """Context pengetahuan berbasis RELEVANCE (Bible retrieval).

        Alur: query -> BibleRetriever (relevance + ranking + fallback) ->
        token budget. Fallback ke jalur lama (`brain.get_context()`) bila
        retrieval tidak tersedia, supaya brain tanpa akses terstruktur tetap
        bekerja seperti sebelumnya.

        Observability: metadatanya diemit lewat event sink yang sudah ada
        (`bible_retrieval`) TANPA isi Bible dan tanpa secret.
        """
        try:
            from agent_ai.projects.retrieval import BibleRetriever

            retriever = BibleRetriever(self.brain)
            result = retriever.retrieve(
                query, budget_tokens=self._knowledge_context_budget_tokens()
            )
            if result is not None:
                emit_event(self.event_sink, "bible_retrieval", result.to_metadata())
                return result.text
        except Exception:  # noqa: BLE001 - retrieval error -> fallback jalur lama
            pass
        # Fallback (perilaku lama): seluruh context dari facade, lalu dipotong
        # oleh `_fit_knowledge_context` bila provider melaporkan anggaran.
        try:
            ctx = self.brain.get_context()
        except Exception:  # noqa: BLE001 - context error tidak boleh menggagalkan task
            return ""
        return getattr(ctx, "text", "") or ""

    def _fit_knowledge_context(self, text: str) -> str:
        """Potong konteks pengetahuan agar muat pada context window provider.

        Pemotongan dilakukan pada BATAS BARIS sehingga struktur heading/kategori
        Bible tetap utuh (bagian awal — architecture, ui, dst. — yang paling
        penting dipertahankan), lalu diberi penanda singkat. Bila provider tidak
        melaporkan anggaran, teks dikembalikan APA ADANYA (perilaku lama).
        """
        budget = self._knowledge_budget_chars()
        if budget is None or len(text) <= budget:
            return text
        cut = text.rfind("\n", 0, budget)
        if cut <= 0:
            cut = budget
        return (
            text[:cut].rstrip()
            + "\n- (konteks pengetahuan dipotong otomatis agar muat pada context "
            "window provider)"
        )

    def _environment_context_message(self) -> Optional[Message]:
        """Environment Context (project-local) sebagai system message (opsional).

        Teks berasal dari `<root>/.aether/ENVIRONMENT.md` yang sudah disiapkan
        pemanggil (AgentRuntime). Bila kosong/tidak diisi, kembalikan None tanpa
        efek samping. Tidak menulis file di sini.
        """
        text = (self.environment_context or "").strip()
        if not text:
            return None
        return Message(role="system", content=text)

    # ------------------------------------------------------------------ #
    # Runtime context compaction (hemat token tanpa kehilangan memori)
    # ------------------------------------------------------------------ #
    def _context_budget_decision(self) -> Tuple[Optional[int], str]:
        """Anggaran token pesan + SUMBER keputusan (untuk observability).

        Prioritas (memakai mekanisme yang SUDAH ada, tanpa angka liar):
            1. Override eksplisit `context_budget_tokens` -> source "explicit".
            2. Anggaran yang dilaporkan provider (`knowledge_budget_tokens()`),
               sehingga mengikuti context window provider yang terbatas ->
               source "provider".
            3. Budget konteks yang sudah ada di config
               (`settings.context.max_tokens`) -> source "config".

        Source "none" = anggaran tidak diketahui (tanpa batas -> perilaku lama:
        riwayat dikirim apa adanya).

        Returns:
            (budget, source) -- budget None bila tidak diketahui.
        """
        explicit = self.context_budget_tokens
        if explicit is not None:
            value = int(explicit)
            return (value, "explicit") if value > 0 else (None, "none")
        provider_budget = self._knowledge_budget_tokens()
        if provider_budget is not None:
            return (provider_budget, "provider")
        try:
            from agent_ai.config.settings import settings

            value = int(getattr(settings.context, "max_tokens", 0) or 0)
        except Exception:  # noqa: BLE001 - budget opsional, jangan gagalkan task
            return (None, "none")
        return (value, "config") if value > 0 else (None, "none")

    def _context_budget_tokens(self) -> Optional[int]:
        """Anggaran token untuk daftar pesan (system + task + history).

        Lihat `_context_budget_decision()` untuk prioritas + sumber anggaran.

        Returns:
            Anggaran token pesan, atau None bila tidak diketahui (tanpa batas ->
            perilaku lama: riwayat dikirim apa adanya).
        """
        return self._context_budget_decision()[0]

    def _knowledge_context_budget_tokens(self) -> Optional[int]:
        """Anggaran untuk KONTEKS PENGETAHUAN (Project Bible / retrieval).

        Terpisah dari anggaran PERCAKAPAN: context window provider adalah
        anggaran untuk seluruh percakapan, sehingga konteks pengetahuan harus
        dibatasi pada porsi kecil dari padanya (kalau tidak, Bible dapat
        menghabiskan hampir seluruh anggaran dan jendela kerja Agent kosong).

        Batas diambil dari config yang SUDAH ada
        (`settings.context.knowledge_max_tokens`); bila 0 -> tanpa batas
        tambahan (perilaku lama: memakai anggaran provider/config apa adanya).

        Returns:
            Anggaran token konteks pengetahuan, atau None bila tidak diketahui.
        """
        provider_budget = self._knowledge_budget_tokens()
        try:
            from agent_ai.config.settings import settings

            cap = int(getattr(settings.context, "knowledge_max_tokens", 0) or 0)
            share = float(getattr(settings.context, "knowledge_share", 0.0) or 0.0)
        except Exception:  # noqa: BLE001 - cap opsional, jangan gagalkan task
            return provider_budget
        # Porsi anggaran percakapan: blok pengetahuan STATIS tidak boleh
        # menggerus jendela kerja Agent. Dihitung dari anggaran percakapan yang
        # sama dengan yang dipakai daftar pesan, sehingga menyesuaikan diri
        # terhadap budget provider (bukan angka tetap).
        share_cap = 0
        if share > 0:
            conversation = self._context_budget_tokens()
            if conversation:
                share_cap = int(int(conversation) * share)
        caps = [value for value in (cap, share_cap) if value > 0]
        if not caps:
            return provider_budget
        effective = min(caps)
        if provider_budget is None:
            return effective
        return min(int(provider_budget), effective)

    def _tool_definitions_tokens(self, tools: List[ToolDefinition]) -> int:
        """Estimasi token definisi tool (dikirim pada request yang sama).

        Definisi tool ikut memakan context window, jadi diperhitungkan sebagai
        overhead saat menentukan kompilasi pesan. Estimasi kasar (len/4),
        konsisten dengan estimator konteks yang sudah ada.
        """
        total = 0
        for tool in tools or []:
            try:
                payload = json.dumps(tool.to_dict(), ensure_ascii=False, default=str)
            except Exception:  # noqa: BLE001 - estimasi tidak boleh gagalkan task
                payload = getattr(tool, "name", "") or ""
            total += max(1, len(payload) // _KNOWLEDGE_CHARS_PER_TOKEN)
        return total

    def _context_token_composition(
        self,
        messages: List[Any],
        tools: List[ToolDefinition],
    ) -> Dict[str, Any]:
        """Komposisi PERKIRAAN token pesan yang AKAN dikirim ke provider.

        MURNI OBSERVABILITY: hanya membaca daftar pesan, tidak mengubah urutan,
        isi, atau objek pesan apa pun. Estimator memakai penghitung yang SUDAH
        ada di project (`ConversationHistory._estimate_tokens` = len/4 + 4 per
        pesan; `_tool_definitions_tokens` untuk skema tool), jadi konsisten
        dengan keputusan anggaran yang ada.

        Nama key SENGAJA tidak memuat substring "token" agar tidak terkena
        redaksi `sanitize_payload` (pola yang sama dengan key context lain),
        sehingga angkanya tetap terbaca di activity/report.
        """
        system = 0
        user = 0
        assistant = 0
        tool_results = 0
        by_tool: Dict[str, int] = {}
        message_count = 0
        tool_result_count = 0
        for message in messages or []:
            tokens = ConversationHistory._estimate_tokens(message)
            role = getattr(message, "role", "") or ""
            message_count += 1
            if role == "system":
                system += tokens
            elif role == "assistant":
                assistant += tokens
            elif role == "tool":
                tool_results += tokens
                tool_result_count += 1
                tool_name = getattr(message, "name", None) or "unknown"
                by_tool[tool_name] = by_tool.get(tool_name, 0) + tokens
            else:
                # "user" (dan role tak dikenal) dihitung sebagai pesan user/task.
                user += tokens
        tool_schemas = int(self._tool_definitions_tokens(tools))
        return {
            "context_composition": {
                "system": int(system),
                "tool_schemas": int(tool_schemas),
                "user": int(user),
                "assistant": int(assistant),
                "tool_results": int(tool_results),
                "tool_results_by_tool": {
                    str(name): int(val) for name, val in sorted(by_tool.items())
                },
            },
            "context_composition_estimator": "heuristic_chars_div_4",
            "context_message_count": int(message_count),
            "context_tool_result_count": int(tool_result_count),
        }

    # ------------------------------------------------------------------ #
    # Akumulasi komposisi token SELAMA satu task (observability murni)
    # ------------------------------------------------------------------ #
    @staticmethod
    def _new_context_composition_accumulator() -> Dict[str, Any]:
        """Accumulator kosong untuk komposisi token satu task."""
        return {
            "system": 0,
            "tool_schemas": 0,
            "user": 0,
            "assistant": 0,
            "tool_results": 0,
            "tool_results_by_tool": {},
            "rounds": 0,
            "duplicates_shrunk": 0,
            "last": {},
        }

    @staticmethod
    def _accumulate_context_composition(
        accumulator: Dict[str, Any],
        context_stats: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Jumlahkan komposisi satu round ke accumulator task.

        MURNI pencatatan: hanya membaca `context_stats` (stats yang sama yang
        dikirim ke event `provider_request`). Angka round terakhir disimpan
        APA ADANYA di `last`. Tidak menyentuh pesan/urutan yang dikirim.
        """
        composition = (context_stats or {}).get("context_composition")
        if not isinstance(composition, dict):
            return accumulator
        for key in ("system", "tool_schemas", "user", "assistant", "tool_results"):
            try:
                accumulator[key] = int(accumulator.get(key, 0)) + int(
                    composition.get(key, 0) or 0
                )
            except Exception:  # noqa: BLE001 - pencatatan tidak boleh crash
                continue
        by_tool = composition.get("tool_results_by_tool")
        if isinstance(by_tool, dict):
            totals = accumulator.setdefault("tool_results_by_tool", {})
            for name, val in by_tool.items():
                try:
                    totals[str(name)] = int(totals.get(str(name), 0)) + int(val or 0)
                except Exception:  # noqa: BLE001
                    continue
        accumulator["rounds"] = int(accumulator.get("rounds", 0)) + 1
        try:
            shrunk = int((context_stats or {}).get("context_read_duplicates_shrunk", 0) or 0)
        except Exception:  # noqa: BLE001
            shrunk = 0
        accumulator["duplicates_shrunk"] = int(
            accumulator.get("duplicates_shrunk", 0)
        ) + shrunk
        accumulator["last"] = dict(composition)
        return accumulator

    @staticmethod
    def _context_composition_summary(accumulator: Optional[Dict[str, Any]]) -> str:
        """Ringkasan pendek komposisi token task (satu baris teks)."""
        if not isinstance(accumulator, dict) or not accumulator.get("rounds"):
            return ""
        by_tool = accumulator.get("tool_results_by_tool") or {}
        tool_parts = ", ".join(
            f"{name} {int(val)}" for name, val in sorted(by_tool.items())
        )
        tool_results = int(accumulator.get("tool_results", 0) or 0)
        if tool_parts:
            tool_results_text = f"{tool_results} ({tool_parts})"
        else:
            tool_results_text = f"{tool_results}"
        return (
            "Token composition (estimate): "
            f"system {int(accumulator.get('system', 0) or 0)}, "
            f"tool_schemas {int(accumulator.get('tool_schemas', 0) or 0)}, "
            f"user {int(accumulator.get('user', 0) or 0)}, "
            f"assistant {int(accumulator.get('assistant', 0) or 0)}, "
            f"tool_results {tool_results_text}, "
            f"rounds {int(accumulator.get('rounds', 0) or 0)}, "
            f"duplicates_shrunk total {int(accumulator.get('duplicates_shrunk', 0) or 0)}"
        )

    def _compile_context_messages(
        self,
        history: ConversationHistory,
        tools: List[ToolDefinition],
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """Kompilasi pesan ke format provider DENGAN runtime context compaction.

        Bila anggaran token diketahui, riwayat yang panjang dipadatkan secara
        DETERMINISTIK (tanpa LLM) sehingga request tidak lagi membawa seluruh
        riwayat mentah setiap round. Task pendek (muat budget) dikembalikan APA
        ADANYA -> perilaku lama tidak berubah. Detail yang dipadatkan dapat
        diambil ulang oleh Agent lewat tool yang sudah ada.

        Returns:
            (messages, stats) -- messages siap kirim; stats ringkas (untuk
            observability/verifikasi, tanpa isi konten) bila anggaran diketahui.
        """
        # Global conversation compaction switch (`data/settings.json` ->
        # compression.enabled). Default ON (backward compatible). Saat OFF,
        # kirim riwayat PENUH (dalam bentuk normal yang tersedia sebelum
        # compaction) ke provider: SELURUH jalur compaction/pemangkasan
        # conversation di-bypass. Ini konsisten dengan jalur budget=None.
        from agent_ai.config.settings import compression_enabled
        if not compression_enabled():
            # Dedup read_file rentang TETAP jalan walau compression mati:
            # hanya duplikat rentang yang sudah tercakup bacaan sebelumnya
            # yang disusutkan jadi stub pendek; history asli tidak disentuh.
            dup_stats: Dict[str, int] = {}
            compiled = self._shrink_duplicate_read_file_spans(
                history.messages, stats=dup_stats
            )
            composition = self._context_token_composition(compiled, tools)
            composition.update({key: int(val) for key, val in dup_stats.items()})
            return [message.to_provider_dict() for message in compiled], composition

        budget, budget_source = self._context_budget_decision()
        if budget is None:
            # Sama seperti compression OFF: dedup read_file tetap jalan.
            dup_stats = {}
            compiled = self._shrink_duplicate_read_file_spans(
                history.messages, stats=dup_stats
            )
            composition = self._context_token_composition(compiled, tools)
            composition.update({key: int(val) for key, val in dup_stats.items()})
            return [message.to_provider_dict() for message in compiled], composition

        overhead = self._tool_definitions_tokens(tools)
        before = history.estimate_tokens()
        original = history.messages
        # `comp_stats` = KOMPOSISI keputusan anggaran (observability):
        # berapa token kepala yang selalu utuh vs sisa jendela kerja, dan
        # berapa pesan jendela yang dipadatkan/dibuang.
        comp_stats: Dict[str, int] = {}
        compiled = history.compile_compacted_messages(
            budget, overhead_tokens=overhead, stats=comp_stats
        )
        # Susutkan duplikat read_file di SALINAN compiled: beberapa bacaan
        # identik (path + rentang sama, atau outline gate yang sama) hanya
        # menyisakan yang PALING BARU utuh; yang lama jadi stub pendek yang
        # menyebut basi/duplikat. Riwayat asli TIDAK diubah.
        dup_stats: Dict[str, int] = {}
        compiled = self._shrink_duplicate_read_file_spans(compiled, stats=dup_stats)
        # Selaraskan cache retrieval dengan ISI konteks yang benar-benar dikirim
        # ke LLM. Tanpa ini, dedup read/search bisa mengklaim sumber "sudah
        # tersedia" padahal detailnya baru saja dibuang oleh compaction
        # (false positive) sehingga Agent tidak pernah menerima isi yang
        # dibutuhkannya. Ini murni sinkronisasi state: TIDAK mengubah peran tool
        # dedup dan TIDAK menggantikan keputusan LLM.
        span_stats: Dict[str, int] = {}
        self._sync_retrieval_cache(history, compiled, stats=span_stats)
        after = history.estimate_messages_tokens(compiled)
        tool_stats = ConversationHistory.tool_compaction_stats(original, compiled)
        # Nama key SENGAJA tidak memuat substring kredensial (mis. "token") agar
        # tidak terkena redaksi `sanitize_payload` (pola yang sama dipakai
        # `projects/retrieval.py`), sehingga angka anggaran tetap terbaca di log.
        stats: Dict[str, Any] = {
            "context_budget": int(budget),
            "context_budget_source": str(budget_source),
            "context_overhead": int(overhead),
            "context_before": int(before),
            "context_after": int(after),
            "context_compacted": after < before,
            # Ringkasan compaction hasil tool (tanpa isi konten): berapa tool
            # result yang dipadatkan struktur + karakter yang dihemat.
            "context_tool_results": int(tool_stats["tool_results"]),
            "context_tool_compacted": int(tool_stats["tool_compacted"]),
            "context_tool_raw_chars": int(tool_stats["tool_raw_chars"]),
            "context_tool_compacted_chars": int(tool_stats["tool_compacted_chars"]),
        }
        # Komposisi anggaran (kepala vs jendela kerja) + sinkronisasi cache
        # retrieval. Semua angka, tanpa isi konten.
        stats.update({key: int(val) for key, val in comp_stats.items()})
        stats.update({key: int(val) for key, val in span_stats.items()})
        stats.update({key: int(val) for key, val in dup_stats.items()})
        # Komposisi PERKIRAAN token pesan yang benar-benar dikirim round ini
        # (observability murni; tidak mengubah pesan/urutan). Mencakup jumlah
        # pesan, jumlah tool result, dan berapa yang disusutkan dedup read_file
        # (key `context_read_duplicates_shrunk` sudah ada di dup_stats).
        stats.update(self._context_token_composition(compiled, tools))
        return [message.to_provider_dict() for message in compiled], stats

    # ------------------------------------------------------------------ #
    # Identitas retrieval (observability: deteksi repeat)
    # ------------------------------------------------------------------ #
    @staticmethod
    def _retrieval_identity(
        tool_name: str, arguments: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Identitas satu retrieval untuk deteksi repeat (OBSERVABILITY SAJA).

        Hanya tool retrieval yang diamati (`read_file`, `search_code`); tool lain
        mengembalikan None. Hasilnya TIDAK dipakai untuk mengubah perilaku
        eksekusi/dedup — murni untuk mengemit event `retrieval_repeat`.

        Args:
            tool_name: nama tool yang dieksekusi.
            arguments: argumen tool call (apa adanya dari LLM).

        Returns:
            Dict berisi `path`, `range`, `mode`, `force` — atau None bila tool
            ini bukan tool retrieval yang diamati / argumen tidak lengkap.
        """
        if tool_name == "read_file":
            path = arguments.get("path")
            if not path:
                return None
            symbol = arguments.get("symbol")
            start = arguments.get("start_line")
            end = arguments.get("end_line")
            if symbol:
                rng = str(symbol)
            elif start is None and end is None:
                rng = "full"
            else:
                rng = "{}-{}".format(
                    "start" if start is None else start,
                    "end" if end is None else end,
                )
            return {
                "path": str(path),
                "range": rng,
                "mode": str(arguments.get("mode") or "default"),
                "force": bool(arguments.get("force", False)),
            }
        if tool_name == "search_code":
            query = arguments.get("query")
            if query is None:
                return None
            return {
                "path": str(arguments.get("path") or "."),
                "range": str(query),
                "mode": "search",
                "force": False,
            }
        return None

    # ------------------------------------------------------------------ #
    # Sinkronisasi cache retrieval <-> konteks (runtime compaction)
    # ------------------------------------------------------------------ #
    @staticmethod
    def _read_stub_path(content: Optional[str]) -> Optional[str]:
        """Path sebuah hasil read_file yang isinya DI-STUB gate (content_stub).

        Stub gate (`content_stub: True`) mengganti isi file besar dengan outline,
        sehingga isi MENTAH-nya TIDAK ada di konteks. Path-nya tetap dikembalikan
        agar `_sync_retrieval_cache` dapat MENGHAPUS klaim "rentang tersedia"
        untuk path itu: pembacaan rentang baris berikutnya harus mengirim teks
        PERSIS (bukan stub `already_available` palsu).
        """
        if not content:
            return None
        try:
            data = json.loads(content)
        except (ValueError, TypeError):
            return None
        if not isinstance(data, dict) or not data.get("content_stub"):
            return None
        path = data.get("path")
        return str(path) if path else None

    @staticmethod
    def _read_result_span(content: Optional[str]) -> Optional[Tuple[str, int, int]]:
        """Ekstrak (path, start, end) dari hasil read_file yang MEMUAT isi.

        Hanya hasil yang benar-benar membawa `content` (read nyata) yang
        dihitung; stub `already_available`, hasil `mode='structure'`, dan error
        tidak membawa isi sehingga dilewati (isinya diwakili hasil read nyata
        yang mendahuluinya). Mengembalikan None bila bukan hasil read berisi.
        """
        if not content:
            return None
        try:
            data = json.loads(content)
        except (ValueError, TypeError):
            return None
        if not isinstance(data, dict) or "content" not in data:
            return None
        path = data.get("path")
        if not path:
            return None
        total = data.get("total_lines")
        start = data.get("start_line")
        end = data.get("end_line")
        if start is None and end is None:
            if isinstance(total, int) and total > 0:
                start, end = 1, total
            else:
                return None
        else:
            start = 1 if start is None else int(start)
            if end is None:
                if isinstance(total, int) and total > 0:
                    end = total
                else:
                    return None
            else:
                end = int(end)
        if start < 1 or end < start:
            return None
        return (str(path), start, end)

    @staticmethod
    def _read_content_identity(
        content: Optional[str],
    ) -> Optional[Tuple[Tuple[Any, ...], str, str]]:
        """Identitas bacaan read_file BERISI untuk penyusutan duplikat.

        Returns:
            ((kind, path, ...), digest, label) atau None bila pesan bukan
            bacaan berisi. Stub `already_available` (tanpa `content`) dan
            payload error/listing TIDAK dianggap bacaan isi.

            - kind "full": identitas (path) saja -> ("full", path) untuk
              bacaan UTUH (start_line 1/kosong DAN end_line == total_lines
              atau kosong). Rentang TIDAK ikut kunci, sehingga bacaan utuh
              lama 1-766 tetap satu identitas dengan bacaan utuh baru 1-780
              sesudah file berubah jumlah barisnya (yang lama disusutkan
              sebagai basi).
            - kind "span": identitas (path, start_line, end_line) untuk
              bacaan rentang SEBAGIAN (`content` ada). Rentang beririsan
              sebagian tetap tidak pernah menyusutkan satu sama lain.
            - kind "outline": identitas (path) saja -> ("outline", path) untuk
              outline hasil gate (content_stub + outline) atau
              mode='structure'. `content_hash` hanya menjadi DIGEST pembanding
              (bukan bagian kunci), sehingga outline file yang berubah tetap
              menyusutkan outline lama.

            digest = `content_hash` bila ada, kalau tidak sha1 dari isi.
        """
        if not content:
            return None
        try:
            data = json.loads(content)
        except (ValueError, TypeError):
            return None
        if not isinstance(data, dict):
            return None
        path = data.get("path")
        if not path:
            return None
        path = str(path)
        explicit_hash = data.get("content_hash")
        explicit_hash = str(explicit_hash) if explicit_hash else None

        # --- bacaan rentang berisi ---------------------------------------- #
        raw_content = data.get("content")
        if isinstance(raw_content, str) and not data.get("content_stub"):
            total = data.get("total_lines")
            start = data.get("start_line")
            end = data.get("end_line")
            if start is None and end is None:
                if isinstance(total, int) and total > 0:
                    start, end = 1, total
                else:
                    return None
            else:
                start = 1 if start is None else start
                if end is None:
                    if isinstance(total, int) and total > 0:
                        end = total
                    else:
                        return None
            try:
                start_i, end_i = int(start), int(end)
            except (TypeError, ValueError):
                return None
            if start_i < 1 or end_i < start_i:
                return None
            digest = explicit_hash or hashlib.sha1(
                raw_content.encode("utf-8", errors="replace")
            ).hexdigest()
            # Bacaan UTUH: start 1 (atau kosong) dan end == total_lines (atau
            # kosong). Rentang TIDAK ikut kunci agar bacaan utuh lama (mis.
            # 1-766) tetap satu identitas dengan bacaan utuh baru (1-780)
            # setelah file berubah jumlah barisnya.
            raw_start = data.get("start_line")
            raw_end = data.get("end_line")
            full_start = raw_start is None or start_i == 1
            full_end = raw_end is None or (
                isinstance(total, int) and total > 0 and end_i == total
            )
            if full_start and full_end:
                return (("full", path), digest, f"baris {start_i}-{end_i}")
            label = f"baris {start_i}-{end_i}"
            return (("span", path, start_i, end_i), digest, label)

        # --- outline (gate stub berulang / mode='structure') --------------- #
        outline = data.get("outline")
        if isinstance(outline, str) and outline and not (
            data.get("already_available") or data.get("already_read")
        ):
            digest = explicit_hash or hashlib.sha1(
                outline.encode("utf-8", errors="replace")
            ).hexdigest()
            # content_hash hanya DIGEST pembanding, bukan bagian kunci: outline
            # file yang berubah tetap menyusutkan outline lama (basi).
            return (("outline", path), digest, "outline")

        return None

    @staticmethod
    def _read_content_span(
        content: Optional[str],
    ) -> Optional[Tuple[str, int, int, str]]:
        """Ekstrak (path, start, end, raw_content) dari bacaan read_file BERISI.

        Dipakai dedup rentang (containment): untuk membandingkan isi bacaan
        baru terhadap potongan isi bacaan lama yang menutupi rentangnya.
        Mengembalikan None untuk outline, stub `already_available`, error, dsb.
        """
        if not content:
            return None
        try:
            data = json.loads(content)
        except (ValueError, TypeError):
            return None
        if not isinstance(data, dict) or data.get("content_stub"):
            return None
        raw = data.get("content")
        if not isinstance(raw, str):
            return None
        path = data.get("path")
        if not path:
            return None
        total = data.get("total_lines")
        start = data.get("start_line")
        end = data.get("end_line")
        if start is None and end is None:
            if isinstance(total, int) and total > 0:
                start, end = 1, total
            else:
                return None
        else:
            start = 1 if start is None else start
            if end is None:
                if isinstance(total, int) and total > 0:
                    end = total
                else:
                    return None
        try:
            start_i, end_i = int(start), int(end)
        except (TypeError, ValueError):
            return None
        if start_i < 1 or end_i < start_i:
            return None
        return (str(path), start_i, end_i, raw)

    def _shrink_duplicate_read_file_spans(
        self,
        compiled: List[Any],
        stats: Optional[Dict[str, int]] = None,
    ) -> List[Any]:
        """Susutkan duplikat hasil read_file di SALINAN compiled (history utuh).

        Dua tahap, keduanya hanya bekerja di SALINAN `compiled`:

        1. Kunci identitas SAMA (lihat `_read_content_identity`): path + rentang
           identik / bacaan utuh / outline. Yang PALING BARU dipertahankan
           utuh, yang lama jadi stub pendek (duplikat bila digest sama, basi
           bila digest berbeda).
        2. Containment RENTANG: bacaan isi yang rentangnya sudah TERCakup
           bacaan isi SEBELUMNYA di konteks yang sama (mis. baca 1-853 lalu
           90-600 dan 600-853) dan isinya sama persis dengan potongan bacaan
           lama itu diganti stub pendek yang menyebut path + rentangnya sudah
           tersedia di atas. Bacaan pertama TETAP utuh. Bila isinya berbeda
           (file berubah / habis diedit) bacaan berikutnya TIDAK di-dedup.
           Tumpang tindih sebagian (ada baris baru di luar rentang lama) tidak
           pernah disusutkan. Outline tidak pernah menutupi bacaan isi dan
           sebaliknya. Pesan TIDAK dihapus; role, name, tool_call_id, dan
           pesan assistant tool_calls pasangannya tidak disentuh.
        """
        if stats is not None:
            stats["context_read_duplicates_shrunk"] = 0
        items: List[Tuple[int, Tuple[Any, ...], str, str]] = []
        for index, message in enumerate(compiled):
            if getattr(message, "role", None) != "tool":
                continue
            if (getattr(message, "name", None) or "") != "read_file":
                continue
            parsed = self._read_content_identity(message.content)
            if parsed is None:
                continue
            key, digest, label = parsed
            items.append((index, key, digest, label))
        latest_by_key: Dict[Tuple[Any, ...], int] = {}
        for index, key, _digest, _label in items:
            latest_by_key[key] = index
        result = list(compiled)
        shrunk = 0
        stubbed: set = set()
        # --- tahap 1: identitas persis sama ------------------------------- #
        for index, key, digest, label in items:
            latest_index = latest_by_key[key]
            if index == latest_index:
                continue
            latest_digest = next(
                d for i, k, d, _l in items if i == latest_index
            )
            path = key[1]
            if digest != latest_digest:
                reason = (
                    f"versi lama sudah basi karena file berubah "
                    f"(digest {digest[:12]} != {latest_digest[:12]})"
                )
            else:
                reason = "duplikat dari bacaan terbaru (isi sama)"
            stub = (
                f"[read_file duplikat] '{path}' {label}: isi digantikan "
                f"bacaan terbaru yang utuh di konteks; {reason}."
            )
            result[index] = replace(result[index], content=stub)
            stubbed.add(index)
            shrunk += 1
        # --- tahap 2: rentang tercakup bacaan isi sebelumnya -------------- #
        spans: List[Tuple[int, str, int, int, str]] = []
        for index, key, _digest, _label in items:
            if index in stubbed:
                continue
            if key[0] not in ("full", "span"):
                continue
            parsed_span = self._read_content_span(result[index].content)
            if parsed_span is None:
                continue
            path, start_i, end_i, raw = parsed_span
            spans.append((index, path, start_i, end_i, raw))
        for pos, (index, path, start_i, end_i, raw) in enumerate(spans):
            cover = None
            for prev in spans[:pos]:
                prev_index, prev_path, prev_start, prev_end, _prev_raw = prev
                if prev_index in stubbed or prev_path != path:
                    continue
                if prev_start <= start_i and end_i <= prev_end:
                    if prev_start == start_i and prev_end == end_i:
                        # Rentang identik sudah ditangani tahap 1.
                        continue
                    cover = prev
                    break
            if cover is None:
                continue
            prev_index, _p, prev_start, prev_end, prev_raw = cover
            prev_lines = prev_raw.split("\n")
            lo = start_i - prev_start
            hi = end_i - prev_start + 1
            if lo < 0 or hi > len(prev_lines):
                # Isi bacaan lama tidak mencakup seluruh rentang -> jangan dedup.
                continue
            expected = "\n".join(prev_lines[lo:hi])
            if expected != raw:
                # Isi berbeda (file berubah sesudah bacaan pertama) -> biarkan.
                continue
            stub = (
                f"[read_file duplikat] '{path}' baris {start_i}-{end_i}: "
                f"rentang ini sudah tersedia di bacaan di atas "
                f"(baris {prev_start}-{prev_end}); isi tidak dikirim ulang."
            )
            result[index] = replace(result[index], content=stub)
            stubbed.add(index)
            shrunk += 1
        if stats is not None:
            stats["context_read_duplicates_shrunk"] = shrunk
        return result

    @staticmethod
    def _search_result_key(content: Optional[str]) -> Optional[Tuple[str, str, int]]:
        """Ekstrak (query, path, context_lines) dari hasil search_code berisi.

        Stub `already_searched` (tanpa `matches`) dilewati. Mengembalikan None
        bila bukan hasil pencarian berisi.
        """
        if not content:
            return None
        try:
            data = json.loads(content)
        except (ValueError, TypeError):
            return None
        if not isinstance(data, dict) or "matches" not in data:
            return None
        query = data.get("query")
        if query is None:
            return None
        path = data.get("path") or "."
        try:
            context_lines = int(data.get("context_lines", 0) or 0)
        except (TypeError, ValueError):
            context_lines = 0
        return (str(query), str(path), context_lines)

    @staticmethod
    def _listing_result_key(content: Optional[str]) -> Optional[Tuple[str, int]]:
        """Ekstrak (path, max_entries) dari hasil list_files berisi.

        Stub `already_listed` (tanpa `entries`) dilewati. Mengembalikan None
        bila bukan hasil listing yang memuat entri.
        """
        if not content:
            return None
        try:
            data = json.loads(content)
        except (ValueError, TypeError):
            return None
        if not isinstance(data, dict) or "entries" not in data:
            return None
        path = data.get("path") or "."
        try:
            max_entries = int(data.get("max_entries", 0) or 0)
        except (TypeError, ValueError):
            max_entries = 0
        return (str(path), max_entries)

    def _sync_retrieval_cache(
        self,
        history: ConversationHistory,
        compiled: List[Any],
        stats: Optional[Dict[str, int]] = None,
    ) -> None:
        """Selaraskan cache retrieval dengan pesan yang BENAR-BENAR dikirim.

        Bila context compaction membuang detail hasil read_file/search_code dari
        konteks yang dikirim ke LLM, cache dedup HARUS berhenti mengklaim sumber
        itu "sudah tersedia": kalau tidak, LLM akan menerima stub
        `already_available`/`already_searched` untuk isi yang SEBENARNYA tidak
        lagi ada di konteksnya (false positive) dan tidak akan pernah memperoleh
        data yang dibutuhkannya.

        Sebaliknya, begitu isi dikirimkan ulang (read/search baru), tanda
        "tersedia" kembali berlaku sehingga dedup normal bekerja lagi.

        Murni sinkronisasi state cache; TIDAK mengubah peran tool, TIDAK
        menambah bound, dan TIDAK mengambil keputusan untuk LLM.
        """
        registry = getattr(self.executor, "registry", None)
        cache = getattr(registry, "read_cache", None)
        if cache is None:
            return
        if stats is not None:
            stats["context_spans_visible"] = 0
            stats["context_spans_hidden"] = 0
            stats["context_paths_visible"] = 0
            stats["context_paths_hidden"] = 0

        originals = {
            message.tool_call_id: message.content
            for message in history.messages
            if message.role == "tool" and message.tool_call_id
        }
        present_ids = {
            message.tool_call_id
            for message in compiled
            if getattr(message, "role", None) == "tool" and message.tool_call_id
        }
        compacted_ids = set()
        for message in compiled:
            if getattr(message, "role", None) != "tool" or not message.tool_call_id:
                continue
            before = originals.get(message.tool_call_id)
            if before is None:
                continue
            if (message.content or "") != (before or ""):
                compacted_ids.add(message.tool_call_id)

        originals = {
            message.tool_call_id: message.content
            for message in history.messages
            if message.role == "tool" and message.tool_call_id
        }
        present_ids = {
            message.tool_call_id
            for message in compiled
            if getattr(message, "role", None) == "tool" and message.tool_call_id
        }
        # `compacted_ids` = hasil tool yang ISI-nya dipadatkan (lossy) tetapi
        # MASIH DIKIRIM ke LLM. Ini SENGAJA dipisahkan dari `present_ids`:
        # hasil yang dipadatkan TETAAP tersedia bagi LLM (representasi
        # lokator+preview), hanya bentuknya ringkas. Ia HANYA dipakai untuk
        # observability, BUKAN untuk mematikan dedup (lihat komentar di bawah).
        compacted_ids = set()
        for message in compiled:
            if getattr(message, "role", None) != "tool" or not message.tool_call_id:
                continue
            before = originals.get(message.tool_call_id)
            if before is None:
                continue
            if (message.content or "") != (before or ""):
                compacted_ids.add(message.tool_call_id)

        # read_file: rentang yang MASIH tersedia = union span hasil read yang
        # HADIR di konteks yang benar-benar dikirim (present_ids).
        #
        # BUGFIX (oscillation read/search BERULANG): sebelumnya "tersedia"
        # mensyaratkan hasil TIDAK dipadatkan (`not in compacted_ids`). Padahal
        # `compile_compacted_messages` MEMADATKAN jendela kerja setiap round
        # ketika anggaran sempit (mempertahankan lokator+preview), sehingga
        # setiap round dedup dimatikan -> Agent membaca/mencari ULANG secara
        # fisik -> isi yang baru diterima langsung dipadatkan lagi -> berulang
        # tanpa akhir (loop `read_file`/`search_code` identik). Hasil yang
        # dipadatkan TETAP tersedia bagi LLM; bila butuh isi MENTAH, LLM dapat
        # memakai `force=true` (didokumentasikan di prompt). Karena itu dedup
        # HANYA dilepas bila hasil benar-benar DIBUANG dari konteks (tidak
        # `present`), bukan saat ia sekadar dipadatkan.
        available: Dict[str, List[Tuple[int, int]]] = {}
        seen_paths = set()
        for message in history.messages:
            if message.role != "tool" or (message.name or "") != "read_file":
                continue
            # Full-read file besar yang DI-STUB gate: isi mentahnya TIDAK ada
            # di konteks -> jangan klaim rentangnya "tersedia". Path tetap
            # masuk `seen_paths` agar sinkronisasi MENGHAPUS klaim covered
            # sehingga pembacaan rentang baris berikutnya mengirim teks PERSIS.
            stub_path = self._read_stub_path(message.content)
            if stub_path is not None:
                seen_paths.add(stub_path)
                if stats is not None:
                    stats["context_spans_hidden"] += 1
                continue
            span = self._read_result_span(message.content)
            if span is None:
                continue
            path, start, end = span
            seen_paths.add(path)
            # Zat GIZI bagi dedup: hasil ini ADA di konteks yang dikirim
            # (dipadatkan ataupun utuh). Hanya DIBUANG (evicted) = tidak visible.
            visible = message.tool_call_id in present_ids
            if visible:
                available.setdefault(path, []).append((start, end))
                if stats is not None:
                    stats["context_spans_visible"] += 1
                    if message.tool_call_id in compacted_ids:
                        stats["context_spans_compacted_kept"] = (
                            stats.get("context_spans_compacted_kept", 0) + 1
                        )
            elif stats is not None:
                # Rentang yang hasilnya benar-benar DIBUANG dari konteks ->
                # dedup untuk rentang ini dimatikan (agar LLM dapat mengambil
                # ulang isi yang memang sudah tidak ada).
                stats["context_spans_hidden"] += 1
        if stats is not None:
            stats["context_paths_visible"] = len(available)
            stats["context_paths_hidden"] = len(
                {p for p in seen_paths if p not in available}
            )
        cache.sync_from_context(available, seen_paths)

        # search_code: hasil yang sudah DIBUANG (tidak dikirim) harus dapat
        # dicari ulang; hasil yang hanya dipadatkan tetap dianggap tersedia.
        # Hanya keputusan "terakhir" per (query, path, ctx) yang dipakai, agar
        # pencarian ulang yang hasilnya masih terlihat tidak ikut dilupakan.
        latest_search_gone: Dict[Tuple[str, str, int], bool] = {}
        for message in history.messages:
            if message.role != "tool" or (message.name or "") != "search_code":
                continue
            key = self._search_result_key(message.content)
            if key is None:
                continue
            visible = message.tool_call_id in present_ids
            latest_search_gone[key] = not visible
        for (query, path, context_lines), gone in latest_search_gone.items():
            if gone:
                cache.forget_search(query, path, context_lines)

        # list_files: sama seperti search_code — hasil yang sudah DIBUANG
        # (tidak dikirim) harus dapat dijalankan ulang; hasil yang hanya
        # dipadatkan tetap dianggap tersedia.
        latest_listing_gone: Dict[Tuple[str, int], bool] = {}
        for message in history.messages:
            if message.role != "tool" or (message.name or "") != "list_files":
                continue
            key = self._listing_result_key(message.content)
            if key is None:
                continue
            latest_listing_gone[key] = message.tool_call_id not in present_ids
        for (path, max_entries), gone in latest_listing_gone.items():
            if gone:
                cache.forget_listing(path, max_entries)


    def _model_name(self) -> str:
        """Nama model aktif untuk logging. Tidak pernah secret.

        Prioritas: `options.model` (model eksplisit per-run) -> `provider.config.model`
        (model default provider, mis. config provider). Fallback ke config
        provider penting agar log `provider_request` tidak menampilkan model
        kosong ketika provider memakai model default-nya (bukan bug runtime,
        hanya akurasi logging). Tidak mengubah payload yang dikirim provider.
        """
        if self.options is not None and getattr(self.options, "model", None):
            return self.options.model
        config = getattr(self.provider, "config", None)
        model = getattr(config, "model", None)
        return model or ""

    def _provider_response_payload(self, response: LLMResponse) -> Dict[str, Any]:
        """Payload event `provider_response` untuk satu response LLM sukses.

        Menyertakan `usage` (token AKTUAL) BILA provider melaporkannya pada
        response mentah — TIDAK ada estimasi/counter token baru. Bila provider
        tidak melaporkan usage, field `usage` TIDAK disertakan sehingga UI
        menampilkan "—" (bukan angka dummy).
        """
        from agent_ai.core.response import response_usage

        payload: Dict[str, Any] = {
            "provider": response.provider or getattr(self.provider, "name", ""),
            "model": response.model or self._model_name(),
            "finish_reason": response.finish_reason.value,
            "tool_calls": len(response.tool_calls()),
        }
        # Metadata tool-call yang RELEVAN (nama tool; urutan sesuai response).
        # BOUNDED: hanya nama (string) dan dibatasi jumlahnya agar payload event
        # tidak membengkak. TIDAK memuat argumen/konten (bisa besar & sensitif);
        # ini murni observability dan tidak mengubah alur eksekusi.
        tool_names = [a.name for a in response.tool_calls() if a.name][:_MAX_RESPONSE_TOOL_NAMES]
        if tool_names:
            payload["tool_names"] = tool_names
        usage = response_usage(getattr(response, "raw", None))
        if usage:
            payload["usage"] = usage
        return payload

    @staticmethod
    def _extract_commentary(response: LLMResponse) -> str:
        """Ambil commentary natural dari response LLM (bila bermakna).

        Commentary = teks penjelasan LLM tentang pekerjaannya. BUKAN log tool
        dan BUKAN payload code/tool. Mengembalikan string kosong bila teks
        tidak bermakna (kosong / hanya whitespace / terlihat seperti dump
        code/tool payload) sehingga UI tidak menampilkan noise.
        """
        text = (response.text or "").strip()
        if not text:
            return ""
        # Abaikan teks yang jelas berupa payload code/tool (bukan commentary).
        lowered = text.lower()
        if lowered.startswith(("```", "tool_call", "function_call", "{")):
            return ""
        # Batasi panjang agar tidak membanjiri UI (commentary ringkas).
        if len(text) > 600:
            text = text[:600].rstrip() + "…"
        return text

    @staticmethod
    def _tool_target(arguments: Dict[str, Any]) -> str:
        """Ekstrak target ringkas tool dari argumen yang memang tersedia.

        Mengambil path/query/command bila ada (tanpa hardcode nama file).
        Mengembalikan string kosong bila tidak ada informasi target.
        """
        if not arguments:
            return ""
        for key in ("path", "file", "filename", "query", "command", "pattern", "target"):
            value = arguments.get(key)
            if value:
                text = str(value).strip()
                if text:
                    return text
        return ""

    @staticmethod
    def _observation_to_message(observation: AgentObservation) -> Message:
        """Ubah AgentObservation menjadi pesan untuk dikirim kembali ke LLM."""
        if observation.success:
            content = f"[tool result] {observation.content}"
        else:
            content = f"[tool error] {observation.error}"
        return Message(role="user", content=content)

    # ------------------------------------------------------------------ #
    # Reliability helpers (provider-agnostic)
    # ------------------------------------------------------------------ #
    @staticmethod
    def _action_signature(action: Any) -> str:
        """Identitas action: nama + argumen (deterministik)."""
        name = getattr(action, "name", "") or ""
        args = getattr(action, "arguments", {}) or {}
        try:
            args_repr = json.dumps(args, sort_keys=True, default=str)
        except (TypeError, ValueError):
            args_repr = str(args)
        return f"{name}:{args_repr}"

    @staticmethod
    def _observation_signature(observation: AgentObservation) -> str:
        """Ringkasan observation untuk deteksi perubahan (bukan identitas penuh)."""
        if observation.success:
            payload = str(observation.content)
        else:
            payload = f"error:{observation.error}"
        digest = hashlib.sha1(payload.encode("utf-8", "replace")).hexdigest()[:12]
        return digest

    @staticmethod
    def _observation_outcome(observation: AgentObservation) -> str:
        """Klasifikasi outcome observation (provider-agnostic)."""
        if not observation.success:
            return "execution_error"
        meta = observation.metadata or {}
        if meta.get("command_failure"):
            return "command_failure"
        return "success"

    # ------------------------------------------------------------------ #
    # Completion detection — LEGACY LOOP ONLY (use_continuous_loop=False)
    # ------------------------------------------------------------------ #
    # Blok ini HANYA dipakai jalur loop lama. Jalur continuous
    # (`run_continuous_loop`) TIDAK memanggilnya sama sekali: di sana
    # completion murni dari response LLM tanpa tool call. Heuristic di bawah
    # tidak boleh (dan tidak bisa) memutus continuous reasoning loop.
    # Penanda mutasi workspace yang dikembalikan tool tulis/ubah/hapus/pindah
    # (lihat tools/workspace.py). Dipakai generik, bukan hardcode nama tool.
    _MUTATION_MARKERS = ("written", "edited", "deleted", "moved")

    # Dipertahankan untuk kompatibilitas. Batas ini BUKAN lagi mematikan task:
    # response terpotong yang berulang tetap dipulihkan (pesan lanjut dikirim
    # ke LLM) dan TIDAK men-FAIL seluruh task.
    _MAX_TRUNCATION_RECOVERIES = 3

    # ------------------------------------------------------------------ #
    # Requirement dari teks task (deterministik, provider-agnostic).
    # Dipakai HANYA untuk memutuskan apakah bukti verifikasi diwajibkan dan
    # artifact mana yang harus terpenuhi. BUKAN semantic evaluator / planner.
    # ------------------------------------------------------------------ #
    # Kata kunci validasi dicocokkan sebagai KATA UTUH (bukan substring):
    # penyebutan "test" di dalam nama file (mis. "latest.py", "test_bug4.py")
    # atau di dalam kata lain TIDAK otomatis berarti user meminta test
    # dijalankan. Lihat `_contains_word` + `_strip_file_tokens`.
    _VALIDATION_KEYWORDS = (
        "test", "tests", "testing", "tes", "debug", "debugging", "validate",
        "validation", "validasi", "verifikasi", "verify", "lulus", "pytest",
        "unit test", "uji", "menguji", "diuji", "pengujian", "spec",
    )
    # Frasa yang MENIADAKAN kebutuhan validation (user eksplisit: jangan test).
    # DIPERTAHANKAN untuk kompatibilitas/rujukan; pencocokan runtime memakai
    # `_NO_VALIDATION_RE` (regex) yang mencakup seluruh variasi frasa eksplisit
    # seperti "tanpa menjalankan test", "jangan jalankan test",
    # "tidak perlu menjalankan test", "tanpa eksekusi test", "no run tests".
    _NO_VALIDATION_PHRASES = (
        "jangan test", "jangan debug", "jangan uji", "jangan validasi",
        "tanpa test", "tanpa debug", "tanpa uji", "tanpa verifikasi",
        "tidak perlu test", "tidak perlu debug", "tidak usah test",
        "tidak usah debug", "no test", "no tests", "no debug", "no validation",
        "skip test", "skip tests", "don't test", "dont test",
        "without test", "without tests",
    )
    # Instruksi eksplisit untuk TIDAK menjalankan test/validasi.
    # Struktur: <cue negasi> + (kata kerja opsional) + <kata kunci validasi>.
    # Menjangkau varian: "tanpa (menjalankan|jalankan|mengeksekusi|eksekusi|
    # melakukan|run) test", "jangan jalankan test", "tidak perlu menjalankan
    # test", "no run tests", "don't run tests", "without running tests", dst.
    #
    # CATATAN: kata "validasi/validation/validate" SENGAJA tidak ada di sini
    # (frasa "tanpa validasi" ambigu — bisa berarti "belum divalidasi"). Waiver
    # untuk validasi tetap dikenali lewat frasa eksplisit lama di
    # `_NO_VALIDATION_PHRASES` (mis. "jangan validasi", "tanpa verifikasi").
    _NO_VALIDATION_RE = re.compile(
        r"(?:(?:jangan|tanpa|tidak\s+perlu|tidak\s+usah|tak\s+perlu|"
        r"no|dont|don't|do\s+not|without|skip)\b)"
        r"(?:\s+(?:menjalankan|jalankan|mengeksekusi|eksekusi|melakukan|"
        r"lakukan|menjalankannya|run|running|eksekusikan))?"
        r"(?:\s+(?:semua|seluruh|the|all|any))?"
        r"\s+(?:test|tests|testing|tes|uji|pengujian|menguji|debug|debugging|"
        r"verifikasi|verify|pytest|spec)\b"
    )
    # Kata kerja "jalankan/eksekusi" (eksplisit meminta eksekusi sekarang).
    _RUN_VERBS = (
        "jalankan", "jalankanlah", "run", "execute", "eksekusi", "lakukan",
        "kerjakan", "menjalankan", "mengeksekusi",
    )
    # Konteks dokumentasi/penulisan: kata kunci validasi yang muncul di sini
    # adalah OBJEK BAHASAN dokumentasi, bukan instruksi menjalankan test.
    _DOC_CONTEXT_WORDS = (
        "dokumentasi", "documentation", "dokumentasikan", "readme", "docs",
        "panduan", "guide", "tutorial", "penjelasan", "catatan", "laporan",
        "artikel", "ringkasan", "deskripsi",
    )
    # Ekstensi script: PEMBUATAN script TIDAK otomatis berarti permintaan
    # menjalankan/memvalidasi perilakunya (audit BUG-4). Karena itu script
    # BUKAN pemicu kewajiban validasi (lihat `_SCRIPT_EXTS`).
    _SCRIPT_EXTS = (".bat", ".cmd", ".ps1", ".sh")
    # Nama tool yang MENGUBAH workspace (mutasi). Dipakai untuk membedakan
    # kegagalan operasi UTAMA (pembuatan/perubahan artifact yang diminta) dari
    # kegagalan sampingan (mis. read_file gagal pada task yang tetap berhasil).
    # Sejalan dengan `_MUTATION_MARKERS` (tools/workspace.py).
    _MUTATING_TOOL_NAMES = ("write_file", "edit_file", "delete_file", "move_file")
    # Judul section ADVISORY/NON-BINDING yang disisipkan ke teks task gabungan
    # (Living Plan / saran pendekatan / strategi verifikasi / working state /
    # context). Teks setelah judul ini TIDAK boleh menentukan kewajiban
    # validasi: hanya task ASLI user yang mengikat completion gate.
    _ADVISORY_SECTION_MARKERS = (
        "saran pendekatan",
        "strategi verifikasi",
        "living plan",
        "working state",
        "rencana berikut hanya saran",
        "percakapan konsultasi sebelumnya",
        "context",
    )
    # Perintah PENCARIAN yang exit code 1 berarti "tidak ada hasil cocok"
    # (bukan kegagalan operasi). Hanya command pencarian murni yang dianggap
    # benign; perintah test/runner lain tetap kegagalan.
    _SEARCH_COMMAND_TOKENS = (
        "findstr", "findstr.exe", "grep", "grep.exe", "egrep", "fgrep",
        "rg", "rg.exe", "select-string",
    )
    # Token file/path eksplisit pada teks task (artifact yang diminta task).
    # Token wajib dibatasi (tidak didahului/diikuti karakter kata) supaya tidak
    # menyerap bagian lain. Ekstraksi diklasifikasi confident vs ambigu oleh
    # `_task_target_files_detailed` agar frasa biasa seperti
    # "berita acara serah terima.md" TIDAK menghasilkan target palsu "terima.md".
    _TARGET_FILE_RE = re.compile(
        r"(?<![A-Za-z0-9_\-./\\])"
        r"[A-Za-z0-9_\-./\\]+\."
        r"(?:py|js|jsx|ts|tsx|html|htm|css|scss|json|md|txt|yml|yaml|toml|ini|"
        r"cfg|sh|bat|cmd|ps1|java|c|h|cpp|hpp|go|rb|php|vue|sql|xml|csv|env)"
        r"(?![A-Za-z0-9_\-])"
    )
    # Kata yang MEMPERKENALKAN nama file ("buat file x.txt", "tulis readme.md").
    # Target dianggap AMBIGU hanya bila tidak ada satu pun indikator ini dan
    # token-nya berupa kata alfabetik polos.
    _FILE_INTRO_WORDS = (
        "file", "berkas", "nama", "named", "path", "buat", "buatkan",
        "create", "write", "tulis", "tuliskan", "generate", "simpan",
        "rewrite", "ubah", "edit", "perbarui", "update", "rename",
        "pindahkan", "hapus", "delete", "remove", "modify", "append",
        "tambahkan", "tambah", "berjudul", "dengan nama", "script", "skrip",
    )
    # Konjungsi yang menandakan token berikutnya bagian dari DAFTAR nama file
    # ("buat a.html dan b.js").
    _FILE_LIST_CONJUNCTIONS = ("dan", "and", "atau", "or", "serta", "juga")
    # Fitur/aksi yang SECARA JELAS dinyatakan task kompleks (mis. "menggunakan
    # cookie/session", "redirect", "validasi credential"). Deterministik dan
    # HANYA dipakai bila kata tersebut benar-benar tertulis di task. BUKAN
    # semantic evaluator / planner baru.
    _REQUIREMENT_FEATURES = {
        "auth": ("login", "log in", "signin", "sign in", "auth",
                 "authenticate", "authentication", "autentikasi"),
        "session": ("session", "sessions", "cookie", "cookies"),
        "redirect": ("redirect", "alihkan", "arahkan"),
        "credential": ("credential", "credentials", "password", "kata sandi"),
    }
    # Ekstensi ARTIFACT source/konfigurasi yang (bila berubah) menuntut bukti
    # validasi SETELAH perubahan terakhir. Ini BUKAN classifier semantik: hanya
    # pemetaan ekstensi file yang benar-benar dilaporkan tool mutasi (metadata
    # `_is_change_observation` + argumen path step). Audit BUG-4 membuktikan
    # keyword task saja tidak cukup — perubahan coding tanpa kata "test/validasi"
    # tetap harus divalidasi.
    #
    # CATATAN (audit lanjutan BUG-4): ekstensi SCRIPT (.sh/.bat/.ps1/.cmd)
    # DENGAN SENGAJA tidak di sini. Membuat script BUKAN permintaan menjalankan
    # atau memvalidasi perilakunya, jadi pembuatannya tidak boleh memicu
    # kewajiban validasi. Lihat `_SCRIPT_EXTS`.
    _SOURCE_CONFIG_EXTS = (
        ".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue",
        ".php", ".rb", ".go", ".java", ".kt", ".kts", ".rs", ".c", ".h",
        ".cc", ".cpp", ".hpp", ".cs", ".swift", ".scala",
        ".sql", ".html", ".htm", ".css", ".scss", ".sass", ".less",
        ".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".env",
        ".xml", ".gradle", ".dockerfile",
    )
    # Operasi CRUD hanya menjadi requirement bila task memang CRUD (kata "crud"
    # atau menyebut >= 2 operasi), agar kata seperti "tambah/ubah" pada task
    # biasa tidak salah dianggap requirement.
    _CRUD_WORDS = ("create", "read", "update", "delete")
    _CRUD_FEATURES = {
        "create": ("create", "insert", "add", "tambah", "buat"),
        "read": ("read", "get", "list", "fetch", "lihat", "tampil"),
        "update": ("update", "edit", "modify", "ubah", "perbarui"),
        "delete": ("delete", "remove", "destroy", "hapus"),
    }

    @classmethod
    def _normalized_task_text(cls, task: str) -> str:
        """Teks task lowercase + token file/path DIHAPUS (untuk pencocokan).

        Tujuan: penyebutan kata kunci validasi di dalam NAMA FILE
        (mis. "jalankan tests/test_bug4.py") tidak menjadi sinyal validasi,
        sementara instruksi di luar token file tetap terbaca. Deterministik.
        """
        text = (task or "").lower()
        return cls._TARGET_FILE_RE.sub(" ", text)

    @classmethod
    def _task_waives_validation(cls, task: str) -> bool:
        """True bila user EKSPLISIT meniadakan test/validasi.

        Dipakai completion gate (BUG-4): waiver eksplisit user
        ("tanpa menjalankan test", "jangan jalankan test", "tidak perlu
        menjalankan test", "tanpa eksekusi test", "no run tests", ...)
        menonaktifkan kebutuhan validasi yang diturunkan dari perubahan source,
        sehingga agent TIDAK dipaksa menjalankan validasi yang oleh user
        dinyatakan tidak diperlukan. Deterministik (regex frasa eksplisit).
        """
        text = cls._normalized_task_text(task)
        if cls._NO_VALIDATION_RE.search(text) is not None:
            return True
        # Frasa eksplisit lama (mis. "jangan validasi", "tanpa verifikasi",
        # "tidak usah debug") tetap dihormati.
        return any(phrase in text for phrase in cls._NO_VALIDATION_PHRASES)

    @classmethod
    def _has_validation_keyword(cls, text: str) -> bool:
        """True bila ada kata kunci validasi sebagai KATA UTUH pada `text`."""
        return any(cls._contains_word(text, kw) for kw in cls._VALIDATION_KEYWORDS)

    @classmethod
    def _is_documentation_context(cls, text: str) -> bool:
        """True bila task berpusat pada dokumentasi/penulisan (bukan eksekusi).

        Pada konteks ini penyebutan "test" umumnya adalah OBJEK BAHASAN
        dokumentasi ("tulis dokumentasi yang membahas test"), bukan permintaan
        menjalankan test — kecuali ada kata kerja eksekusi eksplisit
        ("jalankan/run/execute/eksekusi/lakukan/kerjakan").
        """
        if not any(cls._contains_word(text, word) for word in cls._DOC_CONTEXT_WORDS):
            return False
        return not any(cls._contains_word(text, verb) for verb in cls._RUN_VERBS)

    @classmethod
    def _task_requires_validation(cls, task: str) -> bool:
        """True bila task eksplisit menuntut test/validasi/debug.

        Aturan (deterministik, kata utuh + konteks):
            1. User meniadakannya secara eksplisit ("tanpa menjalankan test",
               "no run tests", ...) -> False.
            2. Tidak ada kata kunci validasi (sebagai kata utuh) -> False.
            3. Task berpusat pada DOKUMENTASI/penulisan (tanpa kata kerja
               eksekusi) -> False: penyebutan "test" di sana adalah objek
               bahasan, bukan permintaan menjalankan test.
            4. Ada kata kunci validasi sebagai kata utuh (baik sebagai instruksi
               eksplisit "jalankan test"/"pastikan test lulus" maupun bukan)
               -> True.

        Token nama file DIHAPUS lebih dulu (`_normalized_task_text`), sehingga
        "test" pada "tests/test_x.py", "latest.md", atau "test.bat" TIDAK
        otomatis berarti user meminta test dijalankan. BUKAN semantic evaluator.

        Teks ADVISORY (Living Plan, "Saran pendekatan", "Strategi verifikasi",
        Working State, Context) DIBUANG lebih dulu (`_strip_advisory_sections`):
        advisory bersifat TIDAK MENGIKAT, jadi kata "test"/"validate" di sana
        TIDAK boleh membuat gate mengikat task yang aslinya read-only.
        """
        text = cls._normalized_task_text(cls._strip_advisory_sections(task))
        if cls._task_waives_validation(text):
            return False
        if not cls._has_validation_keyword(text):
            return False
        if cls._is_documentation_context(text):
            return False
        return True

    @classmethod
    def _strip_advisory_sections(cls, task: str) -> str:
        """Buang section ADVISORY/non-binding dari teks task gabungan.

        Teks task yang dikirim ke LLM adalah gabungan: task asli user + Context
        + "Saran pendekatan (advisory, tidak mengikat)" + Working State +
        "Strategi verifikasi (advisory, tidak mengikat)". Bagian advisory itu
        TIDAK MENGIKAT dan TIDAK boleh menentukan kewajiban validasi maupun
        penilaian kegagalan operasi.

        Section dikenali dari JUDUL (`# ...`) yang memuat salah satu penanda
        advisory; section berjalan sampai judul `# ` berikutnya. Bila teks
        TIDAK memuat judul advisory, teks dikembalikan apa adanya (perilaku
        lama, tanpa pemotongan).
        """
        if not task:
            return ""
        lines = str(task).splitlines()
        kept: List[str] = []
        skipping = False
        for line in lines:
            stripped = line.strip()
            is_heading = stripped.startswith("#")
            if is_heading:
                lowered = stripped.lower()
                skipping = any(
                    marker in lowered for marker in cls._ADVISORY_SECTION_MARKERS
                )
            if not skipping:
                kept.append(line)
        return "\n".join(kept)

    @classmethod
    def _search_command_benign_failure(cls, step: Any) -> bool:
        """True bila step adalah run_command PENCARIAN yang exit 1 = no match.

        `findstr`/`grep` (dan sejenisnya) mengembalikan exit code 1 ketika
        TIDAK ADA hasil cocok. Itu BUKAN kegagalan operasi. Hanya exit code 1
        yang dianggap benign, dan hanya bila command-nya memang command
        pencarian (bukan perintah test/runner). Exit code lain (2 = error
        sintaks, dsb.) tetap kegagalan.
        """
        if cls._step_tool_name(step) != "run_command":
            return False
        arguments = getattr(getattr(step, "action", None), "arguments", None) or {}
        command = str(arguments.get("command") or "").strip()
        if not command:
            return False
        lowered = command.lower()
        # Pecah command atas rangkaian shell; SEMUA segmen harus command
        # pencarian murni. `findstr x && pytest` -> BUKAN pencarian murni.
        segments = re.split(r"&&|\|\||[;|]", lowered)
        clean = [seg.strip() for seg in segments if seg.strip()]
        if not clean:
            return False
        for seg in clean:
            head = seg.split()[0].replace("\\", "/").split("/")[-1]
            if head not in cls._SEARCH_COMMAND_TOKENS:
                return False
        observation = getattr(step, "observation", None)
        content = getattr(observation, "content", None)
        if not isinstance(content, dict):
            return False
        exit_code = content.get("exit_code")
        if exit_code is None:
            exit_code = (getattr(observation, "metadata", None) or {}).get("exit_code")
        return exit_code == 1


    @classmethod
    def _task_target_files_detailed(cls, task: str) -> Dict[str, set]:
        """Ekstraksi target file task, dipisah CONFIDENT vs AMBIGU.

        Audit lanjutan BUG-4: regex lama menghasilkan target PALSU dari frasa
        biasa ("berita acara serah terima.md" -> "terima.md"), lalu target palsu
        itu dipakai untuk menolak completion. Sekarang setiap kandidat dinilai:

            - CONFIDENT bila ada indikator eksplisit bahwa itu nama file:
              ada pemisah path ("/" atau "\\"), diapit quote/backtick, memuat
              karakter khas nama file (huruf besar, digit, "_", "-"), atau kata
              pengantar file tepat sebelumnya ("buat readme.md", "tulis x.txt").
            - AMBIGU bila hanya berupa kata alfabetik polos + ekstensi di dalam
              prosa (mis. "terima.md" pada "berita acara serah terima.md").

        Target AMBIGU TIDAK dipakai sebagai satu-satunya alasan menolak
        completion (lihat `_completion_detected`). Deterministik, tanpa NLP.
        """
        text = task or ""
        confident: set = set()
        ambiguous: set = set()
        for match in cls._TARGET_FILE_RE.finditer(text):
            token = match.group(0)
            normalized = token.replace("\\", "/")
            base = normalized.split("/")[-1].strip().lower()
            if not base:
                continue
            has_separator = "/" in normalized.strip("/")
            quoted = cls._is_quoted_token(text, match.start())
            has_name_chars = any(ch.isdigit() for ch in base) or any(
                ch in base for ch in ("_", "-")
            ) or any(ch.isupper() for ch in token)
            preceded_by_intro = cls._preceded_by_file_intro(text, match.start())
            if has_separator or quoted or has_name_chars or preceded_by_intro:
                confident.add(base)
            else:
                ambiguous.add(base)
        # Bila token yang sama juga muncul confident, ia bukan ambigu lagi.
        ambiguous -= confident
        return {"confident": confident, "ambiguous": ambiguous}

    @staticmethod
    def _is_quoted_token(text: str, start: int) -> bool:
        """True bila token file tepat didahului quote/backtick."""
        if start <= 0:
            return False
        return text[start - 1] in "\"'`"

    @classmethod
    def _preceded_by_file_intro(cls, text: str, start: int) -> bool:
        """True bila tepat sebelum token ada kata pengantar nama file.

        Termasuk konjungsi daftar ("dan", "and", ",") karena itu menandakan
        token adalah bagian dari enumerasi nama file ("buat a.html dan b.js").
        """
        if start <= 0:
            return False
        prefix = text[:start].rstrip().lower()
        if not prefix:
            return False
        if prefix[-1] in (",", "&", ";"):
            return True
        for word in cls._FILE_INTRO_WORDS + cls._FILE_LIST_CONJUNCTIONS:
            if prefix.endswith(word):
                end = prefix[: -len(word)]
                if not end or not (end[-1].isalnum() or end[-1] == "_"):
                    return True
        return False

    @classmethod
    def _task_target_files(cls, task: str) -> set:
        """Nama file/path yang JELAS diminta task (hanya target confident).

        Ini daftar artifact yang benar-benar diminta task (requirement), BUKAN
        hitungan jumlah file/mutasi. Target ambigu (hasil ekstraksi dari frasa
        biasa) TIDAK dimasukkan agar tidak menolak completion secara salah.
        """
        return set(cls._task_target_files_detailed(task)["confident"])

    @staticmethod
    def _step_targets(step: Any) -> set:
        """Semua basename path dari argumen action sebuah step (bila ada)."""
        arguments = getattr(getattr(step, "action", None), "arguments", None) or {}
        targets = set()
        for key in ("path", "file", "filename", "target", "source", "destination"):
            value = arguments.get(key)
            if value:
                targets.add(str(value).replace("\\", "/").split("/")[-1].strip().lower())
        targets.discard("")
        return targets

    @staticmethod
    def _step_paths(step: Any) -> set:
        """Semua path (bukan hanya basename) dari argumen action sebuah step."""
        arguments = getattr(getattr(step, "action", None), "arguments", None) or {}
        paths = set()
        for key in ("path", "file", "filename", "target", "source", "destination"):
            value = arguments.get(key)
            if value:
                normalized = str(value).replace("\\", "/").strip().lower()
                if normalized:
                    paths.add(normalized)
        return paths

    @classmethod
    def _is_source_or_config_path(cls, path: str) -> bool:
        """True bila path menunjuk artifact source/konfigurasi (bukan data/docs).

        Deterministik dari ekstensi. Dipakai HANYA untuk menilai apakah perubahan
        nyata menuntut bukti validasi (BUG-4), BUKAN untuk menyimpulkan isi atau
        kualitas pekerjaan. Script (.sh/.bat/.ps1/.cmd) DIKECUALIKAN: membuat
        script bukan permintaan menjalankan/memvalidasi perilakunya.
        """
        normalized = str(path or "").replace("\\", "/").strip().lower()
        if not normalized:
            return False
        base = normalized.split("/")[-1]
        if base in ("dockerfile", "makefile", "cmakelists.txt", "procfile"):
            return True
        if normalized.endswith(cls._SCRIPT_EXTS):
            return False
        return normalized.endswith(cls._SOURCE_CONFIG_EXTS)

    @classmethod
    def _change_targets_source(cls, loop: AgentLoop) -> bool:
        """True bila perubahan nyata menyentuh artifact source/konfigurasi.

        Menilai dari STEP yang benar-benar menghasilkan mutasi sukses
        (`_is_change_observation`) dan path pada argumen action-nya. Bila tool
        mutasi tidak menyertakan path (jarang), dianggap perubahan relevan agar
        task coding tidak lolos gate secara diam-diam.
        """
        for step in loop.state.steps:
            observation = step.observation
            if observation is None or not cls._is_change_observation(observation):
                continue
            paths = cls._step_paths(step)
            if not paths:
                # Mutasi nyata tanpa path yang dapat dibaca -> konservatif:
                # perlakukan sebagai perubahan source/konfigurasi.
                return True
            if any(cls._is_source_or_config_path(path) for path in paths):
                return True
        return False

    @classmethod
    def _last_change_paths(cls, loop: AgentLoop) -> List[str]:
        """Path artifact yang diubah pada mutasi sukses TERAKHIR (bila ada)."""
        for step in reversed(loop.state.steps):
            observation = step.observation
            if observation is None or not cls._is_change_observation(observation):
                continue
            return sorted(cls._step_paths(step))
        return []

    @staticmethod
    def _contains_word(text: str, word: str) -> bool:
        """True bila `word` muncul sebagai kata utuh pada `text` (lowercase)."""
        return re.search(
            rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", text
        ) is not None

    @classmethod
    def _task_requirement_features(cls, task: str) -> Dict[str, tuple]:
        """Fitur/aksi yang SECARA JELAS dinyatakan task (deterministik).

        Mengembalikan mapping {nama_requirement: aliases} untuk fitur yang
        benar-benar tertulis di task. Dipakai sebagai requirement tambahan
        untuk task kompleks (mis. cookie/session, redirect, CRUD). BUKAN
        semantic evaluator: hanya pencocokan kata terbatas dari teks task.
        """
        text = (task or "").lower()
        features: Dict[str, tuple] = {}
        for name, aliases in cls._REQUIREMENT_FEATURES.items():
            if any(cls._contains_word(text, alias) for alias in aliases):
                features[name] = aliases
        crud_words = [word for word in cls._CRUD_WORDS if cls._contains_word(text, word)]
        if cls._contains_word(text, "crud") or len(crud_words) >= 2:
            for word in crud_words:
                features[f"crud_{word}"] = cls._CRUD_FEATURES[word]
        return features

    @staticmethod
    def _step_evidence(step: Any) -> str:
        """Teks bukti dari argumen action step (konten/command yang dihasilkan).

        Memakai argumen action (mis. isi file yang ditulis, command yang
        dijalankan) — bukan nama tool — sehingga bukan sekadar arti tool.
        """
        arguments = getattr(getattr(step, "action", None), "arguments", None) or {}
        parts = []
        for value in arguments.values():
            if isinstance(value, str):
                parts.append(value)
            elif value is not None:
                parts.append(str(value))
        return " ".join(parts)

    @staticmethod
    def _is_change_observation(observation: AgentObservation) -> bool:
        """True bila observation menandakan perubahan nyata (implementasi)."""
        content = observation.content
        return (
            observation.success
            and isinstance(content, dict)
            and any(marker in content for marker in AgentOrchestrator._MUTATION_MARKERS)
        )

    @staticmethod
    def _is_failure_observation(observation: Optional[AgentObservation]) -> bool:
        """True bila observation merepresentasikan error aktif.

        Mencakup tool_error (tool gagal) dan command failure (command jalan
        tetapi exit_code != 0 / timeout / gagal spawn). run_command
        "success=True" TIDAK berarti command berhasil: status sebenarnya dibaca
        dari field `outcome` yang dikembalikan tool terminal.
        """
        if observation is None:
            return False
        meta = observation.metadata or {}
        if not observation.success:
            return True
        if meta.get("tool_error") or meta.get("command_failure"):
            return True
        content = observation.content
        if isinstance(content, dict):
            if content.get("outcome") in ("command_failure", "timeout", "spawn_error"):
                return True
            if content.get("success") is False:
                return True
        return False

    @staticmethod
    def _is_validation_observation(observation: AgentObservation) -> bool:
        """True bila observation adalah eksekusi command yang sukses.

        Dipakai sebagai bukti validation/test untuk task yang menuntut "test
        lulus". Sinyal generik: hasil eksekusi membawa `exit_code` (bentuk
        output run_command) dan tidak sedang gagal. Bukan hardcode nama tool,
        dan read_file/search TIDAK dianggap validation.
        """
        if not observation.success or AgentOrchestrator._is_failure_observation(observation):
            return False
        if (observation.metadata or {}).get("exit_code") is not None:
            return True
        content = observation.content
        return isinstance(content, dict) and content.get("exit_code") is not None

    @staticmethod
    def _step_tool_name(step: Any) -> str:
        """Nama tool yang menjalankan sebuah step (lowercase, apa adanya)."""
        action = getattr(step, "action", None)
        name = getattr(action, "name", None)
        if name:
            return str(name).strip().lower()
        observation = getattr(step, "observation", None)
        meta = getattr(observation, "metadata", None) or {}
        return str(meta.get("tool") or "").strip().lower()

    @classmethod
    def _last_failure_step(cls, loop: AgentLoop) -> Optional[Any]:
        """Step terakhir yang observation-nya merupakan kegagalan aktif."""
        for step in reversed(loop.state.steps):
            observation = step.observation
            if observation is None:
                continue
            if cls._is_failure_observation(observation):
                return step
        return None

    @classmethod
    def _requested_operation_failed(cls, loop: AgentLoop) -> bool:
        """True bila operasi UTAMA yang diminta user gagal tanpa hasil pengganti.

        Audit lanjutan BUG-4: `_completion_gate` lama membolehkan DONE dengan
        alasan `no_change_applied` walau observasi terakhir adalah kegagalan,
        sehingga "gagal membuat artifact" bisa berakhir DONE. Aturan di sini
        SEMPIT dan melihat jenis tool + payload kegagalan (bukan
        `last_observation_failed` secara membabi buta):

            - Kegagalan tool MUTASI (write_file/edit_file/delete_file/move_file)
              -> pembuatan/perubahan artifact yang diminta GAGAL. Bila TIDAK ada
              perubahan yang benar-benar diterapkan (`change_applied`), hasil
              yang diminta belum tercapai -> DONE tidak boleh.
            - Kegagalan command (`run_command`) ketika user EKSPLISIT meminta
              validasi/verifikasi -> kegagalan itu tidak boleh diabaikan.

        Kegagalan tool non-mutasi (mis. read_file/search) atau kegagalan command
        yang tidak diminta user TIDAK digagalkan oleh helper ini (kegagalan
        sampingan yang tidak menghalangi hasil yang diminta).
        """
        failure_step = cls._last_failure_step(loop)
        if failure_step is None:
            return False
        tool = cls._step_tool_name(failure_step)
        evidence = cls._verification_evidence(loop)
        if tool in cls._MUTATING_TOOL_NAMES:
            # Sudah ada perubahan nyata yang diterapkan -> kegagalan mutasi lama
            # tidak menghalangi; kegagalan mutasi TERAKHIR diperiksa lewat
            # `last_observation_failed` + butuh bukti validasi setelahnya.
            return not evidence["change_applied"]
        if tool == "run_command":
            # Task TANPA perubahan (read-only/audit) yang hanya menjalankan
            # command pencarian (findstr/grep exit 1 = tidak ada hasil cocok)
            # BUKAN kegagalan operasi: `no_change_applied` harus menang atas
            # `requested_operation_failed`.
            if cls._search_command_benign_failure(failure_step):
                return False
            task = getattr(loop, "verification_task", None) or loop.state.task or ""
            if cls._task_waives_validation(task):
                return False
            # Command eksplisit diminta user (uji/validasi/verifikasi/checker)
            # DAN tidak ada bukti validasi sukses setelahnya.
            return bool(
                cls._task_requires_validation(task)
                and not evidence["validation_succeeded"]
            )
        return False

    @staticmethod
    def _verification_evidence(loop: AgentLoop) -> Dict[str, Any]:
        """Ringkasan evidence terstruktur dari step loop (deterministik).

        Reuse helper evidence yang SUDAH ADA (`_is_change_observation`,
        `_is_validation_observation`, `_is_failure_observation`) plus helper
        perubahan source/konfigurasi (`_change_targets_source`). TIDAK membuat
        semantic evaluator baru.

        BUG-4: kebutuhan validasi TIDAK lagi hanya dari keyword task. Sebuah
        task dianggap membutuhkan bukti validasi bila SALAH SATU benar:
            - task (aslinya, `verification_task`) eksplisit meminta
              test/validasi (`task_requires_validation`), ATAU
            - perubahan nyata menyentuh artifact source/konfigurasi
              (`change_targets_source`).

        Requirement "task meminta verifikasi" dinilai dari `verification_task`
        bila caller menyediakannya (mis. AgentRuntime menyerahkan task ASLI user,
        bukan teks yang sudah diberi plan/advisory); default: task loop.

        Returns:
            Dict dengan `task_requires_validation`, `task_waives_validation`,
            `change_targets_source`, `validation_required`, `change_applied`,
            `validation_after_change`, `validation_succeeded`, `validation_failed`,
            `validation_state` (succeeded | failed | not_run | not_required),
            `last_observation_failed`, dan `nudge_sent`.

        CATATAN (audit lanjutan BUG-4): dict INI sengaja TIDAK memuat hasil
        `_requested_operation_failed` agar tidak terjadi rekursi (helper itu
        memakai evidence ini). `_completion_gate` menambahkan field
        `requested_operation_failed` + `last_failure_tool` pada salinannya.
        """
        change_applied = False
        validation_after_change = False
        validation_succeeded = False
        validation_failed = False
        last: Optional[AgentObservation] = None
        for step in loop.state.steps:
            observation = step.observation
            if observation is None:
                continue
            last = observation
            if AgentOrchestrator._is_change_observation(observation):
                change_applied = True
                # Bukti validation harus terjadi SETELAH perubahan terakhir.
                validation_after_change = False
                # Kegagalan validasi lama juga tidak berlaku untuk perubahan
                # terbaru; status akan dinilai ulang dari step setelah ini.
                validation_succeeded = False
                validation_failed = False
            elif AgentOrchestrator._is_validation_observation(observation):
                validation_after_change = True
                validation_succeeded = True
                validation_failed = False
            elif (
                AgentOrchestrator._is_failure_observation(observation)
                and step.action is not None
                and step.action.name == "run_command"
            ):
                # Command/validasi yang GAGAL (exit code nonzero / error) setelah
                # perubahan terakhir: dicatat sebagai validasi gagal, BUKAN sukses.
                validation_after_change = False
                validation_succeeded = False
                validation_failed = True
        task = getattr(loop, "verification_task", None) or loop.state.task or ""
        task_requires_validation = AgentOrchestrator._task_requires_validation(task)
        task_waives_validation = AgentOrchestrator._task_waives_validation(task)
        change_targets_source = AgentOrchestrator._change_targets_source(loop)
        validation_required = bool(
            task_requires_validation
            or (change_targets_source and not task_waives_validation)
        )
        if validation_succeeded:
            validation_state = "succeeded"
        elif validation_failed:
            validation_state = "failed"
        elif change_applied:
            validation_state = "not_run"
        else:
            validation_state = "not_required"
        return {
            "task_requires_validation": bool(task_requires_validation),
            "task_waives_validation": bool(task_waives_validation),
            "change_targets_source": bool(change_targets_source),
            "validation_required": validation_required,
            "change_applied": bool(change_applied),
            "validation_after_change": bool(validation_after_change),
            "validation_succeeded": bool(validation_succeeded),
            "validation_failed": bool(validation_failed),
            "validation_state": validation_state,
            "last_observation_failed": AgentOrchestrator._is_failure_observation(
                last
            ),
            "nudge_sent": bool(getattr(loop, "verification_nudge_sent", False)),
        }

    def _change_evidence_snapshot(self) -> Optional[Dict[str, Any]]:
        """Ringkasan perubahan file NYATA dari change evidence (bila tersedia).

        Duck-typed: cukup `summary()` + `counts()`. None bila evidence tidak
        disuntikkan atau belum ada perubahan terdeteksi. Ini fakta filesystem
        (path + kind + ukuran), bukan hasil validasi atau jenis perubahan yang
        dikarang.
        """
        evidence = self.change_evidence
        if evidence is None:
            return None
        try:
            changes = evidence.summary()
            if not changes:
                return None
            snapshot: Dict[str, Any] = {"changes": changes}
            counts = evidence.counts()
            if isinstance(counts, dict):
                snapshot["counts"] = counts
            return snapshot
        except Exception:  # noqa: BLE001 - evidence tidak boleh crash loop
            return None

    @classmethod
    def _needs_verification_nudge(cls, loop: AgentLoop) -> bool:
        """True bila verification recovery (nudge) continuous loop perlu dikirim.

        BOUNDED recovery (BUG-4): pengingat TIDAK lagi terbatas satu kali. Nudge
        dikirim selama SEMUA terpenuhi:
            - kebutuhan validasi terpenuhi (`validation_required`: keyword task
              ATAU perubahan source/konfigurasi nyata),
            - ada perubahan relevan yang diterapkan (`_is_change_observation`),
            - belum ada bukti validasi sukses SETELAH perubahan terakhir,
            - jumlah nudge masih di bawah batas `_MAX_VERIFICATION_RECOVERIES`.

        CATATAN: `last_observation_failed` (mis. validasi terakhir gagal) TIDAK
        lagi menonaktifkan nudge. Sebaliknya kondisi kegagalan itu justru
        disampaikan kepada LLM (lihat `_verification_nudge_message`) agar ia
        mendapat kesempatan memperbaiki. Batas jumlah nudge menjaga loop tetap
        berakhir (tidak infinite); penambahan jumlah nudge juga tetap dibatasi
        `max_steps` karena nudge TIDAK mengeksekusi tool apa pun (keputusan dan
        eksekusi tetap milik LLM pada round berikutnya).

        Ini BUKAN penentu completion: ia hanya memberi LLM kesempatan (bounded)
        menghasilkan bukti yang kurang sebelum completion gate menilai.
        """
        sent = int(getattr(loop, "verification_recoveries", 0))
        if sent >= _MAX_VERIFICATION_RECOVERIES:
            return False
        evidence = cls._verification_evidence(loop)
        if not evidence["validation_required"]:
            return False
        if not evidence["change_applied"]:
            return False
        if evidence["validation_succeeded"]:
            return False
        return True

    @staticmethod
    def _verification_nudge_message(state: str = "not_run") -> Message:
        """Pesan nudge: minta LLM memeriksa/menghasilkan bukti yang kurang.

        TIDAK menyatakan task gagal, TIDAK menyimpulkan hasil, dan TIDAK
        menghentikan loop: hanya memberi tahu LLM bahwa bukti validasi setelah
        perubahan terakhir belum terlihat (atau validasi terakhir GAGAL), dan
        memintanya memutuskan langkah berikutnya.

        Args:
            state: `validation_state` dari `_verification_evidence`
                ("not_run" | "failed"). Dipakai untuk menyampaikan kondisi
                kegagalan validasi secara eksplisit (BUG-4) agar LLM dapat
                memperbaikinya, bukan hanya "belum ada bukti".
        """
        if state == "failed":
            body = (
                "Validasi terakhir yang dijalankan GAGAL (exit code/error "
                "nonzero), sehingga perubahan terakhir belum terbukti benar. "
                "Periksa penyebab kegagalan dan, bila perlu, perbaiki lalu "
                "jalankan ulang validasi yang relevan."
            )
        else:
            body = (
                "Belum ada bukti eksekusi verifikasi/test yang berhasil SETELAH "
                "perubahan terakhir. Periksa kembali dan, bila memang perlu, "
                "jalankan verifikasi yang relevan (test, compile check, lint, "
                "atau checker terkait) sehingga dampak perubahan terbukti."
            )
        return Message(
            role="user",
            content=(
                "[verification] Task ini membutuhkan bukti validasi dan sebuah "
                f"perubahan sudah diterapkan. {body} Bila kamu yakin bukti sudah "
                "cukup, berikan jawaban final."
            ),
        )

    @classmethod
    def _completion_gate(cls, loop: AgentLoop) -> Dict[str, Any]:
        """Evaluasi apakah completion (DONE) BOLEH ditetapkan (BUG-4).

        Gate ini TIDAK menentukan pekerjaan yang harus dilakukan LLM (itu tetap
        domain LLM); ia hanya memastikan DONE konsisten dengan permintaan user
        dan bukti yang tersedia, bukan klaim teks.

        Aturan (deterministik dari metadata step + requirement task):
            1) Bila operasi UTAMA yang diminta GAGAL tanpa hasil pengganti
               (`_requested_operation_failed`: kegagalan tool mutasi tanpa
               perubahan yang benar-benar diterapkan, atau kegagalan command
               validasi yang eksplisit diminta) -> DONE DITOLAK, walau tidak ada
               perubahan yang terdeteksi. Ini menutup jalur `no_change_applied`
               yang dulu membolehkan DONE palsu saat pembuatan artifact gagal.
            2) Bila TIDAK ada perubahan nyata dan tidak ada operasi utama gagal
               (konsultasi/analisis/read-only) -> DONE diizinkan.
            3) Bila task tidak membutuhkan validasi -> DONE diizinkan.
            4) Bila task membutuhkan validasi -> DONE HANYA bila ada bukti
               validasi SUKSES (`_is_validation_observation`) setelah perubahan
               terakhir.

        Kegagalan SAMPINGAN (mis. read_file gagal pada task yang hasilnya tetap
        tercapai) TIDAK otomatis menolak DONE.

        Returns:
            Dict dengan `allowed` (bool), `reason` (str), `validation_state`, dan
            `evidence` (ringkasan `_verification_evidence` + fakta kegagalan).
        """
        evidence = cls._verification_evidence(loop)
        requested_operation_failed = cls._requested_operation_failed(loop)
        failure_step = cls._last_failure_step(loop)
        evidence = dict(evidence)
        evidence["requested_operation_failed"] = bool(requested_operation_failed)
        evidence["last_failure_tool"] = (
            cls._step_tool_name(failure_step) if failure_step is not None else ""
        )
        if requested_operation_failed:
            # Operasi utama gagal dan hasil yang diminta belum tercapai:
            # DONE TIDAK boleh, terlepas dari (tidak adanya) perubahan.
            return {
                "allowed": False,
                "reason": "requested_operation_failed",
                "validation_state": evidence["validation_state"],
                "evidence": evidence,
            }
        if not evidence["change_applied"]:
            # Tidak ada perubahan nyata pada task ini (konsultasi/analisis/
            # read-only) -> tidak ada yang perlu divalidasi; DONE diizinkan.
            return {
                "allowed": True,
                "reason": "no_change_applied",
                "validation_state": evidence["validation_state"],
                "evidence": evidence,
            }
        if not evidence["validation_required"]:
            return {
                "allowed": True,
                "reason": "validation_not_required",
                "validation_state": evidence["validation_state"],
                "evidence": evidence,
            }
        if evidence["validation_succeeded"]:
            return {
                "allowed": True,
                "reason": "validation_succeeded",
                "validation_state": evidence["validation_state"],
                "evidence": evidence,
            }
        state = evidence["validation_state"]
        if state == "failed":
            reason = "validation_failed"
        else:
            reason = "validation_not_run"
        return {
            "allowed": False,
            "reason": reason,
            "validation_state": state,
            "evidence": evidence,
        }

    def _completion_signal(self, response: LLMResponse) -> Optional[str]:
        """Teks final bila response membawa sinyal penyelesaian task.

        Sinyal final = response tanpa tool call (FINAL) ATAU response yang
        memuat action bertipe FINAL. Bila action FINAL datang bersama tool
        call, caller mengeksekusi tool call tersebut lebih dahulu lalu
        MENGHENTIKAN loop (final completion = source of truth; tool call
        tambahan bukan alasan untuk terus loop).

        Returns:
            Teks final (bisa string kosong), atau None bila tidak ada sinyal.
        """
        if response.is_final:
            return response.text
        for action in response.actions:
            if action.type == ActionType.FINAL:
                answer = (action.arguments or {}).get("answer")
                return response.text or (str(answer) if answer is not None else "")
        return None

    def _completion_detected(self, loop: AgentLoop) -> bool:
        """Deteksi penyelesaian task dari bukti langkah + requirement task.

        LEGACY-ONLY: method ini HANYA dipakai jalur loop lama
        (`use_continuous_loop=False`). Jalur continuous (`run_continuous_loop`)
        TIDAK memanggilnya: di sana AETHER tidak boleh menebak task selesai dari
        perubahan file / hasil command / keyword task — completion hanya dari
        response LLM tanpa tool call.

        Requirement yang dinilai (deterministik dari teks task + evidence step):
            1) Implementasi: minimal satu mutasi sukses (write/edit/delete/move).
               Loop read-only TIDAK dianggap selesai.
            2) Tidak ada error aktif: observasi terakhir bukan kegagalan.
            3) Bila task eksplisit menuntut test/validasi (dan TIDAK ditiadakan
               dengan "jangan test/debug"), WAJIB ada bukti eksekusi command
               (test/validation) yang sukses SETELAH perubahan terakhir. Ini
               menjaga task seperti "pastikan test lulus" tetap CONTINUE sampai
               validation benar-benar dijalankan (read_file saja tidak cukup).
            4) Bila task menyebut artifact eksplisit (mis. "a.html dan b.js"),
               SEMUA artifact tersebut harus terpenuhi. Ini mencegah task
               multi-file dianggap selesai hanya karena ada mutasi, tanpa
               memakai hitungan jumlah file/mutasi.
            5) Bila task kompleks menyebut fitur/aksi eksplisit (mis.
               "cookie/session", "redirect", "validasi credential", CRUD),
               setiap fitur tersebut WAJIB punya evidence pada argumen action
               (konten/command yang dihasilkan). Fitur tanpa evidence ->
               CONTINUE. write_file/edit_file TIDAK otomatis memenuhi semua
               requirement.

        Verification TIDAK lagi diwajibkan bila task tidak menuntutnya: mutasi
        sukses dapat menjadi evidence completion untuk task sederhana. Ini BUKAN
        "mutation == complete": tetap wajib ada mutasi sukses, tanpa error aktif,
        dan seluruh requirement task (validation/artifact) terpenuhi.

        Dipakai di dua titik: (1) setelah setiap observation di dalam loop, dan
        (2) saat iteration limit (safety limit) tercapai.
        """
        task = loop.state.task or ""
        needs_validation = self._task_requires_validation(task)
        required_targets = self._task_target_files(task)
        required_features = self._task_requirement_features(task)
        change_applied = False
        validation_after_change = False
        satisfied_targets: set = set()
        ambiguous_targets = set(
            self._task_target_files_detailed(task)["ambiguous"]
        )
        evidence_parts: List[str] = []
        last: Optional[AgentObservation] = None

        for step in loop.state.steps:
            observation = step.observation
            if observation is None:
                continue
            last = observation
            if self._is_change_observation(observation):
                change_applied = True
                # Bukti validation harus terjadi SETELAH perubahan terakhir.
                validation_after_change = False
            elif self._is_validation_observation(observation):
                validation_after_change = True
            # Artifact/fitur task dianggap terpenuhi pada step yang sukses.
            if observation.success:
                satisfied_targets.update(self._step_targets(step))
                evidence_parts.append(self._step_evidence(step))

        # 1) Wajib ada implementasi (mutasi sukses); read-only belum selesai.
        if not change_applied:
            return False
        # 2) Observasi terakhir tidak boleh kegagalan aktif (mis. write gagal).
        if last is None or self._is_failure_observation(last):
            return False
        # 3) Task yang menuntut validation wajib punya bukti eksekusi command
        #    (test/validation) setelah perubahan terakhir.
        if needs_validation and not validation_after_change:
            return False
        # 4) Semua artifact yang JELAS disebut task harus terpenuhi. Target
        #    AMBIGU (mis. "terima.md" dari frasa "berita acara serah terima.md")
        #    TIDAK dijadikan satu-satunya alasan menolak completion: token
        #    tersebut diterima bila artifact dengan nama itu memang dihasilkan.
        missing_targets = required_targets - satisfied_targets
        if missing_targets - ambiguous_targets:
            return False
        # 5) Fitur/aksi yang jelas diminta task harus punya evidence pada
        #    argumen action (konten/command). Requirement tanpa evidence ->
        #    CONTINUE (hindari false positive completion task kompleks).
        if required_features:
            evidence = " ".join(evidence_parts).lower()
            for aliases in required_features.values():
                if not any(self._contains_word(evidence, alias) for alias in aliases):
                    return False
        return True

    @staticmethod
    def _completion_result() -> str:
        """Result ringkas saat completion terdeteksi (di loop atau di limit)."""
        return (
            "Task selesai: perubahan diterapkan dan requirement task terpenuhi "
            "(completion terdeteksi sebelum iteration limit)."
        )

    def _recovery_message(self, decision: ReliabilityDecision) -> Message:
        """Pesan recovery yang disisipkan ke context (bukan loop baru)."""
        events = ", ".join(e.type.value for e in decision.events) or "unknown"
        return Message(
            role="user",
            content=(
                "[reliability] Terdeteksi pola bermasalah: "
                f"{events}. {decision.reason} "
                "Ubah pendekatan: jangan ulangi action yang sama tanpa informasi baru. "
                "Jika task sudah selesai, berikan jawaban final."
            ),
        )

    @staticmethod
    def _truncation_message() -> Message:
        """Pesan recovery saat response provider terpotong (finish_reason=length).

        Deterministik: meminta model menulis SATU file per turn (satu tool call)
        dan menulis secara bertahap bila satu file sangat besar, sehingga tidak
        membutuhkan satu response raksasa yang melampaui batas token.
        """
        return Message(
            role="user",
            content=(
                "[provider] Respons sebelumnya TERPOTONG (finish_reason=length) "
                "sehingga tool-call tidak lengkap dan DIBATALKAN — tidak ada file "
                "parsial yang ditulis. Jangan menggabungkan beberapa file besar ke "
                "dalam satu respons. Tulis SATU file per turn (satu tool call per "
                "respons). Bila satu file sangat besar, tulis secara bertahap: buat "
                "bagian awal lebih dulu, lalu lanjutkan dengan tool berikutnya pada "
                "turn selanjutnya. Lanjutkan task dari langkah terakhir yang sudah "
                "berhasil."
            ),
        )

    def _handle_provider_error(
        self, loop: AgentLoop, error: BaseException
    ) -> Optional[Message]:
        """Tangani error provider via reliability.

        Returns:
            Message recovery untuk disisipkan (RETRY/RECOVER), atau None bila
            loop sudah dihentikan (STOP/FAIL).
        """
        if self.reliability is None:
            loop.fail(f"{type(error).__name__}: {error}")
            return None

        event = self.reliability.observe_error(error)
        decision = self.reliability.decide(outcome=event.type.value)

        if decision.action == DecisionAction.RETRY:
            self.reliability.retry.record_attempt()
            if decision.delay > 0:
                time.sleep(decision.delay)
            return Message(
                role="user",
                content=(
                    f"[reliability] Provider error ({event.type.value}); "
                    f"retry attempt {self.reliability.retry.attempts}. {decision.reason}"
                ),
            )
        # Outcome retryable tetapi kuota retry habis -> FAIL (bukan recover).
        if (
            self.reliability.retry.policy.is_retryable(event.type.value)
            and not self.reliability.should_retry(event.type.value)
        ):
            loop.fail(
                f"Gagal oleh reliability: retry habis untuk '{event.type.value}' "
                f"(max_retries={self.reliability.retry.policy.max_retries})."
            )
            return None
        if decision.action == DecisionAction.RECOVER:
            return self._recovery_message(decision)
        if decision.action == DecisionAction.STOP:
            loop.fail(f"Dihentikan oleh reliability: {decision.reason}")
            return None
        # FAIL
        loop.fail(f"Gagal oleh reliability: {decision.reason}")
        return None

    def _record_and_decide(
        self,
        loop: AgentLoop,
        action: Any,
        observation: AgentObservation,
    ) -> Optional[ReliabilityDecision]:
        """Catat progres ke reliability dan kembalikan keputusan (bila ada).

        Returns:
            ReliabilityDecision bila reliability aktif dan ada tindakan yang
            perlu diambil; None bila reliability tidak aktif atau tidak ada
            event (lanjut normal).
        """
        if self.reliability is None:
            return None

        signature = self._action_signature(action)
        obs_sig = self._observation_signature(observation)
        outcome = self._observation_outcome(observation)

        # Progres dianggap terjadi bila observation berbeda dari sebelumnya
        # ATAU outcome bukan kegagalan. Repeated action dengan observation
        # yang berubah tetap dianggap progres (legitimate).
        prev = self.reliability.history[-1] if self.reliability.history else None
        changed_observation = prev is None or prev.observation_signature != obs_sig
        made_progress = changed_observation or outcome == "success"

        snapshot = ProgressSnapshot(
            iteration=loop.iteration,
            action_signature=signature,
            outcome=outcome,
            observation_signature=obs_sig,
            made_progress=made_progress,
        )
        detected = self.reliability.record_progress(snapshot)
        if not detected:
            return None

        decision = self.reliability.decide(outcome=outcome)
        # RETRY pada level action tidak diulang otomatis di sini (tool sudah
        # dieksekusi); retry ditangani pada level provider. Untuk action,
        # RECOVER/STOP/FAIL yang relevan.
        if decision.action == DecisionAction.RETRY:
            return None
        return decision

    # ------------------------------------------------------------------ #
    # Provider call resilience (lifecycle: retry SEBELUM menutup lifecycle)
    # ------------------------------------------------------------------ #
    # ------------------------------------------------------------------ #
    # Response API logging (observability, opt-in)
    # ------------------------------------------------------------------ #
    def _next_llm_round(self) -> int:
        """Naikkan & kembalikan nomor round LLM (per task)."""
        self._llm_round += 1
        return self._llm_round

    def _record_llm_response(self, record: Optional[Dict[str, Any]]) -> None:
        """Catat satu record response API ke log (best-effort, tidak pernah crash)."""
        log = getattr(self, "response_log", None)
        if log is None or record is None:
            return
        try:
            log.append(record)
        except Exception:  # noqa: BLE001 - logging tidak boleh menggagalkan task
            return

    def _response_record_success(
        self, *, round_index: int, attempt: int, response: LLMResponse
    ) -> Dict[str, Any]:
        """Record log untuk satu response LLM yang BERHASIL diterima."""
        from agent_ai.projects.models import _now_iso

        return {
            "round": int(round_index),
            "attempt": int(attempt),
            "timestamp": _now_iso(),
            "provider": response.provider or getattr(self.provider, "name", ""),
            "model": response.model or self._model_name(),
            "status": "success",
            "finish_reason": getattr(response.finish_reason, "value", None),
            "truncated": bool(getattr(response, "truncated", False)),
            "incomplete_tool_calls": int(getattr(response, "incomplete_tool_calls", 0)),
            "text": response.text or "",
            "tool_calls": [action.to_dict() for action in response.tool_calls()],
            "error": None,
            "partial_response": None,
            # `response` = payload mentah APA ADANYA yang diterima AETHER dari
            # provider (GenerateResult.raw), untuk audit kasus API terputus.
            "response": getattr(response, "raw", None),
        }

    def _response_record_error(
        self, *, round_index: int, attempt: int, error: BaseException
    ) -> Dict[str, Any]:
        """Record log untuk satu pemanggilan provider yang GAGAL (partial)."""
        from agent_ai.projects.models import _now_iso

        return {
            "round": int(round_index),
            "attempt": int(attempt),
            "timestamp": _now_iso(),
            "provider": getattr(self.provider, "name", ""),
            "model": self._model_name(),
            "status": "error",
            "finish_reason": None,
            "truncated": False,
            "incomplete_tool_calls": 0,
            "text": "",
            "tool_calls": [],
            "error": {
                "type": type(error).__name__,
                "message": _redact_credentials(str(error)),
            },
            # Partial response terakhir yang sudah diterima sebelum error
            # (bila provider menyediakannya, mis. `ProviderAPIError.response_body`).
            "partial_response": _extract_partial_response(error),
            "response": None,
        }

    def _call_provider(
        self,
        *,
        messages: List[Any],
        options: Optional[GenerateOptions],
        tools: Optional[List[ToolDefinition]],
        round_index: int,
        attempt: int = 1,
    ) -> LLMResponse:
        """Panggil provider + catat response mentah (bila logging aktif).

        Mengikuti alur LLM existing: satu titik pemanggilan provider
        (`provider.generate` + `normalize_response`). Bila logging NONAKTIF,
        perilakunya PERSIS seperti pemanggilan langsung (tanpa overhead dict/
        timestamp). Bila AKTIF, response yang berhasil dicatat apa adanya; bila
        provider melempar, record error (termasuk partial response bila
        tersedia) dicatat LEBIH DULU, lalu exception diteruskan apa adanya ke
        penanganan loop yang sudah ada.
        """
        if getattr(self, "response_log", None) is None:
            gen_result = self.provider.generate(
                messages=messages,
                options=options,
                tools=tools or None,
                tool_choice=self.tool_choice,
            )
            return self.provider.normalize_response(gen_result)

        try:
            gen_result = self.provider.generate(
                messages=messages,
                options=options,
                tools=tools or None,
                tool_choice=self.tool_choice,
            )
            response: LLMResponse = self.provider.normalize_response(gen_result)
        except Exception as exc:  # noqa: BLE001 - diteruskan ke penanganan existing
            self._record_llm_response(
                self._response_record_error(
                    round_index=round_index, attempt=attempt, error=exc
                )
            )
            raise
        self._record_llm_response(
            self._response_record_success(
                round_index=round_index, attempt=attempt, response=response
            )
        )
        return response

    def _api_retry_policy(self) -> Tuple[int, float]:
        """Baca kebijakan retry request API LLM dari `data/settings.json`.

        Sumber tunggal: objek `api_retry` (field `failed_count` dan
        `failed_sleep`) lewat loader di `config.settings`. Import SENGAJA
        lazy agar perubahan config/patched loader terambil saat RUN (konsisten
        dengan `compression_enabled`).

        Bila konfigurasi tidak tersedia / tidak valid, nilai default AMAN
        dipakai (mempertahankan behavior lama) sehingga retry request API
        TIDAK pernah menggagalkan task karena config buruk.

        Returns:
            (failed_count, failed_sleep) -- failed_count = jumlah pengulangan
            maksimum setelah request gagal (>= 0); failed_sleep = jeda detik
            sebelum setiap pengulangan (>= 0.0).
        """
        fallback = (_DEFAULT_MAX_PROVIDER_ATTEMPTS - 1, 0.0)
        try:
            from agent_ai.config.settings import (
                api_retry_failed_count,
                api_retry_failed_sleep,
            )

            return (
                max(0, int(api_retry_failed_count())),
                max(0.0, float(api_retry_failed_sleep())),
            )
        except Exception:  # noqa: BLE001 - default aman: behavior lama
            return fallback

    def _generate_with_retry(
        self,
        *,
        loop: AgentLoop,
        messages: List[Any],
        options: Optional[GenerateOptions],
        tools: Optional[List[ToolDefinition]],
    ) -> Optional[LLMResponse]:
        """Panggil `provider.generate` dengan retry provider-level (bounded).

        Kontrak GLOBAL (provider/model apa pun; Agent maupun Consultant):
            - Error pada LLM/provider call TIDAK langsung menutup lifecycle yang
              sudah aktif. Call diulang sampai `failed_count + 1` attempt total:
              1 attempt awal + `failed_count` pengulangan. Jumlah pengulangan
              (`failed_count`) dan jeda antar pengulangan (`failed_sleep`)
              dibaca dari `data/settings.json` -> `api_retry` (default aman
              mempertahankan behavior lama: 3 pengulangan, tanpa jeda).
            - Retry HANYA mengulang PEMANGGILAN PROVIDER yang gagal. Tool, plan,
              langkah, dan riwayat yang sudah berhasil TIDAK diulang: helper ini
              dipanggil SEBELUM tool apa pun dieksekusi pada iterasi tersebut.
            - Bila salah satu attempt berhasil, response dikembalikan dan loop
              lanjut normal dari state eksekusi saat itu. Completion tetap murni
              keputusan LLM; helper ini TIDAK menyelesaikan task.
            - Bila SELURUH attempt provider AKTIF gagal, orchestrator MEMINTA
              provider alternatif lewat `provider_fallback_resolver` (callback
              yang disuntikkan runtime; Agent Core TIDAK mengimpor subsistem
              fallback). Bila resolver mengembalikan provider alternatif,
              orchestrator BERPINDAH provider dan mengulang PEMANGGILAN YANG
              SAMA (pesan/tools/riwayat TIDAK berubah) — native tool calling,
              cancellation, dan lifecycle tetap utuh. Perpindahan provider
              di-bounded oleh resolver (FallbackManager.max_attempts); bila
              resolver tidak tersedia/tidak mengembalikan provider, `loop`
              di-`fail()` sebagai FAILED (perilaku lama).
            - Cancellation user BERPRIORITAS: bila pembatalan terdeteksi saat
              retry, retry dihentikan, `loop` di-`cancel()` (lifecycle ditutup
              sebagai CANCELLED), dan `None` dikembalikan.
            - Telemetry retry diemit per attempt (provider/model/attempt +
              pesan error yang SUDAH disanitasi; TANPA credential/secret).
              Perpindahan provider diemit sebagai event `provider_fallback`.

        Retry ini murni resilience layer: mekanisme provider/model yang ada
        (mis. infrastructure retry 429/5xx di layer provider dan Provider
        Fallback) TIDAK diubah — retry di sini berada di atasnya dan tidak
        meng-hardcode provider/model/endpoint/backend tertentu.

        Returns:
            `LLMResponse` bila ada attempt yang berhasil; `None` bila seluruh
            attempt gagal atau dibatalkan (loop sudah difinalkan oleh method ini).
        """
        # Retry request API LLM: jumlah pengulangan & jeda dibaca dari
        # konfigurasi (`data/settings.json` -> `api_retry`). Counter retry
        # dimulai dari 1 untuk SETIAP pemanggilan provider (per request), jadi
        # setelah satu request berhasil, request berikutnya kembali mulai dari
        # attempt 1 (counter otomatis reset).
        failed_count, failed_sleep = self._api_retry_policy()
        # Total attempt = 1 attempt awal + `failed_count` pengulangan.
        max_attempts = failed_count + 1
        # Nomor round untuk log response API: satu round = satu percobaan
        # logis LLM (attempt pertama + retry berada pada round yang sama).
        round_index = self._next_llm_round()

        # Outer loop: satu "siklus" per provider AKTIF. Siklus pertama memakai
        # provider awal; siklus berikutnya hanya terjadi bila resolver fallback
        # menyediakan provider alternatif (perpindahan di-bounded resolver).
        fallback_used = False
        while True:
            provider_name = getattr(self.provider, "name", "")
            model_name = self._model_name()
            last_error: Optional[BaseException] = None

            for attempt in range(1, max_attempts + 1):
                try:
                    response = self._call_provider(
                        messages=messages,
                        options=options,
                        tools=tools,
                        round_index=round_index,
                        attempt=attempt,
                    )
                except Exception as exc:  # noqa: BLE001 - provider error -> retry lifecycle
                    last_error = exc
                    emit_event(
                        self.event_sink,
                        "provider_response",
                        {
                            "provider": provider_name,
                            "model": model_name,
                            "error": _redact_credentials(f"{type(exc).__name__}: {exc}"),
                            "attempt": attempt,
                            "max_attempts": max_attempts,
                        },
                    )
                    # Cancellation user punya prioritas tertinggi: hentikan retry
                    # (dan JANGAN pindah provider — pembatalan bukan kegagalan
                    # provider).
                    if self._cancel_requested():
                        loop.cancel(self._cancel_reason())
                        return None
                    # Kuota attempt provider AKTIF habis -> keluar dari loop
                    # retry; keputusan fallback diambil di luar.
                    if attempt >= max_attempts:
                        break
                    # Telemetry: attempt gagal, akan dicoba lagi (no credential).
                    emit_event(
                        self.event_sink,
                        "provider_retry",
                        {
                            "provider": provider_name,
                            "model": model_name,
                            "attempt": attempt,
                            "next_attempt": attempt + 1,
                            "max_attempts": max_attempts,
                            "error_type": type(exc).__name__,
                            "error": _redact_credentials(str(exc)),
                        },
                    )
                    # Jeda konfigurabel SEBELUM pengulangan berikutnya
                    # (`api_retry.failed_sleep`). 0.0 = tanpa jeda (behavior lama).
                    if failed_sleep > 0:
                        time.sleep(failed_sleep)
                    continue

                # Sukses (attempt awal atau salah satu retry).
                if attempt > 1:
                    emit_event(
                        self.event_sink,
                        "provider_retry_succeeded",
                        {
                            "provider": provider_name,
                            "model": model_name,
                            "attempt": attempt,
                            "max_attempts": max_attempts,
                        },
                    )
                return response

            # Provider AKTIF kehabisan attempt. Telemetry exhausted per provider.
            error_type = (
                type(last_error).__name__ if last_error is not None else "Error"
            )
            emit_event(
                self.event_sink,
                "provider_retry_exhausted",
                {
                    "provider": provider_name,
                    "model": model_name,
                    "attempts": max_attempts,
                    "error_type": error_type,
                },
            )

            # Resolver fallback (disuntikkan runtime). Bila tidak ada, perilaku
            # lama dipertahankan: provider error -> loop FAILED.
            new_provider = None
            if self.provider_fallback_resolver is not None and last_error is not None:
                try:
                    new_provider = self.provider_fallback_resolver(last_error)
                except Exception:  # noqa: BLE001 - resolver error -> tidak fallback
                    new_provider = None

            if new_provider is None:
                break

            # Berpindah provider & ulangi PEMANGGILAN YANG SAMA. Riwayat
            # percakapan (messages), definisi tool, opsi, dan state loop TIDAK
            # berubah: hanya endpoint provider yang berbeda. `fallback_used`
            # hanya untuk penanda; batas perpindahan ditegakkan resolver.
            self.provider = new_provider
            fallback_used = True
            emit_event(
                self.event_sink,
                "provider_fallback",
                {
                    "from_provider": provider_name,
                    "from_model": model_name,
                    "to_provider": getattr(new_provider, "name", ""),
                    "to_model": self._model_name(),
                    "reason": error_type,
                },
            )

        # Tidak ada provider alternatif (atau resolver tidak tersedia) ->
        # lifecycle FAILED (ditutup setelah retry habis).
        error_type = type(last_error).__name__ if last_error is not None else "Error"
        error_text = _redact_credentials(
            str(last_error) if last_error is not None else ""
        )
        active_provider = getattr(self.provider, "name", "")
        suffix = " (fallback provider juga gagal)" if fallback_used else ""
        loop.fail(
            f"Provider '{active_provider}' gagal setelah {max_attempts} attempt "
            f"(1 attempt awal + {max_attempts - 1} retry){suffix}: "
            f"{error_type}: {error_text}"
        )
        return None

    # ------------------------------------------------------------------ #
    # Main loop
    # ------------------------------------------------------------------ #
    def run(
        self,
        task: str,
        *,
        user_parts: Optional[List[Dict[str, Any]]] = None,
        verification_task: Optional[str] = None,
    ) -> OrchestratorResult:
        """Jalankan iterative agent loop untuk sebuah task.

        Bila `use_continuous_loop` aktif (default), delegasikan ke
        `run_continuous_loop()` (Native Tool Calling, satu percakapan kontinu).
        Loop lama hanya dipakai bila pemanggil memberi eksplisit
        `use_continuous_loop=False` (kompatibilitas/uji).

        Args:
            task: task/permintaan user.
            user_parts: content blocks opsional untuk pesan user awal (mis.
                image, format internal AETHER provider-agnostic). Kosong
                (default) = perilaku text-only tidak berubah.
            verification_task: task ASLI user untuk menilai kebutuhan verifikasi
                (HANYA dipakai verification nudge di continuous loop). Default
                None = pakai `task`.

        Returns:
            OrchestratorResult (status DONE/FAILED, result, steps).
        """
        if self.use_continuous_loop:
            return self.run_continuous_loop(
                task,
                user_parts=user_parts,
                verification_task=verification_task,
            )

        loop = AgentLoop(task=task, max_iterations=self.max_iterations)
        loop.start()

        history: List[Message] = []
        provider_error = False
        truncation_recoveries = 0

        # Task isolation: state lifecycle Bible di-reset untuk task ini.
        self.begin_bible_context_scope()

        # Context Project Intelligence (opsional) disisipkan sebelum task.
        # Knowledge dipilih berdasarkan relevance terhadap task (bukan seluruh Bible).
        brain_context = self._bible_context_message_for_task(task)
        if brain_context is not None:
            history.append(brain_context)

        while not loop.is_finished:
            # Cooperative cancellation (safe boundary): jangan memulai
            # iteration/LLM call baru bila task sudah dibatalkan.
            if self._cancel_requested():
                loop.cancel(self._cancel_reason())
                break
            # 1) Panggil LLM via abstraction (sertakan definisi tool native).
            messages = self._build_messages(task, history, user_parts=user_parts)
            tools = self._tool_definitions()
            emit_event(
                self.event_sink,
                "provider_request",
                {
                    "provider": getattr(self.provider, "name", ""),
                    "model": self._model_name(),
                    "iteration": loop.iteration,
                    "tool_count": len(tools),
                    # Observability tool-group LAZY: grup yang AKTIF pada task ini.
                    "tool_groups": self.active_tool_groups(),
                    "tool_groups_label": self._tool_groups_label(),
                    **self._policy_event_fields(),
                },
            )
            try:
                response = self._call_provider(
                    messages=messages,
                    options=self.options,
                    tools=tools,
                    round_index=self._next_llm_round(),
                    attempt=1,
                )
            except Exception as exc:  # noqa: BLE001 - provider error -> reliability
                provider_error = True
                emit_event(
                    self.event_sink,
                    "provider_response",
                    {
                        "provider": getattr(self.provider, "name", ""),
                        "model": self._model_name(),
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                )
                recovery = self._handle_provider_error(loop, exc)
                if recovery is None:
                    break
                history.append(recovery)
                continue

            emit_event(
                self.event_sink,
                "provider_response",
                self._provider_response_payload(response),
            )

            # Commentary natural dari LLM (bukan log tool). Hanya diemit bila
            # response punya teks bermakna (bukan kosong / bukan code/tool
            # payload). Tidak mengarang commentary dari nama tool.
            commentary = self._extract_commentary(response)
            if commentary:
                emit_event(
                    self.event_sink,
                    "agent_commentary",
                    {"text": commentary, "iteration": loop.iteration},
                )

            # 2) Sinyal penyelesaian dari model adalah source of truth.
            #    FINAL (tanpa tool call) -> selesai. Bila action FINAL datang
            #    bersama tool call, `completion` tidak None tetapi response
            #    bukan is_final; tool call dieksekusi dulu lalu loop berhenti.
            #    Response yang TERPOTONG (finish_reason=length) TIDAK dianggap
            #    final: tool-call tak lengkap sudah DIBUANG oleh provider (tidak
            #    ada file parsial), dan agent diberi kesempatan melanjutkan.
            truncated = bool(getattr(response, "truncated", False))
            if truncated:
                truncation_recoveries += 1
            else:
                truncation_recoveries = 0
            completion = self._completion_signal(response)
            if response.is_final and not truncated:
                loop.finish(result=completion)
                break
            if truncated:
                emit_event(
                    self.event_sink,
                    "provider_response_truncated",
                    {
                        "provider": response.provider or getattr(self.provider, "name", ""),
                        "model": response.model or self._model_name(),
                        "finish_reason": response.finish_reason.value,
                        "completed_tool_calls": len(response.tool_calls()),
                        "incomplete_tool_calls": int(
                            getattr(response, "incomplete_tool_calls", 0)
                        ),
                        "recovery": truncation_recoveries,
                    },
                )
                # Catatan: response terpotong yang BERULANG TIDAK lagi mematikan
                # task; agent tetap diberi kesempatan melanjutkan (recovery di
                # bawah). Hanya hard-termination-nya yang dihilangkan.

            # 3) TOOL_CALL -> eksekusi tiap action, catat step, kirim balik.
            #
            # Event aktivitas (tool_called/tool_completed) hanya berurusan dengan
            # satu ToolCall. Jika LLM mengeluarkan beberapa tool call dalam satu
            # response, masing-masing dieksekusi & dilaporkan satu kali — tidak
            # perlu memakai Coordinator batch karena eksekusi paralel tidak
            # mengubah makna "1 tool execution = 1 Activity event".
            try:
                for action in response.tool_calls():
                    # Cooperative cancellation (safe boundary): jangan eksekusi
                    # tool call baru setelah pembatalan terdeteksi.
                    if self._cancel_requested():
                        loop.cancel(self._cancel_reason())
                        break
                    loop.record_action(self.executor.to_agent_action(action))
                    emit_event(
                        self.event_sink,
                        "tool_called",
                        {
                            "tool": action.name,
                            "arguments": dict(action.arguments or {}),
                            # Target ringkas (path/query/command) dari argumen
                            # tool yang memang tersedia. Bukan hardcode nama file.
                            "target": self._tool_target(action.arguments or {}),
                            "tool_call_id": action.id,
                            "iteration": loop.iteration,
                        },
                    )
                    observation = self.executor.execute_action(action)
                    loop.record_observation(observation)
                    emit_event(
                        self.event_sink,
                        "tool_completed",
                        {
                            "tool": action.name,
                            "success": observation.success,
                            "error": observation.error,
                            "target": self._tool_target(action.arguments or {}),
                            "metadata": dict(observation.metadata or {}),
                        },
                    )
                    # Layer 1: Tool Result — FAKTUAL, payload eksekusi apa adanya.
                    # Tidak berisi interpretasi Agent maupun state UI.
                    emit_event(
                        self.event_sink,
                        "tool_result",
                        {
                            "tool": action.name,
                            "tool_call_id": action.id,
                            "success": observation.success,
                            "status": (
                                "success" if observation.success else "error"
                            ),
                            "output": observation.content,
                            "error": observation.error,
                        },
                    )
                    # Layer 2: Agent Observation — normalized for the loop.
                    # Metadata includes tool name so state bridge can record
                    # files inspected/changed deterministically.
                    emit_event(
                        self.event_sink,
                        "agent_observation",
                        {
                            "action_id": observation.action_id,
                            "success": observation.success,
                            "error": observation.error,
                            "content": observation.content,
                            "metadata": {
                                "tool": action.name,
                                **dict(observation.metadata or {}),
                            },
                        },
                    )
                    # Backward-compatible UI/event consumers
                    emit_event(
                        self.event_sink,
                        "observation_received",
                        {
                            "tool": action.name,
                            "success": observation.success,
                            "content": observation.content,
                        },
                    )
                    history.append(self._observation_to_message(observation))

                    # Completion detection selama loop: setelah SETIAP
                    # observation, periksa apakah requirement task sudah
                    # terpenuhi (implementasi + validasi/artifact bila diminta,
                    # tanpa error aktif). Bila ya, hentikan loop lebih awal
                    # tanpa menunggu max_iterations. Satu tool call (termasuk
                    # write_file) TIDAK otomatis dianggap selesai; keputusan
                    # tetap memakai kriteria _completion_detected(). Bila
                    # requirement masih ada, loop tetap lanjut. max_iterations
                    # tetap menjadi safety fallback.
                    if not loop.is_finished and self._completion_detected(loop):
                        loop.finish(result=self._completion_result())
                        break

                    # Reliability: catat progres & putuskan tindakan.
                    decision = self._record_and_decide(loop, action, observation)
                    if decision is None:
                        continue
                    if decision.action == DecisionAction.RECOVER:
                        history.append(self._recovery_message(decision))
                    elif decision.action == DecisionAction.STOP:
                        loop.fail(f"Dihentikan oleh reliability: {decision.reason}")
                        break
                    elif decision.action == DecisionAction.FAIL:
                        loop.fail(f"Gagal oleh reliability: {decision.reason}")
                        break
                # Response terpotong: tool-call yang LENGKAP sudah dieksekusi di
                # atas (progres tidak hilang), lalu minta model melanjutkan
                # dengan penulisan bertahap (satu file per turn). Jangan
                # menandai task final hanya karena actions kosong.
                if truncated:
                    if not loop.is_finished:
                        history.append(self._truncation_message())
                    if loop.is_finished:
                        break
                    continue
                # Bila model sudah memberi sinyal final (mis. action FINAL
                # bersama tool call), jangan terus loop: selesaikan sekarang.
                if completion is not None and not loop.is_finished:
                    loop.finish(result=completion)
                    break
                if loop.is_finished:
                    break
            except MaxIterationsExceeded:
                # Iteration limit = SAFETY LIMIT (loop sudah di-set FAILED oleh
                # AgentLoop). Completion detection: bila bukti langkah
                # menunjukkan pekerjaan sudah selesai (implementasi + requirement
                # task terpenuhi, tanpa error aktif), tutup loop sebagai sukses
                # (Completed), bukan iteration-limit failure. Bila belum
                # selesai -> tetap FAILED dengan alasan iteration limit.
                if self._completion_detected(loop):
                    loop.state.error = None
                    loop.finish(result=self._completion_result())
                break

        # Setelah selesai: simpan learning (opsional, error terisolasi).
        learning = self._learn_from_run(task, loop)

        return OrchestratorResult(
            status=loop.status,
            result=loop.state.result,
            error=loop.state.error,
            iterations=loop.iteration,
            steps=loop.to_dict()["steps"],
            learning=learning,
            provider_error=provider_error,
        )

    # ------------------------------------------------------------------ #
    # Continuous loop (Native Tool Calling, satu percakapan kontinu)
    # ------------------------------------------------------------------ #
    def run_continuous_loop(
        self,
        task: str,
        *,
        system_prompt: Optional[str] = None,
        max_steps: int = _CONTINUOUS_SAFETY_MAX_STEPS,
        options: Optional[GenerateOptions] = None,
        user_parts: Optional[List[Dict[str, Any]]] = None,
        verification_task: Optional[str] = None,
        resume: bool = False,
    ) -> OrchestratorResult:
        """Jalankan SATU percakapan kontinu sampai LLM memberi jawaban final.

        Pola Native Tool Calling (tanpa nested session, tanpa completion
        detection semantik):

            LLM -> tool_calls -> eksekusi SEMUA tool -> hasil role="tool"
                -> LLM -> tool_calls -> ... -> LLM final (tanpa tool call)

        Karakteristik:
            - Satu `ConversationHistory` untuk seluruh task (system + task +
              seluruh turn), BUKAN session LLM baru per langkah.
            - Hasil tool SELALU dikirim sebagai pesan role "tool" dengan
              `tool_call_id` (via ConversationHistory), bukan dijejalkan
              sebagai pesan user.
            - Tidak ada reasoning/observation buatan AETHER di antara iterasi;
              setelah hasil tool, kontrol kembali 100% ke LLM.
            - Completion sepenuhnya ditentukan LLM: loop berhenti saat response
              final (tanpa tool call). Tidak ada semantic evaluator/planner baru.

        Args:
            task: task/permintaan user.
            system_prompt: override system prompt (default: system prompt loop).
            max_steps: emergency safety guard terhadap runaway loop. Nilai
                default TINGGI dan bukan limit behavior agent. Batas ini
                ditegakkan PER TOOL CALL: sisa anggaran diperiksa tepat sebelum
                batch tool call didispatch, sehingga satu respons LLM berisi
                banyak tool call tidak dapat melewatinya (bila batch melebihi
                sisa anggaran, hanya tool call yang tercakup anggaran yang
                dijalankan dan task dihentikan FAILED dengan alasan eksplisit —
                bukan DONE).
            options: override GenerateOptions (default: options loop).
            user_parts: content blocks opsional untuk pesan user awal (mis.
                image, format internal AETHER provider-agnostic). Kosong
                (default) = perilaku text-only tidak berubah.
            verification_task: task ASLI user untuk menilai apakah verifikasi
                diminta (dipakai HANYA oleh verification nudge). Default None =
                pakai `task`. Caller (mis. AgentRuntime) mengisinya dengan task
                asli agar plan/advisory tidak ikut menentukan kebutuhan
                verifikasi.
            resume: lanjutkan percakapan dari checkpoint history di disk
                (`<root>/.aether/log/<task_id>_history.jsonl`) BILA ada.
                Default False -> perilaku lama: selalu mulai dari history baru
                (checkpoint diabaikan). True + checkpoint ada -> history awal
                diambil dari checkpoint (system/user/task messages TIDAK
                ditambahkan ulang). True + checkpoint tidak ada/korup -> mulai
                baru seperti biasa. Parameter ini TIDAK mengubah keputusan
                selesai/berhenti Agent maupun compaction `core/history.py`.

        Returns:
            OrchestratorResult (status DONE/FAILED, result, steps).
        """
        effective_options = options if options is not None else self.options
        prompt = system_prompt if system_prompt is not None else self.system_prompt

        loop = AgentLoop(task=task, max_iterations=max(1, int(max_steps)))
        loop.start()
        # Requirement verifikasi dinilai dari task ASLI user bila caller
        # menyediakannya (mis. AgentRuntime: `prepared.task`), bukan dari teks
        # yang sudah disisipi plan/advisory. Ini menjaga plan (advisory,
        # non-binding) TIDAK ikut menentukan kebutuhan verifikasi.
        loop.verification_task = verification_task if verification_task else task

        # Satu percakapan kontinu untuk seluruh task.
        #
        # Checkpoint history (Tahap 1 penghematan token): BILA pemanggil
        # meminta `resume=True` DAN file checkpoint untuk task ini ada, riwayat
        # percakapan sebelumnya dilanjutkan (tidak mulai dari nol). Default
        # `resume=False` -> perilaku PERSIS seperti sebelumnya: checkpoint
        # diabaikan dan history baru dibuat.
        checkpoint_task_id = self._aether_task_id()
        resumed_history = None
        if resume and checkpoint_task_id:
            try:
                from agent_ai.core.history_checkpoint import load_checkpoint

                resumed_history = load_checkpoint(
                    checkpoint_task_id, root=self._aether_root()
                )
            except Exception:  # noqa: BLE001 - checkpoint tidak boleh crash
                resumed_history = None

        if resumed_history is not None:
            # History dilanjutkan dari checkpoint: system/task message sudah
            # ada di dalamnya sehingga TIDAK ditambahkan ulang.
            history = resumed_history
            # Task isolation: state lifecycle Bible di-reset untuk task ini.
            self.begin_bible_context_scope()
        else:
            history = ConversationHistory()
            if prompt:
                history.append_system_message(prompt)
            environment_context = self._environment_context_message()
            if environment_context is not None:
                history.append_system_message(environment_context.content)
            # Task isolation: state lifecycle Bible di-reset untuk task ini.
            self.begin_bible_context_scope()
            brain_context = self._bible_context_message_for_task(task)
            if brain_context is not None:
                history.append_system_message(brain_context.content)
            history.append_user_message(task, parts=user_parts)

        tools = self._tool_definitions()
        provider_error = False
        # Bounded truncation recovery (infrastruktur, bukan completion):
        # `truncation_recoveries` menghitung berapa kali BERTURUT-TURUT respons
        # provider TERPOTONG (`finish_reason=length`) dipulihkan dalam task ini.
        # Nilainya DIPERIKSA terhadap `_MAX_TRUNCATION_RECOVERIES` di SETIAP
        # jalur truncation — termasuk jalur response TANPA tool call (yang tidak
        # pernah memanggil `loop.record_action()`, sehingga `loop.iteration` /
        # guard `max_steps` TIDAK dapat diandalkan di sana). Bila batas
        # tercapai, loop dihentikan deterministik sebagai FAILED dengan alasan
        # jelas (provider berulang kali memotong output); task TIDAK ditandai
        # DONE. Counter direset setiap kali ada respons valid (tidak truncated).
        truncation_recoveries = 0
        # Apakah penghentian terakhir berasal dari batas truncation recovery?
        # Dipakai HANYA untuk observability/hasil (bukan completion) agar event
        # `provider_response_truncated` + `loop_truncation_abort` konsisten
        # dengan perilaku loop yang sebenarnya.
        truncation_abort = False
        # Verification recovery (continuous loop, BOUNDED — BUG-4): penanda
        # "sudah dikirim" + jumlah recovery. Completion gate memakai counter
        # `verification_recoveries` untuk membatasi berapa kali LLM diberi
        # kesempatan menghasilkan bukti validasi sebelum task dihentikan sebagai
        # NON-SUKSES. Nudge sendiri TIDAK mengeksekusi tool apa pun.
        loop.verification_nudge_sent = False
        # BUG-4: jumlah verification recovery yang sudah dikirim pada task ini.
        # Digunakan untuk MENAKAR batas (bounded) recovery oleh completion gate.
        loop.verification_recoveries = 0
        # Apakah loop dihentikan oleh completion gate (validasi belum memadai)?
        # HANYA untuk observability/evidence hasil; status terminal tetap FAILED
        # dari `loop.fail()`.
        completion_gate_abort = False
        # Alasan gate (observability-only): mis. "validation_not_run",
        # "validation_failed", atau "requested_operation_failed".
        completion_gate_reason = ""
        # Nama tool yang gagal pada kegagalan TERAKHIR (observability-only).
        completion_gate_failure_tool = ""
        # Observability-only: hitung berapa kali retrieval terhadap RESOURCE YANG
        # SAMA diminta ulang dalam task ini (mis. read_file dengan path+range+mode
        # identik). Nilai ini TIDAK dipakai untuk mengubah eksekusi, dedup, cache,
        # force, maupun loop — hanya untuk mengemit event `retrieval_repeat`.
        retrieval_seen: Dict[Tuple[str, str, str, str, str], int] = {}
        # BUG-2 (enforcement batas `max_steps` PER TOOL CALL): `loop.iteration`
        # bertambah satu per tool call yang DIEKSEKUSI (`loop.record_action()`
        # dipanggil setelah batch selesai), sedangkan guard `max_steps` di atas
        # while loop hanya diperiksa di AWAL round. Tanpa penjagaan di titik
        # dispatch, satu respons LLM berisi banyak tool call dapat melewati batas
        # (mis. max_steps=1 + batch 3 call -> 3 langkah tereksekusi). Karena itu
        # sisa anggaran diperiksa TEPAT SEBELUM batch didispatch: hanya tool call
        # yang masih tercakup anggaran yang dijalankan; sisanya TIDAK PERNAH
        # dimulai dan task dihentikan sebagai FAILED (bukan DONE palsu).
        # Dua variabel ini melacak fakta tersebut untuk alasan terminal +
        # evidence/observability (TIDAK mengubah keputusan completion LLM).
        batch_budget_abort = False
        batch_budget_dropped = 0
        # Pencatatan murni: akumulasi komposisi token SELAMA task ini saja.
        # Di-reset di awal task (akumulator baru per pemanggilan loop).
        token_composition = self._new_context_composition_accumulator()

        while not loop.is_finished:
            # Tool-group LAZY: definisi tool dihitung ULANG tiap round, agar
            # grup yang baru diaktifkan lewat `enable_tool_group` pada round
            # sebelumnya ikut terkirim pada round berikutnya.
            tools = self._tool_definitions()
            # Bible context lifecycle (murah & deterministik): sisipkan context
            # Bible HANYA bila isi Bible berubah sejak sisipan terakhir pada
            # task ini. Duplicate context yang tidak berubah tidak dikirim ulang.
            self._refresh_bible_context(history, task)
            # Working State berubah dari putaran/tool sebelumnya -> tersedia
            # kembali untuk LLM pada round berikutnya.
            self._refresh_working_state_context(history)
            # Sisipan arahan user (SAFE BOUNDARY): arahan yang dikirim ke task
            # yang sedang berjalan masuk SEBELUM pemanggilan LLM round ini,
            # sehingga tool yang sedang berjalan pada round sebelumnya sudah
            # selesai dan TIDAK pernah dipotong. Tanpa arahan: no-op (loop,
            # history, dan keputusan completion tidak berubah).
            self._drain_directives(history)
            # Cooperative cancellation (safe boundary): jangan memulai
            # iteration/LLM call baru bila task sudah dibatalkan.
            if self._cancel_requested():
                loop.cancel(self._cancel_reason())
                break

            # Emergency infrastructure safety limit — BUKAN completion. Bila
            # jumlah langkah tool yang sudah dieksekusi menyentuh `max_steps`,
            # loop DIHENTIKAN oleh AETHER agar tidak runaway. Task TIDAK pernah
            # "selesai" di sini: status selalu FAILED (bukan DONE/SUCCESS), agar
            # safety limit tidak disalahartikan sebagai keputusan LLM. Normal
            # completion (LLM tanpa tool_calls) tetap satu-satunya jalur DONE.
            if loop.iteration >= max_steps:
                loop.fail(
                    f"Emergency safety limit tercapai: {int(loop.iteration)} "
                    f"langkah tool dieksekusi (max_steps={max_steps}). Loop "
                    f"dihentikan oleh AETHER (infrastructure), bukan keputusan "
                    f"LLM; task TIDAK selesai. Periksa kemungkinan loop runaway."
                )
                emit_event(
                    self.event_sink,
                    "loop_safety_abort",
                    {
                        "max_steps": int(max_steps),
                        "iteration": int(loop.iteration),
                    },
                )
                break

            # Runtime context compaction: kirim konteks yang BOUNDED, bukan
            # seluruh riwayat mentah. Task pendek dikembalikan apa adanya.
            messages, context_stats = self._compile_context_messages(history, tools)
            # Pencatatan murni: jumlahkan komposisi round ini ke akumulasi task
            # (tidak mengubah pesan/urutan yang dikirim ke provider).
            self._accumulate_context_composition(token_composition, context_stats)
            emit_event(
                self.event_sink,
                "provider_request",
                {
                    "provider": getattr(self.provider, "name", ""),
                    "model": self._model_name(),
                    "iteration": loop.iteration,
                    "tool_count": len(tools),
                    # Observability tool-group LAZY: grup yang AKTIF pada task
                    # ini (mis. ["builtin", "unity"]) + baris siap-tampil.
                    "tool_groups": self.active_tool_groups(),
                    "tool_groups_label": self._tool_groups_label(),
                    **context_stats,
                    **self._policy_event_fields(),
                },
            )
            # Provider call dengan retry lifecycle (1 attempt awal + 3 retry).
            # Error provider TIDAK menutup lifecycle sebelum retry habis; helper
            # ini juga menangani cancellation user dan telemetry retry. Completion
            # tetap murni keputusan LLM (helper tidak menyelesaikan task).
            response = self._generate_with_retry(
                loop=loop,
                messages=messages,
                options=effective_options,
                tools=tools,
            )
            if response is None:
                # Lifecycle sudah difinalkan oleh helper: FAILED (seluruh attempt
                # gagal) atau CANCELLED (user). provider_error hanya untuk
                # kegagalan provider nyata (bukan cancellation).
                if loop.status != AgentStatus.CANCELLED:
                    provider_error = True
                break

            emit_event(
                self.event_sink,
                "provider_response",
                self._provider_response_payload(response),
            )

            # Cooperative cancellation (safe boundary): pembatalan yang datang
            # saat LLM call berlangsung terdeteksi DI SINI — sebelum tool call
            # apa pun dieksekusi dan sebelum reasoning dilanjutkan.
            if self._cancel_requested():
                loop.cancel(self._cancel_reason())
                break

            # Commentary natural dari LLM (bila ada); bukan reasoning buatan.
            commentary = self._extract_commentary(response)
            if commentary:
                emit_event(
                    self.event_sink,
                    "agent_commentary",
                    {"text": commentary, "iteration": loop.iteration},
                )

            truncated = bool(getattr(response, "truncated", False))
            if not truncated:
                truncation_recoveries = 0

            # LLM TIDAK memanggil tool -> jawaban final (source of truth LLM).
            # Ini SATU-SATUNYA jalur completion continuous loop. TIDAK ada
            # heuristic file/command/keyword/jumlah-step yang boleh
            # menyelesaikan loop lebih awal: keputusan selesai murni dari
            # response LLM tanpa tool call.
            if not response.has_tool_calls:
                if truncated:
                    # Response terpotong -> BUKAN final. BOUNDED recovery
                    # (infrastruktur, bukan completion): hitung recovery ini,
                    # lalu PERIKSA terhadap batas. Recovery yang dihitung WAJIB
                    # benar-benar diperiksa — jalur ini tidak memanggil
                    # `loop.record_action()` sehingga `loop.iteration` /
                    # guard `max_steps` TIDAK ikut bertambah di sini.
                    truncation_recoveries += 1
                    emit_event(
                        self.event_sink,
                        "provider_response_truncated",
                        {
                            "provider": response.provider
                            or getattr(self.provider, "name", ""),
                            "model": response.model or self._model_name(),
                            "finish_reason": response.finish_reason.value,
                            "recovery": truncation_recoveries,
                            "limit": _MAX_TRUNCATION_RECOVERIES,
                            "phase": "final",
                        },
                    )
                    if truncation_recoveries >= _MAX_TRUNCATION_RECOVERIES:
                        # Batas tercapai -> HENTIKAN deterministik (bukan
                        # `continue`). Status terminal FAILED (kontrak runtime
                        # yang sudah ada; TIDAK ada status baru) dengan alasan
                        # jelas: provider berulang kali memotong output. Task
                        # TIDAK ditandai DONE karena respons final valid belum
                        # pernah dihasilkan.
                        truncation_abort = True
                        loop.fail(
                            "Provider berulang kali memotong output "
                            f"(finish_reason=length) tanpa respons final valid: "
                            f"batas truncation recovery tercapai "
                            f"({truncation_recoveries}/"
                            f"{_MAX_TRUNCATION_RECOVERIES}). Loop dihentikan "
                            "oleh AETHER (infrastructure), bukan keputusan LLM; "
                            "task TIDAK selesai."
                        )
                        emit_event(
                            self.event_sink,
                            "loop_truncation_abort",
                            {
                                "recoveries": int(truncation_recoveries),
                                "limit": int(_MAX_TRUNCATION_RECOVERIES),
                                "iteration": int(loop.iteration),
                            },
                        )
                        break
                    # Masih di bawah batas: beri model KESEMPATAN TERBATAS
                    # melanjutkan (minta tulis lebih bertahap).
                    history.append_user_message(self._truncation_message().content)
                    continue
                # Verification recovery + COMPLETION GATE (BUG-4):
                # Permintaan final dari LLM TIDAK otomatis menjadi DONE bila task
                # membutuhkan validasi dan bukti validasi sukses setelah
                # perubahan terakhir belum ada. Gate ini TIDAK menentukan
                # pekerjaan LLM; ia hanya memastikan DONE didukung bukti nyata.
                #
                # 1) Selama kesempatan recovery masih ada, kirim nudge (bounded,
                #    MAKS `_MAX_VERIFICATION_RECOVERIES` kali): minta LLM
                #    menjalankan validasi atau memperbaiki kegagalan. Bila
                #    validasi terakhir GAGAL, kondisi kegagalan itu disampaikan
                #    eksplisit. Nudge TIDAK mengeksekusi tool apa pun, sehingga
                #    tidak menambah eksekusi di luar `max_steps`.
                # 2) Bila kesempatan recovery habis dan bukti sukses tetap tidak
                #    ada -> hentikan sebagai NON-SUKSES (FAILED, kontrak runtime
                #    yang sudah ada) dengan alasan eksplisit; TIDAK ada DONE palsu.
                # 3) Bila gate mengizinkan (validasi tidak diperlukan / sudah
                #    sukses) -> DONE seperti semula (keputusan akhir tetap LLM).
                # Change evidence (fakta filesystem): hasil perubahan NYATA task
                # ini (created/modified/deleted) dilampirkan pada event nudge dan
                # pada ringkasan evidence hasil run.
                change_snapshot = self._change_evidence_snapshot()
                if self._needs_verification_nudge(loop):
                    loop.verification_recoveries = int(
                        getattr(loop, "verification_recoveries", 0)
                    ) + 1
                    loop.verification_nudge_sent = True
                    nudge_state = self._verification_evidence(loop)["validation_state"]
                    history.append_user_message(
                        self._verification_nudge_message(nudge_state).content
                    )
                    nudge_payload: Dict[str, Any] = {
                        "reason": (
                            "validation_failed"
                            if nudge_state == "failed"
                            else "missing_validation_after_change"
                        ),
                        "validation_state": nudge_state,
                        "recovery": int(loop.verification_recoveries),
                        "limit": int(_MAX_VERIFICATION_RECOVERIES),
                        "iteration": loop.iteration,
                    }
                    if change_snapshot is not None:
                        nudge_payload["changed_files"] = change_snapshot.get(
                            "changes"
                        )
                    emit_event(
                        self.event_sink,
                        "verification_nudge",
                        nudge_payload,
                    )
                    continue
                gate = self._completion_gate(loop)
                if not gate["allowed"]:
                    # Task MEMBUTUHKAN validasi, kesempatan recovery habis, dan
                    # bukti sukses tidak tersedia -> NON-SUKSES eksplisit.
                    completion_gate_abort = True
                    gate_reason = gate["reason"]
                    completion_gate_reason = gate_reason
                    completion_gate_failure_tool = (gate.get("evidence") or {}).get(
                        "last_failure_tool", ""
                    )
                    gate_state = gate["validation_state"]
                    if gate_reason == "validation_failed":
                        detail = (
                            "validasi yang dijalankan GAGAL (exit code/error "
                            "nonzero) setelah perubahan terakhir"
                        )
                    elif gate_reason == "requested_operation_failed":
                        failed_tool = (gate.get("evidence") or {}).get(
                            "last_failure_tool"
                        )
                        detail = (
                            "operasi utama yang diminta GAGAL "
                            f"(tool '{failed_tool or 'unknown'}') dan hasil yang "
                            "diminta belum tercapai"
                        )
                    else:
                        detail = (
                            "belum ada bukti validasi/test yang berhasil setelah "
                            "perubahan terakhir"
                        )
                    loop.fail(
                        "Completion ditolak oleh verification gate: task "
                        f"membutuhkan validasi tetapi {detail}. Kesempatan "
                        f"recovery sudah habis "
                        f"({_MAX_VERIFICATION_RECOVERIES}x). Loop dihentikan "
                        "oleh AETHER sebagai NON-SUKSES (bukan DONE); "
                        "verifikasi/hasil belum memadai untuk dinyatakan selesai."
                    )
                    emit_event(
                        self.event_sink,
                        "verification_gate_blocked",
                        {
                            "reason": gate_reason,
                            "validation_state": gate_state,
                            "recoveries": int(
                                getattr(loop, "verification_recoveries", 0)
                            ),
                            "iteration": loop.iteration,
                        },
                    )
                    break
                # Observability: fakta perubahan saat LLM menyatakan final.
                if change_snapshot is not None:
                    emit_event(
                        self.event_sink,
                        "change_evidence",
                        {
                            "iteration": loop.iteration,
                            "changes": change_snapshot.get("changes"),
                            "counts": change_snapshot.get("counts"),
                        },
                    )
                emit_event(
                    self.event_sink,
                    "verification_gate_passed",
                    {
                        "reason": gate["reason"],
                        "validation_state": gate["validation_state"],
                        "iteration": loop.iteration,
                    },
                )
                history.append_assistant_message(content=response.text or "")
                loop.finish(result=response.text or "")
                break

            # LLM memanggil tool: simpan assistant(tool_calls) penuh lebih dulu,
            # baru eksekusi tool call sebagai SATU BATCH melalui Tool Execution
            # Coordinator (paralel untuk call independen, sequential untuk yang
            # berkonflik), lalu kirim hasilnya (role="tool") pada urutan input.
            model_tool_calls = list(response.tool_calls())

            # BUG-2: HARD BUDGET pada titik paling awal SEBELUM tool call mana
            # pun didispatch (termasuk yang akan dijalankan paralel oleh
            # coordinator). Sisa anggaran = max_steps - jumlah step yang SUDAH
            # tercatat. Guard di awal while loop tidak cukup: batch dieksekusi
            # UTUH lalu `loop.record_action()` menambah beberapa step sekaligus,
            # sehingga batch dapat melewati batas tanpa pernah diperiksa lagi.
            remaining_budget = int(max_steps) - int(loop.iteration)
            if remaining_budget <= 0:
                # Defense-in-depth: guard di awal loop sudah menangani kasus ini.
                # Bila tetap terjadi (mis. anggaran benar-benar habis), JANGAN
                # dispatch apa pun dan hentikan sebagai FAILED.
                batch_budget_dropped = len(model_tool_calls)
                loop.fail(
                    f"Emergency safety limit tercapai: {int(loop.iteration)} "
                    f"langkah tool sudah dieksekusi (max_steps={int(max_steps)}); "
                    "tidak ada sisa anggaran untuk tool call pada respons ini. "
                    "Loop dihentikan oleh AETHER (infrastructure), bukan "
                    "keputusan LLM; task TIDAK selesai."
                )
                emit_event(
                    self.event_sink,
                    "loop_safety_abort",
                    {
                        "max_steps": int(max_steps),
                        "iteration": int(loop.iteration),
                        "dropped_tool_calls": int(batch_budget_dropped),
                        "batched_tool_calls": len(model_tool_calls),
                    },
                )
                batch_budget_abort = True
                break
            if len(model_tool_calls) > remaining_budget:
                # Batch melebihi sisa anggaran: JALANKAN hanya yang tercakup
                # anggaran; sisanya TIDAK PERNAH dimulai (tidak didispatch).
                # Riwayat assistant dibangun dari subset yang benar-benar
                # dijalankan saja, sehingga kontrak tool calling tetap
                # konsisten (tiap assistant tool_call punya balasan role="tool").
                batch_budget_dropped = len(model_tool_calls) - remaining_budget
                model_tool_calls = model_tool_calls[:remaining_budget]

            tool_calls = [
                ToolCall.create(action.name, action.arguments, id=action.id)
                for action in model_tool_calls
            ]
            history.append_assistant_message(
                content=response.text or None, tool_calls=tool_calls
            )

            # Cooperative cancellation (safe boundary): jangan mulai batch baru
            # bila pembatalan sudah diminta.
            if self._cancel_requested():
                loop.cancel(self._cancel_reason())
                break

            # Argumen per tool call (untuk target event) dipetakan lewat id agar
            # callback event tetap memakai bentuk yang sama seperti sebelumnya.
            actions_by_id = {
                tool_call.id: action
                for tool_call, action in zip(tool_calls, model_tool_calls)
            }

            def _emit_tool_called(tool_call: ToolCall) -> None:
                action = actions_by_id.get(tool_call.id)
                arguments = (
                    dict(getattr(action, "arguments", {}) or {})
                    if action is not None
                    else {}
                )
                emit_event(
                    self.event_sink,
                    "tool_called",
                    {
                        "tool": tool_call.name,
                        "tool_call_id": tool_call.id,
                        "arguments": arguments,
                        "target": self._tool_target(arguments),
                        "iteration": loop.iteration,
                    },
                )

            def _emit_tool_finished(
                tool_call: ToolCall, payload: ToolResultPayload
            ) -> None:
                action = actions_by_id.get(tool_call.id)
                arguments = (
                    dict(getattr(action, "arguments", {}) or {})
                    if action is not None
                    else {}
                )
                # Layer 1: Tool Result is the factual, unmodified execution
                # payload.  It is deliberately emitted separately from the
                # agent observation and from UI activity telemetry.
                emit_event(
                    self.event_sink,
                    "tool_result",
                    {
                        "tool": payload.tool_name,
                        "tool_call_id": tool_call.id,
                        "success": payload.is_success,
                        "status": (
                            "success" if payload.is_success else "error"
                        ),
                        "output": payload.output,
                        "error": None if payload.is_success else payload.to_content(),
                    },
                )
                emit_event(
                    self.event_sink,
                    "tool_completed",
                    {
                        "tool": payload.tool_name,
                        "tool_call_id": tool_call.id,
                        "success": payload.is_success,
                        "error": None if payload.is_success else payload.to_content(),
                        "target": self._tool_target(arguments),
                        "metadata": {},
                    },
                )
                # Layer 2: this is the normalized observation made available
                # to the agent loop.  It is not UI state and does not infer
                # hypotheses/decisions from the tool output.  Working State is
                # updated only through explicit state APIs or LLM-directed
                # state actions — telemetry is never the agent's state.
                observation = self._tool_payload_to_observation(payload)
                emit_event(
                    self.event_sink,
                    "agent_observation",
                    {
                        "action_id": tool_call.id,
                        "success": observation.success,
                        "error": observation.error,
                        "content": observation.content,
                        "metadata": {
                            "tool": payload.tool_name,
                            **dict(observation.metadata or {}),
                        },
                    },
                )
                # UI/event consumers still listen to observation_received; its
                # payload shape is preserved for backward compatibility.
                emit_event(
                    self.event_sink,
                    "observation_received",
                    {
                        "tool": payload.tool_name,
                        "tool_call_id": tool_call.id,
                        "success": payload.is_success,
                        "content": payload.output,
                    },
                )
                # Observability-only: deteksi retrieval berulang atas resource
                # yang sama (path + range/symbol + mode). TIDAK memblokir
                # retrieval, TIDAK mengubah dedup/cache/force behavior, dan
                # TIDAK mengubah loop. Dibungkus aman agar observability tidak
                # pernah menggagalkan eksekusi tool.
                try:
                    identity = self._retrieval_identity(
                        payload.tool_name, arguments
                    )
                    if identity is not None:
                        key = (
                            str(payload.tool_name),
                            str(identity["path"]),
                            str(identity["range"]),
                            str(identity["mode"]),
                            "force" if identity["force"] else "normal",
                        )
                        retrieval_seen[key] = retrieval_seen.get(key, 0) + 1
                        if retrieval_seen[key] > 1:
                            output = payload.output
                            stub = bool(
                                isinstance(output, dict)
                                and (
                                    output.get("already_available")
                                    or output.get("already_read")
                                    or output.get("already_searched")
                                )
                            )
                            emit_event(
                                self.event_sink,
                                "retrieval_repeat",
                                {
                                    "tool": payload.tool_name,
                                    "path": identity["path"],
                                    "range": identity["range"],
                                    "mode": identity["mode"],
                                    "force": bool(identity["force"]),
                                    "stub": stub,
                                    "result": "stub" if stub else "full",
                                    "repeat_count": int(retrieval_seen[key]),
                                    "iteration": loop.iteration,
                                },
                            )
                except Exception:  # noqa: BLE001 - event tidak boleh crash
                    pass

            batch = self.executor.execute_tool_calls(
                tool_calls,
                on_start=_emit_tool_called,
                on_complete=_emit_tool_finished,
                cancel_check=self._cancel_requested,
            )

            # Hasil dipetakan kembali sesuai urutan input (tool_call id),
            # bukan urutan selesai. Payload None = tidak dieksekusi (cancel).
            for action, payload in zip(model_tool_calls, batch.payloads):
                if payload is None:
                    continue
                # Hasil tool SELALU dikirim sebagai pesan role "tool".
                self._record_tool_result(history, payload)
                # Checkpoint history (Tahap 1 penghematan token): snapshot
                # riwayat ke disk SETELAH tool call selesai (bukan tiap LLM
                # call) agar task yang dihentikan di tengah dapat dilanjutkan
                # tanpa mengulang inspeksi dari nol. Best-effort: kegagalan
                # menulis checkpoint tidak pernah menggagalkan task dan tidak
                # mengubah keputusan selesai/berhenti Agent.
                self._save_history_checkpoint(checkpoint_task_id, history)
                # Catat step untuk observability/penghitungan max_steps.
                # Ini bukan keputusan completion: agent tidak pernah dianggap
                # selesai berdasarkan jumlah step. Satu-satunya guard jumlah
                # step adalah emergency safety limit di atas while loop (FAILED,
                # bukan DONE) terhadap runaway infra; normal completion tetap
                # murni dari response LLM tanpa tool_calls.
                loop.record_action(self.executor.to_agent_action(action))
                loop.record_observation(self._tool_payload_to_observation(payload))
            if batch.cancelled:
                loop.cancel(self._cancel_reason())
                break

            # Response terpotong tetapi memuat tool call: tool call LENGKAP
            # sudah dieksekusi di atas (progres tidak hilang), jadi ini BUKAN
            # kasus runaway. Event truncation tetap diemit untuk observability
            # (payload bentuk lama dipertahankan), tetapi counter recovery dan
            # batas HANYA berlaku pada jalur response TANPA tool call (lihat
            # cabang `if not response.has_tool_calls` di atas) — satu-satunya
            # jalur yang me-`continue` TANPA memanggil `loop.record_action()`,
            # sehingga `loop.iteration` / guard `max_steps` TIDAK bertambah di
            # sana dan recovery WAJIB dibatasi eksplisit.
            if truncated:
                emit_event(
                    self.event_sink,
                    "provider_response_truncated",
                    {
                        "provider": response.provider
                        or getattr(self.provider, "name", ""),
                        "model": response.model or self._model_name(),
                        "finish_reason": response.finish_reason.value,
                        "completed_tool_calls": len(model_tool_calls),
                        "incomplete_tool_calls": int(
                            getattr(response, "incomplete_tool_calls", 0)
                        ),
                        "recovery": truncation_recoveries,
                        "limit": _MAX_TRUNCATION_RECOVERIES,
                        "phase": "tool_calls",
                    },
                )

            # BUG-2: bila batch tadi DIPOTONG karena anggaran `max_steps` habis,
            # sebagian tool call TIDAK PERNAH dijalankan. Task TIDAK boleh
            # dilanjutkan (dan TIDAK boleh ditandai DONE): hentikan deterministik
            # sebagai FAILED dengan alasan eksplisit bahwa batas max_steps
            # tercapai di tengah batch. Tool call yang sudah dijalankan tetap
            # tercatat lengkap (hasil role="tool" + step) sehingga riwayat tidak
            # inkonsisten; tidak ada tool call yang dijalankan dua kali karena
            # loop langsung berhenti di sini.
            if batch_budget_dropped:
                batch_budget_abort = True
                loop.fail(
                    f"Emergency safety limit tercapai: {int(loop.iteration)} "
                    f"langkah tool dieksekusi (max_steps={int(max_steps)}). Batch "
                    f"respons ini memuat {int(loop.iteration) + int(batch_budget_dropped)} "
                    f"tool call; {int(batch_budget_dropped)} tool call tambahan "
                    "TIDAK dijalankan karena anggaran habis. Loop dihentikan oleh "
                    "AETHER (infrastructure), bukan keputusan LLM; task TIDAK selesai."
                )
                emit_event(
                    self.event_sink,
                    "loop_safety_abort",
                    {
                        "max_steps": int(max_steps),
                        "iteration": int(loop.iteration),
                        "dropped_tool_calls": int(batch_budget_dropped),
                        "phase": "tool_calls",
                    },
                )
                break

        learning = self._learn_from_run(task, loop)
        # Evidence-Based Self-Verification: lampirkan ringkasan evidence
        # TERSTRUKTUR (fakta langkah). TIDAK mengubah teks final LLM (`result`)
        # maupun kontrak `status`; additive untuk consumer hasil runtime.
        evidence = self._verification_evidence(loop)
        # Change evidence NYATA (bila change evidence disuntikkan runtime):
        # daftar perubahan file yang benar-benar terdeteksi filesystem.
        # Additive — tidak mengubah `status`, `result`, atau keputusan loop.
        change_snapshot = self._change_evidence_snapshot()
        if change_snapshot is not None:
            evidence = dict(evidence)
            evidence["changed_files"] = change_snapshot.get("changes")
            counts = change_snapshot.get("counts")
            if isinstance(counts, dict):
                evidence["change_counts"] = counts
        if truncation_abort:
            # Fakta infrastruktur: loop dihentikan karena batas truncation
            # recovery tercapai. Additive — TIDAK mengubah `status` (tetap
            # FAILED dari `loop.fail()`) maupun keputusan completion.
            evidence = dict(evidence)
            evidence["truncation_abort"] = True
            evidence["truncation_recoveries"] = int(truncation_recoveries)
        if batch_budget_abort and not truncation_abort:
            # Fakta infrastruktur (BUG-2): loop dihentikan karena anggaran
            # `max_steps` habis DI TENGAH batch tool call. Additive — TIDAK
            # mengubah `status` (tetap FAILED dari `loop.fail()`) maupun
            # keputusan completion.
            evidence = dict(evidence)
            evidence["max_steps_abort"] = True
            evidence["max_steps"] = int(max_steps)
            evidence["max_steps_dropped_tool_calls"] = int(batch_budget_dropped)
        if completion_gate_abort:
            # Fakta BUG-4: loop dihentikan completion gate karena bukti validasi
            # tidak memadai setelah kesempatan recovery habis. Additive — TIDAK
            # mengubah `status` (tetap FAILED dari `loop.fail()`).
            evidence = dict(evidence)
            evidence["verification_gate_blocked"] = True
            evidence["verification_gate_reason"] = completion_gate_reason
            if completion_gate_failure_tool:
                evidence["last_failure_tool"] = completion_gate_failure_tool
            evidence["verification_recoveries"] = int(
                getattr(loop, "verification_recoveries", 0)
            )
            evidence["verification_recovery_limit"] = int(
                _MAX_VERIFICATION_RECOVERIES
            )
        # Pencatatan murni: hasil akumulasi komposisi token task ini. Additive
        # (tidak mengubah `result`, `status`, maupun pesan yang dikirim).
        context_composition_result = dict(token_composition)
        context_composition_result["summary"] = self._context_composition_summary(
            token_composition
        )
        context_composition_result["last"] = dict(token_composition.get("last") or {})
        context_composition_result["tool_results_by_tool"] = dict(
            token_composition.get("tool_results_by_tool") or {}
        )
        # Observability tool-group LAZY: grup aktif pada task ini (mis.
        # ["builtin", "unity"]) + baris siap-tampil "Tool groups: ...".
        # ADDITIVE — tidak mengubah `result`, `status`, maupun keputusan loop.
        if isinstance(evidence, dict):
            evidence["tool_groups"] = self.active_tool_groups()
            evidence["tool_groups_label"] = self._tool_groups_label()
        context_composition_result["tool_groups"] = self.active_tool_groups()
        context_composition_result["tool_groups_label"] = self._tool_groups_label()
        return OrchestratorResult(
            status=loop.status,
            result=loop.state.result,
            error=loop.state.error,
            iterations=loop.iteration,
            steps=loop.to_dict()["steps"],
            learning=learning,
            provider_error=provider_error,
            evidence=evidence,
            context_composition=context_composition_result,
        )

    def _record_tool_result(
        self, history: ConversationHistory, payload: ToolResultPayload
    ) -> None:
        """Catat hasil satu tool ke histori sebagai pesan role "tool".

        Backward compatible: hasil tool biasa tetap SATU pesan role "tool"
        (teks) seperti sebelumnya.

        ADDITIVE (Vision/multimodal): bila hasil tool membawa content part
        gambar (kunci ``MULTIMODAL_PARTS_KEY``, mis. dari tool ``view_image``),
        part gambar DIPISAHKAN dari teks: teks tetap menjadi pesan role "tool"
        (kontrak tool calling — pesan tool harus text-only), sedangkan part
        gambar dikirim sebagai pesan user multimodal LANJUTAN sehingga provider
        adapter menerjemahkannya menjadi input image (image_url / Ollama images).
        Dengan begitu Agent benar-benar MELIHAT gambar lewat mekanisme provider
        multimodal yang sudah ada, tanpa menumpahkan base64 ke pesan tool.
        """
        try:
            from agent_ai.tools.base import split_multimodal_parts

            cleaned_output, parts = split_multimodal_parts(payload.output)
        except Exception:  # noqa: BLE001 - bridge multimodal tidak boleh gagalkan task
            cleaned_output, parts = payload.output, None

        if not parts:
            # Tool Output Gate (Tahap 1 penghematan token): output tool BESAR
            # dipangkas di PINTU MASUK history. Output mentah disimpan ke file
            # cache dan history hanya menerima ringkasan + locator file. Output
            # kecil dan bukti kegagalan (`FAILED`/`Error`/`Traceback` dari
            # `run_command`) tetap mentah. Ini murni penyaringan teks SEBELUM
            # masuk history: tidak mengubah compaction di `core/history.py` dan
            # tidak mengubah keputusan selesai/berhenti Agent.
            gated_content = self._gate_tool_output_text(
                payload.tool_name, payload.to_content()
            )
            self._invalidate_stub_read_cache(payload.tool_name, gated_content)
            history.append_tool_result(
                payload.tool_call_id,
                payload.tool_name,
                gated_content,
            )
            return

        content = ToolResultPayload.stringify(cleaned_output)
        history.append_tool_result(payload.tool_call_id, payload.tool_name, content)
        # Pesan user lanjutan membawa gambar sebagai input multimodal. Pesan ini
        # TIDAK mengubah kontrak tool calling (assistant tool_calls -> tool ->
        # user) dan tidak mengubah keputusan LLM kapan task selesai.
        history.append_user_message(
            self._vision_content_message(cleaned_output), parts=parts
        )
        emit_event(
            self.event_sink,
            "vision_image_attached",
            {
                "tool": payload.tool_name,
                "parts": len(parts),
            },
        )

    # ------------------------------------------------------------------ #
    # Artefak per-task (`.aether/`) — helper best-effort
    # ------------------------------------------------------------------ #
    def _aether_task_id(self) -> Optional[str]:
        """task_id untuk artefak per-task (`.aether/...`) — best-effort.

        Sumber: atribut `task_id` (bila pemanggil menyuntikkannya) atau
        `response_log.task_id` (logger response project-local). Bila tidak ada
        sama sekali, kembalikan None (pemakai memakai fallback internal).
        TIDAK pernah melempar.
        """
        try:
            value = getattr(self, "task_id", None)
            if not value:
                value = getattr(self.response_log, "task_id", None)
            return str(value) if value else None
        except Exception:  # noqa: BLE001 - helper tidak boleh crash
            return None

    def _aether_root(self) -> Optional[Any]:
        """Root project target untuk artefak `.aether/` — best-effort.

        Urutan: `project_root` (disuntikkan pemanggil, mis. AgentRuntime) ->
        atribut root Project Brain. None = root TIDAK diketahui; pemakai
        (Tool Output Gate / checkpoint history) lalu JATUH ke `Path.cwd()`
        sebagai root (fail-safe, bukan fail-open) — lihat `_fallback_root` di
        `tool_output_gate` / `history_checkpoint`.
        """
        try:
            explicit = getattr(self, "project_root", None)
            if explicit:
                return explicit
            return resolve_bible_root(getattr(self, "brain", None))
        except Exception:  # noqa: BLE001 - helper tidak boleh crash
            return None

    @staticmethod
    def _log_gate_failure(tool_name: str, reason: Any, root: Any) -> None:
        """Fail-LOUD: catat kegagalan Tool Output Gate / checkpoint ke stderr.

        Dulu kegagalan ditelan diam-diam (fail-open tanpa jejak) sehingga
        penyebab gate tidak aktif sulit dilacak. Satu baris log ini membuat
        penyebabnya langsung terbaca. TIDAK pernah melempar.
        """
        try:
            import sys

            sys.stderr.write(
                f"[GATE FAIL] tool={tool_name} reason={reason} root={root}\n"
            )
            sys.stderr.flush()
        except Exception:  # noqa: BLE001 - logging tidak boleh menggagalkan task
            pass

    def _gate_tool_output_text(self, tool_name: str, content: str) -> str:
        """Lewatkan hasil tool ke Tool Output Gate (penyaring pintu masuk).

        Output kecil dikembalikan apa adanya; output besar disimpan ke file
        cache dan diganti ringkasan + locator. Kegagalan apa pun di gate ->
        `content` mentah DIKEMBALIKAN tetapi TIDAK lagi diam-diam: satu baris
        `[GATE FAIL]` ditulis ke stderr (fail-loud). TIDAK mengubah keputusan
        selesai/berhenti Agent.
        """
        try:
            from agent_ai.core.tool_output_gate import gate_tool_output

            gated, _locator = gate_tool_output(
                tool_name,
                content,
                task_id=self._aether_task_id(),
                root=self._aether_root(),
            )
            return gated if isinstance(gated, str) else content
        except Exception as exc:  # noqa: BLE001 - gate tidak boleh menggagalkan task
            self._log_gate_failure(tool_name, exc, self._aether_root())
            return content

    def _invalidate_stub_read_cache(self, tool_name: str, gated_content: str) -> None:
        """Lepas klaim 'rentang tersedia' bila hasil read_file DI-STUB gate.

        `ReadFileTool` mencatat rentang full-read sebagai 'sudah dikirim' -
        tetapi bila gate mengganti isinya dengan stub outline, isi MENTAH itu
        tidak ada di konteks. Tanpa pelepasan ini, `read_file(start_line=..)`
        berikutnya dijawab stub `already_available` alih-alih teks PERSIS yang
        dibutuhkan `edit_file`. Path-nya SAJA yang dilupakan (klaim search tetap).
        Best-effort: kegagalan di sini tidak boleh menggagalkan task.
        """
        if str(tool_name or "") != "read_file":
            return
        try:
            path = self._read_stub_path(gated_content)
            if not path:
                return
            registry = getattr(self.executor, "registry", None)
            cache = getattr(registry, "read_cache", None)
            if cache is None:
                return
            cache.forget_path(path)
        except Exception:  # noqa: BLE001 - helper tidak boleh crash
            pass

    def _save_history_checkpoint(self, task_id: Optional[str], history: Any) -> None:
        """Simpan snapshot history ke disk setelah tool call selesai.

        Best-effort: kegagalan menulis checkpoint TIDAK boleh menggagalkan
        task, tetapi TIDAK diam-diam: satu baris `[GATE FAIL]` ditulis ke
        stderr. Hanya dipanggil setelah tool call selesai (bukan tiap LLM call).
        """
        if not task_id:
            return
        try:
            from agent_ai.core.history_checkpoint import save_checkpoint

            save_checkpoint(task_id, history, root=self._aether_root())
        except Exception as exc:  # noqa: BLE001 - checkpoint tidak boleh crash
            self._log_gate_failure("history_checkpoint", exc, self._aether_root())
            return

    @staticmethod
    def _vision_content_message(output: Any) -> str:
        """Teks pendamping pesan multimodal (menyebut path bila tersedia)."""
        path = output.get("path") if isinstance(output, dict) else None
        if path:
            return (
                f"[view_image] Konten gambar dari '{path}' dilampirkan sebagai "
                "input multimodal; gunakan gambar ini untuk menjawab."
            )
        return (
            "[view_image] Konten gambar dilampirkan sebagai input multimodal; "
            "gunakan gambar ini untuk menjawab."
        )

    @staticmethod
    def _tool_payload_to_observation(payload: ToolResultPayload) -> AgentObservation:
        """Ubah ToolResultPayload menjadi AgentObservation (bookkeeping step).

        HANYA dipakai untuk mencatat step (observability). Tidak menentukan
        completion dan TIDAK pernah dikirim ke LLM: histori LLM memakai pesan
        role "tool" lewat ConversationHistory.

        Metadata meneruskan HANYA field yang MEMANG tersedia pada payload
        (output dict), termasuk `exit_code`, `outcome`, `success`, dan indikator
        kegagalan command (`command_failure`/`timeout`/`spawn_error`/`cancelled`).
        Nilai TIDAK dikarang: key hanya disertakan bila benar-benar ada.
        """
        output = payload.output
        metadata: Dict[str, Any] = {"tool": payload.tool_name}
        if isinstance(output, dict):
            for key in ("exit_code", "outcome", "success", "timed_out"):
                if key in output:
                    metadata[key] = output[key]
        if not payload.is_success:
            metadata["tool_error"] = True
        # Indikator kegagalan command HANYA bila payload benar-benar
        # menyatakannya (exit_code != 0 / outcome gagal / success=False).
        outcome = output.get("outcome") if isinstance(output, dict) else None
        if outcome in ("command_failure", "timeout", "spawn_error"):
            metadata["command_failure"] = True
        elif isinstance(output, dict):
            if output.get("success") is False and output.get("exit_code") is not None:
                metadata["command_failure"] = True

        if payload.is_success:
            return AgentObservation(
                content=output,
                success=True,
                metadata=metadata,
            )
        return AgentObservation(
            content=None,
            success=False,
            error=payload.to_content(),
            metadata=metadata,
        )

    def run_coding_task(self, task: str) -> CodingTask:
        """Jalankan task coding dan bungkus hasilnya sebagai CodingTask.

        Thin wrapper di atas run(); tidak mengubah logika loop. AgentLoop tetap
        mengelola iteration/action/observation.

        Returns:
            CodingTask (request, status, iterations, result, error, steps).
        """
        coding = CodingTask(request=task).start()
        result = self.run(task)
        if result.success:
            coding.complete(
                result=result.result,
                iterations=result.iterations,
                steps=result.steps,
            )
        else:
            coding.fail(
                error=result.error or "task gagal",
                iterations=result.iterations,
                steps=result.steps,
            )
        return coding

    # ------------------------------------------------------------------ #
    # Learning (opsional, terisolasi)
    # ------------------------------------------------------------------ #
    def _learn_from_run(self, task: str, loop: AgentLoop) -> Optional[Dict[str, Any]]:
        """Kirim ringkasan pekerjaan ke brain.learn (opsional).

        Learning error TIDAK menggagalkan task utama; kembalikan None bila
        brain tidak tersedia atau learning gagal.
        """
        if self.brain is None or not self.brain_learning:
            return None
        try:
            observations = self._build_observations(task, loop)
            if not observations:
                return None
            result = self.brain.learn(observations)
            return result.to_dict() if hasattr(result, "to_dict") else None
        except Exception:  # noqa: BLE001 - learning error harus terisolasi
            return None

    @staticmethod
    def _build_observations(task: str, loop: AgentLoop) -> List[str]:
        """Bangun observations ringkas dari task + hasil loop (bukan per step)."""
        observations: List[str] = [f"Task: {task}"]
        if loop.state.result:
            observations.append(f"Result: {loop.state.result}")
        if loop.state.error:
            observations.append(f"Error: {loop.state.error}")
        # Ringkas tool results yang relevan (bukan setiap internal step).
        for step in loop.to_dict()["steps"]:
            observation = step.get("observation") or {}
            if observation.get("success") and observation.get("content"):
                observations.append(f"Tool result: {observation['content']}")
        return observations


