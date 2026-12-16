"""Verifikasi fix history-500 (self-contained: server + curl + Playwright).

Satu proses: proses background yang di-spawn tool run_command ikut dihentikan
setelah command selesai, jadi server + klien harus hidup di proses yang sama.

Yang diperiksa (bukti nyata, bukan mock):
    1. curl  GET /api/tasks/history/<task_id>?project_id=...  -> 200 (dulu 500)
    2. curl  task_id tidak ada                                -> 404 JSON jelas
    3. curl  activity / report / list history                 -> 200
    4. Playwright: Tasks -> History -> buka task lama -> Agent Activity + Report
    5. Playwright: audit Network (SSE) + response 5xx
    6. Log Django: tidak ada 500 / AttributeError / Traceback
    7. File .aether/log/<task_id>.log tidak berubah (ukuran + mtime sama)

Jalankan: python scripts/check_history_500.py
Bukti ditulis ke docs/evidence/.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "web", "django_app")
BASE = "http://127.0.0.1:8480"
TASK = "56983455188546159b4a1ef003eb9cc4"          # task pada laporan 500
TASK_RENDERABLE = "0aab1bbea23e45c5ac172a7e2a3d0fe6"  # task selesai, window ada event renderable
UNKNOWN_TASK = "deadbeefdeadbeefdeadbeefdeadbeef"
PROJECT = "dc718c6b1d3241f7a437e7c93d867f87"
ORIG_ACTIVE = "49ee3a771624499e91048ced1f9d91e2"
EVID = os.path.join(ROOT, "docs", "evidence")
LOG = os.path.join(EVID, "django-server.log")
CURL_OUT = os.path.join(ROOT, ".tmp_curl_body.txt")
TASK_LOG = os.path.join(ROOT, ".aether", "log", TASK + ".log")

os.makedirs(EVID, exist_ok=True)
result: dict = {}

before_stat = os.stat(TASK_LOG)
result["task_log_before"] = {"size": before_stat.st_size, "mtime": before_stat.st_mtime}

logf = open(LOG, "wb")
proc = subprocess.Popen(
    [sys.executable, "manage.py", "runserver", "127.0.0.1:8480", "--noreload"],
    cwd=APP, stdout=logf, stderr=logf,
)


def wait_health(timeout: int = 90) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=3) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(1)
    return False


result["server_health"] = wait_health()


def curl(url: str, method: str = "GET", data=None) -> dict:
    cmd = ["curl.exe", "-s", "-m", "30", "-X", method, "-o", CURL_OUT, "-w", "%{http_code}"]
    if data is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(data)]
    cmd.append(url)
    cp = subprocess.run(cmd, capture_output=True, text=True)
    body = open(CURL_OUT, encoding="utf-8", errors="replace").read() if os.path.exists(CURL_OUT) else ""
    return {"status": cp.stdout.strip(), "body_len": len(body), "body_head": body[:180].replace("\n", " ")}


result["curl"] = {
    "history_detail_task": curl(f"{BASE}/api/tasks/history/{TASK}?project_id={PROJECT}"),
    "history_detail_unknown": curl(f"{BASE}/api/tasks/history/{UNKNOWN_TASK}?project_id={PROJECT}"),
    "history_list": curl(f"{BASE}/api/tasks/history?project_id={PROJECT}"),
    "activity": curl(f"{BASE}/api/tasks/{TASK}/activity?project_id={PROJECT}"),
    "report": curl(f"{BASE}/api/tasks/{TASK}/report?project_id={PROJECT}"),
}


def git_status_short() -> list[str]:
    cp = subprocess.run(
        ["git", "status", "--short", "--untracked-files=all"], cwd=ROOT, capture_output=True, text=True
    )
    return [l for l in cp.stdout.splitlines() if l.strip()]


result["curl"]["set_active_project"] = curl(f"{BASE}/api/active-project", "POST", {"project_id": PROJECT})

ev: dict = {}
try:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1680, "height": 1050})
        console_errors: list[str] = []
        api_responses: list[dict] = []
        seen_api: list[str] = []
        pending: dict[str, str] = {}

        page.on("console", lambda m: console_errors.append(f"[{m.type}] {m.text[:250]}") if m.type == "error" else None)
        page.on("pageerror", lambda e: console_errors.append(f"[pageerror] {str(e)[:250]}"))
        page.on("request", lambda r: (seen_api.append(r.url), pending.__setitem__(r.url, r.url)) if "/api/" in r.url else None)
        page.on("response", lambda r: api_responses.append({"status": r.status, "url": r.url}) if "/api/" in r.url else None)
        page.on("requestfinished", lambda r: pending.pop(r.url, None))
        page.on("requestfailed", lambda r: pending.pop(r.url, None))

        page.goto(BASE + "/", wait_until="load", timeout=90000)
        page.wait_for_timeout(4000)
        page.screenshot(path=os.path.join(EVID, "01-launcher.png"))

        open_btn = page.get_by_role("button", name="Open Project")
        if open_btn.count():
            open_btn.first.click()
        else:
            page.locator("tr", has_text="AETHER").first.locator("button").first.click()
        page.wait_for_selector(".nav-item", timeout=30000)
        page.wait_for_timeout(5000)
        page.screenshot(path=os.path.join(EVID, "02-workbench.png"))

        def read_changes() -> dict:
            rows = page.locator(".changes-list .file-row")
            n = rows.count()
            out = []
            for i in range(min(n, 60)):
                r = rows.nth(i)
                name = r.locator(".file-name")
                tag = r.locator(".file-status")
                out.append(
                    {
                        "status": tag.first.inner_text().strip() if tag.count() else "",
                        "path": name.first.inner_text().strip() if name.count() else "",
                    }
                )
            return {"count": n, "rows": out}

        # --- (c) Changes tampilan LIVE vs git status --short ----------------
        live_changes = read_changes()
        gs = git_status_short()
        gs_paths = []
        for line in gs:
            path = line[3:].strip().strip('"')
            if " -> " in path:
                path = path.split(" -> ", 1)[1]
            gs_paths.append(path)
        ch_paths = [c["path"] for c in live_changes["rows"] if c["path"]]
        ev["live_changes"] = {
            "count": live_changes["count"],
            "paths": ch_paths[:20],
            "git_status_paths": gs_paths[:20],
            "git_status_count": len(gs_paths),
            "paths_equal": sorted(ch_paths) == sorted(gs_paths),
            "env_in_changes": any(".env" in x for x in ch_paths),
            "env_in_git_status": any(".env" in x for x in gs_paths),
        }

        def goto_history() -> None:
            page.locator(".nav-item", has_text="Tasks").first.click()
            page.wait_for_timeout(1200)
            page.locator("button.seg-tab", has_text="History").first.click()
            page.wait_for_timeout(2500)

        def click_row(task_id: str, selector: str) -> bool:
            """Klik baris history milik task_id (identitas = .meta, BUKAN innerText
            baris: prompt task lain bisa menyebut task_id ini)."""
            return bool(
                page.evaluate(
                    """([tid, sel]) => {
                        const rows = [...document.querySelectorAll('.hist-table tbody tr')];
                        const row = rows.find(r => {
                            const meta = r.querySelector('.meta');
                            return meta && (meta.innerText || '').trim().startsWith(tid);
                        });
                        if (!row) return false;
                        const el = sel ? row.querySelector(sel) : row;
                        if (!el) return false;
                        el.click();
                        return true;
                    }""",
                    [task_id, selector],
                )
            )

        def wait_api(pattern: str, since: int, timeout: int = 25):
            end = time.time() + timeout
            while time.time() < end:
                hits = [r for r in api_responses[since:] if pattern in r["url"]]
                if hits:
                    return hits[-1]
                page.wait_for_timeout(400)
            return None

        # --- (b) HISTORY + buka task lama -----------------------------------
        goto_history()
        ev["history_rows_total"] = page.locator(".hist-table tbody tr").count()
        page.screenshot(path=os.path.join(EVID, "03-history-list.png"), full_page=True)

        since = len(api_responses)
        ev["task_row_clicked"] = click_row(TASK, "")
        ev["history_detail_call"] = wait_api(f"/api/tasks/history/{TASK}", since)
        page.wait_for_timeout(6000)

        ev["task_activity_rows_no_load_older"] = page.locator(".act-row").count()
        older = page.locator(".act-older-btn")
        ev["load_older_label"] = older.first.inner_text().strip() if older.count() else None
        if older.count():
            older.first.click()
            page.wait_for_timeout(4000)
        ev["task_activity_rows_after_load_older"] = page.locator(".act-row").count()
        act = page.locator(".act-body")
        ev["task_activity_sample"] = (
            [x.strip() for x in act.first.inner_text().splitlines() if x.strip()][:8] if act.count() else []
        )
        ch = read_changes()
        ev["task_changes"] = {
            "count": ch["count"],
            "first": ch["rows"][:5],
            "env_in_changes": any(".env" in (c["path"] or "") for c in ch["rows"]),
        }
        ev["status_chip_line"] = page.evaluate(
            "() => { const e = document.querySelector('.ws-meta'); return e ? e.innerText.replace(/\\n/g,' ') : null; }"
        )
        page.screenshot(path=os.path.join(EVID, "04-history-task-opened.png"), full_page=True)

        # --- (a) task selesai lain yang window-nya punya event renderable ---
        goto_history()
        since = len(api_responses)
        ev["renderable_row_clicked"] = click_row(TASK_RENDERABLE, "")
        ev["renderable_history_detail_call"] = wait_api(f"/api/tasks/history/{TASK_RENDERABLE}", since)
        page.wait_for_timeout(6000)
        ev["renderable_activity_rows"] = page.locator(".act-row").count()
        act2 = page.locator(".act-body")
        ev["renderable_activity_sample"] = (
            [x.strip() for x in act2.first.inner_text().splitlines() if x.strip()][:8] if act2.count() else []
        )
        ch2 = read_changes()
        ev["renderable_changes"] = {
            "count": ch2["count"],
            "first": ch2["rows"][:5],
            "env_in_changes": any(".env" in (c["path"] or "") for c in ch2["rows"]),
        }
        page.screenshot(path=os.path.join(EVID, "05-completed-task-activity.png"), full_page=True)

        # --- (b2) Report modal untuk task laporan 500 -----------------------
        goto_history()
        since = len(api_responses)
        ev["report_button_clicked"] = click_row(TASK, "button.report-btn")
        ev["report_call"] = wait_api(f"/api/tasks/{TASK}/report", since)
        page.wait_for_timeout(2500)
        modal = page.locator(".modal.report-m")
        rid = page.locator(".report-id")
        ev["report_modal_open"] = modal.count() > 0
        ev["report_modal_task_id"] = rid.first.inner_text().strip() if rid.count() else None
        ev["report_text_len"] = len(modal.first.inner_text()) if modal.count() else 0
        ev["report_text_sample"] = (
            [x.strip() for x in modal.first.inner_text().splitlines() if x.strip()][:6] if modal.count() else []
        )
        page.screenshot(path=os.path.join(EVID, "06-history-report.png"), full_page=True)

        # --- (e)/(d) SSE + 5xx audit ----------------------------------------
        ev["sse_urls_seen"] = sorted({u for u in seen_api if "/api/events" in u})
        ev["open_sse_task_scoped"] = sorted([u for u in pending if "/api/events" in u and "task_id=" in u])
        ev["open_sse_global"] = sorted([u for u in pending if u.rstrip("/").endswith("/api/events")])
        ev["api_5xx"] = [r for r in api_responses if r["status"] >= 500]
        ev["history_detail_responses"] = [r for r in api_responses if "/api/tasks/history/" in r["url"]][:12]
        ev["console_errors"] = console_errors[:10]
        browser.close()
except Exception as exc:  # noqa: BLE001
    ev["playwright_error"] = f"{type(exc).__name__}: {exc}"

result["playwright"] = ev

result["curl"]["restore_active_project"] = curl(f"{BASE}/api/active-project", "POST", {"project_id": ORIG_ACTIVE})
result["git_status_short_after"] = git_status_short()

after_stat = os.stat(TASK_LOG)
result["task_log_after"] = {"size": after_stat.st_size, "mtime": after_stat.st_mtime}
result["task_log_unchanged"] = (
    result["task_log_before"]["size"] == result["task_log_after"]["size"]
    and result["task_log_before"]["mtime"] == result["task_log_after"]["mtime"]
)

time.sleep(1)
logf.flush()
log_text = open(LOG, encoding="utf-8", errors="replace").read() if os.path.exists(LOG) else ""
result["django_log_lines"] = len(log_text.splitlines())
result["django_log_500_lines"] = [l for l in log_text.splitlines() if " 500 " in l][:10]
result["django_log_attributeerror_lines"] = [l for l in log_text.splitlines() if "AttributeError" in l][:10]
result["django_log_traceback_lines"] = [l for l in log_text.splitlines() if "Traceback" in l][:10]
result["django_log_history_lines"] = [l for l in log_text.splitlines() if "/api/tasks/history" in l][:14]

try:
    proc.terminate()
    proc.wait(timeout=10)
except Exception:
    proc.kill()

out_path = os.path.join(EVID, "history-500-verification.json")
with open(out_path, "w", encoding="utf-8") as fh:
    json.dump(result, fh, indent=2, ensure_ascii=False)

print(json.dumps(result, indent=2, ensure_ascii=True))
print("\nWROTE", out_path)
