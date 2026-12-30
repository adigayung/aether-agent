<script setup>
// Agent Activity (compact activity feed).
//
// Semua aktivitas satu Task ditampilkan dalam SATU alur chronological, tetapi
// tiap aktivitas adalah BARIS RINGKAS (bukan blok besar):
//
//   [05:38:26] 📖 Reading source   src/core         10 files      ✓ completed  ▸ detail
//   [05:38:29] 🔎 Searching code   needle           13 matches    ✓ completed  ▸ detail
//   [05:38:38] 📂 Exploring files  .                4 directories ✓ completed  ▸ detail
//   [05:38:36] ▶ Running command   npm run build                  ✓ completed  ▸ detail
//   [05:39:25] ✓ Task completed
//
// Dua lapisan informasi (pola CLI/agent modern):
//   1. Baris ringkas   : waktu + ikon + aksi manusiawi + scope + hasil + status
//   2. Detail opsional : daftar file/dir + event mentah yang SUDAH ADA
//                        (TOOL / RESULT / OBSERVATION) + report final
//
// Grouping: aktivitas berurutan dari tool yang sama (mis. 10x read_file)
// digabung menjadi SATU baris. Grouping dilakukan murni di layer tampilan ini;
// sumber event (SSE live #51 atau Activity API/persistent log) tidak diubah dan
// isi raw event tidak dimodifikasi.
//
// Ini BUKAN terminal mentah: observation ditampilkan sebagai ringkasan angka
// (jumlah file/baris/match), bukan dump JSON/file panjang.
//
// Agent Report final (task_completed.data.result) ditampilkan UTUH di alur ini
// tanpa truncate/ellipsis, memakai Markdown renderer yang sama dengan
// ReportViewer (web/frontend/src/markdown.js). Teks report asli juga dipakai
// tombol Copy kecil (pojok kiri bawah area report) yang memakai pola
// .cmsg-actions/.copy-btn yang sama dengan Consultant Chat.
import { computed, nextTick, ref, watch } from "vue";
import { renderMarkdown } from "../markdown.js";
// SATU tabel warna+ikon aktivitas (lihat ACTIVITY_VISUALS di activityCopy.js).
import {
  activityVisual,
  visualForTool,
  countRepeatedActivity,
  summarizeReadActivity,
  estimateResultTokens,
  formatResultSize,
  extractTestSummary,
  clipQuery,
  editTargetLabel,
  editDeltasByIndex,
  deltaLabel,
  rawPreview,
  RESULT_SIZE_WARN_TOKENS,
} from "../activityCopy.js";
// TAB FILTER Agent Activity (murni tampilan): menyembunyikan baris yang tidak
// cocok dengan tab terpilih. Tidak menghapus log / tidak mengubah payload.
import {
  ACTIVITY_FILTER_TABS,
  ACTIVITY_FILTER_DEFAULT,
  activityFilterOf,
  countActivityFilters,
  filterActivityItems,
  normalizeActivityFilter,
} from "../activityFilter.js";

const props = defineProps({
  events: { type: Array, default: () => [] },
  status: { type: String, default: "idle" },
  // Live "Agent reasoning." indicator. Dikendalikan oleh App.vue dari event SSE
  // existing (provider_request -> true, provider_response/terminal -> false).
  // Ini SATU elemen yang sama (bukan entri timeline/log baru).
  isReasoning: { type: Boolean, default: false },
  // FIX: hang-reset — log > MAX_ACTIVITY (500): hanya 500 event TERAKHIR yang
  // dirender. `hasOlder`/`olderCount` menandai masih ada event lebih lama dan
  // tombol "Load older" meminta window lebih besar ke parent.
  hasOlder: { type: Boolean, default: false },
  olderCount: { type: Number, default: 0 },
});
const emit = defineEmits(["load-older"]);

const scroller = ref(null);
// FIX: hang-reset — auto-scroll HANYA saat user memang berada di posisi paling
// bawah. Sebelumnya setiap event baru memaksa scroll + layout (mahal untuk log
// panjang / task 51 round).
const stickToBottom = ref(true);
const BOTTOM_TOLERANCE = 48;

function onScroll() {
  const el = scroller.value;
  if (!el) return;
  stickToBottom.value = el.scrollHeight - el.scrollTop - el.clientHeight <= BOTTOM_TOLERANCE;
}

async function scrollToLatest(force = false) {
  if (!force && !stickToBottom.value) return;
  await nextTick();
  const el = scroller.value;
  if (el) el.scrollTop = el.scrollHeight;
}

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

// Normalisasi dua bentuk event ke { type, data, ts }.
function normalize(e) {
  return {
    type: e.event_type || e.event || "",
    data: e.payload || e.data || {},
    ts: formatTime(e.timestamp),
  };
}

// ---------------------------------------------------------------------------
// Label manusiawi per tool (menggantikan nama tool mentah di baris utama).
// Warna + ikon TIDAK diatur di sini: semuanya dari SATU tabel ACTIVITY_VISUALS
// di ../activityCopy.js (lihat activityVisual/visualForTool).
// ---------------------------------------------------------------------------
const TOOL_META = {
  list_files: { verb: "Exploring files" },
  read_file: { verb: "Reading source" },
  search_code: { verb: "Searching code" },
  write_file: { verb: "Editing files" },
  edit_file: { verb: "Editing files" },
  delete_file: { verb: "Deleting file" },
  run_command: { verb: "Running command" },
};

// Label event mentah (dipakai di layer detail) — mempertahankan istilah yang
// sudah dipakai timeline AETHER.
const RAW_LABEL = {
  tool_called: "TOOL",
  tool_completed: "RESULT",
  observation_received: "OBSERVATION",
};

function rawLabel(type) {
  return RAW_LABEL[type] || "EVENT";
}

function rawClass(type) {
  if (type === "tool_called") return "tool";
  if (type === "tool_completed") return "result";
  if (type === "observation_received") return "observation";
  return "status";
}

function uniqueList(list) {
  const out = [];
  (list || []).forEach((value) => {
    const text = value == null ? "" : String(value);
    if (text && !out.includes(text)) out.push(text);
  });
  return out;
}

function shortName(path) {
  const text = String(path == null ? "" : path).replace(/[\\/]+$/, "");
  const parts = text.replace(/[\\/]+/g, "/").split("/");
  return parts[parts.length - 1] || text;
}

function stamp(ts) {
  return ts ? `[${ts}]` : "";
}

// Konten observation bisa berupa objek (jalur tool loop) atau string JSON
// (jalur payload tool). Parse aman, tanpa melempar error.
//
// FIX: hang-reset — hasil JSON.parse di-CACHE per string konten, sehingga satu
// event observation tidak di-parse berulang kali (measure(), isRepeatContent(),
// rawPreview(), dan repeats computed memakai hasil yang sama).
const parsedObjectCache = new Map();
const PARSED_OBJECT_CACHE_MAX = 1000;

function asObject(content) {
  if (content && typeof content === "object") return content;
  if (typeof content === "string") {
    const text = content.trim();
    if (text.startsWith("{") || text.startsWith("[")) {
      if (parsedObjectCache.has(text)) return parsedObjectCache.get(text);
      let parsed = null;
      try {
        const value = JSON.parse(text);
        if (value && typeof value === "object") parsed = value;
      } catch (e) {
        parsed = null;
      }
      if (parsedObjectCache.size >= PARSED_OBJECT_CACHE_MAX) parsedObjectCache.clear();
      parsedObjectCache.set(text, parsed);
      return parsed;
    }
  }
  return null;
}

// FIX: hang-reset — renderMarkdown report final di-CACHE per teks report:
// dirender SEKALI, dipakai ulang setiap `timeline` computed dihitung lagi
// (sebelumnya report penuh dirender ulang tiap ada event baru).
const reportHtmlCache = new Map();
const REPORT_HTML_CACHE_MAX = 8;

function reportHtmlFor(text) {
  if (!text) return "";
  if (reportHtmlCache.has(text)) return reportHtmlCache.get(text);
  const html = renderMarkdown(text);
  if (reportHtmlCache.size >= REPORT_HTML_CACHE_MAX) reportHtmlCache.clear();
  reportHtmlCache.set(text, html);
  return html;
}

// Ukur hasil observation: jumlah file/dir (list_files) atau match (search_code).
function measure(tool, content) {
  const obj = asObject(content);
  if (!obj) return null;
  if (tool === "list_files" && Array.isArray(obj.entries)) {
    let files = 0;
    let dirs = 0;
    obj.entries.forEach((entry) => {
      if (entry && entry.type === "dir") dirs += 1;
      else files += 1;
    });
    return { files, dirs };
  }
  if (tool === "search_code" && typeof obj.count === "number") {
    return { matches: obj.count };
  }
  if (typeof obj.total_lines === "number") return { lines: obj.total_lines };
  return null;
}

function isRepeatContent(content) {
  const obj = asObject(content);
  return Boolean(obj && (obj.already_available || obj.already_searched));
}

// ---------------------------------------------------------------------------
// Pengelompokan event (murni tampilan) -> daftar unit tool.
// ---------------------------------------------------------------------------
function buildUnits(events) {
  const units = [];
  const lastByTool = new Map();
  const openByTool = new Map();
  const editDeltas = editDeltasByIndex(events);
  let seq = 0;

  events.forEach((raw, index) => {
    const e = normalize(raw);
    const type = e.type;
    if (type !== "tool_called" && type !== "tool_completed" && type !== "observation_received") {
      return;
    }
    const d = e.data || {};
    const tool = String(d.tool || "");

    let unit = null;
    if (type !== "tool_called") {
      unit = openByTool.get(tool) || lastByTool.get(tool) || null;
    }
    if (!unit) {
      unit = {
        key: `tool-${tool}-${seq++}`,
        tool,
        at: index,
        atEnd: index,
        ts: e.ts,
        events: [],
        targets: [],
        labels: [],
        called: 0,
        done: 0,
        success: true,
        error: "",
        measures: [],
        repeated: false,
        deltas: [],
        sizes: [],
        searchScope: "",
        dim: false,
        testSummary: null,
      };
      units.push(unit);
    }
    unit.atEnd = index;
    unit.ts = unit.ts || e.ts;
    unit.events.push({ type, ts: e.ts, data: d });
    lastByTool.set(tool, unit);

    if (type === "tool_called") {
      unit.called += 1;
      if (d.target) unit.targets.push(String(d.target));
      openByTool.set(tool, unit);
      return;
    }
    if (type === "tool_completed") {
      unit.done += 1;
      if (d.target) unit.targets.push(String(d.target));
      if (d.success === false) {
        unit.success = false;
        if (d.error) unit.error = String(d.error);
      }
      return;
    }
    // observation_received: hasil akhir satu panggilan tool.
    if (d.success === false) unit.success = false;
    const measured = measure(tool, d.content);
    if (measured) unit.measures.push(measured);
    if (tool === "read_file" || tool === "edit_file") {
      const obj = asObject(d.content);
      if (tool === "edit_file") {
        const label = editTargetLabel(obj, d.target || "");
        if (label) unit.labels.push(label);
      } else {
        const label = targetLabel(obj, d.target || "");
        if (label) unit.labels.push(label);
      }
    }
    if (tool === "edit_file") {
      const delta = editDeltas.get(index);
      if (delta) unit.deltas.push(delta);
    }
    if (tool === "search_code") {
      const obj = asObject(d.content);
      const scope = String((obj && obj.path) || d.target || "");
      if (scope && !unit.searchScope) unit.searchScope = scope;
      if (obj && obj.count === 0) unit.dim = true;
    }
    if (tool === "run_command" && !unit.testSummary) {
      const summary = extractTestSummary(d.content);
      if (summary) unit.testSummary = summary;
    }
    unit.sizes.push(estimateResultTokens(tool, d.content));
    if (isRepeatContent(d.content)) unit.repeated = true;
    openByTool.delete(tool);
  });

  return units;
}

// Gabungkan unit BERURUTAN dari tool yang sama menjadi satu baris aktivitas,
// kecuali ada event non-tool (mis. commentary) di antaranya.
function mergeUnits(units, nonToolIdx) {
  const groups = [];
  units.forEach((u) => {
    const last = groups[groups.length - 1];
    const adjacent =
      Boolean(last) &&
      last.tool === u.tool &&
      !nonToolIdx.some((idx) => idx > last.atEnd && idx < u.at);
    if (adjacent) {
      last.events = last.events.concat(u.events);
      last.targets = last.targets.concat(u.targets);
      last.labels = last.labels.concat(u.labels);
      last.measures = last.measures.concat(u.measures);
      last.deltas = last.deltas.concat(u.deltas);
      last.sizes = last.sizes.concat(u.sizes);
      if (u.searchScope && !last.searchScope) last.searchScope = u.searchScope;
      last.dim = last.dim || u.dim;
      if (u.testSummary && !last.testSummary) last.testSummary = u.testSummary;
      last.called += u.called;
      last.done += u.done;
      last.atEnd = Math.max(last.atEnd, u.atEnd);
      if (!u.success) {
        last.success = false;
        last.error = last.error || u.error;
      }
      if (u.repeated) last.repeated = true;
      return;
    }
    groups.push({
      key: u.key,
      tool: u.tool,
      at: u.at,
      atEnd: u.atEnd,
      ts: u.ts,
      events: u.events.slice(),
      targets: u.targets.slice(),
      labels: u.labels.slice(),
      measures: u.measures.slice(),
      deltas: u.deltas.slice(),
      sizes: u.sizes.slice(),
      searchScope: u.searchScope,
      dim: u.dim,
      testSummary: u.testSummary,
      called: u.called,
      done: u.done,
      success: u.success,
      error: u.error,
      repeated: u.repeated,
    });
  });
  return groups;
}

// "4 files", "4 directories", "3 files, 1 directory", "13 matches".
function countLabel(group) {
  if (group.tool === "list_files") {
    let files = 0;
    let dirs = 0;
    group.measures.forEach((m) => {
      files += m.files || 0;
      dirs += m.dirs || 0;
    });
    const parts = [];
    if (files) parts.push(`${files} file${files === 1 ? "" : "s"}`);
    if (dirs) parts.push(`${dirs} director${dirs === 1 ? "y" : "ies"}`);
    return parts.join(", ");
  }
  if (group.tool === "search_code") {
    const total = group.measures.reduce((acc, m) => acc + (m.matches || 0), 0);
    return total ? `${total} match${total === 1 ? "" : "es"}` : "";
  }
  if (group.tool === "run_command") {
    const total = group.measures.length || group.called;
    return total > 1 ? `${total} commands` : "";
  }
  const total = uniqueList(group.targets).length || group.called;
  return total > 1 ? `${total} files` : "";
}

// Scope ringkas (direktori bersama, file tunggal, query, atau command).
// Untuk read_file/edit_file: bila group hanya menyentuh SATU target+rentang
// yang sama, tampilkan label berentang (`path:1200-1450`) — kalau tidak
// (banyak rentang/file), jatuh ke perilaku lama (path/direktori bersama).
// Untuk search_code: query ditampilkan dalam tanda kutip + scope path.
function scopeLabel(group, targets, labels) {
  if (group.tool === "read_file" || group.tool === "edit_file") {
    const unique = uniqueList(labels);
    if (unique.length === 1) return unique[0];
  }
  if (!targets.length) return "";
  if (group.tool === "search_code") {
    const target = targets[0];
    const query = clipQuery(target);
    if (!query) return group.searchScope || "";
    return group.searchScope ? `"${query}" di ${group.searchScope}` : `"${query}"`;
  }
  if (group.tool === "run_command") return targets[0];
  if (targets.length === 1) return targets[0];
  const dirs = uniqueList(
    targets.map((target) => {
      const parts = String(target).replace(/[\\/]+/g, "/").split("/");
      parts.pop();
      return parts.join("/");
    })
  );
  return dirs.length === 1 ? dirs[0] : "";
}

function describeTool(group, status) {
  const meta = TOOL_META[group.tool] || { verb: group.tool || "Tool" };
  // Warna + ikon dari SATU tabel (activityCopy.js). Aktivitas gagal selalu
  // memakai warna/ikon "failed" (mengalahkan warna jenisnya).
  let visual = visualForTool(group.tool);
  const targets = uniqueList(group.targets);
  const failed = !group.success;
  const running = !failed && group.done === 0 && status === "running";

  let state = "ok";
  let stateText = "";
  let stateIcon = "✓";
  if (failed) {
    state = "err";
    stateText = "";
    stateIcon = "✕";
    visual = activityVisual("failed");
  } else if (running) {
    state = "run";
    stateText = "running";
    stateIcon = "⏳";
  }

  return {
    key: group.key,
    at: group.at,
    ts: group.ts,
    kind: "tool",
    // Nama tool mentah ikut dibawa HANYA untuk klasifikasi tab filter
    // (activityFilter.js) — tidak ditampilkan, tidak mengubah baris apa pun.
    tool: group.tool,
    icon: visual.icon,
    color: visual.color,
    title: meta.verb,
    scope: scopeLabel(group, targets, group.labels),
    count: countLabel(group),
    // Ringkasan hasil per baris (TAMPILAN SAJA): +baris/-baris edit, ringkasan
    // test, dan ukuran hasil (~token, oranye bila melewati ambang).
    delta: group.tool === "edit_file" ? deltaLabel(group.deltas[0]) : "",
    testSummary: group.testSummary ? group.testSummary.text : "",
    testFailed: group.testSummary ? group.testSummary.failed > 0 : false,
    size: formatResultSize(group.sizes.reduce((acc, n) => acc + (n || 0), 0)),
    sizeWarn:
      group.sizes.reduce((acc, n) => acc + (n || 0), 0) > RESULT_SIZE_WARN_TOKENS,
    dim: Boolean(group.dim),
    state,
    stateText,
    stateIcon,
    error: failed ? group.error : "",
    files: targets.map(shortName),
    events: group.events,
  };
}

// Aktivitas non-tool -> baris status/notice ringkas.
function describeEvent(e, index) {
  const d = e.data || {};
  const base = { at: index, ts: e.ts, events: [] };
  switch (e.type) {
    case "agent_commentary": {
      const text = String(d.text || "").trim();
      if (!text) return null;
      const visual = activityVisual("reasoning");
      return {
        ...base,
        key: `agent-${index}`,
        kind: "reasoning",
        icon: visual.icon,
        color: visual.color,
        title: "Reasoning",
        detailText: text,
      };
    }
    case "task_started":
      return { ...base, key: `status-${index}`, kind: "status", icon: "▶", title: "Task started" };
    case "task_completed": {
      // Agent Report final = data.result (isi UTUH dari log/SSE, bukan preview
      // terpotong). Dirender penuh sebagai Markdown; teks aslinya disimpan
      // terpisah untuk tombol Copy.
      const report = typeof d.result === "string" ? d.result : "";
      return {
        ...base,
        key: `status-${index}`,
        kind: "status",
        icon: "✓",
        title: "Task completed",
        reportText: report,
        // FIX: hang-reset — report penuh tidak dirender ulang di dalam
        // `timeline` computed; hasil render di-cache per teks report.
        reportHtml: report ? reportHtmlFor(report) : "",
      };
    }
    case "task_failed":
      return {
        ...base,
        key: `status-${index}`,
        kind: "status",
        // Ditandai gagal HANYA agar ikut tab filter "Error" (status task gagal).
        state: "err",
        icon: "✕",
        color: activityVisual("failed").color,
        title: "Task failed",
      };
    case "task_cancelled":
      return { ...base, key: `status-${index}`, kind: "status", icon: "⚠", title: "Task cancelled" };
    case "validation_started":
      return { ...base, key: `notice-${index}`, kind: "notice", icon: "✓", title: "Validating" };
    case "validation_completed":
      return {
        ...base,
        key: `notice-${index}`,
        kind: "notice",
        icon: d.success === false ? "✕" : "✓",
        // `state: "err"` hanya menandai kegagalan untuk tab filter "Error";
        // warna baris tetap diatur lewat `color` di bawah (tampilan lama).
        state: d.success === false ? "err" : undefined,
        color: d.success === false ? activityVisual("failed").color : undefined,
        title: d.success === false ? "Validation failed" : "Validation completed",
      };
    case "recovery_started":
      return { ...base, key: `notice-${index}`, kind: "notice", icon: "⚠", title: "Recovery started" };
    case "recovery_completed":
      return { ...base, key: `notice-${index}`, kind: "notice", icon: "✓", title: "Recovery completed" };
    case "context_composition": {
      // Ringkasan komposisi token task (pencatatan murni; tidak mengubah apa pun).
      const summary = String(d.summary || "").trim();
      if (!summary) return null;
      return {
        ...base,
        key: `context-composition-${index}`,
        kind: "notice",
        icon: "∑",
        title: "Token composition",
        detailText: summary,
      };
    }
    case "policy_applied": {
      const req = d.requested_mode ? (d.requested_mode.charAt(0).toUpperCase() + d.requested_mode.slice(1)) : "Balanced";
      const eff = d.effective_mode ? (d.effective_mode.charAt(0).toUpperCase() + d.effective_mode.slice(1)) : "Balanced";
      const act = d.activity || "";
      const isEscalated = Boolean(d.escalated);
      return {
        ...base,
        key: `policy-${index}`,
        kind: "notice",
        icon: isEscalated ? "⚡" : "🎯",
        title: isEscalated ? `Policy: ${req} → ${eff}` : `Policy: ${eff}`,
        scope: isEscalated ? `Escalated to ${eff}` : `Mode: ${eff}`,
        detailText: act || (isEscalated
          ? `[POLICY]\nRequested Mode: ${req}\nEffective Mode: ${eff}${d.reason ? `\n\nReason:\n${d.reason}` : ""}`
          : `[POLICY]\nRequested Mode: ${req}\nEffective Mode: ${eff}`),
      };
    }
    case "policy_escalated": {
      const from = d.from_mode ? (d.from_mode.charAt(0).toUpperCase() + d.from_mode.slice(1)) : "Fast";
      const to = d.to_mode ? (d.to_mode.charAt(0).toUpperCase() + d.to_mode.slice(1)) : "Deep";
      const act = d.activity || "";
      return {
        ...base,
        key: `policy-esc-${index}`,
        kind: "notice",
        icon: "⚡",
        title: `Policy escalated: ${from} → ${to}`,
        scope: `Escalated: ${from} → ${to}`,
        detailText: act || `[POLICY]\nEscalated:\n${from} → ${to}${d.reason ? `\n\nReason:\n${d.reason}` : ""}`,
      };
    }
    default:
      return null;
  }
}

// Timeline chronological: baris tool yang sudah digabung + event non-tool,
// diurutkan kembali berdasarkan posisi event aslinya.
const timeline = computed(() => {
  const events = props.events || [];
  const nonToolIdx = [];

  events.forEach((raw, index) => {
    const type = (raw && (raw.event_type || raw.event)) || "";
    if (type !== "tool_called" && type !== "tool_completed" && type !== "observation_received") {
      nonToolIdx.push(index);
    }
  });

  const items = [];

  mergeUnits(buildUnits(events), nonToolIdx).forEach((group) => {
    items.push(describeTool(group, props.status));
  });

  events.forEach((raw, index) => {
    const item = describeEvent(normalize(raw), index);
    if (item) items.push(item);
  });

  items.sort((a, b) => a.at - b.at);
  return items;
});

const empty = computed(() => !timeline.value.length);

// ---------------------------------------------------------------------------
// TAB FILTER aktivitas (murni tampilan).
//   - `counts` dihitung dari `timeline` (item yang SUDAH ADA) -> angka tiap tab
//     ikut berubah real-time saat event baru masuk.
//   - `visibleTimeline` hanya MENYEMBUNYIKAN baris yang tidak cocok dengan tab
//     terpilih; `timeline`/`props.events` TIDAK diubah (log tidak dihapus).
//   - `activeFilter` adalah state lokal komponen dan TIDAK pernah di-reset oleh
//     event baru, sehingga tab pilihan user bertahan saat aktivitas masuk.
//   - Logika klasifikasi ada di activityFilter.js agar bisa diuji tanpa UI.
// ---------------------------------------------------------------------------
const activeFilter = ref(ACTIVITY_FILTER_DEFAULT);

const filterCounts = computed(() => countActivityFilters(timeline.value));

const filterTabs = computed(() =>
  ACTIVITY_FILTER_TABS.map((tab) => ({
    key: tab.key,
    label: tab.label,
    count: filterCounts.value[tab.key] || 0,
    // Kelas warna aksen tab mengikuti jenis aktivitas (SATU tabel
    // ACTIVITY_VISUALS) — "all"/"error" memakai baris tabel masing-masing.
    color:
      tab.key === "all"
        ? undefined
        : activityVisual(filterTabVisualKind(tab.key)).color,
  }))
);

// "execute" pada tab filter = jenis aktivitas "command" di ACTIVITY_VISUALS.
function filterTabVisualKind(key) {
  return key === "execute" ? "command" : key;
}

function setFilter(key) {
  activeFilter.value = normalizeActivityFilter(key);
}

// Baris yang ditampilkan sesuai tab terpilih (urutan & isi baris tidak diubah).
const showAll = computed(() => normalizeActivityFilter(activeFilter.value) === ACTIVITY_FILTER_DEFAULT);
const visibleTimeline = computed(() =>
  filterActivityItems(timeline.value, activeFilter.value)
);

// Tab terpilih tapi belum ada aktivitas jenis itu (mis. membuka tab "Error"
// saat belum ada yang gagal) -> tampilkan pemberitahuan ringkas; log tetap aman.
const filterEmpty = computed(() => !showAll.value && !visibleTimeline.value.length);

// Key baris yang LOLOS filter — dipakai template untuk MENYEMBUNYIKAN baris
// yang tidak cocok (baris tetap ada di DOM/log, hanya tidak ditampilkan).
const visibleKeys = computed(() => new Set(visibleTimeline.value.map((item) => item.key)));

function itemFilterClass(item) {
  const key = activityFilterOf(item);
  return key ? `flt-${key}` : "";
}

// Kelas baris aktivitas: bentuk lama `{ dim: item.dim }` DIPERTAHANKAN (kontrak
// tampilan redup untuk search 0 hasil), ditambah `.act-hidden` saat baris tidak
// cocok dengan tab filter terpilih.
function rowClass(item) {
  const hidden = !showAll.value && !visibleKeys.value.has(item.key);
  return [{ dim: item.dim }, hidden ? "act-hidden" : ""];
}

// Warna + ikon baris live "Agent reasoning." — tetap dari SATU tabel.
const reasoningVisual = activityVisual("reasoning");
// Warna + ikon baris "Repeated activity" (oranye, peringatan).
const repeatedVisual = activityVisual("repeated");

// Aktivitas berulang: ringkasan read_file yang dibaca lebih dari sekali
// ditampilkan di BAWAH log activity (bukan badge inline di baris).
// Kunci = path + RENTANG baris: baca file sama dengan rentang BERBEDA bukan
// repeated; hanya rentang yang sama persis yang dihitung berulang. Logika
// hitung memakai fungsi yang sama dengan copy clipboard (countRepeatedActivity).
const repeated = computed(() => countRepeatedActivity(props.events || []));
const repeats = computed(() => repeated.value.items);
const repeatedTotal = computed(() => repeated.value.total);

// File paling banyak dibaca: total baris dibaca per file, urut terbesar,
// maksimal 5 file. Perhitungan SATU fungsi dengan copy clipboard
// (summarizeReadActivity) — outline tidak dihitung sebagai baris isi.
const readSummary = computed(() => summarizeReadActivity(props.events || []));
const readSummaryItems = computed(() => readSummary.value.items);
// Warna/ikon baris "[READ SUMMARY]" memakai jenis aktivitas "read" (bukan
// entri baru di tabel warna).
const readVisual = activityVisual("read");
// Collapsible: default tersembunyi, klik judul untuk buka/tutup isi ringkasan.
const readSummaryOpen = ref(false);
function toggleReadSummary() {
  readSummaryOpen.value = !readSummaryOpen.value;
}

// --- Detail opsional (buka/tutup per baris, state lokal di komponen) --------
const expanded = ref({});

function isOpen(key) {
  return expanded.value[key] === true;
}

function toggle(key) {
  expanded.value = { ...expanded.value, [key]: !expanded.value[key] };
}

function hasDetail(item) {
  return Boolean(
    (item.detailText && item.detailText.length) ||
      (item.files && item.files.length) ||
      (item.events && item.events.length)
  );
}

// Satu baris teks ringkas (tanpa newline ganda) dengan batas panjang.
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
// Data sudah ada di payload observation (`start_line`/`end_line`): read_file
// (src/agent_ai/tools/filesystem.py:702-708, :660-666) dan edit_file
// (src/agent_ai/tools/workspace.py:507-509) — tidak perlu ubah tool/backend.
function lineRange(obj) {
  if (!obj || typeof obj !== "object") return "";
  const start = Number(obj.start_line);
  const end = Number(obj.end_line);
  if (!Number.isFinite(start) || !Number.isFinite(end)) return "";
  if (start < 1 || end < start) return "";
  return `${start}-${end}`;
}

// Label target: `path:1200-1450` (baca rentang), `path (outline)` (mode
// structure), `path:1-4495` (baca file utuh), `path · nama (N baris)` untuk
// baca per symbol, atau `path` saja.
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

// Ringkasan isi observation (angka/field kunci) — BUKAN dump isi file.
// Implementasi TUNGGAL ada di activityCopy.js (rawPreview) agar teks UI dan
// teks yang dicopy ke chat tidak pernah berbeda.



// Teks satu event mentah (label TOOL/RESULT/OBSERVATION + isinya).
function rawText(ev) {
  const d = ev.data || {};
  const tool = d.tool || "";
  const target = d.target ? ` ${d.target}` : "";
  if (ev.type === "tool_called") return `${tool}${target}`.trim();
  if (ev.type === "tool_completed") {
    const ok = d.success !== false;
    const error = !ok && d.error ? ` — ${d.error}` : "";
    return `${ok ? "✓" : "✕"} ${tool}${target}${error}`.trim();
  }
  if (ev.type === "observation_received") {
    const ok = d.success !== false;
    const body = rawPreview(d.content, { tool });
    const head = `${ok ? "✓" : "✕"} ${tool}`;
    return body ? `${head} → ${body}` : head;
  }
  return "";
}

function rawTextClass(ev) {
  if (ev.type === "tool_completed" || ev.type === "observation_received") {
    return ev.data && ev.data.success === false ? "err" : "ok";
  }
  return "";
}

// --- Copy final report ------------------------------------------------------
// Salin SELURUH isi final report (teks Markdown sumber dari LLM), bukan hanya
// teks yang terlihat di viewport dan bukan markup HTML hasil render. Memakai
// pola .cmsg-actions/.copy-btn yang sama dengan tombol Copy di Consultant Chat
// (termasuk feedback label "Copied" sementara).
const copiedReportKey = ref(null);
let copiedTimer = null;

async function copyReport(item) {
  const text = item && typeof item.reportText === "string" ? item.reportText : "";
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {
    return;
  }
  copiedReportKey.value = item.key;
  if (copiedTimer) clearTimeout(copiedTimer);
  copiedTimer = setTimeout(() => {
    copiedReportKey.value = null;
    copiedTimer = null;
  }, 1400);
}

// FIX: hang-reset — jangan paksa scroll tiap event baru: handler dibungkus agar
// argumen watch (newValue) tidak terbaca sebagai `force`, dan scroll hanya
// terjadi bila user memang berada di posisi paling bawah.
watch(
  timeline,
  () => {
    scrollToLatest();
  },
  { flush: "post" }
);

// Saat reasoning status MUNCUL, pastikan barisnya terlihat (scroll ke bawah)
// tanpa mengubah mekanisme scroll yang sudah ada.
watch(
  () => props.isReasoning,
  (on) => {
    if (on) scrollToLatest();
  },
  { flush: "post" }
);
</script>

<template>
  <div ref="scroller" class="term-body act-body" @scroll.passive="onScroll">
    <!-- TAB FILTER aktivitas (murni tampilan). Klik tab hanya MENYEMBUNYIKAN
         baris yang tidak cocok; log/event tidak dihapus dan tab terpilih tidak
         pernah di-reset oleh aktivitas baru. Angka tiap tab ikut real-time. -->
    <div v-if="!empty" class="act-tabs" role="tablist" aria-label="Filter aktivitas">
      <button
        v-for="tab in filterTabs"
        :key="tab.key"
        type="button"
        role="tab"
        class="act-tab"
        :class="{ active: activeFilter === tab.key }"
        :aria-selected="activeFilter === tab.key ? 'true' : 'false'"
        :data-filter="tab.key"
        :style="activeFilter === tab.key && tab.color ? { color: tab.color, borderColor: tab.color } : null"
        @click="setFilter(tab.key)"
      >
        <span class="act-tab-label">{{ tab.label }}</span>
        <span class="act-tab-count">{{ tab.count }}</span>
      </button>
    </div>

    <div v-if="empty" class="log-line info">
      <span class="msg">
        <template v-if="status === 'running'">AETHER is working…</template>
        <template v-else>Give AETHER a task to begin. Its activity will appear here.</template>
      </span>
    </div>

    <!-- FIX: hang-reset — log > MAX_ACTIVITY (500): hanya 500 event terakhir
         yang dirender; tombol ini memuat window yang lebih lama. -->
    <div v-if="hasOlder" class="log-line info act-older">
      <button type="button" class="act-older-btn" @click="emit('load-older')">
        Load older{{ olderCount ? ` (${olderCount})` : "" }}
      </button>
    </div>

    <!-- Tab terpilih belum punya aktivitas jenis itu: baris lain DISEMBUNYIKAN
         (bukan dihapus). -->
    <div v-if="filterEmpty" class="log-line info act-filter-empty">
      <span class="msg">No activity in this filter yet.</span>
    </div>

    <template v-for="item in timeline" :key="item.key">
      <!-- Lapisan 1: baris aktivitas ringkas (satu aktivitas = satu baris).
           `.act-hidden` diberikan saat baris tidak cocok dengan tab terpilih:
           baris DISEMBUNYIKAN saja (CSS), log tidak dihapus. -->
      <div :class="['act-row', item.kind, item.state, itemFilterClass(item), rowClass(item)]" :style="item.dim ? { opacity: 0.45 } : null">
        <span class="act-time">{{ stamp(item.ts) }}</span>
        <span class="act-ico" aria-hidden="true">{{ item.icon }}</span>
        <span class="act-title" :style="item.color ? { color: item.color } : null" :title="item.title">{{ item.title }}</span>
        <span v-if="item.scope" class="act-scope" :title="item.scope">{{ item.scope }}</span>
        <span v-if="item.delta" class="act-delta" :style="{ color: 'var(--text-dim)' }">{{ item.delta }}</span>
        <span v-if="item.count" class="act-count">{{ item.count }}</span>
        <span v-if="item.testSummary" class="act-tests" :class="{ err: item.testFailed }" :style="{ color: item.testFailed ? '#ff7b72' : '#b6e36a' }">{{ item.testSummary }}</span>
        <span v-if="item.size" class="act-size" :class="{ warn: item.sizeWarn }" :style="{ color: item.sizeWarn ? '#fb923c' : 'var(--text-dim)', fontSize: '10.5px' }" :title="item.sizeWarn ? 'Hasil tool besar (> 10K token)' : item.size">{{ item.size }}</span>
        <span v-if="item.error" class="act-error" :title="item.error">{{ item.error }}</span>
        <span v-if="item.stateIcon" class="act-state" :class="item.state">{{ item.stateIcon }}<template v-if="item.stateText"> {{ item.stateText }}</template></span>
        <button
          v-if="hasDetail(item)"
          type="button"
          class="act-toggle"
          :class="{ open: isOpen(item.key) }"
          :aria-expanded="isOpen(item.key) ? 'true' : 'false'"
          :title="isOpen(item.key) ? 'Tutup detail' : 'Baca detail'"
          @click="toggle(item.key)"
        >
          <span class="act-caret">{{ isOpen(item.key) ? "▾" : "▸" }}</span>
        </button>
      </div>

      <!-- Lapisan 2: detail mentah (hanya dirender saat baris dibuka; ikut
           tersembunyi saat barisnya tidak cocok dengan tab terpilih). -->
      <div v-if="isOpen(item.key) && (showAll || visibleKeys.has(item.key))" class="act-detail">
        <div v-if="item.detailText" class="act-detail-text">{{ item.detailText }}</div>
        <div v-if="item.files && item.files.length" class="act-files">
          <span v-for="(name, fi) in item.files" :key="fi" class="act-file">{{ name }}</span>
        </div>
        <div v-if="item.events && item.events.length" class="act-raw">
          <div v-for="(ev, ei) in item.events" :key="ei" class="act-raw-row">
            <span class="act-label" :class="rawClass(ev.type)">{{ rawLabel(ev.type) }}</span>
            <span class="act-body-col">
              <span v-if="ev.ts" class="act-ts">[{{ ev.ts }}]</span>
              <span class="act-text" :class="rawTextClass(ev)">{{ rawText(ev) }}</span>
            </span>
          </div>
        </div>
      </div>

      <!-- Agent Report final: ditampilkan UTUH (tanpa truncate/ellipsis).
           Markdown mengikuti renderer yang sama dengan ReportViewer.
           Tombol Copy kecil di pojok kiri bawah area report.
           Baris "Task completed" yang memuat report ini termasuk tab LLM,
           sehingga ikut disembunyikan bila tidak cocok dengan tab terpilih. -->
      <div v-if="item.reportHtml && (showAll || visibleKeys.has(item.key))" class="act-report-block">
        <!-- eslint-disable-next-line vue/no-v-html -->
        <div class="md act-report" v-html="item.reportHtml"></div>
        <div class="cmsg-actions">
          <button
            type="button"
            class="copy-btn"
            :class="{ copied: copiedReportKey === item.key }"
            :title="copiedReportKey === item.key ? 'Copied' : 'Copy final report'"
            :aria-label="copiedReportKey === item.key ? 'Copied' : 'Copy final report'"
            @click="copyReport(item)"
          >
            <svg v-if="copiedReportKey === item.key" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6L9 17l-5-5"/></svg>
            <svg v-else width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
            <span class="copy-label">{{ copiedReportKey === item.key ? "Copied" : "Copy" }}</span>
          </button>
        </div>
      </div>
    </template>

    <!-- Ringkasan FILE PALING BANYAK DIBACA (total baris per file, urut
         terbesar, maks 5 file) — di BAWAH log, format sama dengan yang dicopy
         ke chat. Dihitung dari payload observation yang SUDAH ADA. -->
    <div v-if="!empty" class="act-readsum" :style="{ marginTop: '10px', fontFamily: 'var(--mono)', fontSize: '11px' }">
      <button
        type="button"
        class="act-readsum-title"
        :style="{ color: readVisual.color, fontWeight: 600 }"
        :aria-expanded="readSummaryOpen ? 'true' : 'false'"
        :title="readSummaryOpen ? 'Tutup read summary' : 'Baca read summary'"
        @click="toggleReadSummary"
      >
        <span aria-hidden="true">{{ readVisual.icon }}</span> [READ SUMMARY]
        <span class="act-readsum-caret" aria-hidden="true">{{ readSummaryOpen ? "▴" : "▾" }}</span>
      </button>
      <template v-if="readSummaryOpen">
        <template v-if="readSummaryItems.length">
          <div v-for="(rs, ri) in readSummaryItems" :key="ri" class="act-readsum-item">
            - {{ rs.path }} · dibaca {{ rs.count }}× · total {{ rs.linesRead }} baris ·
            <template v-if="rs.fileLines > 0">isi file {{ rs.fileLines }} baris · </template>
            tumpang tindih {{ rs.overlapLines }} baris
          </div>
        </template>
        <div v-else class="act-readsum-empty" :style="{ color: 'var(--text-dim)' }">No read activity.</div>
      </template>
    </div>

    <!-- Ringkasan repeated activity (khusus read_file, per path + rentang)
         ditampilkan di BAWAH log, format sama dengan yang dicopy ke chat. -->
    <div v-if="!empty && repeats.length" class="act-repeated" :style="{ marginTop: '10px', fontFamily: 'var(--mono)', fontSize: '11px' }">
      <div class="act-repeated-title" :style="{ color: repeatedVisual.color, fontWeight: 600 }">
        <span aria-hidden="true">{{ repeatedVisual.icon }}</span> [REPEATED ACTIVITY]
      </div>
      <div v-for="(rep, ri) in repeats" :key="ri" class="act-repeat-item" :style="{ color: repeatedVisual.color }">
        - {{ rep.label || rep.path }} × {{ rep.count }}
      </div>
      <div class="act-repeated-total" :style="{ color: repeatedVisual.color }">
        Total repeated activity: {{ repeatedTotal }}
      </div>
    </div>

    <!-- Live "Agent reasoning." — SATU elemen yang sama selama AETHER menunggu
         respons LLM. Titik dianimasikan oleh CSS (@keyframes), BUKAN timer JS,
         sehingga tidak ada interval yang tertinggal; elemen hanya ada saat
         isReasoning true. TIDAK menambah entri activity/log apa pun. -->
    <div
      v-if="isReasoning"
      class="act-row reasoning reasoning-indicator"
      role="status"
      aria-live="polite"
    >
      <span class="act-label reasoning">AGENT</span>
      <span class="act-body-col">
        <span class="act-text reasoning-text"><span class="act-ico" aria-hidden="true">{{ reasoningVisual.icon }}</span> <span :style="{ color: reasoningVisual.color }">Agent reasoning</span><span class="reasoning-dots" aria-hidden="true"><i>.</i><i>.</i><i>.</i></span></span>
      </span>
    </div>

    <div v-if="!empty && status === 'running'" class="log-line info">
      <span class="ts">&nbsp;</span><span class="cursor"></span>
    </div>
  </div>
</template>
