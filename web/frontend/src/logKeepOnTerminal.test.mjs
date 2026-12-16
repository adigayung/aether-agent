// Verifikasi TERARAH fix "log-hilang": log + Final Report task TIDAK boleh
// hilang saat task_completed (SSE close) — baik sebelum reload selesai maupun
// saat reload gagal. Plus celah viewCache di resetWorkspace.
//
// Skenario:
//   (1) Task A punya log (historyEvents) + report dimuat. Event terminal
//       (task_completed) datang -> historyEvents TIDAK di-null-kan sebelum
//       reload selesai; activityEvents tetap berisi log task A.
//   (2) Reload sukses mengisi log baru -> log baru yang ditampilkan.
//   (3) Reload GAGAL (promise ditolak) dengan log kosong -> log lama
//       dikembalikan (tidak dibiarkan null).
//   (4) resetWorkspace mengisi viewCache -> restoreCachedView(task lama) tidak
//       gagal (log + report task lama bisa dibuka lagi dari history).
//
// Jalankan: node web/frontend/src/logKeepOnTerminal.test.mjs

import assert from "node:assert/strict";
import { register } from "node:module";
import { ref, reactive } from "vue";

// --- Shim: asset .wav + modul HTTP api.js + sessionStorage (khusus Node) ----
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
  const closedStreams = [];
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
    clearReport: () => {
      report = null;
    },
    getReport: () => report,
    setReport: (text) => {
      report = typeof text === "string" && text ? text : null;
    },
    closeTaskStream: (id) => closedStreams.push(id),
    getCopyMeta: () => ({}),
    ...overrides,
  });
  return { activity, task, closedStreams, setReportValue: (v) => (report = v) };
}

const oldLog = [
  { event_id: "a-1", task_id: "task-a", event_type: "task_started", timestamp: 1700000001, payload: {} },
  { event_id: "a-2", task_id: "task-a", event_type: "tool_called", timestamp: 1700000002, payload: { tool: "x" } },
  { event_id: "a-3", task_id: "task-a", event_type: "agent_commentary", timestamp: 1700000003, payload: {} },
];

// ---------------------------------------------------------------------------
// (1) event terminal TIDAK me-null-kan historyEvents sebelum reload selesai.
// ---------------------------------------------------------------------------
{
  let resolveReload;
  const ctx = makeActivity({
    reloadLastTask: () =>
      new Promise((resolve) => {
        resolveReload = resolve;
      }),
  });
  const { activity } = ctx;
  activity.beginView("task-a");
  activity.setHistoryEvents(oldLog);
  activity.currentViewTaskId.value = "task-a";
  ctx.setReportValue("REPORT-A");

  activity.handleEvent({
    event_id: "term-1",
    task_id: "task-a",
    event_type: "task_completed",
    timestamp: 1700000010,
    payload: { result: "selesai" },
  });

  assert.ok(
    activity.historyEvents.value && activity.historyEvents.value.length === 3,
    "(1) historyEvents LAMA ditahan saat task_completed (tidak di-null-kan)"
  );
  assert.ok(
    activity.historyEventsFull.value && activity.historyEventsFull.value.length === 3,
    "(1) historyEventsFull ikut ditahan"
  );
  assert.equal(
    activity.activityEvents.value.length,
    3,
    "(1) Agent Activity tetap menampilkan log task A setelah SSE close"
  );
  assert.equal(ctx.closedStreams.includes("task-a"), true, "(1) stream task-scoped tetap ditutup");
  resolveReload && resolveReload();
  await flush();
  console.log("PASS (1): log + report task A bertahan saat task_completed (sebelum reload selesai)");
}

// ---------------------------------------------------------------------------
// (2) reload sukses -> log BARU yang ditampilkan (bukan log lama).
// ---------------------------------------------------------------------------
{
  const newLog = [
    ...oldLog,
    { event_id: "a-4", task_id: "task-a", event_type: "validation_completed", timestamp: 1700000009, payload: {} },
  ];
  const ctx = makeActivity({
    reloadLastTask: async (taskId) => {
      await flush();
      ctx.activity.setHistoryEvents(newLog);
      ctx.setReportValue("REPORT-A-FINAL");
      return "ok";
    },
  });
  ctx.activity.beginView("task-a");
  ctx.activity.currentViewTaskId.value = "task-a";
  ctx.activity.setHistoryEvents(oldLog);

  ctx.activity.handleEvent({
    event_id: "term-2",
    task_id: "task-a",
    event_type: "task_completed",
    timestamp: 1700000010,
    payload: {},
  });
  assert.equal(ctx.activity.historyEvents.value.length, 3, "(2) log lama masih ada sebelum reload selesai");
  await flush();
  await flush();
  assert.equal(ctx.activity.historyEvents.value.length, 4, "(2) log baru dari reload ditampilkan");
  console.log("PASS (2): reload sukses mengganti log lama dengan log baru");
}

// ---------------------------------------------------------------------------
// (3) reload GAGAL -> log lama dikembalikan (tidak dibiarkan null).
// ---------------------------------------------------------------------------
{
  const ctx = makeActivity({
    reloadLastTask: async () => {
      throw new Error("backend belum siap");
    },
  });
  ctx.activity.beginView("task-a");
  ctx.activity.currentViewTaskId.value = "task-a";
  ctx.activity.setHistoryEvents(oldLog);
  ctx.setReportValue("REPORT-A");

  ctx.activity.handleEvent({
    event_id: "term-3",
    task_id: "task-a",
    event_type: "task_failed",
    timestamp: 1700000010,
    payload: {},
  });
  await flush();
  await flush();
  assert.ok(
    ctx.activity.historyEvents.value && ctx.activity.historyEvents.value.length === 3,
    "(3) reload gagal -> log lama dikembalikan, tidak null"
  );
  console.log("PASS (3): reload gagal tidak membuat log+report hilang");
}

// ---------------------------------------------------------------------------
// (4) resetWorkspace mengisi viewCache -> restoreCachedView(task lama) jalan.
// ---------------------------------------------------------------------------
{
  const ctx = makeActivity();
  ctx.activity.beginView("task-a");
  ctx.activity.currentViewTaskId.value = "task-a";
  ctx.activity.setHistoryEvents(oldLog);
  ctx.setReportValue("REPORT-A");

  // Pindah ke task lain -> reset workspace (task BERBEDA).
  ctx.activity.resetWorkspace({ taskId: "task-b" });
  assert.equal(ctx.activity.historyEvents.value, null, "(4) reset task lain melepas log tampilan");

  // Log + report task A harus bisa dipulihkan dari cache per taskId.
  const cached = ctx.activity.restoreCachedView("task-a");
  assert.ok(cached && Array.isArray(cached.historyEvents) && cached.historyEvents.length === 3,
    "(4) viewCache terisi oleh resetWorkspace (snapshot task lama)");
  assert.equal(ctx.activity.historyEvents.value.length, 3, "(4) log task A bisa dibuka lagi dari history");
  console.log("PASS (4): resetWorkspace mengisi viewCache -> restoreCachedView tidak gagal");
}

console.log("=== ALL log-keep-on-terminal VERIFICATION PASSED ===");
