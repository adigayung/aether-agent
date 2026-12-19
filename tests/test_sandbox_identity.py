"""Verifikasi TERARAH (partial) — TAHAP 1 fondasi identitas sandbox.

Model: sandbox = COOKIE browser + TAB ID.

Yang diuji (minimal sesuai task):
    1. 2 tab berbeda (cookie sama) -> sandbox BERBEDA
    2. refresh tab (cookie sama + tab id sama) -> sandbox SAMA
    3. heartbeat memperpanjang masa aktif (sliding expiration 2 jam)
    4. heartbeat berhenti > grace period (~2 menit) -> sandbox dibersihkan
    5. task baru mencatat pemilik sandbox-nya (field tambahan `sandbox_id`)

Catatan: test ini TIDAK memverifikasi filter apa pun, karena TAHAP 1 SENGAJA
tidak memfilter list task/queue/activity/report/history/SSE.

Jalankan:
    python -m pytest tests/test_sandbox_identity.py -q
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from api.sandbox import (
    SANDBOX_COOKIE_NAME,
    TAB_ID_HEADER_NAME,
    SandboxStore,
    make_sandbox_id,
)

TTL = 2 * 60 * 60
GRACE = 2 * 60


class FakeClock:
    """Clock injectable: waktu hanya maju bila test memajukannya."""

    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def sandbox_store(tmp_path: Path):
    """SandboxStore dengan file JSON sementara + clock terkendali."""
    clock = FakeClock()
    store = SandboxStore(
        tmp_path / "sandboxes.json",
        ttl_seconds=TTL,
        grace_seconds=GRACE,
        clock=clock,
    )
    return store, clock


# --------------------------------------------------------------------------- #
# 1 & 2. Identitas sandbox: beda tab != beda sandbox, refresh = sama
# --------------------------------------------------------------------------- #
def test_two_tabs_same_browser_get_different_sandboxes(sandbox_store):
    store, clock = sandbox_store
    a = store.touch("browser1", "tab-a")
    b = store.touch("browser1", "tab-b")

    assert a["sandbox_id"] != b["sandbox_id"]
    assert a["browser_id"] == b["browser_id"] == "browser1"
    assert a["tab_id"] == "tab-a"
    assert b["tab_id"] == "tab-b"
    assert len(store.list_sandboxes()) == 2


def test_refresh_same_tab_keeps_same_sandbox(sandbox_store):
    store, clock = sandbox_store
    first = store.touch("browser1", "tab-a")
    clock.advance(5)  # refresh setelah beberapa detik
    again = store.touch("browser1", "tab-a")

    assert again["sandbox_id"] == first["sandbox_id"]
    assert again["created_at"] == first["created_at"]  # bukan record baru
    assert again["request_count"] == 2
    # Tab lain tetap sandbox terpisah.
    other = store.touch("browser1", "tab-b")
    assert other["sandbox_id"] != first["sandbox_id"]


def test_different_browser_gets_different_sandbox(sandbox_store):
    """Browser lain / incognito = cookie lain -> sandbox baru."""
    store, clock = sandbox_store
    a = store.touch("browser1", "tab-a")
    b = store.touch("browser2", "tab-a")
    assert a["sandbox_id"] != b["sandbox_id"]


# --------------------------------------------------------------------------- #
# 3. Heartbeat memperpanjang masa aktif (sliding expiration 2 jam)
# --------------------------------------------------------------------------- #
def test_heartbeat_extends_activity_window(sandbox_store):
    store, clock = sandbox_store
    rec0 = store.touch("browser1", "tab-a")
    assert rec0["expires_at"] == pytest.approx(clock.now + TTL)

    clock.advance(30)  # ~30 detik kemudian: heartbeat
    rec1 = store.touch("browser1", "tab-a", heartbeat=True)

    assert rec1["last_heartbeat_at"] == pytest.approx(clock.now)
    assert rec1["heartbeat_count"] == 1
    assert rec1["last_activity_at"] == pytest.approx(clock.now)
    # Expiry diperpanjang dari AKTIVITAS TERAKHIR (sliding 2 jam).
    assert rec1["expires_at"] == pytest.approx(clock.now + TTL)
    assert rec1["expires_at"] > rec0["expires_at"]


def test_sandbox_alive_while_heartbeat_keeps_coming(sandbox_store):
    """Heartbeat tiap 30 detik menjaga sandbox hidup walau > 2 jam berjalan."""
    store, clock = sandbox_store
    sid = make_sandbox_id("browser1", "tab-a")
    store.touch("browser1", "tab-a")

    # 3 jam berjalan, heartbeat tiap 30 detik -> sandbox TIDAK boleh mati.
    for _ in range(int((3 * 60 * 60) / 30)):
        clock.advance(30)
        store.touch("browser1", "tab-a", heartbeat=True)

    alive = store.get(sid)
    assert alive is not None
    assert alive["sandbox_id"] == sid


# --------------------------------------------------------------------------- #
# 4. Heartbeat berhenti > grace period -> sandbox dibersihkan
# --------------------------------------------------------------------------- #
def test_sandbox_removed_when_heartbeat_stops_past_grace(sandbox_store):
    store, clock = sandbox_store
    sid = make_sandbox_id("browser1", "tab-a")
    store.touch("browser1", "tab-a", heartbeat=True)

    # Masih dalam grace period -> masih hidup.
    clock.advance(GRACE - 1)
    assert store.get(sid) is not None

    # Lewat grace period -> mati dan dibersihkan dari catatan server.
    clock.advance(2)
    assert store.get(sid) is None
    assert store.list_sandboxes() == []

    # Dibersihkan juga dari file JSON (persisten, bukan cuma in-memory).
    reloaded = SandboxStore(
        store._path,  # noqa: SLF001 - verifikasi persistensi file yang sama
        ttl_seconds=TTL,
        grace_seconds=GRACE,
        clock=clock,
    )
    assert reloaded.list_sandboxes() == []


def test_closed_tab_sandbox_cleaned_but_other_tab_survives(sandbox_store):
    store, clock = sandbox_store
    store.touch("browser1", "tab-a", heartbeat=True)
    store.touch("browser1", "tab-b", heartbeat=True)
    sid_a = make_sandbox_id("browser1", "tab-a")

    # Tab A berhenti heartbeat; tab B lanjut heartbeat.
    for _ in range(5):
        clock.advance(30)
        store.touch("browser1", "tab-b", heartbeat=True)

    alive = {r["sandbox_id"] for r in store.list_sandboxes()}
    assert sid_a not in alive
    assert make_sandbox_id("browser1", "tab-b") in alive


def test_expired_ttl_also_removes_sandbox(sandbox_store):
    """Sliding expiration 2 jam: tanpa aktivitas > TTL -> mati."""
    store, clock = sandbox_store
    # Grace period dibuat besar agar yang menguji murni TTL.
    store.grace_seconds = 10 * 60 * 60
    sid = make_sandbox_id("browser1", "tab-a")
    store.touch("browser1", "tab-a")
    clock.advance(TTL + 1)
    assert store.get(sid) is None


# --------------------------------------------------------------------------- #
# 5. Gateway / HTTP: cookie dibuat backend, tab ID via header/query, task owner
# --------------------------------------------------------------------------- #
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

    # Django test client mengirim Host: testserver; tambahkan ke ALLOWED_HOSTS
    # (hardening #57 membatasi host — ini hanya untuk test, bukan produksi).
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
        project_store=project_store, auto_execute=False
    )
    monkeypatch.setattr(services_mod, "_default_service", service, raising=False)

    return Client(), store, clock, service


def test_cookie_created_when_browser_has_none(gateway):
    client, store, clock, _service = gateway
    resp = client.get(
        "/api/sandbox/heartbeat",
        HTTP_X_AETHER_TAB_ID="tab-a",
    )
    assert resp.status_code == 200
    cookie = resp.cookies.get(SANDBOX_COOKIE_NAME)
    assert cookie is not None
    assert cookie["max-age"] == TTL  # sliding expiration 2 jam
    assert cookie["httponly"]  # cookie identitas browser = HttpOnly
    # Sandbox tercatat = cookie + tab id.
    data = resp.json()
    assert data["tab_id"] == "tab-a"
    assert data["sandbox_id"] == make_sandbox_id(data["browser_id"], "tab-a")
    assert len(store.list_sandboxes()) == 1

    # Browser sudah punya cookie -> TIDAK membuat identitas baru.
    resp2 = client.get("/api/sandbox/heartbeat", HTTP_X_AETHER_TAB_ID="tab-a")
    assert resp2.json()["browser_id"] == data["browser_id"]
    assert len(store.list_sandboxes()) == 1


def test_two_tabs_over_http_are_two_sandboxes(gateway):
    client, store, _clock, _service = gateway
    r1 = client.get("/api/sandbox/heartbeat", HTTP_X_AETHER_TAB_ID="tab-a")
    r2 = client.get("/api/sandbox/heartbeat", HTTP_X_AETHER_TAB_ID="tab-b")

    assert r1.json()["browser_id"] == r2.json()["browser_id"]  # cookie sama
    assert r1.json()["sandbox_id"] != r2.json()["sandbox_id"]  # tab beda
    assert len(store.list_sandboxes()) == 2


def test_tab_id_accepted_via_query_for_sse(gateway):
    """SSE/EventSource tidak bisa kirim header -> tab id via query `tab_id`."""
    client, store, _clock, _service = gateway
    resp = client.get("/api/sandbox/heartbeat?tab_id=tab-sse")
    assert resp.status_code == 200
    assert resp.json()["tab_id"] == "tab-sse"
    assert len(store.list_sandboxes()) == 1


def test_heartbeat_over_http_extends_and_expires(gateway):
    client, store, clock, _service = gateway
    first = client.get("/api/sandbox/heartbeat", HTTP_X_AETHER_TAB_ID="tab-a")
    sid = first.json()["sandbox_id"]
    expires_1 = first.json()["sandbox"]["expires_at"]

    clock.advance(30)
    second = client.get("/api/sandbox/heartbeat", HTTP_X_AETHER_TAB_ID="tab-a")
    assert second.json()["sandbox"]["expires_at"] > expires_1
    assert second.json()["sandbox"]["heartbeat_count"] == 2

    # Heartbeat berhenti > grace period -> sandbox hilang dari catatan server.
    clock.advance(GRACE + 5)
    assert store.get(sid) is None


def test_new_task_records_sandbox_owner(gateway):
    """Task baru mencatat pemilik sandbox (internal) + response task TANPA
    sandbox_id mentah; list task dipisah per sandbox (TAHAP 2)."""
    client, _store, _clock, service = gateway
    # TAHAP 3: sandbox WAJIB memilih project dulu; tanpa project -> ditolak.
    resp = client.post(
        "/api/tasks",
        data=json.dumps({"task": "task milik tab A"}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID="tab-a",
    )
    assert resp.status_code == 400, resp.content

    # Pilih project (dibuat dari project_store test) untuk tab A dan tab B.
    from api.project_store import ProjectStore  # noqa: F401 - tipe saja
    import tempfile
    from pathlib import Path as _Path

    root = _Path(tempfile.mkdtemp(prefix="sbx_identity_proj_"))
    svc = gateway[3]
    from api.project_store import ProjectStore as _PS

    ps = None
    for attr in ("project_store",):
        cand = getattr(svc, attr, None)
        if cand is not None:
            ps = cand
    if ps is None:
        ps = getattr(svc, "_project_store", None)
    ps.add_project_with_id("proj-1", "Proj 1", str(root))
    for tab in ("tab-a", "tab-b"):
        r = client.post(
            "/api/active-project",
            data=json.dumps({"project_id": "proj-1"}),
            content_type="application/json",
            HTTP_X_AETHER_TAB_ID=tab,
        )
        assert r.status_code == 200, r.content

    resp = client.post(
        "/api/tasks",
        data=json.dumps({"task": "task milik tab A"}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID="tab-a",
    )
    assert resp.status_code == 201, resp.content
    record = resp.json()
    # TAHAP 2: sandbox_id mentah TIDAK dikirim ke frontend.
    assert "sandbox_id" not in record
    assert "sandbox_ref" in record

    # Pemilik tetap tercatat secara internal pada TaskRecord.
    stored = service._tasks[record["task_id"]]  # noqa: SLF001
    assert stored.sandbox_id is not None
    assert stored.sandbox_id.endswith(".tab-a")

    # GET /api/tasks dipisah per sandbox (TAHAP 2).
    client.post(
        "/api/tasks",
        data=json.dumps({"task": "task milik tab B"}),
        content_type="application/json",
        HTTP_X_AETHER_TAB_ID="tab-b",
    )
    listed_a = client.get("/api/tasks", HTTP_X_AETHER_TAB_ID="tab-a").json()["tasks"]
    listed_b = client.get("/api/tasks", HTTP_X_AETHER_TAB_ID="tab-b").json()["tasks"]
    assert len(listed_a) == 1 and listed_a[0]["task"] == "task milik tab A"
    assert len(listed_b) == 1 and listed_b[0]["task"] == "task milik tab B"


def test_task_without_sandbox_identity_still_works(gateway):
    """Klien tanpa cookie/tab id tetap berperilaku seperti sebelumnya."""
    client, _store, _clock, _service = gateway
    resp = client.post(
        "/api/tasks",
        data=json.dumps({"task": "task tanpa identitas"}),
        content_type="application/json",
    )
    assert resp.status_code == 201, resp.content
    assert resp.json().get("sandbox_ref") is None
    # Cookie identitas browser tetap dibuat (sliding 2 jam) oleh middleware.
    assert SANDBOX_COOKIE_NAME in resp.cookies


def test_existing_endpoints_unchanged_by_middleware(gateway):
    """Middleware TIDAK mengubah perilaku endpoint lama (1 tab = sama persis)."""
    client, _store, _clock, _service = gateway
    headers = {"HTTP_X_AETHER_TAB_ID": "tab-a"}

    health = client.get("/api/health", **headers)
    assert health.status_code == 200

    cfg = client.get("/api/config", **headers)
    assert cfg.status_code == 200

    tasks = client.get("/api/tasks", **headers)
    assert tasks.status_code == 200
    assert tasks.json() == {"tasks": []}

    queue = client.get("/api/tasks/queue", **headers)
    assert queue.status_code == 200
    assert queue.json() == {"tasks": []}

    projects = client.get("/api/projects", **headers)
    assert projects.status_code == 200


def test_tab_header_name_constant_matches_frontend_contract():
    assert TAB_ID_HEADER_NAME == "X-Aether-Tab-Id"


if __name__ == "__main__":
    import pytest as _pytest

    raise SystemExit(_pytest.main([__file__, "-q"]))
