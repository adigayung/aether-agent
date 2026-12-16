// Verifikasi TERARAH untuk perbaikan bug "workbench ke-reset + log & laporan
// hilang setelah task selesai" (fix: hang-reset).
//
// Lingkup HANYA file yang diubah pada fix ini:
//   useTaskQueue.js, useAgentActivity.js, useTaskLifecycle.js, useEventStream.js,
//   taskView.js, viewSnapshot.js  (komponen .vue diverifikasi lewat `npm run
//   build` + pembacaan source, tidak dirender di sini).
//
// Skenario yang diuji = skenario manual a-e di docs/fix-frontend-hang-reset.md:
//   a) Task A selesai tanpa Task B -> log + laporan Task A tetap tampil.
//   b) Task A selesai + Task B running -> Task A tetap tampil; guard menolak
//      auto-switch; baru berganti setelah user membuka Task B.
//   c) Buka ulang Task A dari HISTORY -> log + laporan muncul lagi.
//   d) Task 1200 event -> render dibatasi 500 terakhir + "Load older".
//   e) Setelah task terminal -> EventSource task-scoped ditutup, stream global
//      tetap hidup, dan tidak dibuka ulang.
//
// Jalankan: node web/frontend/src/hangReset.test.mjs

import assert from "node:assert/strict";
import { register } from "node:module";
import { reactive, ref } from "vue";

// --- Shim: asset .wav + modul HTTP api.js (khusus Node test) ---------------
const LOADER_HOOKS = `
export async function resolve(specifier, context, nextResolve) {
  if (specifier.endsWith(".wav")) {
    return { url: "data:text/javascript,export default 'asset.wav'", shortCircuit: true };
  }
  if (specifier.endsWith("api.js")) {
    const stub = [
      "function fn(name) { return (...args) => { const c = globalThis.__AETHER_TEST_API__ || {}; return c[name] ? c[name](...args) : Promise.resolve({}); }; }",
      "export const listTaskQueue = fn('listTaskQueue');",
      "export const cancelTask = fn('cancelTask');",
      "export const createTask = fn('createTask');",
      "export const getTaskActivity = fn('getTaskActivity');",
      "export const getTaskHistory = fn('getTaskHistory');",
      "export const getTaskReport = fn('getTaskReport');",
      "export const openEventStream = fn('openEventStream');",
    ].join("\\n");
    return { url: "data:text/javascript," + encodeURIComponent(stub), shortCircuit: true };
  }
  return nextResolve(specifier, context);
}`;
register(`data:text/javascript,${encodeURIComponent(LOADER_HOOKS)}`, import.meta.url);

// sessionStorage minimal (browser-only API; Node tidak punya) supaya jalur
// snapshot viewSnapshot.js ikut teruji.
if (typeof globalThis.sessionStorage === "undefined") {
  const store = new Map();
  globalThis.sessionStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)); },
    removeItem: (k) => { store.delete(k); },
  };
}

const { useChanges } = await import("./composables/useChanges.js");
const { useAgentActivity } = await import("./composables/useAgentActivity.js");
const { useEventStream } = await import("./composables/useEventStream.js");
const { useTaskQueue } = await import("./composables/useTaskQueue.js");
const { useTaskLifecycle } = await import("./composables/useTaskLifecycle.js");

// --- Mock backend (HTTP) ----------------------------------------------------
const api = (globalThis.__AETHER_TEST_API__ = {});
let queueResponse = { tasks: [] };
let activityByTask = new Map();
let openedStreams = [];

api.listTaskQueue = async () => queueResponse;
api.getTaskActivity = async (taskId) => ({
  task_id: taskId,
  events: activityByTask.get(taskId) || [],
});
api.getTaskReport = async (taskId) => ({
  task_id: taskId,
  status: "completed",
  report: `REPORT-${taskId}`,
});
api.getTaskHistory = async (taskId) => ({
  task_id: taskId,
  task: `prompt ${taskId}`,
  status: "completed",
  execution_mode: "queue",
});
api.openEventStream = (opts = {}) => {
  const es = {
    taskId: opts.taskId || "",
    closed: false,
    closeCount: 0,
    onopen: null,
    onerror: null,
    close() {
      this.closed = true;
      this.closeCount += 1;
    },
  };
  openedStreams.push(es);
  return es;
};

// --- Composition root mini (cermin wiring App.vue) --------------------------
function makeRoot() {
  const task = reactive({ id: "", text: "", status: "idle", executionMode: "queue" });
  const selectedProjectId = ref("");
  const errors = [];
  const timing = {
    taskStartedAt: ref(null),
    taskEndedAt: ref(null),
    resetTiming() { this.taskStartedAt.value = null; this.taskEndedAt.value = null; },
    markStartedIfUnset() {},
    applyHistoryTiming() {},
  };
  let activity = null;
  let stream = null;
  let taskLifecycle = null;

  const changes = useChanges({
    task,
    isViewingRunningTask: () => queue.isViewingRunningTask(),
    getActiveTaskIds: () => new Set(),
  });
  const approvals = { handleApprovalEvent() {}, dropApprovalsForTask() {} };
  const bumpQueueRefresh = () => {};

  // Urutan wiring = App.vue (queue -> stream -> activity -> taskLifecycle).
  const queue = useTaskQueue({
    task,
    selectedProjectId,
    resetWorkspace: (options) => activity && activity.resetWorkspace(options),
    ensureStream: () => stream && stream.ensureStream(),
    markStartedIfUnset: () => {},
    bumpQueueRefresh,
    getViewingHistory: () => Boolean(activity && activity.historyEvents.value),
    openTask: (id) => taskLifecycle && taskLifecycle.openHistoryTask(id),
    setError: (m) => errors.push(m),
  });

  stream = useEventStream({ task, handleEvent: (evt) => activity && activity.handleEvent(evt) });

  activity = useAgentActivity({
    task,
    timing,
    changes,
    queue,
    approvals,
    bumpQueueRefresh,
    refreshTaskHistory: () => {},
    clearReport: () => taskLifecycle && taskLifecycle.clearReport(),
    getReport: () => (taskLifecycle ? taskLifecycle.currentReport.value : null),
    setReport: (text) => taskLifecycle && taskLifecycle.setReport(text),
    closeTaskStream: (taskId) => stream && stream.closeTaskStream(taskId),
    getCopyMeta: () => ({}),
    reloadLastTask: (taskId) => taskLifecycle && taskLifecycle.reloadLastTaskLog(taskId),
  });

  taskLifecycle = useTaskLifecycle({
    task,
    taskData: { tasks: ref([]), refreshTasks: async () => {}, refreshTaskHistory: async () => {} },
    timing,
    changes,
    activity,
    queue,
    stream,
    selectedProjectId,
    selectedMode: ref(""),
    selectedProviderInstanceId: ref(""),
    selectedModelId: ref(""),
    selectedExecutionMode: ref("queue"),
    closeComposer: () => {},
    setActiveNav: () => {},
    setError: (m) => errors.push(m),
    bumpQueueRefresh,
  });

  return { task, activity, stream, queue, taskLifecycle, errors, timing };
}

const flush = async (n = 6) => {
  for (let i = 0; i < n; i += 1) await new Promise((r) => setTimeout(r, 0));
};

const evt = (over = {}) => ({
  event_id: over.event_id || `evt-${Math.random().toString(36).slice(2)}`,
  task_id: over.task_id || "task-a",
  event_type: over.event_type || "tool_called",
  timestamp: over.timestamp || 1700000000,
  payload: over.payload || { tool: "read_file", target: "a.js" },
});

function resetWorld() {
  queueResponse = { tasks: [] };
  activityByTask = new Map();
  openedStreams = [];
  globalThis.sessionStorage.removeItem("aether.workbench.lastView");
}

// ===========================================================================
// SKENARIO A — Task A selesai TANPA Task B: log + laporan TIDAK boleh hilang.
// ===========================================================================
{
  resetWorld();
  activityByTask.set("task-a", [
    evt({ task_id: "task-a", event_type: "task_started" }),
    evt({ task_id: "task-a", event_type: "tool_called" }),
    evt({ task_id: "task-a", event_type: "task_completed", payload: { result: "Laporan A" } }),
  ]);
  const root = makeRoot();
  root.task.id = "task-a";
  root.task.status = "running";
  root.stream.connectStream();
  const taskStream = openedStreams.find((s) => s.taskId === "task-a");
  assert.ok(taskStream, "stream task-scoped Task A terbuka");

  root.activity.handleEvent(
    evt({ task_id: "task-a", event_type: "task_completed", payload: { result: "Laporan A" } })
  );
  await flush();
  assert.equal(root.task.status, "completed");
  assert.ok(root.activity.historyEvents.value.length >= 3, "log Task A dimuat dari persistent log");
  assert.equal(root.taskLifecycle.currentReport.value, "REPORT-task-a", "report Task A dimuat");

  // (A1) Respons /api/tasks/queue STALE: Task A masih queue_state="running".
  queueResponse = {
    tasks: [{ task_id: "task-a", task: "prompt A", queue_state: "running", status: "completed" }],
  };
  await root.queue.refreshRunningTask();
  assert.equal(root.task.id, "task-a", "task tampil tetap Task A");
  assert.ok(
    root.activity.historyEvents.value && root.activity.historyEvents.value.length >= 3,
    "(a) log Task A TIDAK ke-reset walau queue masih bilang running"
  );
  assert.equal(
    root.taskLifecycle.currentReport.value,
    "REPORT-task-a",
    "(a) report Task A TIDAK jadi null"
  );

  // (A2) Queue stale TANPA status terminal di item -> guard "viewed terminal".
  queueResponse = {
    tasks: [{ task_id: "task-a", task: "prompt A", queue_state: "running", status: "running" }],
  };
  await root.queue.refreshRunningTask();
  assert.equal(root.task.id, "task-a");
  assert.equal(root.taskLifecycle.currentReport.value, "REPORT-task-a", "(a) report tetap ada");

  // (A3) Self-adopt eksplisit ditolak + tidak me-reset.
  const adoptedSelf = root.queue.adoptRunningTask("task-a", "prompt A", "queue", "running");
  assert.equal(adoptedSelf, false, "self-adopt ditolak");
  assert.equal(root.taskLifecycle.currentReport.value, "REPORT-task-a");

  // (A4) resetWorkspace untuk task yang SAMA tidak menghapus log + laporan.
  root.activity.resetWorkspace({ taskId: "task-a" });
  assert.ok(
    root.activity.historyEvents.value && root.activity.historyEvents.value.length >= 3,
    "(a) resetWorkspace(task sama): log TIDAK dihapus"
  );
  assert.equal(
    root.taskLifecycle.currentReport.value,
    "REPORT-task-a",
    "(a) resetWorkspace(task sama): report TIDAK dihapus"
  );

  // (E) EventSource task-scoped Task A ditutup; stream global tetap hidup.
  assert.equal(taskStream.closed, true, "(e) SSE task-scoped Task A ditutup setelah terminal");
  const globalStream = openedStreams.find((s) => !s.taskId);
  assert.ok(globalStream, "stream global queueSource ada");
  assert.equal(globalStream.closed, false, "(e) stream global tetap hidup");

  // ensureStream() tidak boleh membuka ulang task-scoped stream task terminal.
  const openedBefore = openedStreams.length;
  root.stream.ensureStream();
  assert.equal(openedStreams.length, openedBefore, "(e) task-scoped stream tidak dibuka ulang");
  // onerror telat dari stream yang sudah ditutup tidak menutup dua kali.
  taskStream.onerror && taskStream.onerror();
  assert.equal(taskStream.closeCount, 1, "(e) close tidak dobel");

  // Snapshot tampilan tersimpan (untuk mount App.vue berikutnya).
  const snap = JSON.parse(globalThis.sessionStorage.getItem("aether.workbench.lastView") || "null");
  assert.ok(
    snap && snap.taskId === "task-a" && snap.historyEvents.length >= 3 && snap.report === "REPORT-task-a",
    "(3) snapshot tampilan terakhir (taskId + history + report) tersimpan"
  );

  // (A5) reset untuk task BERBEDA: state dilepas TAPI lastCompleted* disimpan.
  root.activity.resetWorkspace({ taskId: "task-z" });
  assert.equal(root.activity.historyEvents.value, null, "reset task lain melepas log");
  assert.equal(root.taskLifecycle.currentReport.value, null, "reset task lain melepas report");
  assert.equal(
    root.activity.lastCompletedReport.value,
    "REPORT-task-a",
    "lastCompletedReport dipertahankan"
  );
  assert.ok(
    root.activity.lastCompletedHistory.value.length >= 3,
    "lastCompletedHistory dipertahankan"
  );
  console.log("PASS (a): Task A selesai tanpa Task B -> log + laporan tetap tampil");
}

// ===========================================================================
// SKENARIO F (tambahan, poin 3) — App.vue mount: snapshot tampilan dipulihkan.
// ===========================================================================
{
  // sessionStorage masih menyimpan snapshot Task A dari skenario di atas.
  const root = makeRoot(); // task.id kosong = kondisi baru mount
  const restored = root.activity.restoreViewSnapshot();
  assert.ok(restored && restored.taskId === "task-a", "(3) snapshot dipulihkan saat mount");
  assert.equal(root.task.id, "task-a", "(3) task tampilan = task pada snapshot");
  assert.ok(
    root.activity.historyEvents.value && root.activity.historyEvents.value.length >= 3,
    "(3) log snapshot ditampilkan (bukan workbench kosong)"
  );
  assert.equal(root.taskLifecycle.currentReport.value, "REPORT-task-a", "(3) report snapshot dipasang");
  console.log("PASS (3): mount dengan snapshot -> workbench tidak kosong");
}

// ===========================================================================
// SKENARIO B — Task A selesai, Task B running: Task A tetap tampil sampai user
// membuka Task B; guard menolak auto-switch.
// ===========================================================================
{
  resetWorld();
  activityByTask.set("task-a", [
    evt({ task_id: "task-a", event_type: "task_started" }),
    evt({ task_id: "task-a", event_type: "task_completed", payload: { result: "Laporan A" } }),
  ]);
  activityByTask.set("task-b", [evt({ task_id: "task-b", event_type: "task_started" })]);
  const root = makeRoot();
  root.task.id = "task-a";
  root.task.status = "running";
  root.stream.connectStream();

  root.activity.handleEvent(
    evt({ task_id: "task-a", event_type: "task_completed", payload: { result: "Laporan A" } })
  );
  await flush();
  assert.equal(root.taskLifecycle.currentReport.value, "REPORT-task-a");

  // Task B diantrikan lalu scheduler menjalankannya -> event task_started B.
  root.queue.deferredTaskIds.set("task-b", { task: "prompt B" });
  root.activity.handleEvent(evt({ task_id: "task-b", event_type: "task_started" }));
  await flush();
  assert.equal(root.task.id, "task-a", "(b) log Task A tetap tampil (tidak auto-pindah ke B)");
  assert.equal(root.taskLifecycle.currentReport.value, "REPORT-task-a", "(b) report Task A tetap");

  queueResponse = {
    tasks: [
      { task_id: "task-b", task: "prompt B", queue_state: "running", status: "running" },
      { task_id: "task-a", task: "prompt A", queue_state: "running", status: "completed" },
    ],
  };
  await root.queue.refreshRunningTask();
  assert.equal(root.task.id, "task-a", "(b) refresh queue tidak memindahkan tampilan");
  assert.equal(root.taskLifecycle.currentReport.value, "REPORT-task-a");

  // Guard #3: adopt otomatis DITOLAK selama task yang ditampilkan terminal.
  assert.equal(
    root.queue.adoptRunningTask("task-b", "prompt B", "queue", "running"),
    false,
    "(b) auto-switch dari task terminal ditolak"
  );
  // Guard #2: task yang sudah terminal juga tidak boleh di-adopt.
  assert.equal(
    root.queue.adoptRunningTask("task-c", "prompt C", "queue", "completed"),
    false,
    "adopt task terminal ditolak"
  );

  // User membuka Task B secara manual -> BARU berganti.
  await root.taskLifecycle.openHistoryTask("task-b");
  assert.equal(root.task.id, "task-b", "(b) ganti setelah user membuka Task B");
  assert.ok((root.activity.historyEvents.value || []).length >= 1, "(b) log Task B dimuat");
  assert.equal(root.taskLifecycle.currentReport.value, "REPORT-task-b", "(b) report Task B dimuat");
  console.log("PASS (b): Task A selesai + Task B -> tetap Task A sampai user buka Task B");
}

// ===========================================================================
// SKENARIO C — buka ulang Task A dari HISTORY: log + laporan muncul lagi.
// ===========================================================================
{
  resetWorld();
  activityByTask.set("task-a", [
    evt({ task_id: "task-a", event_type: "task_started" }),
    evt({ task_id: "task-a", event_type: "tool_called" }),
    evt({ task_id: "task-a", event_type: "task_completed", payload: { result: "Laporan A" } }),
  ]);
  const root = makeRoot();
  await root.taskLifecycle.openHistoryTask("task-a");
  assert.equal(root.task.id, "task-a", "(c) Task A terbuka dari HISTORY");
  assert.equal(root.task.status, "completed");
  assert.equal((root.activity.historyEvents.value || []).length, 3, "(c) log Task A muncul lagi");
  assert.equal(root.taskLifecycle.currentReport.value, "REPORT-task-a", "(c) report Task A muncul lagi");
  console.log("PASS (c): buka ulang Task A dari HISTORY -> log + laporan muncul lagi");
}

// ===========================================================================
// SKENARIO D — log 1200 event: render dibatasi MAX_ACTIVITY (500) + Load older.
// ===========================================================================
{
  resetWorld();
  const big = Array.from({ length: 1200 }, (_, i) =>
    evt({
      task_id: "task-big",
      event_type: "tool_called",
      timestamp: 1700000000 + i,
      payload: { tool: "read_file", target: `f${i}.js` },
    })
  );
  activityByTask.set("task-big", big);
  const root = makeRoot();
  await root.taskLifecycle.openHistoryTask("task-big");
  assert.equal(root.activity.historyEvents.value.length, 500, "(d) historyEvents dibatasi 500");
  assert.equal(root.activity.activityEvents.value.length, 500, "(d) yang dirender (activityEvents) 500");
  assert.equal(root.activity.historyOlderCount.value, 700, "(d) 700 event lebih lama ditandai");
  // 500 yang ditampilkan = 500 TERAKHIR (event terakhir = event ke-1200).
  const shown = root.activity.historyEvents.value;
  assert.equal(shown[shown.length - 1].payload.target, "f1199.js", "(d) 500 TERAKHIR yang dirender");

  root.activity.loadOlderHistory();
  assert.equal(root.activity.historyEvents.value.length, 1000, "(d) Load older +500");
  assert.equal(root.activity.historyOlderCount.value, 200);
  root.activity.loadOlderHistory();
  assert.equal(root.activity.historyEvents.value.length, 1200, "(d) Load older penuh");
  assert.equal(root.activity.historyOlderCount.value, 0, "(d) tidak ada lagi yang lebih lama");
  console.log("PASS (d): log 1200 event -> render dibatasi 500 terakhir + Load older");
}

// ===========================================================================
// SKENARIO E (tambahan) — race reload vs reset: hasil fetch basi DIBUANG.
// ===========================================================================
{
  resetWorld();
  activityByTask.set("task-a", [
    evt({ task_id: "task-a", event_type: "tool_called" }),
    evt({ task_id: "task-a", event_type: "task_completed", payload: { result: "Laporan A" } }),
  ]);
  activityByTask.set("task-b", [evt({ task_id: "task-b", event_type: "tool_called" })]);

  const root = makeRoot();
  root.task.id = "task-a";
  root.task.status = "completed";
  // Reload Task A (async) dimulai...
  const pendingReload = root.taskLifecycle.reloadLastTaskLog("task-a");
  // ...lalu tampilan pindah task (beginView Task B) sebelum fetch selesai.
  root.activity.beginView("task-b");
  await pendingReload;
  await flush();
  assert.equal(
    root.activity.currentViewTaskId.value,
    "task-b",
    "penanda tampilan = task baru"
  );
  assert.equal(
    root.activity.historyEvents.value,
    null,
    "hasil fetch Task A yang basi TIDAK menimpa state task B"
  );
  assert.equal(root.taskLifecycle.currentReport.value, null, "report basi tidak dipasang");
  console.log("PASS (race): hasil reload yang basi dibuang setelah pindah task");
}

console.log("\n=== ALL hang-reset (a-e) VERIFICATION PASSED ===");
