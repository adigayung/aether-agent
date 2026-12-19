// Regression test (Node built-in `assert`, TANPA framework/dependency baru)
// untuk TABEL TUNGGAL warna + ikon aktivitas Agent Activity
// (ACTIVITY_VISUALS / activityKindForTool / activityVisual / visualForTool di
//  web/frontend/src/activityCopy.js).
//
// Mengunci perilaku:
//   - Tiap jenis aktivitas punya warna + ikon sendiri (bukan default semua).
//   - Edit hijau, delete merah, command cyan, read ungu muda, search amber,
//     explore teal, reasoning abu-abu, repeated oranye, failed merah.
//   - Jenis tak dikenal & tool tak dikenal -> default (tidak error/undefined).
//   - Warna tetap terbaca di tema gelap (luminance wajar, tidak neon/pudar).
//   - Pemetaan ada di SATU tabel; nama tool -> jenis lewat tabel kedua.
//   - Copy activity TIDAK ikut berubah: tetap teks polos tanpa warna/ikon tabel
//     (formatActivityLines tidak pernah memuat heksadesimal warna).
//
// Jalankan: node web/frontend/src/activityCopy.test.mjs
//           node web/frontend/src/activityVisual.test.mjs

import assert from "node:assert/strict";
import {
  ACTIVITY_VISUALS,
  TOOL_VISUAL_KIND,
  activityKindForTool,
  activityVisual,
  visualForTool,
  formatActivityLines,
  buildAgentActivityCopy,
} from "./activityCopy.js";

// --- 1. Semua jenis yang diminta terdaftar & punya warna + ikon ---------------
const REQUIRED = [
  "edit",
  "delete",
  "command",
  "read",
  "search",
  "explore",
  "reasoning",
  "repeated",
  "failed",
  "default",
];
for (const kind of REQUIRED) {
  const v = ACTIVITY_VISUALS[kind];
  assert.ok(v, `jenis "${kind}" ada di tabel ACTIVITY_VISUALS`);
  assert.ok(typeof v.color === "string" && v.color.length, `"${kind}" punya warna`);
  assert.ok(typeof v.icon === "string" && v.icon.length, `"${kind}" punya ikon`);
}

// --- 2. Jenis yang diminta tidak bertabrakan warnanya ------------------------
const DISTINCT = ["edit", "delete", "command", "read", "search", "explore", "reasoning", "repeated"];
for (const kind of DISTINCT) {
  const color = ACTIVITY_VISUALS[kind].color;
  assert.match(color, /^#[0-9a-fA-F]{6}$/, `warna "${kind}" berupa hex 6 digit (got: ${color})`);
}
const uniq = new Set(DISTINCT.map((k) => ACTIVITY_VISUALS[k].color.toLowerCase()));
assert.equal(uniq.size, DISTINCT.length, "warna tiap jenis aktivitas unik (tidak tabrakan)");

// Jenis tambahan (git/test/download/upload/web) juga unik terhadap yang lain.
const EXTRA = ["git", "test", "download", "upload", "web"];
for (const kind of EXTRA) {
  const v = ACTIVITY_VISUALS[kind];
  assert.ok(v, `jenis tambahan "${kind}" terdaftar`);
  assert.match(v.color, /^#[0-9a-fA-F]{6}$/, `warna "${kind}" hex`);
  assert.ok(!uniq.has(v.color.toLowerCase()), `warna "${kind}" tidak tabrakan dengan jenis inti`);
  uniq.add(v.color.toLowerCase());
}

// Ikon juga khas per jenis inti (bukan satu ikon sama untuk semua).
const icons = new Set(DISTINCT.map((k) => ACTIVITY_VISUALS[k].icon));
assert.equal(icons.size, DISTINCT.length, "ikon tiap jenis aktivitas berbeda");

// --- 3. Ikon sesuai permintaan (pensil/delete/terminal/buku/loupe/folder) ----
assert.equal(ACTIVITY_VISUALS.edit.icon, "✏");
assert.equal(ACTIVITY_VISUALS.delete.icon, "🗑");
assert.equal(ACTIVITY_VISUALS.repeated.icon, "⚠");
assert.equal(ACTIVITY_VISUALS.failed.icon, "✕");

// --- 4. Kontras: terbaca di tema gelap ---------------------------------------
// Luminance relatif (0..1). Terlalu terang (>0.92) menyilaukan, terlalu gelap
// (<0.18) tenggelam di background gelap.
function luminance(hex) {
  const h = hex.replace("#", "");
  const rgb = [0, 2, 4].map((i) => {
    const c = parseInt(h.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
  });
  return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
}
for (const kind of [...DISTINCT, ...EXTRA]) {
  const lum = luminance(ACTIVITY_VISUALS[kind].color);
  assert.ok(
    lum >= 0.18 && lum <= 0.92,
    `luminance "${kind}" (${ACTIVITY_VISUALS[kind].color}) = ${lum.toFixed(3)} di rentang terbaca tema gelap`
  );
}

// --- 5. Tool -> jenis lewat tabel (bukan if-else di komponen) ----------------
assert.equal(TOOL_VISUAL_KIND.write_file, "edit");
assert.equal(TOOL_VISUAL_KIND.edit_file, "edit");
assert.equal(TOOL_VISUAL_KIND.delete_file, "delete");
assert.equal(TOOL_VISUAL_KIND.run_command, "command");
assert.equal(TOOL_VISUAL_KIND.read_file, "read");
assert.equal(TOOL_VISUAL_KIND.search_code, "search");
assert.equal(TOOL_VISUAL_KIND.list_files, "explore");

assert.equal(activityKindForTool("write_file"), "edit");
assert.equal(activityKindForTool("edit_file"), "edit");
assert.equal(activityKindForTool("delete_file"), "delete");
assert.equal(activityKindForTool("run_command"), "command");
assert.equal(activityKindForTool("read_file"), "read");
assert.equal(activityKindForTool("search_code"), "search");
assert.equal(activityKindForTool("list_files"), "explore");

// Tool yang belum disebut jatuh ke jenis yang cocok lewat kata kunci.
assert.equal(activityKindForTool("git_diff"), "git");
assert.equal(activityKindForTool("run_tests"), "test");
assert.equal(activityKindForTool("download_file"), "download");
assert.equal(activityKindForTool("upload_file"), "upload");
assert.equal(activityKindForTool("web_fetch_browser"), "web");

// --- 6. Jenis / tool tak dikenal -> default, tidak error ---------------------
assert.deepEqual(activityVisual("tidak-dikenal"), ACTIVITY_VISUALS.default);
assert.deepEqual(activityVisual(undefined), ACTIVITY_VISUALS.default);
assert.deepEqual(activityVisual(null), ACTIVITY_VISUALS.default);
assert.deepEqual(visualForTool("tool_aneh_sekali"), ACTIVITY_VISUALS.default);
assert.deepEqual(visualForTool(""), ACTIVITY_VISUALS.default);
assert.deepEqual(visualForTool(undefined), ACTIVITY_VISUALS.default);
assert.equal(activityVisual("tidak-dikenal").icon, "🔧");

// --- 7. visualForTool mengembalikan warna + ikon yang sama dengan tabel ------
assert.deepEqual(visualForTool("edit_file"), ACTIVITY_VISUALS.edit);
assert.deepEqual(visualForTool("delete_file"), ACTIVITY_VISUALS.delete);
assert.deepEqual(visualForTool("run_command"), ACTIVITY_VISUALS.command);
assert.deepEqual(visualForTool("read_file"), ACTIVITY_VISUALS.read);
assert.deepEqual(visualForTool("search_code"), ACTIVITY_VISUALS.search);
assert.deepEqual(visualForTool("list_files"), ACTIVITY_VISUALS.explore);

// --- 8. Copy activity ke chat TIDAK berubah (tetap teks polos) --------------
const events = [
  { event_type: "task_started", timestamp: 1700000001, payload: {} },
  {
    event_type: "tool_called",
    timestamp: 1700000002,
    payload: { tool: "write_file", target: "src/a.js" },
  },
  {
    event_type: "tool_called",
    timestamp: 1700000003,
    payload: { tool: "delete_file", target: "src/b.js" },
  },
  {
    event_type: "observation_received",
    timestamp: 1700000004,
    payload: { tool: "observation_tool", success: false, content: { path: "src/c.js" } },
  },
  { event_type: "agent_commentary", timestamp: 1700000005, payload: { text: "thinking" } },
];
const lines = formatActivityLines(events);
assert.ok(lines.length > 0, "activity copy tetap menghasilkan baris");
const joined = lines.join("\n");
for (const kind of Object.keys(ACTIVITY_VISUALS)) {
  const c = ACTIVITY_VISUALS[kind].color;
  if (c.startsWith("#")) {
    assert.ok(!joined.includes(c), `copy activity tidak memuat kode warna "${c}"`);
  }
}
// Label kata kerja lama tetap apa adanya (teks biasa).
assert.ok(joined.includes("Editing src/a.js"), `copy activity tetap "Editing <target>" (got: ${joined})`);
assert.ok(!joined.includes("✏"), "copy activity tidak menyisipkan ikon tabel");
assert.ok(!joined.includes("🗑"), "copy activity tidak menyisipkan ikon tabel");

const copy = buildAgentActivityCopy({ events, meta: { taskId: "t1" } });
assert.ok(copy.includes("[ACTIVITY]"), "snapshot copy tetap punya blok [ACTIVITY]");
assert.ok(!copy.includes("#7ee787") && !copy.includes("#ff7b72"), "snapshot copy bebas kode warna");

console.log("activityVisual.test.mjs: semua assertion lulus");
