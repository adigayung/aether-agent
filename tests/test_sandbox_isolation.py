"""Verifikasi TERARAH (partial) — TAHAP 2: isolasi tampilan & project per sandbox.

Model: sandbox = COOKIE browser + TAB ID (fondasi TAHAP 1).

Yang diuji (minimal sesuai task):
    1. 2 sandbox membuat task -> list & queue hanya miliknya sendiri.
    2. 2 sandbox memilih project aktif berbeda -> tidak saling mengubah, task
       berjalan di project sandbox masing-masing (bukan project global).
    3. Sandbox tidak bisa membuka activity/report/history task sandbox lain.
    4. SSE sandbox A tidak menerima event task sandbox B (termasuk queue).
    5. Task lama tanpa sandbox_id tidak muncul di sandbox mana pun, tapi file
       log-nya tetap ada di disk.
    6. Response task ke frontend tidak lagi mengandung sandbox_id mentah.
    7. Sandbox yang record-nya sempat dibersihkan karena heartbeat berhenti
       tetap melihat task-nya waktu aktif lagi.
    8. Pemakaian 1 tab seperti biasa tetap normal.

Jalankan:
    python -m pytest tests/test_sandbox_isolation.py -q
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from api.sandbox import (
    SANDBOX_COOKIE_NAME,
    SandboxStore,
    make_sandbox_id,
)

TTL = 2 * 60 * 60
GRACE = 2 * 60


class FakeClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def gateway(tmp_path: Path, monkeypatch):
    """Django test client + GatewayService deterministik (tanpa LLM)."""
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

    clock = FakeClock()
    store = SandboxStore(
        tmp_path / "sandboxes.json",
        ttl_seconds=TTL,
        grace_seconds=GRACE,
        clock=clock,
    )
    monkeypatch.setattr(sandbox_mod, "_default_store", store, raising=False)

    project_store = ProjectStore(db_path=tmp_path / "aether.db")
    service = services_mod.GatewayService(
        project_store=project_store, auto_execute=False, sandbox_store=store
    )
    monkeypatch.setattr(services_mod, "_default_service", service, raising=False)

    return Client(), store, clock, service, project_store, tmp_path


def _make_project(project_store, tmp_path: Path, project_id: str, name: str) -> str:
    root = tmp_path / f"proj_{project_id}"
    root.mkdir(parents=True, exist_ok=True)
    project_store.add_project_with_id(project_id, name, str(root))
    return str(root)


def _open_project(client, project_store, tmp_path, tab: str, project_id: str):
    """TAHAP 3: sandbox wajib memilih project sebelum mengirim task."""
    _make_project(project_store, tmp_path, project_id, project_id.upper())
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
    resp = client.post(
        "/api/tasks",
        data=json.dumps(body),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID=tab,
    )
    assert resp.status_code == 201, resp.content
    return resp.json()


# --------------------------------------------------------------------------- #
# 1. List task & queue dipisah per sandbox
# --------------------------------------------------------------------------- #
def test_two_sandboxes_only_see_own_tasks_in_list_and_queue(gateway):
    client, _store, _clock, _service, ps, tmp = gateway
    _open_project(client, ps, tmp, "tab-a", "proj-a")
    _open_project(client, ps, tmp, "tab-b", "proj-b")
    a = _create_task(client, "tab-a", "task A")
    b = _create_task(client, "tab-b", "task B")

    listed_a = client.get("/api/tasks", HTTP_X_AETHER_TAB_ID="tab-a").json()["tasks"]
    listed_b = client.get("/api/tasks", HTTP_X_AETHER_TAB_ID="tab-b").json()["tasks"]
    assert [t["task_id"] for t in listed_a] == [a["task_id"]]
    assert [t["task_id"] for t in listed_b] == [b["task_id"]]

    queue_a = client.get("/api/tasks/queue", HTTP_X_AETHER_TAB_ID="tab-a").json()["tasks"]
    queue_b = client.get("/api/tasks/queue", HTTP_X_AETHER_TAB_ID="tab-b").json()["tasks"]
    assert [t["task_id"] for t in queue_a] == [a["task_id"]]
    assert [t["task_id"] for t in queue_b] == [b["task_id"]]


# --------------------------------------------------------------------------- #
# 2. Active project per sandbox
# --------------------------------------------------------------------------- #
def test_active_project_is_per_sandbox_and_tasks_use_it(gateway):
    client, store, _clock, service, project_store, tmp_path = gateway
    root_a = _make_project(project_store, tmp_path, "proj-a", "Proj A")
    root_b = _make_project(project_store, tmp_path, "proj-b", "Proj B")
    # Active project GLOBAL lama (legacy) = proj-global.
    root_g = _make_project(project_store, tmp_path, "proj-g", "Proj Global")
    project_store.set_active_project("proj-g")

    resp_a = client.post(
        "/api/active-project",
        data=json.dumps({"project_id": "proj-a"}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID="tab-a",
    )
    assert resp_a.status_code == 200, resp_a.content
    resp_b = client.post(
        "/api/active-project",
        data=json.dumps({"project_id": "proj-b"}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID="tab-b",
    )
    assert resp_b.status_code == 200, resp_b.content

    # Saling tidak mengubah.
    active_a = client.get("/api/active-project", HTTP_X_AETHER_TAB_ID="tab-a").json()
    active_b = client.get("/api/active-project", HTTP_X_AETHER_TAB_ID="tab-b").json()
    assert active_a["active_project"]["id"] == "proj-a"
    assert active_b["active_project"]["id"] == "proj-b"
    # Active project global lama TIDAK dihapus/diubah oleh request bersandbox.
    assert project_store.get_active_project_id() == "proj-g"

    # Task dari tiap sandbox memakai project sandbox masing-masing.
    rec_a = _create_task(client, "tab-a", "task A")
    rec_b = _create_task(client, "tab-b", "task B")
    assert rec_a["project_id"] == "proj-a"
    assert rec_b["project_id"] == "proj-b"
    sid_a = service._tasks[rec_a["task_id"]].sandbox_id  # noqa: SLF001
    sid_b = service._tasks[rec_b["task_id"]].sandbox_id  # noqa: SLF001
    assert service._resolve_workspace_root("proj-a", sandbox_id=sid_a) == root_a
    assert service._resolve_workspace_root("proj-b", sandbox_id=sid_b) == root_b
    # Task milik sandbox TANPA active project -> TIDAK fallback ke global.
    sid_c = make_sandbox_id("browserX", "tab-c")
    store.touch("browserX", "tab-c")
    assert service._resolve_workspace_root(None, sandbox_id=sid_c) is None
    # Request TANPA identitas sandbox tetap memakai active project global.
    assert service._resolve_workspace_root(None) == root_g

    # Sandbox yang belum memilih project -> TAHAP 3: task DITOLAK eksplisit
    # (tidak lagi dibuat dengan project_id None lalu jalan diam-diam).
    resp_c = client.post(
        "/api/tasks",
        data=json.dumps({"task": "task C"}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID="tab-c",
    )
    assert resp_c.status_code == 400, resp_c.content
    assert "pilih project" in (
        (resp_c.json().get("error") or {}).get("message") or ""
    ).lower()


# --------------------------------------------------------------------------- #
# 3. Activity / report / history task sandbox lain -> 404
# --------------------------------------------------------------------------- #
def test_cannot_open_other_sandbox_task_activity_report_history(gateway):
    client, _store, _clock, service, ps, tmp = gateway
    _open_project(client, ps, tmp, "tab-a", "proj-a")
    rec_a = _create_task(client, "tab-a", "task A")
    task_a = rec_a["task_id"]

    for path in (
        f"/api/tasks/{task_a}/activity",
        f"/api/tasks/{task_a}/report",
        f"/api/tasks/history/{task_a}",
        f"/api/tasks/{task_a}",
    ):
        resp_b = client.get(path, HTTP_X_AETHER_TAB_ID="tab-b")
        assert resp_b.status_code == 404, (path, resp_b.content)
    # Pemiliknya sendiri tetap boleh (task tidak punya log -> 404 untuk
    # activity/report/history karena belum ada file log, tapi TIDAK 404
    # karena sandbox; cek /api/tasks/<id> milik sendiri = 200).
    own = client.get(f"/api/tasks/{task_a}", HTTP_X_AETHER_TAB_ID="tab-a")
    assert own.status_code == 200


# --------------------------------------------------------------------------- #
# 4. SSE dipisah per sandbox (termasuk stream queue/global)
# --------------------------------------------------------------------------- #
def test_sse_only_delivers_events_of_own_sandbox(gateway):
    from api.streaming import EventSubscription

    client, store, _clock, service, ps, tmp = gateway
    _open_project(client, ps, tmp, "tab-a", "proj-a")
    _open_project(client, ps, tmp, "tab-b", "proj-b")
    rec_a = _create_task(client, "tab-a", "task A")
    rec_b = _create_task(client, "tab-b", "task B")

    # Ambil sandbox_id asli dari TaskRecord internal.
    sid_a = service._tasks[rec_a["task_id"]].sandbox_id  # noqa: SLF001
    sid_b = service._tasks[rec_b["task_id"]].sandbox_id  # noqa: SLF001
    assert sid_a != sid_b

    sub_a = EventSubscription(
        service.sessions,
        sandbox_id=sid_a,
        sandbox_owner=service.task_sandbox_owner,
    )
    sub_a.start()
    try:
        # Event task B (milik sandbox lain) TIDAK boleh masuk.
        service.emit_event(
            service._tasks[rec_b["task_id"]].session_id,  # noqa: SLF001
            "task_started",
            task_id=rec_b["task_id"],
            payload={"x": 1},
        )
        # Event dengan task_id tak dikenal / tanpa pemilik -> TIDAK disiarkan.
        service.emit_event(
            service._tasks[rec_b["task_id"]].session_id,  # noqa: SLF001
            "task_started",
            task_id="task-tak-dikenal",
            payload={"x": 2},
        )
        # Event task A (milik sandbox A) -> lolos.
        service.emit_event(
            service._tasks[rec_a["task_id"]].session_id,  # noqa: SLF001
            "task_started",
            task_id=rec_a["task_id"],
            payload={"x": 3},
        )
        first = sub_a.get(timeout=0.5)
        assert first is not None
        assert first.task_id == rec_a["task_id"]
        assert sub_a.get(timeout=0.2) is None
    finally:
        sub_a.close()


# --------------------------------------------------------------------------- #
# 5. Task lama tanpa sandbox_id -> tak tampil di sandbox mana pun, log tetap
# --------------------------------------------------------------------------- #
def test_legacy_task_without_sandbox_hidden_everywhere_but_log_kept(gateway):
    from agent_ai.projects.aether_store import AetherProjectStore, safe_task_id

    client, _store, _clock, service, project_store, tmp_path = gateway
    root = _make_project(project_store, tmp_path, "proj-legacy", "Legacy")
    project_store.set_active_project("proj-legacy")
    # Buat task legacy tanpa identitas sandbox (perilaku lama).
    legacy = _create_task(client, "", "task legacy")  # tab kosong -> tanpa sandbox
    legacy_id = legacy["task_id"]

    # Buat file log di disk untuk task legacy itu.
    log_dir = Path(root) / ".aether" / "log"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"{safe_task_id(legacy_id)}.log"
    log_file.write_text(
        json.dumps(
            {
                "timestamp": "2024-01-01T00:00:00",
                "task_id": legacy_id,
                "event": "task_requested",
                "data": {"prompt": "task legacy"},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    # Tidak tampil di sandbox mana pun.
    for tab in ("tab-a", "tab-b"):
        _open_project(client, project_store, tmp_path, tab, f"proj-{tab}")
        _create_task(client, tab, f"task {tab}")
    for tab in ("tab-a", "tab-b"):
        listed = client.get("/api/tasks", HTTP_X_AETHER_TAB_ID=tab).json()["tasks"]
        assert all(t["task_id"] != legacy_id for t in listed)
        hist = client.get("/api/tasks/history", HTTP_X_AETHER_TAB_ID=tab).json()["tasks"]
        assert all(t["task_id"] != legacy_id for t in hist)

    # Log-nya tetap ada di disk (tidak dihapus).
    assert log_file.is_file()


# --------------------------------------------------------------------------- #
# 6. Response task ke frontend TIDAK mengandung sandbox_id mentah
# --------------------------------------------------------------------------- #
def test_task_response_has_no_raw_sandbox_id(gateway):
    client, _store, _clock, _service, ps, tmp = gateway
    _open_project(client, ps, tmp, "tab-a", "proj-a")
    rec = _create_task(client, "tab-a", "task A")
    assert "sandbox_id" not in rec
    assert "browser_id" not in rec and "tab_id" not in rec
    assert rec["sandbox_ref"] is not None

    listed = client.get("/api/tasks", HTTP_X_AETHER_TAB_ID="tab-a").json()["tasks"]
    for t in listed:
        assert "sandbox_id" not in t
        assert "browser_id" not in t
        assert "tab_id" not in t

    queue = client.get("/api/tasks/queue", HTTP_X_AETHER_TAB_ID="tab-a").json()["tasks"]
    for t in queue:
        assert "sandbox_id" not in t


# --------------------------------------------------------------------------- #
# 7. Sandbox yang record-nya dibersihkan tetap melihat task-nya saat aktif lagi
# --------------------------------------------------------------------------- #
def test_pruned_sandbox_still_sees_own_tasks_and_project_when_back(gateway):
    client, store, clock, service, project_store, tmp_path = gateway
    _make_project(project_store, tmp_path, "proj-a", "Proj A")
    client.post(
        "/api/active-project",
        data=json.dumps({"project_id": "proj-a"}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID="tab-a",
    )
    rec = _create_task(client, "tab-a", "task A")
    sid = service._tasks[rec["task_id"]].sandbox_id  # noqa: SLF001

    # Heartbeat berhenti > grace period -> record sandbox dibersihkan.
    clock.advance(GRACE + 10)
    assert store.get(sid) is None

    # Task tidak dihapus / tetap terlihat saat tab aktif kembali.
    listed = client.get("/api/tasks", HTTP_X_AETHER_TAB_ID="tab-a").json()["tasks"]
    assert [t["task_id"] for t in listed] == [rec["task_id"]]
    active = client.get("/api/active-project", HTTP_X_AETHER_TAB_ID="tab-a").json()
    assert active["active_project"]["id"] == "proj-a"


# --------------------------------------------------------------------------- #
# 8. Pemakaian 1 tab seperti biasa tetap normal
# --------------------------------------------------------------------------- #
def test_single_tab_normal_usage(gateway):
    client, _store, _clock, _service, project_store, tmp_path = gateway
    _make_project(project_store, tmp_path, "proj-a", "Proj A")
    client.post(
        "/api/active-project",
        data=json.dumps({"project_id": "proj-a"}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID="only-tab",
    )
    rec = _create_task(client, "only-tab", "task satu tab")
    assert rec["project_id"] == "proj-a"
    assert "sandbox_id" not in rec

    listed = client.get("/api/tasks", HTTP_X_AETHER_TAB_ID="only-tab").json()["tasks"]
    assert [t["task_id"] for t in listed] == [rec["task_id"]]
    queue = client.get("/api/tasks/queue", HTTP_X_AETHER_TAB_ID="only-tab").json()["tasks"]
    assert [t["task_id"] for t in queue] == [rec["task_id"]]
    own = client.get(f"/api/tasks/{rec['task_id']}", HTTP_X_AETHER_TAB_ID="only-tab")
    assert own.status_code == 200


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
