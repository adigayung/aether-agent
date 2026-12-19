// Regression test (Node built-in `assert`, TANPA framework/dependency baru)
// untuk RINGKASAN HASIL di Agent Activity (tampilan + teks yang dicopy):
//
//   1. [READ SUMMARY] — file paling banyak dibaca, urut total baris dibaca
//      terbesar, maksimal 5 file:
//        - path · dibaca N× · total X baris · isi file Y baris · tumpang tindih Z baris
//      Tumpang tindih = baris yang dibaca lebih dari sekali; outline TIDAK
//      dihitung sebagai baris isi; baca file utuh dihitung 1..total.
//      [REPEATED ACTIVITY] tetap dipertahankan di bawahnya.
//   2. Search menampilkan query: `Searching "<query>" di <path>` dan
//      `search_code "<query>" → N matches · path`. Query panjang dipotong rapi.
//      Hasil 0 dibuat redup (flag `dim` di komponen).
//   3. Edit menampilkan `+baris -baris` (bukan rentang 1-total); fence rentang
//      hanya ditampilkan bila payload memang membawa start_line/end_line.
//   4. Ukuran hasil tool per baris (~token, estimator sama dengan token
//      composition len/4) + flag peringatan di atas 10K token.
//   5. Hasil test diringkas (`54 passed`, `2 failed`) bila polanya ada; kalau
//      tidak, tetap exit code seperti sebelumnya.
//
// Semua data diambil dari payload yang SUDAH ADA (read_file observation,
// search_code observation, change_detected additions/deletions, run_command
// stdout) — test ini TIDAK mengubah tool/dedup/backend.
//
// Jalankan: node web/frontend/src/activityReadSummary.test.mjs

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import {
  READ_SUMMARY_MAX_FILES,
  RESULT_SIZE_WARN_TOKENS,
  SEARCH_QUERY_MAX_CHARS,
  buildAgentActivityCopy,
  estimateResultTokens,
  extractTestSummary,
  formatResultSize,
  formatActivityLines,
  summarizeReadActivity,
} from "./activityCopy.js";

const here = dirname(fileURLToPath(import.meta.url));
const src = readFileSync(join(here, "components", "AgentActivity.vue"), "utf8");
const TRACKER = "src/agent_ai/changes/tracker.py";

function readEvent(content, ts = 1700000001) {
  return {
    event_type: "observation_received",
    timestamp: ts,
    payload: { tool: "read_file", success: true, content },
  };
}

// ============================================================================
// 1. [READ SUMMARY]
// ============================================================================
assert.equal(READ_SUMMARY_MAX_FILES, 5, "maksimal 5 file pada READ SUMMARY");

// Kasus yang dilaporkan: file dibaca belasan kali dengan rentang BERBEDA.
const manyRanges = [];
for (let i = 0; i < 14; i++) {
  manyRanges.push(readEvent({ path: TRACKER, start_line: 1, end_line: 150, total_lines: 1261 }));
}
// + satu rentang lain supaya total bacaan berbeda dari tumpang tindih.
manyRanges.push(readEvent({ path: TRACKER, start_line: 400, end_line: 500, total_lines: 1261 }));

const summary = summarizeReadActivity(manyRanges);
assert.equal(summary.items.length, 1, "satu file = satu baris ringkasan");
const tracker = summary.items[0];
assert.equal(tracker.path, TRACKER);
assert.equal(tracker.count, 15, "jumlah pembacaan dihitung (bukan hanya rentang identik)");
assert.equal(tracker.linesRead, 14 * 150 + 101, "total baris = jumlah baris tiap rentang");
assert.equal(tracker.fileLines, 1261, "isi file diambil dari total_lines");
// Tumpang tindih = baris 1..150 yang terbaca 14x (150 baris), 400..500 hanya 1x.
assert.equal(tracker.overlapLines, 150, "tumpang tindih = baris yang dibaca lebih dari sekali");

// Outline TIDAK dihitung sebagai baris isi, tetapi tetap satu pembacaan.
const withOutline = summarizeReadActivity([
  readEvent({ path: TRACKER, start_line: 1, end_line: 100, total_lines: 1261 }),
  readEvent({ path: TRACKER, total_lines: 1261, outline: "Class.method  line 1" }),
]);
assert.equal(withOutline.items[0].count, 2, "baca outline tetap dihitung sebagai pembacaan");
assert.equal(withOutline.items[0].linesRead, 100, "outline tidak menambah baris isi");
assert.equal(withOutline.items[0].overlapLines, 0, "outline tidak membuat tumpang tindih");

// Baca file utuh (tanpa start/end) dihitung 1..total.
const fullRead = summarizeReadActivity([readEvent({ path: "a.py", total_lines: 300 })]);
assert.equal(fullRead.items[0].linesRead, 300, "baca utuh dihitung 1 sampai total baris");

// Baca per SYMBOL dihitung seperti baca rentang: baris symbol masuk total
// baris dibaca dan tumpang tindih (format READ SUMMARY tidak berubah).
const symSummary = summarizeReadActivity([
  readEvent({
    path: TRACKER,
    total_lines: 1261,
    symbol: { name: "_gate", qualified_name: "_gate", start_line: 100, end_line: 199 },
  }),
  readEvent({
    path: TRACKER,
    total_lines: 1261,
    symbol: { name: "_gate", qualified_name: "_gate", start_line: 100, end_line: 199 },
  }),
  readEvent({ path: TRACKER, start_line: 150, end_line: 249, total_lines: 1261 }),
]);
assert.equal(symSummary.items[0].linesRead, 100 + 100 + 100, "baris symbol masuk total baris dibaca");
assert.equal(symSummary.items[0].count, 3, "baca symbol tetap dihitung sebagai pembacaan");
// Tumpang tindih: 100..199 (2x) + 150..249 -> baris 100..199 tertutup >=2x (100 baris).
assert.equal(symSummary.items[0].overlapLines, 100, "baris symbol ikut dihitung tumpang tindih");

// Urutan: total baris dibaca TERBESAR dulu; maksimal 5 file.
const multi = [];
for (const [path, lines] of [
  ["a.py", 10],
  ["b.py", 500],
  ["c.py", 200],
  ["d.py", 900],
  ["e.py", 60],
  ["f.py", 400],
  ["g.py", 20],
]) {
  multi.push(readEvent({ path, start_line: 1, end_line: lines, total_lines: 1000 }));
}
const multiSummary = summarizeReadActivity(multi);
assert.equal(multiSummary.items.length, 5, "hanya 5 file yang ditampilkan");
assert.deepEqual(
  multiSummary.items.map((i) => i.path),
  ["d.py", "b.py", "f.py", "c.py", "e.py"],
  "urut dari total baris dibaca terbesar"
);
assert.equal(multiSummary.total, 7, "total file yang punya bacaan tetap dilaporkan");

// Format teks copy persis seperti spesifikasi.
const copyText = buildAgentActivityCopy({ events: manyRanges, meta: { taskId: "t-read" } });
const idxRead = copyText.indexOf("[READ SUMMARY]");
const idxRep = copyText.indexOf("[REPEATED ACTIVITY]");
assert.ok(idxRead !== -1, "bagian [READ SUMMARY] ada di copy");
assert.ok(idxRep !== -1, "bagian [REPEATED ACTIVITY] tetap ada");
assert.ok(idxRead < idxRep, "READ SUMMARY di atas REPEATED ACTIVITY (di bawah log)");
assert.ok(
  copyText.includes(
    `- ${TRACKER} · dibaca 15× · total ${14 * 150 + 101} baris · isi file 1261 baris · tumpang tindih 150 baris`
  ),
  `format READ SUMMARY sesuai spesifikasi (got: ${copyText.slice(idxRead, idxRep)})`
);
// READ SUMMARY berada SETELAH blok activity.
assert.ok(copyText.indexOf("[ACTIVITY]") < idxRead, "READ SUMMARY di bawah log activity");

// Tanpa bacaan -> tidak mengarang data.
assert.equal(summarizeReadActivity([]).items.length, 0);
assert.ok(
  buildAgentActivityCopy({ events: [], meta: { taskId: "x" } }).includes("[READ SUMMARY]"),
  "tanpa bacaan bagian READ SUMMARY tetap ada dengan fallback jelas"
);
// search_code / edit_file tidak dicampur ke ringkasan bacaan.
const notReads = summarizeReadActivity([
  { event_type: "observation_received", payload: { tool: "search_code", content: { count: 3 } } },
  { event_type: "observation_received", payload: { tool: "edit_file", content: { path: "a.py" } } },
]);
assert.equal(notReads.items.length, 0, "hanya read_file yang masuk READ SUMMARY");

// ============================================================================
// 2. SEARCH: query ditampilkan
// ============================================================================
const searchEvents = [
  {
    event_type: "tool_called",
    timestamp: 1700000002,
    payload: {
      tool: "search_code",
      target: "duplicates_shrunk",
      arguments: { query: "duplicates_shrunk", path: "src/agent_ai/core/orchestrator.py" },
    },
  },
  {
    event_type: "observation_received",
    timestamp: 1700000003,
    payload: {
      tool: "search_code",
      success: true,
      content: {
        query: "duplicates_shrunk",
        path: "src/agent_ai/core/orchestrator.py",
        count: 2,
        matches: [{ file: "src/agent_ai/core/orchestrator.py", line: 4405 }, { file: "src/agent_ai/core/orchestrator.py", line: 4409 }],
      },
    },
  },
];
const searchLines = formatActivityLines(searchEvents);
assert.ok(
  searchLines.some((l) => l.includes('Searching "duplicates_shrunk" di src/agent_ai/core/orchestrator.py')),
  `baris tool_called memuat query + path (got: ${searchLines[0]})`
);
assert.ok(
  searchLines.some((l) => l.includes('search_code → "duplicates_shrunk" → 2 matches')),
  `baris hasil memuat query + jumlah match (got: ${searchLines[1]})`
);
assert.ok(
  searchLines.some((l) => l.includes("src/agent_ai/core/orchestrator.py")),
  "path hasil search tetap ditampilkan"
);

// Query panjang dipotong rapi (ada elipsis, tidak melebihi batas + 2 kutip).
const longQuery = "a".repeat(SEARCH_QUERY_MAX_CHARS + 40);
const longLines = formatActivityLines([
  {
    event_type: "tool_called",
    timestamp: 1700000002,
    payload: { tool: "search_code", arguments: { query: longQuery, path: "big.py" } },
  },
]);
const quoted = longLines[0].slice(longLines[0].indexOf('"') + 1, longLines[0].lastIndexOf('"'));
assert.ok(quoted.length <= SEARCH_QUERY_MAX_CHARS, `query dipotong rapi (len=${quoted.length})`);
assert.ok(quoted.endsWith("…"), "query terpotong diberi elipsis");

// Hasil 0 match -> flag redup tersedia di UI (dim) + tetap teks polos di copy.
const zeroEvents = [
  {
    event_type: "observation_received",
    timestamp: 1700000004,
    payload: {
      tool: "search_code",
      success: true,
      content: { query: "tidak_ada_sama_sekali", path: "src/a.py", count: 0, matches: [] },
    },
  },
];
assert.ok(
  formatActivityLines(zeroEvents)[0].includes("0 matches"),
  "hasil 0 tetap ditampilkan sebagai 0 matches"
);
// UI: search 0 hasil dibuat redup (flag `dim` -> opacity pada baris).
assert.ok(src.includes("count === 0"), "unit search 0 hasil ditandai");
assert.ok(src.includes("{ dim: item.dim }"), "baris aktivitas memakai class dim");
assert.ok(/item\.dim \? \{ opacity:/.test(src), "baris redup dirender dengan opacity");

// ============================================================================
// 3. EDIT: +baris/-baris (bukan rentang 1-total)
// ============================================================================
const editEvents = [
  {
    event_type: "change_detected",
    timestamp: 1700000010,
    payload: { path: "src/agent_ai/tools/workspace.py", kind: "modified", additions: 99, deletions: 0 },
  },
  {
    event_type: "observation_received",
    timestamp: 1700000011,
    payload: {
      tool: "edit_file",
      success: true,
      content: {
        path: "src/agent_ai/tools/workspace.py",
        replaced: 1,
        edited: true,
        changed_start_line: 5,
        changed_end_line: 104,
        total_lines: 1270,
      },
    },
  },
];
const editLines = formatActivityLines(editEvents);
assert.ok(
  editLines.some((l) => l.includes("edit_file → src/agent_ai/tools/workspace.py · +99 -0")),
  `edit menampilkan +baris/-baris (got: ${editLines.join(" | ")})`
);
assert.ok(
  !editLines.join(" ").includes(":1-1270"),
  "edit TIDAK lagi menampilkan rentang utuh 1-1270 seolah mengedit seluruh file"
);

// Fence rentang: HANYA bila payload memang membawa start_line/end_line.
const editFence = formatActivityLines([
  {
    event_type: "change_detected",
    timestamp: 1700000012,
    payload: { path: "b.py", kind: "modified", additions: 3, deletions: 1 },
  },
  {
    event_type: "observation_received",
    timestamp: 1700000013,
    payload: {
      tool: "edit_file",
      success: true,
      content: { path: "b.py", start_line: 40, end_line: 90, total_lines: 500 },
    },
  },
]);
assert.ok(
  editFence.some((l) => l.includes("b.py:40-90") && l.includes("+3 -1")),
  `fence rentang ditampilkan bila diberikan (got: ${editFence.join(" | ")})`
);

// ============================================================================
// 4. UKURAN HASIL (~token) + ambang oranye
// ============================================================================
assert.equal(RESULT_SIZE_WARN_TOKENS, 10000, "ambang peringatan = 10K token");
// Estimator SAMA dengan token composition: max(1, len//4) + len(name)//4 + 4.
assert.equal(estimateResultTokens("read_file", "a".repeat(40)), 10 + 2 + 4);
assert.equal(estimateResultTokens("x", ""), 1 + 0 + 4);
assert.equal(formatResultSize(6000), "~6K token");
assert.equal(formatResultSize(500), "~500 token");
assert.equal(formatResultSize(0), "");

const sizeLine = formatActivityLines([
  readEvent({ path: "p.py", start_line: 880, end_line: 1360, total_lines: 2000 }),
])[0];
assert.ok(sizeLine.includes("p.py:880-1360"), "label rentang tetap ada di baris");
assert.ok(sizeLine.includes("token"), `ukuran hasil perkiraan token ditampilkan (got: ${sizeLine})`);

const bigContent = "b".repeat(4 * 20000);
assert.ok(
  estimateResultTokens("read_file", bigContent) > RESULT_SIZE_WARN_TOKENS,
  "hasil > 10K token terdeteksi (dipakai untuk warna oranye)"
);
assert.ok(
  estimateResultTokens("read_file", "c".repeat(40)) < RESULT_SIZE_WARN_TOKENS,
  "hasil kecil tidak kena peringatan"
);

// UI: class oranye dipakai saat melewati ambang.
assert.ok(src.includes("sizeWarn"), "baris aktivitas membawa flag peringatan ukuran");
assert.ok(
  /act-size[\s\S]{0,160}fb923c/.test(src),
  "warna oranye (#fb923c, tabel ACTIVITY_VISUALS.repeated) dipakai saat hasil besar"
);

// ============================================================================
// 5. RINGKASAN HASIL TEST
// ============================================================================
assert.deepEqual(
  extractTestSummary({ stdout: "collected 54 items\n............\n54 passed in 3.21s", exit_code: 0 }),
  { text: "54 passed", failed: 0 },
  "pytest lulus diringkas menjadi '54 passed'"
);
const failedSummary = extractTestSummary({
  stdout: "FAILED tests/test_a.py::test_x\n2 failed, 10 passed in 1.2s",
  exit_code: 1,
});
assert.equal(failedSummary.text, "2 failed, 10 passed", "kegagalan diringkas");
assert.equal(failedSummary.failed, 2, "jumlah kegagalan dipakai untuk warna merah");

// Pola tidak ditemukan -> null (pemanggil tetap memakai exit code).
assert.equal(extractTestSummary({ stdout: "hello world", exit_code: 0 }), null);
assert.equal(extractTestSummary({ stdout: "", stderr: "", exit_code: 0 }), null);
assert.equal(extractTestSummary("bukan objek"), null);

// Di baris aktivitas: ringkasan test menggantikan exit code bila ada.
const testLine = formatActivityLines([
  {
    event_type: "observation_received",
    timestamp: 1700000020,
    payload: { tool: "run_command", success: true, content: { command: "pytest", stdout: "54 passed in 2s", exit_code: 0 } },
  },
])[0];
assert.ok(testLine.includes("54 passed"), `baris menampilkan ringkasan test (got: ${testLine})`);
assert.ok(!testLine.includes("exit 0"), "exit code digantikan ringkasan test bila polanya ada");

// Tanpa pola test -> exit code seperti sekarang (tidak ada regresi).
const plainLine = formatActivityLines([
  {
    event_type: "observation_received",
    timestamp: 1700000021,
    payload: { tool: "run_command", success: true, content: { command: "echo hi", stdout: "hi", exit_code: 0 } },
  },
])[0];
assert.ok(plainLine.includes("exit 0"), `exit code dipertahankan bila bukan hasil test (got: ${plainLine})`);

// UI: warna merah untuk kegagalan test.
assert.ok(src.includes("testFailed"), "baris aktivitas membawa flag kegagalan test");
assert.ok(/act-tests[\s\S]{0,200}ff7b72/.test(src), "kegagalan test diwarnai merah (#ff7b72)");

// ============================================================================
// 6. Semua ikut ter-copy (teks polos, tanpa kode warna)
// ============================================================================
const fullCopy = buildAgentActivityCopy({
  events: [...searchEvents, ...editEvents, ...zeroEvents, ...manyRanges.map((e, i) => ({ ...e, timestamp: 1700000100 + i }))],
  meta: { taskId: "all" },
});
for (const frag of ['"duplicates_shrunk"', "+99 -0", "[READ SUMMARY]", "[REPEATED ACTIVITY]"]) {
  assert.ok(fullCopy.includes(frag), `copy memuat ${frag}`);
}
assert.ok(fullCopy.includes("dibaca 15×"), "ringkasan bacaan ikut ter-copy");
assert.ok(!/#[0-9a-f]{6}/i.test(fullCopy), "copy tetap teks polos (tanpa kode warna)");

console.log(
  "[OK] activityReadSummary: READ SUMMARY (urut total baris, maks 5, outline bukan baris isi), query search, +baris/-baris edit, ukuran ~token + ambang 10K, ringkasan test."
);
