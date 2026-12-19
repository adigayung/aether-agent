// Regression test (Node built-in `assert`, tanpa framework) untuk:
//   1. Header task TIDAK lagi menggandakan Round: hanya "LLM Rounds" yang tersisa
//      (tidak ada baris "Round:" kedua di [AGENT] copy).
//   2. Hitungan FAKTA aktivitas (countActivityKinds / roundsSinceLastEdit /
//      roundsSinceEditLevel / lastActivityLabel) dihitung dari event activity
//      yang SUDAH ADA di frontend, memakai warna+ikon ACTIVITY_VISUALS.
//
// Jalankan: node web/frontend/src/activityStats.test.mjs

import assert from "node:assert/strict";
import {
  ACTIVITY_COUNT_KINDS,
  ACTIVITY_VISUALS,
  ACTIVITY_KIND_VERB,
  activityVisual,
  countActivityKinds,
  roundsSinceLastEdit,
  roundsSinceEditLevel,
  lastActivityLabel,
  buildAgentActivityCopy,
} from "./activityCopy.js";

const ev = (type, payload) => ({ event_type: type, timestamp: 1700000000, payload });

// --- 1. Header copy: tidak ada duplikat Round --------------------------------
const meta = {
  taskId: "t1",
  status: "running",
  provider: "openrouter",
  model: "m",
  execution: "Queue",
  duration: "00:00:10",
  llmRounds: 33,
  toolCalls: 5,
};
const header = buildAgentActivityCopy({ events: [], meta }).split("[ACTIVITY]")[0];
assert.ok(header.includes("LLM Rounds: 33"), "LLM Rounds tetap ada");
assert.ok(!/^Round:/m.test(header), "baris \"Round:\" duplikat sudah dihapus");
assert.equal((header.match(/33/g) || []).length, 1, "angka round hanya muncul sekali");
assert.ok(header.includes("Provider: openrouter"));
assert.ok(header.includes("Model: m"));
assert.ok(header.includes("Execution: Queue"));
assert.ok(header.includes("Duration: 00:00:10"));

// --- 2. Hitungan per jenis aktivitas ----------------------------------------
const events = [
  ev("provider_request", { provider: "p", model: "m" }),
  ev("tool_called", { tool: "read_file", target: "a.py" }),
  ev("observation_received", { tool: "read_file", content: { path: "a.py", total_lines: 3 } }),
  ev("tool_called", { tool: "read_file", target: "b.py" }),
  ev("tool_called", { tool: "search_code", target: "needle" }),
  ev("tool_called", { tool: "edit_file", target: "a.py" }),
  ev("provider_request", { provider: "p", model: "m" }),
  ev("provider_request", { provider: "p", model: "m" }),
  ev("tool_called", { tool: "run_command", target: "npm test" }),
];

const counts = countActivityKinds(events);
assert.deepEqual(counts, { read: 2, search: 1, edit: 1, command: 1 });

// safety: nilai aneh tidak melempar error
assert.deepEqual(countActivityKinds(undefined), { read: 0, search: 0, edit: 0, command: 0 });
assert.deepEqual(countActivityKinds([null, {}, ev("tool_called", {})]), {
  read: 0,
  search: 0,
  edit: 0,
  command: 0,
});

// label + warna/ikon untuk tiap jenis diambil dari SATU tabel ACTIVITY_VISUALS
assert.deepEqual(
  ACTIVITY_COUNT_KINDS.map((k) => k.label),
  ["Baca", "Search", "Edit", "Run"]
);
for (const { kind } of ACTIVITY_COUNT_KINDS) {
  const visual = activityVisual(kind);
  assert.equal(visual.color, ACTIVITY_VISUALS[kind].color);
  assert.equal(visual.icon, ACTIVITY_VISUALS[kind].icon);
  assert.ok(ACTIVITY_KIND_VERB[kind], `verb untuk jenis "${kind}" ada`);
}

// --- 3. Round sejak edit terakhir -------------------------------------------
assert.equal(roundsSinceLastEdit(events), 2, "2 provider_request setelah edit terakhir");
assert.equal(roundsSinceLastEdit([ev("tool_called", { tool: "read_file" })]), null, "belum ada edit");
assert.equal(roundsSinceLastEdit([]), null);
assert.equal(
  roundsSinceLastEdit([
    ev("tool_called", { tool: "edit_file" }),
    ev("provider_request", {}),
    ev("tool_called", { tool: "edit_file" }),
  ]),
  0,
  "edit terakhir adalah event terakhir -> 0 round"
);

// ambang warna: oranye > 10, merah > 20
assert.equal(roundsSinceEditLevel(null), "none");
assert.equal(roundsSinceEditLevel(10), "ok");
assert.equal(roundsSinceEditLevel(11), "warn");
assert.equal(roundsSinceEditLevel(20), "warn");
assert.equal(roundsSinceEditLevel(21), "high");

// --- 4. Aktivitas terakhir --------------------------------------------------
assert.equal(lastActivityLabel(events), "Running command");
assert.equal(
  lastActivityLabel([ev("tool_called", { tool: "edit_file", target: "a.py" })]),
  "Editing files"
);
assert.equal(lastActivityLabel([ev("agent_commentary", { text: "thinking" })]), "Reasoning");
assert.equal(lastActivityLabel([ev("agent_commentary", { text: "   " })]), "");
assert.equal(lastActivityLabel([]), "");

console.log("activityStats.test.mjs: OK");
