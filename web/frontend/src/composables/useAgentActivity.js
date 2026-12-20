import { computed, reactive, ref } from "vue";
import { eventTimeMs } from "../timeUtils.js";
import {
  VALIDATING_STEP,
  activityPhaseIndex,
  addMilestone,
} from "../lifecycle.js";
import { isTerminalTaskStatus, shouldFollowStartedTask } from "../taskView.js";
import { playStatusSound } from "../audioRegistry.js";
import { buildAgentActivityCopy } from "../activityCopy.js";
// FIX: hang-reset — batas event (MAX_ACTIVITY) + snapshot tampilan terakhir.
import { limitEvents, loadViewSnapshot, saveViewSnapshot } from "../viewSnapshot.js";

// Event "aktivitas task": jenis event yang HANYA bermakna untuk Agent task
// (runtime/tool/lifecycle/reasoning). Event konsultasi Consultant memakai jenis
// yang SAMA (tool_called/tool_completed) tetapi TIDAK PERNAH membawa task_id,
// sehingga jenis ini dipakai sebagai diskriminator provenance di handleEvent:
// event aktivitas-task TANPA task_id = milik sesi Consultant -> dibuang dari
// feed Agent Activity (observability Consultant tetap hidup lewat stream
// consultant sendiri, ?session_id=).
export const TASK_ACTIVITY_EVENT_TYPES = new Set([
  "tool_called",
  "tool_completed",
  "observation_received",
  "tool_result",
  "agent_observation",
  "provider_request",
  "provider_response",
  "phase_changed",
  "validation_started",
  "validation_completed",
  "recovery_started",
  "recovery_completed",
  "agent_commentary",
  // Arahan tambahan dari user ("Kirim Arahan") — aktivitas task, jadi butuh
  // task_id seperti event aktivitas lain (dibuang bila tanpa task_id).
  "user_directive_sent",
  "user_directive_injected",
]);

// FIX: log-hilang — event TERMINAL task: feed live berhenti di sini, sehingga
// log + report yang sudah dimuat TIDAK boleh dilepas sebelum reload selesai
// mengisi yang baru (lihat handleEvent + reloadLastTaskFromLog).
export const TERMINAL_EVENT_TYPES = new Set([
  "task_completed",
  "task_failed",
  "task_cancelled",
]);

// Agent Activity + event state (#51).
//
// Bertanggung jawab atas: feed activity (live SSE atau history persistent log),
// deduplikasi event dari dua stream (global queue + task-scoped), runtime/
// validation/lifecycle activity phase milik task AKTIF, indikator reasoning,
// live filesystem change, dan kopi snapshot activity. Handler `handleEvent`
// adalah satu-satunya tempat event SSE #51 diubah menjadi state UI.
//
// Dependency di-inject dari composition root (tidak ada import composable lain
// -> tidak ada ketergantungan melingkar antar modul):
//   task                = task yang SEDANG dipantau (reactive).
//   timing              = { taskStartedAt, taskEndedAt } (ref).
//   changes             = { upsertChange, isAetherMetadata }.
//   queue               = { runningTaskId, releaseRunningTask, adoptRunningTask,
//                           isViewingRunningTask, deferredTaskIds, terminalTaskId }.
//   approvals           = { handleApprovalEvent, dropApprovalsForTask }.
//   bumpQueueRefresh    = naikkan penanda refresh QueuePanel.
//   refreshTaskHistory  = muat ulang daftar History (setelah task terminal).
//   clearReport         = kosongkan report task sebelumnya saat workspace reset.
//   getCopyMeta         = metadata Agent Card untuk tombol Copy Activity.
export function useAgentActivity({
  task,
  timing,
  changes,
  queue,
  approvals,
  bumpQueueRefresh,
  refreshTaskHistory,
  clearReport,
  // FIX: hang-reset — DI tambahan (opsional, guard typeof di bawah):
  //   getReport      = baca currentReport yang sekarang (untuk snapshot).
  //   setReport      = pasang report hasil snapshot (tampilan saja).
  //   closeTaskStream= tutup EventSource task-scoped yang sudah terminal.
  getReport,
  setReport,
  closeTaskStream,
  getCopyMeta,
  reloadLastTask,
}) {
  const { taskStartedAt, taskEndedAt } = timing;
  // Kontrak DI dengan useChanges(): SEMUA helper di bawah WAJIB ada di objek
  // `changes`. Pelanggaran kontrak ini pernah membuat `case "change_detected"`
  // melempar TypeError (`isAetherMetadata is not a function`) sehingga event
  // perubahan dibuang dan panel Changes tetap 0 files. Kontrak dikunci oleh
  // regression test (changesPanelFlow.test.mjs).
  const { upsertChange, isAetherMetadata, parseChangeEvent } = changes;
  let changeHelpersWarned = false;
  function markChangeHelpersBroken() {
    if (changeHelpersWarned) return;
    changeHelpersWarned = true;
    // Best-effort, tanpa data sensitif (hanya nama modul) & tanpa menghentikan
    // handler: event lain tetap diproses.
    // eslint-disable-next-line no-console
    console.error("[aether] useChanges() tidak menyediakan helper perubahan lengkap.");
  }
  const {
    runningTaskId,
    releaseRunningTask,
    adoptRunningTask,
    isViewingRunningTask,
    deferredTaskIds,
    terminalTaskId,
  } = queue;
  const { handleApprovalEvent, dropApprovalsForTask } = approvals;

  const events = ref([]);
  // Activity dari persistent log (Activity API). null = pakai live events (SSE).
  const historyEvents = ref(null);
  // FIX: hang-reset — penanda generasi tampilan:
  //   currentViewTaskId = task yang datanya SEDANG ditampilkan,
  //   loadGeneration    = naik setiap reset / pindah task / reload baru,
  // sehingga hasil fetch async yang sudah BASI bisa dibuang (tidak menimpa
  // state task yang baru).
  const currentViewTaskId = ref("");
  const loadGeneration = ref(0);
  // Data task terakhir yang sudah dimuat (fallback tampilan, BUKAN sumber
  // kebenaran — data asli tetap di backend /.aether/log).
  const lastCompletedHistory = ref(null);
  const lastCompletedReport = ref(null);
  // Daftar history LENGKAP di memori; yang dirender hanya MAX_ACTIVITY terakhir.
  const historyEventsFull = ref(null);

  // State task/workspace (diisi dari #50 + #51).
  const runtime = reactive({ phase: "", activity: "", provider: "", model: "", tool: "" });
  const validation = reactive({ state: "pending" });

  // Activity Phase (UI) — aktivitas NYATA Agent dari event `phase_changed` (Task 1).
  // Hanya nilai planning/inspecting/editing/running/validating yang masuk ke sini;
  // nilai internal runtime (replan/provider_fallback) TIDAK dipakai untuk lifecycle.
  const activityPhase = ref("");
  // Milestone lifecycle yang SUDAH pernah dicapai (index step 0..5). Tetap `done`
  // walau current phase kembali ke step sebelumnya (Agent boleh mundur aktivitas).
  const lifecycleMilestones = ref([]);

  // Live "Agent reasoning." indicator: true HANYA selama AETHER menunggu respons
  // LLM. Dikendalikan event SSE EXISTING: provider_request (mulai) /
  // provider_response (selesai/error), dengan terminal event sebagai pengaman.
  const isReasoning = ref(false);

  // Penanda refresh File Explorer (dinaikkan setelah agent selesai membuat file).
  const explorerRefresh = ref(0);
  // Live filesystem change terakhir (dari event change_detected) untuk update
  // INCREMENTAL File Explorer tanpa full reload. `seq` memastikan setiap event
  // tetap memicu walau isinya sama.
  const liveFsChange = ref(null);
  let liveFsChangeSeq = 0;

  // Rolling window frontend untuk feed SSE live. Bukan pagination/history tanpa
  // batas: window dibatasi, sedangkan history lengkap dibaca dari .aether/log/
  // via Activity API saat membuka task lama.
  const MAX_ACTIVITY = 500;

  // FIX: hang-reset — batas MAX_ACTIVITY BERLAKU JUGA untuk historyEvents
  // (bukan cuma live events). Log > 500 hanya merender 500 event TERAKHIR;
  // sisanya tetap di memori (historyEventsFull) dan dapat dibuka lewat tombol
  // "Load older" (loadOlderHistory).
  function setHistoryEvents(list) {
    const arr = Array.isArray(list) ? list : [];
    historyEventsFull.value = arr.length ? arr : null;
    historyEvents.value = arr.length ? limitEvents(arr, MAX_ACTIVITY) : null;
  }

  const historyOlderCount = computed(() => {
    const full = historyEventsFull.value;
    const shown = historyEvents.value;
    if (!full || !shown) return 0;
    return Math.max(0, full.length - shown.length);
  });

  function loadOlderHistory(step = MAX_ACTIVITY) {
    const full = historyEventsFull.value;
    if (!Array.isArray(full) || !full.length) return;
    const shown = historyEvents.value ? historyEvents.value.length : 0;
    const want = Math.min(full.length, shown + Math.max(1, step));
    if (want <= shown) return;
    historyEvents.value = full.slice(full.length - want);
  }

  // The queue stream and task stream intentionally overlap for the viewed task.
  // SSE carries a globally stable event_id (and a store sequence fallback), so
  // use that identity rather than event shape/content: identical tool calls are
  // legitimate and must not be collapsed merely because their payload matches.
  // Dedup key includes task_id to avoid cross-task collisions (defensive).
  const handledEventIds = new Set();
  const MAX_HANDLED_EVENT_IDS = 2000;
  function isDuplicateEvent(evt) {
    const id = evt && (evt.event_id || evt.id);
    const sequence = evt && evt.sequence;
    const taskId = evt && evt.task_id;
    if (id == null && sequence == null) return false;
    const key = id != null
      ? `id:${taskId || "global"}:${id}`
      : `seq:${taskId || "global"}:${sequence}`;
    if (handledEventIds.has(key)) return true;
    handledEventIds.add(key);
    if (handledEventIds.size > MAX_HANDLED_EVENT_IDS) {
      handledEventIds.delete(handledEventIds.values().next().value);
    }
    return false;
  }

  function pushRolling(list, item, max) {
    list.push(item);
    if (list.length > max) list.splice(0, list.length - max);
  }

  // Event yang ditampilkan Agent Activity: live SSE atau history dari API.
  const activityEvents = computed(() => historyEvents.value || events.value);

  // Reasoning status hanya relevan untuk alur LIVE (bukan saat menampilkan
  // activity task lama dari persistent log). Sumber tetap satu: isReasoning.
  const showReasoning = computed(() => isReasoning.value && !historyEvents.value);

  // Event hanya boleh mengubah timing task yang SEDANG ditampilkan (stream bisa
  // saja membawa event task lain).
  function isCurrentTaskEvent(evt) {
    return Boolean(evt && evt.task_id && task.id && evt.task_id === task.id);
  }

  // --- Copy Agent Activity (button di header card) ----------------------------
  // Snapshot teks dibangun frontend-only dari data activity yang SUDAH ditampilkan
  // (activityEvents) + metadata Agent Card yang sudah dihitung. Bukan sumber data
  // baru, bukan panggilan backend.
  const activityCopied = ref(false);
  let activityCopyTimer = null;

  async function copyAgentActivity() {
    const text = buildAgentActivityCopy({
      events: activityEvents.value || [],
      meta: getCopyMeta(),
    });
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
    } catch (e) {
      return; // clipboard tidak tersedia (http non-secure) -> abaikan diam-diam
    }
    activityCopied.value = true;
    if (activityCopyTimer) clearTimeout(activityCopyTimer);
    activityCopyTimer = setTimeout(() => {
      activityCopied.value = false;
      activityCopyTimer = null;
    }, 1400);
  }

  function clearActivityCopyTimer() {
    if (activityCopyTimer) clearTimeout(activityCopyTimer);
    activityCopyTimer = null;
  }

  function handleEvent(evt) {
    if (!evt || !evt.event_type) return;

    // Approval (ASK) bersifat GLOBAL (satu queue/task lintas project): action
    // ditahan pada task mana pun harus tetap bisa di-Allow/Deny. Ditangani
    // SEBELUM filter task di bawah, dan selalu tertaut ke task_id payload-nya
    // sehingga approval TIDAK tertukar antar task. Approval juga tidak
    // didedup (bisa berulang untuk task yang sama).
    if (evt.event_type === "approval_requested" || evt.event_type === "approval_resolved") {
      handleApprovalEvent(evt);
      return;
    }

    // SSE dapat dikirim dua kali untuk event yang SAMA: stream global queue
    // (tanpa task_id filter) dan stream task-scoped (task_id filter). Keduanya
    // dapat event yang sama -> deduplikasi berdasarkan event_id/sequence
    // (stabil & global) agar tiap event diproses tepat satu kali. Hanya dilakukan
    // SETELAH approval (approval tidak butuh dedup).
    if (isDuplicateEvent(evt)) return;

    // Queue events (global, tidak task-scoped): task_queued, task_started.
    // Dipakai untuk refresh QueuePanel dan badge sidebar secara reactive.
    // Arahan user (user_directive_sent/injected) ikut memicu refresh ringan
    // agar penanda "arahan menunggu" di panel task tetap akurat.
    if (
      evt.event_type === "task_queued" ||
      evt.event_type === "task_started" ||
      evt.event_type === "user_directive_sent" ||
      evt.event_type === "user_directive_injected"
    ) {
      bumpQueueRefresh();
    }

    // Stream SSE bersifat GLOBAL (satu queue global AETHER): event untuk task
    // LAIN tidak boleh mengubah Task Card/Agent Activity/runtime task yang sedang
    // dipantau — inilah mekanisme bug "UI ikut pindah ke Task B yang masih
    // pending lalu Agent seolah berhenti". PENGECUALIAN: task yang KITA antrikan
    // BENAR-BENAR mulai running setelah task sebelumnya selesai -> UI mengikuti.
    const viewedId = task.id || "";
    const evtTaskId = evt.task_id || "";
    if (evtTaskId && viewedId && evtTaskId !== viewedId) {
      if (
        evt.event_type === "task_started" &&
        shouldFollowStartedTask({
          startedTaskId: evtTaskId,
          viewedTaskId: viewedId,
          isViewingRunning: isViewingRunningTask(),
          viewingHistory: Boolean(historyEvents.value),
          deferredTaskIds,
        })
      ) {
        { // teks + executionMode dibaca SEBELUM adoptRunningTask menghapus entri deferred.
          const deferred = deferredTaskIds.get(evtTaskId);
          const dText = typeof deferred === "string" ? deferred : (deferred && deferred.task) || "";
          const dMode = typeof deferred === "object" && deferred ? deferred.executionMode : null;
          adoptRunningTask(evtTaskId, dText, dMode);
        }
        // lanjut: proses event task_started untuk task yang baru diadopsi.
      } else if (evt.event_type !== "change_detected") {
        // Change events are task-scoped data even when their task is not viewed;
        // let them reach the handler below so useChanges can update that task's
        // bucket and the filesystem explorer can react incrementally.
        return;
      }
    }

    // Provenance (WAJIB): event "aktivitas task" (runtime/tool/lifecycle) hanya
    // masuk feed Agent Activity bila membawa task_id. Event runtime Consultant
    // memakai jenis yang sama (tool_called/tool_completed) TANPA task_id, dan
    // stream global frontend tidak difilter -> tanpa guard ini tool konsultasi
    // TAMPIL sebagai baris aktivitas Agent. Ditempatkan SETELAH approval + dedup
    // + queue refresh + filter isolasi task, dan SEBELUM pushRolling/switch,
    // sehingga state task (status/lifecycle/timing/audio) tidak tersentuh.
    // Event global yang SAH tanpa task_id (task_queued, task_started, approval_*)
    // serta change_detected TETAP lolos seperti sebelumnya.
    if (TASK_ACTIVITY_EVENT_TYPES.has(evt.event_type) && !evt.task_id) {
      return;
    }

    // Event live untuk task aktif -> tampilkan alur SSE (bukan history lama).
    // FIX: log-hilang — untuk event TERMINAL (task_completed/failed/cancelled)
    // historyEvents + historyEventsFull DITAHAN dulu: reloadLastTaskLog belum
    // selesai mengisi log baru, dan stream task-scoped langsung ditutup. Kalau
    // di-null-kan di sini, Agent Activity + Final Report task ini hilang sesaat
    // (placeholder kosong) sebelum reload datang. Pelepasan ditangani
    // reloadLastTaskFromLog setelah reload sukses (atau rollback bila gagal).
    if (
      evt.task_id &&
      task.id &&
      evt.task_id === task.id &&
      !TERMINAL_EVENT_TYPES.has(evt.event_type) &&
      // FIX: log-hilang-2 — task yang SUDAH terminal masih bisa menerima event
      // non-terminal SETELAH task_completed: backend menjalankan consistency
      // scan ChangeTracker di execution.py:648-669 dan memancarkan ratusan
      // `change_detected` seusai event terminal. Event itu membawa task_id yang
      // sama, sehingga tanpa guard ini blok di bawah me-null-kan historyEvents +
      // historyEventsFull yang baru saja dimuat reloadLastTaskLog -> Agent
      // Activity + Final Report kosong tepat setelah task selesai.
      !isTerminalTaskStatus(task.status)
    ) {
      historyEvents.value = null;
      // FIX: hang-reset — history penuh ikut dilepas (kembali ke feed live).
      historyEventsFull.value = null;
    }
    pushRolling(events.value, evt, MAX_ACTIVITY);
    const p = evt.payload || {};

    switch (evt.event_type) {
      case "task_started":
        task.status = "running";
        // Task baru mulai: pastikan reasoning status task sebelumnya sudah bersih.
        isReasoning.value = false;
        // Task ini BENAR-BENAR mulai running -> jadikan target tombol Stop.
        runningTaskId.value = evt.task_id || runningTaskId.value || "";
        runtime.activity = "Starting task";
        // Timer Task Card mulai dari timestamp START eksekusi (bukan saat card
        // dibuat). Diset SEKALI: reactive update/SSE berikutnya tidak me-reset.
        if (isCurrentTaskEvent(evt) && taskStartedAt.value == null) {
          taskStartedAt.value = eventTimeMs(evt);
        }
        // task_started -> lifecycle step pertama aktif (Planning). Activity phase
        // dari `phase_changed` akan menggantikannya begitu aktivitas nyata terjadi.
        activityPhase.value = "planning";
        lifecycleMilestones.value = addMilestone(lifecycleMilestones.value, 0);
        // Audio feedback HANYA saat task BENAR-BENAR mulai berjalan (transisi
        // status nyata), bukan saat user klik Run Task/Send. Dedup di
        // audioRegistry mencegah dobel-putar bila event running diterima ulang.
        playStatusSound("running");
        break;
      case "phase_changed": {
        // Activity phase (Task 1) menggerakkan lifecycle. Nilai internal runtime
        // (replan/provider_fallback) DIABAIKAN di sini: hanya phase yang dikenal
        // yang mengubah current step + mencatat milestone.
        const phaseIdx = activityPhaseIndex(p.phase);
        if (phaseIdx >= 0) {
          activityPhase.value = String(p.phase).trim().toLowerCase();
          lifecycleMilestones.value = addMilestone(lifecycleMilestones.value, phaseIdx);
        }
        if (p.phase) {
          // Dipertahankan untuk fitur UI lain yang masih memakai runtime.phase.
          runtime.phase = p.phase;
          runtime.activity = p.phase;
        }
        break;
      }
      case "provider_request":
        if (p.provider) runtime.provider = p.provider;
        if (p.model) runtime.model = p.model;
        // AETHER mulai menunggu respons LLM -> tampilkan SATU reasoning status.
        // Dipanggil berulang kali pun tetap satu elemen (state boolean), bukan
        // entri activity/log baru.
        isReasoning.value = true;
        break;
      case "provider_response":
        if (p.provider) runtime.provider = p.provider;
        if (p.model) runtime.model = p.model;
        // Respons LLM diterima (atau error provider) -> hentikan reasoning status.
        isReasoning.value = false;
        break;
      case "tool_called":
        if (p.tool) {
          runtime.tool = p.tool;
          runtime.activity = `Running ${p.tool}`;
        }
        break;
      case "tool_completed":
        // Tool events tampil di Agent Activity (unified timeline).
        break;
      case "observation_received":
        // Observation mentah tidak ditampilkan (hindari dump isi file panjang).
        break;
      case "validation_started":
        validation.state = "running";
        task.status = "validating";
        // Mekanisme validation EXISTING (backend) -> Validating. Bukan tebakan
        // dari terminal command: event ini memang menandakan validasi berjalan.
        activityPhase.value = "validating";
        lifecycleMilestones.value = addMilestone(lifecycleMilestones.value, VALIDATING_STEP);
        break;
      case "validation_completed":
        validation.state = p.success === false ? "err" : "ok";
        break;
      case "recovery_started":
        runtime.activity = "Recovery started";
        break;
      case "recovery_completed":
        runtime.activity = "Recovery completed";
        break;
      case "change_detected": {
        // Normalisasi bentuk event lewat SATU parser canonical (SSE live
        // memakai `payload`, Task Log/Activity API memakai `data`). Path yang
        // kosong/tidak valid -> parseChangeEvent mengembalikan null sehingga
        // TIDAK pernah ada baris "hantu" di Changes.
        if (
          typeof parseChangeEvent !== "function" ||
          typeof upsertChange !== "function" ||
          typeof isAetherMetadata !== "function"
        ) {
          // Kontrak DI rusak: jangan diam-diam membuang perubahan, tapi juga
          // jangan crash-loop. Diberi sinyal sekali (tanpa data sensitif).
          markChangeHelpersBroken();
          break;
        }
        const parsed = parseChangeEvent(evt);
        // Sembunyikan `.aether/**` di daftar Changes (metadata internal AETHER).
        if (parsed && !isAetherMetadata(parsed.change.path)) {
          // Bucket = task_id pada EVENT (isolasi antar-task). Fallback ke task
          // yang sedang dilihat HANYA bila event tidak membawa task_id.
          const bucketId = parsed.task_id || task.id || "";
          if (bucketId) {
            // Upsert (bukan push buta): satu file = satu baris, file yang diedit
            // berkali-kali memperbarui barisnya. Changes panel ikut update live.
            upsertChange(parsed.change, bucketId);
          }
          // Update File Explorer secara INCREMENTAL (refresh direktori terdampak
          // saja; expanded/selected dipertahankan), TANPA menunggu task selesai.
          liveFsChange.value = {
            seq: ++liveFsChangeSeq,
            path: parsed.change.path,
            kind: parsed.change.kind,
            old_path: parsed.change.old_path || "",
          };
        }
        break;
      }
      case "task_completed":
        task.status = "completed";
        // Task selesai -> reasoning status harus benar-benar berhenti.
        isReasoning.value = false;
        runtime.activity = "";
        // Timer Task Card berhenti pada status final (durasi terkunci).
        if (isCurrentTaskEvent(evt) && taskEndedAt.value == null) {
          taskEndedAt.value = eventTimeMs(evt);
        }
        // Refresh File Explorer setelah agent selesai (file baru terlihat).
        explorerRefresh.value += 1;
        // Task terminal: lepas target tombol Stop SECARA SINKRON (tombol langsung
        // hilang), baru refresh antrian untuk memilih task running berikutnya.
        terminalTaskId.value = evt.task_id || task.id || "";
        releaseRunningTask(terminalTaskId.value);
        // FIX: hang-reset — task selesai -> tutup EventSource task-scoped.
        closeTerminalTaskStream(terminalTaskId.value);
        bumpQueueRefresh();
        playStatusSound("completed");
        refreshTaskHistory();
        dropApprovalsForTask(evt.task_id || task.id || "");
        // Task selesai: JANGAN biarkan Agent Activity jatuh ke placeholder kosong.
        // Muat ulang activity + report task terakhir dari persistent log
        // (backend tetap sumber kebenaran; frontend hanya proyeksi).
        reloadLastTaskFromLog(evt.task_id || task.id || "");
        break;
      case "task_failed":
        task.status = "failed";
        // Task gagal -> hentikan reasoning status.
        isReasoning.value = false;
        // Timer Task Card berhenti pada status final (durasi terkunci).
        if (isCurrentTaskEvent(evt) && taskEndedAt.value == null) {
          taskEndedAt.value = eventTimeMs(evt);
        }
        // Task terminal: tombol Stop langsung hilang (sinkron, tanpa race).
        terminalTaskId.value = evt.task_id || task.id || "";
        releaseRunningTask(terminalTaskId.value);
        // FIX: hang-reset — task gagal -> tutup EventSource task-scoped.
        closeTerminalTaskStream(terminalTaskId.value);
        bumpQueueRefresh();
        playStatusSound("failed");
        refreshTaskHistory();
        dropApprovalsForTask(evt.task_id || task.id || "");
        reloadLastTaskFromLog(evt.task_id || task.id || "");
        break;
      case "task_cancelled":
        task.status = "cancelled";
        // Task dibatalkan -> hentikan reasoning status (tidak ada animasi nyangkut).
        isReasoning.value = false;
        // Execution benar-benar berhenti -> indikator Agent kembali idle.
        runtime.activity = "";
        runtime.tool = "";
        // Timer Task Card berhenti pada status final (durasi terkunci).
        if (isCurrentTaskEvent(evt) && taskEndedAt.value == null) {
          taskEndedAt.value = eventTimeMs(evt);
        }
        // Task terminal: tombol Stop langsung hilang (sinkron, tanpa race).
        terminalTaskId.value = evt.task_id || task.id || "";
        releaseRunningTask(terminalTaskId.value);
        // FIX: hang-reset — task dibatalkan -> tutup EventSource task-scoped.
        closeTerminalTaskStream(terminalTaskId.value);
        bumpQueueRefresh();
        playStatusSound("cancelled");
        refreshTaskHistory();
        dropApprovalsForTask(evt.task_id || task.id || "");
        reloadLastTaskFromLog(evt.task_id || task.id || "");
        break;
      default:
        break;
    }
  }

  // Task terminal (completed/failed/cancelled): Agent Activity TIDAK boleh jatuh
  // ke placeholder kosong hanya karena feed live berhenti. Panggil loader
  // persistent log (DI dari useTaskLifecycle) untuk memuat ulang activity +
  // report task terakhir. Guard typeof: kontrak DI lama (tanpa loader) tetap aman.
  function reloadLastTaskFromLog(taskId) {
    if (typeof reloadLastTask !== "function") return;
    if (!taskId) return;
    // FIX: hang-reset — task yang SEDANG ditampilkan = task yang laporannya
    // dimuat ulang; penanda tampilan harus menunjuk task ini (kalau belum).
    if (!currentViewTaskId.value && task.id === taskId) currentViewTaskId.value = taskId;
    // FIX: log-hilang — log + report LAMA ditahan sampai reload sukses mengisi
    // yang baru. Bila reload GAGAL (promise ditolak), yang lama dikembalikan
    // (tidak dibiarkan null / kosong). Promise ditolak = tidak ada pengisian
    // baru; bila resolve, setHistoryEvents sudah memasang log baru (atau log
    // lama dipertahankan karena API tidak mengembalikan event).
    let pending;
    try {
      pending = reloadLastTask(taskId);
    } catch (e) {
      return;
    }
    if (pending && typeof pending.then === "function") {
      pending.then(undefined, () => {
        // Rollback: tampilan masih task ini -> jangan biarkan kosong.
        if (currentViewTaskId.value && currentViewTaskId.value !== taskId) return;
        const cached = viewCache.get(taskId);
        const kept = asEventList(historyEventsFull.value) || asEventList(historyEvents.value);
        if (!kept || !kept.length) {
          const fallback = cached && asEventList(cached.historyEvents);
          if (fallback && fallback.length) setHistoryEvents(fallback);
        }
        const reportKept = currentReportSnapshot();
        if (!reportKept && cached && cached.report && typeof setReport === "function") {
          setReport(cached.report);
        }
      });
    }
  }

  // FIX: hang-reset — EventSource task-scoped milik task yang sudah TERMINAL
  // wajib ditutup (tidak dibiarkan terbuka / auto-reconnect tanpa batas).
  // Stream global queueSource tetap hidup (lihat useEventStream).
  function closeTerminalTaskStream(taskId) {
    if (typeof closeTaskStream !== "function") return;
    closeTaskStream(taskId);
  }

  // FIX: hang-reset — penanda generasi: mulai menampilkan task lain (buka
  // history / adopsi task). Semua hasil fetch generasi sebelumnya jadi basi.
  function beginView(taskId) {
    currentViewTaskId.value = taskId || "";
    loadGeneration.value += 1;
    return loadGeneration.value;
  }

  function bumpLoadGeneration() {
    loadGeneration.value += 1;
    return loadGeneration.value;
  }

  // Apakah hasil fetch (generation `gen`, milik `taskId`) MASIH relevan?
  function isCurrentGeneration(gen, taskId = "") {
    if (gen !== loadGeneration.value) return false;
    const viewed = currentViewTaskId.value;
    if (viewed && taskId && viewed !== taskId) return false;
    return true;
  }

  function currentReportSnapshot() {
    if (typeof getReport !== "function") return null;
    const value = getReport();
    return typeof value === "string" && value ? value : null;
  }

  // FIX: sse-close-reset — CACHE per taskId: log + laporan task yang sudah
  // diterima/dimuat TIDAK ikut hilang saat task-scoped stream ditutup atau saat
  // user pindah/buka task lain. Tampilan saja; backend tetap sumber kebenaran.
  const viewCache = new Map();

  // FIX: hang-reset — simpan SNAPSHOT TAMPILAN (taskId + history terbatas +
  // report) ke sessionStorage. Tampilan saja; data asli tetap di backend.
  function saveCurrentViewSnapshot(taskId = "") {
    const snap = {
      taskId: taskId || currentViewTaskId.value || task.id || "",
      historyEvents: asEventList(historyEventsFull.value) || asEventList(historyEvents.value) || asEventList(events.value) || [],
      report: currentReportSnapshot(),
    };
    // FIX: sse-close-reset — simpan juga ke cache per taskId.
    if (snap.taskId && (snap.historyEvents.length || snap.report)) {
      viewCache.set(snap.taskId, snap);
    }
    saveViewSnapshot(snap);
  }

  // FIX: sse-close-reset-bug — data iterable WAJIB array (bukan undefined/null).
  // Sebelum ini nilai undefined dari cache / API langsung di-spread/for-of
  // sehingga melempar "TypeError: undefined is not iterable" tepat setelah
  // `[sse] close task-scoped stream` (restoreCachedView dipanggil dengan
  // taskId yang belum pernah disimpan ke viewCache).
  function asEventList(value) {
    if (Array.isArray(value)) return value;
    return null;
  }

  // FIX: sse-close-reset — pulihkan log + laporan sebuah task dari cache
  // per taskId (fallback instan saat pindah task / setelah stream ditutup).
  // Tidak menaikkan generation: fetch backend sesudahnya tetap boleh menimpa.
  // FIX: sse-close-reset-bug — cache tidak ada / isinya undefined TIDAK boleh
  // meledak: kembalikan null (aman), pemanggil lalu fallback ke fetch 1x.
  function restoreCachedView(taskId = "") {
    if (!taskId) return null;
    const cached = viewCache.get(taskId);
    if (!cached || typeof cached !== "object") return null;
    const cachedEvents = asEventList(cached.historyEvents) || [];
    if (cachedEvents.length) setHistoryEvents(cachedEvents);
    if (cached.report && typeof setReport === "function") setReport(cached.report);
    return cached;
  }

  // FIX: hang-reset — pulihkan snapshot tampilan terakhir saat App.vue mount
  // (hanya bila tidak ada task yang berjalan) supaya Workbench tidak kosong.
  function restoreViewSnapshot() {
    const snap = loadViewSnapshot();
    if (!snap) return null;
    const hasData = Boolean(snap.taskId) || (snap.historyEvents || []).length > 0 || Boolean(snap.report);
    if (!hasData) return null;
    if (snap.taskId) {
      currentViewTaskId.value = snap.taskId;
      // Task tampilan = task terakhir yang dilihat (status TIDAK dikarang;
      // sumber kebenaran status tetap backend / queue).
      if (!task.id) task.id = snap.taskId;
    }
    if ((snap.historyEvents || []).length) setHistoryEvents(snap.historyEvents);
    if (snap.report && typeof setReport === "function") setReport(snap.report);
    loadGeneration.value += 1;
    return snap;
  }

  // `options.taskId` = task TUJUAN setelah reset (dari adoptRunningTask /
  // submitTask / closeProject).
  function resetWorkspace(options = {}) {
    const nextTaskId = (options && options.taskId) || "";
    // FIX: hang-reset — penanda tampilan; fallback ke task.id yang ditampilkan.
    const viewedId = currentViewTaskId.value || task.id || "";
    const loadedHistory = historyEventsFull.value || historyEvents.value || null;
    const loadedReport = currentReportSnapshot();

    // FIX: hang-reset — SEBELUM menghapus apa pun, snapshot tampilan terakhir
    // disimpan ke sessionStorage + variabel lastCompleted*.
    // FIX: viewcache-gap — snapshot ini WAJIB masuk viewCache juga (bukan cuma
    // saveViewSnapshot/sessionStorage), supaya restoreCachedView(taskId) untuk
    // task ini masih menemukan log+report setelah workspace direset.
    const snapshot = {
      taskId: viewedId,
      historyEvents: loadedHistory || events.value || [],
      report: loadedReport,
    };
    saveViewSnapshot(snapshot);
    if (snapshot.taskId && (snapshot.historyEvents.length || snapshot.report)) {
      viewCache.set(snapshot.taskId, snapshot);
    }
    if (loadedHistory && loadedHistory.length) {
      lastCompletedHistory.value = limitEvents(loadedHistory, MAX_ACTIVITY);
    }
    if (loadedReport) lastCompletedReport.value = loadedReport;

    // FIX: hang-reset — reset untuk task yang SAMA dengan task yang datanya baru
    // dimuat (mis. self-adopt Task A tepat setelah task_completed) TIDAK boleh
    // menghapus historyEvents + currentReport. Hanya state live yang direset.
    if (nextTaskId && nextTaskId === viewedId) {
      // eslint-disable-next-line no-console
      console.log(`[reset] keep log+report task ${nextTaskId} (task sama, tidak direset)`);
      events.value = [];
      validation.state = "pending";
      runtime.phase = "";
      runtime.activity = "";
      runtime.provider = "";
      runtime.model = "";
      runtime.tool = "";
      isReasoning.value = false;
      liveFsChange.value = null;
      loadGeneration.value += 1;
      return;
    }

    events.value = [];
    // changesByTask TIDAK dihapus di sini — data per-task dipertahankan.
    // Hanya historyEvents/currentReport/runtime/lifecycle yang direset.
    historyEvents.value = null;
    historyEventsFull.value = null;
    if (typeof clearReport === "function") clearReport();
    validation.state = "pending";
    runtime.phase = "";
    runtime.activity = "";
    runtime.provider = "";
    runtime.model = "";
    runtime.tool = "";
    // Task baru/workspace kosong -> lifecycle kembali ke awal (belum ada aktivitas).
    activityPhase.value = "";
    lifecycleMilestones.value = [];
    // Workspace direset untuk task baru -> tidak ada reasoning status tersisa.
    isReasoning.value = false;
    liveFsChange.value = null;
    // Task baru/workspace kosong -> reset timing Task Card + hentikan timer.
    timing.resetTiming();
    // Generasi baru: hasil fetch task sebelumnya tidak boleh menimpa state ini.
    currentViewTaskId.value = nextTaskId;
    loadGeneration.value += 1;
  }

  return {
    events,
    historyEvents,
    // FIX: hang-reset — window history (MAX_ACTIVITY) + penanda generasi
    // tampilan + snapshot tampilan terakhir.
    historyEventsFull,
    setHistoryEvents,
    historyOlderCount,
    loadOlderHistory,
    currentViewTaskId,
    loadGeneration,
    beginView,
    bumpLoadGeneration,
    isCurrentGeneration,
    lastCompletedHistory,
    lastCompletedReport,
    saveCurrentViewSnapshot,
    restoreCachedView,
    restoreViewSnapshot,
    runtime,
    validation,
    activityPhase,
    lifecycleMilestones,
    isReasoning,
    explorerRefresh,
    liveFsChange,
    activityEvents,
    showReasoning,
    activityCopied,
    copyAgentActivity,
    clearActivityCopyTimer,
    isDuplicateEvent,
    handleEvent,
    resetWorkspace,
  };
}
