// AETHER Gateway API client (#52).
//
// Frontend TIPIS: hanya memanggil HTTP/SSE Django Gateway (#50/#51).
// TIDAK ada logic agent (runtime/loop/planning/tools/validation/recovery) di sini.
// TIDAK ada event system kedua: event SSE berasal dari #51 apa adanya.

const BASE = "/api";

// Identitas sandbox (TAHAP 1): tab ID dikirim di SETIAP request API lewat
// header `X-Aether-Tab-Id`. Cookie identitas browser dibuat/diperpanjang oleh
// backend (HttpOnly) dan dikirim otomatis oleh browser karena
// `credentials: "same-origin"` (dev: same-origin lewat proxy Vite /api).
import { sandboxHeaders, sandboxQuery } from "./sandbox.js";

async function request(path, options = {}) {
  const resp = await fetch(`${BASE}${path}`, {
    credentials: "same-origin",
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...sandboxHeaders(),
      ...(options.headers || {}),
    },
  });
  const text = await resp.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { raw: text };
  }
  if (!resp.ok) {
    const message = data?.error?.message || `HTTP ${resp.status}`;
    const err = new Error(message);
    err.status = resp.status;
    err.code = data?.error?.code;
    throw err;
  }
  return data;
}

// --- #50 endpoints ---------------------------------------------------------
export function getHealth() {
  return request("/health");
}

// Konfigurasi provider/model/mode dari AETHER (TIDAK hardcode di frontend).
export function getConfig() {
  return request("/config");
}

// --- Global Settings (`data/settings.json` — SATU sumber konfigurasi global) ---
// Halaman Settings HANYA membaca/menulis lewat backend; backend memakai loader
// konfigurasi AETHER yang sudah ada (tidak ada sumber konfigurasi kedua).
// GET mengembalikan nilai AKTUAL; POST menggabungkan (merge) perubahan ke file
// yang sama sehingga setting lain tidak hilang.
export function getGlobalSettings() {
  return request("/settings");
}

export function updateGlobalSettings(payload) {
  return request("/settings/update", {
    method: "POST",
    body: JSON.stringify(payload || {}),
  });
}

// --- LLM Config / Settings -------------------------------------------------
// Halaman Settings HANYA memanggil endpoint konfigurasi LLM backend (yang
// memakai LLMConfigService AETHER existing). Nilai secret TIDAK pernah
// dikembalikan oleh backend (hanya versi masked).
export function getLLMConfig() {
  return request("/llm/config");
}

// Provider instance + nested model dari konfigurasi LLM tersimpan (SQLite).
// Dipakai alur New Task: dropdown Provider Instance + Model (bukan settings/.env).
export function getLLMProviders() {
  return request("/llm/providers");
}

export function createLLMCredential(name, value) {
  return request("/llm/credentials", {
    method: "POST",
    body: JSON.stringify({ name, value }),
  });
}

export function deleteLLMCredential(name, force = false) {
  return request("/llm/credentials/delete", {
    method: "POST",
    body: JSON.stringify({ name, force }),
  });
}

export function createLLMProvider(payload) {
  return request("/llm/providers", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateLLMProvider(providerId, payload) {
  return request(`/llm/providers/${encodeURIComponent(providerId)}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function deleteLLMProvider(providerId) {
  return request(`/llm/providers/${encodeURIComponent(providerId)}`, {
    method: "DELETE",
  });
}

export function testLLMProvider(providerId) {
  return request("/llm/providers/test", {
    method: "POST",
    body: JSON.stringify({ provider_id: providerId }),
  });
}

export function createLLMModel(payload) {
  return request("/llm/models", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateLLMModel(modelId, payload) {
  return request(`/llm/models/${encodeURIComponent(modelId)}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function deleteLLMModel(modelId) {
  return request(`/llm/models/${encodeURIComponent(modelId)}`, {
    method: "DELETE",
  });
}

export function getProjects() {
  return request("/projects");
}

// File Explorer: daftar file project aktif (read-only, via ListFilesTool AETHER).
export function listFiles(path = ".") {
  return request(`/files?path=${encodeURIComponent(path)}`);
}

// Code Editor (Workbench): baca isi file project aktif (ReadFileTool AETHER).
// Frontend TIDAK membaca filesystem browser; isi file selalu dari backend.
export function readFileContent(path) {
  return request(`/files/content?path=${encodeURIComponent(path)}`);
}

// Code Editor (Workbench): simpan isi file project aktif (WriteFileTool AETHER).
// Penulisan dilakukan backend di dalam workspace boundary existing.
export function writeFileContent(path, content) {
  return request("/files/content", {
    method: "POST",
    body: JSON.stringify({ path, content }),
  });
}

// Buka Windows Explorer pada ACTIVE PROJECT (path dari backend, bukan frontend).
export function openInExplorer() {
  return request("/open-in-explorer", { method: "POST" });
}

// Explorer "New File": buat file baru di dalam active project (read-only-safe:
// backend MENOLAK penulisan bila file sudah ada; path divalidasi di dalam
// active project root — tidak ada filesystem baru di frontend).
export function createFile(path, content = "") {
  return request("/create-file", {
    method: "POST",
    body: JSON.stringify({ path, content }),
  });
}

// --- Project Launcher / Active Project -------------------------------------
// Single-user local app: tidak ada login/session user, hanya active project.
export function createProject(name, path) {
  return request("/projects", {
    method: "POST",
    body: JSON.stringify({ name, path }),
  });
}

export function deleteProject(projectId) {
  return request(`/projects/${encodeURIComponent(projectId)}`, { method: "DELETE" });
}

// --- Project Policy / Permission Matrix (PROJECT-LOCAL) --------------------
// Policy permission SETIAP project disimpan project-local di
// `<root>/.aether/settings/permissions.json` (dibuat dari Default Project
// Permission Matrix saat project dibuat). Di-enforce oleh PermissionManager
// AETHER existing saat Agent melakukan action — BUKAN sistem permission kedua.
// Dikelola dari Sidebar -> Projects -> Project Settings -> Security.
// Matrix: aksi x inside/outside workspace (allow | ask | deny).
export function getProjectPolicy(projectId) {
  return request(`/projects/${encodeURIComponent(projectId)}/policy`);
}

export function saveProjectPolicy(projectId, { matrix }) {
  return request(`/projects/${encodeURIComponent(projectId)}/policy`, {
    method: "POST",
    body: JSON.stringify(matrix ? { matrix } : {}),
  });
}

// --- Project Settings -> Agents (PROJECT-LOCAL) ----------------------------
// System Prompt Agent & Consultant SETIAP project disimpan project-local di
// `<root>/.aether/settings/agent.json` dan `<root>/.aether/settings/consultant.json`.
// Ini BUKAN konfigurasi provider/model (yang tetap GLOBAL di `data/aether.db`).
// Dikelola dari Sidebar -> Projects -> Project Settings -> Agents.
export function getProjectAgentSettings(projectId) {
  return request(`/projects/${encodeURIComponent(projectId)}/agents`);
}

export function saveProjectAgentSettings(projectId, payload) {
  return request(`/projects/${encodeURIComponent(projectId)}/agents`, {
    method: "POST",
    body: JSON.stringify(payload || {}),
  });
}

export function getActiveProject() {
  return request("/active-project");
}

export function setActiveProject(projectId) {
  return request("/active-project", {
    method: "POST",
    body: JSON.stringify({ project_id: projectId }),
  });
}

export function closeActiveProject() {
  return request("/active-project", { method: "DELETE" });
}

// --- GitHub Backup (OPTIONAL per project) ----------------------------------
// Konfigurasi disimpan project-local di `<root>/.aether/github/`. Token TIDAK
// pernah dikembalikan backend (hanya `credential_set`). Checkpoint/history/
// recovery memakai Git history project (bukan DB checkpoint kedua).
export function getGithubConfig(projectId) {
  return request(`/projects/${encodeURIComponent(projectId)}/github`);
}

export function saveGithubConfig(projectId, payload) {
  return request(`/projects/${encodeURIComponent(projectId)}/github`, {
    method: "POST",
    body: JSON.stringify(payload || {}),
  });
}

export function testGithubConnection(projectId, payload = {}) {
  return request(`/projects/${encodeURIComponent(projectId)}/github/test`, {
    method: "POST",
    body: JSON.stringify(payload || {}),
  });
}

export function listGithubCheckpoints(projectId) {
  return request(`/projects/${encodeURIComponent(projectId)}/github/checkpoints`);
}

export function createGithubCheckpoint(projectId, description) {
  return request(`/projects/${encodeURIComponent(projectId)}/github/checkpoints`, {
    method: "POST",
    body: JSON.stringify({ description }),
  });
}

export function restoreGithubCheckpoint(projectId, commit, force = false) {
  return request(`/projects/${encodeURIComponent(projectId)}/github/restore`, {
    method: "POST",
    body: JSON.stringify({ commit, force }),
  });
}

// --- GitHub Backup: Commit History (pagination) -----------------------------
// GET /api/projects/<projectId>/github/commits?page=1&per_page=20
export function fetchBackupCommits(projectId, page = 1, perPage = 20) {
  const params = new URLSearchParams({ page: String(page), per_page: String(perPage) });
  return request(`/projects/${encodeURIComponent(projectId)}/github/commits?${params.toString()}`);
}

export function createTask(task, projectId = null, metadata = null, executionMode = null, images = null) {
  const body = { task };
  if (projectId) body.project_id = projectId;
  if (metadata) body.metadata = metadata;
  // execution_mode — Task 01: hanya parameter task (queue/parallel), belum
  // parallel execution. Default 'queue' di backend agar task lama kompatibel.
  const rawMode = executionMode || (metadata && metadata.execution_mode) || null;
  if (rawMode) body.execution_mode = String(rawMode).toLowerCase();
  // Attachment gambar (multimodal, ADDITIVE): daftar {data: base64,
  // mime_type, filename?}. Dikirim hanya bila ada; backend memvalidasi &
  // meneruskan image parts ke jalur Agent Task (sama seperti Consultant).
  if (images && images.length) body.images = images;
  return request("/tasks", { method: "POST", body: JSON.stringify(body) });
}

export function getTask(taskId) {
  return request(`/tasks/${encodeURIComponent(taskId)}`);
}

// --- Approval (ASK) --------------------------------------------------------
// Saat policy menahan sebuah action (mode ASK/require_approval), backend
// memancarkan `approval_requested` (SSE) DAN menyediakan endpoint berikut.
// Allow/Deny disampaikan lewat endpoint resolve (terikat ke task/session).
// Ini BUKAN sistem permission kedua: enforcement tetap di PermissionManager
// existing; UI hanya menyampaikan keputusan user.
export function listApprovals(taskId = null) {
  const qs = taskId ? `?task_id=${encodeURIComponent(taskId)}` : "";
  return request(`/tasks/approvals${qs}`);
}

export function resolveApproval(requestId, allow) {
  return request("/tasks/approvals/resolve", {
    method: "POST",
    body: JSON.stringify({ request_id: requestId, allow: Boolean(allow) }),
  });
}

// Minta penghentian task (cooperative cancellation: Agent loop berhenti di
// safe boundary lalu mencatat CANCELLED ke `.aether/log`).
export function cancelTask(taskId) {
  return request(`/tasks/${encodeURIComponent(taskId)}/cancel`, { method: "POST" });
}

// --- Arahan tambahan user ("Kirim Arahan") ---------------------------------
// Dikirim ke task yang SEDANG berjalan. TIDAK membuat task baru dan TIDAK
// memotong tool yang sedang berjalan: arahan disisipkan sebagai pesan user
// baru pada round LLM berikutnya. Backend menolak (409) bila task sudah
// selesai sehingga UI dapat menampilkan "Task sudah selesai".
export function sendTaskDirective(taskId, directive, images = null) {
  const body = { directive };
  if (images && images.length) body.images = images;
  return request(`/tasks/${encodeURIComponent(taskId)}/directive`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

// GET /api/tasks/<id>/directive/pending -> jumlah arahan yang masih menunggu
// round berikutnya (penanda kecil di panel task).
export function getPendingDirectives(taskId) {
  return request(`/tasks/${encodeURIComponent(taskId)}/directive/pending`);
}

// GET /api/tasks -> daftar task (history). Backend in-memory (#53).
export function listTasks(projectId = null) {
  const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return request(`/tasks${qs}`);
}

// --- Task Queue (TAMPILAN/kontrol UI antrian) ------------------------------
// Satu queue GLOBAL AETHER; sumber data = TaskRecord in-memory yang sama
// dengan GET /api/tasks. Ini BUKAN subsystem kedua.

// GET /api/tasks/queue -> antrian task aktif (pending/running/disabled).
export function listTaskQueue(projectId = null) {
  const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return request(`/tasks/queue${qs}`);
}

// POST /api/tasks/queue/<id>/disable -> tandai task jangan dieksekusi.
export function disableQueueTask(taskId) {
  return request(`/tasks/queue/${encodeURIComponent(taskId)}/disable`, {
    method: "POST",
  });
}

// POST /api/tasks/queue/<id>/enable -> kembalikan task ke pending.
export function enableQueueTask(taskId) {
  return request(`/tasks/queue/${encodeURIComponent(taskId)}/enable`, {
    method: "POST",
  });
}

// POST /api/tasks/queue/<id>/move -> geser posisi (direction: up|down).
export function moveQueueTask(taskId, direction) {
  return request(`/tasks/queue/${encodeURIComponent(taskId)}/move`, {
    method: "POST",
    body: JSON.stringify({ direction }),
  });
}

// POST /api/tasks/queue/<id>/remove -> hapus task non-running dari antrian.
export function removeQueueTask(taskId) {
  return request(`/tasks/queue/${encodeURIComponent(taskId)}/remove`, {
    method: "POST",
  });
}

// --- Task History / Activity / Report (membaca .aether/log/) ---------------
// Persistent source of truth = `.aether/log/`. Endpoint di bawah HANYA
// membaca log (read-only); tidak ada storage/subsystem kedua di frontend.

// GET /api/tasks/history -> daftar task dari persistent log (newest first).
export function listTaskHistory(projectId = null) {
  const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return request(`/tasks/history${qs}`);
}

// GET /api/tasks/history/<task_id> -> ringkasan satu task dari persistent log.
export function getTaskHistory(taskId, projectId = null) {
  const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return request(`/tasks/history/${encodeURIComponent(taskId)}${qs}`);
}

// GET /api/tasks/<task_id>/activity -> chronological activity (commentary,
// tool call, tool result, observation) dari persistent log.
export function getTaskActivity(taskId, projectId = null, eventTypes = null) {
  const params = new URLSearchParams();
  if (projectId) params.set("project_id", projectId);
  if (eventTypes && eventTypes.length) params.set("event_types", eventTypes.join(","));
  const qs = params.toString();
  return request(`/tasks/${encodeURIComponent(taskId)}/activity${qs ? `?${qs}` : ""}`);
}

// GET /api/tasks/<task_id>/report -> final Agent Report dari persistent log
// (task_completed.data.result, fallback task_finished.data.result).
export function getTaskReport(taskId, projectId = null) {
  const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return request(`/tasks/${encodeURIComponent(taskId)}/report${qs}`);
}

// --- Statistics (TASK 3/4) --------------------------------------------------
// GET /api/statics -> statistik penggunaan AETHER PER-PROJECT (token, aktivitas
// task, pemakaian provider/model). Agregasi dijalankan backend dari sumber
// project-local (.aether/log + .aether/consultant/usage.jsonl); frontend TIDAK
// melakukan scan filesystem / agregasi lintas-project.
//
// `projectId` WAJIB diisi bila tersedia agar statistik selalu milik project
// yang sedang dipilih (backend fallback ke active project bila kosong).
// Parameter lain bersifat opsional (kontrak = agent_ai.statics.aggregate).
export function getStatics({
  projectId = null,
  from = null,
  to = null,
  groupBy = null,
  activity = null,
  provider = null,
  model = null,
  status = null,
  sort = null,
  order = null,
  limit = null,
  offset = null,
} = {}) {
  const params = new URLSearchParams();
  if (projectId) params.set("project_id", projectId);
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  if (groupBy) params.set("group_by", groupBy);
  if (activity) params.set("activity", activity);
  if (provider) params.set("provider", provider);
  if (model) params.set("model", model);
  if (status) params.set("status", status);
  if (sort) params.set("sort", sort);
  if (order) params.set("order", order);
  if (limit != null) params.set("limit", String(limit));
  if (offset != null) params.set("offset", String(offset));
  const qs = params.toString();
  return request(`/statics${qs ? `?${qs}` : ""}`);
}

// GET /api/statics/export -> unduhan CSV/JSON Statics (TASK 6). Mengikuti
// project/periode/activity/group_by/sort/filter yang SAMA dengan
// `getStatics`. Backend mengekspor SELURUH task yang cocok filter (bukan hanya
// halaman pagination yang tampil) dan TIDAK memuat prompt/raw response/API key.
// Unduhan dilakukan lewat blob + anchor (tanpa mengubah hash/history browser).
export async function downloadStaticsExport({
  projectId = null,
  format = "json",
  from = null,
  to = null,
  groupBy = null,
  activity = null,
  provider = null,
  model = null,
  status = null,
  sort = null,
  order = null,
} = {}) {
  const params = new URLSearchParams();
  if (format) params.set("format", format);
  if (projectId) params.set("project_id", projectId);
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  if (groupBy) params.set("group_by", groupBy);
  if (activity) params.set("activity", activity);
  if (provider) params.set("provider", provider);
  if (model) params.set("model", model);
  if (status) params.set("status", status);
  if (sort) params.set("sort", sort);
  if (order) params.set("order", order);

  const resp = await fetch(`${BASE}/statics/export?${params.toString()}`, {
    credentials: "same-origin",
    headers: { ...sandboxHeaders() },
  });
  if (!resp.ok) {
    const text = await resp.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch {
      data = null;
    }
    const message = data?.error?.message || `HTTP ${resp.status}`;
    const err = new Error(message);
    err.status = resp.status;
    err.code = data?.error?.code;
    throw err;
  }
  const blob = await resp.blob();
  // Nama file dari header bila tersedia; fallback deterministik.
  let filename = `aether-statics.${format === "csv" ? "csv" : "json"}`;
  const disposition = resp.headers.get("Content-Disposition") || "";
  const match = /filename="?([^";]+)"?/i.exec(disposition);
  if (match && match[1]) filename = match[1];

  const url = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    anchor.style.display = "none";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  } finally {
    // Bebaskan object URL setelah unduhan dimulai.
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
  return { filename, size: blob.size };
}

// --- Consultant (AETHER reasoning layer) -----------------------------------
// POST /api/consultant/consult -> satu giliran konsultasi. Backend menjalankan
// reasoning/tool/boundary/bible memakai subsistem AETHER yang sudah ada.
// `mode` ("quick" | "investigate", default "quick") menentukan tool yang benar-
// benar tersedia bagi LLM. `images` (opsional) = daftar gambar multimodal
// ({data: base64, mime_type, filename?}). Response memuat reply, tool_events,
// task_proposal.
export function consult(
  message,
  {
    sessionId = null,
    providerInstanceId = null,
    modelId = null,
    projectId = null,
    mode = "quick",
    images = null,
  } = {}
) {
  const body = { message };
  if (sessionId) body.session_id = sessionId;
  if (providerInstanceId) body.provider_instance_id = providerInstanceId;
  if (modelId) body.model_id = modelId;
  if (projectId) body.project_id = projectId;
  if (mode) body.mode = mode;
  if (images && images.length) body.images = images;
  return request("/consultant/consult", { method: "POST", body: JSON.stringify(body) });
}

// Consultant session management: persistent transcripts.
export function listConsultantSessions(projectId = null) {
  const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return request(`/consultant/sessions${qs}`);
}

export function getConsultantSession(sessionId, projectId = null) {
  const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return request(`/consultant/sessions/${encodeURIComponent(sessionId)}${qs}`);
}

export function createConsultantSession({ projectId = null, title = null } = {}) {
  const body = {};
  if (projectId) body.project_id = projectId;
  if (title) body.title = title;
  return request("/consultant/sessions", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function renameConsultantSession(sessionId, title, projectId = null) {
  const body = { title };
  if (projectId) body.project_id = projectId;
  return request(`/consultant/sessions/${encodeURIComponent(sessionId)}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
}

export function deleteConsultantSession(sessionId, projectId = null) {
  const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return request(`/consultant/sessions/${encodeURIComponent(sessionId)}${qs}`, {
    method: "DELETE",
  });
}

// --- Extension Management (Task 07) - generic management API (thin over ExtensionManager) ---
export function listExtensions() {
  return request("/extensions");
}
export function getExtension(extensionId) {
  return request(`/extensions/${encodeURIComponent(extensionId)}`);
}
export function installExtension(repositoryUrl, ref = null) {
  const body = { repository_url: repositoryUrl };
  if (ref) body.ref = ref;
  return request("/extensions/install", { method: "POST", body: JSON.stringify(body) });
}
export function enableExtension(extensionId) {
  return request(`/extensions/${encodeURIComponent(extensionId)}/enable`, { method: "POST" });
}
export function disableExtension(extensionId) {
  return request(`/extensions/${encodeURIComponent(extensionId)}/disable`, { method: "POST" });
}
export function updateExtension(extensionId, repositoryUrl = null, ref = null) {
  const body = {};
  if (repositoryUrl) body.repository_url = repositoryUrl;
  if (ref) body.ref = ref;
  return request(`/extensions/${encodeURIComponent(extensionId)}/update`, { method: "POST", body: JSON.stringify(body) });
}
export function uninstallExtension(extensionId) {
  return request(`/extensions/${encodeURIComponent(extensionId)}`, { method: "DELETE" });
}

// --- Extension UI System (Task 05) - generic contract -----------------------
// UI contributions: daftar UI capability extension (form/table/chart/modal/...)
// Config form schema: declarative schema untuk form config (secret-safe)
// Result resolution: generic renderer resolution untuk structured result
export function listExtensionUI({ extensionId = null, type = null, enabledOnly = true } = {}) {
  const params = new URLSearchParams();
  if (extensionId) params.set("extension_id", extensionId);
  if (type) params.set("type", type);
  if (!enabledOnly) params.set("enabled_only", "0");
  const qs = params.toString();
  return request(`/extensions/ui${qs ? `?${qs}` : ""}`);
}

export function getExtensionConfigSchema(extensionId, projectId = null) {
  const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return request(`/extensions/config/${encodeURIComponent(extensionId)}${qs}`);
}

export function getExtensionConfigValue(extensionId, key) {
  return request(`/extensions/config/${encodeURIComponent(extensionId)}/${encodeURIComponent(key)}`);
}

export function setExtensionConfigValue(extensionId, key, value, opts = {}) {
  const body = { value };
  if (opts.scope) body.scope = opts.scope;
  if (opts.projectId) body.project_id = opts.projectId;
  return request(`/extensions/config/${encodeURIComponent(extensionId)}/${encodeURIComponent(key)}`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function resolveExtensionResult(payload) {
  return request("/extensions/result", {
    method: "POST",
    body: JSON.stringify(payload || {}),
  });
}

// --- #51 SSE ---------------------------------------------------------------
// Membuka EventSource ke /api/events (opsional filter session_id/task_id).
// Mengembalikan EventSource agar pemanggil dapat menutupnya (disconnect).
export function openEventStream({ sessionId = null, taskId = null, onEvent } = {}) {
  const params = new URLSearchParams();
  if (sessionId) params.set("session_id", sessionId);
  if (taskId) params.set("task_id", taskId);
  // Identitas sandbox (TAHAP 1): EventSource TIDAK bisa mengirim header custom,
  // jadi tab ID dikirim lewat query parameter `?tab_id=...`. Cookie identitas
  // browser dikirim otomatis oleh browser (same-origin, default EventSource).
  const tabQs = sandboxQuery();
  if (tabQs) {
    const tabParams = new URLSearchParams(tabQs);
    tabParams.forEach((value, key) => params.set(key, value));
  }
  const qs = params.toString();
  const url = `${BASE}/events${qs ? `?${qs}` : ""}`;

  const source = new EventSource(url);
  // Named SSE events must use addEventListener; `onmessage` only receives
  // unnamed frames and is intentionally not registered here.
  const KNOWN_EVENTS = [
    "task_created", "task_queued", "task_started", "phase_changed",
    "agent_commentary", "tool_called", "tool_completed", "observation_received",
    "provider_request", "provider_response", "validation_started",
    "validation_completed", "recovery_started", "recovery_completed",
    "change_detected", "approval_requested", "approval_resolved",
    "user_directive_sent", "user_directive_injected",
    "task_completed", "task_failed", "task_cancelled",
  ];

  const handle = (evt) => {
    let payload = null;
    try {
      payload = JSON.parse(evt.data);
    } catch {
      payload = { raw: evt.data };
    }
    // evt.type akan berisi nama event (mis. "tool_called") untuk event bernama,
    // atau "message" untuk event tanpa nama (fallback). Payload sudah lengkap.
    if (onEvent) onEvent(payload);
  };

  KNOWN_EVENTS.forEach((name) => source.addEventListener(name, handle));
  // Fallback hanya untuk frame SSE tanpa `event:`; named frames tidak memicu
  // onmessage, sehingga setiap event bernama diproses tepat satu kali.
  source.onmessage = handle;

  return source;
}
