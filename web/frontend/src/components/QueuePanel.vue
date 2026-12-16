<script setup>
// AETHER Task List / Queue panel (UI).
//
// Panel ini adalah SALAH SATU UI dari SATU queue GLOBAL AETHER. Sumber data =
// TaskRecord in-memory backend (GET /api/tasks/queue), sama dengan yang dibaca
// Agent Workbench nanti. TIDAK ada TaskManager/queue subsystem kedua.
//
// Pada tahap ini belum ada scheduler serial: queue_state (pending/running/
// disabled/done) adalah proyeksi UI + niat user (disable = jangan dieksekusi).
// Disable != Cancel: Stop task RUNNING tetap memakai cancel_task existing.
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import {
  disableQueueTask,
  enableQueueTask,
  listTaskQueue,
  moveQueueTask,
  removeQueueTask,
} from "../api.js";
import { isQueueSlotOccupied } from "../taskView.js";

const props = defineProps({
  // Penanda refresh dari parent (mis. setelah Run Task / event terminal).
  refreshKey: { type: Number, default: 0 },
  // Project aktif; bila diset, panel hanya menampilkan task milik project ini.
  projectId: { type: String, default: null },
  // Default state collapsed saat komponen dipasang. Workbench memakai
  // `true` (TASK tertutup saat pertama dibuka); Consultant tetap `false`
  // agar perilaku panel TASKS di sana tidak berubah.
  defaultCollapsed: { type: Boolean, default: false },
  // SSE event source: bila disediakan, panel bereaksi terhadap queue events
  // (task_queued, task_started, task_completed) secara reactive tanpa polling.
  eventSource: { type: Object, default: null },
  // Task TERAKHIR yang sudah selesai (completed/failed/cancelled) yang masih
  // dipantau Workbench. Endpoint queue hanya mengembalikan task AKTIF
  // (pending/running/disabled), sehingga tanpa prop ini panel TASKS langsung
  // tampak kosong ("[0] 0 task(s)") begitu task selesai. Baris ini read-only:
  // BUKAN item antrian (tidak bisa di-stop/remove/digeser).
  lastTask: { type: Object, default: null },
});

const emit = defineEmits(["stop-task", "view-task"]);

const tasks = ref([]);
const error = ref("");
// Default state collapse dikendalikan prop (lihat defaultCollapsed).
// State hanya di frontend selama sesi (tanpa persistence backend/localStorage).
const collapsed = ref(props.defaultCollapsed);
const loading = ref(false);
let loadGeneration = 0;

// Context menu state (reuse pola .ctx-menu existing di project).
const ctxOpen = ref(false);
const ctxMenu = ref(null);
const ctxTask = ref(null);

const runningCount = computed(
  () => tasks.value.filter((t) => isQueueSlotOccupied(t.queue_state)).length
);

// Baris "task terakhir selesai": hanya ditampilkan bila task itu TIDAK ada di
// antrian aktif (task terminal memang tidak pernah masuk GET /tasks/queue).
const lastFinished = computed(() => {
  const t = props.lastTask;
  if (!t || !t.task_id) return null;
  if (tasks.value.some((x) => x.task_id === t.task_id)) return null;
  return t;
});

// Jumlah baris yang terlihat = item antrian + baris task terakhir (bila ada).
const displayCount = computed(() => tasks.value.length + (lastFinished.value ? 1 : 0));

function lastLabel(t) {
  const s = String((t && t.status) || "").toLowerCase();
  if (s === "completed") return "COMPLETED";
  if (s === "failed") return "FAILED";
  if (s === "cancelled") return "STOPPED";
  return "DONE";
}

function runLabel(t) {
  if (t.queue_state === "running") return "RUNNING";
  if (t.queue_state === "cancelling") return "STOPPING";
  if (t.queue_state === "disabled") return "DISABLED";
  return "PENDING";
}

function stateIcon(t) {
  if (t.queue_state === "running") return "●";
  if (t.queue_state === "cancelling") return "◍";
  if (t.queue_state === "disabled") return "◌";
  return "①";
}

function queuePosition(t) {
  // Posisi 1,2,3... untuk item pending (urutan eksekusi antrian).
  let n = 0;
  for (const item of tasks.value) {
    if (item.queue_state === "pending") {
      n += 1;
      if (item.task_id === t.task_id) return n;
    }
  }
  return null;
}

function normalizeExecution(t) {
  const v = String((t && (t.execution_mode || t.executionMode)) || "").trim().toLowerCase();
  return v === "parallel" ? "Parallel" : "Queue";
}

function shortText(t) {
  const s = (t.task || "").replace(/\s+/g, " ").trim();
  if (!s) return "(no prompt)";
  return s.length > 80 ? s.slice(0, 80) + "…" : s;
}

// Feedback copy prompt
const copyFeedback = ref("");

async function copyPrompt(taskItem) {
  const text = taskItem.task || "";
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {
    return;
  }
  copyFeedback.value = taskItem.task_id;
  setTimeout(() => {
    if (copyFeedback.value === taskItem.task_id) copyFeedback.value = "";
  }, 1200);
}

async function load() {
  const currentGen = ++loadGeneration;
  loading.value = true;
  try {
    const data = await listTaskQueue(props.projectId || null);
    if (currentGen !== loadGeneration) return;
    tasks.value = data.tasks || [];
    error.value = "";
    // FIX: hang-reset — polling hanya hidup saat antrian berisi task.
    syncPolling();
  } catch (e) {
    if (currentGen !== loadGeneration) return;
    // Endpoint queue mungkin belum tersedia; UI tetap aman.
    error.value = "";
  } finally {
    if (currentGen === loadGeneration) {
      loading.value = false;
    }
  }
}

function toggleCollapse() {
  collapsed.value = !collapsed.value;
}

// --- Context menu ----------------------------------------------------------
function openContext(e, t) {
  e.preventDefault();
  e.stopPropagation();
  // Menu mengikuti posisi kursor; tetap dalam viewport.
  const x = Math.min(e.clientX, window.innerWidth - 190);
  const y = Math.min(e.clientY, window.innerHeight - 200);
  ctxMenu.value = { x, y };
  ctxTask.value = t;
  ctxOpen.value = true;
}

function closeContextMenu() {
  ctxOpen.value = false;
  ctxTask.value = null;
}

function onDocumentClick(e) {
  if (ctxOpen.value && !e.target.closest(".ctx-menu")) closeContextMenu();
}
function onDocumentKeydown(e) {
  if (e.key === "Escape" && ctxOpen.value) closeContextMenu();
}

// --- Aksi queue ------------------------------------------------------------
async function ctxMove(direction) {
  const t = ctxTask.value;
  closeContextMenu();
  if (!t) return;
  try {
    const data = await moveQueueTask(t.task_id, direction);
    tasks.value = data.tasks || tasks.value;
  } catch (e) {
    error.value = e.message || "Gagal menggeser task.";
  }
}

async function ctxDisable() {
  const t = ctxTask.value;
  closeContextMenu();
  if (!t) return;
  try {
    await disableQueueTask(t.task_id);
    await load();
  } catch (e) {
    error.value = e.message || "Gagal men-disable task.";
  }
}

async function ctxEnable() {
  const t = ctxTask.value;
  closeContextMenu();
  if (!t) return;
  try {
    await enableQueueTask(t.task_id);
    await load();
  } catch (e) {
    error.value = e.message || "Gagal meng-enable task.";
  }
}

async function ctxRemove() {
  const t = ctxTask.value;
  closeContextMenu();
  if (!t) return;
  const msg =
    t.queue_state === "disabled"
      ? `Remove disabled task "${shortText(t)}"? This task has not started yet.`
      : `Remove task "${shortText(t)}"? This task has not started yet.`;
  if (!window.confirm(msg)) return;
  try {
    await removeQueueTask(t.task_id);
    await load();
  } catch (e) {
    error.value = e.message || "Gagal menghapus task.";
  }
}

function ctxCopyPrompt() {
  const t = ctxTask.value;
  closeContextMenu();
  if (!t || !t.task) return;
  try {
    navigator.clipboard.writeText(t.task);
  } catch (e) {
    // clipboard tidak tersedia
  }
}

function ctxStop() {
  const t = ctxTask.value;
  closeContextMenu();
  if (!t) return;
  emit("stop-task", t.task_id);
}

// Klik kiri pada item task: HANYA task yang benar-benar RUNNING (queue_state
// dari queue API) yang dapat dibuka di Latest Task. Task pending/disabled/
// cancelling diabaikan — klik kanan tetap tersedia untuk aksi queue lain.
function onTaskClick(t) {
  if (!t || t.queue_state !== "running") return;
  emit("view-task", t);
}

let poll = null;
let sseUnsubscribe = null;
const POLL_MS = 5000;

// FIX: hang-reset — polling berkala HANYA hidup saat antrian berisi task
// (pending/running). Bila antrian kosong & tidak ada task running, interval
// dihentikan (tidak polling terus-terusan) dan dinyalakan lagi begitu ada task
// baru (load() berikutnya / event queue / refreshKey / projectId berubah).
function syncPolling() {
  const hasWork = tasks.value.length > 0;
  if (hasWork && !poll) {
    poll = setInterval(load, POLL_MS);
  } else if (!hasWork && poll) {
    clearInterval(poll);
    poll = null;
  }
}

onMounted(() => {
  load();
  document.addEventListener("click", onDocumentClick);
  document.addEventListener("keydown", onDocumentKeydown);
  // Interval tidak langsung dipasang: syncPolling() di dalam load() yang
  // memutuskan (aktif hanya bila ada task di antrian).
  syncPolling();
  // Listen to global queue events for reactive updates (task_queued,
  // task_started, task_completed). Event global ini tidak task-scoped,
  // jadi cocok untuk update QueuePanel tanpa polling tambahan.
  if (props.eventSource) {
    sseUnsubscribe = props.eventSource.onQueueEvent(() => load());
  }
});
onBeforeUnmount(() => {
  document.removeEventListener("click", onDocumentClick);
  document.removeEventListener("keydown", onDocumentKeydown);
  if (poll) clearInterval(poll);
  if (sseUnsubscribe) sseUnsubscribe();
});

watch(
  () => props.refreshKey,
  () => load()
);

watch(
  () => props.projectId,
  () => load()
);
</script>

<template>
  <section class="block queue-block" :class="{ collapsed }">
    <div class="q-head" @click="toggleCollapse">
      <span class="q-caret">{{ collapsed ? "▸" : "▾" }}</span>
      <span class="q-title">TASKS</span>
      <span class="q-badge">[{{ displayCount }}]</span>
      <span v-if="runningCount" class="q-running-dot" title="Task running">●</span>
      <span v-if="runningCount > 1" class="q-running-count">RUNNING x{{ runningCount }}</span>
      <span v-else-if="runningCount === 1" class="q-running-count">RUNNING</span>
      <span class="q-count">{{ displayCount }} task(s)</span>
    </div>

    <div v-show="!collapsed" class="q-body">
      <div v-if="!displayCount" class="q-empty">No tasks in queue.</div>
      <ul v-else class="q-list">
        <li
          v-for="t in tasks"
          :key="t.task_id"
          class="q-item"
          :class="t.queue_state"
          :title="t.task || ''"
          @click="onTaskClick(t)"
          @contextmenu="openContext($event, t)"
        >
          <span class="q-ico" :class="t.queue_state">{{ stateIcon(t) }}</span>
          <div class="q-text-wrap">
            <span class="q-text">{{ shortText(t) }}</span>
            <span class="q-meta-line">
              <span class="q-state-sm" :class="t.queue_state">{{ runLabel(t) }}</span>
              <span v-if="t.queue_state === 'pending' && queuePosition(t)" class="q-pos">&middot; #{{ queuePosition(t) }}</span>
              <span v-if="t.queue_state === 'disabled'" class="q-pos">disabled</span>
              <span class="q-exec" :class="String((t.execution_mode || '')).toLowerCase() === 'parallel' ? 'parallel' : 'queue'">&middot; {{ normalizeExecution(t) }}</span>
            </span>
          </div>
          <button
            type="button"
            class="q-copy-btn"
            :class="{ copied: copyFeedback === t.task_id }"
            :title="copyFeedback === t.task_id ? 'Copied' : 'Copy prompt'"
            :aria-label="copyFeedback === t.task_id ? 'Copied' : 'Copy prompt'"
            @click.stop="copyPrompt(t)"
          >
            <svg v-if="copyFeedback === t.task_id" width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6L9 17l-5-5"/></svg>
            <svg v-else width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
          </button>
        </li>
      </ul>
      <!-- Task terakhir yang sudah selesai (read-only, bukan item antrian).
           Panel TASKS tidak lagi tampak kosong setelah task selesai. -->
      <div
        v-if="lastFinished"
        class="q-item q-last-finished"
        :class="lastFinished.status"
        :title="lastFinished.task || ''"
      >
        <span class="q-ico" aria-hidden="true">✓</span>
        <div class="q-text-wrap">
          <span class="q-text">{{ shortText(lastFinished) }}</span>
          <span class="q-meta-line">
            <span class="q-state-sm">{{ lastLabel(lastFinished) }}</span>
          </span>
        </div>
      </div>
      <div v-if="error" class="q-err">{{ error }}</div>
    </div>

    <!-- Context Menu (pola .ctx-menu existing) -->
    <div
      v-if="ctxOpen && ctxMenu && ctxTask"
      class="ctx-menu"
      :style="{ left: ctxMenu.x + 'px', top: ctxMenu.y + 'px' }"
      @click.stop
      @contextmenu.prevent
    >
      <div class="ctx-item" @click="ctxCopyPrompt()">Copy Prompt</div>
      <div class="ctx-sep"></div>
      <template v-if="ctxTask.queue_state === 'running'">
        <div class="ctx-item" @click="ctxStop()">Stop</div>
      </template>
      <template v-else-if="ctxTask.queue_state === 'cancelling'">
        <!-- Pembatalan sudah diminta; lifecycle eksekusi belum selesai dan slot
             masih terpakai -> tidak ada aksi lain (bukan disable/remove). -->
        <div class="ctx-item ctx-disabled">Stopping…</div>
      </template>
      <template v-else>
        <div class="ctx-item" @click="ctxMove('up')">Move Up</div>
        <div class="ctx-item" @click="ctxMove('down')">Move Down</div>
        <div class="ctx-sep"></div>
        <div v-if="ctxTask.queue_state === 'disabled'" class="ctx-item" @click="ctxEnable()">Enable</div>
        <div v-else class="ctx-item" @click="ctxDisable()">Disable</div>
        <div class="ctx-sep"></div>
        <div class="ctx-item ctx-danger" @click="ctxRemove()">Remove</div>
      </template>
    </div>
  </section>
</template>
