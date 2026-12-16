# Fix: Workbench ke-reset + log & laporan hilang setelah task selesai (`fix: hang-reset`)

Lingkup: **FRONTEND ONLY** (`web/frontend/**`).
Tidak ada perubahan backend, format `.aether/log`, atau penghapusan log apa pun.
Backup `App.vue` sebelum diedit: `docs/backup/App.vue.bak-hang-reset`.

---

## 1. Akar masalah (dengan bukti)

1. `adoptRunningTask()` memanggil `resetWorkspace()` **tanpa parameter** → `useAgentActivity.resetWorkspace()` menghapus
   `historyEvents` + `currentReport` (kondisi awal: `useAgentActivity.js` baris ~472-498 sebelum fix).
2. `adoptRunningTask()` hanya menolak `taskId === task.id`; tidak menolak task **terminal**. Sementara itu
   `refreshRunningTask()` menganggap item `/api/tasks/queue` yang `queue_state`-nya menempati slot sebagai "running"
   (status lifecycle `status` dan `queue_state` memang FIELD TERPISAH — `web/django_app/api/services.py:140` dan `:160`,
   keduanya dikirim `TaskRecord.to_dict()` di `services.py:178-183`). Jadi task yang baru selesai bisa terbaca "running (stale)".
3. `reloadLastTaskLog()` menulis `historyEvents` / `currentReport` **tanpa memeriksa apakah tampilan sudah berpindah**
   → hasil fetch async bisa menimpa/menghapus state tampilan yang baru (race reload vs reset).
4. `historyEvents` (persistent log) **tidak** dibatasi `MAX_ACTIVITY`; hanya feed live (`events`) yang dibatasi
   → task panjang (mis. 51 round / 89 tool call, > 500 event) merender seluruh log.
5. `renderMarkdown()` report penuh dipanggil di dalam `timeline` computed (dipanggil ulang tiap ada event baru), dan
   `JSON.parse` konten observation dilakukan berulang (measure + isRepeatContent + repeats).
6. `watch(timeline, scrollToLatest)` memaksa scroll + layout tiap event baru (argumen watch terbaca sebagai `force`).
7. EventSource **task-scoped** tidak ditutup saat task terminal; `QueuePanel` polling `setInterval(load, 5000)` selalu hidup.

---

## 2. Perubahan (file · fungsi · baris)

### 2.1 Cegah self-adopt (poin 1)

**`web/frontend/src/composables/useTaskQueue.js`**
- `:3-8` import `isTerminalTaskStatus` dari `taskView.js`.
- `refreshRunningTask()` `:85-95` — item antrian yang `status` lifecycle-nya sudah terminal TIDAK dianggap running
  (menutup sumber self-adopt saat respons queue stale).
- `refreshRunningTask()` `:108-121` — memanggil `adoptRunningTask(..., running.status || running.queue_state || "")` sehingga
  status task tujuan diketahui untuk guard.
- `adoptRunningTask(taskId, text, executionMode, adoptStatus)` `:138-188`:
  - `:142-149` **guard self-adopt** → `console.log("[adopt] skip self-adopt <taskId> ...")` + `return false` (tidak reset).
  - `:152-158` **guard task tujuan terminal** → `console.log("[adopt] skip terminal task ...")`.
  - `:161-168` **guard task yang ditampilkan sudah terminal** → tidak auto-switch (menunggu aksi user).
  - `:178` `resetWorkspace({ taskId, reason: "adopt" })` (task tujuan diteruskan, bukan reset buta).

**`web/frontend/src/taskView.js`**
- `:21-30` helper murni baru `isTerminalTaskStatus(status)` (completed/failed/cancelled/canceled). Helper lama
  (`isViewedTaskRunning`, `shouldAdoptSubmittedTask`, `shouldFollowStartedTask`) TIDAK diubah.

### 2.2 Race reload vs reset (poin 2)

**`web/frontend/src/composables/useAgentActivity.js`**
- `:102-117` state baru: `currentViewTaskId`, `loadGeneration`, `lastCompletedHistory`, `lastCompletedReport`,
  `historyEventsFull`.
- `:538-563` `beginView()`, `bumpLoadGeneration()`, `isCurrentGeneration(gen, taskId)`.
- `:566-573` `saveCurrentViewSnapshot()`, `:576-594` `restoreViewSnapshot()`.
- `:597-651` `resetWorkspace(options)`:
  - `:604-615` snapshot tampilan terakhir disimpan ke `sessionStorage` + `lastCompletedHistory` / `lastCompletedReport`
    **sebelum** menghapus apa pun;
  - `:616-638` bila `options.taskId` **sama** dengan task yang datanya sedang ditampilkan → `historyEvents` + report
    TIDAK dihapus (`[reset] keep log+report task <id> (task sama, tidak direset)`), hanya state live yang direset;
  - `:640-651` reset untuk task BERBEDA melepas log/report + menaikkan `loadGeneration` dan mengeset `currentViewTaskId`.
- `:522-528` `reloadLastTaskFromLog()` menyetel `currentViewTaskId` bila belum menunjuk task yang direload.
- `:656-689` ekspor API baru (`setHistoryEvents`, `historyOlderCount`, `loadOlderHistory`, `currentViewTaskId`,
  `loadGeneration`, `beginView`, `bumpLoadGeneration`, `isCurrentGeneration`, `lastCompletedHistory`,
  `lastCompletedReport`, `saveCurrentViewSnapshot`, `restoreViewSnapshot`).

**`web/frontend/src/composables/useTaskLifecycle.js`**
- `:38-48` destructure API activity baru (`setHistoryEvents`, `beginView`, `bumpLoadGeneration`,
  `isCurrentGeneration`, `saveCurrentViewSnapshot`).
- `:128-131` `submitTask()` → `resetWorkspace({ taskId: record.task_id, reason: "submit" })`.
- `openHistoryTask()` `:220-274` — `beginView(taskId)` (`:224`) dan pemeriksaan generasi sebelum menulis
  history (`:228-231`, `:241-246`) maupun report (`:259-266`); memakai `setHistoryEvents` (`:246`) sehingga
  history yang dirender dibatasi 500 terakhir; snapshot disimpan (`:270`).
- `reloadLastTaskLog(taskId)` `:282-320` — `const gen = bumpLoadGeneration()` (`:287`); hasil fetch log dibuang bila
  generasi berubah (`:292-294`, log `[reload] discard stale log <id>`), hasil fetch report dibuang
  (`:308-311`, `[reload] discard stale report <id>`); menulis lewat `setHistoryEvents` (`:298`); snapshot (`:319`).
- `setReport(text)` `:341-348` (+ ekspor `:367`) untuk restore snapshot.

**`web/frontend/src/composables/useWorkspace.js`** — tidak diubah; `closeProject()` memanggil `resetWorkspace()`
tanpa argumen → jalur reset penuh + snapshot (lihat `useAgentActivity.js:604-615`).

### 2.3 Snapshot tampilan (poin 3)

**`web/frontend/src/viewSnapshot.js`** (file BARU, helper murni tanpa Vue/DOM)
- `:1-12` dokumentasi + konstanta `VIEW_SNAPSHOT_KEY`, `MAX_VIEW_EVENTS = 500`.
- `:14-17` `limitEvents(list, max)` → ambil `max` event TERAKHIR.
- `:19-30` `snapshotStorage()` (aman untuk Node/SSR).
- `:32-49` `saveViewSnapshot({ taskId, historyEvents, report })`.
- `:52-68` `loadViewSnapshot()`.
- `:70-79` `clearViewSnapshot()`.

**`web/frontend/src/App.vue`** (backup: `docs/backup/App.vue.bak-hang-reset`)
- `:326-336` `onMounted` → `await queue.refreshRunningTask()`, lalu **bila `!queue.isRunning() && !task.id`**
  memanggil `activity.restoreViewSnapshot()` (log `[snapshot] tampilkan snapshot terakhir ...`) → workbench tidak kosong.
- `:152-154` `resetWorkspace: (options) => activity.resetWorkspace(options)`.
- `:179-184` DI tambahan ke `useAgentActivity`: `getReport`, `setReport`, `closeTaskStream`.
- `:406-409` destructure `historyOlderCount`, `loadOlderHistory`.
- `:813-820` template: `<AgentActivity ... :has-older="historyOlderCount > 0" :older-count="historyOlderCount" @load-older="loadOlderHistory" />`.

### 2.4 Render log besar (poin 4)

**`web/frontend/src/composables/useAgentActivity.js`**
- `:149-172` `setHistoryEvents(list)` (batas `MAX_ACTIVITY = 500` juga untuk `historyEvents`; daftar penuh di
  `historyEventsFull`), `historyOlderCount` (computed), `loadOlderHistory(step = 500)`.
- `:319-323` feed live untuk task aktif melepas `historyEvents` sekaligus `historyEventsFull`.

**`web/frontend/src/components/AgentActivity.vue`**
- `:41-46` props `hasOlder` / `olderCount`, `defineEmits(["load-older"])`.
- `:49-66` `stickToBottom`, `onScroll()`, `scrollToLatest(force = false)` → scroll hanya bila user di posisi paling bawah.
- `:142-165` `asObject()` memakai `parsedObjectCache` (Map ber-batas 1000) → satu `JSON.parse` dipakai ulang oleh
  `measure()`, `isRepeatContent()`, `rawPreview()`, dan `repeats`.
- `:169-181` `reportHtmlFor(text)` + `reportHtmlCache` (maks 8 teks) → `renderMarkdown` report penuh dirender SEKALI per teks.
- `:436-437` `describeEvent` case `task_completed` memakai `reportHtmlFor(report)`.
- `:648-656` `watch(timeline, () => scrollToLatest(), { flush: "post" })` (argumen watch tidak lagi jadi `force`).
- `:670` root elemen `@scroll.passive="onScroll"`.
- `:678-686` tombol **Load older** (`@click="emit('load-older')"`).
- **`web/frontend/src/styles.css:3181-3198`** style `.act-older` / `.act-older-btn`.

### 2.5 SSE + polling (poin 5)

**`web/frontend/src/composables/useEventStream.js`**
- `:21-26` penanda `taskStreamTerminal` / `taskStreamTaskId`.
- `:31-33` `connectStream()` reset penanda untuk stream/task baru.
- `:54-61` **guard `source.onerror`** → bila task stream sudah terminal: `close()` permanen (tidak reconnect tanpa batas).
- `:70-79` `closeTaskStream(taskId)` → menutup HANYA stream task-scoped (`[sse] close task-scoped stream ...`),
  `queueSource` global tetap hidup (`:36-44`, tidak disentuh).
- `:81-86` `ensureStream()` tidak membuka ulang task-scoped stream untuk task terminal.
- `:91` `closeTaskStream` diekspor.

**`web/frontend/src/composables/useAgentActivity.js`**
- `:531-537` `closeTerminalTaskStream(taskId)` (DI `closeTaskStream`, guard `typeof`).
- `:461` (`task_completed`), `:483` (`task_failed`), `:505` (`task_cancelled`) menutup EventSource task-scoped.

**`web/frontend/src/components/QueuePanel.vue`**
- `:140-143` di dalam `load()`: `syncPolling()` setelah `tasks` diperbarui.
- `:263-293` `POLL_MS = 5000` + `syncPolling()`: interval `setInterval(load, 5000)` **hanya** hidup bila antrian berisi
  task; dimatikan (`clearInterval`) saat antrian kosong dan dinyalakan lagi saat ada task baru
  (dipicu `load()` berikutnya / `refreshKey` / `projectId` / event queue SSE).

---

## 3. Verifikasi skenario a–e

Harness terarah: **`web/frontend/src/hangReset.test.mjs`** (baru).
Ia memakai komposabel ASLI (`useTaskQueue`, `useAgentActivity`, `useTaskLifecycle`, `useEventStream`, `useChanges`)
dengan `api.js` + `EventSource` di-mock (loader hook), dan `sessionStorage` minimal. **Bukan** test suite penuh.

```
> node web/frontend/src/hangReset.test.mjs
[sse] close task-scoped stream task-a
[adopt] skip self-adopt task-a (sudah ditampilkan)
[reset] keep log+report task task-a (task sama, tidak direset)
PASS (a): Task A selesai tanpa Task B -> log + laporan tetap tampil
PASS (3): mount dengan snapshot -> workbench tidak kosong
[sse] close task-scoped stream task-a
[adopt] skip auto-switch ke task-b: task tampil task-a sudah terminal (completed)
[adopt] skip terminal task task-c (status=completed)
PASS (b): Task A selesai + Task B -> tetap Task A sampai user buka Task B
PASS (c): buka ulang Task A dari HISTORY -> log + laporan muncul lagi
PASS (d): log 1200 event -> render dibatasi 500 terakhir + Load older
[reload] discard stale log task-a (generation berubah)
[reload] discard stale report task-a (generation berubah)
PASS (race): hasil reload yang basi dibuang setelah pindah task

=== ALL hang-reset (a-e) VERIFICATION PASSED ===
```

Rincian per skenario:

| Skenario | Yang dibuktikan | Bukti |
|---|---|---|
| **a. Task A selesai tanpa Task B** | `task_completed` → log + report Task A dimuat; respons `/api/tasks/queue` **stale** (masih `queue_state="running"`, baik dengan `status="completed"` maupun `status="running"`) TIDAK me-reset; self-adopt eksplisit ditolak; `resetWorkspace({taskId: task-a})` mempertahankan log+report; reset untuk task lain melepas state TAPI menyimpan `lastCompletedReport`/`lastCompletedHistory` | test `PASS (a)`; guard `useTaskQueue.js:142-168`, `useAgentActivity.js:616-638` |
| **b. Task A selesai + Task B** | event `task_started` Task B dan `refreshRunningTask` TIDAK memindahkan tampilan; `adoptRunningTask("task-b", ..., "running")` → `false` (guard task terminal), `adoptRunningTask("task-c", ..., "completed")` → `false`; tampilan baru berganti setelah `openHistoryTask("task-b")` (aksi user) | test `PASS (b)`; guard `useTaskQueue.js:152-168` |
| **c. Buka ulang Task A dari HISTORY** | `openHistoryTask("task-a")` memulihkan `historyEvents` (3 event) + `currentReport = REPORT-task-a` | test `PASS (c)`; `useTaskLifecycle.js:220-274` |
| **d. Task 1200 event** | `historyEvents` = **500** event TERAKHIR (event ke-1200 = `f1199.js`), `activityEvents` = 500, `historyOlderCount = 700`; `loadOlderHistory()` → 1000 → 1200 lalu `olderCount = 0`; tombol "Load older" dirender (`AgentActivity.vue:678-686`) | test `PASS (d)`; `useAgentActivity.js:149-172` |
| **e. SSE lama tidak terbuka** | `task_completed` menutup event source **task-scoped** (objek `EventSource` mock `.closed === true`, `[sse] close task-scoped stream task-a`), stream **global** tetap hidup (`.closed === false`), `ensureStream()` tidak membuka ulang task-scoped stream, dan `onerror` telat tidak menutup dua kali (`closeCount === 1`) | test `PASS (a)` bagian (E) + `(e)`; `useEventStream.js:54-86` |
| tambahan (poin 2) | race: reload Task A dimulai, lalu tampilan pindah (`beginView("task-b")`) → log + report basi DIBUANG (`[reload] discard stale ...`), state task B tidak tertimpa | test `PASS (race)`; `useTaskLifecycle.js:282-320` |
| tambahan (poin 3) | mount dengan snapshot → `restoreViewSnapshot()` mengisi `task.id`, `historyEvents`, `currentReport` (workbench tidak kosong) | test `PASS (3)`; `useAgentActivity.js:576-594`, `App.vue:326-336` |

### Test/check yang dijalankan (hanya yang relevan dengan perubahan)

| Perintah | Hasil |
|---|---|
| `node web/frontend/src/hangReset.test.mjs` (baru, khusus fix ini) | PASS (a, b, c, d, e, race, snapshot) |
| `node web/frontend/src/activityProvenance.test.mjs` (memakai `useAgentActivity` asli) | ALL PASS |
| `node web/frontend/src/changesPanelFlow.test.mjs` (memakai `useAgentActivity` + `useChanges` asli) | ALL PASS |
| `node web/frontend/src/taskView.test.mjs` (helper `taskView.js`) | OK |
| `python scripts/check_queue_view_follows_running.py` (satu file check; wiring App.vue + komposabel + premis backend) | `[1][2][3] OK` |
| `npm run build` (web/frontend, kompilasi template Vue + bundle) | `✓ built in 18.60s`, tanpa error |

`check_activity_history.py` dan `check_final_report.py` **tidak** dijalankan (keduanya menjalankan task AETHER nyata /
SSR build — berat, di luar lingkup). Assertion statisnya atas `AgentActivity.vue` diverifikasi manual:
`reportText`, `copyReport`, `navigator.clipboard.writeText(text)`, `class="copy-btn"`, `class="cmsg-actions"`,
`"Copied" : "Copy"`, `item.reportHtml`, `renderMarkdown` masih ada (mis. `AgentActivity.vue:731-733`, `:169-181`);
tidak ada marker truncation / `reportText.slice`; `hashArguments` tidak disentuh.

---

## 4. Belum bisa dibuktikan di lingkungan ini (ASUMSI)

1. **DevTools Network (skenario e versi UI)**: tidak ada browser/DevTools di lingkungan ini. Yang dibuktikan adalah
   level objek: `EventSource` task-scoped menerima `close()` dan tidak dibuat ulang. **ASUMSI**: di DevTools request
   `/api/events?task_id=...` task lama ikut tertutup karena `close()` dipanggil pada instance yang sama
   (`useEventStream.js:70-79`). Perlu konfirmasi manual sekali di browser.
2. **End-to-end runtime nyata** (backend hidup + LLM + SSE nyata): tidak dijalankan; verifikasi memakai mock HTTP/SSE.
   **ASUMSI**: urutan event backend sama dengan yang dimodelkan harness.
3. **Perubahan perilaku (disengaja sesuai permintaan)**: guard "task yang ditampilkan sudah terminal → jangan pindah
   otomatis" (`useTaskQueue.js:161-168`) membuat *deferred follow* Task B **tidak lagi otomatis**: setelah Task A
   selesai, user harus klik Task B di panel TASKS (task running) atau submit task baru. Helper murni
   `shouldFollowStartedTask` tidak diubah sehingga `taskView.test.mjs` tetap hijau — tetapi jalur adopsi otomatisnya
   kini diblokir guard. Ini trade-off eksplisit dari permintaan ("tunggu user klik task lain atau submit task baru").
4. **Snapshot di `App.vue` mount**: `restoreViewSnapshot()` tidak mengarang `task.status` (tidak ada status di snapshot);
   **ASUMSI**: header status boleh tampak idle sampai user membuka task / queue sync, sementara log + report tetap
   tampil. Ini hanya tampilan; sumber kebenaran tetap backend.
5. **`lastCompletedHistory` / `lastCompletedReport`** disimpan sebagai fallback tampilan tetapi belum dipakai untuk
   render otomatis (baru dipakai sebagai cadangan + bahan snapshot). **ASUMSI**: tidak diperlukan render khusus karena
   reset untuk task baru selalu diikuti `submitTask` (workbench memang harus kosong) atau `openHistoryTask`.

---

## 5. Tidak diubah

- Backend (`web/django_app/**`, `agent_ai/**`, `agent_runtime/**`), store, scheduler, enum `TaskStatus`,
  format `.aether/log`, SessionStore/SSE server.
- Log di `.aether/log/` tidak dihapus/diubah.
- Kontrak DI `useChanges()` (`upsertChange`, `isAetherMetadata`, `parseChangeEvent`) dan helper murni `taskView.js`
  yang sudah ada.
