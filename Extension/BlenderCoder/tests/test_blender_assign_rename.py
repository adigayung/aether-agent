"""Partial tests for texture_assign and object_rename (FAKE subprocess only).

Covers: argument validation before Blender, script args passthrough,
tool registration, and script source presence. Real Blender is never launched.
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
    '"before": {"objects": 2, "meshes": 2, "vertices": 16, "faces": 12}, '
    '"after": {"objects": 2, "meshes": 2, "vertices": 16, "faces": 12}, '
    '"detail": {"renamed_count": 1, "not_found": ["Hilang"], '
    '"material_name": "MAT_Tembok_xMin", "node_names": ["Image Texture"], '
    '"map_type": "base_color"}, "warnings": []}}'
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
            raise AssertionError(f"Test mencoba menjalankan Blender asli: {command!r}.")
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _guarded_run, raising=True)
    yield


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


def _service_module():
    return _load_module(SERVICE_PATH, "_blender_test_ar_service")


def _tools_module():
    return _load_module(TOOLS_PATH, "_blender_test_ar_tools")


def _wrapped(payload: str) -> str:
    return f"noise\n{JSON_BEGIN}\n{payload}\n{JSON_END}\n"


def _mock_blender(monkeypatch, svc_mod, payload: str = REPORT):
    fake_exe = Path(svc_mod.__file__).with_name("fake_blender.exe")
    monkeypatch.setattr(
        svc_mod.BlenderCoderService,
        "_locate",
        lambda self: (fake_exe, "test", [str(fake_exe)]),
    )
    calls = []

    def _fake_run(command, timeout):
        calls.append(list(command))
        args = command[command.index("--") + 1 :]
        out = Path(args[2])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"fake-out")
        return SimpleNamespace(stdout=_wrapped(payload), stderr="", returncode=0)

    monkeypatch.setattr(svc_mod, "_run_blender_cli", _fake_run)
    return calls


def _make_blend(tmp_path: Path, name: str = "model.blend") -> Path:
    target = tmp_path / name
    target.write_bytes(b"fake-blend")
    return target


def _make_png(tmp_path: Path, name: str = "tex.png") -> Path:
    png = tmp_path / name
    png.write_bytes(b"\x89PNG\r\n\x1a\nfakepng")
    return png


def _script_args(command):
    return command[command.index("--") + 1 :]


# --------------------------------------------------------------------------- #
# 1. texture_assign
# --------------------------------------------------------------------------- #
def test_texture_assign_passes_args_and_reports(tmp_path, monkeypatch):
    svc_mod = _service_module()
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)
    blend = _make_blend(tmp_path)
    tex = _make_png(tmp_path)

    out = service.texture_assign(
        path=blend.name, output_path="out.fbx", target="Tembok_xMin",
        image_path=tex.name, map_type="normal",
    )
    assert out["status"] == "ok", out
    assert len(calls) == 1
    args = _script_args(calls[0])
    assert args[0] == "texture_assign"
    assert args[4] == "Tembok_xMin"
    assert args[5] == str(tex.resolve())
    assert args[6] == "normal"
    assert out["map_type"] == "normal"


@pytest.mark.parametrize(
    "kwargs, needle",
    [
        ({"target": ""}, "target"),
        ({"image_path": ""}, "image_path"),
        ({"image_path": "tidak_ada.png"}, "tidak ditemukan"),
        ({"map_type": "bump"}, "tidak didukung"),
    ],
)
def test_texture_assign_validates_before_blender(
    tmp_path, monkeypatch, kwargs, needle
):
    svc_mod = _service_module()
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)
    blend = _make_blend(tmp_path)
    tex = _make_png(tmp_path)

    params = {
        "path": blend.name,
        "output_path": "out.blend",
        "target": "MAT_Tembok",
        "image_path": tex.name,
        "map_type": "base_color",
    }
    params.update(kwargs)
    out = service.texture_assign(**params)
    assert out["status"] == "error"
    assert needle in out["reason"].lower()
    assert calls == []


def test_texture_assign_accepts_multiple_outputs(tmp_path, monkeypatch):
    svc_mod = _service_module()
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)
    blend = _make_blend(tmp_path)
    tex = _make_png(tmp_path)

    out = service.texture_assign(
        path=blend.name,
        output_path="a.fbx",
        outputs=["b.glb", "c.blend"],
        target="MAT_Tembok",
        image_path=tex.name,
    )
    assert out["status"] == "ok", out
    assert Path(out["output_path"]).name == "a.fbx"
    assert [Path(p).name for p in out["outputs"]] == ["b.glb", "c.blend"]


# --------------------------------------------------------------------------- #
# 2. object_rename
# --------------------------------------------------------------------------- #
def test_object_rename_passes_pairs_and_pattern(tmp_path, monkeypatch):
    svc_mod = _service_module()
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)
    blend = _make_blend(tmp_path)

    out = service.object_rename(
        path=blend.name,
        output_path="out.fbx",
        pairs=["Tembok_xMin=Dinding_Kiri"],
        find_text="Tembok",
        replace_text="Dinding",
    )
    assert out["status"] == "ok", out
    args = _script_args(calls[0])
    assert args[0] == "object_rename"
    assert args[4] == "Tembok_xMin=Dinding_Kiri"
    assert args[5] == "Tembok"
    assert args[6] == "Dinding"


@pytest.mark.parametrize(
    "kwargs, needle",
    [
        ({"pairs": None, "find_text": ""}, "minimal satu"),
        ({"pairs": ["TanpaSamaDengan"]}, "nama_lama=nama_baru"),
        ({"pairs": ["=Baru"]}, "nama_lama"),
        ({"pairs": None, "find_text": "a=b"}, "'='"),
    ],
)
def test_object_rename_validates_before_blender(
    tmp_path, monkeypatch, kwargs, needle
):
    svc_mod = _service_module()
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)
    blend = _make_blend(tmp_path)

    params = {"path": blend.name, "output_path": "out.blend"}
    params.update(kwargs)
    out = service.object_rename(**params)
    assert out["status"] == "error"
    assert needle in out["reason"]
    assert calls == []


# --------------------------------------------------------------------------- #
# 3. tool wiring
# --------------------------------------------------------------------------- #
def test_tools_expose_assign_and_rename(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _tools_module()
    _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService()
    by_name = {
        t.name: t for t in tools_mod.build_blender_tools(service, root=tmp_path)
    }

    expected = {
        "texture_assign": (
            ["path", "output_path", "target", "image_path"],
            {"target", "image_path", "map_type", "outputs"},
        ),
        "object_rename": (
            ["path", "output_path"],
            {"pairs", "find_text", "replace_text", "outputs"},
        ),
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

    assert by_name["blender.coder.texture_assign"].input_schema["properties"][
        "map_type"
    ]["enum"] == ["base_color", "roughness", "metallic", "normal", "emission"]


def test_tool_execute_delegates_to_service(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _tools_module()
    blend = _make_blend(tmp_path)
    tex = _make_png(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)
    by_name = {
        t.name: t for t in tools_mod.build_blender_tools(service, root=tmp_path)
    }

    out = by_name["blender.coder.texture_assign"].execute(
        path=blend.name, output_path="a.fbx", target="MAT_Tembok",
        image_path=tex.name, map_type="base_color",
    )
    assert out["status"] == "ok", out
    args = _script_args(calls[0])
    assert args[0] == "texture_assign"
    assert args[4] == "MAT_Tembok"

    out = by_name["blender.coder.object_rename"].execute(
        path=blend.name, output_path="b.fbx",
        pairs=["Tembok_xMin=Dinding_Kiri"],
    )
    assert out["status"] == "ok", out
    args = _script_args(calls[1])
    assert args[0] == "object_rename"
    assert args[4] == "Tembok_xMin=Dinding_Kiri"


def test_script_contains_new_operations():
    source = MESH_SCRIPT.read_text(encoding="utf-8")
    assert '"texture_assign"' in source
    assert '"object_rename"' in source
    assert "op_texture_assign" in source
    assert "op_object_rename" in source
    assert "ShaderNodeNormalMap" in source
    assert "BSDF_PRINCIPLED" in source
