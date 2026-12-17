// Verifikasi TERARAH fix "log-hilang-2": event non-terminal yang tiba SETELAH
// task_completed (mis. semburan `change_detected` dari consistency-scan
// TaskExecutor di web/django_app/api/execution.py:648-669) TIDAK boleh
// me-null-kan log + Final Report yang baru dimuat reloadLastTaskLog.
//
// Bukti lapangan (log task 9e766784329a4256a4c5c7efbe4199e9):
//   task_completed  -> diikuti 661 event `change_detected` ber-task_id SAMA.
// Sebelum fix, `historyEvents.value = null` dijalankan untuk tiap event itu
// (guard hanya mengecualikan TERMINAL_EVENT_TYPES), sehingga Agent Activity +
// Final Report hilang tepat setelah Status: completed.
//
// Skenario:
//   (1) task_completed -> reload sukses isi log -> `change_detected` datang:
//       historyEvents/historyEventsFull TETAP berisi log (tidak di-null-kan).
//   (2) task_non-terminal (task masih running) tetap melepas historyEvents
//       seperti perilaku lama (tidak ada regresi).
//
// Jalankan: node web/frontend/src/postTerminalChangeDetected.test.mjs

import assert from "node:assert/strict";
import { register } from "node:module";
import { ref, reactive } from "vue";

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

if (typeof globalThis.sessionStorage === "undefined") {
  const store = new Map();
  globalThis.sessionStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)); },
    removeItem: (k) => { store.delete(k); },
  };
}

const { useAgentActivity } = await import("./composables/useAgentActivity.js");

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

function makeActivity(overrides = {}) {
  const task = reactive({ id: "task-a", status: "running" });
  let report = null;
  const activity = useAgentActivity({
    task,
    timing: { taskStartedAt: ref(null), taskEndedAt: ref(null), resetTiming() {} },
    changes: {
      upsertChange() {},
      isAetherMetadata: () => false,
      parseChangeEvent: () => null,
      loadChangesFromEvents() {},
    },
    queue: {
      runningTaskId: ref("task-a"),
      releaseRunningTask() {},
      adoptRunningTask() {},
      isViewingRunningTask: () => false,
      deferredTaskIds: new Map(),
      terminalTaskId: ref(""),
    },
    approvals: { handleApprovalEvent() {}, dropApprovalsForTask() {} },
    bumpQueueRefresh: () => {},
    refreshTaskHistory: () => {},
    clearReport: () => { report = null; },
    getReport: () => report,
    setReport: (text) => { report = typeof text === "string" && text ? text : null; },
    closeTaskStream: () => {},
    getCopyMeta: () => ({}),
    ...overrides,
  });
  return { activity, task, setReportValue: (v) => (report = v) };
}

const finalLog = [
  { event_id: "a-1", task_id: "task-a", event_type: "task_started", timestamp: 1700000001, payload: {} },
  { event_id: "a-2", task_id: "task-a", event_type: "tool_called", timestamp: 1700000002, payload: { tool: "project_scan" } },
  { event_id: "a-3", task_id: "task-a", event_type: "task_completed", timestamp: 1700000003, payload: { result: "REPORT-A" } },
];

// ---------------------------------------------------------------------------
// (1) change_detected SETELAH task_completed tidak me-null-kan log.
// ---------------------------------------------------------------------------
{
  const ctx = makeActivity({
    reloadLastTask: async (taskId) => {
      ctx.activity.setHistoryEvents(finalLog);
      ctx.setReportValue("REPORT-A");
      return "ok";
    },
  });
  ctx.activity.beginView("task-a");
  ctx.activity.currentViewTaskId.value = "task-a";

  ctx.activity.handleEvent({
    event_id: "term-1",
    task_id: "task-a",
    event_type: "task_completed",
    timestamp: 1700000010,
    payload: { result: "REPORT-A" },
  });
  await flush();
  await flush();

  assert.equal(ctx.task.status, "completed", "(1) status task = completed");
  assert.equal(ctx.activity.historyEvents.value.length, 3, "(1) log hasil reload terpasang");

  // Semburan consistency-scan: ratusan change_detected ber-task_id SAMA.
  for (let i = 0; i < 50; i += 1) {
    ctx.activity.handleEvent({
      event_id: `cd-${i}`,
      task_id: "task-a",
      event_type: "change_detected",
      timestamp: 1700000011 + i,
      payload: { path: `f${i}.txt`, kind: "created" },
    });
  }

  assert.ok(
    ctx.activity.historyEvents.value && ctx.activity.historyEvents.value.length === 3,
    "(1) historyEvents TIDAK di-null-kan oleh change_detected setelah task_completed"
  );
  assert.ok(
    ctx.activity.historyEventsFull.value && ctx.activity.historyEventsFull.value.length === 3,
    "(1) historyEventsFull ikut ditahan"
  );
  assert.equal(
    ctx.activity.activityEvents.value.length,
    3,
    "(1) Agent Activity tetap menampilkan log + report task"
  );
  assert.equal(ctx.activity.currentReportSnapshot === undefined, true);
  console.log("PASS (1): change_detected setelah task_completed tidak menghapus log + Final Report");
}

// ---------------------------------------------------------------------------
// (2) task masih RUNNING: event non-terminal tetap melepas historyEvents
//     (perilaku lama, tidak ada regresi).
// ---------------------------------------------------------------------------
{
  const ctx = makeActivity();
  ctx.activity.beginView("task-a");
  ctx.activity.currentViewTaskId.value = "task-a";
  ctx.activity.setHistoryEvents(finalLog);

  ctx.activity.handleEvent({
    event_id: "live-1",
    task_id: "task-a",
    event_type: "tool_called",
    timestamp: 1700000020,
    payload: { tool: "read_file" },
  });

  assert.equal(
    ctx.activity.historyEvents.value,
    null,
    "(2) task non-terminal -> history dilepas, kembali ke feed live"
  );
  console.log("PASS (2): event live saat task masih running tetap melepas history (tidak ada regresi)");
}

console.log("=== ALL post-terminal change_detected VERIFICATION PASSED ===");
