"""Partial tests for the BlenderCoder skeleton extension (v0.1.0).

Covers exactly:
  1. manifest.json valid (5 required fields, api_version "1");
  2. extension.py importable, importing has no side effects, tool
     ``blender.coder.status`` registered through context.tools.register on
     enable (NOT in register);
  3. blender.coder.status with FAKE subprocess: blender found (env override),
     standard install (highest version wins), version parsed;
  4. blender not found -> clear error listing tried paths + AETHER_BLENDER_EXE;
  5. timeout / executable failure -> clear error, no raw subprocess traceback;
  6. lazy tool group: blender group discovered, not sent before activation,
     sent after enable_tool_group.

No real Blender is ever launched: subprocess is patched and a guard makes a
real ``blender(.exe)`` launch fail the test.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_THIS = Path(__file__).resolve()
EXT_DIR = _THIS.parents[1]
REPO_ROOT = _THIS.parents[3]

if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

MANIFEST_PATH = EXT_DIR / "manifest.json"
EXTENSION_PATH = EXT_DIR / "extension.py"
SERVICE_PATH = EXT_DIR / "services" / "blender_service.py"
TOOLS_PATH = EXT_DIR / "tools" / "blender_tools.py"
REQUIRED_FIELDS = ("id", "name", "version", "description", "api_version")
MANIFEST_ID = "blender.coder"
TOOL_NAME = "blender.coder.status"


# --------------------------------------------------------------------------- #
# Guard: never launch real Blender in tests
# --------------------------------------------------------------------------- #
def _is_blender_executable(command) -> bool:
    try:
        parts = [str(command)] if isinstance(command, (str, bytes, Path)) else [
            str(p) for p in command
        ]
    except Exception:  # noqa: BLE001
        return False
    if not parts:
        return False
    exe = parts[0].strip().lower()
    return "blender" in exe


@pytest.fixture(autouse=True)
def _forbid_real_blender(monkeypatch):
    real_run = subprocess.run

    def _guarded_run(command, *args, **kwargs):
        if _is_blender_executable(command):
            raise AssertionError(
                f"Test mencoba menjalankan Blender asli: {command!r}. "
                "Mock subprocess tidak terpasang dengan benar."
            )
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _guarded_run, raising=True)
    yield


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    try:
        spec.loader.exec_module(module)  # type: ignore[attr-defined]
    except Exception:
        sys.modules.pop(mod_name, None)
        raise
    return module


def _service_module():
    return _load_module(SERVICE_PATH, "_blender_test_service")


# --------------------------------------------------------------------------- #
# 1. Manifest
# --------------------------------------------------------------------------- #
def test_manifest_is_valid_json_with_required_fields():
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    for field in REQUIRED_FIELDS:
        assert field in data, f"manifest.json kekurangan field '{field}'"
        assert isinstance(data[field], str) and data[field].strip()
    assert data["id"] == MANIFEST_ID
    assert data["api_version"] == "1"


def test_manifest_loads_through_core_validator():
    from agent_ai.extensions.manifest import load_manifest

    manifest = load_manifest(str(MANIFEST_PATH))
    assert manifest.id == MANIFEST_ID
    assert manifest.api_version == "1"


# --------------------------------------------------------------------------- #
# 2. Extension registration (tool NOT registered before enable)
# --------------------------------------------------------------------------- #
class _FakeToolsFacade:
    def __init__(self) -> None:
        self.registered = {}

    def register(self, tool) -> None:
        self.registered[tool.name] = tool


class _FakeConfig:
    def __init__(self) -> None:
        self.keys = {}

    def register(self, **kwargs) -> None:
        self.keys[kwargs.get("key")] = kwargs

    def get(self, key):
        return None


class _FakeContext:
    def __init__(self) -> None:
        self.tools = _FakeToolsFacade()
        self.config = _FakeConfig()
        self.services = SimpleNamespace(get=lambda *_a, **_k: None)
        self.storage = None


def _load_extension():
    return _load_module(EXTENSION_PATH, "_blender_test_extension")


def test_import_has_no_side_effects_and_register_registers_no_tool():
    mod = _load_extension()
    ext = mod.extension
    assert ext.extension_id == MANIFEST_ID
    assert ext.service is None

    ctx = _FakeContext()
    ext.register(ctx)
    assert ctx.tools.registered == {}, "register() tidak boleh mendaftarkan tool"
    assert "blender_path" in ctx.config.keys and "timeout" in ctx.config.keys


def test_enable_registers_single_namespaced_tool():
    mod = _load_extension()
    ext = mod.BlenderCoderExtension()
    ctx = _FakeContext()
    ext.register(ctx)
    ext.enable(ctx)

    # status (skeleton) + inspect (v0.2.0) + thumbnail/validate (v0.3.0)
    # + export/convert group (export_fbx_unity, export_glb, convert, batch_convert)
    # + transform group (fix_transform, fix_origin, normalize_size, center_ground)
    # + mesh group (cleanup_mesh, decimate, triangulate, smooth_shade, separate_merge)
    # + remesh / lod_create / uv_unwrap
    # + material/texture group (material_rename, texture_pack, texture_resize,
    #   vertex_color)
    assert set(ctx.tools.registered) == {
        TOOL_NAME,
        "blender.coder.inspect",
        "blender.coder.thumbnail",
        "blender.coder.validate",
        "blender.coder.export_fbx_unity",
        "blender.coder.export_glb",
        "blender.coder.convert",
        "blender.coder.batch_convert",
        "blender.coder.fix_transform",
        "blender.coder.fix_origin",
        "blender.coder.normalize_size",
        "blender.coder.center_ground",
        "blender.coder.cleanup_mesh",
        "blender.coder.decimate",
        "blender.coder.triangulate",
        "blender.coder.smooth_shade",
        "blender.coder.separate_merge",
        "blender.coder.remesh",
        "blender.coder.lod_create",
        "blender.coder.uv_unwrap",
        "blender.coder.material_rename",
        "blender.coder.texture_pack",
        "blender.coder.texture_resize",
        "blender.coder.vertex_color",
        "blender.coder.armature_inspect",
        "blender.coder.bone_rename",
        "blender.coder.weight_normalize",
        "blender.coder.weight_limit",
        "blender.coder.vertex_group_cleanup",
        "blender.coder.animation_inspect",
        "blender.coder.animation_rename",
        "blender.coder.animation_shift",
        "blender.coder.animation_scale_time",
        "blender.coder.animation_trim",
        "blender.coder.rig_auto_humanoid",
    }
    tool = ctx.tools.registered[TOOL_NAME]
    assert tool.name.startswith("blender.coder.")
    assert tool.action_class.value == "command_execution"
    assert tool.requires_approval is True
    assert tool.input_schema.get("required", []) == []


# --------------------------------------------------------------------------- #
# 3. blender.coder.status — fake subprocess
# --------------------------------------------------------------------------- #
def _fake_completed(stdout: str, returncode: int = 0, stderr: str = ""):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)


def test_status_found_via_env_override_and_version_parsed(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fake_exe = tmp_path / "blender.exe"
    fake_exe.write_text("stub", encoding="utf-8")
    monkeypatch.setenv("AETHER_BLENDER_EXE", str(fake_exe))

    calls = []

    def _fake_run(command, timeout):
        calls.append((command, timeout))
        return _fake_completed("Blender 5.3.1\n\tbuild date: 2025-01-01\n")

    monkeypatch.setattr(svc_mod, "_run_blender_cli", _fake_run)

    out = svc_mod.BlenderCoderService(timeout=30).status()
    assert out["status"] == "ok"
    assert out["available"] is True
    assert out["blender_path"] == str(fake_exe)
    assert out["version"] == "5.3.1"
    assert out["source"] == "env:AETHER_BLENDER_EXE"
    assert out["exit_code"] == 0
    # Headless + bounded timeout.
    assert calls and calls[0][0] == [str(fake_exe), "--background", "--version"]
    assert calls[0][1] == 30


def test_status_found_via_standard_install_highest_version(tmp_path, monkeypatch):
    svc_mod = _service_module()
    monkeypatch.delenv("AETHER_BLENDER_EXE", raising=False)

    base = tmp_path / "Blender Foundation"
    for version in ("Blender 4.2", "Blender 5.3"):
        folder = base / version
        folder.mkdir(parents=True)
        (folder / "blender.exe").write_text("stub", encoding="utf-8")
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path))
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path / "nope"))

    seen = {}

    def _fake_run(command, timeout):
        seen["command"] = command
        return _fake_completed("Blender 5.3.1\n")

    monkeypatch.setattr(svc_mod, "_run_blender_cli", _fake_run)
    monkeypatch.setattr(
        svc_mod.shutil, "which", lambda name: None
    )

    out = svc_mod.BlenderCoderService().status()
    assert out["status"] == "ok"
    assert out["version"] == "5.3.1"
    assert out["source"] == "standard_install"
    assert out["blender_path"].endswith(str(Path("Blender 5.3") / "blender.exe"))
    assert "--background" in seen["command"]


def test_status_not_found_lists_tried_paths_and_env_hint(tmp_path, monkeypatch):
    svc_mod = _service_module()
    monkeypatch.delenv("AETHER_BLENDER_EXE", raising=False)
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path / "kosong"))
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path / "kosong2"))
    monkeypatch.setattr(svc_mod.shutil, "which", lambda name: None)

    def _boom(*_args, **_kwargs):
        raise AssertionError("Blender tidak boleh dijalankan saat tidak ditemukan")

    monkeypatch.setattr(svc_mod, "_run_blender_cli", _boom)

    out = svc_mod.BlenderCoderService().status()
    assert out["status"] == "error"
    assert out["available"] is False
    assert out["blender_path"] == ""
    assert out["version"] == ""
    assert "AETHER_BLENDER_EXE" in out["reason"]
    assert out["searched"], "harus melaporkan jalur yang sudah dicoba"
    assert any("PATH" in entry for entry in out["searched"])


def test_status_timeout_is_clear_not_raw_traceback(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fake_exe = tmp_path / "blender.exe"
    fake_exe.write_text("stub", encoding="utf-8")
    monkeypatch.setenv("AETHER_BLENDER_EXE", str(fake_exe))

    def _fake_run(command, timeout):
        raise subprocess.TimeoutExpired(cmd=command, timeout=timeout)

    monkeypatch.setattr(svc_mod, "_run_blender_cli", _fake_run)
    out = svc_mod.BlenderCoderService(timeout=5).status()
    assert out["status"] == "timeout"
    assert out["available"] is False
    assert "5 detik" in out["reason"]


def test_status_launch_failure_is_wrapped(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fake_exe = tmp_path / "blender.exe"
    fake_exe.write_text("stub", encoding="utf-8")
    monkeypatch.setenv("AETHER_BLENDER_EXE", str(fake_exe))

    def _fake_run(command, timeout):
        raise OSError("access denied")

    monkeypatch.setattr(svc_mod, "_run_blender_cli", _fake_run)
    out = svc_mod.BlenderCoderService().status()
    assert out["status"] == "error"
    assert out["available"] is False
    assert "OSError" in out["reason"] and "AETHER_BLENDER_EXE" in out["reason"]


# --------------------------------------------------------------------------- #
# 4. Lazy tool group: blender
# --------------------------------------------------------------------------- #
def test_blender_tool_maps_to_blender_group_and_is_lazy(tmp_path):
    from agent_ai.core.executor import ToolExecutor
    from agent_ai.core.orchestrator import AgentOrchestrator
    from agent_ai.tools.registry import (
        build_registry,
        get_extension_tool_registry,
    )
    from agent_ai.tools.tool_groups import (
        ENABLE_TOOL_GROUP_NAME,
        discover_tool_groups,
        group_for_tool_name,
    )

    assert group_for_tool_name(TOOL_NAME) == "blender"

    mod = _load_extension()
    ext = mod.BlenderCoderExtension()
    ctx = _FakeContext()
    ext.register(ctx)
    ext.enable(ctx)
    tool_obj = ctx.tools.registered[TOOL_NAME]

    reg = get_extension_tool_registry()
    if not reg.has(TOOL_NAME):
        reg.register(tool_obj)

    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    registry = build_registry(root=tmp_path)
    groups = discover_tool_groups(registry)
    assert "blender" in groups and TOOL_NAME in groups["blender"]

    orch = AgentOrchestrator(
        provider=SimpleNamespace(name="stub"),
        executor=ToolExecutor(registry=registry),
    )
    names = {d.name for d in orch._tool_definitions()}
    assert TOOL_NAME not in names, "tool blender tidak boleh terkirim sebelum grup aktif"

    spec = next(
        d for d in orch._tool_definitions() if d.name == ENABLE_TOOL_GROUP_NAME
    )
    assert "blender" in spec.description

    result = registry.execute(ENABLE_TOOL_GROUP_NAME, {"group": "blender"})
    assert result["ok"] is True
    assert "blender" in result["active_groups"]

    names_after = {d.name for d in orch._tool_definitions()}
    assert TOOL_NAME in names_after
