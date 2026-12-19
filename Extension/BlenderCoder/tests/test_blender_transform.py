"""Tests for the transform tool group (fix_transform, fix_origin,
normalize_size, center_ground).

Runs with a FAKE subprocess only (guard forbids launching real Blender).

Cases:
  1. every operation reaches the ONE shared script with the right op name;
  2. the output format follows the output_path extension;
  3. output same as input is rejected (source never overwritten);
  4. existing output without overwrite is rejected, with overwrite accepted;
  5. normalize_size passes target_height_m and rejects a missing/non-positive
     value; fix_origin passes mode (feet/center/bottom); fix_transform passes
     rotation_deg (three degrees X Y Z);
  6. tool schemas / wiring for the four tools.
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
TRANSFORM_SCRIPT = EXT_DIR / "scripts" / "transform_model.py"

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

OPERATIONS = (
    "fix_transform",
    "fix_origin",
    "normalize_size",
    "center_ground",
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
    return _load_module(SERVICE_PATH, "_blender_test_transform_service")


def _tools_module():
    return _load_module(TOOLS_PATH, "_blender_test_transform_tools")


def _wrapped(payload: str) -> str:
    return f"noise\n{JSON_BEGIN}\n{payload}\n{JSON_END}\n"


TRANSFORM_REPORT = (
    '{"ok": true, "report": {"operation": "fix_transform", '
    '"output_bytes": 4321, '
    '"before": {"triangles": 12, "size": [2.0, 2.0, 2.0], '
    '"bottom_center": [0.0, 0.0, -1.0]}, '
    '"after": {"triangles": 12, "size": [2.0, 2.0, 2.0], '
    '"bottom_center": [0.0, 0.0, -1.0]}, '
    '"triangles_preserved": true}}'
)

FAIL_REPORT = (
    '{"ok": false, "error_type": "RuntimeError", '
    '"error": "armature rusak", "where": "x.py:1"}'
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
        return SimpleNamespace(stdout=responder(command, timeout), stderr="", returncode=0)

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
    return _wrapped(TRANSFORM_REPORT)


# --------------------------------------------------------------------------- #
# 1 + 2. every op uses the one script, format follows the extension
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize(
    "out_name,expected_fmt",
    [("out.fbx", "fbx"), ("out.glb", "glb"), ("out.obj", "obj"), ("out.blend", "blend")],
)
def test_operation_uses_shared_script_and_extension_format(
    tmp_path, monkeypatch, operation, out_name, expected_fmt
):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    service = svc_mod.BlenderCoderService(root=tmp_path)
    kwargs = {}
    if operation == "normalize_size":
        kwargs["target_height_m"] = 1.75
    out = getattr(service, operation)(path=fbx.name, output_path=out_name, **kwargs)

    assert out["status"] == "ok", out
    assert out["operation"] == operation
    assert out["output_format"] == "." + expected_fmt
    assert out["source_untouched"] is True
    assert out["output_bytes"] == 4321
    assert out["before"]["triangles"] == out["after"]["triangles"] == 12
    assert out["triangles_preserved"] is True

    assert len(calls) == 1
    args = _script_args(calls[0])
    assert args[0] == operation
    assert args[1] == str(fbx)
    assert args[2] == str(tmp_path / out_name)
    assert args[3] == expected_fmt
    assert args[4] == ("1.75" if operation == "normalize_size" else "")
    assert TRANSFORM_SCRIPT.is_file()


# --------------------------------------------------------------------------- #
# 3. source protection
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("operation", OPERATIONS)
def test_output_same_as_input_is_rejected(tmp_path, monkeypatch, operation):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    service = svc_mod.BlenderCoderService(root=tmp_path)
    out = getattr(service, operation)(
        path=fbx.name, output_path=fbx.name, overwrite=True
    )

    assert out["status"] == "error"
    assert "sama dengan file masuk" in out["reason"]
    assert fbx.read_bytes() == b"fake-fbx"
    assert calls == []


def test_unsupported_output_extension_is_rejected(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    out = svc_mod.BlenderCoderService(root=tmp_path).center_ground(
        path=fbx.name, output_path="out.stl"
    )
    assert out["status"] == "error"
    assert ".stl" in out["reason"]
    assert calls == []


# --------------------------------------------------------------------------- #
# 4. overwrite default false
# --------------------------------------------------------------------------- #
def test_existing_output_requires_overwrite(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    existing = tmp_path / "out.glb"
    existing.write_bytes(b"old")
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    service = svc_mod.BlenderCoderService(root=tmp_path)
    refused = service.fix_transform(path=fbx.name, output_path="out.glb")
    assert refused["status"] == "error"
    assert "sudah ada" in refused["reason"]
    assert "overwrite" in refused["reason"]
    assert calls == []

    def responder(command, timeout):
        _write_output(command, b"new")
        return _wrapped(TRANSFORM_REPORT)

    _mock_blender(monkeypatch, svc_mod, responder)
    allowed = service.fix_transform(
        path=fbx.name, output_path="out.glb", overwrite=True
    )
    assert allowed["status"] == "ok"
    assert existing.read_bytes() == b"new"


# --------------------------------------------------------------------------- #
# 5. normalize_size / fix_origin / fix_transform parameters
# --------------------------------------------------------------------------- #
def test_normalize_size_passes_target_height_m(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    out = svc_mod.BlenderCoderService(root=tmp_path).normalize_size(
        path=fbx.name, output_path="out.glb", target_height_m="1.75"
    )
    assert out["status"] == "ok"
    assert _script_args(calls[0])[4] == "1.75"


def test_normalize_size_requires_target_height_m(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    out = svc_mod.BlenderCoderService(root=tmp_path).normalize_size(
        path=fbx.name, output_path="out.glb"
    )
    assert out["status"] == "error"
    assert "target_height_m" in out["reason"]
    assert calls == []


@pytest.mark.parametrize("bad", ["0", "-1", "abc"])
def test_normalize_size_rejects_bad_target_height_m(tmp_path, monkeypatch, bad):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    out = svc_mod.BlenderCoderService(root=tmp_path).normalize_size(
        path=fbx.name, output_path="out.glb", target_height_m=bad
    )
    assert out["status"] == "error"
    assert "target_height_m" in out["reason"]
    assert calls == []


def test_normalize_size_has_no_target_size_parameter(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _tools_module()
    service = svc_mod.BlenderCoderService(root=tmp_path)
    by_name = {t.name: t for t in tools_mod.build_blender_tools(service, root=tmp_path)}
    schema = by_name["blender.coder.normalize_size"].input_schema
    assert "target_size" not in schema["properties"]
    assert "target_height_m" in schema["properties"]
    assert schema["required"] == ["path", "output_path", "target_height_m"]


@pytest.mark.parametrize("mode", ["feet", "center", "bottom"])
def test_fix_origin_passes_mode(tmp_path, monkeypatch, mode):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    out = svc_mod.BlenderCoderService(root=tmp_path).fix_origin(
        path=fbx.name, output_path="out.glb", mode=mode
    )
    assert out["status"] == "ok"
    assert _script_args(calls[0])[5] == mode


def test_fix_origin_mode_defaults_to_feet(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    out = svc_mod.BlenderCoderService(root=tmp_path).fix_origin(
        path=fbx.name, output_path="out.glb"
    )
    assert out["status"] == "ok"
    assert _script_args(calls[0])[5] == "feet"


def test_fix_origin_rejects_unknown_mode(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    out = svc_mod.BlenderCoderService(root=tmp_path).fix_origin(
        path=fbx.name, output_path="out.glb", mode="top"
    )
    assert out["status"] == "error"
    assert "mode" in out["reason"]
    assert calls == []


def test_fix_transform_passes_rotation_deg(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    out = svc_mod.BlenderCoderService(root=tmp_path).fix_transform(
        path=fbx.name, output_path="out.glb", rotation_deg=[0, 0, 90]
    )
    assert out["status"] == "ok"
    assert _script_args(calls[0])[6] == "0.0,0.0,90.0"


def test_fix_transform_rotation_deg_defaults_empty(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    out = svc_mod.BlenderCoderService(root=tmp_path).fix_transform(
        path=fbx.name, output_path="out.glb"
    )
    assert out["status"] == "ok"
    assert _script_args(calls[0])[6] == ""


@pytest.mark.parametrize("bad", [[0, 0], [0, 0, 0, 0], [0, 0, "x"]])
def test_fix_transform_rejects_bad_rotation_deg(tmp_path, monkeypatch, bad):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _ok_responder)

    out = svc_mod.BlenderCoderService(root=tmp_path).fix_transform(
        path=fbx.name, output_path="out.glb", rotation_deg=bad
    )
    assert out["status"] == "error"
    assert "rotation_deg" in out["reason"]
    assert calls == []


def test_script_failure_surfaces_clear_message(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    _mock_blender(monkeypatch, svc_mod, lambda c, t: _wrapped(FAIL_REPORT))

    out = svc_mod.BlenderCoderService(root=tmp_path).fix_origin(
        path=fbx.name, output_path="out.fbx"
    )
    assert out["status"] == "error"
    assert "armature rusak" in out["reason"]
    assert "Traceback" not in out["reason"]


# --------------------------------------------------------------------------- #
# 6. tool layer wiring
# --------------------------------------------------------------------------- #
def test_tools_expose_transform_group(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _tools_module()
    fbx = _make_fbx(tmp_path)
    _mock_blender(
        monkeypatch,
        svc_mod,
        lambda c, t: (_write_output(c), _wrapped(TRANSFORM_REPORT))[1],
    )

    service = svc_mod.BlenderCoderService()
    by_name = {t.name: t for t in tools_mod.build_blender_tools(service, root=tmp_path)}
    for operation in OPERATIONS:
        name = "blender.coder." + operation
        assert name in by_name, name
        tool = by_name[name]
        assert len(tool.description) < 400
        assert tool.action_class.value == "command_execution"
        assert tool.requires_approval is True
        expected_required = ["path", "output_path"]
        if operation == "normalize_size":
            expected_required.append("target_height_m")
        assert tool.input_schema["required"] == expected_required
        assert set(tool.input_schema["properties"]) >= {"path", "output_path", "overwrite"}

    out = by_name["blender.coder.center_ground"].execute(
        path=fbx.name, output_path="out.glb"
    )
    assert out["status"] == "ok"
    assert out["operation"] == "center_ground"
    assert Path(out["output_path"]).name == "out.glb"


def test_transform_script_markers_and_53_api():
    svc_mod = _service_module()
    source = TRANSFORM_SCRIPT.read_text(encoding="utf-8")
    assert svc_mod.JSON_BEGIN in source
    assert svc_mod.JSON_END in source
    for operation in OPERATIONS:
        assert '"%s"' % operation in source
    assert "import_scene.obj" not in source
    assert "bpy.ops.wm.obj_import" in source
    assert "bpy.ops.export_scene.fbx" in source
    assert "bpy.ops.export_scene.gltf" in source
    assert "bpy.ops.wm.obj_export" in source
