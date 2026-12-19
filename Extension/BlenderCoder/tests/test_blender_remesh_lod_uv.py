"""Partial tests for remesh / lod_create / uv_unwrap (FAKE subprocess only).

The autouse guard forbids ever launching a real Blender; validation that must
happen before Blender runs is asserted by checking that no command was issued.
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

REPORT = (
    '{"ok": true, "report": {"output_bytes": 4096, '
    '"before": {"objects": 1, "meshes": 1, "vertices": 100, "faces": 90, '
    '"triangles": 150, "ngons": 0, "materials": 1, "has_uv": false}, '
    '"after": {"objects": 1, "meshes": 1, "vertices": 80, "faces": 70, '
    '"triangles": 120, "ngons": 0, "materials": 0, "has_uv": false}, '
    '"detail": {"lod_count": 3, "lods": []}, '
    '"warnings": ["UV hilang seluruhnya setelah operasi remesh."]}}'
)


def _is_blender_executable(command) -> bool:
    try:
        parts = (
            [str(command)]
            if isinstance(command, (str, bytes, Path))
            else [str(p) for p in command]
        )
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
    return _load_module(SERVICE_PATH, "_blender_test_rlu_service")


def _tools_module():
    return _load_module(TOOLS_PATH, "_blender_test_rlu_tools")


def _wrapped(payload: str) -> str:
    return f"noise\n{JSON_BEGIN}\n{payload}\n{JSON_END}\n"


def _mock_blender(monkeypatch, svc_mod, writer=True):
    fake_exe = Path(svc_mod.__file__).with_name("fake_blender.exe")
    monkeypatch.setattr(
        svc_mod.BlenderCoderService,
        "_locate",
        lambda self: (fake_exe, "test", [str(fake_exe)]),
    )
    calls = []

    def _fake_run(command, timeout):
        calls.append(list(command))
        if writer:
            args = command[command.index("--") + 1 :]
            if args[0] == "lod_create":
                out_dir = Path(args[2])
                out_dir.mkdir(parents=True, exist_ok=True)
                for index in range(len(args[4].split(","))):
                    (out_dir / f"model_LOD{index}.{args[3]}").write_bytes(
                        b"lod"
                    )
            else:
                out = Path(args[2])
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(b"fake-out")
        return SimpleNamespace(stdout=_wrapped(REPORT), stderr="", returncode=0)

    monkeypatch.setattr(svc_mod, "_run_blender_cli", _fake_run)
    return calls


def _make_fbx(tmp_path: Path, name: str = "model.fbx") -> Path:
    target = tmp_path / name
    target.write_bytes(b"fake-fbx")
    return target


def _script_args(command):
    return command[command.index("--") + 1 :]


# --------------------------------------------------------------------------- #
# 1. the three operations reach the shared script with the right arguments
# --------------------------------------------------------------------------- #
def test_remesh_sends_operation_and_auto_voxel(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).remesh(
        path=fbx.name, output_path="out.glb"
    )
    assert out["status"] == "ok", out
    assert out["operation"] == "remesh"
    assert out["output_format"] == ".glb"
    assert out["source_untouched"] is True
    assert out["voxel_size_m"] is None
    assert "UV hilang seluruhnya" in " ".join(out["warnings"])

    args = _script_args(calls[0])
    assert args[0] == "remesh"
    assert args[1] == str(fbx)
    assert args[2] == str(tmp_path / "out.glb")
    assert args[3] == "glb"
    assert args[4] == ""


def test_remesh_passes_voxel_size(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).remesh(
        path=fbx.name, output_path="out.glb", voxel_size_m=0.02
    )
    assert out["status"] == "ok"
    assert out["voxel_size_m"] == 0.02
    assert _script_args(calls[0])[4] == "0.02"


@pytest.mark.parametrize("bad", ["0", "-0.1", "abc"])
def test_remesh_rejects_bad_voxel_before_blender(tmp_path, monkeypatch, bad):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).remesh(
        path=fbx.name, output_path="out.glb", voxel_size_m=bad
    )
    assert out["status"] == "error"
    assert "voxel_size_m" in out["reason"]
    assert calls == []


def test_uv_unwrap_sends_operation_and_defaults(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).uv_unwrap(
        path=fbx.name, output_path="out.glb"
    )
    assert out["status"] == "ok", out
    assert out["operation"] == "uv_unwrap"
    assert out["method"] == "smart"
    assert out["margin"] == 0.003

    args = _script_args(calls[0])
    assert args[0] == "uv_unwrap"
    assert args[4] == "smart"
    assert args[5] == "0.003"


@pytest.mark.parametrize("bad", ["shiny", "sphere", "angle"])
def test_uv_unwrap_rejects_unknown_method(tmp_path, monkeypatch, bad):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).uv_unwrap(
        path=fbx.name, output_path="out.glb", method=bad
    )
    assert out["status"] == "error"
    assert "method" in out["reason"]
    assert calls == []


def test_uv_unwrap_rejects_negative_margin(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).uv_unwrap(
        path=fbx.name, output_path="out.glb", margin=-0.01
    )
    assert out["status"] == "error"
    assert "margin" in out["reason"]
    assert calls == []


def test_lod_create_sends_operation_and_ratios(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)
    out_dir = tmp_path / "lods"

    out = svc_mod.BlenderCoderService(root=tmp_path).lod_create(
        path=fbx.name, output_dir="lods"
    )
    assert out["status"] == "ok", out
    assert out["operation"] == "lod_create"
    assert out["ratios"] == [1.0, 0.5, 0.25]
    assert out["output_format"] == ".fbx"

    args = _script_args(calls[0])
    assert args[0] == "lod_create"
    assert args[1] == str(fbx)
    assert args[2] == str(out_dir)
    assert args[3] == "fbx"
    assert args[4] == "1.0,0.5,0.25"
    assert args[5] == "false"


def test_lod_create_names_follow_lod_index(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    _mock_blender(monkeypatch, svc_mod)

    svc_mod.BlenderCoderService(root=tmp_path).lod_create(
        path=fbx.name, output_dir="lods", format="glb", ratios=[1.0, 0.5, 0.1]
    )
    names = sorted(p.name for p in (tmp_path / "lods").glob("*.glb"))
    assert names == ["model_LOD0.glb", "model_LOD1.glb", "model_LOD2.glb"]


def test_lod_create_rejects_empty_ratios(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).lod_create(
        path=fbx.name, output_dir="lods", ratios=[]
    )
    assert out["status"] == "error"
    assert "kosong" in out["reason"]
    assert calls == []


@pytest.mark.parametrize("bad", [0, -0.5, 1.5, "abc"])
def test_lod_create_rejects_out_of_range_ratio(tmp_path, monkeypatch, bad):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).lod_create(
        path=fbx.name, output_dir="lods", ratios=[1.0, bad]
    )
    assert out["status"] == "error"
    assert "ratio" in out["reason"]
    assert calls == []


def test_lod_create_does_not_overwrite_source_by_default(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)
    service.lod_create(path=fbx.name, output_dir="lods", ratios=[1.0])
    assert fbx.read_bytes() == b"fake-fbx"
    # existing LOD output needs overwrite
    calls = _mock_blender(monkeypatch, svc_mod)
    refused = service.lod_create(path=fbx.name, output_dir="lods", ratios=[1.0])
    assert refused["status"] == "error"
    assert "overwrite" in refused["reason"]
    assert calls == []


# --------------------------------------------------------------------------- #
# 2. tool layer wiring
# --------------------------------------------------------------------------- #
def test_tools_expose_remesh_lod_uv(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _tools_module()
    _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService()
    by_name = {
        t.name: t for t in tools_mod.build_blender_tools(service, root=tmp_path)
    }

    expected = {
        "remesh": (["path", "output_path"], {"voxel_size_m"}),
        "uv_unwrap": (["path", "output_path"], {"method", "margin"}),
        "lod_create": (["path", "output_dir"], {"ratios", "format"}),
    }
    for operation, (required, props) in expected.items():
        name = "blender.coder." + operation
        assert name in by_name, name
        tool = by_name[name]
        assert len(tool.description) < 900
        assert tool.action_class.value == "command_execution"
        assert tool.requires_approval is True
        assert tool.input_schema["required"] == required
        assert set(tool.input_schema["properties"]) >= props | {"overwrite"}

    source = MESH_SCRIPT.read_text(encoding="utf-8")
    for op in ("remesh", "lod_create", "uv_unwrap"):
        assert '"%s"' % op in source
    assert "bpy.ops.object.voxel_remesh" in source
    assert "bpy.ops.uv.smart_project" in source


def test_tool_execute_delegates_to_service(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _tools_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)
    by_name = {
        t.name: t for t in tools_mod.build_blender_tools(service, root=tmp_path)
    }

    out = by_name["blender.coder.remesh"].execute(
        path=fbx.name, output_path="out.glb", voxel_size_m=0.05
    )
    assert out["status"] == "ok"
    assert _script_args(calls[0])[4] == "0.05"

    out = by_name["blender.coder.uv_unwrap"].execute(
        path=fbx.name, output_path="out2.glb", method="cube", margin=0.01
    )
    assert out["status"] == "ok"
    assert _script_args(calls[1])[4] == "cube"
    assert _script_args(calls[1])[5] == "0.01"

    out = by_name["blender.coder.lod_create"].execute(
        path=fbx.name, output_dir="lods"
    )
    assert out["status"] == "ok"
    assert _script_args(calls[2])[0] == "lod_create"
