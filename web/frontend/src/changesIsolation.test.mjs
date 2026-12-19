// Regression test (Node built-in `assert`, TANPA framework/dependency baru)
// untuk modul yang DI-EXTRACT dari App.vue saat refactor:
//   - useChanges()          : isolasi changes per task + upsert + agregasi
//   - isAetherMetadata()    : filter metadata internal `.aether/**`
//   - executionMode.js      : normalisasi/label execution mode
//   - taskHistory.js        : grouping history (TODAY/YESTERDAY/OLDER)
//
// Mengunci perilaku kunci "changes isolation" supaya refactor tidak menurunkan
// semantik: satu file = satu baris per task; task lain TIDAK tertimpa; file
// `.aether/**` tidak tampil; agregasi hanya file dari task aktif/pending.
//
// Jalankan: node web/frontend/src/changesIsolation.test.mjs

import assert from "node:assert/strict";
import { reactive } from "vue";

import { isAetherMetadata, useChanges } from "./composables/useChanges.js";
import { executionLabel, isActiveTaskState, normalizeExecutionMode } from "./executionMode.js";
import { groupTaskHistory, statusTagClass, taskTimeGroup } from "./taskHistory.js";

// ---- 1) isAetherMetadata: sembunyikan metadata internal AETHER -------------
{
  assert.equal(isAetherMetadata(".aether/log/task.log"), true);
  assert.equal(isAetherMetadata(".aether"), true);
  assert.equal(isAetherMetadata("sub/.aether/permissions.json"), true);
  // File kerja Agent di `.aether/tmp/**` adalah perubahan TASK -> TAMPILKAN
  // (regression: edit Agent ke `.aether/tmp/*.py` tidak pernah muncul di panel
  // Changes karena seluruh `.aether/**` dibuang -> panel "0 files").
  assert.equal(isAetherMetadata(".aether/tmp/audit_order.py"), false);
  assert.equal(isAetherMetadata("./.aether/tmp/audit_task.py"), false);
  assert.equal(isAetherMetadata(".aether\\tmp\\audit_task.py"), false);
  assert.equal(isAetherMetadata("sub/.aether/tmp/x.txt"), false);
  assert.equal(isAetherMetadata(".aether/map/atlas.json"), true);
  assert.equal(isAetherMetadata("src/index.js"), false);
  assert.equal(isAetherMetadata("my.aether/x"), false);
  assert.equal(isAetherMetadata(""), false);
  console.log("PASS: isAetherMetadata memfilter .aether/** tetapi bukan file project");
}

// ---- 2) useChanges: upsert + isolasi per task + agregasi -------------------
{
  const task = reactive({ id: "task-A" });
  const activeIds = new Set(["task-A", "task-B"]);
  const changes = useChanges({
    task,
    isViewingRunningTask: () => true,
    getActiveTaskIds: () => new Set(activeIds),
  });

  // Changes task A.
  changes.upsertChange({ path: "src/a.js", kind: "modified" }, "task-A");
  changes.upsertChange({ path: "src/a.js", kind: "modified", additions: 3 }, "task-A");
  changes.upsertChange({ path: "src/old.js", kind: "renamed", old_path: "src/old2.js", path: "src/old.js" }, "task-A");
  changes.upsertChange({ path: "docs/readme.md", kind: "added" }, "task-B");

  // Satu file = satu baris (tidak menumpuk duplikat).
  assert.equal(changes.changesByTask.value["task-A"].length, 2, "task-A harus 2 file unik");
  const aRow = changes.changesByTask.value["task-A"].find((c) => c.path === "src/a.js");
  assert.equal(aRow.additions, 3, "upsert harus memperbarui baris yang sama");

  // Task B terisolasi: perubahan A TIDAK muncul di B.
  assert.equal(changes.changesByTask.value["task-B"].length, 1, "task-B harus 1 file");
  assert.equal(
    changes.changesByTask.value["task-B"].some((c) => c.path === "src/a.js"),
    false,
    "changes task A tidak boleh bocor ke task B"
  );

  // `changes` mengikuti task yang sedang dibuka.
  assert.equal(changes.changes.value.length, 2, "changes mengikuti task.id (task-A)");
  task.id = "task-B";
  assert.equal(changes.changes.value.length, 1, "berpindah task -> changes ikut task baru");

  // Agregasi header: HARUS sama dengan isi panel = bucket task yang DIBUKA
  // saja. Task lain (walau aktif) TIDAK ditarik ke agregasi, supaya
  // "Changes: N" di header atas selalu sama dengan jumlah baris di panel.
  assert.deepEqual(
    [...changes.aggregateChanges.value].sort(),
    ["docs/readme.md"].sort(),
    "agregasi = path task yang dibuka saja (task.id = task-B)"
  );
  assert.equal(
    changes.aggregateChanges.value.size,
    changes.changes.value.length,
    "header Changes: N == jumlah baris panel"
  );

  // Kembali ke task-A: agregasi ikut task yang dibuka, bukan union.
  task.id = "task-A";
  assert.deepEqual(
    [...changes.aggregateChanges.value].sort(),
    ["src/a.js", "src/old.js"].sort(),
    "agregasi mengikuti task yang dibuka (task-A), tanpa menarik task-B"
  );
  assert.equal(
    changes.aggregateChanges.value.size,
    changes.changes.value.length,
    "header Changes: N == jumlah baris panel (task-A)"
  );

  // Task tanpa catatan edit -> 0 files (bukan isi task lain / workspace).
  task.id = "task-belum-ada-catatan";
  assert.equal(changes.changes.value.length, 0, "task tanpa catatan edit -> 0 files");
  assert.equal(changes.aggregateChanges.value.size, 0, "header ikut 0");

  // Reset total (mis. close project) mengosongkan semua bucket.
  changes.resetAllChanges();
  assert.deepEqual(changes.changesByTask.value, {}, "resetAllChanges mengosongkan bucket");
  console.log("PASS: useChanges upsert + isolasi per task + agregasi + reset");
}

// ---- 3) loadChangesFromEvents: rekonstruksi history + filter .aether -------
{
  const task = reactive({ id: "" });
  const changes = useChanges({
    task,
    isViewingRunningTask: () => false,
    getActiveTaskIds: () => [],
  });

  changes.loadChangesFromEvents(
    [
      { event_type: "change_detected", payload: { path: "src/x.js", kind: "modified", additions: 1 } },
      { event_type: "change_detected", payload: { path: ".aether/log/task.log", kind: "added" } },
      { event_type: "tool_called", payload: { tool: "read_file" } },
    ],
    "task-H"
  );
  assert.equal(changes.changesByTask.value["task-H"].length, 1, "hanya change_detected non-.aether");
  assert.equal(changes.changesByTask.value["task-H"][0].path, "src/x.js");
  console.log("PASS: loadChangesFromEvents merekonstruksi + memfilter .aether/**");
}

// ---- 3b) loadChangesFromEvents: bentuk PERSISTENT LOG (`event`/`data`) ------
// Activity API (.aether/log/<task_id>.log) menulis record dengan kunci
// `event`/`data`, BUKAN `event_type`/`payload` (bentuk SSE live). Kedua bentuk
// harus direkonstruksi agar daftar Changes tetap tersedia setelah task selesai
// / dibuka kembali (regression: file diedit tidak muncul di Changes).
{
  const task = reactive({ id: "" });
  const changes = useChanges({
    task,
    isViewingRunningTask: () => false,
    getActiveTaskIds: () => [],
  });

  changes.loadChangesFromEvents(
    [
      { event: "task_requested", data: { prompt: "ubah app.py" } },
      { event: "tool_completed", data: { tool: "edit_file", success: true } },
      { event: "change_detected", data: { path: "app.py", kind: "modified", additions: 2, deletions: 1 } },
      { event: "change_detected", data: { path: ".aether/log/task.log", kind: "added" } },
      { event: "task_completed", data: { result: "selesai" } },
    ],
    "task-P"
  );
  assert.equal(changes.changesByTask.value["task-P"].length, 1, "bentuk log `event`/`data` harus dikenali");
  assert.equal(changes.changesByTask.value["task-P"][0].path, "app.py");
  assert.equal(changes.changesByTask.value["task-P"][0].additions, 2);
  console.log("PASS: loadChangesFromEvents membaca bentuk persistent log (event/data)");
}

// ---- 4) executionMode: normalisasi + label ---------------------------------
{
  assert.equal(normalizeExecutionMode("parallel"), "parallel");
  assert.equal(normalizeExecutionMode("PARALLEL"), "parallel");
  assert.equal(normalizeExecutionMode(""), "queue");
  assert.equal(normalizeExecutionMode(undefined), "queue");
  assert.equal(normalizeExecutionMode("weird"), "queue");
  assert.equal(executionLabel("parallel"), "Parallel");
  assert.equal(executionLabel("queue"), "Queue");
  assert.equal(isActiveTaskState("running"), true);
  assert.equal(isActiveTaskState("completed"), false);
  console.log("PASS: executionMode normalisasi/label/active-state");
}

// ---- 5) taskHistory: grup waktu + kelas status -----------------------------
{
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 9).toISOString();
  const older = new Date(now.getFullYear() - 1, 0, 1).toISOString();
  assert.equal(taskTimeGroup({ last_timestamp: today }), "TODAY");
  assert.equal(taskTimeGroup({ last_timestamp: older }), "OLDER");
  assert.equal(taskTimeGroup({}), "OLDER");

  const groups = groupTaskHistory([
    { task_id: "t1", last_timestamp: today },
    { task_id: "t2", last_timestamp: older },
  ]);
  assert.deepEqual(groups.map((g) => g.label), ["TODAY", "OLDER"]);
  assert.equal(groups[0].items.length, 1);

  assert.equal(statusTagClass("completed"), "status-on");
  assert.equal(statusTagClass("failed"), "status-err");
  assert.equal(statusTagClass("running"), "status-run");
  assert.equal(statusTagClass("idle"), "status-off");
  console.log("PASS: taskHistory grouping + kelas status");
}

// ---- 6) REGRESSION 669 files: task COMPLETED tetap isi edit task itu saja --
// Bug: begitu task completed, panel CHANGES melompat ke seluruh workspace
// (header "Changes: 669") walau task hanya mengedit 2 file.
{
  const task = reactive({ id: "task-R", status: "completed" });
  const changes = useChanges({
    task,
    // Task sudah terminal -> tidak ada task aktif; sesudah refresh/History
    // daftar task aktif bisa kosong.
    isViewingRunningTask: () => false,
    getActiveTaskIds: () => new Set(),
  });

  changes.upsertChange({ path: "src/agent_ai/orchestrator.py", kind: "modified" }, "task-R");
  changes.upsertChange({ path: "tests/test_orchestrator.py", kind: "modified" }, "task-R");

  // Task completed: panel tetap 2 file milik task ini, bukan 669.
  assert.equal(changes.changes.value.length, 2, "task completed: panel tetap 2 file task itu");
  assert.deepEqual(
    changes.changes.value.map((c) => c.path).sort(),
    ["src/agent_ai/orchestrator.py", "tests/test_orchestrator.py"].sort()
  );
  assert.equal(changes.aggregateChanges.value.size, 2, "header Changes: 2 (sama dengan panel)");

  // Dibuka dari History / sesudah refresh: rekonstruksi dari persistent log
  // (bentuk `event`/`data`) tidak boleh menambah file dari luar task.
  changes.loadChangesFromEvents(
    [
      { event: "change_detected", data: { path: "src/agent_ai/orchestrator.py", kind: "modified" } },
      { event: "change_detected", data: { path: "tests/test_orchestrator.py", kind: "modified" } },
      // file yang sama diedit berkali-kali -> tetap satu baris
      { event: "change_detected", data: { path: "src/agent_ai/orchestrator.py", kind: "modified", additions: 9 } },
      // file kerja Agent di .aether/tmp tetap muncul
      { event: "change_detected", data: { path: ".aether/tmp/scratch.py", kind: "created" } },
      // metadata internal tetap dibuang
      { event: "change_detected", data: { path: ".aether/log/task-R.log", kind: "added" } },
    ],
    "task-R"
  );

  assert.equal(changes.changes.value.length, 3, "2 file task + 1 file .aether/tmp (dedup, tanpa .aether/log)");
  assert.ok(
    changes.changes.value.some((c) => c.path === ".aether/tmp/scratch.py"),
    "file .aether/tmp tetap muncul di panel"
  );
  assert.equal(
    changes.changes.value.filter((c) => c.path === "src/agent_ai/orchestrator.py").length,
    1,
    "file yang sama diedit berkali-kali tetap satu baris"
  );
  assert.equal(changes.aggregateChanges.value.size, 3, "header == isi panel sesudah load dari log");
  console.log("PASS: task completed / dibuka dari History -> panel tetap isi edit task itu saja");
}

// ---- 7) task TANPA catatan edit -> 0 files (BUKAN isi workspace) -----------
{
  const task = reactive({ id: "task-kosong", status: "completed" });
  const changes = useChanges({
    task,
    isViewingRunningTask: () => false,
    getActiveTaskIds: () => new Set(),
  });
  // Task lain punya catatan -> TIDAK boleh tampil di task ini.
  changes.upsertChange({ path: "src/lain.js", kind: "modified" }, "task-lain");

  assert.equal(changes.changes.value.length, 0, "task tanpa catatan edit -> 0 files, bukan isi workspace");
  assert.equal(changes.aggregateChanges.value.size, 0, "header 0 (sama dengan panel)");

  // Log persistent tanpa change_detected juga -> tetap 0.
  changes.loadChangesFromEvents(
    [{ event: "task_requested", data: { prompt: "baca saja" } }],
    "task-kosong"
  );
  assert.equal(changes.changes.value.length, 0, "log tanpa change_detected -> 0 files");
  assert.equal(changes.aggregateChanges.value.size, 0, "header tetap 0");
  console.log("PASS: task tanpa catatan edit -> 0 files (bukan isi workspace)");
}

// ---- 8) aggregate TIDAK menarik task lain (header == panel) ----------------
{
  const task = reactive({ id: "task-D", status: "running" });
  const changes = useChanges({
    task,
    isViewingRunningTask: () => true,
    // Task lain AKTIF dan punya banyak file: agregasi tidak boleh menariknya.
    getActiveTaskIds: () => new Set(["task-D", "task-E"]),
  });

  changes.upsertChange({ path: "src/d.js", kind: "modified" }, "task-D");
  changes.upsertChange({ path: "workspace/a.py", kind: "created" }, "task-E");
  changes.upsertChange({ path: "workspace/b.py", kind: "created" }, "task-E");
  changes.upsertChange({ path: "workspace/c.py", kind: "created" }, "task-E");

  assert.deepEqual(
    [...changes.aggregateChanges.value],
    ["src/d.js"],
    "aggregate hanya dari task yang dibuka, tidak menarik task aktif lain"
  );
  assert.equal(changes.aggregateChanges.value.size, changes.changes.value.length, "header == panel");
  console.log("PASS: aggregate tidak menarik task lain");
}

console.log("\n=== ALL WORKBENCH MODULE REFACTOR TESTS PASSED ===");
