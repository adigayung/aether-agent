// Verifikasi TERARAH (partial) — TAHAP 1 fondasi identitas sandbox (frontend).
//
// Yang diuji:
//   1. tab ID dibuat sekali per tab & disimpan di sessionStorage
//   2. refresh tab (module di-load ulang, sessionStorage sama) -> tab ID SAMA
//   3. tab baru (sessionStorage kosong) -> tab ID BARU  => sandbox berbeda
//   4. tab ID dikirim lewat header `X-Aether-Tab-Id` di request API (fetch)
//   5. SSE/EventSource: tab ID dikirim lewat query parameter `tab_id`
//   6. heartbeat berkala (~30 detik) memanggil /api/sandbox/heartbeat
//
// Jalankan: node web/frontend/src/sandbox.test.mjs

import assert from "node:assert/strict";

// --- sessionStorage minimal (Node tidak punya) ------------------------------
function installSessionStorage(initial = {}) {
  const store = new Map(Object.entries(initial));
  globalThis.sessionStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => {
      store.set(k, String(v));
    },
    removeItem: (k) => {
      store.delete(k);
    },
    _dump: () => Object.fromEntries(store.entries()),
  };
  return globalThis.sessionStorage;
}

const {
  TAB_ID_HEADER,
  TAB_ID_QUERY_PARAM,
  TAB_ID_STORAGE_KEY,
  HEARTBEAT_INTERVAL_MS,
  getTabId,
  sandboxHeaders,
  sandboxQuery,
  sendHeartbeat,
  startSandboxHeartbeat,
  _resetTabIdCache,
} = await import("./sandbox.js");

let failures = 0;
function check(name, fn) {
  try {
    fn();
    console.log(`PASS: ${name}`);
  } catch (err) {
    failures += 1;
    console.error(`FAIL: ${name} -> ${err.message}`);
  }
}

// --- 1. tab ID dibuat sekali & disimpan di sessionStorage -------------------
check("tab ID dibuat sekali dan disimpan di sessionStorage", () => {
  installSessionStorage();
  _resetTabIdCache();
  const first = getTabId();
  assert.ok(first, "tab ID harus terisi");
  assert.equal(globalThis.sessionStorage.getItem(TAB_ID_STORAGE_KEY), first);
  // Panggilan berikutnya = nilai yang sama (tidak regenerate).
  assert.equal(getTabId(), first);
});

// --- 2. refresh tab -> tab ID sama -----------------------------------------
check("refresh tab (sessionStorage sama) -> tab ID sama", () => {
  const persisted = globalThis.sessionStorage._dump();
  // Simulasi refresh: cache in-memory hilang, sessionStorage bertahan.
  _resetTabIdCache();
  installSessionStorage(persisted);
  const afterRefresh = getTabId();
  assert.equal(afterRefresh, persisted[TAB_ID_STORAGE_KEY]);
});

// --- 3. tab baru -> tab ID baru --------------------------------------------
check("tab baru (sessionStorage kosong) -> tab ID baru", () => {
  const previous = Object.values(globalThis.sessionStorage._dump())[0];
  installSessionStorage();
  _resetTabIdCache();
  const fresh = getTabId();
  assert.ok(fresh);
  assert.notEqual(fresh, previous);
});

// --- 4. tab ID dikirim lewat header di request API -------------------------
check("sandboxHeaders mengirim X-Aether-Tab-Id", () => {
  const headers = sandboxHeaders();
  assert.equal(headers[TAB_ID_HEADER], getTabId());
  assert.equal(TAB_ID_HEADER, "X-Aether-Tab-Id");
});

// --- 5. SSE: tab ID lewat query parameter ----------------------------------
check("sandboxQuery mengirim tab_id untuk SSE", () => {
  const qs = sandboxQuery();
  const params = new URLSearchParams(qs);
  assert.equal(params.get(TAB_ID_QUERY_PARAM), getTabId());
  assert.equal(TAB_ID_QUERY_PARAM, "tab_id");
});

// --- 6. heartbeat ----------------------------------------------------------
await (async () => {
  const calls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options });
    return { ok: true, text: async () => "{}" };
  };
  try {
    await sendHeartbeat("/api");
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, "/api/sandbox/heartbeat");
    assert.equal(calls[0].options.method, "POST");
    assert.equal(calls[0].options.credentials, "same-origin");
    assert.equal(
      calls[0].options.headers[TAB_ID_HEADER],
      getTabId(),
      "heartbeat harus membawa tab ID"
    );
    console.log("PASS: heartbeat POST /api/sandbox/heartbeat + tab ID header");

    // Interval default ~30 detik.
    assert.equal(HEARTBEAT_INTERVAL_MS, 30000);
    console.log("PASS: HEARTBEAT_INTERVAL_MS = 30000 (~30 detik)");

    // startSandboxHeartbeat: heartbeat pertama langsung + interval, stop bekerja.
    const intervals = [];
    const originalSetInterval = globalThis.setInterval;
    const originalClearInterval = globalThis.clearInterval;
    globalThis.setInterval = (fn, ms) => {
      intervals.push({ fn, ms });
      return intervals.length;
    };
    globalThis.clearInterval = () => {};
    try {
      const before = calls.length;
      const stop = startSandboxHeartbeat();
      assert.equal(calls.length, before + 1, "heartbeat pertama langsung jalan");
      assert.equal(intervals.length, 1);
      assert.equal(intervals[0].ms, HEARTBEAT_INTERVAL_MS);
      // Panggil callback interval -> heartbeat berikutnya.
      await intervals[0].fn();
      assert.equal(calls.length, before + 2);
      stop();
      console.log("PASS: heartbeat berkala 30 detik + stop()");
    } finally {
      globalThis.setInterval = originalSetInterval;
      globalThis.clearInterval = originalClearInterval;
    }
  } finally {
    globalThis.fetch = originalFetch;
  }
})();

// --- 7. tanpa sessionStorage (SSR/Node) -> tidak error ----------------------
check("tanpa sessionStorage (SSR) -> tab ID kosong, tidak melempar", () => {
  delete globalThis.sessionStorage;
  _resetTabIdCache();
  assert.equal(getTabId(), "");
  assert.deepEqual(sandboxHeaders(), {});
  assert.equal(sandboxQuery(), "");
});

if (failures > 0) {
  console.error(`\n=== ${failures} CHECK GAGAL ===`);
  process.exit(1);
} else {
  console.log("\n=== SEMUA CHECK LULUS ===");
}
