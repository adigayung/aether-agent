// Test parsial (Node built-in assert) untuk logika tab "Sisipkan Arahan".
//
// Fokus HANYA aturan target arahan (bukan full frontend suite):
//   - target diambil dari task yang dibuka di layar saat form dibuka
//   - tidak ada task dibuka & tidak ada task jalan -> tab mati
//   - hanya satu task jalan -> task itu targetnya
//   - target keburu selesai saat user mengetik -> tombol mati + "Task sudah selesai"
//   - default tab SELALU "Task Baru"
//
// Run: node web/frontend/src/directiveTarget.test.mjs

import assert from "node:assert/strict";
import {
  DIRECTIVE_FINISHED_HINT,
  defaultComposerTab,
  directiveTargetState,
  normalizeComposerTab,
  pickDirectiveTarget,
} from "./directiveTarget.js";

// 1. Target: task yang dibuka menang atas task yang berjalan.
assert.equal(pickDirectiveTarget("viewed-1", "run-2"), "viewed-1");
// 2. Tanpa task dibuka: pakai satu-satunya task yang berjalan.
assert.equal(pickDirectiveTarget("", "run-2"), "run-2");
// 3. Tidak ada task dibuka & tidak ada task jalan -> tanpa target.
assert.equal(pickDirectiveTarget("", ""), "");

// 4. Tanpa target -> tab mati (tidak available, tidak active).
{
  const s = directiveTargetState({
    targetId: "",
    viewedTaskId: "",
    viewedStatus: "",
    runningTaskId: "",
  });
  assert.equal(s.available, false);
  assert.equal(s.active, false);
  assert.equal(s.finished, false);
}

// 5. Task yang dibuka sedang running -> tombol Kirim Arahan aktif.
{
  const s = directiveTargetState({
    targetId: "t1",
    viewedTaskId: "t1",
    viewedStatus: "running",
    runningTaskId: "t1",
  });
  assert.equal(s.available, true);
  assert.equal(s.active, true);
  assert.equal(s.finished, false);
}

// 6. Target keburu selesai saat user mengetik -> tombol mati + penanda selesai.
{
  const s = directiveTargetState({
    targetId: "t1",
    viewedTaskId: "t1",
    viewedStatus: "completed",
    runningTaskId: "",
  });
  assert.equal(s.available, true);
  assert.equal(s.active, false);
  assert.equal(s.finished, true);
  assert.equal(DIRECTIVE_FINISHED_HINT, "Task sudah selesai");
}

// 7. Gagal/cancelled juga dianggap selesai (tidak bisa dikirimi arahan).
for (const status of ["failed", "cancelled"]) {
  const s = directiveTargetState({
    targetId: "t1",
    viewedTaskId: "t1",
    viewedStatus: status,
    runningTaskId: "",
  });
  assert.equal(s.finished, true, `status ${status} harus dianggap selesai`);
  assert.equal(s.active, false);
}

// 8. Target yang tidak lagi dibuka & tidak berjalan -> dianggap sudah selesai.
{
  const s = directiveTargetState({
    targetId: "t1",
    viewedTaskId: "t2",
    viewedStatus: "running",
    runningTaskId: "t2",
  });
  assert.equal(s.active, false);
  assert.equal(s.finished, true);
}

// 9. Sleep/queued (belum berjalan) -> tab boleh dibuka, tombol belum aktif.
{
  const s = directiveTargetState({
    targetId: "t1",
    viewedTaskId: "t1",
    viewedStatus: "queued",
    runningTaskId: "",
  });
  assert.equal(s.available, true);
  assert.equal(s.active, false);
  assert.equal(s.finished, false);
}

// 10. Default tab SELALU "Task Baru".
assert.equal(defaultComposerTab(), "new");
assert.equal(normalizeComposerTab("directive", false), "new"); // mati -> paksa new
assert.equal(normalizeComposerTab("directive", true), "directive");
assert.equal(normalizeComposerTab("new", true), "new");
assert.equal(normalizeComposerTab("apa-saja", true), "new");

console.log("ALL DIRECTIVE TARGET TESTS PASSED");
