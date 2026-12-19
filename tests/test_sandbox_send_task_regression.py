"""Test regresi: bug "send task diam saja" setelah multitasking sandbox (TAHAP 2).

Penyebab yang dibuktikan di sini:
    Saat `GatewayService.sandbox_store` (property baru, TAHAP 2) disisipkan
    TEPAT SETELAH `@property` milik `task_executor`, dekorator `@property`
    untuk `task_executor` ikut "tergeser" sehingga `task_executor` menjadi
    METHOD biasa (bukan property). Akibatnya jalur eksekusi
    `self.task_executor.run(...)` di `_run_task_inner` melempar
    `AttributeError: 'function' object has no attribute 'run'`, task langsung
    FAILED, tidak ada event progres ke SSE, dan UI tampak diam.

Test ini menjaga:
    1. `GatewayService.task_executor` (dan `sandbox_store`) tetap PROPERTY.
    2. Jalur send task nyata 1 tab (auto_execute=True) berjalan sampai selesai
       dan event SSE milik sandbox itu diterima (task_started/task_completed).
    3. Tab baru yang belum memilih project TIDAK boleh diam tanpa keterangan:
       task harus mencapai status terminal (jalan) atau ditolak secara eksplisit.

Jalankan (partial, bukan full pytest):
    python -m pytest tests/test_sandbox_send_task_regression.py -q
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

REPO_ROOT = Path(__file__).resolve().parents[1]


class FakeClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now


class EmittingExecutor:
    """TaskExecutor palsu: emit event task_started/task_completed + sukses."""

    def __init__(self, sessions: Any) -> None:
        self.sessions = sessions
        self.calls: List[Dict[str, Any]] = []

    def run(self, prepared: Any, **kwargs: Any) -> Dict[str, Any]:
        from agent_ai.session.events import make_event

        task_id = kwargs["task_id"]
        session_id = kwargs["session_id"]
        on_status = kwargs.get("on_status")
        self.calls.append({"task_id": task_id})
        if on_status is not None:
            on_status("running", None, None)
        for event_type in ("task_started", "task_completed"):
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
    """Django test client + GatewayService dengan auto_execute=True."""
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

    root = tmp_path / "proj_a"
    root.mkdir(parents=True, exist_ok=True)
    project_store.add_project_with_id("proj-a", "Proj A", str(root))

    return Client(), store, clock, service, project_store, root


# --------------------------------------------------------------------------- #
# 0. REGRESSION INTI: task_executor harus PROPERTY (bukan method biasa)
# --------------------------------------------------------------------------- #
def test_task_executor_is_property_not_plain_method():
    """Bug macet: `@property` task_executor tergeser oleh sandbox_store.

    Bila ini gagal, atribut `self.task_executor` di `_run_task_inner` menjadi
    bound method dan `self.task_executor.run(...)` -> AttributeError.
    """
    from api.services import GatewayService

    for attr in ("task_executor", "sandbox_store", "llm_config_service", "consultant_service"):
        member = getattr(GatewayService, attr, None)
        assert isinstance(
            member, property
        ), f"GatewayService.{attr} harus @property (ditemukan {type(member)!r})"


# --------------------------------------------------------------------------- #
# 1. 1 tab normal: send task -> queue -> status bergerak -> completd + SSE
# --------------------------------------------------------------------------- #
def _wait_terminal(service, task_id: str, timeout: float = 5.0) -> Any:
    deadline = time.time() + timeout
    while time.time() < deadline:
        rec = service._tasks.get(task_id)  # noqa: SLF001
        if rec is not None and rec.status in ("completed", "failed", "cancelled"):
            return rec
        time.sleep(0.01)
    return service._tasks.get(task_id)  # noqa: SLF001


def test_single_tab_send_task_runs_to_completion_with_sse_events(gateway):
    from api.streaming import EventSubscription

    client, store, _clock, service, _ps, _root = gateway

    # 1) tab membuka project (seperti UI openProject)
    resp = client.post(
        "/api/active-project",
        data=json.dumps({"project_id": "proj-a"}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID="tab-a",
    )
    assert resp.status_code == 200, resp.content

    # 2) tab membuka SSE (seperti useEventStream), filter per sandbox
    sid_a = make_sandbox_id(
        next(r["browser_id"] for r in store.list_sandboxes() if r["tab_id"] == "tab-a"),
        "tab-a",
    )
    sub = EventSubscription(
        service.sessions,
        sandbox_id=sid_a,
        sandbox_owner=service.task_sandbox_owner,
    )
    sub.start()
    received: List[str] = []
    try:
        # 3) klik Send
        resp = client.post(
            "/api/tasks",
            data=json.dumps({"task": "halo dari tab A"}),
            content_type="application/json",
            HTTP_X_AETHER_TAB_ID="tab-a",
        )
        assert resp.status_code == 201, resp.content
        record = resp.json()
        task_id = record["task_id"]
        assert record["project_id"] == "proj-a"
        assert record["queue_state"] in ("pending", "running")

        rec = _wait_terminal(service, task_id)
        assert rec is not None
        # Penyebab macet: status harus benar-benar selesai, bukan FAILED karena
        # AttributeError 'function' object has no attribute 'run'.
        assert rec.status == "completed", f"task gagal: {rec.error!r}"
        assert rec.queue_state == "done"

        # Event SSE milik sandbox ini harus mengalir (status bergerak).
        deadline = time.time() + 2.0
        while time.time() < deadline:
            ev = sub.get(timeout=0.2)
            if ev is not None:
                received.append(getattr(ev.event_type, "value", ev.event_type))
                if "task_completed" in received:
                    break
        assert "task_started" in received
        assert "task_completed" in received
    finally:
        sub.close()

    # Task terlihat oleh tab pemiliknya di list & detail.
    listed = client.get("/api/tasks", HTTP_X_AETHER_TAB_ID="tab-a").json()["tasks"]
    assert [t["task_id"] for t in listed] == [task_id]
    own = client.get(f"/api/tasks/{task_id}", HTTP_X_AETHER_TAB_ID="tab-a")
    assert own.status_code == 200
    assert own.json()["status"] == "completed"


# --------------------------------------------------------------------------- #
# 2. Tab baru tanpa project: TIDAK boleh diam tanpa keterangan
# --------------------------------------------------------------------------- #
def test_new_tab_without_project_does_not_hang_silently(gateway):
    """Tab baru (belum memilih project) kirim task: harus ada hasil yang jelas.

    Boleh jalan (task mencapai status terminal) ATAU ditolak dengan pesan
    error yang jelas. Yang DILARANG: task menggantung pending/running tanpa
    keterangan.
    """
    client, _store, _clock, service, _ps, _root = gateway

    resp = client.post(
        "/api/tasks",
        data=json.dumps({"task": "task dari tab baru tanpa project"}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID="tab-baru",
    )
    # Ditolak dengan error jelas (4xx + pesan) juga boleh.
    if resp.status_code >= 400:
        payload = resp.json()
        message = (payload.get("error") or {}).get("message") or ""
        assert message.strip(), payload
        return

    assert resp.status_code == 201, resp.content
    task_id = resp.json()["task_id"]
    rec = _wait_terminal(service, task_id, timeout=5.0)
    assert rec is not None
    assert rec.status in ("completed", "failed", "cancelled"), (
        f"task tab tanpa project menggantung status={rec.status!r} "
        f"queue_state={rec.queue_state!r}"
    )
    assert rec.queue_state == "done"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
