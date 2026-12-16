# Fix backend 500 — `GatewayService.get_task_history`

Tanggal verifikasi: 2026-12-17 (sesi agent di workspace `J:\AETHER_DI_EDIT\aether-agent`).

---

## 1. Akar masalah

**Bukan nama fungsi yang salah.** Nama yang dipanggil view SUDAH benar; yang hilang adalah
**baris `def`** dari method itu di source yang ter-publish, sehingga docstring + body-nya
tertinggal sebagai *dead code* di dalam method lain dan class `GatewayService` tidak pernah
punya atribut tersebut.

| Hal | Nilai | Bukti |
|---|---|---|
| Fungsi yang dipanggil views | `service.get_task_history(task_id, project_id=project_id)` | `web/django_app/api/views.py:732` (fungsi `task_history_detail`, deklarasi di `views.py:726`) |
| Fungsi yang benar-benar ADA di `GatewayService` (sebelum fix) | `list_task_history` (`services.py:2658-2717`), `get_task_activity` (`services.py:3005-3034`), `get_task_report` (`services.py:3039-3067`) | `ast` scan `GatewayService`: `get_task_history` → **False** |
| Kenapa bisa beda | Baris `def get_task_history(self, task_id: str, project_id: Optional[str] = None) -> Dict[str, Any]:` **hilang**; docstring + body tetap ada sesudah `return rows` milik `_trend_rows`, jadi jadi dead code | `git show HEAD:web/django_app/api/services.py` baris **2966-2998** (return rows di 2966, docstring mulai 2968, body `self._validate_task_project_ownership(...)` lalu `return info` di 2998); `ast` scan tetap menemukan `get_task_history` → **False** |

Konsekuensi: `AttributeError: 'GatewayService' object has no attribute 'get_task_history'`
→ decorator `_handle` (`views.py:67-78`) hanya memetakan `GatewayError`/pesan "not found",
AttributeError di-`raise` ulang → Django 500. `GET /api/tasks/.../report`,
`.../activity`, dan `/api/tasks/history` (list) tetap 200 karena ketiganya manggil method
yang ada (`get_task_report`, `get_task_activity`, `list_task_history`).

Di **salinan live yang sedang jalan** (`J:\Agent_Ai`) cacat ini masih ada:
`ast` scan `J:\Agent_Ai\web\django_app\api\services.py` → `get_task_history` **False**
(3851 baris, dead block di **2966-2998**). Lihat "Catatan deploy" di bawah.

### Bukti sebelum (500 + AttributeError)

- `GET /api/tasks/history/56983455188546159b4a1ef003eb9cc4?project_id=dc718c6b1d3241f7a437e7c93d867f87`
  → **HTTP 500** (direproduksi ulang via `curl.exe` sebelum perubahan apa pun).
- Isi response (Django debug page) tersimpan di:
  - `docs/evidence/before-500-attributeerror.txt`
  - `docs/evidence/before-500-raw-debug-page.html` (response mentah)
- Kutipan bukti:
  - `AttributeError: 'GatewayService' object has no attribute 'get_task_history'`
  - Traceback: `J:\Agent_Ai\web\django_app\api\views.py, line 732, in task_history_detail`
    → `return _json_response(service.get_task_history(task_id, project_id=project_id))`
  - Frame: `J:\Agent_Ai\web\django_app\api\views.py, line 67, in wrapper`

---

## 2. Apa yang diubah

### `web/django_app/api/services.py` — baris 2968-2969 (method `GatewayService.get_task_history`, 2969-3000)

Satu-satunya perubahan kode produksi (git diff = 1 file, **2 baris ditambah**, 0 dihapus):

```python
    # FIX: history-500 — expose the existing persistent-log reader used by report/activity.
    def get_task_history(self, task_id: str, project_id: Optional[str] = None) -> Dict[str, Any]:
```

- Body method **tidak diubah** (docstring + isi sudah ada di file, 2969-3000).
- Sumber data = **sumber yang sama dengan report/activity**: `_validate_task_project_ownership`
  → `_reader_for_task` → `TaskLogReader.get_task_info()` → `.aether/log/<task_id>.log`
  (urutannya identik dengan `get_task_activity` 3005-3034 dan `get_task_report` 3039-3067).
- **Tidak** ada fungsi duplikat (`ast`: jumlah `get_task_history` di `GatewayService` = **1**).
- **Tidak** ada perubahan format `.aether/log`, tidak ada log dihapus/ditulis.
  Bukti: `task_log_unchanged: true` (ukuran 426925 B + mtime sama sebelum/sesudah seluruh
  proses verifikasi) pada `docs/evidence/history-500-verification.json`.
- **Task tidak ditemukan** → `NotFoundError("Task '<id>' tidak ditemukan di log.")`
  (`services.py:80-85`, `status_code = 404`, `code = "not_found"`) yang dipetakan decorator
  `_handle` (`views.py:68-69`) jadi JSON 404 — bukan 500 AttributeError.

### `web/django_app/api/views.py`

**Tidak diubah.** Baris 732 sudah memanggil nama yang benar (`get_task_history`), dan
`views.py:721` memang memakai `list_task_history` untuk endpoint list. Tidak ada duplikasi
method di service; yang diperbaiki hanya baris `def` yang hilang.

### File pendukung (bukan kode produksi)

- `scripts/check_history_500.py` — verifier enduring (server workspace + curl + Playwright +
  audit log Django + audit SSE), menulis bukti ke `docs/evidence/`. Jalankan:
  `python scripts/check_history_500.py`.
- `docs/evidence/*` — seluruh bukti mentah (JSON + screenshot + log server).
- `data/aether.db` — sempat berubah karena verifikasi (set/restore active project);
  sudah dikembalikan lewat `git checkout -- data/aether.db`; isi `app_state` sekarang
  `active_project_id = 49ee3a771624499e91048ced1f9d91e2` (nilai asal).

---

## 3. Bukti sesudah

Diuji pada server yang menjalankan **source workspace ini** (`manage.py runserver 127.0.0.1:8480`,
`cwd=web/django_app`) — bukan mock. Ringkasan mentah: `docs/evidence/history-500-verification.json`.

### 3.1 curl

| Request | Status | Bukti |
|---|---|---|
| `GET /api/tasks/history/56983455188546159b4a1ef003eb9cc4?project_id=dc718c6b…` | **200** (body 4888 B: `status: "completed"`, `task`, `first/last_timestamp`) | `curl.history_detail_task`, log server `[17/Dec/2026 01:03:18] "GET /api/tasks/history/56983455188546159b4a1ef003eb9cc4…" 200 4902` |
| `GET /api/tasks/history/deadbeef…?project_id=dc718c6b…` (task tidak ada) | **404** `{"error": {"code": "not_found", "message": "Task 'deadbeefdeadbeefdeadbeefdeadbeef' tidak ditemukan di log."}}` | `curl.history_detail_unknown` |
| `GET /api/tasks/history?project_id=dc718c6b…` | **200** (87502 B) | `curl.history_list` |
| `GET /api/tasks/5698345…/activity` | **200** (426806 B) | `curl.activity` |
| `GET /api/tasks/5698345…/report` | **200** (2699 B) | `curl.report` |

### 3.2 Playwright (Chromium 153, alur nyata di browser)

Alur: buka `http://127.0.0.1:8480/` → **Open Project** (workspace AETHER) → **Tasks** →
tab **History** → klik baris task → buka **Report**.

- **HISTORY terbuka**: 17 baris (`playwright.history_rows_total = 17`),
  screenshot `docs/evidence/03-history-list.png`.
- **Klik baris task lama → detail 200**: `playwright.history_detail_call.status = 200`,
  URL `…/api/tasks/history/56983455188546159b4a1ef003eb9cc4?project_id=dc718c6b…`
  (tidak ada lagi 500).
- **(a) Agent Activity tidak kosong setelah task selesai**:
  - Task yang dilaporkan (910 event, window 500 terakhir = 410 `change_detected` + 90 event
    lain): tampil **30 baris** setelah tombol `Load older (410)` diklik
    (`task_activity_rows_no_load_older = 0` → `task_activity_rows_after_load_older = 30`),
    isi: `Policy: Balanced`, `Mode: Balanced`, dst.
    Screenshot `docs/evidence/04-history-task-opened.png` (panel `aether — agent activity`
    berisi log lengkap task: Planning→Inspecting→Editing→Running→Validating→Completed,
    27 tool calls, 470.65K tokens, plus isi laporan).
  - Task selesai lain (`0aab1bbe…`, window-nya berisi event renderable): **54 baris langsung
    tampil tanpa klik tambahan** (`renderable_activity_rows = 54`), contoh baris
    `Reading source — web/frontend/src/App.vue — ✓ completed`;
    screenshot `docs/evidence/05-completed-task-activity.png`.
  - Catatan (perilaku lama, BUKAN akibat fix ini): timeline tidak merender `change_detected`
    (`AgentActivity.vue` hanya merender task_started/commentary/tool_called/tool_completed/
    observation/task_completed…) dan hanya 500 event terakhir yang dirender
    (`useAgentActivity.js:147-157`, tombol "Load older"). Karena itu task dengan 707
    `change_detected` di ekor log tampak kosong sampai "Load older" diklik.
- **(b) Log + laporan muncul**: modal `Agent Report` terbuka dengan task id
  `56983455188546159b4a1ef003eb9cc4`, status `Completed`, panjang teks 2374 char
  (`report_modal_open = true`), screenshot `docs/evidence/06-history-report.png`
  (isi: "Ringkasan pekerjaan / 1. Perubahan source / File: Extension/Unity3dCoder/tools/ui_build_save_tools.py …").
- **(d) Log Django bersih**: `docs/evidence/django-server.log` (51 baris) —
  `" 500 "` = **0 baris**, `AttributeError` = **0**, `Traceback` = **0**;
  semua request `/api/tasks/history…` tercatat **200** (dan satu **404** untuk task uji yang
  memang tidak ada).
- **(e) Tidak ada SSE task lama yang masih terbuka**: `playwright.open_sse_task_scoped = []`;
  satu-satunya SSE yang hidup = stream global `http://127.0.0.1:8480/api/events`
  (`open_sse_global`). Response 5xx di Network: `api_5xx = []`.

### 3.3 (c) Changes vs `git status --short` — **PARTIAL (dicatat, bukan akibat fix)**

Bukti: `docs/evidence/changes-vs-git-status.json` + `docs/evidence/07-live-changes-vs-git-status.png`.

- Panel Changes untuk task sesi berjalan menampilkan **4 file**, dan keempatnya
  **cocok 1:1** dengan entri `git status --short` untuk path yang disentuh task itu
  (`.tmp_run_server.py`, `.tmp_verify_history_500.py`, `.tmp_debug_click.py`,
  `.tmp_check_changes_parity.py`) — tidak ada path di Changes yang tidak ada di git.
- Angka total **tidak identik**: `git status --short` saat itu 16 entri, karena memuat juga
  `data/aether.db` (state runtime Aether) dan `docs/evidence/*` + `docs/fix-history-500.md`
  (artefak verifikasi ini), yang bukan perubahan source milik task. Panel Changes memang
  direkonstruksi dari event `change_detected` milik task (`useChanges.loadChangesFromEvents`).
  → kriteria "jumlahnya sama" **tidak terpenuhi secara literal**; kesamaan berlaku untuk
  himpunan path milik task.
- **`.env` tidak masuk Changes**: `env_in_changes = false` (0 dari 4 baris), dan `.env`
  memang gitignored: `git check-ignore -v .env` → `.gitignore:2:.env	.env`
  (`env_in_git_status = false`). Di File Explorer `.env` terlihat, tetapi tidak pernah masuk panel Changes.

### 3.4 Catatan terbuka (di luar scope fix ini, tidak menghalangi)

1. Console browser masih mencatat 1 error Vue:
   `TypeError: undefined is not iterable (cannot read property Symbol(Symbol.iterator))`
   (`playwright.console_errors[0]`, bundle `assets/index-NGg2Fxd6.js`). Tidak terkait endpoint
   history (semua response 200 & UI berfungsi). Belum ditelusuri.
2. Perilaku "Agent Activity kosong sampai Load older" untuk task dengan >500 `change_detected`
   di ekor log — perilaku lama (window MAX_ACTIVITY), belum diubah.

### 3.5 Catatan deploy (WAJIB agar server user sembuh)

Server yang Anda pakai berjalan dari **salinan lain**: PID 5320
(`C:\ProgramData\miniconda3\python.exe manage.py runserver 127.0.0.1:8478`,
`cwd = J:\Agent_Ai`, dijalankan `scripts/install_aether.py --root J:\Agent_Ai`).
Salinan itu **masih mengandung dead block** (`get_task_history` tidak ada; baris 2966-2998),
jadi di sana 500 masih akan muncul sampai file disamakan. Langkah:

1. Terapkan perubahan yang sama di `J:\Agent_Ai\web\django_app\api\services.py`
   (tambahkan baris `def get_task_history(...)` + komentar FIX di atas baris 2968, seperti
   diff di bagian 2), atau deploy commit dari repo ini.
2. **Restart** proses `runserver` di 8478 (source Python tidak di-reload otomatis pada
   salinan yang sedang jalan; instance tersebut dites `--noreload`-less tetapi worker-nya
   sudah memuat modul lama).

---

## 4. Verifikasi yang dijalankan (dan yang TIDAK)

- Dijalankan: `python scripts/check_history_500.py` (server + curl + Playwright + audit),
  `python .tmp_check_changes_parity.py` (paritas Changes vs git status, sekarang sudah dihapus
  setelah bukti disimpan), `ast` scan `GatewayService` (workspace + salinan live),
  `git show HEAD:...` untuk membuktikan baris `def` hilang, `git status --short`,
  `git check-ignore -v .env`.
- **Tidak** dijalankan: full test suite / `python -m pytest tests -q` (dilarang pada instruksi).

---

## 5. Verdict

**VERDICT: SEMBUH** — untuk cacat yang dilaporkan (`500 AttributeError get_task_history`):
`GET /api/tasks/history/<task_id>?project_id=…` kini **200** (curl + Playwright), task tak
dikenal **404 JSON**, `.aether/log` tidak berubah, log Django bebas 500/AttributeError,
tidak ada SSE task lama yang menggantung, HISTORY + log + Agent Report bisa dibuka dari task
lama (bukti: `docs/evidence/history-500-verification.json`, `docs/evidence/django-server.log`,
screenshot `03`-`06`).

Syarat (c) "jumlah Changes = jumlah baris `git status --short`" dicatat **PARTIAL**
(lihat 3.3: cocok 1:1 untuk path milik task, total tidak identik karena git status memuat
state runtime + artefak verifikasi; `.env` terbukti tidak pernah masuk Changes).
Catatan deploy (3.5) harus dilakukan agar server di `J:\Agent_Ai` (port 8478) ikut sembuh.
