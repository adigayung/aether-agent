// Regression test (Node built-in `assert`, TANPA framework/dependency baru)
// untuk RENTANG BARIS di Agent Activity:
//   - Baris activity menampilkan `path:start-end` bila payload membawa rentang
//     (read_file/edit_file), `path (outline)` untuk mode structure, dan
//     `path:1-total` untuk baca file utuh.
//   - Repeated activity dihitung per path + RENTANG: baca file sama dengan
//     rentang beda BUKAN repeated.
//   - Data rentang diambil dari payload yang SUDAH ADA (`start_line`/`end_line`
//     pada content observation) — tanpa mengubah tool/dedup/backend.
//
// Jalankan: node web/frontend/src/activityRange.test.mjs

import assert from "node:assert/strict";
import {
  buildAgentActivityCopy,
  countRepeatedActivity,
  formatActivityLines,
} from "./activityCopy.js";

const PATH = "src/agent_ai/core/orchestrator.py";

function obsRead(path, extra = {}, tool = "read_file") {
  return {
    event_type: "observation_received",
    timestamp: 1700000005,
    payload: { tool, success: true, content: { path, ...extra } },
  };
}

function activityFor(events) {
  return formatActivityLines(events).join("\n");
}

// --- 1. Baca rentang: `path:start-end` ---------------------------------------
const rangeText = activityFor([
  obsRead(PATH, { start_line: 1200, end_line: 1450, total_lines: 4495 }),
]);
assert.ok(
  rangeText.includes(`${PATH}:1200-1450`),
  `baris activity memuat path:start-end (got: ${rangeText})`
);
// total_lines tetap info file utuh, bukan pengganti rentang.
assert.ok(rangeText.includes("4495 lines"), "jumlah baris file tetap ditampilkan");

// --- 2. Outline (mode structure): `path (outline)` ---------------------------
const outlineText = activityFor([
  obsRead(PATH, { total_lines: 4495, symbol_count: 12, outline: "def main  line 1" }),
]);
assert.ok(
  outlineText.includes(`${PATH} (outline)`),
  `outline ditandai (outline) (got: ${outlineText})`
);
assert.ok(!outlineText.includes(`${PATH}:`), "outline tidak menampilkan angka rentang");

// --- 3. Baca file utuh (tanpa start/end): `path:1-total` ---------------------
const fullText = activityFor([obsRead(PATH, { total_lines: 4495 })]);
assert.ok(
  fullText.includes(`${PATH}:1-4495`),
  `baca file utuh menampilkan 1-total (got: ${fullText})`
);

// --- 4. Payload tanpa info apa pun -> path apa adanya (tidak memaksa) --------
const bareText = activityFor([obsRead(PATH)]);
assert.ok(bareText.includes(PATH), "path tetap tampil");
assert.ok(!bareText.includes(`${PATH}:`), "tanpa data rentang tidak mengarang rentang");

// --- 5. edit_file: rentang ditampilkan kalau tersedia -----------------------
const editWithRange = activityFor([
  {
    event_type: "observation_received",
    timestamp: 1700000009,
    payload: {
      tool: "edit_file",
      success: true,
      content: {
        path: "src/agent_ai/tools/filesystem.py",
        start_line: 100,
        end_line: 140,
        total_lines: 888,
      },
    },
  },
]);
assert.ok(
  editWithRange.includes("src/agent_ai/tools/filesystem.py:100-140"),
  `edit_file dengan rentang menampilkan path:start-end (got: ${editWithRange})`
);

const editNoRange = activityFor([
  {
    event_type: "observation_received",
    timestamp: 1700000010,
    payload: {
      tool: "edit_file",
      success: true,
      content: { path: "src/agent_ai/tools/filesystem.py", total_lines: 888 },
    },
  },
]);
assert.ok(
  editNoRange.includes("src/agent_ai/tools/filesystem.py"),
  "edit_file tanpa rentang tetap tampil (path apa adanya)"
);
assert.ok(
  !editNoRange.includes("filesystem.py:100-140"),
  "edit_file tanpa data rentang tidak menampilkan rentang palsu"
);

// --- 6. Repeated activity dihitung per path + RENTANG ------------------------
// File sama, rentang BEDA -> bukan repeated.
const differentRanges = countRepeatedActivity([
  obsRead(PATH, { start_line: 1, end_line: 200, total_lines: 4495 }),
  obsRead(PATH, { start_line: 1200, end_line: 1450, total_lines: 4495 }),
  obsRead(PATH, { start_line: 2000, end_line: 2100, total_lines: 4495 }),
]);
assert.deepEqual(
  differentRanges,
  { items: [], total: 0 },
  "baca file sama dengan rentang berbeda BUKAN repeated"
);

// Rentang sama persis berulang -> repeated, rentang ikut di item.
const sameRange = countRepeatedActivity([
  obsRead(PATH, { start_line: 1200, end_line: 1450, total_lines: 4495 }),
  obsRead(PATH, { start_line: 1200, end_line: 1450, total_lines: 4495 }),
  obsRead(PATH, { start_line: 1, end_line: 200, total_lines: 4495 }),
]);
assert.equal(sameRange.total, 2, "hanya rentang yang diulang yang dihitung");
assert.equal(sameRange.items.length, 1, "satu item repeated");
assert.equal(sameRange.items[0].path, PATH);
assert.equal(sameRange.items[0].range, "1200-1450", "rentang ikut disimpan di item repeated");
assert.equal(sameRange.items[0].label, `${PATH}:1200-1450`);
assert.equal(sameRange.items[0].count, 2);

// Dua rentang berbeda yang MASING-MASING diulang -> dua item repeated.
const twoRepeated = countRepeatedActivity([
  obsRead(PATH, { start_line: 1, end_line: 100, total_lines: 4495 }),
  obsRead(PATH, { start_line: 1, end_line: 100, total_lines: 4495 }),
  obsRead(PATH, { start_line: 500, end_line: 600, total_lines: 4495 }),
  obsRead(PATH, { start_line: 500, end_line: 600, total_lines: 4495 }),
]);
assert.equal(twoRepeated.items.length, 2, "dua rentang berbeda yang diulang = dua item");
assert.equal(twoRepeated.total, 4);

// Baca file utuh (tanpa start/end) dua kali -> repeated (kunci 1-total).
const fullTwice = countRepeatedActivity([
  obsRead(PATH, { total_lines: 4495 }),
  obsRead(PATH, { total_lines: 4495 }),
]);
assert.equal(fullTwice.items.length, 1, "baca file utuh 2x tetap terdeteksi repeated");
assert.equal(fullTwice.items[0].label, `${PATH}:1-4495`);

// Outline dua kali -> repeated dengan label (outline).
const outlineTwice = countRepeatedActivity([
  obsRead(PATH, { total_lines: 4495, outline: "x" }),
  obsRead(PATH, { total_lines: 4495, outline: "x" }),
]);
assert.equal(outlineTwice.items.length, 1);
assert.equal(outlineTwice.items[0].label, `${PATH} (outline)`);

// --- 7. Daftar repeated di copy memuat rentang -------------------------------
const copyText = buildAgentActivityCopy({
  events: [
    obsRead(PATH, { start_line: 1200, end_line: 1450, total_lines: 4495 }),
    obsRead(PATH, { start_line: 1200, end_line: 1450, total_lines: 4495 }),
    obsRead(PATH, { start_line: 1, end_line: 200, total_lines: 4495 }),
  ],
  meta: { taskId: "range-task", status: "completed" },
});
const idxRepeated = copyText.indexOf("[REPEATED ACTIVITY]");
assert.ok(idxRepeated !== -1, "section [REPEATED ACTIVITY] ada");
const repeatedBlock = copyText.slice(idxRepeated);
assert.ok(
  repeatedBlock.includes(`- ${PATH}:1200-1450 × 2`),
  `daftar repeated menampilkan rentang (got: ${repeatedBlock.split("\n").slice(0, 4).join(" | ")})`
);
assert.ok(
  !repeatedBlock.includes("1-200"),
  "rentang yang tidak diulang tidak masuk daftar repeated"
);
// Baris ACTIVITY juga memuat rentang masing-masing bacaan.
assert.ok(copyText.includes(`${PATH}:1200-1450`), "ACTIVITY memuat rentang bacaan");

// --- 8. Baca per SYMBOL: `path · nama (N baris)`, bukan rentang baris -------
const symText = activityFor([
  obsRead(PATH, {
    total_lines: 4495,
    start_line: 880,
    end_line: 999,
    symbol: { name: "_completion_gate", qualified_name: "_completion_gate", start_line: 880, end_line: 999 },
  }),
]);
assert.ok(
  symText.includes(`${PATH} · _completion_gate (120 baris)`),
  `baca symbol menampilkan nama symbol + jumlah baris (got: ${symText})`
);
assert.ok(!symText.includes(`${PATH}:880-999`), "baca symbol TIDAK menampilkan rentang baris");

// Label symbol juga dipakai di daftar repeated (kunci = label symbol).
const symRepeated = countRepeatedActivity([
  obsRead(PATH, { total_lines: 4495, symbol: { qualified_name: "_completion_gate", start_line: 880, end_line: 999 } }),
  obsRead(PATH, { total_lines: 4495, symbol: { qualified_name: "_completion_gate", start_line: 880, end_line: 999 } }),
]);
assert.equal(symRepeated.items.length, 1, "baca symbol yang sama 2x = repeated");
assert.equal(symRepeated.items[0].label, `${PATH} · _completion_gate (120 baris)`);

console.log("[OK] activityRange: rentang read_file/edit_file ditampilkan + repeated dihitung per path+rentang.");
