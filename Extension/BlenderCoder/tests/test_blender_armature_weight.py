"""Partial tests for the armature/vertex-weight group (FAKE subprocess only).

Group: armature_inspect, bone_rename, weight_normalize, weight_limit,
vertex_group_cleanup.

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
    '"detail": {"renamed_bone_count": 1, "renamed_vertex_group_count": 1, '
    '"from_name": "Bone", "to_name": "Hips", "bone_names": ["Hips"], '
    '"mesh_count": 1, "changed_vertex_count": 3, '
    '"zero_weight_vertex_count": 1, "max_total_weight_before": 2.5, '
    '"max_total_weight_after": 1.0, "max_influences": 4, '
    '"removed_influence_count": 2, "max_influences_before": 6, '
    '"max_influences_after": 4, "removed_group_count": 1, '
    '"removed_group_names": ["Empty"], '
    '"remaining_group_names": {"Mesh": ["Bone"]}}, "warnings": []}}'
)

INSPECT_REPORT = (
    '{"ok": true, "report": {"armature_count": 1, '
    '"armature_names": ["Rig"], "bone_count": 3, '
    '"bones": [{"name": "Bone", "parent": null, "use_deform": true, '
    '"head": [0, 0, 0], "tail": [0, 0, 1], "length": 1.0}], '
    '"mesh_count": 1, "meshes": [{"name": "Mesh", "vertex_group_count": 2, '
    '"vertex_group_names": ["Bone", "Extra"], '
    '"modifier_armature_names": ["Rig"], "unweighted_vertex_count": 1, '
    '"max_influences": 5}], '
    '"bones_without_vertex_group": [], '
    '"vertex_groups_without_bone": ["Extra"]}}'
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
    return _load_module(SERVICE_PATH, "_blender_test_aw_service")


def _tools_module():
    return _load_module(TOOLS_PATH, "_blender_test_aw_tools")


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
# 1. armature_inspect
# --------------------------------------------------------------------------- #
def test_armature_inspect_is_readonly_and_reports(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(
        monkeypatch, svc_mod, payload=INSPECT_REPORT, writes=False
    )

    out = svc_mod.BlenderCoderService(root=tmp_path).armature_inspect(
        path=blend.name
    )
    assert out["status"] == "ok", out
    assert out["readonly"] is True
    assert out["armature_count"] == 1
    assert out["bone_count"] == 3
    assert out["mesh_count"] == 1
    assert out["vertex_groups_without_bone"] == ["Extra"]
    assert out["meshes"][0]["unweighted_vertex_count"] == 1
    assert out["meshes"][0]["max_influences"] == 5
    # Inspect is passed as "armature <path>" to inspect_model.py
    args = _script_args(calls[0])
    assert args[0] == "armature"
    assert args[1].endswith("model.blend")
    # No output file created, source untouched
    assert blend.read_bytes() == b"fake-blend"
    assert not (tmp_path / "out.blend").exists()


def test_armature_inspect_rejects_missing_path_before_blender(
    tmp_path, monkeypatch
):
    svc_mod = _service_module()
    calls = _mock_blender(
        monkeypatch, svc_mod, payload=INSPECT_REPORT, writes=False
    )
    out = svc_mod.BlenderCoderService(root=tmp_path).armature_inspect(
        path="nope.blend"
    )
    assert out["status"] == "error"
    assert calls == []


def test_inspect_script_has_armature_mode():
    source = INSPECT_SCRIPT.read_text(encoding="utf-8")
    assert "build_armature_report" in source
    assert "bones_without_vertex_group" in source
    assert "vertex_groups_without_bone" in source
    assert "unweighted_vertex_count" in source
    assert "max_influences" in source


# --------------------------------------------------------------------------- #
# 2. bone_rename
# --------------------------------------------------------------------------- #
def test_bone_rename_passes_names_and_reports(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).bone_rename(
        path=blend.name, output_path="out.blend",
        from_name="Bone", to_name="Hips",
    )
    assert out["status"] == "ok", out
    assert out["operation"] == "bone_rename"
    assert out["source_untouched"] is True
    assert out["renamed_bone_count"] == 1
    assert out["renamed_vertex_group_count"] == 1
    assert out["bone_names"] == ["Hips"]
    args = _script_args(calls[0])
    assert args[0] == "bone_rename"
    assert args[4] == "Bone"
    assert args[5] == "Hips"


@pytest.mark.parametrize(
    "kwargs, needle",
    [
        ({"from_name": "", "to_name": "Hips"}, "from_name"),
        ({"from_name": "Bone", "to_name": "  "}, "to_name"),
        ({"from_name": "Same", "to_name": "Same"}, "sama"),
    ],
)
def test_bone_rename_validates_before_blender(
    tmp_path, monkeypatch, kwargs, needle
):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).bone_rename(
        path=blend.name, output_path="out.blend", **kwargs
    )
    assert out["status"] == "error"
    assert needle in out["reason"].lower() or needle in out["reason"]
    assert calls == []


def test_bone_rename_refuses_same_path_and_existing_output(
    tmp_path, monkeypatch
):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)

    same = service.bone_rename(
        path=blend.name, output_path=blend.name,
        from_name="Bone", to_name="Hips",
    )
    assert same["status"] == "error"
    assert calls == []

    (tmp_path / "out.blend").write_bytes(b"existing")
    refused = service.bone_rename(
        path=blend.name, output_path="out.blend",
        from_name="Bone", to_name="Hips",
    )
    assert refused["status"] == "error"
    assert "overwrite" in refused["reason"]
    assert calls == []
    assert blend.read_bytes() == b"fake-blend"


# --------------------------------------------------------------------------- #
# 3. weight_normalize
# --------------------------------------------------------------------------- #
def test_weight_normalize_passes_operation_and_reports(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).weight_normalize(
        path=blend.name, output_path="out.blend"
    )
    assert out["status"] == "ok", out
    assert out["operation"] == "weight_normalize"
    assert out["mesh_count"] == 1
    assert out["changed_vertex_count"] == 3
    assert out["zero_weight_vertex_count"] == 1
    assert out["max_total_weight_before"] == 2.5
    assert out["max_total_weight_after"] == 1.0
    assert _script_args(calls[0])[0] == "weight_normalize"


def test_weight_normalize_refuses_existing_output(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)
    (tmp_path / "out.blend").write_bytes(b"existing")

    out = svc_mod.BlenderCoderService(root=tmp_path).weight_normalize(
        path=blend.name, output_path="out.blend"
    )
    assert out["status"] == "error"
    assert "overwrite" in out["reason"]
    assert calls == []


# --- regression: metric totals are PER-VERTEX sums over ALL meshes --------- #
class _FakeGroupEntry:
    def __init__(self, group, weight):
        self.group = group
        self.weight = weight


class _FakeVertex:
    def __init__(self, store):
        self._store = store

    @property
    def groups(self):
        return [_FakeGroupEntry(gi, w) for gi, w in sorted(self._store.items())]


class _FakeVertexGroup:
    """Blender clamps a stored per-group weight to 1.0; mimic that here."""

    def __init__(self, mesh_data, index):
        self._mesh_data = mesh_data
        self.index = index
        self.name = "G%d" % index

    def add(self, indices, weight, mode):
        assert mode == "REPLACE"
        for vidx in indices:
            self._mesh_data.weights[vidx][self.index] = min(float(weight), 1.0)

    def remove(self, indices):
        for vidx in indices:
            self._mesh_data.weights[vidx].pop(self.index, None)


class _FakeMeshData:
    def __init__(self, weights):
        self.weights = weights
        self.updated = 0

    @property
    def vertices(self):
        return [_FakeVertex(store) for store in self.weights]

    def update(self):
        self.updated += 1


class _FakeMeshObject:
    type = "MESH"

    def __init__(self, name, weights, group_count):
        self.name = name
        self.data = _FakeMeshData(weights)
        self.vertex_groups = [
            _FakeVertexGroup(self.data, i) for i in range(group_count)
        ]
        self.modifiers = []

    def weight_totals(self):
        return [round(sum(store.values()), 6) for store in self.data.weights]


def _load_mesh_script_with_stub_bpy(monkeypatch, objects):
    """Load scripts/mesh_model.py against a tiny fake bpy (no real Blender)."""
    from types import ModuleType

    bpy_stub = ModuleType("bpy")
    bpy_stub.data = SimpleNamespace(objects=[])
    bpy_stub.context = SimpleNamespace(
        scene=SimpleNamespace(objects=list(objects)),
        view_layer=SimpleNamespace(update=lambda: None),
    )
    for name in ("bmesh", "mathutils"):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    monkeypatch.setitem(sys.modules, "bpy", bpy_stub)
    return _load_module(MESH_SCRIPT, "_blender_test_aw_mesh_stub")


def test_weight_normalize_metric_before_is_vertex_total_2_5(monkeypatch):
    """Total weight 2.5 must be reported as 2.5, not clamped to 1.0/1.5."""
    # v0 total 2.5 (1.0 + 1.0 + 0.5), v1 total 0.75, v2 unweighted.
    mesh = _FakeMeshObject(
        "Mesh",
        [{0: 1.0, 1: 1.0, 2: 0.5}, {0: 0.75}, {}],
        group_count=3,
    )
    mod = _load_mesh_script_with_stub_bpy(monkeypatch, [mesh])

    out = mod.op_weight_normalize({})

    assert out["max_total_weight_before"] == 2.5, out
    assert out["max_total_weight_after"] == 1.0, out
    assert out["zero_weight_vertex_count"] == 1, out
    assert out["changed_vertex_count"] == 2, out
    assert out["mesh_count"] == 1, out
    assert mesh.weight_totals() == [1.0, 1.0, 0.0]


def test_weight_normalize_metric_spans_all_meshes(monkeypatch):
    """The max is taken over every mesh, and unweighted vertices count as 0."""
    dense = _FakeMeshObject(
        "Dense", [{0: 1.0, 1: 1.0, 2: 0.5}, {}], group_count=3
    )
    sparse = _FakeMeshObject(
        "Sparse", [{0: 0.6, 1: 0.15}, {0: 1.0}], group_count=2
    )
    mod = _load_mesh_script_with_stub_bpy(monkeypatch, [sparse, dense])

    out = mod.op_weight_normalize({})

    # 2.5 lives on the SECOND mesh: the metric must not stop at the first.
    assert out["max_total_weight_before"] == 2.5, out
    assert out["max_total_weight_after"] == 1.0, out
    assert out["zero_weight_vertex_count"] == 1, out
    assert out["mesh_count"] == 2, out
    assert dense.weight_totals() == [1.0, 0.0]
    assert sparse.weight_totals() == [1.0, 1.0]


def test_weight_normalize_metric_before_ignores_zero_weights(monkeypatch):
    """Zero-valued assignments contribute 0 to the vertex total."""
    mesh = _FakeMeshObject("Mesh", [{0: 0.0, 1: 1.25}, {}], group_count=2)
    mod = _load_mesh_script_with_stub_bpy(monkeypatch, [mesh])

    out = mod.op_weight_normalize({})

    assert out["max_total_weight_before"] == 1.25, out
    assert out["max_total_weight_after"] == 1.0, out
    assert out["zero_weight_vertex_count"] == 1, out
    assert mesh.weight_totals() == [1.0, 0.0]


# --------------------------------------------------------------------------- #
# 4. weight_limit
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "max_influences, needle",
    [
        (0, "1 sampai 8"),
        (9, "1 sampai 8"),
        (-1, "1 sampai 8"),
        (4.5, "bilangan bulat"),
        ("abc", "bilangan bulat"),
        (True, "bilangan bulat"),
    ],
)
def test_weight_limit_validates_before_blender(
    tmp_path, monkeypatch, max_influences, needle
):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).weight_limit(
        path=blend.name, output_path="out.blend",
        max_influences=max_influences,
    )
    assert out["status"] == "error"
    assert needle in out["reason"]
    assert calls == []


def test_weight_limit_default_is_4_and_passes_value(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)

    default_out = service.weight_limit(
        path=blend.name, output_path="a.blend"
    )
    assert default_out["status"] == "ok", default_out
    assert default_out["max_influences"] == 4
    assert _script_args(calls[0])[4] == "4"

    custom = service.weight_limit(
        path=blend.name, output_path="b.blend", max_influences=6
    )
    assert custom["status"] == "ok", custom
    assert _script_args(calls[1])[4] == "6"


def test_weight_limit_accepts_bounds(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)

    low = service.weight_limit(
        path=blend.name, output_path="a.blend", max_influences=1
    )
    assert low["status"] == "ok", low
    high = service.weight_limit(
        path=blend.name, output_path="b.blend", max_influences=8
    )
    assert high["status"] == "ok", high
    assert _script_args(calls[0])[4] == "1"
    assert _script_args(calls[1])[4] == "8"


# --------------------------------------------------------------------------- #
# 5. vertex_group_cleanup
# --------------------------------------------------------------------------- #
def test_vertex_group_cleanup_defaults(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).vertex_group_cleanup(
        path=blend.name, output_path="out.blend"
    )
    assert out["status"] == "ok", out
    assert out["operation"] == "vertex_group_cleanup"
    assert out["remove_empty"] is True
    assert out["remove_without_bone"] is False
    args = _script_args(calls[0])
    assert args[0] == "vertex_group_cleanup"
    assert args[4] == "true"
    assert args[5] == "false"


def test_vertex_group_cleanup_passes_flags(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).vertex_group_cleanup(
        path=blend.name, output_path="out.blend",
        remove_empty=False, remove_without_bone=True,
    )
    assert out["status"] == "ok", out
    args = _script_args(calls[0])
    assert args[4] == "false"
    assert args[5] == "true"


def test_vertex_group_cleanup_script_guards_no_armature():
    source = MESH_SCRIPT.read_text(encoding="utf-8")
    assert "remove_without_bone" in source
    assert "tidak punya armature" in source
    assert "op_vertex_group_cleanup" in source


# --------------------------------------------------------------------------- #
# 6. shared guards: path/extension/overwrite/source
# --------------------------------------------------------------------------- #
def test_group_rejects_bad_input_before_blender(tmp_path, monkeypatch):
    svc_mod = _service_module()
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)

    missing = service.weight_normalize(
        path="nope.blend", output_path="out.blend"
    )
    assert missing["status"] == "error"
    assert calls == []

    odd = tmp_path / "model.txt"
    odd.write_bytes(b"x")
    bad_ext = service.weight_normalize(path=odd.name, output_path="out.blend")
    assert bad_ext["status"] == "error"
    assert calls == []

    blend = _make_blend(tmp_path)
    bad_out = service.weight_normalize(path=blend.name, output_path="out.exe")
    assert bad_out["status"] == "error"
    assert "didukung" in bad_out["reason"]
    assert calls == []


# --------------------------------------------------------------------------- #
# 7. tool layer wiring
# --------------------------------------------------------------------------- #
def test_tools_expose_armature_weight_group(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _tools_module()
    _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService()
    by_name = {
        t.name: t for t in tools_mod.build_blender_tools(service, root=tmp_path)
    }

    expected = {
        "armature_inspect": (
            ["path"], {"path"}, False,
        ),
        "bone_rename": (
            ["path", "output_path", "from_name", "to_name"],
            {"from_name", "to_name"},
            True,
        ),
        "weight_normalize": (
            ["path", "output_path"], set(), True,
        ),
        "weight_limit": (
            ["path", "output_path"], {"max_influences"}, True,
        ),
        "vertex_group_cleanup": (
            ["path", "output_path"],
            {"remove_empty", "remove_without_bone"},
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


def test_script_contains_armature_weight_operations():
    source = MESH_SCRIPT.read_text(encoding="utf-8")
    for op in (
        "bone_rename",
        "weight_normalize",
        "weight_limit",
        "vertex_group_cleanup",
    ):
        assert '"%s"' % op in source, op
    assert "op_vertex_group_cleanup" in source
    assert "op_weight_normalize" in source
    assert "op_weight_limit" in source
    assert "op_bone_rename" in source
