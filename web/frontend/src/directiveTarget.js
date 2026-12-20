// Logika murni (tanpa Vue) untuk tab "Sisipkan Arahan" di Task Composer.
//
// Aturan target arahan (kontrak fitur "Kirim Arahan"):
//   - Target TIDAK dipilih lewat dropdown.
//   - Target diambil dari task yang sedang DIBUKA di layar saat form dibuka.
//   - Bila tidak ada task dibuka dan tidak ada task yang berjalan -> tab mati.
//   - Bila hanya ada satu task yang berjalan -> task itu targetnya.
//   - Bila task target keburu selesai saat user mengetik -> tombol Kirim Arahan
//     mati + tulisan kecil "Task sudah selesai" (teks TIDAK dihapus).
//
// Semua fungsi deterministik & bebas side-effect agar mudah diuji (node assert).

//: Status lifecycle task yang sudah terminal (tidak bisa menerima arahan lagi).
export const TERMINAL_TASK_STATUSES = ["completed", "failed", "cancelled"];

//: Status yang berarti task sedang berjalan / siap menerima arahan sisipan.
export const ACTIVE_DIRECTIVE_STATUSES = [
  "running",
  "prepared",
  "planning",
  "executing",
  "validating",
];

export const DIRECTIVE_FINISHED_HINT = "Task sudah selesai";

//: Pilih task target arahan: task yang dibuka di layar > task yang berjalan.
export function pickDirectiveTarget(viewedTaskId, runningTaskId) {
  const viewed = String(viewedTaskId || "").trim();
  if (viewed) return viewed;
  return String(runningTaskId || "").trim();
}

//: Status tab + tombol "Kirim Arahan" untuk target yang SUDAH dipilih.
//:   available : tab "Sisipkan Arahan" boleh dibuka
//:   active    : tombol "Kirim Arahan" boleh ditekan
//:   finished  : tampilkan tulisan kecil "Task sudah selesai"
export function directiveTargetState({
  targetId = "",
  viewedTaskId = "",
  viewedStatus = "",
  runningTaskId = "",
} = {}) {
  const id = String(targetId || "").trim();
  if (!id) {
    // Tidak ada task dibuka dan tidak ada task jalan -> tab mati.
    return { available: false, active: false, finished: false };
  }
  const viewed = String(viewedTaskId || "").trim();
  const running = String(runningTaskId || "").trim();
  const status = String(viewedStatus || "").trim().toLowerCase();
  const isViewedTarget = viewed === id;
  const isRunningTarget = running === id;

  if (isViewedTarget && TERMINAL_TASK_STATUSES.includes(status)) {
    return { available: true, active: false, finished: true };
  }
  if (isRunningTarget) {
    return { available: true, active: true, finished: false };
  }
  if (isViewedTarget) {
    // Task yang dibuka tapi belum/tidak berjalan (mis. queued) -> belum bisa.
    if (ACTIVE_DIRECTIVE_STATUSES.includes(status)) {
      return { available: true, active: true, finished: false };
    }
    return { available: true, active: false, finished: false };
  }
  // Target bukan task yang dibuka dan bukan task yang berjalan lagi -> selesai.
  return { available: true, active: false, finished: true };
}

//: Tab default SELALU "Task Baru".
export function defaultComposerTab() {
  return "new";
}

//: Apakah tab "Sisipkan Arahan" boleh dipilih/diaktifkan.
export function normalizeComposerTab(requestedTab, available) {
  if (requestedTab === "directive" && available) return "directive";
  return "new";
}
