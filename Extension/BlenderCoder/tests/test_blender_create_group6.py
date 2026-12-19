"""Group 6 tests: create_primitive, create_building, boolean_cut, modifier_set.

Partial test for group 6 only (not the full BlenderCoder suite).

Two kinds of cases:
  1. fake subprocess: tool schemas/wiring, service validation (apply=false
     must be .blend, output same as input rejected, repeated outputs passed).
  2. real headless Blender through the service: build a small warung, export
     FBX, inspect it, plus a real boolean_cut and a real modifier_set.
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
CREATE_SCRIPT = EXT_DIR / "scripts" / "create_model.py"

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

TOOL_NAMES = (
    "blender.coder.create_primitive",
    "blender.coder.create_building",
    "blender.coder.boolean_cut",
    "blender.coder.modifier_set",
)


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


def _service_module():
    return _load_module(SERVICE_PATH, "_blender_test_group6_service")


def _tools_module():
    return _load_module(TOOLS_PATH, "_blender_test_group6_tools")


def _wrapped(payload: str) -> str:
    return f"noise\n{JSON_BEGIN}\n{payload}\n{JSON_END}\n"


def _make_fbx(path: Path, name: str = "model.fbx") -> Path:
    target = path / name
    target.write_bytes(b"fake-fbx")
    return target


def _script_args(command):
    return command[command.index("--") + 1 :]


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
# Tool registration / schema wiring
# --------------------------------------------------------------------------- #
def test_group6_tools_are_registered_without_renaming_old_tools():
    tools_mod = _tools_module()
    tools = tools_mod.build_blender_tools(object())
    names = [t.name for t in tools]
    for name in TOOL_NAMES:
        assert name in names, f"missing tool {name}"
    # old tools still present under the same names
    assert "blender.coder.status" in names
    assert "blender.coder.inspect" in names
    assert "blender.coder.cleanup_mesh" in names
    assert "blender.coder.export_fbx_unity" in names


def test_group6_tool_schemas_have_required_fields():
    tools_mod = _tools_module()
    tools = {t.name: t for t in tools_mod.build_blender_tools(object())}
    create_prim = tools["blender.coder.create_primitive"].input_schema
    assert "jenis" in create_prim["properties"]
    assert "output_path" in create_prim["properties"]

    create_bld = tools["blender.coder.create_building"].input_schema
    for key in ("jenis", "lebar", "panjang", "pintu", "jendela",
                "output_path"):
        assert key in create_bld["properties"]

    boolean = tools["blender.coder.boolean_cut"].input_schema
    for key in ("path", "output_path", "nama", "ukuran", "posisi", "rotasi",
                "outputs"):
        assert key in boolean["properties"]
    assert "output_path" in boolean["required"]

    modifier = tools["blender.coder.modifier_set"].input_schema
    for key in ("path", "output_path", "nama", "modifier", "settings",
                "apply", "outputs"):
        assert key in modifier["properties"]


def test_create_model_script_has_markers_and_group6_operations():
    source = CREATE_SCRIPT.read_text(encoding="utf-8")
    assert JSON_BEGIN in source
    assert JSON_END in source
    for name in ("boolean_cut", "modifier_set", "create_primitive",
                 "create_building"):
        assert name in source
    for kind in ("bevel", "mirror", "array", "solidify", "subdivision"):
        assert '"%s"' % kind in source


# --------------------------------------------------------------------------- #
# Service validation (fake subprocess)
# --------------------------------------------------------------------------- #
def test_modifier_set_apply_false_rejects_fbx_and_glb(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, lambda c, t: _wrapped("{}"))

    service = svc_mod.BlenderCoderService(root=tmp_path)
    for bad_out in ("out.fbx", "out.glb"):
        out = service.modifier_set(
            path=fbx.name, nama="Tembok", modifier="bevel", apply=False,
            output_path=bad_out,
        )
        assert out["status"] == "error"
        assert ".blend" in out["reason"]
        assert "tidak menyimpan modifier" in out["reason"]
    assert calls == []


def test_modifier_set_apply_false_allows_blend(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(
        monkeypatch, svc_mod,
        lambda c, t: _wrapped('{"ok": true, "report": {"applied": false}}'),
    )

    service = svc_mod.BlenderCoderService(root=tmp_path)
    out = service.modifier_set(
        path=fbx.name, nama="Tembok", modifier="bevel",
        settings={"width": 0.05, "segments": 3}, apply=False,
        output_path="out.blend", outputs=["out2.blend"],
    )
    assert out["status"] == "ok", out
    assert out["operation"] == "modifier_set"
    assert out["outputs"] == [
        str(tmp_path / "out.blend"), str(tmp_path / "out2.blend")
    ]
    assert len(calls) == 1
    args = _script_args(calls[0])
    assert args[0] == "--operasi"
    assert args[1] == "modifier_set"
    assert "--apply" in args and args[args.index("--apply") + 1] == "tidak"
    assert args.count("--output") == 2


def test_boolean_cut_rejects_output_same_as_input(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, lambda c, t: _wrapped("{}"))

    service = svc_mod.BlenderCoderService(root=tmp_path)
    out = service.boolean_cut(
        path=fbx.name, nama="Tembok", ukuran="1,1,4", posisi="0,0,1",
        output_path=fbx.name, overwrite=True,
    )
    assert out["status"] == "error"
    assert "sama dengan file masuk" in out["reason"]
    assert calls == []


def test_boolean_cut_passes_multiple_outputs(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(
        monkeypatch, svc_mod,
        lambda c, t: _wrapped('{"ok": true, "report": {"operation": "boolean_cut"}}'),
    )

    service = svc_mod.BlenderCoderService(root=tmp_path)
    out = service.boolean_cut(
        path=fbx.name, nama="Tembok", ukuran="1,1,4", posisi="0,0,1",
        rotasi="0,0,0", output_path="cut.fbx", outputs=["cut.glb", "cut.blend"],
    )
    assert out["status"] == "ok", out
    assert len(out["outputs"]) == 3
    args = _script_args(calls[0])
    assert args[args.index("--operasi") + 1] == "boolean_cut"
    assert args[args.index("--nama") + 1] == "Tembok"
    assert args.count("--output") == 3


# --------------------------------------------------------------------------- #
# Real headless Blender (through the service, no manual blender lookup)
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


def test_real_warung_fbx_inspect_and_group6_ops(tmp_path, real_service):
    # 1. warung kecil + export FBX
    bld = real_service.create_building(
        jenis="warung", lebar=3.0, panjang=2.5, tinggi_tembok=2.4,
        pintu=["y-:0.9:2.0:tengah"], jendela=["x+:0.8:0.8:tengah:1.0"],
        output_path=str(tmp_path / "warung.fbx"),
    )
    assert bld["status"] == "ok", bld
    assert bld["object_count"] > 0
    fbx = tmp_path / "warung.fbx"
    assert fbx.is_file() and fbx.stat().st_size > 0
    print("[warung] objects=%d objects_list=%s" % (
        bld["object_count"], bld["objects"]))
    print("[warung] fbx bytes=%d" % fbx.stat().st_size)

    # 2. inspect hasil FBX
    report = real_service.inspect(path=str(fbx))
    assert report["status"] == "ok", report
    mesh_count = report.get("mesh_count") or report.get("object_count")
    print("[warung] inspect mesh_count=%s triangles=%s" % (
        mesh_count, report.get("triangles") or report.get("triangle_count")))
    assert (mesh_count or 0) >= 1

    # 3. boolean_cut beneran jalan: kotak dipotong lubang tembus
    box = real_service.create_primitive(
        jenis="balok", ukuran="2,2,2", posisi="0,0,0", nama="Kotak",
        output_path=str(tmp_path / "box.blend"),
    )
    assert box["status"] == "ok", box
    cut = real_service.boolean_cut(
        path=str(tmp_path / "box.blend"), nama="Kotak",
        ukuran="0.6,4,0.6", posisi="0,0,0",
        output_path=str(tmp_path / "box_cut.blend"),
        outputs=[str(tmp_path / "box_cut.fbx")],
    )
    assert cut["status"] == "ok", cut
    assert cut["after"]["faces"] != cut["before"]["faces"]
    assert cut.get("cutter_removed") is True
    assert "__boolean_cutter__" not in (cut.get("objects") or [])
    print("[boolean_cut] faces %s -> %s objects=%s" % (
        cut["before"]["faces"], cut["after"]["faces"], cut["objects"]))

    # 4. modifier_set beneran jalan: bevel applied
    mod = real_service.modifier_set(
        path=str(tmp_path / "box_cut.blend"), nama="Kotak",
        modifier="bevel", settings={"width": 0.05, "segments": 2},
        apply=True, output_path=str(tmp_path / "box_cut_bevel.fbx"),
    )
    assert mod["status"] == "ok", mod
    assert mod["applied"] is True
    assert mod["after"]["vertices"] > mod["before"]["vertices"]
    print("[modifier_set] before=%s after=%s modifiers=%s" % (
        mod["before"], mod["after"], mod.get("modifiers")))

    # 5. modifier_set apply=false -> .blend keeps modifier
    mod2 = real_service.modifier_set(
        path=str(tmp_path / "box_cut.blend"), nama="Kotak",
        modifier="array", settings={"count": 3, "offset": [2.5, 0, 0]},
        apply=False, output_path=str(tmp_path / "box_array.blend"),
    )
    assert mod2["status"] == "ok", mod2
    assert mod2["applied"] is False
    assert "after" in mod2 and mod2["after"]["faces"] == mod2["before"]["faces"]
    print("[modifier_set] apply=false faces unchanged, output=%s" % mod2["outputs"])


def test_real_boolean_cut_unknown_object_lists_objects(tmp_path, real_service):
    box = real_service.create_primitive(
        jenis="balok", ukuran="1,1,1", nama="Ada",
        output_path=str(tmp_path / "ada.blend"),
    )
    assert box["status"] == "ok", box
    out = real_service.boolean_cut(
        path=str(tmp_path / "ada.blend"), nama="TidakAda",
        ukuran="0.5,0.5,2", posisi="0,0,0",
        output_path=str(tmp_path / "cut.blend"),
    )
    assert out["status"] == "error"
    assert "tidak ditemukan" in out["reason"]
    assert "Ada" in out["reason"]
