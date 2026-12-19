"""Partial tests for the animation group (FAKE subprocess only).

Group: animation_inspect, animation_rename, animation_shift,
animation_scale_time, animation_trim.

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
INSPECT_SCRIPT = EXT_DIR / "scripts" / "inspect_model.py"

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

REPORT = (
    '{"ok": true, "report": {"output_bytes": 8192, '
    '"before": {"objects": 2, "meshes": 1, "vertices": 8, "faces": 6, '
    '"triangles": 12, "ngons": 0, "materials": 1, "has_uv": true}, '
    '"after": {"objects": 2, "meshes": 1, "vertices": 8, "faces": 6, '
    '"triangles": 12, "ngons": 0, "materials": 1, "has_uv": true}, '
    '"detail": {"renamed_count": 1, "from_name": "Action", '
    '"to_name": "Run", "action_names": ["Run", "Idle"], '
    '"action_name": "Action", "frame_offset": 10, '
    '"frame_start_before": 1.0, "frame_end_before": 20.0, '
    '"frame_start_after": 11.0, "frame_end_after": 30.0, '
    '"moved_keyframe_count": 9, "factor": 2.0, "anchor_frame": 1.0, '
    '"scaled_keyframe_count": 9, "frame_start": 1.0, "frame_end": 10.0, '
    '"removed_keyframe_count": 3, "remaining_keyframe_count": 6}, '
    '"warnings": []}}'
)

INSPECT_REPORT = (
    '{"ok": true, "report": {"readonly": true, "action_count": 2, '
    '"actions": [{"name": "Action", "frame_start": 1.0, "frame_end": 20.0, '
    '"duration_frames": 19.0, "fcurve_count": 3, "keyframe_count": 9, '
    '"object_names": ["Rig"]}], '
    '"action_names": ["Action", "Idle"], '
    '"scene": {"frame_start": 1, "frame_end": 250, "frame_current": 1, '
    '"fps": 24}, "animated_object_names": ["Rig"], '
    '"object_animation_data": [{"object": "Rig", "action": "Action", '
    '"nla_track_count": 0, "nla_strip_count": 0}], '
    '"nla_by_object": {}}}'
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
    return _load_module(SERVICE_PATH, "_blender_test_anim_service")


def _tools_module():
    return _load_module(TOOLS_PATH, "_blender_test_anim_tools")


def _wrapped(payload: str) -> str:
    return f"noise\n{JSON_BEGIN}\n{payload}\n{JSON_END}\n"


def _mock_blender(monkeypatch, svc_mod, payload: str = REPORT, writes=True):
    fake_exe = Path(svc_mod.__file__).with_name("fake_blender.exe")
    monkeypatch.setattr(
        svc_mod.BlenderCoderService,
        "_locate",
        lambda self: (fake_exe, "test", [str(fake_exe)]),
    )
    calls = []

    def _fake_run(command, timeout):
        calls.append(list(command))
        if writes:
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
# 1. animation_inspect
# --------------------------------------------------------------------------- #
def test_animation_inspect_is_readonly_and_reports(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(
        monkeypatch, svc_mod, payload=INSPECT_REPORT, writes=False
    )

    out = svc_mod.BlenderCoderService(root=tmp_path).animation_inspect(
        path=blend.name
    )
    assert out["status"] == "ok", out
    assert out["readonly"] is True
    assert out["action_count"] == 2
    assert out["actions"][0]["name"] == "Action"
    assert out["actions"][0]["frame_start"] == 1.0
    assert out["actions"][0]["frame_end"] == 20.0
    assert out["actions"][0]["duration_frames"] == 19.0
    assert out["actions"][0]["keyframe_count"] == 9
    assert out["scene"]["fps"] == 24
    args = _script_args(calls[0])
    assert args[0] == "animation"
    assert args[1].endswith("model.blend")
    assert blend.read_bytes() == b"fake-blend"
    assert not (tmp_path / "out.blend").exists()


def test_animation_inspect_rejects_missing_path_before_blender(
    tmp_path, monkeypatch
):
    svc_mod = _service_module()
    calls = _mock_blender(
        monkeypatch, svc_mod, payload=INSPECT_REPORT, writes=False
    )
    out = svc_mod.BlenderCoderService(root=tmp_path).animation_inspect(
        path="nope.blend"
    )
    assert out["status"] == "error"
    assert calls == []


def test_animation_inspect_empty_actions_still_ok(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    empty = (
        '{"ok": true, "report": {"action_count": 0, "actions": [], '
        '"action_names": [], "scene": {"frame_start": 1, "frame_end": 250, '
        '"fps": 24}}}'
    )
    _mock_blender(monkeypatch, svc_mod, payload=empty, writes=False)

    out = svc_mod.BlenderCoderService(root=tmp_path).animation_inspect(
        path=blend.name
    )
    assert out["status"] == "ok", out
    assert out["action_count"] == 0
    assert out["actions"] == []


def test_inspect_script_has_animation_mode():
    source = INSPECT_SCRIPT.read_text(encoding="utf-8")
    assert "build_animation_report" in source
    assert "animation_mode" in source
    assert "nla_by_object" in source
    assert "keyframe_count" in source


# --------------------------------------------------------------------------- #
# 2. animation_rename
# --------------------------------------------------------------------------- #
def test_animation_rename_passes_names_and_reports(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).animation_rename(
        path=blend.name,
        output_path="out.blend",
        from_name="Action",
        to_name="Run",
    )
    assert out["status"] == "ok", out
    assert out["operation"] == "animation_rename"
    assert out["source_untouched"] is True
    assert out["renamed_count"] == 1
    assert out["action_names"] == ["Run", "Idle"]
    args = _script_args(calls[0])
    assert args[0] == "animation_rename"
    assert args[4] == "Action"
    assert args[5] == "Run"


@pytest.mark.parametrize(
    "kwargs, needle",
    [
        ({"from_name": "", "to_name": "Run"}, "from_name"),
        ({"from_name": "Action", "to_name": "  "}, "to_name"),
        ({"from_name": "Same", "to_name": "Same"}, "sama"),
    ],
)
def test_animation_rename_validates_before_blender(
    tmp_path, monkeypatch, kwargs, needle
):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).animation_rename(
        path=blend.name, output_path="out.blend", **kwargs
    )
    assert out["status"] == "error"
    assert needle in out["reason"]
    assert calls == []


# --------------------------------------------------------------------------- #
# 3. animation_shift
# --------------------------------------------------------------------------- #
def test_animation_shift_passes_offset_and_reports(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).animation_shift(
        path=blend.name,
        output_path="out.blend",
        action_name="Action",
        frame_offset=10,
    )
    assert out["status"] == "ok", out
    assert out["operation"] == "animation_shift"
    assert out["moved_keyframe_count"] == 9
    assert out["frame_start_after"] == 11.0
    assert out["frame_end_after"] == 30.0
    args = _script_args(calls[0])
    assert args[0] == "animation_shift"
    assert args[4] == "Action"
    assert args[5] == "10"


def test_animation_shift_accepts_negative_offset(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).animation_shift(
        path=blend.name,
        output_path="out.blend",
        action_name="Action",
        frame_offset=-8,
    )
    assert out["status"] == "ok", out
    assert _script_args(calls[0])[5] == "-8"


@pytest.mark.parametrize(
    "kwargs, needle",
    [
        ({"action_name": "", "frame_offset": 5}, "action_name"),
        ({"action_name": "Action", "frame_offset": 0}, "0"),
        ({"action_name": "Action", "frame_offset": 2.5}, "bilangan bulat"),
        ({"action_name": "Action", "frame_offset": "abc"}, "bilangan bulat"),
        ({"action_name": "Action", "frame_offset": True}, "frame_offset"),
        ({"action_name": "Action", "frame_offset": None}, "frame_offset"),
    ],
)
def test_animation_shift_validates_before_blender(
    tmp_path, monkeypatch, kwargs, needle
):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).animation_shift(
        path=blend.name, output_path="out.blend", **kwargs
    )
    assert out["status"] == "error", out
    assert needle in out["reason"]
    assert calls == []


# --------------------------------------------------------------------------- #
# 4. animation_scale_time
# --------------------------------------------------------------------------- #
def test_animation_scale_time_passes_factor_and_reports(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).animation_scale_time(
        path=blend.name,
        output_path="out.blend",
        action_name="Action",
        factor=2,
    )
    assert out["status"] == "ok", out
    assert out["operation"] == "animation_scale_time"
    assert out["scaled_keyframe_count"] == 9
    assert out["factor"] == 2.0
    args = _script_args(calls[0])
    assert args[0] == "animation_scale_time"
    assert args[4] == "Action"
    assert args[5] == "2.0"
    # anchor default: empty -> script uses the action's frame_start
    assert args[6] == ""


def test_animation_scale_time_passes_anchor_frame(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).animation_scale_time(
        path=blend.name,
        output_path="out.blend",
        action_name="Action",
        factor=0.5,
        anchor_frame=10,
    )
    assert out["status"] == "ok", out
    args = _script_args(calls[0])
    assert args[5] == "0.5"
    assert args[6] == "10.0"


@pytest.mark.parametrize(
    "kwargs, needle",
    [
        ({"action_name": "", "factor": 2}, "action_name"),
        ({"action_name": "Action", "factor": 0}, "lebih besar dari 0"),
        ({"action_name": "Action", "factor": -1}, "lebih besar dari 0"),
        ({"action_name": "Action", "factor": "abc"}, "bukan angka"),
        ({"action_name": "Action", "factor": None}, "factor"),
        (
            {"action_name": "Action", "factor": 2, "anchor_frame": "abc"},
            "anchor_frame",
        ),
    ],
)
def test_animation_scale_time_validates_before_blender(
    tmp_path, monkeypatch, kwargs, needle
):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).animation_scale_time(
        path=blend.name, output_path="out.blend", **kwargs
    )
    assert out["status"] == "error", out
    assert needle in out["reason"]
    assert calls == []


# --------------------------------------------------------------------------- #
# 5. animation_trim
# --------------------------------------------------------------------------- #
def test_animation_trim_passes_range_and_reports(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).animation_trim(
        path=blend.name,
        output_path="out.blend",
        action_name="Action",
        frame_start=1,
        frame_end=10,
    )
    assert out["status"] == "ok", out
    assert out["operation"] == "animation_trim"
    assert out["removed_keyframe_count"] == 3
    assert out["remaining_keyframe_count"] == 6
    args = _script_args(calls[0])
    assert args[0] == "animation_trim"
    assert args[4] == "Action"
    assert args[5] == "1.0"
    assert args[6] == "10.0"


@pytest.mark.parametrize(
    "kwargs, needle",
    [
        ({"action_name": "", "frame_start": 1, "frame_end": 10}, "action_name"),
        ({"action_name": "Action", "frame_start": 10, "frame_end": 10}, "lebih besar"),
        ({"action_name": "Action", "frame_start": 20, "frame_end": 5}, "lebih besar"),
        ({"action_name": "Action", "frame_start": None, "frame_end": 10}, "frame_start"),
        ({"action_name": "Action", "frame_start": 1, "frame_end": None}, "frame_start"),
        ({"action_name": "Action", "frame_start": "x", "frame_end": 10}, "frame_start"),
        ({"action_name": "Action", "frame_start": 1, "frame_end": "y"}, "frame_end"),
    ],
)
def test_animation_trim_validates_before_blender(
    tmp_path, monkeypatch, kwargs, needle
):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).animation_trim(
        path=blend.name, output_path="out.blend", **kwargs
    )
    assert out["status"] == "error", out
    assert needle in out["reason"]
    assert calls == []


def test_animation_trim_reports_script_failure_without_output(
    tmp_path, monkeypatch
):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    fail = (
        '{"ok": false, "status": "error", "error_type": "ValueError", '
        '"error": "Semua keyframe action \'Action\' berada di luar rentang."}'
    )
    _mock_blender(monkeypatch, svc_mod, payload=fail, writes=False)

    out = svc_mod.BlenderCoderService(root=tmp_path).animation_trim(
        path=blend.name,
        output_path="out.blend",
        action_name="Action",
        frame_start=100,
        frame_end=200,
    )
    assert out["status"] == "error"
    assert "di luar rentang" in out["reason"]
    assert not (tmp_path / "out.blend").exists()


# --------------------------------------------------------------------------- #
# 6. shared guards: path / extension / overwrite / source
# --------------------------------------------------------------------------- #
def test_group_rejects_bad_input_before_blender(tmp_path, monkeypatch):
    svc_mod = _service_module()
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)

    missing = service.animation_shift(
        path="nope.blend",
        output_path="out.blend",
        action_name="Action",
        frame_offset=5,
    )
    assert missing["status"] == "error"
    assert calls == []

    odd = tmp_path / "model.txt"
    odd.write_bytes(b"x")
    bad_ext = service.animation_shift(
        path=odd.name,
        output_path="out.blend",
        action_name="Action",
        frame_offset=5,
    )
    assert bad_ext["status"] == "error"
    assert calls == []

    blend = _make_blend(tmp_path)
    bad_out = service.animation_shift(
        path=blend.name,
        output_path="out.exe",
        action_name="Action",
        frame_offset=5,
    )
    assert bad_out["status"] == "error"
    assert "didukung" in bad_out["reason"]
    assert calls == []


def test_group_refuses_same_path_and_existing_output(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)

    same = service.animation_rename(
        path=blend.name,
        output_path=blend.name,
        from_name="Action",
        to_name="Run",
    )
    assert same["status"] == "error"
    assert calls == []

    (tmp_path / "out.blend").write_bytes(b"existing")
    refused = service.animation_rename(
        path=blend.name,
        output_path="out.blend",
        from_name="Action",
        to_name="Run",
    )
    assert refused["status"] == "error"
    assert "overwrite" in refused["reason"]
    assert calls == []
    assert blend.read_bytes() == b"fake-blend"


# --------------------------------------------------------------------------- #
# 7. tool layer wiring
# --------------------------------------------------------------------------- #
def test_tools_expose_animation_group(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _tools_module()
    _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService()
    by_name = {
        t.name: t for t in tools_mod.build_blender_tools(service, root=tmp_path)
    }

    expected = {
        "animation_inspect": (["path"], {"path"}, False),
        "animation_rename": (
            ["path", "output_path", "from_name", "to_name"],
            {"from_name", "to_name"},
            True,
        ),
        "animation_shift": (
            ["path", "output_path", "action_name", "frame_offset"],
            {"action_name", "frame_offset"},
            True,
        ),
        "animation_scale_time": (
            ["path", "output_path", "action_name", "factor"],
            {"action_name", "factor", "anchor_frame"},
            True,
        ),
        "animation_trim": (
            ["path", "output_path", "action_name", "frame_start", "frame_end"],
            {"action_name", "frame_start", "frame_end"},
            True,
        ),
    }
    for operation, (required, props, has_overwrite) in expected.items():
        name = "blender.coder." + operation
        assert name in by_name, name
        tool = by_name[name]
        assert len(tool.description) < 900
        assert tool.action_class.value == "command_execution"
        assert tool.requires_approval is True
        assert tool.input_schema["required"] == required
        minimum = set(props) | ({"overwrite"} if has_overwrite else set())
        assert set(tool.input_schema["properties"]) >= minimum


def test_tool_execute_delegates_to_service(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _tools_module()
    _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)
    blend = _make_blend(tmp_path)
    by_name = {
        t.name: t for t in tools_mod.build_blender_tools(service, root=tmp_path)
    }

    out = by_name["blender.coder.animation_scale_time"].execute(
        path=blend.name,
        output_path="out.blend",
        action_name="Action",
        factor=2,
    )
    assert out["status"] == "ok", out
    assert out["operation"] == "animation_scale_time"


def test_script_contains_animation_operations():
    source = MESH_SCRIPT.read_text(encoding="utf-8")
    for op in (
        "animation_rename",
        "animation_shift",
        "animation_scale_time",
        "animation_trim",
    ):
        assert '"%s"' % op in source, op
    assert "op_animation_rename" in source
    assert "op_animation_shift" in source
    assert "op_animation_scale_time" in source
    assert "op_animation_trim" in source
    # layered-action aware helper (Blender 5.x has no Action.fcurves)
    assert "_action_fcurves" in source
    assert "channelbags" in source
    assert "tidak ditemukan. Action yang ada" in source
