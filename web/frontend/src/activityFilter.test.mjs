// Regression test (Node built-in `assert`, tanpa framework) untuk TAB FILTER
// panel Agent Activity (web/frontend/src/activityFilter.js).
//
// Mengunci kontrak permintaan:
//   1. Tab yang ada: All, LLM, Read, Search, Edit, Execute, Error.
//   2. All menampilkan semua baris (tampilan lama).
//   3. LLM hanya reasoning/komentar/laporan model; Read hanya read_file;
//      Search hanya search_code; Edit = write/edit/create/delete file;
//      Execute = run_command + tool yang menjalankan proses.
//   4. Error hanya aktivitas yang GAGAL (apa pun jenisnya).
//   5. Filter hanya MENYEMBUNYIKAN baris (list input tidak termutasi, panjang
//      `all` tetap = total baris).
//   6. Baris dengan jenis tidak dikenal tetap tampil di All (dan tidak
//      diklaim tab lain).
//   7. Hitungan per tab dihitung dari data yang SUDAH ADA (nama tool/kind
//      timeline) — tanpa field backend baru.
//   8. normalizeActivityFilter: nilai tak dikenal jatuh ke "all" (aman).
//
// Jalankan: node web/frontend/src/activityFilter.test.mjs

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import {
  ACTIVITY_FILTER_TABS,
  ACTIVITY_FILTER_DEFAULT,
  activityFilterOf,
  filterForTool,
  isErrorActivity,
  matchesActivityFilter,
  filterActivityItems,
  countActivityFilters,
  normalizeActivityFilter,
} from "./activityFilter.js";

// Fixture item timeline — bentuk yang DIPAKAI AgentActivity.vue
// (describeTool/describeEvent) tanpa perlu merender komponen.
const tool = (name, extra = {}) => ({
  key: `t-${name}-${Math.random()}`,
  kind: "tool",
  tool: name,
  title: name,
  state: "ok",
  ...extra,
});
const event = (kind, extra = {}) => ({
  key: `e-${kind}-${Math.random()}`,
  kind,
  title: kind,
  ...extra,
});

const here = dirname(fileURLToPath(import.meta.url));

const ITEMS = [
  event("reasoning", { title: "Reasoning" }), // agent_commentary (komentar model)
  tool("read_file", { title: "Reading source" }),
  tool("search_code", { title: "Searching code" }),
  tool("write_file", { title: "Editing files" }),
  tool("edit_file", { title: "Editing files" }),
  tool("delete_file", { title: "Deleting File" }),
  tool("run_command", { title: "Running command" }),
  tool("read_file", { state: "err", error: "not found" }), // read GAGAL
  event("status", { title: "Task started" }),
  event("status", { title: "Task completed", reportText: "Laporan akhir" }),
  event("status", { title: "Task failed", state: "err" }),
  event("notice", { title: "Validating" }),
  tool("view_image", { title: "view_image" }), // jenis dikenal tapi tidak diklaim tab
  tool("git_diff", { title: "git_diff" }), // jenis dikenal tapi tidak diklaim tab
  tool("spawn_server", { title: "spawn_server" }), // tool proses lain -> execute
  tool("tool_aneh_sekali", { title: "tool_aneh_sekali" }), // tidak dikenal
  event("notice", { title: "Validation failed", state: "err" }),
];

// --- 1. Daftar tab persis seperti diminta -------------------------------
assert.deepEqual(
  ACTIVITY_FILTER_TABS.map((t) => t.key),
  ["all", "llm", "read", "search", "edit", "execute", "error"]
);
assert.deepEqual(
  ACTIVITY_FILTER_TABS.map((t) => t.label),
  ["All", "LLM", "Read", "Search", "Edit", "Execute", "Error"]
);
assert.equal(ACTIVITY_FILTER_DEFAULT, "all");
console.log("[1] daftar tab All/LLM/Read/Search/Edit/Execute/Error OK");

// --- 2. All = semua baris (tampilan lama) -------------------------------
assert.equal(filterActivityItems(ITEMS, "all").length, ITEMS.length);
assert.equal(filterActivityItems(ITEMS, null).length, ITEMS.length);
assert.equal(filterActivityItems(ITEMS, "tab-tidak-ada").length, ITEMS.length);
assert.equal(filterActivityItems(ITEMS, undefined).length, ITEMS.length);
console.log("[2] All (default) menampilkan semua baris OK");

// --- 3. Pemetaan jenis aktivitas per tab --------------------------------
assert.equal(activityFilterOf(tool("read_file")), "read");
assert.equal(activityFilterOf(tool("search_code")), "search");
assert.equal(activityFilterOf(tool("write_file")), "edit");
assert.equal(activityFilterOf(tool("edit_file")), "edit");
assert.equal(activityFilterOf(tool("delete_file")), "edit");
assert.equal(activityFilterOf(tool("move_file")), "edit"); // rename/move file
assert.equal(activityFilterOf(tool("create_file")), "edit"); // create file
assert.equal(activityFilterOf(tool("run_command")), "execute");
// Tool "menjalankan proses" lain (jenis tak dikenal + pola proses) -> Execute.
assert.equal(activityFilterOf(tool("execute_script")), "execute");
assert.equal(activityFilterOf(tool("spawn_server")), "execute");
// Jenis yang SUDAH dikenal tidak diambil alih tab lain:
assert.equal(filterForTool("run_tests"), "execute"); // menjalankan proses: Execute
assert.equal(filterForTool("git_commit"), ""); // jenis "git" -> hanya All
assert.equal(filterForTool("view_image"), ""); // jenis "read" TAPI bukan read_file
assert.equal(filterForTool("diff_file"), ""); // jenis "read" TAPI bukan read_file
assert.equal(filterForTool("load_skill"), ""); // jenis "read" TAPI bukan read_file
assert.equal(filterForTool("list_files"), ""); // jenis "explore" -> hanya All
assert.equal(filterForTool("atlas_query"), ""); // jenis "explore" -> hanya All
assert.equal(filterForTool("run_command"), "execute");
assert.equal(activityFilterOf(event("reasoning")), "llm");
assert.equal(activityFilterOf(event("status")), "llm");
assert.equal(activityFilterOf(event("notice")), ""); // tidak diklaim tab mana pun
console.log("[3] pemetaan tool/event -> tab OK (read/search/edit/execute/llm)");

// --- 4. Error = aktivitas yang gagal, apa pun jenisnya -------------------
assert.ok(isErrorActivity(tool("read_file", { state: "err" })));
assert.ok(isErrorActivity(tool("run_command", { state: "err" })));
assert.ok(isErrorActivity(event("status", { state: "err" })));
assert.ok(isErrorActivity(event("notice", { state: "err" })));
assert.ok(!isErrorActivity(tool("read_file")));
assert.ok(!isErrorActivity(tool("run_command", { state: "run" })));
assert.ok(!isErrorActivity(event("reasoning")));
assert.ok(!isErrorActivity(event("status")));
// error menang atas jenis: baris gagal tetap masuk hitungan Error
assert.equal(activityFilterOf(tool("read_file", { state: "err" })), "error");
assert.equal(activityFilterOf(tool("run_command", { state: "err" })), "error");
console.log("[4] Error mengklaim aktivitas gagal (semua jenis) OK");

// --- 5. Filter menyembunyikan, tidak menghapus ---------------------------
const before = ITEMS.length;
for (const tab of ["llm", "read", "search", "edit", "execute", "error"]) {
  const shown = filterActivityItems(ITEMS, tab);
  assert.ok(shown.length <= before, `tab ${tab} tidak boleh melebihi total`);
  assert.ok(shown.length > 0, `tab ${tab} harus menampilkan sesuatu`);
  // baris yang tidak cocok tidak ikut daftar tampilan
  shown.forEach((item) => assert.ok(matchesActivityFilter(item, tab)));
}
assert.equal(ITEMS.length, before, "list input TIDAK termutasi (log aman)");
assert.deepEqual(filterActivityItems(undefined, "read"), []);
assert.deepEqual(filterActivityItems(null, "read"), []);
console.log("[5] filter menyembunyikan baris tanpa menghapus log OK");

// --- 6. Isi tiap tab sesuai permintaan ----------------------------------
const byKey = (items) => items.map((i) => i.tool || i.kind);
assert.deepEqual(byKey(filterActivityItems(ITEMS, "read")), ["read_file"]);
assert.deepEqual(byKey(filterActivityItems(ITEMS, "search")), ["search_code"]);
assert.deepEqual(byKey(filterActivityItems(ITEMS, "edit")), [
  "write_file",
  "edit_file",
  "delete_file",
]);
assert.deepEqual(byKey(filterActivityItems(ITEMS, "execute")), [
  "run_command",
  "spawn_server",
]);
assert.deepEqual(byKey(filterActivityItems(ITEMS, "llm")), [
  "reasoning",
  "status",
  "status",
]);
// Error: baris read gagal + task failed + validation failed
assert.equal(filterActivityItems(ITEMS, "error").length, 3);
console.log("[6] isi tiap tab sesuai permintaan OK");

// --- 7. Jenis tidak dikenal tetap di All --------------------------------
for (const name of ["tool_aneh_sekali", "view_image", "git_diff"]) {
  const item = tool(name);
  assert.equal(activityFilterOf(item), "");
  assert.ok(!matchesActivityFilter(item, "llm"));
  assert.ok(!matchesActivityFilter(item, "read"));
  assert.ok(!matchesActivityFilter(item, "search"));
  assert.ok(!matchesActivityFilter(item, "edit"));
  assert.ok(!matchesActivityFilter(item, "execute"));
  assert.ok(!matchesActivityFilter(item, "error"));
  assert.ok(matchesActivityFilter(item, "all"));
}
console.log("[7] aktivitas jenis tidak dikenal tetap tampil di All OK");

// --- 8. Hitungan per tab (real-time dari data yang sudah ada) ------------
const counts = countActivityFilters(ITEMS);
assert.equal(counts.all, ITEMS.length);
assert.equal(counts.llm, 3); // reasoning + Task started + Task completed
assert.equal(counts.read, 1); // read_file sukses (read_file gagal masuk Error)
assert.equal(counts.search, 1);
assert.equal(counts.edit, 3);
assert.equal(counts.execute, 2); // run_command + spawn_server
assert.equal(counts.error, 3); // read_file gagal + Task failed + Validation failed
// tab LLM juga menghitung read yang gagal? TIDAK — llm hanya reasoning/status.
const safe = countActivityFilters([null, {}, tool("read_file")]);
assert.equal(safe.all, 3);
assert.equal(safe.read, 1);
assert.equal(safe.llm, 0);
assert.equal(safe.error, 0);
assert.deepEqual(Object.keys(counts).sort(), ACTIVITY_FILTER_TABS.map((t) => t.key).sort());
console.log("[8] hitungan per tab dari data yang sudah ada OK");

// --- 9. normalizeActivityFilter aman ------------------------------------
assert.equal(normalizeActivityFilter("all"), "all");
assert.equal(normalizeActivityFilter("LLM"), "llm");
assert.equal(normalizeActivityFilter("  Read "), "read");
assert.equal(normalizeActivityFilter("bogus"), "all");
assert.equal(normalizeActivityFilter(null), "all");
assert.equal(normalizeActivityFilter(undefined), "all");
console.log("[9] normalize tab tak dikenal -> all OK");

// --- 10. Komponen AgentActivity memakai modul ini dengan benar -------------
// (verifikasi statis — pelengkap: modul di atas sudah diuji perilakunya).
const src = readFileSync(join(here, "components", "AgentActivity.vue"), "utf8");
const css = readFileSync(join(here, "styles.css"), "utf8");

// Tab bar dirender dari ACTIVITY_FILTER_TABS, tiap tab membawa angka.
assert.ok(/import\s*\{\s*[\s\S]*ACTIVITY_FILTER_TABS[\s\S]*\}\s*from\s*"\.\.\/activityFilter\.js"/.test(src),
  "komponen mengimpor ACTIVITY_FILTER_TABS dari activityFilter.js");
assert.ok(src.includes('role="tablist"'), "template merender tablist");
assert.ok(src.includes('role="tab"'), "tiap tombol tab punya role=tab");
assert.ok(src.includes("{{ tab.label }}"), "label tab dirender");
assert.ok(src.includes("{{ tab.count }}"), "angka jumlah per tab dirender");
assert.ok(src.includes('@click="setFilter(tab.key)"'), "klik tab memanggil setFilter");
assert.ok(src.includes("filterCounts = computed(() => countActivityFilters(timeline.value))"),
  "angka tab dihitung dari timeline yang SUDAH ADA (real-time)");

// Klik tab = state lokal; TIDAK pernah di-reset oleh event baru (tidak ada
// watcher/cleanup yang menulis activeFilter.value selain setFilter).
assert.ok(/const activeFilter = ref\(ACTIVITY_FILTER_DEFAULT\)/.test(src),
  "activeFilter state lokal dengan default All");
const activeWrites = (src.match(/activeFilter\.value\s*=/g) || []).length;
assert.equal(activeWrites, 1, "activeFilter hanya ditulis di setFilter (tidak ada reset otomatis)");
assert.ok(/function setFilter\(key\) \{\s*activeFilter\.value = normalizeActivityFilter\(key\);/.test(src),
  "setFilter = SATU-SATUNYA penulis activeFilter");

// Log tidak dihapus: template tetap iterasi `timeline` penuh; baris yang tidak
// cocok hanya diberi class .act-hidden (display:none), bukan dibuang.
assert.ok(src.includes('v-for="item in timeline"'), "template tetap iterasi seluruh timeline");
assert.ok(!src.includes('v-for="item in visibleTimeline"'), "timeline tidak diganti hasil filter");
assert.ok(src.includes("act-hidden"), "class .act-hidden dipakai untuk menyembunyikan");
assert.ok(/\.act-row\.act-hidden\s*\{[^}]*display:\s*none/.test(css),
  "CSS .act-hidden = display:none (disembunyikan, bukan dihapus)");

// READ SUMMARY di luar area filter (tidak memakai visibleKeys/activeFilter).
const readSumIdx = src.indexOf("act-readsum");
assert.ok(readSumIdx !== -1, "[READ SUMMARY] tetap ada di template");
const readSumBlock = src.slice(readSumIdx, readSumIdx + 900);
assert.ok(!readSumBlock.includes("visibleKeys") && !readSumBlock.includes("activeFilter"),
  "[READ SUMMARY] tidak ikut terfilter");

console.log("[10] komponen AgentActivity: tab bar, angka real-time, hide-not-delete, tab tidak reset, READ SUMMARY utuh OK");

console.log("activityFilter.test.mjs: OK");
