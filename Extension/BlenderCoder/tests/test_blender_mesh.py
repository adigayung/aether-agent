"""Tests for the mesh tool group (cleanup_mesh, decimate, triangulate,
smooth_shade, separate_merge).

Runs with a FAKE subprocess only (guard forbids launching real Blender).

Cases:
  1. every operation reaches the ONE shared script (scripts/mesh_model.py)
     with the right op name and arguments;
  2. output same as input is rejected; overwrite default false;
  3. decimate rejects both / neither of target_triangles + ratio and rejects
     out-of-range ratio / target_triangles;
  4. unknown smooth_shade / separate_merge modes are rejected before Blender;
  5. tool schemas / wiring for the five tools.
"""

from __future__ import annotations

import importlib.util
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

SERVICE_PATH = EXT_DIR / "services" / "blender_service.py"
TOOLS_PATH = EXT_DIR / "tools" / "blender_tools.py"
MESH_SCRIPT = EXT_DIR / "scripts" / "mesh_model.py"

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

OPERATIONS = (
    "cleanup_mesh",
    "decimate",
    "triangulate",
    "smooth_shade",
    "separate_merge",
)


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
    return "blender" in parts[0].strip().lower()


@pytest.fixture(autouse=True)
def _forbid_real_blender(monkeypatch):
    real_run = subprocess.run

    def _guarded_run(command, *args, **kwargs):
        if _is_blender_executable(command):
            raise AssertionError(
                f"Test mencoba menjalankan Blender asli: {command!r}."
            )
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _guarded_run, raising=True)
    yield


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


def _service_module():
    return _load_module(SERVICE_PATH, "_blender_test_mesh_service")


def _tools_module():
    return _load_module(TOOLS_PATH, "_blender_test_mesh_tools")


def _wrapped(payload: str) -> str:
    return f"noise\n{JSON_BEGIN}\n{payload}\n{JSON_END}\n"


MESH_REPORT = (
    '{"ok": true, "report": {"operation": "cleanup_mesh", '
    '"output_bytes": 1234, '
    '"before": {"objects": 2, "meshes": 1, "vertices": 100, "faces": 90, '
    '"triangles": 150, "ngons": 3, "materials": 1, "has_uv": true}, '
    '"after": {"objects": 2, "meshes": 1, "vertices": 80, "faces": 70, '
    '"triangles": 120, "ngons": 0, "materials": 1, "has_uv": true}, '
    '"detail": {"merged_vertices": 20}, "warnings": []}}'
)


def _mock_blender(monkeypatch, svc_mod, responder):
    fake_exe = Path(svc_mod.__file__).with_name("fake_blender.exe")
    monkeypatch.setattr(
        svc_mod.BlenderCoderService,
        "_locate",
        lambda self: (fake_exe, "test", [str(fake_exe)]),
    )
    calls = []

    def _fake_run(command, timeout):
        calls.append(list(command))
        return SimpleNamespace(
            stdout=responder(command, timeout), stderr="", returncode=0
        )

    monkeypatch.setattr(svc_mod, "_run_blender_cli", _fake_run)
    return calls


def _make_fbx(path: Path, name: str = "model.fbx") -> Path:
    target = path / name
    target.write_bytes(b"fake-fbx")
    return target


def _script_args(command):
    return command[command.index("--") + 1 :]


def _write_output(command, data: bytes = b"fake-out") -> None:
    out = Path(_script_args(command)[2])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)


def _ok_responder(command, timeout):
    _write_output(command)
    return _wrapped(MESH_REPORT)


def _call_kwargs(operation):
    if operation == "decimate":
        return {"target_triangles": 200}
    if operation == "smooth_shade":
        return {"mode": "auto", "angle_deg": 30}
    if operation == "separate_merge":
        return {"mode": "separate_loose"}
    if operation == "cleanup_mesh":
        return {"merge_distance": 0.0001}
    return {}


def _expected_arg1_arg2(operation, kw):
    if operation == "cleanup_mesh":
        return "0.0001", ""
    if operation == "decimate":
        return "200", ""
    if operation == "triangulate":
        return "", ""
    if operation == "smooth_shade":
        return "auto", "30.0"
    if operation == "separate_merge":
        return "separate_loose", ""
    return "", ""


# --------------------------------------------------------------------------- #
# 1. every op uses the one mesh script with the right args
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("operation", OPERATIONS)
def test_operation_uses_shared_mesh_script(tmp_path, monkeypatch, operation):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    service = svc_mod.BlenderCoderService(root=tmp_path)
    kw = _call_kwargs(operation)
    out = getattr(service, operation)(path=fbx.name, output_path="out.glb", **kw)

    assert out["status"] == "ok", out
    assert out["operation"] == operation
    assert out["output_format"] == ".glb"
    assert out["source_untouched"] is True

    assert len(calls) == 1
    args = _script_args(calls[0])
    assert args[0] == operation
    assert args[1] == str(fbx)
    assert args[2] == str(tmp_path / "out.glb")
    assert args[3] == "glb"
    exp1, exp2 = _expected_arg1_arg2(operation, kw)
    assert args[4] == exp1
    assert args[5] == exp2
    # the script file read by run_script is the shared mesh script
    assert MESH_SCRIPT.is_file()
    assert MESH_SCRIPT.read_text(encoding="utf-8").count('"cleanup_mesh"') >= 1


def test_mesh_script_has_markers_and_53_api():
    svc_mod = _service_module()
    source = MESH_SCRIPT.read_text(encoding="utf-8")
    assert svc_mod.JSON_BEGIN in source
    assert svc_mod.JSON_END in source
    for operation in OPERATIONS:
        assert '"%s"' % operation in source
    assert "bpy.ops.wm.obj_import" in source
    assert "bpy.ops.export_scene.fbx" in source
    assert "bpy.ops.export_scene.gltf" in source
    assert "bpy.ops.wm.obj_export" in source


# --------------------------------------------------------------------------- #
# 2. source protection + overwrite
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("operation", OPERATIONS)
def test_output_same_as_input_is_rejected(tmp_path, monkeypatch, operation):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    service = svc_mod.BlenderCoderService(root=tmp_path)
    kw = _call_kwargs(operation)
    out = getattr(service, operation)(
        path=fbx.name, output_path=fbx.name, overwrite=True, **kw
    )
    assert out["status"] == "error"
    assert "sama dengan file masuk" in out["reason"]
    assert fbx.read_bytes() == b"fake-fbx"
    assert calls == []


def test_existing_output_requires_overwrite(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    existing = tmp_path / "out.glb"
    existing.write_bytes(b"old")
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    service = svc_mod.BlenderCoderService(root=tmp_path)
    refused = service.triangulate(path=fbx.name, output_path="out.glb")
    assert refused["status"] == "error"
    assert "overwrite" in refused["reason"]
    assert calls == []

    def responder(command, timeout):
        _write_output(command, b"new")
        return _wrapped(MESH_REPORT)

    _mock_blender(monkeypatch, svc_mod, responder)
    allowed = service.triangulate(
        path=fbx.name, output_path="out.glb", overwrite=True
    )
    assert allowed["status"] == "ok"
    assert existing.read_bytes() == b"new"


# --------------------------------------------------------------------------- #
# 3. decimate argument validation
# --------------------------------------------------------------------------- #
def test_decimate_rejects_both_parameters(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)
    out = svc_mod.BlenderCoderService(root=tmp_path).decimate(
        path=fbx.name, output_path="out.glb", target_triangles=100, ratio=0.5
    )
    assert out["status"] == "error"
    assert "TEPAT SATU" in out["reason"] or "keduanya" in out["reason"]
    assert calls == []


def test_decimate_rejects_no_parameters(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)
    out = svc_mod.BlenderCoderService(root=tmp_path).decimate(
        path=fbx.name, output_path="out.glb"
    )
    assert out["status"] == "error"
    assert "TEPAT SATU" in out["reason"]
    assert calls == []


@pytest.mark.parametrize("bad", ["0", "-0.5", "1.5", "abc"])
def test_decimate_rejects_bad_ratio(tmp_path, monkeypatch, bad):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)
    out = svc_mod.BlenderCoderService(root=tmp_path).decimate(
        path=fbx.name, output_path="out.glb", ratio=bad
    )
    assert out["status"] == "error"
    assert "ratio" in out["reason"]
    assert calls == []


@pytest.mark.parametrize("bad", ["0", "-10", "abc"])
def test_decimate_rejects_bad_target_triangles(tmp_path, monkeypatch, bad):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)
    out = svc_mod.BlenderCoderService(root=tmp_path).decimate(
        path=fbx.name, output_path="out.glb", target_triangles=bad
    )
    assert out["status"] == "error"
    assert "target_triangles" in out["reason"]
    assert calls == []


def test_decimate_passes_ratio(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)
    out = svc_mod.BlenderCoderService(root=tmp_path).decimate(
        path=fbx.name, output_path="out.glb", ratio=0.25
    )
    assert out["status"] == "ok"
    args = _script_args(calls[0])
    assert args[4] == ""
    assert args[5] == "0.25"


# --------------------------------------------------------------------------- #
# 4. unknown modes rejected before Blender
# --------------------------------------------------------------------------- #
def test_smooth_shade_defaults_to_auto_30(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)
    out = svc_mod.BlenderCoderService(root=tmp_path).smooth_shade(
        path=fbx.name, output_path="out.glb"
    )
    assert out["status"] == "ok"
    args = _script_args(calls[0])
    assert args[4] == "auto"
    assert args[5] == "30.0"


def test_smooth_shade_rejects_unknown_mode(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)
    out = svc_mod.BlenderCoderService(root=tmp_path).smooth_shade(
        path=fbx.name, output_path="out.glb", mode="shiny"
    )
    assert out["status"] == "error"
    assert "mode" in out["reason"]
    assert calls == []


def test_separate_merge_rejects_unknown_mode(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)
    out = svc_mod.BlenderCoderService(root=tmp_path).separate_merge(
        path=fbx.name, output_path="out.glb", mode="explode"
    )
    assert out["status"] == "error"
    assert "mode" in out["reason"]
    assert calls == []


# --------------------------------------------------------------------------- #
# 5. tool layer wiring
# --------------------------------------------------------------------------- #
def test_tools_expose_mesh_group(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _tools_module()
    fbx = _make_fbx(tmp_path)
    _mock_blender(
        monkeypatch,
        svc_mod,
        lambda c, t: (_write_output(c), _wrapped(MESH_REPORT))[1],
    )
    service = svc_mod.BlenderCoderService()
    by_name = {t.name: t for t in tools_mod.build_blender_tools(service, root=tmp_path)}

    expected_props = {
        "cleanup_mesh": {"merge_distance"},
        "decimate": {"target_triangles", "ratio"},
        "triangulate": set(),
        "smooth_shade": {"mode", "angle_deg"},
        "separate_merge": {"mode"},
    }
    for operation in OPERATIONS:
        name = "blender.coder." + operation
        assert name in by_name, name
        tool = by_name[name]
        assert len(tool.description) < 600
        assert tool.action_class.value == "command_execution"
        assert tool.requires_approval is True
        assert tool.input_schema["required"] == ["path", "output_path"]
        props = set(tool.input_schema["properties"])
        assert props >= {"path", "output_path", "overwrite"}
        assert props >= expected_props[operation]

    out = by_name["blender.coder.separate_merge"].execute(
        path=fbx.name, output_path="out.glb", mode="separate_loose"
    )
    assert out["status"] == "ok"
    assert out["operation"] == "separate_merge"
