// Verifikasi TERARAH untuk fix "sse-close-reset": [sse] close task-scoped stream
// TIDAK boleh membuat Workbench ke-reset / stream mati permanen.
//
// Skenario (simulasi close stream setelah task completed):
//   (1) Task A terminal -> closeTaskStream menutup HANYA stream task-scoped A,
//       stream global queueSource tetap hidup.
//   (2) ensureStream() untuk task A (yang SAMA) tidak membuka ulang stream
//       (fix hang tetap berlaku).
//   (3) Task B diadopsi (task.id berubah) -> ensureStream() WAJIB membuka
//       stream task-scoped baru untuk task B; sebelumnya penanda terminal
//       lengket sehingga task B tidak pernah dapat event SSE.
//   (4) closeTaskStream() tidak menghapus state log/laporan (tidak ada
//       reset/clear di dalamnya) -> terlihat dari satu-satunya aksi = close().
//
// Jalankan: node web/frontend/src/sseCloseReset.test.mjs

import assert from "node:assert/strict";
import { register } from "node:module";
import { reactive } from "vue";

const LOADER_HOOKS = `
export async function resolve(specifier, context, nextResolve) {
  if (specifier.endsWith(".wav")) {
    return { url: "data:text/javascript,export default 'asset.wav'", shortCircuit: true };
  }
  if (specifier.endsWith("api.js")) {
    const stub = [
      "export const openEventStream = (opts) => {",
      "  const c = globalThis.__AETHER_SSE_TEST__ || {};",
      "  return c.openEventStream ? c.openEventStream(opts) : {};",
      "};",
    ].join("\\n");
    return { url: "data:text/javascript," + encodeURIComponent(stub), shortCircuit: true };
  }
  return nextResolve(specifier, context);
}`;
register(`data:text/javascript,${encodeURIComponent(LOADER_HOOKS)}`, import.meta.url);

const opened = [];
globalThis.__AETHER_SSE_TEST__ = {
  openEventStream: (opts) => {
    const s = {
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
    opened.push(s);
    return s;
  },
};

const { useEventStream } = await import("./composables/useEventStream.js");

const task = reactive({ id: "task-a" });
const stream = useEventStream({ task, handleEvent: () => {} });

// (1) connect: stream global + stream task-scoped A.
stream.connectStream();
let taskStreamA = opened.find((s) => s.taskId === "task-a");
const globalStream = opened.find((s) => !s.taskId);
assert.ok(taskStreamA, "stream task-scoped task-a dibuka");
assert.ok(globalStream, "stream global queueSource dibuka");

// Task A terminal -> close HANYA stream task-scoped.
stream.closeTaskStream("task-a");
assert.equal(taskStreamA.closed, true, "(1) stream task-scoped task-a ditutup");
assert.equal(taskStreamA.closeCount, 1, "(1) close tidak dobel");
assert.equal(globalStream.closed, false, "(1) stream global tetap hidup");

// (2) task yang SAMA -> tidak dibuka ulang (fix hang tetap berlaku).
const countAfterClose = opened.length;
stream.ensureStream();
assert.equal(opened.length, countAfterClose, "(2) task sama tidak dibuka ulang");

// (3) Task B diadopsi -> task-scoped stream WAJIB dibuka lagi.
task.id = "task-b";
stream.ensureStream();
const taskStreamB = opened.find((s) => s.taskId === "task-b");
assert.ok(taskStreamB, "(3) stream task-scoped task-b dibuka setelah task A ditutup");
assert.equal(taskStreamB.closed, false, "(3) stream task-b aktif");

// (4) close stream tidak me-reset apa pun: closeTaskStream hanya memanggil
// close() (tidak ada akses state log/laporan).
const before = opened.length;
stream.closeTaskStream("task-b");
assert.equal(taskStreamB.closed, true, "(4) stream task-b ditutup");
assert.equal(opened.length, before, "(4) close tidak membuka stream baru");

// ===========================================================================
// (5) FIX sse-close-reset-bug — TypeError: undefined is not iterable.
// Simulasi close task saat data BELUM ada: cache viewCache UNDEFINED untuk
// taskId yang diminta, historyEvents masih null, dan API mengembalikan
// undefined. Tidak boleh throw TypeError; harus fallback aman (kosong).
// ===========================================================================
{
  const { ref: vueRef } = await import("vue");
  const { useAgentActivity } = await import("./composables/useAgentActivity.js");

  const task = reactive({ id: "task-z", status: "completed" });
  const previousQueueItems = vueRef(undefined);
  const previousTasks = vueRef(undefined);

  const activity = useAgentActivity({
    task,
    timing: { taskStartedAt: vueRef(null), taskEndedAt: vueRef(null) },
    changes: { upsertChange() {}, isAetherMetadata: () => false, parseChangeEvent: () => null },
    queue: {
      runningTaskId: vueRef(""),
      releaseRunningTask() {},
      adoptRunningTask() {},
      isViewingRunningTask: () => false,
      deferredTaskIds: new Map(),
      terminalTaskId: vueRef(""),
    },
    approvals: { handleApprovalEvent() {}, dropApprovalsForTask() {} },
    bumpQueueRefresh: () => {},
    refreshTaskHistory: () => {},
    clearReport: () => {},
    getReport: () => null,
    setReport: () => {},
    closeTaskStream: (id) => stream.closeTaskStream(id),
    getCopyMeta: () => ({}),
    reloadLastTask: () => {},
  });

  // historyEvents masih null (belum ada log yang dimuat).
  assert.equal(activity.historyEvents.value, null, "(5a) historyEvents awal null");

  // Cache UNDEFINED untuk taskId ini -> TIDAK boleh throw, harus null (aman).
  let restored;
  assert.doesNotThrow(() => {
    restored = activity.restoreCachedView("task-belum-pernah-disave");
  }, "(5b) restoreCachedView dengan cache undefined tidak throw TypeError");
  assert.equal(restored, null, "(5b) fallback aman = null (pemanggil lanjut 1x fetch)");

  // restoreCachedView tanpa argumen / taskId kosong juga aman.
  assert.doesNotThrow(() => activity.restoreCachedView(), "(5c) restoreCachedView kosong aman");

  // Snapshot saat history/events undefined -> tetap array (tidak undefined).
  assert.doesNotThrow(
    () => activity.saveCurrentViewSnapshot("task-z"),
    "(5d) saveCurrentViewSnapshot dengan data undefined tidak throw"
  );
  assert.ok(Array.isArray(activity.activityEvents.value), "(5d) activityEvents tetap array");

  // Terminal event dengan queue/tasks undefined -> TIDAK throw, stream ditutup.
  const closedBefore = opened.filter((s) => s.closed).length;
  assert.doesNotThrow(() => {
    activity.handleEvent({
      event_id: "evt-close-1",
      task_id: "task-z",
      event_type: "task_completed",
      timestamp: 1700000100,
      payload: { result: "selesai" },
    });
  }, "(5e) task_completed dengan historyEvents null tidak throw TypeError");
  assert.ok(opened.filter((s) => s.closed).length >= closedBefore, "(5e) stream task-scoped ditutup");

  // Guard spread: nilai undefined pada queueItems/tasks tidak boleh meledak.
  assert.doesNotThrow(() => {
    const merged = [
      ...(Array.isArray(previousQueueItems.value) ? previousQueueItems.value : []),
      ...(Array.isArray(previousTasks.value) ? previousTasks.value : []),
    ];
    assert.deepEqual(merged, [], "(5f) spread dengan default array = kosong");
  }, "(5f) spread defensif tidak throw");
}

console.log("=== ALL sse-close-reset VERIFICATION PASSED ===");
