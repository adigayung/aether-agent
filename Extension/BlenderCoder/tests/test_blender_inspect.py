"""Partial tests for ``blender.coder.inspect`` + the shared script runner.

Covers exactly:
  1. JSON payload is picked out of Blender's mixed stdout (marker lines);
  2. inspect on a real (dummy) file path with FAKE subprocess -> full report
     shape: objects, mesh counts, UV, materials, bbox, armature bones,
     actions, images, totals, warnings;
  3. missing file -> clear error, Blender NOT launched;
  4. unsupported format -> clear error, Blender NOT launched;
  5. error raised inside the Blender script -> clear message, no raw traceback;
  6. timeout / missing JSON block -> clear error.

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
SCRIPT_PATH = EXT_DIR / "scripts" / "inspect_model.py"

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
    return _load_module(SERVICE_PATH, "_blender_test_inspect_service")


def _fake_completed(stdout: str, returncode: int = 0, stderr: str = ""):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)


def _mock_blender(monkeypatch, svc_mod, stdout: str, returncode: int = 0, stderr: str = ""):
    """Patch _locate (fake exe) + _run_blender_cli (fake output)."""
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


REPORT_JSON = """{
 "ok": true,
 "report": {
  "blender_version": "5.3.1",
  "object_count": 2,
  "objects": [
   {"name": "Body", "type": "MESH", "vertices": 8, "faces": 6,
    "triangles": 12, "ngons": 0, "has_uv": true, "uv_layers": ["UVMap"],
    "materials": ["Skin"], "scale": [1.0, 1.0, 1.0],
    "rotation_deg": [0.0, 0.0, 0.0],
    "bbox": {"min": [-1, -1, -1], "max": [1, 1, 1], "size": [2, 2, 2]}},
   {"name": "Rig", "type": "ARMATURE", "scale": [2.0, 1.0, 1.0],
    "rotation_deg": [0.0, 0.0, 90.0]}
  ],
  "armatures": [{"object": "Rig", "bone_count": 2, "bones": ["Root", "Spine"]}],
  "actions": [{"name": "Walk", "frame_start": 1.0, "frame_end": 24.0}],
  "images": {"has_textures": true, "count": 1,
             "files": [{"name": "wood", "file": "wood.png"}]},
  "overall_bbox": {"min": [-1, -1, -1], "max": [1, 1, 1], "size": [2, 2, 2]},
  "totals": {"objects": 2, "meshes": 1, "vertices": 8, "triangles": 12,
             "bones": 2, "materials": 1},
  "warnings": ["Object 'Rig' berskala (2, 1, 1), bukan (1, 1, 1)."]
 }
}"""


# --------------------------------------------------------------------------- #
# 1. JSON extraction from mixed output
# --------------------------------------------------------------------------- #
def test_json_payload_is_extracted_from_mixed_blender_output(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    noisy = "Blender 5.3.1 (hash abc)\nRead blend: file\nFBX version: 7400"
    calls = _mock_blender(
        monkeypatch,
        svc_mod,
        _wrapped(REPORT_JSON, prefix=noisy, suffix="Blender quit"),
    )

    out = svc_mod.BlenderCoderService(timeout=45).inspect(path=str(fbx))

    assert out["status"] == "ok", out
    assert out["tool"] == "blender.coder.inspect"
    assert out["file"] == str(fbx)
    assert out["format"] == ".fbx"
    assert out["readonly"] is True
    assert out["blender_version"] == "5.3.1"

    # command shape: blender --background --python <tmp> -- <file>
    command, timeout = calls[0]
    assert command[1:4] == ["--background", "--python", command[3]]
    assert command[3].endswith(".py")
    assert "--" in command
    assert command[command.index("--") + 1 :] == [str(fbx)]
    assert timeout == 45


def test_extract_json_payload_ignores_trailing_and_leading_noise():
    svc_mod = _service_module()
    payload, message = svc_mod.BlenderCoderService._extract_json_payload(
        "junk before\n" + JSON_BEGIN + '\n{"ok": true, "report": {"a": 1}}\n' + JSON_END + "\njunk after"
    )
    assert message == ""
    assert payload["report"]["a"] == 1


def test_extract_json_payload_reports_missing_markers():
    svc_mod = _service_module()
    payload, message = svc_mod.BlenderCoderService._extract_json_payload(
        "Blender crashed without printing anything"
    )
    assert payload is None
    assert JSON_BEGIN in message


# --------------------------------------------------------------------------- #
# 2. Full report shape
# --------------------------------------------------------------------------- #
def test_inspect_report_contains_objects_bones_actions_textures_warnings(
    tmp_path, monkeypatch
):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    _mock_blender(monkeypatch, svc_mod, _wrapped(REPORT_JSON, prefix="Blender 5.3.1"))

    out = svc_mod.BlenderCoderService().inspect(path=str(fbx))

    assert out["status"] == "ok"
    assert out["object_count"] == 2
    mesh = out["objects"][0]
    assert mesh["type"] == "MESH"
    assert mesh["vertices"] == 8 and mesh["faces"] == 6 and mesh["triangles"] == 12
    assert mesh["ngons"] == 0 and mesh["has_uv"] is True
    assert mesh["materials"] == ["Skin"]
    assert mesh["bbox"]["size"] == [2, 2, 2]
    assert mesh["scale"] == [1.0, 1.0, 1.0]
    assert mesh["rotation_deg"] == [0.0, 0.0, 0.0]
    assert out["armatures"][0]["bone_count"] == 2
    assert out["armatures"][0]["bones"] == ["Root", "Spine"]
    assert out["actions"][0] == {"name": "Walk", "frame_start": 1.0, "frame_end": 24.0}
    assert out["images"]["has_textures"] is True
    assert out["images"]["files"][0]["file"] == "wood.png"
    assert out["totals"]["triangles"] == 12
    assert any("berskala" in warning for warning in out["warnings"])


def test_run_script_accepts_inline_source_and_reports_payload(tmp_path, monkeypatch):
    svc_mod = _service_module()
    body = '{"ok": true, "report": {"hello": 1}}'
    calls = _mock_blender(monkeypatch, svc_mod, _wrapped(body, prefix="noise"))

    out = svc_mod.BlenderCoderService().run_script("print('x')", arguments=["a1"])

    assert out["ok"] is True
    assert out["payload"] == {"hello": 1}
    assert calls[0][0][-2:] == ["--", "a1"]


# --------------------------------------------------------------------------- #
# 3. Missing file
# --------------------------------------------------------------------------- #
def test_inspect_missing_file_is_a_clear_error_without_launching_blender(
    tmp_path, monkeypatch
):
    svc_mod = _service_module()
    calls = _mock_blender(monkeypatch, svc_mod, _wrapped(REPORT_JSON))

    missing = tmp_path / "tidak_ada.fbx"
    out = svc_mod.BlenderCoderService().inspect(path=str(missing))

    assert out["status"] == "error"
    assert out["tool"] == "blender.coder.inspect"
    assert "tidak ditemukan" in out["reason"].lower()
    assert str(missing) in out["reason"]
    assert calls == [], "Blender tidak boleh dijalankan bila file tidak ada"


def test_inspect_empty_path_is_a_clear_error():
    svc_mod = _service_module()
    out = svc_mod.BlenderCoderService().inspect(path="   ")
    assert out["status"] == "error"
    assert ".fbx" in out["reason"]


# --------------------------------------------------------------------------- #
# 4. Unsupported format
# --------------------------------------------------------------------------- #
def test_inspect_unsupported_format_is_a_clear_error_without_launching_blender(
    tmp_path, monkeypatch
):
    svc_mod = _service_module()
    calls = _mock_blender(monkeypatch, svc_mod, _wrapped(REPORT_JSON))

    weird = tmp_path / "model.stl"
    weird.write_bytes(b"fake")
    out = svc_mod.BlenderCoderService().inspect(path=str(weird))

    assert out["status"] == "error"
    assert out["format"] == ".stl"
    assert ".stl" in out["reason"]
    for supported in (".fbx", ".obj", ".gltf", ".glb", ".blend"):
        assert supported in out["reason"]
    assert calls == []


@pytest.mark.parametrize("ext", [".obj", ".gltf", ".glb", ".blend"])
def test_inspect_accepts_every_supported_format(tmp_path, monkeypatch, ext):
    svc_mod = _service_module()
    _mock_blender(monkeypatch, svc_mod, _wrapped(REPORT_JSON))
    target = tmp_path / ("model" + ext)
    target.write_bytes(b"fake")
    out = svc_mod.BlenderCoderService().inspect(path=str(target))
    assert out["status"] == "ok"
    assert out["format"] == ext


# --------------------------------------------------------------------------- #
# 5. Error raised inside the Blender script
# --------------------------------------------------------------------------- #
def test_script_error_inside_blender_becomes_clear_message(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    failure = (
        '{"ok": false, "error_type": "RuntimeError", '
        '"error": "FBX version 7400 not supported", "where": "inspect_model.py:42"}'
    )
    _mock_blender(
        monkeypatch,
        svc_mod,
        _wrapped(failure, prefix="Traceback (most recent call last):\\n  File x"),
    )

    out = svc_mod.BlenderCoderService().inspect(path=str(fbx))

    assert out["status"] == "error"
    assert out["tool"] == "blender.coder.inspect"
    assert "FBX version 7400 not supported" in out["reason"]
    assert "RuntimeError" in out["reason"]
    assert "Traceback (most recent call last)" not in out["reason"], (
        "traceback mentah tidak boleh bocor ke Agent"
    )


def test_missing_json_block_is_a_clear_error(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    _mock_blender(
        monkeypatch, svc_mod, "Blender 5.3.1\nError: Cannot read file", returncode=1
    )

    out = svc_mod.BlenderCoderService().inspect(path=str(fbx))

    assert out["status"] == "error"
    assert JSON_BEGIN in out["reason"]
    assert "Traceback" not in out["reason"]


def test_run_script_timeout_is_a_clear_error(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    monkeypatch.setattr(
        svc_mod.BlenderCoderService,
        "_locate",
        lambda self: (tmp_path / "blender.exe", "test", ["x"]),
    )

    def _timeout(command, timeout):
        raise subprocess.TimeoutExpired(cmd=command, timeout=timeout)

    monkeypatch.setattr(svc_mod, "_run_blender_cli", _timeout)

    out = svc_mod.BlenderCoderService(timeout=7).inspect(path=str(fbx))

    assert out["status"] == "timeout"
    assert "7 detik" in out["reason"]


# --------------------------------------------------------------------------- #
# 6. Tool layer wiring
# --------------------------------------------------------------------------- #
def test_inspect_tool_schema_and_service_delegation(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _load_module(TOOLS_PATH, "_blender_test_tools")
    fbx = _make_fbx(tmp_path)
    _mock_blender(monkeypatch, svc_mod, _wrapped(REPORT_JSON))

    service = svc_mod.BlenderCoderService()
    tools = tools_mod.build_blender_tools(service, root=tmp_path)
    names = [tool.name for tool in tools]
    assert "blender.coder.status" in names
    assert "blender.coder.inspect" in names

    inspect_tool = next(t for t in tools if t.name == "blender.coder.inspect")
    assert inspect_tool.input_schema["required"] == ["path"]
    assert "path" in inspect_tool.input_schema["properties"]
    assert inspect_tool.action_class.value == "command_execution"
    assert inspect_tool.requires_approval is True
    assert len(inspect_tool.description) < 400

    # executed with a relative path (root is the tmp workspace)
    out = inspect_tool.execute(path=fbx.name)
    assert out["status"] == "ok"
    assert out["file"] == str(fbx)


def test_inspect_script_matches_service_markers():
    svc_mod = _service_module()
    source = SCRIPT_PATH.read_text(encoding="utf-8")
    assert svc_mod.JSON_BEGIN in source
    assert svc_mod.JSON_END in source
    # 5.3 API, not the removed 3.x spellings (docstring/komentar diabaikan)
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
