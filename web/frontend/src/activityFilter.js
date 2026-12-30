// Agent Activity → TAB FILTER (frontend-only).
//
// Murni tampilan: modul ini hanya MENYEMBUNYIKAN baris yang tidak cocok dengan
// tab yang dipilih. TIDAK menghapus log, TIDAK mengubah sumber event (SSE live
// atau Activity API/persistent log), TIDAK menambah field/endpoint backend, dan
// TIDAK mengubah format log maupun isi tiap baris.
//
// Jenis aktivitas diambil dari data yang SUDAH ADA di frontend:
//   - baris tool   -> nama tool (payload `tool`), dipetakan lewat tabel
//                     activityKindForTool() di activityCopy.js (SATU tabel yang
//                     sudah dipakai ACTIVITY_VISUALS + hitungan Baca/Search/
//                     Edit/Run).
//   - baris non-tool -> jenis baris di timeline AgentActivity (reasoning =
//                     commentary/komentar model, status = laporan/terminal
//                     task, notice = pemberitahuan runtime).
//
// Pemetaan jenis aktivitas -> tab filter:
//   llm     : reasoning, komentar, dan laporan dari model (Agent reasoning,
//             agent_commentary, agent report/task_completed).
//   read    : read_file.
//   search  : search_code.
//   edit    : write_file, edit_file, delete_file (+ create/move/rename).
//   execute : run_command dan tool yang menjalankan process.
//   error   : aktivitas yang GAGAL (`success === false`), apa pun jenisnya.
//   all     : semua baris, tampilan persis seperti sebelumnya (default).
//
// Aktivitas yang jenisnya TIDAK dikenali tetap TAMPIL di tab "all" (tidak ada
// tab lain yang mengklaimnya), sehingga tidak ada baris yang hilang diam-diam.

import { activityKindForTool } from "./activityCopy.js";

// Tab filter Agent Activity (urutan tampil di UI).
export const ACTIVITY_FILTER_TABS = [
  { key: "all", label: "All" },
  { key: "llm", label: "LLM" },
  { key: "read", label: "Read" },
  { key: "search", label: "Search" },
  { key: "edit", label: "Edit" },
  { key: "execute", label: "Execute" },
  { key: "error", label: "Error" },
];

export const ACTIVITY_FILTER_DEFAULT = "all";

// Jenis tool (activityKindForTool) -> tab filter.
//   edit/delete -> Edit   (tab Edit = write + edit + create + delete file;
//                          kata kunci jenis "edit" memang semuanya mutasi file)
//   command     -> Execute (kata kunci jenis "command" memang menjalankan proses)
// Jenis "read"/"search" SENGAJA TIDAK dipetakan di sini: kata kuncinya terlalu
// luas (view/cat/show/inspect/grep/glob) sehingga tool seperti view_image atau
// diff_file ikut terklaim, padahal permintaannya Read = read_file dan
// Search = search_code saja. Tab itu dikunci lewat EXACT_TOOL_FILTER.
const KIND_FILTER = {
  edit: "edit",
  delete: "edit",
  command: "execute",
};

// Tool AKTUAL yang namanya persis dikenal -> tab filter (sesuai permintaan:
// Read = read_file, Search = search_code, Edit = write/edit/create/delete
// file, Execute = run_command). Tabel ini menang atas tabel jenis supaya tool
// lain yang kebetulan cocok kata kunci (mis. view_image -> jenis "read") TIDAK
// ikut terklaim tab tersebut.
const EXACT_TOOL_FILTER = {
  read_file: "read",
  search_code: "search",
  write_file: "edit",
  edit_file: "edit",
  create_file: "edit",
  delete_file: "edit",
  move_file: "edit",
  run_command: "execute",
};

// Jenis baris non-tool (item.kind timeline) -> tab filter.
//   reasoning = komentar/komentar model -> LLM
//   status    = status task + AGENT REPORT final (model) -> LLM
//   notice    = pemberitahuan runtime (validasi/policy/token) -> TIDAK
//               diklaim tab mana pun selain "all".
const NON_TOOL_FILTER = {
  reasoning: "llm",
  status: "llm",
};

// Pola "tool yang MENJALANKAN PROSES" (selain run_command), mis. exec_shell /
// spawn_server / process_run: melihat nama tool ATAU dua kata terakhirnya
// (mis. "run_tests" -> "tests", sehingga runner test TIDAK ikut terklaim tab
// Execute).
const PROCESS_VERBS = new Set([
  "exec",
  "execute",
  "spawn",
  "process",
  "shell",
  "terminal",
  "subprocess",
  "command",
  "run",
  "cmd",
  "powershell",
  "bash",
]);

function isProcessTool(raw) {
  const name = String(raw == null ? "" : raw).trim().toLowerCase();
  if (!name) return false;
  const tokens = name.split(/[^a-z0-9]+/).filter(Boolean);
  if (!tokens.length) return false;
  if (PROCESS_VERBS.has(tokens[0])) return true;
  const tail = tokens.slice(-2);
  return tail.some((token) => PROCESS_VERBS.has(token));
}

// Tab filter untuk satu nama tool mentah.
//
// Urutan: (1) tool AKTUAL yang namanya persis dikenal (read_file / search_code /
// write_file / edit_file / delete_file + variasi create/move/rename file) ->
// tab-nya; (2) sisanya memakai tabel jenis yang SUDAH ADA
// (activityKindForTool) SELAMA jenis itu diklaim salah satu tab; (3) tool yang
// jelas menjalankan proses -> Execute; (4) selain itu "" -> hanya tab "all".
export function filterForTool(tool) {
  const name = String(tool == null ? "" : tool).trim();
  if (!name) return "";
  const exact = EXACT_TOOL_FILTER[name];
  if (exact) return exact;
  const byKind = KIND_FILTER[activityKindForTool(name)];
  if (byKind) return byKind;
  return isProcessTool(name) ? "execute" : "";
}

// Tab filter untuk satu item timeline (hasil describeTool/describeEvent di
// AgentActivity.vue). Urutan: kegagalan MENANG (baris gagal -> tab "Error", apa
// pun jenisnya), lalu jenis tool / jenis baris non-tool. Kegagalan diambil dari
// flag `state === "err"` yang SUDAH dihitung layer tampilan (success === false
// pada tool/observation, validation failed, task_failed).
export function activityFilterOf(item) {
  if (!item || typeof item !== "object") return "";
  if (isErrorActivity(item)) return "error";
  if (item.kind === "tool") return filterForTool(item.tool);
  return NON_TOOL_FILTER[item.kind] || "";
}

// TRUE bila baris adalah aktivitas yang GAGAL (`state === "err"`):
//   tool   : tool/observation dilaporkan gagal (success === false).
//   status : task_failed.
//   notice : validation_completed dengan success === false.
export function isErrorActivity(item) {
  if (!item || typeof item !== "object") return false;
  return item.state === "err";
}

// Normalisasi nama tab (nilai apa pun -> tab valid; tak dikenal -> "all").
export function normalizeActivityFilter(value) {
  const key = String(value == null ? "" : value).trim().toLowerCase();
  return ACTIVITY_FILTER_TABS.some((tab) => tab.key === key)
    ? key
    : ACTIVITY_FILTER_DEFAULT;
}

// TRUE bila item harus DITAMPILKAN pada tab terpilih.
//   all   : semua baris (tampilan lama, default).
//   error : hanya aktivitas gagal.
//   lain  : aktivitas dengan jenis yang sama; kegiatan yang jenisnya tidak
//           dikenal (atau tidak diklaim tab ini) disembunyikan.
export function matchesActivityFilter(item, tab) {
  const key = normalizeActivityFilter(tab);
  if (key === ACTIVITY_FILTER_DEFAULT) return true;
  if (key === "error") return isErrorActivity(item);
  return activityFilterOf(item) === key;
}

// Saring daftar item timeline (tidak memutasi input).
export function filterActivityItems(items, tab) {
  const list = Array.isArray(items) ? items : [];
  const key = normalizeActivityFilter(tab);
  if (key === ACTIVITY_FILTER_DEFAULT) return list;
  return list.filter((item) => matchesActivityFilter(item, key));
}

// Jumlah baris per tab: { all, llm, read, search, edit, execute, error }.
// Dihitung dari item timeline yang SUDAH ADA di frontend -> angka ikut berubah
// real-time saat event baru masuk (computed di komponen).
export function countActivityFilters(items) {
  const counts = {};
  ACTIVITY_FILTER_TABS.forEach((tab) => {
    counts[tab.key] = 0;
  });
  const list = Array.isArray(items) ? items : [];
  counts.all = list.length;
  list.forEach((item) => {
    const key = activityFilterOf(item);
    if (key && counts[key] !== undefined) counts[key] += 1;
  });
  return counts;
}
