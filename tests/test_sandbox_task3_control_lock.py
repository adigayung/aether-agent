"""Verifikasi TERARAH (partial) — TAHAP 3: mengunci kontrol task per sandbox.

Menggunakan fondasi TAHAP 1 (cookie + tab id) & TAHAP 2 (list/queue/activity/
report/history/SSE terfilter) TANPA mengubah perilakunya.

Yang diuji (minimal sesuai task):
    1. Sandbox A TIDAK bisa cancel / remove / move / disable task milik
       sandbox B -> dianggap TIDAK DITEMUKAN (404), task B tidak berubah.
    2. Sandbox A tetap bisa mengendalikan task-nya sendiri (cancel).
    3. Request TANPA identitas sandbox tidak bisa mengendalikan task milik
       sandbox, tapi tetap bisa mengendalikan task lama tanpa pemilik.
    4. List approval per sandbox: sandbox A tidak melihat approval sandbox B;
       sandbox A tidak bisa resolve approval sandbox B; sandbox tetap bisa
       resolve approval task-nya sendiri.
    5. Sandbox tanpa active project: send task DITOLAK dengan pesan jelas,
       task tidak masuk queue & tidak jalan di workspace mana pun.
    6. Sandbox yang sudah memilih project: send task jalan sampai selesai
       lewat jalur eksekusi NYATA (auto_execute=True + task_executor emit).
    7. Owner file lock tercatat sebagai sandbox + task (bukan thread id), dan
       file yang sedang ditulis satu sandbox tetap tidak bisa ditulis sandbox
       lain (lock lintas sandbox tetap bekerja).
    8. Active project kadaluarsa 2 jam setelah aktivitas terakhir sandbox
       dibersihkan; yang baru lewat grace period 2 menit TIDAK dibersihkan.
    9. Pemakaian 1 tab normal (cancel & approval sendiri).

Jalankan:
    python -m pytest tests/test_sandbox_task3_control_lock.py -q
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from api.sandbox import SandboxStore, make_sandbox_id

TTL = 2 * 60 * 60
GRACE = 2 * 60


class FakeClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class EmittingExecutor:
    """TaskExecutor palsu: emit task_started/task_completed + sukses.

    Bisa diperlambat (hold_seconds) untuk menguji cancel task running dan
    file lock yang sedang ditahan.
    """

    def __init__(self, sessions: Any) -> None:
        self.sessions = sessions
        self.calls: List[Dict[str, Any]] = []
        self.hold_seconds = 0.0
        self._started = threading.Event()
        self._release = threading.Event()

    def run(self, prepared: Any, **kwargs: Any) -> Dict[str, Any]:
        from agent_ai.session.events import make_event

        task_id = kwargs["task_id"]
        session_id = kwargs["session_id"]
        on_status = kwargs.get("on_status")
        cancel_token = kwargs.get("cancel_token")
        self.calls.append({"task_id": task_id, "kwargs": dict(kwargs)})
        if on_status is not None:
            on_status("running", None, None)
        self.sessions.append_event(
            make_event(
                session_id=session_id,
                event_type="task_started",
                task_id=task_id,
                payload={"ok": True},
            )
        )
        if self.hold_seconds > 0:
            self._started.set()
            deadline = time.time() + self.hold_seconds
            while time.time() < deadline:
                if cancel_token is not None and cancel_token.is_cancelled():
                    if on_status is not None:
                        on_status("cancelled", None, "cancelled by test")
                    return {
                        "status": "cancelled",
                        "result": None,
                        "error": "cancelled",
                        "iterations": 1,
                    }
                if self._release.is_set():
                    break
                time.sleep(0.01)
        for event_type in ("task_completed",):
            self.sessions.append_event(
                make_event(
                    session_id=session_id,
                    event_type=event_type,
                    task_id=task_id,
                    payload={"ok": True},
                )
            )
        if on_status is not None:
            on_status("completed", "ok", None)
        return {
            "status": "completed",
            "result": "ok",
            "error": None,
            "iterations": 1,
        }


@pytest.fixture
def gateway(tmp_path: Path, monkeypatch):
    """Django test client + GatewayService (auto_execute=True) deterministik."""
    import os

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    os.environ["DJANGO_ALLOWED_HOSTS"] = "testserver,127.0.0.1,localhost"

    import django

    django.setup()
    from django.conf import settings as django_settings
    from django.test import Client

    if "testserver" not in django_settings.ALLOWED_HOSTS:
        django_settings.ALLOWED_HOSTS = [
            "testserver",
            *list(django_settings.ALLOWED_HOSTS),
        ]

    import api.sandbox as sandbox_mod
    import api.services as services_mod
    from api.project_store import ProjectStore
    from agent_ai.session.store import InMemorySessionStore

    clock = FakeClock()
    store = SandboxStore(
        tmp_path / "sandboxes.json",
        ttl_seconds=TTL,
        grace_seconds=GRACE,
        clock=clock,
    )
    monkeypatch.setattr(sandbox_mod, "_default_store", store, raising=False)

    sessions = InMemorySessionStore()
    executor = EmittingExecutor(sessions)
    project_store = ProjectStore(db_path=tmp_path / "aether.db")
    service = services_mod.GatewayService(
        project_store=project_store,
        session_store=sessions,
        task_executor=executor,
        auto_execute=True,
        sandbox_store=store,
    )
    monkeypatch.setattr(services_mod, "_default_service", service, raising=False)

    for pid in ("proj-a", "proj-b", "proj-g"):
        root = tmp_path / f"proj_{pid}"
        root.mkdir(parents=True, exist_ok=True)
        project_store.add_project_with_id(pid, pid.upper(), str(root))
    project_store.set_active_project("proj-g")

    return Client(), store, clock, service, project_store, executor, tmp_path


def _open_project(client, tab: str, project_id: str):
    resp = client.post(
        "/api/active-project",
        data=json.dumps({"project_id": project_id}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID=tab,
    )
    assert resp.status_code == 200, resp.content
    return resp


def _create_task(client, tab: str, text: str, **extra):
    body = {"task": text}
    body.update(extra)
    return client.post(
        "/api/tasks",
        data=json.dumps(body),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID=tab,
    )


def _wait_terminal(service, task_id: str, timeout: float = 5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        rec = service._tasks.get(task_id)  # noqa: SLF001
        if rec is not None and rec.status in ("completed", "failed", "cancelled"):
            return rec
        time.sleep(0.01)
    return service._tasks.get(task_id)  # noqa: SLF001


def _record_of(service, task_id: str):
    return service._tasks.get(task_id)  # noqa: SLF001


# --------------------------------------------------------------------------- #
# 1. Otorisasi aksi pengubah task
# --------------------------------------------------------------------------- #
def test_sandbox_cannot_control_other_sandbox_task(gateway):
    """Sandbox A tidak bisa cancel/remove/move/disable task milik B (404)."""
    client, _store, _clock, service, _ps, executor, _tmp = gateway
    executor.hold_seconds = 30.0  # task B tetap running agar bisa dicek

    _open_project(client, "tab-b", "proj-b")
    resp_b = _create_task(client, "tab-b", "task milik B")
    assert resp_b.status_code == 201, resp_b.content
    task_b = resp_b.json()["task_id"]

    # Pastikan B benar-benar running.
    deadline = time.time() + 3.0
    while time.time() < deadline:
        rec = _record_of(service, task_b)
        if rec is not None and rec.queue_state == "running":
            break
        time.sleep(0.01)
    rec_b = _record_of(service, task_b)
    assert rec_b is not None and rec_b.queue_state == "running"

    # Buat task milik A (pending — slot serial dipakai B) untuk konteks.
    _open_project(client, "tab-a", "proj-a")
    resp_a = _create_task(client, "tab-a", "task milik A")
    assert resp_a.status_code == 201, resp_a.content
    task_a = resp_a.json()["task_id"]

    # A mencoba mengendalikan task B -> SEMUA dianggap tidak ditemukan.
    resp = client.post(f"/api/tasks/{task_b}/cancel", HTTP_X_AETHER_TAB_ID="tab-a")
    assert resp.status_code == 404, resp.content
    resp = client.post(f"/api/tasks/queue/{task_b}/remove", HTTP_X_AETHER_TAB_ID="tab-a")
    assert resp.status_code == 404, resp.content
    resp = client.post(
        f"/api/tasks/queue/{task_b}/disable",
        HTTP_X_AETHER_TAB_ID="tab-a",
    )
    assert resp.status_code == 404, resp.content
    resp = client.post(
        f"/api/tasks/queue/{task_b}/move",
        data=json.dumps({"direction": "up"}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID="tab-a",
    )
    assert resp.status_code == 404, resp.content

    # Task B tidak berubah oleh percobaan itu.
    rec_b2 = _record_of(service, task_b)
    assert rec_b2 is not None
    assert rec_b2.status in ("running", "prepared")
    assert rec_b2.queue_state == "running"
    assert rec_b2.sandbox_id.endswith(".tab-b")

    # Pemiliknya sendiri tetap bisa (cancel B oleh B).
    resp = client.post(f"/api/tasks/{task_b}/cancel", HTTP_X_AETHER_TAB_ID="tab-b")
    assert resp.status_code == 200, resp.content
    rec_b3 = _wait_terminal(service, task_b, timeout=5.0)
    assert rec_b3 is not None
    assert rec_b3.status == "cancelled"

    # Slot bebas -> task A milik A berjalan sampai selesai (tanpa hold).
    executor.hold_seconds = 0.0
    rec_a = _wait_terminal(service, task_a, timeout=5.0)
    assert rec_a is not None
    assert rec_a.status == "completed", f"task A gagal: {rec_a.error!r}"


def test_sandbox_can_control_own_pending_task(gateway):
    """Sandbox A tetap bisa remove/disable/move task-nya sendiri (pending)."""
    client, _store, _clock, service, _ps, executor, _tmp = gateway
    executor.hold_seconds = 30.0  # B menahan satu-satunya slot serial
    _open_project(client, "tab-a", "proj-a")
    _open_project(client, "tab-b", "proj-b")

    # B dibuat lebih dulu supaya mendapat slot serial; A tetap pending.
    resp_b = _create_task(client, "tab-b", "task B berjalan")
    assert resp_b.status_code == 201, resp_b.content
    task_b = resp_b.json()["task_id"]
    deadline = time.time() + 3.0
    while time.time() < deadline:
        rec = _record_of(service, task_b)
        if rec is not None and rec.queue_state == "running":
            break
        time.sleep(0.01)
    assert _record_of(service, task_b).queue_state == "running"

    resp_a = _create_task(client, "tab-a", "task A pending")
    assert resp_a.status_code == 201, resp_a.content
    task_a = resp_a.json()["task_id"]
    assert _record_of(service, task_a).queue_state == "pending"

    # Disable task A milik A (masih pending karena slot dipakai B).
    resp = client.post(f"/api/tasks/queue/{task_a}/disable", HTTP_X_AETHER_TAB_ID="tab-a")
    assert resp.status_code == 200, resp.content
    assert _record_of(service, task_a).queue_state == "disabled"

    resp = client.post(f"/api/tasks/queue/{task_a}/enable", HTTP_X_AETHER_TAB_ID="tab-a")
    assert resp.status_code == 200, resp.content
    assert _record_of(service, task_a).queue_state == "pending"

    resp = client.post(
        f"/api/tasks/queue/{task_a}/remove", HTTP_X_AETHER_TAB_ID="tab-a"
    )
    assert resp.status_code == 200, resp.content
    assert _record_of(service, task_a) is None

    # Bersihkan B agar scheduler tidak sibuk di akhir test.
    client.post(f"/api/tasks/{task_b}/cancel", HTTP_X_AETHER_TAB_ID="tab-b")
    executor._release.set()


# --------------------------------------------------------------------------- #
# 2. Request tanpa identitas sandbox
# --------------------------------------------------------------------------- #
def test_request_without_sandbox_cannot_control_sandbox_task(gateway):
    """Request tanpa identitas sandbox tidak bisa kendalikan task milik sandbox."""
    client, _store, _clock, service, _ps, executor, _tmp = gateway
    executor.hold_seconds = 30.0

    _open_project(client, "tab-a", "proj-a")
    resp = _create_task(client, "tab-a", "task milik sandbox A")
    assert resp.status_code == 201, resp.content
    task_id = resp.json()["task_id"]
    deadline = time.time() + 3.0
    while time.time() < deadline:
        rec = _record_of(service, task_id)
        if rec is not None and rec.queue_state == "running":
            break
        time.sleep(0.01)
    assert _record_of(service, task_id).queue_state == "running"

    # Request TANPA header tab id -> 404 (task milik sandbox tidak terlihat).
    resp = client.post(f"/api/tasks/{task_id}/cancel")
    assert resp.status_code == 404, resp.content
    resp = client.post(f"/api/tasks/queue/{task_id}/remove")
    assert resp.status_code == 404, resp.content
    resp = client.post(f"/api/tasks/queue/{task_id}/disable")
    assert resp.status_code == 404, resp.content

    # Task tidak berubah.
    assert _record_of(service, task_id).queue_state == "running"

    # ... tapi tetap bisa mengendalikan task LEGACY tanpa pemilik.
    legacy_resp = _create_task(client, "", "task legacy tanpa sandbox")
    assert legacy_resp.status_code == 201, legacy_resp.content
    legacy_id = legacy_resp.json()["task_id"]
    legacy_rec = _record_of(service, legacy_id)
    assert legacy_rec.sandbox_id is None

    resp = client.post(f"/api/tasks/queue/{legacy_id}/remove")
    assert resp.status_code == 200, resp.content
    assert _record_of(service, legacy_id) is None

    # Cleanup: pemilik membatalkan task running-nya.
    resp = client.post(f"/api/tasks/{task_id}/cancel", HTTP_X_AETHER_TAB_ID="tab-a")
    assert resp.status_code == 200, resp.content


def test_sandbox_cannot_control_legacy_task_without_owner(gateway):
    """Sandbox tidak boleh mengendalikan task lama tanpa pemilik."""
    client, _store, _clock, service, _ps, executor, _tmp = gateway
    _open_project(client, "tab-a", "proj-a")

    legacy_resp = _create_task(client, "", "task legacy")
    assert legacy_resp.status_code == 201, legacy_resp.content
    legacy_id = legacy_resp.json()["task_id"]

    # Sandbox A mencoba mengendalikan task legacy -> 404.
    resp = client.post(
        f"/api/tasks/queue/{legacy_id}/remove", HTTP_X_AETHER_TAB_ID="tab-a"
    )
    assert resp.status_code == 404, resp.content
    resp = client.post(
        f"/api/tasks/queue/{legacy_id}/disable", HTTP_X_AETHER_TAB_ID="tab-a"
    )
    assert resp.status_code == 404, resp.content
    assert _record_of(service, legacy_id) is not None


# --------------------------------------------------------------------------- #
# 3. Approval per sandbox
# --------------------------------------------------------------------------- #
def _spawn_pending_approval(service, task_id: str, session_id: str, tool="write_file"):
    """Buat approval PENDING milik task lewat coordinator (thread terpisah).

    Menunggu lewat coordinator internal (bukan service.list_approvals yang
    kini terfilter per sandbox context pemanggil).
    """
    gate = service.approval_gate_for(task_id, session_id)
    result: Dict[str, Any] = {}

    def _runner():
        result["ok"] = gate({"tool": tool, "target": f"{tool} target", "action_class": "workspace_write"})

    t = threading.Thread(target=_runner, daemon=True)
    t.start()
    deadline = time.time() + 3.0
    while time.time() < deadline:
        approvals = service._approvals.pending()  # noqa: SLF001
        if any(a.task_id == task_id for a in approvals):
            return t, result
        time.sleep(0.01)
    return t, result


def test_approvals_are_per_sandbox(gateway):
    """List + resolve approval dipisah per sandbox pemilik task."""
    client, _store, _clock, service, _ps, executor, _tmp = gateway
    executor.hold_seconds = 60.0  # tahan task agar approval tetap pending

    # Dua task running (parallel mode agar keduanya jalan bersamaan).
    _open_project(client, "tab-a", "proj-a")
    _open_project(client, "tab-b", "proj-b")
    resp_a = _create_task(
        client, "tab-a", "task A", execution_mode="parallel"
    )
    resp_b = _create_task(
        client, "tab-b", "task B", execution_mode="parallel"
    )
    assert resp_a.status_code == 201, resp_a.content
    assert resp_b.status_code == 201, resp_b.content
    task_a = resp_a.json()["task_id"]
    task_b = resp_b.json()["task_id"]

    for tid in (task_a, task_b):
        deadline = time.time() + 3.0
        while time.time() < deadline:
            rec = _record_of(service, tid)
            if rec is not None and rec.queue_state == "running":
                break
            time.sleep(0.01)
        assert _record_of(service, tid).queue_state == "running"

    # Minta approval untuk kedua task (gate menunggu keputusan user).
    t_a, _res_a = _spawn_pending_approval(service, task_a, _record_of(service, task_a).session_id, "write_file")
    t_b, _res_b = _spawn_pending_approval(service, task_b, _record_of(service, task_b).session_id, "edit_file")

    # Approval tersimpan di coordinator (dilihat dari internal store).
    approvals_all = service._approvals.pending()  # noqa: SLF001
    ids_by_task = {a.task_id: a.request_id for a in approvals_all}
    assert task_a in ids_by_task and task_b in ids_by_task
    rid_a = ids_by_task[task_a]
    rid_b = ids_by_task[task_b]

    # List approval per sandbox: A hanya melihat approval task A.
    list_a = client.get("/api/tasks/approvals", HTTP_X_AETHER_TAB_ID="tab-a").json()["approvals"]
    list_b = client.get("/api/tasks/approvals", HTTP_X_AETHER_TAB_ID="tab-b").json()["approvals"]
    assert [a["request_id"] for a in list_a] == [rid_a]
    assert [a["request_id"] for a in list_b] == [rid_b]

    # Sandbox A TIDAK bisa resolve approval milik sandbox B -> 404.
    resp = client.post(
        "/api/tasks/approvals/resolve",
        data=json.dumps({"request_id": rid_b, "allow": True}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID="tab-a",
    )
    assert resp.status_code == 404, resp.content
    # Approval B tetap pending.
    assert service._approvals.status(rid_b).value == "pending"  # noqa: SLF001

    # Sandbox B (pemilik) bisa resolve approval-nya sendiri -> 200.
    resp = client.post(
        "/api/tasks/approvals/resolve",
        data=json.dumps({"request_id": rid_b, "allow": False}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID="tab-b",
    )
    assert resp.status_code == 200, resp.content
    t_b.join(timeout=2.0)

    # Sandbox A resolve approval miliknya sendiri -> 200.
    resp = client.post(
        "/api/tasks/approvals/resolve",
        data=json.dumps({"request_id": rid_a, "allow": True}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID="tab-a",
    )
    assert resp.status_code == 200, resp.content
    t_a.join(timeout=2.0)

    # Cleanup: hentikan kedua task.
    executor._release.set()
    for tid, tab in ((task_a, "tab-a"), (task_b, "tab-b")):
        client.post(f"/api/tasks/{tid}/cancel", HTTP_X_AETHER_TAB_ID=tab)


def test_request_without_sandbox_sees_only_legacy_approvals(gateway):
    """Request tanpa identitas sandbox hanya melihat approval task legacy."""
    client, _store, _clock, service, _ps, executor, _tmp = gateway
    executor.hold_seconds = 60.0

    _open_project(client, "tab-a", "proj-a")
    resp_a = _create_task(client, "tab-a", "task A", execution_mode="parallel")
    assert resp_a.status_code == 201, resp_a.content
    task_a = resp_a.json()["task_id"]
    deadline = time.time() + 3.0
    while time.time() < deadline:
        rec = _record_of(service, task_a)
        if rec is not None and rec.queue_state == "running":
            break
        time.sleep(0.01)

    t_a, _res = _spawn_pending_approval(
        service, task_a, _record_of(service, task_a).session_id, "write_file"
    )
    rid_a = next(
        a.request_id
        for a in service._approvals.pending()  # noqa: SLF001
        if a.task_id == task_a
    )

    # Request tanpa identitas sandbox: approval milik sandbox TIDAK tampil...
    listed = client.get("/api/tasks/approvals").json()["approvals"]
    assert all(a["request_id"] != rid_a for a in listed)

    # ... dan TIDAK bisa di-resolve.
    resp = client.post(
        "/api/tasks/approvals/resolve",
        data=json.dumps({"request_id": rid_a, "allow": True}),
        content_type="application/json",
    )
    assert resp.status_code == 404, resp.content
    assert service._approvals.status(rid_a).value == "pending"  # noqa: SLF001

    # Cleanup.
    client.post(f"/api/tasks/{task_a}/cancel", HTTP_X_AETHER_TAB_ID="tab-a")
    service._approvals.resolve(rid_a, False)  # noqa: SLF001 - lepaskan gate
    t_a.join(timeout=2.0)


# --------------------------------------------------------------------------- #
# 4. Tab belum memilih project -> ditolak dengan pesan jelas
# --------------------------------------------------------------------------- #
def test_sandbox_without_project_send_task_rejected(gateway):
    """Sandbox tanpa active project: task DITOLAK, tidak masuk queue/jalan."""
    client, _store, _clock, service, _ps, executor, _tmp = gateway
    n_before = len(service._tasks)  # noqa: SLF001

    resp = _create_task(client, "tab-baru", "task tanpa project")
    assert resp.status_code == 400, resp.content
    payload = resp.json()
    message = (payload.get("error") or {}).get("message") or ""
    # Pesan jelas + menyuruh memilih project dulu.
    assert "project" in message.lower(), payload
    assert "pilih" in message.lower(), payload

    # Task tidak dibuat, tidak masuk queue, tidak jalan di workspace mana pun.
    assert len(service._tasks) == n_before  # noqa: SLF001
    assert not executor.calls
    queue = client.get("/api/tasks/queue", HTTP_X_AETHER_TAB_ID="tab-baru").json()["tasks"]
    assert queue == []

    # Request TANPA identitas sandbox tetap seperti sebelumnya (201).
    resp = _create_task(client, "", "task legacy tanpa sandbox")
    assert resp.status_code == 201, resp.content
    legacy_id = resp.json()["task_id"]
    rec = _wait_terminal(service, legacy_id, timeout=5.0)
    assert rec is not None
    assert rec.status == "completed", f"legacy task gagal: {rec.error!r}"


def test_sandbox_with_project_send_task_runs_to_completion(gateway):
    """Sandbox yang sudah memilih project: task jalan sampai selesai (nyata)."""
    client, _store, _clock, service, _ps, executor, _tmp = gateway
    _open_project(client, "tab-a", "proj-a")

    resp = _create_task(client, "tab-a", "halo dari tab A")
    assert resp.status_code == 201, resp.content
    record = resp.json()
    task_id = record["task_id"]
    assert record["project_id"] == "proj-a"
    assert record["queue_state"] in ("pending", "running")

    rec = _wait_terminal(service, task_id, timeout=5.0)
    assert rec is not None
    assert rec.status == "completed", f"task gagal: {rec.error!r}"
    assert rec.queue_state == "done"
    # Task benar-benar dieksekusi lewat jalur nyata (bukan sekadar dibuat).
    assert any(c["task_id"] == task_id for c in executor.calls)
    assert rec.project_id == "proj-a"


# --------------------------------------------------------------------------- #
# 5. Owner file lock: sandbox + task, bukan thread id
# --------------------------------------------------------------------------- #
def test_file_lock_owner_is_sandbox_and_task_not_thread(gateway):
    """Owner lock file tercatat sandbox_ref + task; bukan thread id."""
    client, _store, _clock, service, _ps, executor, _tmp = gateway
    from agent_ai.tools import file_lock as fl

    captured: Dict[str, Any] = {}

    real_run = executor.run

    def run_and_capture(prepared, **kwargs):
        captured["owner"] = fl.get_current_owner()
        captured["task_id"] = kwargs.get("task_id")
        return real_run(prepared, **kwargs)

    executor.run = run_and_capture

    _open_project(client, "tab-a", "proj-a")
    resp = _create_task(client, "tab-a", "task A")
    assert resp.status_code == 201, resp.content
    task_id = resp.json()["task_id"]
    rec = _wait_terminal(service, task_id, timeout=5.0)
    assert rec is not None and rec.status == "completed", f"{rec.error!r}"

    owner = captured.get("owner", "")
    # Owner = sandbox_ref (hash) + task_id, BUKAN thread-<ident>.
    assert owner.startswith("sandbox:"), owner
    assert owner.endswith(f"task:{task_id}"), owner
    assert "thread-" not in owner, owner
    # sandbox_id mentah tidak bocor ke identitas owner.
    sid = _record_of(service, task_id).sandbox_id
    assert sid not in owner


def test_file_lock_still_blocks_across_sandboxes(gateway):
    """Lock tetap satu global: file yang ditulis sandbox A tetap terkunci
    dari sandbox B, termasuk lewat WriteFileTool NYATA dan pesan error tidak
    membocorkan sandbox_id mentah."""
    from agent_ai.tools import file_lock as fl
    from agent_ai.tools.workspace import WriteFileTool, ToolExecutionError

    fl.manager._clear_all()
    root = gateway[6] / "lock_proj"
    root.mkdir(parents=True, exist_ok=True)
    target = root / "locked.txt"

    owner_a = "sandbox:hashAAA:task:task-a"
    owner_b = "sandbox:hashBBB:task:task-b"

    # Sandbox A sedang menulis file itu (lock dipegang owner A).
    assert fl.manager.acquire(str(target), owner_a)

    # Sandbox B mencoba menulis file yang sama lewat WriteFileTool nyata di
    # thread terpisah dengan identitas owner B (ContextVar).
    errors: List[str] = []

    def write_as_b():
        from agent_ai.tools import file_lock as _fl

        _fl.set_current_task_id(owner_b)
        try:
            WriteFileTool(root=root).execute(path="locked.txt", content="dari B")
            errors.append("NO_ERROR")
        except ToolExecutionError as exc:
            errors.append(str(exc))

    t = threading.Thread(target=write_as_b)
    t.start()
    t.join(timeout=5.0)

    assert errors and errors[0] != "NO_ERROR", errors
    message = errors[0]
    # Pesan tetap jelas (file sedang ditulis) tapi TIDAK membocorkan sandbox_id
    # mentah (owner hanya hash).
    assert "being written" in message, message
    assert "sandbox:hashAAA:task:task-a" in message, message
    # File tidak berubah oleh B.
    assert not target.exists()

    # Lepas oleh A -> sekarang B bisa menulis file yang sama.
    fl.manager.release(str(target), owner_a)

    def write_as_b_ok():
        from agent_ai.tools import file_lock as _fl

        _fl.set_current_task_id(owner_b)
        WriteFileTool(root=root).execute(path="locked.txt", content="dari B")

    t2 = threading.Thread(target=write_as_b_ok)
    t2.start()
    t2.join(timeout=5.0)
    assert target.read_text(encoding="utf-8") == "dari B"
    fl.manager._clear_all()


def test_file_lock_manager_owner_scoped_release(gateway):
    """Lock per file: owner lain tidak bisa acquire, dan release owner lain
    tidak melepas lock milik pemegang sebenarnya (perilaku existing)."""
    from agent_ai.tools import file_lock as fl

    fl.manager._clear_all()
    path = "some/file.txt"
    owner_a = "sandbox:hashA:task:task-a"
    owner_b = "sandbox:hashB:task:task-b"

    assert fl.manager.acquire(path, owner_a)
    # Owner berbeda (sandbox lain) -> TIDAK bisa acquire file yang sama.
    assert not fl.manager.acquire(path, owner_b)
    assert fl.manager.get_owner(path) == owner_a
    # Release dengan owner salah -> lock TIDAK dilepas.
    fl.manager.release(path, owner_b)
    assert fl.manager.is_locked(path)
    # Lepas oleh owner A -> B bisa acquire.
    fl.manager.release(path, owner_a)
    assert fl.manager.acquire(path, owner_b)
    fl.manager.release(path, owner_b)
    fl.manager._clear_all()


def test_file_lock_contextvar_set_during_execution_thread(gateway):
    """ContextVar owner di-set di thread eksekusi dan direset setelahnya."""
    client, _store, _clock, service, _ps, executor, _tmp = gateway
    from agent_ai.tools import file_lock as fl

    seen_owners: List[str] = []

    real_run = executor.run

    def run_and_capture(prepared, **kwargs):
        seen_owners.append(fl.get_current_owner())
        return real_run(prepared, **kwargs)

    executor.run = run_and_capture

    _open_project(client, "tab-a", "proj-a")
    _create_task(client, "tab-a", "task pertama")
    _create_task(client, "tab-a", "task kedua")
    deadline = time.time() + 6.0
    while time.time() < deadline and len(seen_owners) < 2:
        time.sleep(0.02)
    assert len(seen_owners) == 2
    assert all(o.startswith("sandbox:") for o in seen_owners), seen_owners
    # Setelah eksekusi selesai, ContextVar di thread utama TIDAK bocor.
    assert not fl.get_current_owner().startswith("sandbox:")


# --------------------------------------------------------------------------- #
# 6. Active project kadaluarsa 2 jam; grace period 2 menit tidak menghapus
# --------------------------------------------------------------------------- #
def test_active_project_expires_after_ttl_but_not_grace(gateway):
    client, store, clock, service, _ps, _ex, _tmp = gateway
    _open_project(client, "tab-a", "proj-a")
    sid_a = make_sandbox_id(
        next(r["browser_id"] for r in store.list_sandboxes() if r["tab_id"] == "tab-a"),
        "tab-a",
    )
    assert store.get_active_project_id(sid_a) == "proj-a"

    # Lewat grace period (2 menit) -> record sandbox mati, TAPI active project
    # TIDAK boleh ikut hilang (tab background kembali aktif masih punya project).
    clock.advance(GRACE + 10)
    assert store.get(sid_a) is None
    assert store.get_active_project_id(sid_a) == "proj-a"

    # Masih di bawah TTL -> project tetap ada.
    clock.advance(TTL - GRACE - 60)
    assert store.get_active_project_id(sid_a) == "proj-a"

    # Lewat TTL (2 jam sejak aktivitas terakhir) -> active project dibersihkan.
    clock.advance(120)
    assert store.get_active_project_id(sid_a) is None

    # Persisten: file JSON tidak lagi menyimpan active project sandbox mati.
    data = json.loads((store._path).read_text(encoding="utf-8"))  # noqa: SLF001
    assert sid_a not in data.get("active_projects", {})


def test_active_project_slides_with_activity(gateway):
    """Aktivitas sandbox memperpanjang umur active project (sliding)."""
    client, store, clock, service, _ps, _ex, _tmp = gateway
    _open_project(client, "tab-a", "proj-a")
    sid_a = make_sandbox_id(
        next(r["browser_id"] for r in store.list_sandboxes() if r["tab_id"] == "tab-a"),
        "tab-a",
    )
    # Heartbeat 30 detik selama > 2 jam -> project tetap hidup.
    for _ in range(int((2 * 60 * 60) / 30)):
        clock.advance(30)
        store.touch(sid_a.split(".")[0], "tab-a", heartbeat=True)
    assert store.get_active_project_id(sid_a) == "proj-a"


# --------------------------------------------------------------------------- #
# 7. Pemakaian 1 tab normal (cancel & approval)
# --------------------------------------------------------------------------- #
def test_single_tab_normal_usage_cancel_and_approval(gateway):
    client, _store, _clock, service, _ps, executor, _tmp = gateway
    executor.hold_seconds = 60.0

    _open_project(client, "only-tab", "proj-a")
    resp = _create_task(client, "only-tab", "task satu tab")
    assert resp.status_code == 201, resp.content
    task_id = resp.json()["task_id"]
    deadline = time.time() + 3.0
    while time.time() < deadline:
        rec = _record_of(service, task_id)
        if rec is not None and rec.queue_state == "running":
            break
        time.sleep(0.01)
    assert _record_of(service, task_id).queue_state == "running"

    # Approval task sendiri terlihat & bisa di-resolve oleh tab yang sama.
    t, _res = _spawn_pending_approval(
        service, task_id, _record_of(service, task_id).session_id
    )
    listed = client.get("/api/tasks/approvals", HTTP_X_AETHER_TAB_ID="only-tab").json()["approvals"]
    assert len(listed) == 1
    resp = client.post(
        "/api/tasks/approvals/resolve",
        data=json.dumps({"request_id": listed[0]["request_id"], "allow": True}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID="only-tab",
    )
    assert resp.status_code == 200, resp.content
    t.join(timeout=2.0)

    # Cancel task sendiri -> 200.
    resp = client.post(f"/api/tasks/{task_id}/cancel", HTTP_X_AETHER_TAB_ID="only-tab")
    assert resp.status_code == 200, resp.content
    rec = _wait_terminal(service, task_id, timeout=5.0)
    assert rec is not None
    assert rec.status == "cancelled"
    executor._release.set()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
