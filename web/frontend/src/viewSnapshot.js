// FIX: hang-reset — helper murni (tanpa Vue/DOM) untuk:
//   1) membatasi jumlah event yang dirender (MAX_ACTIVITY = 500),
//   2) menyimpan / memulihkan SNAPSHOT TAMPILAN terakhir ke sessionStorage.
//
// Ini HANYA untuk tampilan (biar Workbench tidak kosong setelah task selesai /
// setelah halaman di-refresh). Sumber kebenaran data tetap backend
// (Activity API + Report API / .aether/log). Snapshot tidak pernah dikirim ke
// backend dan tidak mengubah log apa pun.

export const VIEW_SNAPSHOT_KEY = "aether.workbench.lastView";
export const MAX_VIEW_EVENTS = 500;

/** Ambil `max` event TERAKHIR dari list (tidak membuang data asli). */
export function limitEvents(list, max = MAX_VIEW_EVENTS) {
  if (!Array.isArray(list)) return [];
  if (!Number.isFinite(max) || max <= 0) return [];
  return list.length > max ? list.slice(list.length - max) : list.slice();
}

function snapshotStorage() {
  // SSR / Node (unit test) tidak punya sessionStorage -> snapshot dilewati.
  try {
    if (typeof sessionStorage === "undefined" || !sessionStorage) return null;
    return sessionStorage;
  } catch (e) {
    return null;
  }
}

/** Simpan tampilan terakhir (taskId + history terbatas + report). */
export function saveViewSnapshot({ taskId, historyEvents, report } = {}) {
  const store = snapshotStorage();
  if (!store) return false;
  try {
    store.setItem(
      VIEW_SNAPSHOT_KEY,
      JSON.stringify({
        taskId: taskId || "",
        historyEvents: limitEvents(historyEvents || [], MAX_VIEW_EVENTS),
        report: typeof report === "string" && report ? report : null,
        savedAt: Date.now(),
      })
    );
    return true;
  } catch (e) {
    // Quota penuh / JSON gagal -> snapshot dilewati, alur utama tidak terganggu.
    return false;
  }
}

/** Baca snapshot tampilan terakhir; null bila tidak ada / rusak. */
export function loadViewSnapshot() {
  const store = snapshotStorage();
  if (!store) return null;
  try {
    const raw = store.getItem(VIEW_SNAPSHOT_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return null;
    return {
      taskId: typeof parsed.taskId === "string" ? parsed.taskId : "",
      historyEvents: Array.isArray(parsed.historyEvents) ? parsed.historyEvents : [],
      report: typeof parsed.report === "string" ? parsed.report : null,
      savedAt: typeof parsed.savedAt === "number" ? parsed.savedAt : 0,
    };
  } catch (e) {
    return null;
  }
}

export function clearViewSnapshot() {
  const store = snapshotStorage();
  if (!store) return;
  try {
    store.removeItem(VIEW_SNAPSHOT_KEY);
  } catch (e) {
    // abaikan
  }
}
