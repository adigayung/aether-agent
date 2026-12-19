"""Partial tests for the material/texture group (FAKE subprocess only).

Group: material_rename, texture_pack, texture_resize, vertex_color.

The autouse guard forbids ever launching a real Blender; everything that must
be rejected before Blender runs is asserted by checking that no command was
issued at all.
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
    '{"ok": true, "report": {"output_bytes": 8192, '
    '"before": {"objects": 1, "meshes": 1, "vertices": 8, "faces": 6, '
    '"triangles": 12, "ngons": 0, "materials": 1, "has_uv": true}, '
    '"after": {"objects": 1, "meshes": 1, "vertices": 8, "faces": 6, '
    '"triangles": 12, "ngons": 0, "materials": 1, "has_uv": true}, '
    '"detail": {"renamed_count": 1, "from_name": "Material.001", '
    '"to_name": "Shirt", "material_names": ["Shirt"], '
    '"packed_count": 1, "already_packed_count": 0, '
    '"missing_textures": ["missing.png"], "texture_names": ["tex.png"], '
    '"resized_count": 1, "skipped_count": 0, "textures": [], '
    '"mode": "fill", "layer_name": "Color", "mesh_count": 1, '
    '"changed_mesh_count": 1, "color_hex": "#FF8800FF"}, '
    '"warnings": []}}'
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
    return _load_module(SERVICE_PATH, "_blender_test_mt_service")


def _tools_module():
    return _load_module(TOOLS_PATH, "_blender_test_mt_tools")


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


def _script_args(command):
    return command[command.index("--") + 1 :]


# --------------------------------------------------------------------------- #
# 1. material_rename
# --------------------------------------------------------------------------- #
def test_material_rename_passes_names_and_reports(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).material_rename(
        path=blend.name, output_path="out.blend",
        from_name="Material.001", to_name="Shirt",
    )
    assert out["status"] == "ok", out
    assert out["operation"] == "material_rename"
    assert out["source_untouched"] is True
    assert out["renamed_count"] == 1
    assert out["material_names"] == ["Shirt"]

    args = _script_args(calls[0])
    assert args[0] == "material_rename"
    assert args[4] == "Material.001"
    assert args[5] == "Shirt"


@pytest.mark.parametrize(
    "kwargs, needle",
    [
        ({"from_name": "", "to_name": "Shirt"}, "from_name"),
        ({"from_name": "Material.001", "to_name": "  "}, "to_name"),
        ({"from_name": "Same", "to_name": "Same"}, "sama"),
    ],
)
def test_material_rename_validates_before_blender(tmp_path, monkeypatch, kwargs, needle):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).material_rename(
        path=blend.name, output_path="out.blend", **kwargs
    )
    assert out["status"] == "error"
    assert needle in out["reason"].lower() or needle in out["reason"]
    assert calls == []


def test_material_rename_refuses_same_path_and_existing_output(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)

    same = service.material_rename(
        path=blend.name, output_path=blend.name,
        from_name="A", to_name="B",
    )
    assert same["status"] == "error"
    assert calls == []

    (tmp_path / "out.blend").write_bytes(b"existing")
    refused = service.material_rename(
        path=blend.name, output_path="out.blend",
        from_name="A", to_name="B",
    )
    assert refused["status"] == "error"
    assert "overwrite" in refused["reason"]
    assert calls == []
    assert blend.read_bytes() == b"fake-blend"


# --------------------------------------------------------------------------- #
# 2. texture_pack
# --------------------------------------------------------------------------- #
def test_texture_pack_only_accepts_blend_output(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).texture_pack(
        path=blend.name, output_path="out.glb"
    )
    assert out["status"] == "error"
    assert ".blend" in out["reason"]
    assert calls == []


def test_texture_pack_reports_packed_and_missing(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).texture_pack(
        path=blend.name, output_path="out.blend"
    )
    assert out["status"] == "ok", out
    assert out["packed_count"] == 1
    assert out["already_packed_count"] == 0
    assert out["missing_textures"] == ["missing.png"]
    assert out["texture_names"] == ["tex.png"]
    assert _script_args(calls[0])[0] == "texture_pack"


# --------------------------------------------------------------------------- #
# 3. texture_resize
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "max_size, needle",
    [
        (None, "max_size"),
        (32, "64 sampai 8192"),
        (16384, "64 sampai 8192"),
        (1024.5, "bilangan bulat"),
        ("abc", "bilangan bulat"),
        (True, "bilangan bulat"),
    ],
)
def test_texture_resize_validates_max_size_before_blender(
    tmp_path, monkeypatch, max_size, needle
):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).texture_resize(
        path=blend.name, output_path="out.blend", max_size=max_size
    )
    assert out["status"] == "error"
    assert needle in out["reason"]
    assert calls == []


def test_texture_resize_rejects_non_blend_output(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).texture_resize(
        path=blend.name, output_path="out.fbx", max_size=512
    )
    assert out["status"] == "error"
    assert ".blend" in out["reason"]
    assert calls == []


def test_texture_resize_passes_max_size(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).texture_resize(
        path=blend.name, output_path="out.blend", max_size=512
    )
    assert out["status"] == "ok", out
    assert out["resized_count"] == 1
    assert out["skipped_count"] == 0
    args = _script_args(calls[0])
    assert args[0] == "texture_resize"
    assert args[4] == "512"


def test_texture_resize_accepts_bounds(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)

    low = service.texture_resize(
        path=blend.name, output_path="a.blend", max_size=64
    )
    assert low["status"] == "ok", low
    high = service.texture_resize(
        path=blend.name, output_path="b.blend", max_size=8192
    )
    assert high["status"] == "ok", high
    assert _script_args(calls[0])[4] == "64"
    assert _script_args(calls[1])[4] == "8192"


# --------------------------------------------------------------------------- #
# 4. vertex_color
# --------------------------------------------------------------------------- #
def test_vertex_color_validates_mode_and_color(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)

    bad_mode = service.vertex_color(
        path=blend.name, output_path="out.blend", mode="smear",
        color_hex="#FF8800",
    )
    assert bad_mode["status"] == "error"
    assert "fill, clear" in bad_mode["reason"]

    no_color = service.vertex_color(
        path=blend.name, output_path="out.blend", mode="fill"
    )
    assert no_color["status"] == "error"
    assert "color_hex" in no_color["reason"]

    for bad in ("#FF88", "#GGGGGG", "FF8800Z", "#12345"):
        out = service.vertex_color(
            path=blend.name, output_path="out.blend", mode="fill",
            color_hex=bad,
        )
        assert out["status"] == "error", bad
        assert "color_hex" in out["reason"]
    assert calls == []


def test_vertex_color_fill_normalizes_color_and_passes_layer(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).vertex_color(
        path=blend.name, output_path="out.blend", mode="fill",
        layer_name="Paint", color_hex="#ff8800",
    )
    assert out["status"] == "ok", out
    assert out["mode"] == "fill"
    assert out["layer_name"] == "Paint"
    args = _script_args(calls[0])
    assert args[0] == "vertex_color"
    assert args[4] == "fill"
    assert args[5] == "Paint"
    assert args[6] == "#FF8800FF"
    assert out["color_hex"] == "#FF8800FF"


def test_vertex_color_clear_does_not_need_color_hex(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).vertex_color(
        path=blend.name, output_path="out.blend", mode="clear"
    )
    assert out["status"] == "ok", out
    args = _script_args(calls[0])
    assert args[4] == "clear"
    assert args[5] == "Color"
    assert args[6] == ""


# --------------------------------------------------------------------------- #
# 5. shared guards: path/extension/overwrite/source
# --------------------------------------------------------------------------- #
def test_group_rejects_bad_input_before_blender(tmp_path, monkeypatch):
    svc_mod = _service_module()
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)

    missing = service.vertex_color(
        path="nope.blend", output_path="out.blend", mode="clear"
    )
    assert missing["status"] == "error"
    assert calls == []

    odd = tmp_path / "model.txt"
    odd.write_bytes(b"x")
    bad_ext = service.texture_pack(path=odd.name, output_path="out.blend")
    assert bad_ext["status"] == "error"
    assert calls == []

    blend = _make_blend(tmp_path)
    bad_out = service.texture_pack(path=blend.name, output_path="out.exe")
    assert bad_out["status"] == "error"
    assert "didukung" in bad_out["reason"]
    assert calls == []


# --------------------------------------------------------------------------- #
# 6. tool layer wiring
# --------------------------------------------------------------------------- #
def test_tools_expose_material_texture_group(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _tools_module()
    _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService()
    by_name = {
        t.name: t for t in tools_mod.build_blender_tools(service, root=tmp_path)
    }

    expected = {
        "material_rename": (
            ["path", "output_path", "from_name", "to_name"],
            {"from_name", "to_name"},
        ),
        "texture_pack": (["path", "output_path"], set()),
        "texture_resize": (
            ["path", "output_path", "max_size"],
            {"max_size"},
        ),
        "vertex_color": (
            ["path", "output_path"],
            {"mode", "layer_name", "color_hex"},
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


def test_script_contains_new_operations():
    source = MESH_SCRIPT.read_text(encoding="utf-8")
    for op in (
        "material_rename",
        "texture_pack",
        "texture_resize",
        "vertex_color",
    ):
        assert '"%s"' % op in source, op
    assert "color_attributes" in source
    assert "image.pack" in source


def test_tool_execute_delegates_to_service(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _tools_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)
    by_name = {
        t.name: t for t in tools_mod.build_blender_tools(service, root=tmp_path)
    }

    out = by_name["blender.coder.material_rename"].execute(
        path=blend.name, output_path="a.blend",
        from_name="Material.001", to_name="Shirt",
    )
    assert out["status"] == "ok", out
    assert _script_args(calls[0])[4] == "Material.001"

    out = by_name["blender.coder.texture_pack"].execute(
        path=blend.name, output_path="b.blend"
    )
    assert out["status"] == "ok", out
    assert _script_args(calls[1])[0] == "texture_pack"

    out = by_name["blender.coder.texture_resize"].execute(
        path=blend.name, output_path="c.blend", max_size=256
    )
    assert out["status"] == "ok", out
    assert _script_args(calls[2])[4] == "256"

    out = by_name["blender.coder.vertex_color"].execute(
        path=blend.name, output_path="d.blend", mode="fill",
        layer_name="Color", color_hex="#00FF00",
    )
    assert out["status"] == "ok", out
    args = _script_args(calls[3])
    assert args[4] == "fill"
    assert args[5] == "Color"
    assert args[6] == "#00FF00FF"
