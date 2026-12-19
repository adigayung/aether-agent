"""Partial tests for the export / convert tool group (export_fbx_unity,
export_glb, convert, batch_convert).

Runs with a FAKE subprocess only (guard forbids launching real Blender).

Cases:
  1. convert picks the export path from the output_path extension;
  2. unsupported target extension is rejected (mentions supported formats);
  3. output same as input is rejected;
  4. existing output without overwrite is rejected, with overwrite accepted;
  5. batch_convert keeps going after one file fails;
  6. batch summary counts are correct;
  7. tool schemas/wiring (short descriptions, lazy namespace).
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
EXPORT_SCRIPT = EXT_DIR / "scripts" / "export_model.py"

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
    module.__dict__["___n"] = 0
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


def _service_module():
    return _load_module(SERVICE_PATH, "_blender_test_export_service")


def _wrapped(payload: str) -> str:
    return f"noise\n{JSON_BEGIN}\n{payload}\n{JSON_END}\n"


#: Fake Blender script reports: argv[1] output, argv[2] target format.
EXPORT_REPORT = (
    '{"ok": true, "report": {"output_bytes": 1234, '
    '"before": {"objects": 2, "meshes": 1, "triangles": 12, "bones": 3, '
    '"animations": 1}, "after": {"objects": 2, "meshes": 1, "triangles": 12, '
    '"bones": 3, "animations": 1}}}'
)

FAIL_REPORT = (
    '{"ok": false, "error_type": "RuntimeError", '
    '"error": "impor gagal", "where": "x.py:1"}'
)


def _mock_blender(monkeypatch, svc_mod, responder):
    """Patch _locate + _run_blender_cli; ``responder(command, timeout)`` -> stdout."""
    fake_exe = Path(svc_mod.__file__).with_name("fake_blender.exe")
    monkeypatch.setattr(
        svc_mod.BlenderCoderService,
        "_locate",
        lambda self: (fake_exe, "test", [str(fake_exe)]),
    )
    calls = []

    def _fake_run(command, timeout):
        calls.append(list(command))
        stdout = responder(command, timeout)
        return SimpleNamespace(stdout=stdout, stderr="", returncode=0)

    monkeypatch.setattr(svc_mod, "_run_blender_cli", _fake_run)
    return calls


def _make_fbx(path: Path, name: str = "model.fbx") -> Path:
    target = path / name
    target.write_bytes(b"fake-fbx")
    return target


def _script_args(command):
    return command[command.index("--") + 1 :]


def _write_output(command, data: bytes = b"fake-out") -> None:
    """Create the output file the fake export would have produced."""
    out = Path(_script_args(command)[1])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)


# --------------------------------------------------------------------------- #
# 1. convert picks the export path from the output extension
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "out_name,expected_fmt",
    [
        ("out.fbx", "fbx"),
        ("out.glb", "glb"),
        ("out.obj", "obj"),
        ("out.blend", "blend"),
    ],
)
def test_convert_picks_export_path_from_extension(
    tmp_path, monkeypatch, out_name, expected_fmt
):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)

    def responder(command, timeout):
        _write_output(command)
        return _wrapped(EXPORT_REPORT)

    calls = _mock_blender(monkeypatch, svc_mod, responder)
    out = svc_mod.BlenderCoderService(root=tmp_path).convert(
        path=fbx.name, output_path=out_name
    )

    assert out["status"] == "ok", out
    assert out["output_format"] == "." + expected_fmt
    assert out["output_bytes"] == 1234
    assert out["before"]["triangles"] == 12
    assert len(calls) == 1
    args = _script_args(calls[0])
    assert args[0] == str(fbx)
    assert args[1] == str(tmp_path / out_name)
    assert args[2] == expected_fmt
    # script written to temp file is deleted; the python script name is used
    assert EXPORT_SCRIPT.is_file()


def test_convert_unsupported_extension_is_rejected(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, lambda c, t: _wrapped(EXPORT_REPORT))

    out = svc_mod.BlenderCoderService(root=tmp_path).convert(
        path=fbx.name, output_path="out.stl"
    )

    assert out["status"] == "error"
    assert ".stl" in out["reason"]
    for supported in (".fbx", ".glb", ".obj", ".blend"):
        assert supported in out["reason"]
    assert calls == []  # Blender never launched


def test_convert_output_same_as_input_is_rejected(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod, lambda c, t: _wrapped(EXPORT_REPORT))

    out = svc_mod.BlenderCoderService(root=tmp_path).convert(
        path=fbx.name, output_path=fbx.name, overwrite=True
    )

    assert out["status"] == "error"
    assert "sama dengan file masuk" in out["reason"]
    assert fbx.read_bytes() == b"fake-fbx"
    assert calls == []


def test_convert_existing_output_requires_overwrite(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    existing = tmp_path / "out.glb"
    existing.write_bytes(b"old")
    calls = _mock_blender(monkeypatch, svc_mod, lambda c, t: _wrapped(EXPORT_REPORT))

    refused = svc_mod.BlenderCoderService(root=tmp_path).convert(
        path=fbx.name, output_path="out.glb"
    )
    assert refused["status"] == "error"
    assert "sudah ada" in refused["reason"]
    assert "overwrite" in refused["reason"]
    assert calls == []

    def responder(command, timeout):
        _write_output(command, b"new")
        return _wrapped(EXPORT_REPORT)

    _mock_blender(monkeypatch, svc_mod, responder)
    allowed = svc_mod.BlenderCoderService(root=tmp_path).convert(
        path=fbx.name, output_path="out.glb", overwrite=True
    )
    assert allowed["status"] == "ok"
    assert existing.read_bytes() == b"new"


def test_blender_script_failure_surfaces_clear_message(tmp_path, monkeypatch):
    svc_mod = _service_module()
    fbx = _make_fbx(tmp_path)
    _mock_blender(monkeypatch, svc_mod, lambda c, t: _wrapped(FAIL_REPORT))

    out = svc_mod.BlenderCoderService(root=tmp_path).convert(
        path=fbx.name, output_path="out.fbx"
    )
    assert out["status"] == "error"
    assert "impor gagal" in out["reason"]
    assert "Traceback" not in out["reason"]


# --------------------------------------------------------------------------- #
# 5 + 6. batch_convert continues after failure, summary correct
# --------------------------------------------------------------------------- #
def test_batch_convert_continues_after_failure_and_summarizes(
    tmp_path, monkeypatch
):
    svc_mod = _service_module()
    in_dir = tmp_path / "in"
    in_dir.mkdir()
    _make_fbx(in_dir, "good.fbx")
    _make_fbx(in_dir, "bad.fbx")
    (in_dir / "notes.txt").write_text("not 3d", encoding="utf-8")
    out_dir = tmp_path / "out"  # does not exist yet

    def responder(command, timeout):
        argv = _script_args(command)
        if Path(argv[0]).name == "bad.fbx":
            return _wrapped(FAIL_REPORT)
        _write_output(command, b"converted")
        return _wrapped(EXPORT_REPORT)

    calls = _mock_blender(monkeypatch, svc_mod, responder)
    out = svc_mod.BlenderCoderService(root=tmp_path).batch_convert(
        input_dir="in", output_dir="out", format="glb"
    )

    assert out["status"] == "ok", out
    assert out_dir.is_dir()  # created
    assert out["summary"] == {"total": 2, "succeeded": 1, "failed": 1}
    assert out["succeeded"] == 1 and out["failed"] == 1
    assert len(calls) == 2  # both files attempted

    by_input = {Path(f["input"]).name: f for f in out["files"]}
    assert by_input["good.fbx"]["ok"] is True
    assert by_input["good.fbx"]["output_name"] == "good.glb"
    assert by_input["good.fbx"]["bytes"] == 1234
    assert by_input["bad.fbx"]["ok"] is False
    assert "impor gagal" in by_input["bad.fbx"]["error"]
    assert by_input["bad.fbx"]["output_name"] == "bad.glb"


def test_batch_convert_rejects_unknown_format(tmp_path, monkeypatch):
    svc_mod = _service_module()
    in_dir = tmp_path / "in"
    in_dir.mkdir()
    _make_fbx(in_dir)
    calls = _mock_blender(monkeypatch, svc_mod, lambda c, t: _wrapped(EXPORT_REPORT))

    out = svc_mod.BlenderCoderService(root=tmp_path).batch_convert(
        input_dir="in", output_dir="out", format="stl"
    )
    assert out["status"] == "error"
    assert "tidak didukung" in out["reason"]
    assert calls == []


# --------------------------------------------------------------------------- #
# 7. tool layer wiring
# --------------------------------------------------------------------------- #
def test_tools_expose_export_and_convert_group(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _load_module(TOOLS_PATH, "_blender_test_export_tools")
    fbx = _make_fbx(tmp_path)
    _mock_blender(
        monkeypatch,
        svc_mod,
        lambda c, t: (_write_output(c), _wrapped(EXPORT_REPORT))[1],
    )

    service = svc_mod.BlenderCoderService()
    tools = tools_mod.build_blender_tools(service, root=tmp_path)
    by_name = {tool.name: tool for tool in tools}
    for name in (
        "blender.coder.status",
        "blender.coder.inspect",
        "blender.coder.thumbnail",
        "blender.coder.validate",
        "blender.coder.export_fbx_unity",
        "blender.coder.export_glb",
        "blender.coder.convert",
        "blender.coder.batch_convert",
    ):
        assert name in by_name

    for name in (
        "blender.coder.export_fbx_unity",
        "blender.coder.export_glb",
        "blender.coder.convert",
        "blender.coder.batch_convert",
    ):
        tool = by_name[name]
        assert len(tool.description) < 400
        assert tool.action_class.value == "command_execution"
        assert tool.requires_approval is True

    assert "path" in by_name["blender.coder.export_fbx_unity"].input_schema["required"]
    assert by_name["blender.coder.convert"].input_schema["required"] == [
        "path",
        "output_path",
    ]
    assert by_name["blender.coder.batch_convert"].input_schema["required"] == [
        "input_dir",
        "output_dir",
        "format",
    ]

    out = by_name["blender.coder.export_glb"].execute(path=fbx.name)
    assert out["status"] == "ok"
    assert out["output_format"] == ".glb"
    assert Path(out["output_path"]).name == "model.glb"


def test_export_script_markers_and_53_api():
    svc_mod = _service_module()
    source = EXPORT_SCRIPT.read_text(encoding="utf-8")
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
    assert "bpy.ops.wm.obj_import" in code
    assert "bpy.ops.export_scene.fbx" in code
    assert "bpy.ops.export_scene.gltf" in code
    assert "bpy.ops.wm.obj_export" in code
