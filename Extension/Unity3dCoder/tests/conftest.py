"""Global guard for the Unity3dCoder test suite.

Aturan keras: test TIDAK BOLEH menjalankan Unity Editor asli, apalagi dengan
``-projectPath`` menunjuk ke root repo AETHER. Insiden sebelumnya: mock gagal
terpasang, lalu Unity asli jalan di ``J:\\AETHER_DI_EDIT\\aether-agent`` dan
menulis ``Library/``, ``Packages/``, ``ProjectSettings/``, ``UserSettings/``
serta ``Logs/`` ke dalam repo AETHER.

Bila sebuah test (karena salah target monkeypatch) mencoba memanggil
``subprocess.run`` / ``subprocess.Popen`` dengan executable Unity.exe, test
BERHENTI dengan AssertionError — bukan membuka Unity asli.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


def _is_unity_executable(command) -> bool:
    """True bila command menunjuk executable Unity Editor (Unity.exe)."""
    try:
        if isinstance(command, (str, bytes, Path)):
            parts = [str(command)]
        else:
            parts = [str(part) for part in command]
    except Exception:  # noqa: BLE001 - best effort
        return False
    if not parts:
        return False
    exe = parts[0].strip().lower()
    return exe.endswith("unity.exe") or exe.endswith("/unity") or exe.endswith("\\unity")


@pytest.fixture(autouse=True)
def _forbid_real_unity_launch(monkeypatch):
    """Gagalkan test yang mencoba menjalankan Unity Editor asli."""
    real_run = subprocess.run
    real_popen = subprocess.Popen

    def _guarded_run(command, *args, **kwargs):
        if _is_unity_executable(command):
            raise AssertionError(
                "Test mencoba menjalankan Unity Editor asli "
                f"(command: {command!r}). Mock CLI tidak terpasang dengan benar — "
                "test dihentikan agar Unity tidak pernah jalan di root AETHER. "
                "Perbaiki target monkeypatch (scene_tools._run_unity_cli) atau "
                "pakai FakeCli."
            )
        return real_run(command, *args, **kwargs)

    class _GuardedPopen(real_popen):  # type: ignore[misc, valid-type]
        def __init__(self, command, *args, **kwargs):
            if _is_unity_executable(command):
                raise AssertionError(
                    "Test mencoba menjalankan Unity Editor asli via Popen "
                    f"(command: {command!r}). Test dihentikan agar Unity tidak "
                    "pernah jalan di root AETHER."
                )
            super().__init__(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _guarded_run, raising=True)
    monkeypatch.setattr(subprocess, "Popen", _GuardedPopen, raising=True)
    yield
