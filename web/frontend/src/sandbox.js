// Identitas SANDBOX (TAHAP 1 — fondasi): tab ID + heartbeat.
//
// Model identitas: sandbox = COOKIE browser (dibuat backend, HttpOnly) +
// TAB ID (dibuat frontend, sekali per tab).
//
//   * TAB ID dibuat SEKALI per tab dan disimpan di sessionStorage, sehingga
//     refresh tab memakai tab ID yang sama (sandbox sama), sedangkan tab baru
//     (atau window baru) mendapat tab ID baru -> sandbox berbeda.
//   * Tab ID dikirim di setiap request API lewat header `X-Aether-Tab-Id`.
//   * SSE/EventSource TIDAK bisa mengirim header custom -> tab ID dikirim
//     lewat query parameter `tab_id`.
//   * Heartbeat berkala (~30 detik) ke /api/sandbox/heartbeat: middleware
//     backend memperpanjang umur cookie + catatan sandbox jadi 2 jam sejak
//     aktivitas terakhir. Heartbeat berhenti > ~2 menit -> sandbox dibersihkan
//     server.
//
// Modul ini TIDAK mengubah tampilan/behavior UI lain: hanya identitas tab dan
// heartbeat. Tidak ada logic agent di sini.

//: Key sessionStorage untuk tab ID (per-tab, bertahan saat refresh).
export const TAB_ID_STORAGE_KEY = "aether.sandbox.tabId";

//: Header request untuk tab ID (dibaca backend, lihat api/sandbox.py).
export const TAB_ID_HEADER = "X-Aether-Tab-Id";

//: Query parameter untuk SSE/EventSource (tidak bisa kirim header custom).
export const TAB_ID_QUERY_PARAM = "tab_id";

//: Interval heartbeat (ms) — backend grace period ±2 menit.
export const HEARTBEAT_INTERVAL_MS = 30 * 1000;

//: Endpoint heartbeat (relatif ke base /api yang dipakai api.js).
export const HEARTBEAT_PATH = "/sandbox/heartbeat";

function safeSessionStorage() {
  // SSR / Node (unit test) tidak punya sessionStorage -> identitas dilewati.
  try {
    if (typeof sessionStorage === "undefined" || !sessionStorage) return null;
    return sessionStorage;
  } catch {
    return null;
  }
}

function newTabId() {
  try {
    if (typeof crypto !== "undefined" && crypto.randomUUID) {
      return crypto.randomUUID();
    }
  } catch {
    // fallback di bawah
  }
  const rand = Math.random().toString(36).slice(2, 10);
  return `tab-${Date.now().toString(36)}-${rand}`;
}

let cachedTabId = "";

/**
 * Ambil tab ID untuk tab ini; dibuat sekali lalu disimpan di sessionStorage.
 *
 * Refresh tab -> nilai sama (sandbox sama). Tab baru -> nilai baru.
 * Mengembalikan "" bila sessionStorage tidak tersedia (SSR/Node).
 */
export function getTabId() {
  if (cachedTabId) return cachedTabId;
  const storage = safeSessionStorage();
  if (!storage) return "";
  let value = "";
  try {
    value = storage.getItem(TAB_ID_STORAGE_KEY) || "";
  } catch {
    value = "";
  }
  if (!value) {
    value = newTabId();
    try {
      storage.setItem(TAB_ID_STORAGE_KEY, value);
    } catch {
      // storage penuh/ditolak: tetap pakai nilai in-memory untuk tab ini.
    }
  }
  cachedTabId = value;
  return cachedTabId;
}

/** Reset cache in-memory (dipakai test; tidak dipakai runtime UI). */
export function _resetTabIdCache() {
  cachedTabId = "";
}

/**
 * Header tambahan untuk request API (tab ID untuk identitas sandbox).
 * Mengembalikan object kosong bila tab ID tidak tersedia (SSR/Node).
 */
export function sandboxHeaders() {
  const tabId = getTabId();
  return tabId ? { [TAB_ID_HEADER]: tabId } : {};
}

/**
 * Query string tambahan untuk SSE/EventSource (EventSource tidak bisa
 * mengirim header custom). Mengembalikan "" bila tab ID tidak tersedia.
 */
export function sandboxQuery() {
  const tabId = getTabId();
  if (!tabId) return "";
  const params = new URLSearchParams();
  params.set(TAB_ID_QUERY_PARAM, tabId);
  return params.toString();
}

/**
 * Kirim satu heartbeat ke backend (memperpanjang umur cookie + sandbox).
 * Tidak pernah melempar error: heartbeat bersifat best-effort dan TIDAK boleh
 * mengganggu pemakaian UI.
 */
export async function sendHeartbeat(base = "/api") {
  try {
    await fetch(`${base}${HEARTBEAT_PATH}`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...sandboxHeaders() },
    });
  } catch {
    // Best effort: kegagalan jaringan tidak boleh mengganggu UI.
  }
}

/**
 * Mulai heartbeat berkala. Mengembalikan fungsi `stop()`.
 *
 * Args:
 *   intervalMs: interval heartbeat (default 30 detik).
 *   base: base URL API (default "/api").
 */
export function startSandboxHeartbeat(
  intervalMs = HEARTBEAT_INTERVAL_MS,
  base = "/api"
) {
  if (typeof setInterval !== "function") return () => {};
  let timer = null;
  try {
    // Heartbeat pertama langsung (memastikan cookie + sandbox tercatat).
    sendHeartbeat(base);
    timer = setInterval(() => sendHeartbeat(base), Math.max(1000, intervalMs));
  } catch {
    return () => {};
  }
  return function stop() {
    if (timer !== null) {
      try {
        clearInterval(timer);
      } catch {
        // ignore
      }
      timer = null;
    }
  };
}
