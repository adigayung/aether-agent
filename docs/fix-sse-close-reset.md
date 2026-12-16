# Fix: `[sse] close task-scoped stream` → Workbench ke-reset / log & laporan hilang

Scope: FRONTEND ONLY (`web/frontend/src/**`). Backend, task scheduler, tool
`Unity3dCoder` (Extension), dan `web/django_app/api/services.py` TIDAK disentuh.

## Bukti lokasi (sebelum perbaikan)

| Apa | File : baris |
| --- | --- |
| Log `[sse] close task-scoped stream (terminal) ...` | `web/frontend/src/composables/useEventStream.js:60` (di dalam `connectStream` → `source.onerror`) |
| Log `[sse] close task-scoped stream ...` | `web/frontend/src/composables/useEventStream.js:76` (di dalam `closeTaskStream`) |
| Pemanggil `closeTaskStream` | `useAgentActivity.js:462` (task_completed), `:484` (task_failed), `:506` (task_cancelled) via `closeTerminalTaskStream` (`useAgentActivity.js:534`) |
| Kapan close dipanggil | HANYA saat task **terminal** selesai (completed/failed/cancelled). BUKAN saat user pindah task, BUKAN saat SSE error biasa. |
| Fungsi clear/reset workbench | `useAgentActivity.js` → `resetWorkspace()`: `historyEvents.value = null; historyEventsFull.value = null; clearReport();` (blok clear; sebelum edit di L638-640, setelah edit bergeser +18 karena cache baru) |
| Pemanggil `resetWorkspace` setelah close | `useTaskQueue.js:182` di `adoptRunningTask()` (`resetWorkspace({ taskId, reason: "adopt" })`) — jalan persis setelah queue di-refresh setelah `task_completed`, lalu `ensureStream()` (`useTaskQueue.js:183`) |

## Root cause (close → reset → log hilang / workbench hang)

1. **Penanda terminal lengket lintas task.** `closeTaskStream()` menyetel
   `taskStreamTerminal = true` (`useEventStream.js:71`) dan `ensureStream()`
   langsung `return` bila penanda itu true (`useEventStream.js:84`).
   `ensureStream()` adalah SATU-SATUNYA jalur untuk membuka stream task-scoped
   (tidak ada pemanggil `connectStream()` lain di `App.vue`). Akibatnya, setelah
   task A selesai dan stream-nya ditutup, **setiap task berikutnya tidak pernah
   mendapat EventSource task-scoped** — activity/report live tidak masuk,
   Workbench tampak ke-reset/kosong (terbaca seperti "hang") sampai task itu
   selesai dan log-nya ditarik lewat history.
2. **Tidak ada cache per-taskId.** Saat task B diadopsi (`adoptRunningTask` →
   `resetWorkspace({ taskId: B })`), `historyEvents`/`historyEventsFull` dan
   `currentReport` dikosongkan. Log + laporan task A yang sudah diterima hanya
   hidup di variabel tampilan (dan satu snapshot sessionStorage global), jadi
   hilang dari Workbench saat pindah task.
3. **Setelah close, tampilan bergantung pada fetch yang bisa terbuang.** Handler
   terminal memanggil `reloadLastTaskFromLog()` (1x fetch `get_task_activity` +
   `get_task_report`) — benar — tapi bila fetch gagal / dibuang penanda generasi
   (`isCurrentGeneration`) / stream sudah mati, tidak ada fallback tampilan.

Catatan backend: tidak ditemukan bukti backend menutup SSE sebelum final report
dikirim. Handler terminal frontend (`useAgentActivity.js:462`) justru menerima
`task_completed` lebih dulu, baru menutup stream sendiri. `services.py` tidak
diubah.

## Fix

1. `web/frontend/src/composables/useEventStream.js`
   - `closeTaskStream(taskId)` kini mencatat `taskStreamTaskId` (task yang
     stream-nya ditutup).
   - `ensureStream()` membuka ulang stream task-scoped (`taskStreamTerminal =
     false` → `connectStream()`) bila `task.id` **berbeda** dari
     `taskStreamTaskId`. Untuk task yang SAMA tetap tidak dibuka ulang, jadi fix
     hang sebelumnya tetap berlaku. Close stream tetap boleh — close tidak
     menyentuh state log/laporan sama sekali.
2. `web/frontend/src/composables/useAgentActivity.js`
   - Tambah **cache per taskId** `viewCache` (Map) yang diisi
     `saveCurrentViewSnapshot()` (log + report tiap task) dan
     `restoreCachedView(taskId)` yang memulihkan log + report task itu tanpa
     menaikkan generation. `resetWorkspace()` tidak diubah: ia tetap hanya
     mengosongkan tampilan, tapi data task lama sudah aman di cache.
3. `web/frontend/src/composables/useTaskLifecycle.js`
   - `reloadLastTaskLog()` (dipanggil 1x tepat setelah stream ditutup /
     `task_completed`) memanggil `restoreCachedView(taskId)` lebih dulu, lalu
     tetap melakukan 1x fetch `getTaskActivity` + `getTaskReport` dari backend
     sebagai sumber kebenaran.
   - `openHistoryTask()` (buka task lain dari History/Queue) juga memulihkan
     cache lebih dulu, lalu 1x fetch backend menimpanya.
   - Tidak ada polling / auto-refresh berkala.

Prinsip yang dipenuhi: (a) close stream tanpa clear log/laporan, (b) 1x fetch
final report dari backend saat close, (c) cache per taskId saat pindah/buka
task, (d) tanpa polling tiap detik.

## Verifikasi

- Syntax check (node `--check` pada salinan `.mjs`): `useEventStream.js`,
  `useAgentActivity.js`, `useTaskLifecycle.js` → **SYNTAX OK** (exit 0).
- Simulasi close→reopen: `node web/frontend/src/sseCloseReset.test.mjs` →
  **ALL sse-close-reset VERIFICATION PASSED**
  (1) close hanya menutup stream task-scoped A, global tetap hidup;
  (2) task sama tidak dibuka ulang; (3) task B membuka stream baru; (4) close
  tidak me-reset/membuka stream lain.
- Regresi fix hang lama: `node web/frontend/src/hangReset.test.mjs` →
  **ALL hang-reset (a-e) VERIFICATION PASSED** (log + laporan task A tetap
  tampil setelah close, race reload dibuang, close tidak dobel).
