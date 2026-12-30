// Agent Activity → clipboard (frontend-only formatter).
//
// Membangun snapshot teks dari data activity yang SUDAH ADA di UI (props
// `events` = live SSE atau persistent log via Activity API) + metadata Agent
// Card yang sudah dihitung App.vue. TIDAK ada sumber data baru, TIDAK ada
// panggilan backend, TIDAK mengubah cara activity dikumpulkan/dikirim.
//
// Struktur: [AGENT] -> [ACTIVITY] -> [FINAL REPORT] -> [READ SUMMARY] ->
// [REPEATED ACTIVITY]. Semua bagian TAMPILAN SAJA (teks polos) dan dihitung
// dari data yang SUDAH ADA di payload event; tidak mengubah tool/dedup/backend.
//
// Batas panjang (AGENT_ACTIVITY_COPY_MAX_CHARS = 45.000 karakter) berlaku untuk
// bagian yang BOLEH dipangkas: baris ACTIVITY. Bila terlalu besar, baris PALING
// LAMA dibuang lebih dulu (daftar tersusun kronologis, termuda di akhir) dan
// diberi penanda "[... earlier activity truncated ...]" agar penerima tahu ada
// bagian yang tidak ikut dicopy.
//
// [FINAL REPORT] = laporan akhir Agent yang SAMA dengan yang dirender di box
// hasil user (dari event `task_completed.payload.result`) dan TIDAK PERNAH
// dipotong/diringkas; total output boleh melewati batas bila laporannya sendiri
// lebih panjang dari batas (lebih baik utuh daripada laporan terpotong diam-diam).

import { formatTokens } from "./tokenFormat.js";

export const AGENT_ACTIVITY_COPY_MAX_CHARS = 45000;

const LINE_MAX = 400;

// ---------------------------------------------------------------------------
// Konstanta ringkasan hasil (TAMPILAN SAJA).
//   READ_SUMMARY_MAX_FILES   : jumlah file paling banyak dibaca yang ditampilkan.
//   RESULT_SIZE_WARN_TOKENS  : ambang token hasil tool yang diwarnai oranye.
//   SEARCH_QUERY_MAX_CHARS   : panjang query search yang ditampilkan (dipotong
//                              rapi dengan "…" bila lebih panjang).
// ---------------------------------------------------------------------------
export const READ_SUMMARY_MAX_FILES = 5;
export const RESULT_SIZE_WARN_TOKENS = 10000;
export const SEARCH_QUERY_MAX_CHARS = 60;

// Panjang maksimum TASK yang disalin pada baris "Task:" di header [AGENT].
// Task yang lebih panjang dipotong di batas ini + penanda "… [dipotong]".
export const TASK_COPY_MAX_CHARS = 1000;
export const TASK_COPY_TRUNCATION_SUFFIX = "… [dipotong]";

// ---------------------------------------------------------------------------
// TABEL TUNGGAL: jenis aktivitas -> warna label + ikon (TAMPILAN SAJA).
// Dipakai oleh AgentActivity.vue untuk mewarnai label + mengganti ikon baris
// aktivitas. TIDAK mengubah perilaku tool, event, maupun data activity, dan
// TIDAK memengaruhi teks yang dicopy ke clipboard (lihat describeLine di bawah
// yang tetap menghasilkan teks polos).
//
// Semua warna dipilih untuk tema gelap yang ada: cukup terang untuk terbaca,
// tidak neon/menyilaukan (lihat activityVisual.test.mjs untuk batas luminance).
// ---------------------------------------------------------------------------
export const ACTIVITY_VISUALS = {
  // Editing files / write file — hijau, pensil
  edit: { color: "#7ee787", icon: "✏" },
  // Delete file — merah, tempat sampah
  delete: { color: "#ff7b72", icon: "🗑" },
  // Running command — biru muda/cyan, play
  command: { color: "#5ed3e8", icon: "▶" },
  // Reading source / read file — ungu muda, buku
  read: { color: "#c3a6ff", icon: "📖" },
  // Searching code — kuning/amber, kaca pembesar
  search: { color: "#f0cd5e", icon: "🔎" },
  // Exploring / list files — teal, folder
  explore: { color: "#4ec9b0", icon: "📂" },
  // Agent reasoning / thinking — abu-abu, otak
  reasoning: { color: "#9aa4b2", icon: "🧠" },
  // Repeated activity — oranye, peringatan (sudah ada, dipertahankan)
  repeated: { color: "#fb923c", icon: "⚠" },
  // Aktivitas gagal/failed — merah, silang (mengalahkan warna jenisnya)
  failed: { color: "#ff7b72", icon: "✕" },
  // Jenis lain (warna netral tambahan, tidak bentrok dengan di atas)
  git: { color: "#f472b6", icon: "🔀" },
  test: { color: "#b6e36a", icon: "🧪" },
  download: { color: "#60a5fa", icon: "⬇" },
  upload: { color: "#a5b4fc", icon: "⬆" },
  web: { color: "#e879f9", icon: "🌐" },
  // Jenis tidak dikenal -> warna & ikon default yang sekarang
  default: { color: "var(--text)", icon: "🔧" },
};

// Nama tool -> jenis aktivitas (tabel, bukan if-else di komponen).
export const TOOL_VISUAL_KIND = {
  list_files: "explore",
  read_file: "read",
  search_code: "search",
  write_file: "edit",
  edit_file: "edit",
  delete_file: "delete",
  run_command: "command",
};

// Fallback untuk nama tool yang belum terdaftar di TOOL_VISUAL_KIND: cocokkan
// kata kunci nama tool ke jenis aktivitas (urutan = prioritas).
const KIND_KEYWORD_RULES = [
  ["delete", /(^|[_-])(delete|remove|rm|unlink|trash)([_-]|$)/i],
  ["edit", /(^|[_-])(write|edit|create|patch|append|replace|mkdir|save|move|rename)([_-]|$)/i],
  ["read", /(^|[_-])(read|open|view|cat|show|inspect)([_-]|$)/i],
  ["search", /(^|[_-])(search|find|grep|query|glob|locate)([_-]|$)/i],
  ["explore", /(^|[_-])(list|explore|ls|tree|dir|files)([_-]|$)/i],
  ["git", /(^|[_-])(git|commit|diff|branch|merge|checkout|stash)([_-]|$)/i],
  ["test", /(^|[_-])(test|tests|pytest|jest|vitest|lint)([_-]|$)/i],
  ["download", /(^|[_-])(download)([_-]|$)/i],
  ["upload", /(^|[_-])(upload)([_-]|$)/i],
  ["web", /(^|[_-])(web|http|url|browse|scrape|crawl|fetch)([_-]|$)/i],
  ["command", /(^|[_-])(run|exec|command|shell|bash|cmd|terminal)([_-]|$)/i],
];

// Resolusi jenis aktivitas dari nama tool (aman untuk nilai apa pun).
export function activityKindForTool(tool) {
  const name = String(tool == null ? "" : tool).trim();
  if (!name) return "default";
  if (TOOL_VISUAL_KIND[name]) return TOOL_VISUAL_KIND[name];
  for (const [kind, pattern] of KIND_KEYWORD_RULES) {
    if (pattern.test(name)) return kind;
  }
  return "default";
}

// Warna + ikon untuk satu jenis aktivitas; jenis tak dikenal -> default.
export function activityVisual(kind) {
  return ACTIVITY_VISUALS[kind] || ACTIVITY_VISUALS.default;
}

// Warna + ikon untuk satu nama tool.
export function visualForTool(tool) {
  return activityVisual(activityKindForTool(tool));
}

// Tool → kata kerja manusiawi (sama dengan label baris Agent Activity UI).
const TOOL_VERB = {
  list_files: "Exploring",
  read_file: "Reading",
  search_code: "Searching",
  write_file: "Editing",
  edit_file: "Editing",
  run_command: "Running command",
};

// Mode label untuk activity copy
const MODE_LABEL_COPY = {
  fast: "Fast",
  balanced: "Balanced",
  deep: "Deep",
};

// Waktu event -> HH:MM:SS (mendukung epoch detik/ms dan ISO string).
function formatTime(raw) {
  if (raw == null) return "";
  if (typeof raw === "number") {
    const d = new Date(raw < 1e12 ? raw * 1000 : raw);
    return Number.isNaN(d.getTime()) ? "" : d.toTimeString().slice(0, 8);
  }
  const d = new Date(raw);
  return Number.isNaN(d.getTime()) ? "" : d.toTimeString().slice(0, 8);
}

function normalizeEvent(e) {
  return {
    type: e.event_type || e.event || "",
    data: e.payload || e.data || {},
    ts: formatTime(e.timestamp),
  };
}

function asObject(content) {
  if (content && typeof content === "object") return content;
  if (typeof content === "string") {
    const text = content.trim();
    if (text.startsWith("{") || text.startsWith("[")) {
      try {
        const parsed = JSON.parse(text);
        if (parsed && typeof parsed === "object") return parsed;
      } catch (e) {
        return null;
      }
    }
  }
  return null;
}

// ---------------------------------------------------------------------------
// ESTIMASI UKURAN HASIL TOOL (TAMPILAN SAJA).
// Memakai PERKIRAAN YANG SAMA dengan token composition (`context_composition`
// di orchestrator): `ConversationHistory._estimate_tokens` =
// max(1, len(content)//4) + len(name)//4 + 4 per pesan tool
// (src/agent_ai/core/history.py:339; dipakai orchestrator.py:853). Angka ini
// perkiraan tampilan, bukan penagihan token.
// ---------------------------------------------------------------------------
export function estimateResultTokens(tool, content) {
  const text =
    typeof content === "string" ? content : safeJson(content == null ? "" : content);
  const name = String(tool == null ? "" : tool);
  return Math.max(1, Math.floor(text.length / 4)) + Math.floor(name.length / 4) + 4;
}

export function formatResultSize(tokens) {
  if (!Number.isFinite(tokens) || tokens <= 0) return "";
  return `~${formatTokens(tokens)} token`;
}

// ---------------------------------------------------------------------------
// RINGKASAN HASIL TEST dari output run_command (stdout/stderr sudah ada di
// payload observation — `src/agent_ai/tools/terminal.py:847-857`).
// Mengambil baris ringkasan TERAKHIR yang memuat "N passed/failed/…".
// Return null bila pola test tidak ditemukan -> pemanggil tetap memakai exit
// code seperti sebelumnya.
// ---------------------------------------------------------------------------
const TEST_COUNT_RE = /(\d+)\s+(passed|failed|skipped|errors?|warnings?|xfailed|xpassed|deselected)/gi;

export function extractTestSummary(content) {
  const chunks = [];
  if (typeof content === "string") chunks.push(content);
  const obj = asObject(content);
  if (obj) {
    if (typeof obj.stdout === "string") chunks.push(obj.stdout);
    if (typeof obj.stderr === "string") chunks.push(obj.stderr);
  }
  if (!chunks.length) return null;
  const lines = chunks.join("\n").split(/\r?\n/);
  for (let i = lines.length - 1; i >= 0; i--) {
    const line = lines[i];
    if (!/\b(passed|failed|errors?)\b/i.test(line)) continue;
    const counts = {};
    TEST_COUNT_RE.lastIndex = 0;
    let m;
    while ((m = TEST_COUNT_RE.exec(line)) !== null) {
      const n = Number(m[1]);
      const key = m[2].toLowerCase().replace(/s$/, "");
      if (Number.isFinite(n) && n > 0) counts[key] = (counts[key] || 0) + n;
    }
    const order = [
      "failed",
      "error",
      "passed",
      "skipped",
      "xfailed",
      "xpassed",
      "warning",
      "deselected",
    ];
    const label = (key, n) =>
      key === "error" || key === "warning" ? `${n} ${key}${n === 1 ? "" : "s"}` : `${n} ${key}`;
    const seq = order.filter((k) => counts[k]).map((k) => label(k, counts[k]));
    if (!seq.length) continue;
    return {
      text: seq.join(", "),
      failed: (counts.failed || 0) + (counts.error || 0),
    };
  }
  return null;
}

// ---------------------------------------------------------------------------
// RINGKASAN BACAAN (READ SUMMARY) — dihitung dari payload yang SUDAH ADA
// (`read_file` observation: `path`, `start_line`, `end_line`, `total_lines`,
// `outline`; lihat src/agent_ai/tools/filesystem.py:660-667, :702-708 dan
// structure_payload di src/agent_ai/tools/source_symbols.py:195-207).
//   - Baca outline (mode structure) TIDAK dihitung sebagai baris isi, tetapi
//     tetap dihitung sebagai satu pembacaan (`dibaca N×`).
//   - Baca per SYMBOL dihitung seperti baca rentang: baris symbol
//     (`symbol.start_line`..`symbol.end_line`) masuk total baris dibaca dan
//     tumpang tindih.
//   - Baca file utuh (tanpa start/end) dihitung 1..total_lines.
//   - Tumpang tindih = jumlah baris (distinct) yang dibaca lebih dari sekali.
// ---------------------------------------------------------------------------
function readRangesFor(obj, total) {
  if (!obj) return [];
  if (typeof obj.outline === "string") return []; // outline bukan baris isi
  const sym = obj.symbol && typeof obj.symbol === "object" ? obj.symbol : null;
  if (sym) {
    const s = Number(sym.start_line);
    const e2 = Number(sym.end_line);
    if (Number.isFinite(s) && Number.isFinite(e2) && s >= 1 && e2 >= s) {
      return [[s, e2]];
    }
  }
  const range = lineRange(obj);
  if (range) {
    const [start, end] = range.split("-").map(Number);
    return [[start, end]];
  }
  if (Number.isFinite(total) && total > 0) return [[1, total]];
  return [];
}

// Baris yang tertutup lebih dari sekali dari daftar rentang [start, end].
function overlapLines(ranges) {
  const marks = [];
  for (const [start, end] of ranges) {
    if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) continue;
    marks.push([start, 1]);
    marks.push([end + 1, -1]);
  }
  if (!marks.length) return 0;
  marks.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  let overlap = 0;
  let depth = 0;
  let prev = marks[0][0];
  for (const [pos, delta] of marks) {
    if (pos > prev && depth >= 2) overlap += pos - prev;
    depth += delta;
    prev = pos;
  }
  return overlap;
}

export function summarizeReadActivity(events) {
  const byPath = new Map();
  for (const raw of events || []) {
    const e = normalizeEvent(raw);
    if (e.type !== "observation_received") continue;
    const d = e.data || {};
    if (String(d.tool || "") !== "read_file") continue;
    const obj = asObject(d.content);
    const path = String((obj && obj.path) || d.target || "");
    if (!path) continue;
    const totalRaw = obj ? Number(obj.total_lines) : NaN;
    const total = Number.isFinite(totalRaw) && totalRaw > 0 ? totalRaw : 0;
    const entry =
      byPath.get(path) || { path, count: 0, ranges: [], fileLines: 0 };
    entry.count += 1;
    if (total > entry.fileLines) entry.fileLines = total;
    entry.ranges = entry.ranges.concat(readRangesFor(obj, total));
    byPath.set(path, entry);
  }
  const items = [];
  byPath.forEach((entry) => {
    const linesRead = entry.ranges.reduce((acc, [s, e2]) => acc + (e2 - s + 1), 0);
    items.push({
      path: entry.path,
      count: entry.count,
      linesRead,
      fileLines: entry.fileLines,
      overlapLines: overlapLines(entry.ranges),
    });
  });
  const reads = items.filter((item) => item.linesRead > 0);
  reads.sort((a, b) => b.linesRead - a.linesRead || b.count - a.count);
  return { items: reads.slice(0, READ_SUMMARY_MAX_FILES), total: reads.length };
}

function buildReadSummarySection(events) {
  const { items } = summarizeReadActivity(events);
  if (!items.length) return `[READ SUMMARY]\n\nNo read activity.`;
  const rows = items.map((item) => {
    const parts = [`dibaca ${item.count}×`, `total ${item.linesRead} baris`];
    if (item.fileLines > 0) parts.push(`isi file ${item.fileLines} baris`);
    parts.push(`tumpang tindih ${item.overlapLines} baris`);
    return `- ${item.path} · ${parts.join(" · ")}`;
  });
  return `[READ SUMMARY]\n\n${rows.join("\n")}`;
}

// Satu baris teks ringkas (whitespace dinormalisasi) dengan batas panjang.
function oneLine(value, max) {
  const text = String(value == null ? "" : value).replace(/\s+/g, " ").trim();
  return text.length > max ? `${text.substring(0, max)}…` : text;
}

function safeJson(value) {
  try {
    return JSON.stringify(value);
  } catch (e) {
    return String(value);
  }
}

// Rentang baris (1-based, inklusif) dari hasil tool `read_file`/`edit_file`.
// Return '' bila payload TIDAK membawa rentang (baca file utuh, outline, atau
// tool lain) -> pemanggil menampilkan path apa adanya (tidak memaksa).
// Sumber data: payload observation sudah membawa `start_line`/`end_line`
// (read_file: filesystem.py ReadFileTool.execute; edit_file: workspace.py
// EditFileTool.execute -> result["start_line"/"end_line"]).
function lineRange(obj) {
  if (!obj || typeof obj !== "object") return "";
  const start = Number(obj.start_line);
  const end = Number(obj.end_line);
  if (!Number.isFinite(start) || !Number.isFinite(end)) return "";
  if (start < 1 || end < start) return "";
  return `${start}-${end}`;
}

// Label target activity: `path:start-end` (baca rentang), `path (outline)`
// (mode structure), `path:1-total` (baca file utuh), atau `path` saja bila
// data rentang tidak tersedia.
// Baca per SYMBOL (payload membawa `symbol` = SymbolSpan.to_dict()):
// `path · nama_symbol (N baris)` — nama symbol lebih informatif daripada
// rentang barisnya.
function symbolInfo(obj) {
  const sym = obj && obj.symbol;
  if (!sym || typeof sym !== "object") return null;
  const name = String(sym.qualified_name || sym.name || "").trim();
  if (!name) return null;
  const start = Number(sym.start_line != null ? sym.start_line : obj.start_line);
  const end = Number(sym.end_line != null ? sym.end_line : obj.end_line);
  const lines =
    Number.isFinite(start) && Number.isFinite(end) && end >= start
      ? end - start + 1
      : 0;
  return { name, lines };
}

function targetLabel(obj, fallbackPath) {
  const path = String((obj && obj.path) || fallbackPath || "");
  if (!path) return "";
  const sym = symbolInfo(obj);
  if (sym) {
    return sym.lines > 0
      ? `${path} · ${sym.name} (${sym.lines} baris)`
      : `${path} · ${sym.name}`;
  }
  const range = lineRange(obj);
  if (range) return `${path}:${range}`;
  if (obj && typeof obj.outline === "string") return `${path} (outline)`;
  const total = obj ? Number(obj.total_lines) : NaN;
  if (Number.isFinite(total) && total > 0) return `${path}:1-${total}`;
  return path;
}

// Query search dipotong rapi (batas tampilan, bukan nilai data).
export function clipQuery(value) {
  const text = String(value == null ? "" : value).replace(/\s+/g, " ").trim();
  if (text.length <= SEARCH_QUERY_MAX_CHARS) return text;
  return `${text.slice(0, SEARCH_QUERY_MAX_CHARS - 1).trimEnd()}…`;
}

// Label target khusus edit_file: `path` (+ rentang HANYA bila fence memang
// diberikan payload: `start_line`/`end_line`), TANPA mengarang rentang dari
// total_lines (edit bukan baca seluruh file).
export function editTargetLabel(obj, fallbackPath) {
  const path = String((obj && obj.path) || fallbackPath || "");
  if (!path) return "";
  const range = lineRange(obj);
  return range ? `${path}:${range}` : path;
}

// +baris/-baris dari event `change_detected` yang berpasangan dengan satu
// observation edit_file. Data sudah ada di payload change_detected
// (`additions`/`deletions`, src/agent_ai/tools/workspace.py:280-284 yang
// dipancarkan SEBELUM hasil tool -> web/django_app/api/execution.py:531-556).
// Return Map<index event observation, {additions, deletions}>.
export function editDeltasByIndex(events) {
  const queue = new Map();
  const deltas = new Map();
  const list = Array.isArray(events) ? events : [];
  list.forEach((raw, index) => {
    const e = normalizeEvent(raw || {});
    const d = e.data || {};
    if (e.type === "change_detected") {
      const path = String(d.path || "");
      if (!path) return;
      if (d.additions == null && d.deletions == null) return;
      const arr = queue.get(path) || [];
      arr.push({ additions: d.additions, deletions: d.deletions });
      queue.set(path, arr);
      return;
    }
    if (e.type === "observation_received" && String(d.tool || "") === "edit_file") {
      const obj = asObject(d.content);
      const path = String((obj && obj.path) || d.target || "");
      const arr = queue.get(path);
      if (arr && arr.length) deltas.set(index, arr.shift());
    }
  });
  return deltas;
}

export function deltaLabel(delta) {
  if (!delta) return "";
  const parts = [];
  if (delta.additions != null) parts.push(`+${delta.additions}`);
  if (delta.deletions != null) parts.push(`-${delta.deletions}`);
  return parts.join(" ");
}

// Ringkasan isi observation (field kunci) — konsisten dengan preview UI.
// opts: { tool, delta } — `delta` = {additions, deletions} untuk edit_file.
export function rawPreview(content, opts) {
  if (content == null) return "";
  const tool = String((opts && opts.tool) || "");
  if (typeof content === "string") return oneLine(content, 140);
  const obj = asObject(content) || content;
  const parts = [];
  if (tool === "edit_file") {
    const label = editTargetLabel(obj, "");
    if (label) parts.push(label);
    const delta = deltaLabel(opts && opts.delta);
    if (delta) parts.push(delta);
    const size = formatResultSize(estimateResultTokens(tool, content));
    if (size) parts.push(size);
    return parts.length ? oneLine(parts.join(" · "), 300) : oneLine(safeJson(obj), 300);
  }
  const query = tool === "search_code" || obj.query ? obj.query : null;
  if (typeof obj.count === "number") {
    const head = query ? `"${clipQuery(query)}" → ` : "";
    parts.push(`${head}${obj.count} ${obj.count === 1 ? "match" : "matches"}`);
  } else if (query) {
    parts.push(`"${clipQuery(query)}"`);
  }
  if (typeof obj.total_lines === "number") parts.push(`${obj.total_lines} lines`);
  if (Array.isArray(obj.entries)) parts.push(`${obj.entries.length} entries`);
  if (typeof obj.count !== "number" && Array.isArray(obj.matches)) {
    parts.push(`${obj.matches.length} ${obj.matches.length === 1 ? "match" : "matches"}`);
  }
  const label = targetLabel(obj, "");
  if (label) parts.push(label);
  const testSummary = tool === "run_command" ? extractTestSummary(content) : null;
  if (testSummary) {
    parts.push(testSummary.text);
  } else if (obj.exit_code !== undefined && obj.exit_code !== null) {
    parts.push(`exit ${obj.exit_code}`);
  }
  if (obj.already_available || obj.already_searched) parts.push("already available");
  const size = formatResultSize(estimateResultTokens(tool, content));
  if (size && parts.length) parts.push(size);
  return parts.length ? oneLine(parts.join(" · "), 300) : oneLine(safeJson(obj), 300);
}

// Satu event -> satu baris teks (atau null bila tidak ikut ditampilkan UI).
// `opts.delta` = {additions, deletions} milik observation edit_file (dari
// event change_detected berpasangan, lihat collectEditDeltas).
function describeLine(e, opts) {
  const d = e.data || {};
  const prefix = e.ts ? `[${e.ts}] ` : "";
  switch (e.type) {
    case "task_started":
      return `${prefix}Agent started task.`;
    case "task_completed":
      return `${prefix}Task completed.`;
    case "task_failed":
      return `${prefix}Task failed.`;
    case "task_cancelled":
      return `${prefix}Task cancelled.`;
    case "agent_commentary": {
      const text = String(d.text || "").trim();
      return text ? `${prefix}${oneLine(text, LINE_MAX)}` : null;
    }
    // Arahan tambahan dari user ("Kirim Arahan"): DUA baris berbeda —
    // (a) saat arahan diterima & menunggu round berikutnya (tidak memotong
    //     tool yang sedang berjalan), dan (b) saat arahan benar-benar masuk
    //     ke percakapan pada round LLM tertentu. Round ditampilkan agar user
    //     tahu arahan masuk di round berapa.
    case "user_directive_sent": {
      const text = String(d.directive || d.text || "").trim();
      const waiting = Number(d.pending_count);
      const suffix = Number.isFinite(waiting) && waiting > 1 ? ` (${waiting} menunggu)` : "";
      const head = "[ARAHAN] Menunggu round berikutnya";
      return text
        ? `${prefix}${head}${suffix}: ${oneLine(text, LINE_MAX)}`
        : `${prefix}${head}${suffix}.`;
    }
    case "user_directive_injected": {
      const text = String(d.text || d.directive || "").trim();
      const round = Number(d.round);
      const head = Number.isFinite(round) && round > 0
        ? `[ARAHAN] Masuk di round ${round}`
        : "[ARAHAN] Masuk ke percakapan";
      return text ? `${prefix}${head}: ${oneLine(text, LINE_MAX)}` : `${prefix}${head}.`;
    }
    case "validation_started":
      return `${prefix}Validation started.`;
    case "validation_completed":
      return `${prefix}${d.success === false ? "Validation failed." : "Validation completed."}`;
    case "recovery_started":
      return `${prefix}Recovery started.`;
    case "recovery_completed":
      return `${prefix}Recovery completed.`;
    case "context_composition": {
      const summary = String(d.summary || "").trim();
      return summary ? `${prefix}${oneLine(summary, LINE_MAX)}` : null;
    }
    case "policy_applied": {
      const req = MODE_LABEL_COPY[d.requested_mode] || d.requested_mode || "Balanced";
      const eff = MODE_LABEL_COPY[d.effective_mode] || d.effective_mode || "Balanced";
      if (d.escalated) {
        const reason = d.reason ? ` · Reason: ${oneLine(d.reason, 120)}` : "";
        return `${prefix}[POLICY] Requested Mode: ${req} · Effective Mode: ${eff}${reason}`;
      }
      return `${prefix}[POLICY] Requested Mode: ${req} · Effective Mode: ${eff}`;
    }
    case "policy_escalated": {
      const from = MODE_LABEL_COPY[d.from_mode] || d.from_mode || "Fast";
      const to = MODE_LABEL_COPY[d.to_mode] || d.to_mode || "Deep";
      const reason = d.reason ? ` · Reason: ${oneLine(d.reason, 120)}` : "";
      return `${prefix}[POLICY] Escalated: ${from} → ${to}${reason}`;
    }
    case "tool_called": {
      const tool = String(d.tool || "");
      const target = d.target ? String(d.target) : "";
      const verb = TOOL_VERB[tool] || tool || "Tool";
      if (tool === "search_code") {
        const args = d.arguments && typeof d.arguments === "object" ? d.arguments : {};
        const query = clipQuery(args.query != null ? args.query : target);
        const scope = args.path != null ? String(args.path) : "";
        if (query && scope) return `${prefix}${verb} "${query}" di ${scope}`;
        if (query) return `${prefix}${verb} "${query}"`;
      }
      return target ? `${prefix}${verb} ${target}` : `${prefix}${verb}`;
    }
    case "tool_completed": {
      const tool = String(d.tool || "");
      if (d.success !== false) return null; // sukses -> cukup baris observation
      const error = d.error ? ` — ${oneLine(String(d.error), 200)}` : "";
      return `${prefix}✕ ${tool} failed${error}`;
    }
    case "observation_received": {
      const tool = String(d.tool || "");
      const ok = d.success !== false;
      const preview = rawPreview(d.content, { tool, delta: opts && opts.delta });
      const head = `${ok ? "✓" : "✕"} ${tool}`;
      return preview ? `${prefix}${head} → ${preview}` : `${prefix}${head}`;
    }
    default:
      return null;
  }
}

// Baris aktivitas kronologis (urutan events = urutan yang dipakai UI).
export function formatActivityLines(events) {
  const out = [];
  const editDeltas = editDeltasByIndex(events);
  const list = Array.isArray(events) ? events : [];
  list.forEach((raw, index) => {
    const line = describeLine(normalizeEvent(raw), { delta: editDeltas.get(index) });
    if (line) out.push(line);
  });
  return out;
}

// Repeated activity: pembacaan (read_file) yang benar-benar diulang.
// Kunci hitungan = path + RENTANG baris: membaca file yang sama dengan rentang
// BERBEDA bukan repeated; hanya rentang yang sama persis yang dihitung ulang.
// Logika SAMA dengan perhitungan baris "Repeated activity" di Activity UI
// (counting dilakukan frontend atas events yang sama; tanpa backend baru).
export function countRepeatedActivity(events) {
  const counts = new Map();
  for (const raw of events || []) {
    const e = normalizeEvent(raw);
    if (e.type !== "observation_received") continue;
    const d = e.data || {};
    if (String(d.tool || "") !== "read_file") continue;
    const obj = asObject(d.content);
    const path = String((obj && obj.path) || d.target || "");
    if (!path) continue;
    const range = lineRange(obj);
    const label = obj ? targetLabel(obj, path) : path;
    const entry = counts.get(label) || { path, range, label, count: 0 };
    entry.count += 1;
    counts.set(label, entry);
  }
  const items = [];
  counts.forEach((entry) => {
    if (entry.count > 1) items.push({ ...entry });
  });
  items.sort((a, b) => b.count - a.count);
  const total = items.reduce((acc, item) => acc + item.count, 0);
  return { items, total };
}

function buildRepeatedSection(events) {
  const { items, total } = countRepeatedActivity(events);
  // Tanpa repeated activity: section TIDAK dirender sama sekali (tidak ada
  // "[REPEATED ACTIVITY]" maupun "No repeated activity." di hasil copy).
  if (!items.length) return null;
  const body = `${items.map((i) => `- ${i.label || i.path} × ${i.count}`).join("\n")}\n\nTotal repeated activity: ${total}`;
  return `[REPEATED ACTIVITY]\n\n${body}`;
}

// Final Agent Report dari event terminal task yang sedang dicopy.
// Kontrak backend (SUDAH ADA, tidak diubah di sini): event `task_completed`
// membawa payload/`data` `result` = teks laporan akhir UTUH sampai ke user
// (lihat runtime._lifecycle_finalize -> {"result": report_text}, disanitasi
// sebagai VerbatimText). Diambil HANYA dari event task_completed pada daftar
// events task ini -> tidak pernah memakai laporan task lain / laporan lama.
// Return null bila task tidak punya laporan akhir (mis. masih running/gagal)
// sehingga TIDAK ada laporan palsu yang ditampilkan.
function extractFinalReport(events) {
  const list = Array.isArray(events) ? events : [];
  for (let i = list.length - 1; i >= 0; i--) {
    const e = normalizeEvent(list[i]);
    if (e.type !== "task_completed") continue;
    const d = e.data || {};
    const raw = d.result != null ? d.result : d.report;
    const text = typeof raw === "string" ? raw : "";
    if (text.trim()) return text;
  }
  return null;
}

function buildFinalReportSection(events) {
  const report = extractFinalReport(events);
  // Teks laporan disalin APA ADANYA (tanpa slice/ellipsis/ringkasan) agar
  // Markdown, heading, tabel, code block, baris baru, dan bagian paling akhir
  // (sentinel) tetap utuh.
  return report == null ? null : ["[FINAL REPORT]", "", report].join("\n");
}

// Baris "Task:" untuk header [AGENT] (TAMPILAN SAJA).
//   - Baris baru di dalam task diringkas jadi satu baris (spasi) supaya header
//     copy tetap ringkas.
//   - Task > TASK_COPY_MAX_CHARS dipotong di 1000 karakter + "… [dipotong]".
//   - Task pendek ditampilkan utuh apa adanya.
//   - Data tidak tersedia (null/undefined/kosong) -> null (baris TIDAK dibuat,
//     tidak pernah menampilkan "undefined"/"null").
export function formatTaskForCopy(value) {
  if (value == null) return null;
  const oneLine = String(value).replace(/\s+/g, " ").trim();
  if (!oneLine) return null;
  if (oneLine.length <= TASK_COPY_MAX_CHARS) return oneLine;
  return `${oneLine.slice(0, TASK_COPY_MAX_CHARS)}${TASK_COPY_TRUNCATION_SUFFIX}`;
}

// Bagian [AGENT]: hanya baris yang nilainya ada (provider/model/duration dll
// bisa kosong untuk task yang belum sempat menjalankan provider).
function buildAgentHeader(meta) {
  const m = meta || {};
  const rows = [];
  const add = (label, value) => {
    const v = value == null ? "" : String(value).trim();
    if (v) rows.push(`${label}: ${v}`);
  };
  add("Task ID", m.taskId);
  add("Status", m.status);
  add("Provider", m.provider);
  add("Model", m.model);
  add("Execution", m.execution);
  add("Duration", m.duration);
  add("LLM Rounds", m.llmRounds);
  add("Tool Calls", m.toolCalls);
  add("Tokens", m.tokens);
  // Task asli user: SATU baris setelah "Tokens", dipotong bila > 1000 karakter.
  // Tidak ditambahkan sama sekali bila datanya tidak tersedia.
  add("Task", formatTaskForCopy(m.task));
  return ["AETHER AGENT ACTIVITY", "", "[AGENT]", ...rows].join("\n");
}

// ---------------------------------------------------------------------------
// Hitungan FAKTA aktivitas (TAMPILAN SAJA) — dihitung dari event activity yang
// SUDAH ADA di frontend (live SSE atau persistent log). Tidak ada event/API
// baru, tidak mengubah data activity, dan tidak memengaruhi teks copy.
// ---------------------------------------------------------------------------

// Jenis aktivitas yang ditampilkan di baris hitungan (Baca/Search/Edit/Run).
// 'key' menunjuk ke ACTIVITY_VISUALS supaya warna + ikon tetap dari SATU tabel.
export const ACTIVITY_COUNT_KINDS = [
  { kind: "read", label: "Baca" },
  { kind: "search", label: "Search" },
  { kind: "edit", label: "Edit" },
  { kind: "command", label: "Run" },
];

// Kata kerja manusiawi per jenis aktivitas (dipakai untuk "Aktivitas terakhir").
export const ACTIVITY_KIND_VERB = {
  read: "Reading source",
  search: "Searching code",
  edit: "Editing files",
  command: "Running command",
  delete: "Deleting file",
  explore: "Exploring files",
  git: "Git operation",
  test: "Running tests",
  download: "Downloading",
  upload: "Uploading",
  web: "Web request",
  reasoning: "Reasoning",
  default: "Tool activity",
};

// Label "Aktivitas terakhir" untuk satu event (null bila event tidak punya
// padanan aktivitas yang bisa ditampilkan).
export function activityLabelForEvent(raw) {
  const e = normalizeEvent(raw || {});
  const d = e.data || {};
  if (
    e.type === "tool_called" ||
    e.type === "tool_completed" ||
    e.type === "observation_received"
  ) {
    const kind = activityKindForTool(d.tool);
    return ACTIVITY_KIND_VERB[kind] || d.tool || "Tool activity";
  }
  if (e.type === "agent_commentary") {
    const text = String(d.text || "").trim();
    return text ? "Reasoning" : "";
  }
  if (e.type === "user_directive_sent") return "Arahan menunggu round berikutnya";
  if (e.type === "user_directive_injected") return "Arahan masuk ke percakapan";
  const STATIC = {
    task_started: "Task started",
    task_completed: "Task completed",
    task_failed: "Task failed",
    task_cancelled: "Task cancelled",
    validation_started: "Validating",
    validation_completed: d.success === false ? "Validation failed" : "Validation completed",
    recovery_started: "Recovery started",
    recovery_completed: "Recovery completed",
  };
  return STATIC[e.type] || "";
}

// Hitungan per jenis aktivitas: { read, search, edit, command }.
// Sumber: event `tool_called` (satu event = satu panggilan tool).
export function countActivityKinds(events) {
  const counts = { read: 0, search: 0, edit: 0, command: 0 };
  for (const raw of events || []) {
    const e = normalizeEvent(raw || {});
    if (e.type !== "tool_called") continue;
    const kind = activityKindForTool((e.data || {}).tool);
    if (counts[kind] !== undefined) counts[kind] += 1;
  }
  return counts;
}

// Round sejak edit terakhir: jumlah `provider_request` setelah event tool
// berjenis "edit" yang terakhir. null bila belum ada edit sama sekali.
export function roundsSinceLastEdit(events) {
  const list = events || [];
  let lastEditIdx = -1;
  for (let i = 0; i < list.length; i++) {
    const e = normalizeEvent(list[i] || {});
    if (e.type !== "tool_called") continue;
    if (activityKindForTool((e.data || {}).tool) === "edit") lastEditIdx = i;
  }
  if (lastEditIdx === -1) return null;
  let rounds = 0;
  for (let i = lastEditIdx + 1; i < list.length; i++) {
    const e = normalizeEvent(list[i] || {});
    if (e.type === "provider_request") rounds += 1;
  }
  return rounds;
}

// Tingkat peringatan jumlah round sejak edit terakhir (ambang tampilan).
export function roundsSinceEditLevel(rounds) {
  if (rounds == null) return "none";
  if (rounds > 20) return "high";
  if (rounds > 10) return "warn";
  return "ok";
}

// Label aktivitas terakhir (event terakhir yang punya label aktivitas).
export function lastActivityLabel(events) {
  const list = events || [];
  for (let i = list.length - 1; i >= 0; i--) {
    const label = activityLabelForEvent(list[i]);
    if (label) return label;
  }
  return "";
}

// Snapshot lengkap Agent Activity untuk clipboard.
// Urutan: [AGENT] -> [ACTIVITY] -> [FINAL REPORT] -> [READ SUMMARY] ->
// [REPEATED ACTIVITY].
//
// Kebijakan batas (AGENT_ACTIVITY_COPY_MAX_CHARS):
//   - Metadata [AGENT] selalu dipertahankan.
//   - [FINAL REPORT] selalu disalin UTUH (tidak pernah dipotong/diringkas).
//   - Bila total melebihi batas, yang dikorbankan adalah AKTIVITAS PALING LAMA
//     (baris teratas) + penanda truncation, bukan laporan akhir.
//   - Karena laporan akhir dipertahankan utuh, total hasil boleh melebihi batas
//     ketika laporannya sendiri lebih panjang dari batas.
export function buildAgentActivityCopy({ events, meta }) {
  const list = Array.isArray(events) ? events : [];
  const headerBlock = buildAgentHeader(meta);
  const readSummaryBlock = buildReadSummarySection(list);
  const repeatedBlock = buildRepeatedSection(list);
  const finalReportBlock = buildFinalReportSection(list);
  const activityLines = formatActivityLines(list);

  let kept = activityLines.slice();
  let truncated = false;

  const assemble = () => {
    const body = truncated ? ["[... earlier activity truncated ...]", ...kept] : kept;
    return [
      headerBlock,
      ["[ACTIVITY]", "", ...body].join("\n"),
      finalReportBlock,
      readSummaryBlock,
      repeatedBlock,
    ]
      .filter((block) => block != null)
      .join("\n\n");
  };

  let text = assemble();
  // Pangkas aktivitas PALING LAMA (paling atas) sampai muat. `kept` hanya
  // berisi baris ACTIVITY -> metadata & laporan akhir TIDAK pernah ikut dibuang.
  while (text.length > AGENT_ACTIVITY_COPY_MAX_CHARS && kept.length > 0) {
    kept.shift();
    truncated = true;
    text = assemble();
  }
  return text;
}