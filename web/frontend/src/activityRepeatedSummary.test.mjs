// Regression test (Node built-in `assert`, TANPA framework/dependency baru)
// untuk RINGKASAN "Repeated activity" di Agent Activity UI
// (web/frontend/src/components/AgentActivity.vue):
//   - Ringkasan ditampilkan di BAWAH log activity (bukan badge inline di baris)
//   - Format sama dengan yang dicopy ke chat:
//       [REPEATED ACTIVITY]
//       - path:start-end × N
//       Total repeated activity: N
//     dan blok TIDAK dirender sama sekali bila tidak ada yang berulang.
//   - Hitungan per path + RENTANG read_file memakai countRepeatedActivity
//     (fungsi yang sama dengan copy clipboard) -> search tidak ikut dicampur.
//   - Badge/state "repeated" inline di baris aktivitas sudah TIDAK ada.
//
// Jalankan: node web/frontend/src/activityRepeatedSummary.test.mjs

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { countRepeatedActivity, buildAgentActivityCopy } from "./activityCopy.js";

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, "components", "AgentActivity.vue"), "utf8");

// --- 1. Ringkasan di bawah log, format sama seperti copy ---------------------
assert.ok(src.includes("[REPEATED ACTIVITY]"), "judul [REPEATED ACTIVITY] ada di UI");
assert.ok(
  src.includes("- {{ rep.label || rep.path }} × {{ rep.count }}"),
  "baris ringkasan berformat `- path:start-end × N`"
);
assert.ok(src.includes("Total repeated activity: {{ repeatedTotal }}"), "baris total `Total repeated activity: N`");
// Blok repeated HANYA dirender saat daftar repeated TIDAK kosong.
// Fallback "No repeated activity." dihapus supaya blok tidak tampil saat bersih.
assert.ok(
  !src.includes("No repeated activity."),
  "fallback `No repeated activity.` sudah dihapus dari UI"
);
assert.ok(
  src.includes('v-if="!empty && repeats.length"'),
  "blok [REPEATED ACTIVITY] dirender hanya bila repeats tidak kosong"
);
assert.ok(
  !src.includes("act-repeated-empty"),
  "elemen kosong `act-repeated-empty` sudah tidak ada"
);

// Urutan tempat: blok ringkasan dirender SETELAH timeline (di bawah log).
const tpl = src.slice(src.indexOf("<template>"));
const idxLoop = tpl.indexOf("v-for=\"item in timeline\"");
const idxSummary = tpl.indexOf("act-repeated");
assert.ok(idxLoop !== -1 && idxSummary !== -1, "loop timeline + blok ringkasan ada di template");
assert.ok(idxSummary > idxLoop, "ringkasan dirender di bawah log activity");

// --- 2. Warna oranye + ikon peringatan dipakai di JUDUL ringkasan ------------
assert.ok(
  /act-repeated-title[^>]*>[\s\S]{0,200}repeatedVisual\.icon[\s\S]{0,80}\[REPEATED ACTIVITY\]/.test(src),
  "ikon peringatan (repeatedVisual.icon) dipakai di judul ringkasan"
);
assert.ok(
  src.includes("const repeatedVisual = activityVisual(\"repeated\")"),
  "warna oranye repeated diambil dari tabel ACTIVITY_VISUALS"
);

// --- 3. Badge inline repeated di baris sudah dihapus -------------------------
assert.ok(!src.includes("stateText = \"repeated\""), "tidak ada lagi stateText 'repeated' inline");
assert.ok(
  !src.includes("class=\"act-row repeat warn\"") && !src.includes("· read {{ rep.count }}×"),
  "badge repeated inline di baris sudah dihapus"
);

// --- 4. Hitungan memakai fungsi copy yang sama (path + rentang, read_file) ---
assert.ok(
  src.includes("countRepeatedActivity(props.events || [])"),
  "UI memakai countRepeatedActivity (logika sama dengan copy clipboard)"
);
assert.ok(!/const repeats = computed\(\(\) => \{/.test(src), "hitungan lama yang diduplikasi sudah diganti");

// Perilaku fungsi: rentang beda bukan repeated; search_code tidak dicampur.
const PATH = "web/frontend/src/App.vue";
const obs = (extra, tool = "read_file") => ({
  event_type: "observation_received",
  payload: { tool, content: { path: PATH, ...extra } },
});
const differentRanges = countRepeatedActivity([
  obs({ start_line: 1, end_line: 50 }),
  obs({ start_line: 100, end_line: 150 }),
]);
assert.deepEqual(differentRanges, { items: [], total: 0 });
const mixed = countRepeatedActivity([
  obs({ start_line: 10, end_line: 20 }),
  obs({ start_line: 10, end_line: 20 }),
  { event_type: "observation_received", payload: { tool: "search_code", content: { count: 3 } } },
  { event_type: "observation_received", payload: { tool: "search_code", content: { count: 3 } } },
]);
assert.equal(mixed.items.length, 1, "hanya read_file yang masuk ringkasan");
assert.equal(mixed.items[0].label, `${PATH}:10-20`);
assert.equal(mixed.total, 2);

// --- 5. Repeated kosong vs ada: UI + copy log --------------------------------
// (a) Repeated KOSONG -> tidak tampil di UI, dan tidak ada di hasil copy.
const emptyCopy = buildAgentActivityCopy({
  events: [{ event_type: "task_started", timestamp: 1700000001, payload: {} }],
  meta: { taskId: "t-empty", status: "completed" },
});
assert.equal(
  emptyCopy.indexOf("[REPEATED ACTIVITY]"),
  -1,
  "repeated kosong: [REPEATED ACTIVITY] tidak ada di hasil copy"
);
assert.ok(
  !emptyCopy.includes("No repeated activity."),
  "repeated kosong: 'No repeated activity.' tidak ada di hasil copy"
);
assert.ok(emptyCopy.includes("[READ SUMMARY]"), "repeated kosong: [READ SUMMARY] tetap ada (tidak diubah)");

// (b) Repeated ADA -> tetap tampil di UI maupun di hasil copy, format sama.
const filledCopy = buildAgentActivityCopy({
  events: [
    obs({ start_line: 10, end_line: 20 }),
    obs({ start_line: 10, end_line: 20 }),
  ],
  meta: { taskId: "t-filled", status: "completed" },
});
assert.ok(filledCopy.includes("[REPEATED ACTIVITY]"), "repeated ada: section [REPEATED ACTIVITY] ada di copy");
assert.ok(filledCopy.includes(`- ${PATH}:10-20 × 2`), "repeated ada: baris ringkasan sama seperti UI");
assert.ok(filledCopy.includes("Total repeated activity: 2"), "repeated ada: baris total sama seperti UI");
assert.ok(filledCopy.includes("[READ SUMMARY]"), "repeated ada: [READ SUMMARY] tetap ada (tidak diubah)");

console.log("[OK] activityRepeatedSummary: ringkasan repeated di bawah log (format copy, oranye+⚠ di judul), badge inline dihapus, blok hanya dirender saat ada isinya (UI + copy).");
