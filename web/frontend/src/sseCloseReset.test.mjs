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

console.log("=== ALL sse-close-reset VERIFICATION PASSED ===");
