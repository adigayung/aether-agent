"""Group 7 tests: import, render_preview, turntable (partial test only).

Two kinds of cases:
  1. fake subprocess: tool registration, schemas, service validation
     (output same as input rejected, overwrite guard, angle validation).
  2. real headless Blender: convert out_tmp/warung_g6.fbx -> .glb,
     render_preview isometric 512x512, turntable 8 frames.
"""

from __future__ import annotations

import importlib.util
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
RENDER_SCRIPT = EXT_DIR / "scripts" / "render_model.py"
CREATE_SCRIPT = EXT_DIR / "scripts" / "create_model.py"

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

TOOL_NAMES = (
    "blender.coder.import",
    "blender.coder.render_preview",
    "blender.coder.turntable",
)

WARUNG_FBX = REPO_ROOT / "out_tmp" / "warung_g6.fbx"


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


def _service_module():
    return _load_module(SERVICE_PATH, "_blender_test_group7_service")


def _tools_module():
    return _load_module(TOOLS_PATH, "_blender_test_group7_tools")


def _wrapped(payload: str) -> str:
    return f"noise\n{JSON_BEGIN}\n{payload}\n{JSON_END}\n"


def _make_fbx(path: Path, name: str = "model.fbx") -> Path:
    target = path / name
    target.write_bytes(b"fake-fbx")
    return target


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


# --------------------------------------------------------------------------- #
# registration / schema
# --------------------------------------------------------------------------- #
def test_group7_tools_registered_old_tools_untouched():
    tools_mod = _tools_module()
    names = [t.name for t in tools_mod.build_blender_tools(object())]
    for name in TOOL_NAMES:
        assert name in names, f"missing tool {name}"
    for old in ("blender.coder.status", "blender.coder.inspect",
                "blender.coder.create_primitive", "blender.coder.thumbnail",
                "blender.coder.convert"):
        assert old in names, f"old tool missing: {old}"


def test_group7_schemas():
    tools_mod = _tools_module()
    tools = {t.name: t for t in tools_mod.build_blender_tools(object())}

    imp = tools["blender.coder.import"].input_schema
    for key in ("path", "file", "output_path", "outputs", "skala", "overwrite"):
        assert key in imp["properties"], key

    prev = tools["blender.coder.render_preview"].input_schema
    for key in ("file", "path", "output_path", "resolusi", "sudut",
                "transparan"):
        assert key in prev["properties"], key

    turn = tools["blender.coder.turntable"].input_schema
    for key in ("file", "path", "output_dir", "frames", "resolusi"):
        assert key in turn["properties"], key


def test_scripts_have_markers():
    for script in (RENDER_SCRIPT, CREATE_SCRIPT):
        source = script.read_text(encoding="utf-8")
        assert JSON_BEGIN in source and JSON_END in source
    render_src = RENDER_SCRIPT.read_text(encoding="utf-8")
    for word in ("render_preview", "turntable", "frame_%03d.png",
                 "isometrik", "atas", "samping", "depan"):
        assert word in render_src, word
    create_src = CREATE_SCRIPT.read_text(encoding="utf-8")
    assert "import_model" in create_src and '"import"' in create_src


# --------------------------------------------------------------------------- #
# fake subprocess validation
# --------------------------------------------------------------------------- #
def test_import_rejects_output_same_as_input(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    _mock_blender(monkeypatch, svc_mod, lambda c, t: _wrapped("{}"))
    service = svc_mod.BlenderCoderService(root=tmp_path)
    out = service.import_model(path=fbx.name, output_path=fbx.name)
    assert out["status"] == "error"
    assert "tidak boleh ditimpa" in out["reason"]


def test_import_passes_skala_and_repeated_outputs(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, lambda c, t: _wrapped("{}"))
    service = svc_mod.BlenderCoderService(root=tmp_path)
    out = service.import_model(
        path=fbx.name, output_path="out.glb", outputs=["out.fbx"],
        skala=2.5,
    )
    assert out["status"] == "ok", out
    args = calls[0][calls[0].index("--") + 1:]
    assert "--operasi" in args and args[args.index("--operasi") + 1] == "import"
    assert "2.5" in args
    assert any(a.endswith("out.glb") for a in args)
    assert any(a.endswith("out.fbx") for a in args)


def test_render_preview_rejects_unknown_angle(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    _mock_blender(monkeypatch, svc_mod, lambda c, t: _wrapped("{}"))
    service = svc_mod.BlenderCoderService(root=tmp_path)
    out = service.render_preview(
        path=fbx.name, output_path="p.png", sudut="nyeleneh")
    assert out["status"] == "error"
    assert "sudut" in out["reason"]


def test_render_preview_overwrite_guard(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    (tmp_path / "p.png").write_bytes(b"x")
    _mock_blender(monkeypatch, svc_mod, lambda c, t: _wrapped("{}"))
    service = svc_mod.BlenderCoderService(root=tmp_path)
    out = service.render_preview(path=fbx.name, output_path="p.png")
    assert out["status"] == "error"
    assert "overwrite" in out["reason"]


def test_turntable_passes_frames(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(
        monkeypatch, svc_mod,
        lambda c, t: _wrapped('{"frames": 8, "images": []}'))
    service = svc_mod.BlenderCoderService(root=tmp_path)
    out = service.turntable(
        path=fbx.name, output_dir="frames", frames=8, resolusi="256")
    assert out["status"] == "ok", out
    args = calls[0][calls[0].index("--") + 1:]
    assert args[args.index("--operasi") + 1] == "turntable"
    assert args[args.index("--frames") + 1] == "8"
    assert args[args.index("--resolusi") + 1] == "256"


# --------------------------------------------------------------------------- #
# real headless Blender
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="module")
def real_service():
    svc_mod = _service_module()
    service = svc_mod.BlenderCoderService()
    status = service.status()
    if not (status.get("available") or status.get("found")
            or status.get("status") == "ok"):
        pytest.skip(f"Blender tidak tersedia: {status}")
    return service


@pytest.fixture(scope="module")
def warung_fbx(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("warung")
    target = tmp_path / "warung_g6.fbx"
    if WARUNG_FBX.is_file():
        target.write_bytes(WARUNG_FBX.read_bytes())
    else:
        pytest.skip("out_tmp/warung_g6.fbx tidak ada")
    return target


def test_real_import_fbx_to_glb(tmp_path, real_service, warung_fbx):
    out = real_service.import_model(
        path=str(warung_fbx), output_path=str(tmp_path / "warung_conv.glb"))
    assert out["status"] == "ok", out
    glb = tmp_path / "warung_conv.glb"
    assert glb.is_file() and glb.stat().st_size > 0
    assert out["mesh_count"] >= 1
    print("[import] glb bytes=%d meshes=%d objects=%s"
          % (glb.stat().st_size, out["mesh_count"], out.get("objects")))


def test_real_render_preview_isometric(tmp_path, real_service, warung_fbx):
    out = real_service.render_preview(
        path=str(warung_fbx), output_path=str(tmp_path / "preview.png"),
        resolusi="512x512", sudut="isometrik", transparan=True)
    assert out["status"] == "ok", out
    png = tmp_path / "preview.png"
    assert png.is_file() and png.stat().st_size > 0
    assert out["width"] == 512 and out["height"] == 512
    print("[render_preview] bytes=%d %dx%d"
          % (png.stat().st_size, out["width"], out["height"]))


def test_real_turntable_8_frames(tmp_path, real_service, warung_fbx):
    out_dir = tmp_path / "tt"
    out = real_service.turntable(
        path=str(warung_fbx), output_dir=str(out_dir), frames=8,
        resolusi="256x256")
    assert out["status"] == "ok", out
    frames = sorted(out_dir.glob("frame_*.png"))
    assert len(frames) == 8, [f.name for f in frames]
    assert frames[0].name == "frame_001.png"
    assert frames[-1].name == "frame_008.png"
    assert all(f.stat().st_size > 0 for f in frames)
    print("[turntable] frame_count=%d bytes=%s"
          % (len(frames), [f.stat().st_size for f in frames]))
