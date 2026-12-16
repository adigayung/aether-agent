import { ref } from "vue";
import { openEventStream } from "../api.js";

// SSE (#51) — dua stream yang sah:
//   (a) stream GLOBAL queueSource — TIDAK memakai taskId (membawa
//       task_queued/task_started untuk SEMUA task),
//   (b) stream detail/task-scoped — MEMAKAI taskId (melanjutkan detail Activity
//       task yang sedang dipantau).
// Stream global TIDAK boleh difilter per-task: kalau difilter, event task
// antrian berikutnya yang mulai running tak akan pernah terlihat.
//
// FIX: hang-reset — stream task-scoped WAJIB ditutup begitu task-nya terminal
// (closeTaskStream, dipanggil dari useAgentActivity.handleEvent pada
// task_completed/task_failed/task_cancelled). Stream global queueSource boleh
// tetap hidup.
//
// `task`        = task yang sedang dipantau (untuk task-scoped stream).
// `handleEvent` = handler event #51 (dari useAgentActivity).
export function useEventStream({ task, handleEvent }) {
  const connected = ref(false);
  let source = null;
  let queueSource = null;
  // FIX: hang-reset — penanda task-scoped stream sudah terminal / ditutup,
  // supaya EventSource tidak auto-reconnect tanpa batas.
  let taskStreamTerminal = false;
  let taskStreamTaskId = "";

  function connectStream() {
    // Close existing detail stream
    if (source) source.close();
    // FIX: hang-reset — stream baru = task baru, reset penanda terminal.
    taskStreamTerminal = false;
    taskStreamTaskId = task.id || "";

    // Ensure global queue stream is open (for task_queued/task_started events)
    if (!queueSource) {
      queueSource = openEventStream({ onEvent: handleEvent });
      queueSource.onopen = () => {
        connected.value = true;
      };
      queueSource.onerror = () => {
        connected.value = false;
      };
    }

    // Open task-scoped stream when task.id is set
    if (task.id) {
      source = openEventStream({ taskId: task.id, onEvent: handleEvent });
      source.onopen = () => {
        connected.value = true;
      };
      source.onerror = () => {
        connected.value = false;
        // FIX: hang-reset — task-scoped stream untuk task yang sudah TERMINAL
        // ditutup permanen (tidak dibiarkan reconnect tanpa batas).
        if (taskStreamTerminal && source) {
          source.close();
          source = null;
          // eslint-disable-next-line no-console
          console.log(`[sse] close task-scoped stream (terminal) ${taskStreamTaskId}`);
        }
      };
    } else {
      source = null;
    }
  }

  // FIX: hang-reset — tutup HANYA stream task-scoped (task sudah terminal).
  // Stream global queueSource SENGAJA dibiarkan hidup.
  function closeTaskStream(taskId = "") {
    taskStreamTerminal = true;
    // FIX: sse-close-reset — penanda terminal disimpan PER TASK; supaya
    // ensureStream() tahu task mana yang stream-nya sudah ditutup.
    taskStreamTaskId = taskId || taskStreamTaskId;
    if (source) {
      source.close();
      source = null;
      // eslint-disable-next-line no-console
      console.log(`[sse] close task-scoped stream ${taskId || taskStreamTaskId}`);
    }
  }

  // Pastikan stream SSE terbuka (tanpa menutup/membuka ulang bila sudah ada).
  function ensureStream() {
    // FIX: hang-reset — jangan buka ulang task-scoped stream untuk task yang
    // sudah terminal.
    if (taskStreamTerminal) {
      // FIX: sse-close-reset — penanda terminal berlaku PER TASK. Kalau task
      // yang dipantau sekarang BEDA dari task yang stream-nya sudah ditutup,
      // stream task-scoped WAJIB dibuka lagi. Sebelum ini penanda tidak pernah
      // dilepas, jadi task berikutnya tidak menerima event SSE sama sekali
      // (Workbench tampak ke-reset / kosong). Task yang SAMA tetap tidak
      // dibuka ulang (fix hang tetap berlaku).
      const nextTaskId = task.id || "";
      if (!nextTaskId || nextTaskId === taskStreamTaskId) return;
      taskStreamTerminal = false;
    }
    if (!source) connectStream();
  }

  function closeStream() {
    if (source) source.close();
    if (queueSource) queueSource.close();
    source = null;
    queueSource = null;
    taskStreamTerminal = false;
  }

  return { connected, connectStream, ensureStream, closeTaskStream, closeStream };
}
