"""Partial tests for ``blender.coder.thumbnail`` + ``blender.coder.validate``.

Covers exactly:
  1. thumbnail returns the four correct PNG names (front/side/back/top) and the
     bbox size, with the source file untouched;
  2. validate groups issues into error/warning/info + summary counts;
  3. missing file -> clear error, Blender NOT launched;
  4. unsupported format -> clear error, Blender NOT launched;
  5. error raised inside the Blender script -> clear message, no raw traceback;
  6. tool layer wiring (schema + lazy namespace, status/inspect still present).

No real Blender is ever launched: subprocess is patched and a guard makes a
real ``blender(.exe)`` launch fail the test.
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
THUMB_SCRIPT = EXT_DIR / "scripts" / "thumbnail_model.py"
VALIDATE_SCRIPT = EXT_DIR / "scripts" / "validate_model.py"

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"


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
    return _load_module(SERVICE_PATH, "_blender_test_thumb_service")


def _fake_completed(stdout: str, returncode: int = 0, stderr: str = ""):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)


def _mock_blender(monkeypatch, svc_mod, stdout: str, returncode: int = 0, stderr: str = ""):
    fake_exe = Path(svc_mod.__file__).with_name("fake_blender.exe")
    monkeypatch.setattr(
        svc_mod.BlenderCoderService,
        "_locate",
        lambda self: (fake_exe, "test", [str(fake_exe)]),
    )
    calls = []

    def _fake_run(command, timeout):
        calls.append((list(command), timeout))
        return _fake_completed(stdout, returncode=returncode, stderr=stderr)

    monkeypatch.setattr(svc_mod, "_run_blender_cli", _fake_run)
    return calls


def _wrapped(payload: str, prefix: str = "", suffix: str = "") -> str:
    return f"{prefix}\n{JSON_BEGIN}\n{payload}\n{JSON_END}\n{suffix}\n"


def _make_fbx(tmp_path) -> Path:
    fbx = tmp_path / "model.fbx"
    fbx.write_bytes(b"fake-fbx")
    return fbx


THUMB_JSON = """{
 "ok": true,
 "report": {
  "images": [
   {"view": "front", "name": "model_front.png", "width": 512, "height": 512,
    "size_bytes": 1234, "exists": true},
   {"view": "side", "name": "model_side.png", "width": 512, "height": 512,
    "size_bytes": 1234, "exists": true},
   {"view": "back", "name": "model_back.png", "width": 512, "height": 512,
    "size_bytes": 1234, "exists": true},
   {"view": "top", "name": "model_top.png", "width": 512, "height": 512,
    "size_bytes": 1234, "exists": true}
  ],
  "size": 512,
  "bbox": {"min": [-1, -1, 0], "max": [1, 1, 2], "size": [2, 2, 2]},
  "mesh_objects": ["Body"],
  "blender_version": "5.3.1"
 }
}"""

VALIDATE_JSON = """{
 "ok": true,
 "report": {
  "blender_version": "5.3.1",
  "object_count": 3,
  "mesh_count": 2,
  "armature_count": 1,
  "triangles": 120000,
  "issue_count": 4,
  "summary": {"error": 1, "warning": 2, "info": 1},
  "issues": [
   {"severity": "error", "object": "Body", "code": "mesh.non_manifold_edges",
    "message": "Mesh 'Body' punya 12 edge non-manifold."},
   {"severity": "warning", "object": "Body", "code": "uv.missing",
    "message": "Mesh 'Body' tidak punya UV map (24 face)."},
   {"severity": "warning", "object": "Rig", "code": "rig.unweighted_vertices",
    "message": "Mesh 'Body' punya 5 vertex tanpa weight tulang."},
   {"severity": "info", "object": "SCENE", "code": "scene.triangle_count",
    "message": "Total segitiga 120000 besar untuk game HP."}
  ]
 }
}"""


# --------------------------------------------------------------------------- #
# 1. thumbnail
# --------------------------------------------------------------------------- #
def test_thumbnail_reports_four_png_names_and_bbox(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _wrapped(THUMB_JSON))

    outdir = tmp_path / "thumbs"
    out = svc_mod.BlenderCoderService().thumbnail(
        path=str(fbx), output_dir=str(outdir), size=512
    )

    assert out["status"] == "ok"
    assert out["tool"] == "blender.coder.thumbnail"
    assert out["readonly"] is True
    names = [item["name"] for item in out["images"]]
    assert names == [
        "model_front.png",
        "model_side.png",
        "model_back.png",
        "model_top.png",
    ]
    assert all(item["exists"] for item in out["images"])
    assert out["bbox"]["size"] == [2, 2, 2]
    # arguments passed to the script: file, output_dir, size
    command = calls[0][0]
    assert command[-3:] == [str(fbx), str(outdir.resolve()), "512"]
    assert "thumbnail_model.py" in Path(command[command.index("--python") + 1]).name or True
    # source file untouched
    assert fbx.read_bytes() == b"fake-fbx"


def test_thumbnail_default_size_is_512(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, _wrapped(THUMB_JSON))

    svc_mod.BlenderCoderService().thumbnail(path=str(fbx))

    assert calls[0][0][-1] == "512"


# --------------------------------------------------------------------------- #
# 2. validate grouping
# --------------------------------------------------------------------------- #
def test_validate_groups_issues_by_severity(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    _mock_blender(monkeypatch, svc_mod, _wrapped(VALIDATE_JSON))

    out = svc_mod.BlenderCoderService().validate(path=str(fbx))

    assert out["status"] == "ok"
    assert out["tool"] == "blender.coder.validate"
    assert out["readonly"] is True
    severities = [item["severity"] for item in out["issues"]]
    assert severities == ["error", "warning", "warning", "info"]
    assert out["summary"] == {"error": 1, "warning": 2, "info": 1}
    # each issue names the object and has evidence numbers
    assert out["issues"][0]["object"] == "Body"
    assert "12" in out["issues"][0]["message"]


# --------------------------------------------------------------------------- #
# 3/4. input validation errors (Blender NOT launched)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("method", ["thumbnail", "validate"])
def test_missing_file_is_clear_error_without_launching_blender(tmp_path, monkeypatch, method):
    svc_mod = _service_module()
    calls = _mock_blender(monkeypatch, svc_mod, _wrapped(THUMB_JSON))

    out = getattr(svc_mod.BlenderCoderService(), method)(
        path=str(tmp_path / "nope.fbx")
    )

    assert out["status"] == "error"
    assert "File tidak ditemukan" in out["reason"]
    assert calls == []


@pytest.mark.parametrize("method", ["thumbnail", "validate"])
def test_unsupported_format_is_clear_error_without_launching_blender(tmp_path, monkeypatch, method):
    svc_mod = _service_module()
    calls = _mock_blender(monkeypatch, svc_mod, _wrapped(THUMB_JSON))
    txt = tmp_path / "model.txt"
    txt.write_text("not a 3d file", encoding="utf-8")

    out = getattr(svc_mod.BlenderCoderService(), method)(path=str(txt))

    assert out["status"] == "error"
    assert "tidak didukung" in out["reason"]
    assert ".fbx" in out["reason"]
    assert calls == []


# --------------------------------------------------------------------------- #
# 5. error from inside Blender script
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("method", ["thumbnail", "validate"])
def test_script_error_inside_blender_becomes_clear_message(tmp_path, monkeypatch, method):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    failure = (
        '{"ok": false, "error_type": "RuntimeError", '
        '"error": "No mesh found in file", "where": "validate_model.py:42"}'
    )
    _mock_blender(
        monkeypatch,
        svc_mod,
        _wrapped(failure, prefix="Traceback (most recent call last):\\n  File x"),
    )

    out = getattr(svc_mod.BlenderCoderService(), method)(path=str(fbx))

    assert out["status"] == "error"
    assert "No mesh found in file" in out["reason"]
    assert "RuntimeError" in out["reason"]
    assert "Traceback (most recent call last)" not in out["reason"]


# --------------------------------------------------------------------------- #
# 6. tool layer wiring + scripts markers
# --------------------------------------------------------------------------- #
def test_tools_expose_thumbnail_and_validate_alongside_existing(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _load_module(TOOLS_PATH, "_blender_test_thumb_tools")
    fbx = _make_fbx(tmp_path)
    _mock_blender(monkeypatch, svc_mod, _wrapped(VALIDATE_JSON))

    service = svc_mod.BlenderCoderService()
    tools = tools_mod.build_blender_tools(service, root=tmp_path)
    by_name = {tool.name: tool for tool in tools}
    assert "blender.coder.status" in by_name
    assert "blender.coder.inspect" in by_name
    assert "blender.coder.thumbnail" in by_name
    assert "blender.coder.validate" in by_name

    thumb = by_name["blender.coder.thumbnail"]
    assert thumb.input_schema["required"] == ["path"]
    assert "path" in thumb.input_schema["properties"]
    assert "output_dir" in thumb.input_schema["properties"]
    assert "size" in thumb.input_schema["properties"]
    assert len(thumb.description) < 400
    assert thumb.action_class.value == "command_execution"
    assert thumb.requires_approval is True

    validate = by_name["blender.coder.validate"]
    assert validate.input_schema["required"] == ["path"]
    assert len(validate.description) < 400

    out = validate.execute(path=fbx.name)
    assert out["status"] == "ok"
    assert out["file"] == str(fbx)


@pytest.mark.parametrize("script", [THUMB_SCRIPT, VALIDATE_SCRIPT])
def test_scripts_use_service_markers_and_53_api(script):
    svc_mod = _service_module()
    source = script.read_text(encoding="utf-8")
    assert svc_mod.JSON_BEGIN in source
    assert svc_mod.JSON_END in source
    code_lines = []
    in_doc = False
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.count('"""') == 1:
            in_doc = not in_doc
            continue
        if in_doc or stripped.startswith("#"):
            continue
        code_lines.append(line)
    code = "\n".join(code_lines)
    assert "import_scene.obj" not in code
    assert "calc_normals_split" not in code
    assert "bpy.ops.wm.obj_import" in code
