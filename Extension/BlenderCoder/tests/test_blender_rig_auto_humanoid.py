"""Tests for the rig_auto_humanoid tool (FAKE subprocess only).

The autouse guard forbids launching a real Blender; service-level validation
is proven by asserting no command was issued at all. Real Blender proof for
T-pose and A-pose is done separately via the CLI (documented in the report).
"""

from __future__ import annotations

import importlib.util
import json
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
RIG_SCRIPT = EXT_DIR / "scripts" / "rig_model.py"

JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

BONE_PARENTS = [
    ("Hips", None),
    ("Spine", "Hips"),
    ("Chest", "Spine"),
    ("Neck", "Chest"),
    ("Head", "Neck"),
    ("UpperArm.L", "Chest"),
    ("ForeArm.L", "UpperArm.L"),
    ("Hand.L", "ForeArm.L"),
    ("UpperArm.R", "Chest"),
    ("ForeArm.R", "UpperArm.R"),
    ("Hand.R", "ForeArm.R"),
    ("UpperLeg.L", "Hips"),
    ("LowerLeg.L", "UpperLeg.L"),
    ("Foot.L", "LowerLeg.L"),
    ("Toe.L", "Foot.L"),
    ("UpperLeg.R", "Hips"),
    ("LowerLeg.R", "UpperLeg.R"),
    ("Foot.R", "LowerLeg.R"),
    ("Toe.R", "Foot.R"),
]

RIG_REPORT = {
    "ok": True,
    "report": {
        "detected_pose": "t_pose",
        "arm_angle_deg": 4.25,
        "forward_axis": "-Y",
        "left_right_axis": "X",
        "landmarks": {
            "height": 1.8,
            "crotch_z": {"value": 0.82, "source": "geometry"},
            "knee_z": {"value": 0.513, "source": "percent"},
        },
        "bone_count": 19,
        "bone_names": [name for name, _parent in BONE_PARENTS],
        "bones": [
            {
                "name": name,
                "parent": parent,
                "head": [0.0, 0.0, 0.0],
                "tail": [0.0, 0.0, 0.1],
                "length": 0.1,
                "use_deform": True,
            }
            for name, parent in BONE_PARENTS
        ],
        "vertex_count": 1200,
        "unweighted_vertex_count_before_fix": 3,
        "unweighted_vertex_count_after": 0,
        "max_influences_after": 4,
        "cross_side_bleed_count": 0,
        "cross_side_bleed_max_weight": 0.0,
        "head_to_arm_max_weight": 0.0,
        "weight_cleanup": {
            "midline_half_band_abs": 0.063,
            "midline_half_band_pct_of_height": 0.035,
            "midline_threshold_rule": (
                "abs(lateral_offset_from_torso_centre) <= 0.035 * mesh_height"
            ),
            "head_region_z_threshold": 1.521,
            "head_region_allowed_bones": ["Head", "Neck", "Chest"],
            "head_region_removed_arm_bones": [
                "UpperArm.L", "ForeArm.L", "Hand.L",
                "UpperArm.R", "ForeArm.R", "Hand.R",
            ],
        },
        "cross_side_bleed_count_before_cleanup": 344,
        "cross_side_bleed_max_weight_before_cleanup": 0.217,
        "cross_side_bleed_count_after_cleanup": 12,
        "cross_side_bleed_max_weight_after_cleanup": 0.0,
        "cross_side_bleed_outside_midline_count_after_cleanup": 0,
        "cross_side_bleed_outside_midline_max_weight_after_cleanup": 0.0,
        "head_to_arm_max_weight_before_cleanup": 0.484,
        "head_to_arm_max_weight_after_cleanup": 0.0,
        "removed_weight_assignment_count": 1087,
        "repaired_unweighted_vertex_count": 4,
        "armature_modifier": {
            "name": "Armature",
            "object": "Armature",
            "use_vertex_groups": True,
            "use_bone_envelopes": False,
        },
        "mesh_parent": "Armature",
        "deformation_test": {
            "tests": [
                {
                    "bone": "ForeArm.L",
                    "vertex_moved_percent": 12.5,
                    "max_displacement": 0.21,
                    "edge_stretch_max": 1.31,
                    "edge_stretch_over_1_5_count": 0,
                    "still_region_max_displacement": 0.21,
                }
            ],
            "pose_reset_residual_max": 0.0,
        },
        "warnings": [],
        "manual_fix_required": False,
        "output_bytes": 4096,
    },
}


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
    return _load_module(SERVICE_PATH, "_blender_test_rig_service")


def _tools_module():
    return _load_module(TOOLS_PATH, "_blender_test_rig_tools")


def _wrapped(payload) -> str:
    if isinstance(payload, str):
        return f"noise\n{JSON_BEGIN}\n{payload}\n{JSON_END}\n"
    return f"noise\n{JSON_BEGIN}\n{json.dumps(payload)}\n{JSON_END}\n"


def _mock_blender(monkeypatch, svc_mod, payload=RIG_REPORT, writes=True):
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
            out = Path(args[1])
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
# 1. script structure
# --------------------------------------------------------------------------- #
def test_rig_script_defines_exact_19_bones_and_parents():
    source = RIG_SCRIPT.read_text(encoding="utf-8")
    assert "BONE_SPECS" in source
    assert "RigRejected" in source
    assert "use_deform = True" in source
    assert "ARMATURE_AUTO" in source
    # no Rigify addon use and no envelope fallback in code
    assert 'addon_enable' not in source
    assert '"rigify"' not in source.lower()
    assert '"closest_bone"' not in source.lower()
    for name, parent in BONE_PARENTS:
        assert '"%s", %s' % (
            name,
            '"%s"' % parent if parent else "None",
        ) in source, (name, parent)


def test_rig_script_rejects_without_writing_output():
    source = RIG_SCRIPT.read_text(encoding="utf-8")
    for phrase in (
        "Tidak ada mesh",
        "hanya menerima tepat satu mesh",
        "Armature sudah ada",
        "forward_axis auto ambigu",
        "pose_mode auto tidak bisa ditentukan",
        "crotch/pelvis tidak terdeteksi",
        "bounding box tidak wajar untuk humanoid berdiri",
        "Automatic weights (bone heat) gagal",
    ):
        assert phrase in source, phrase
    assert "MAX_INFLUENCES = 4" in source
    assert "PCT_KNEE = 0.285" in source
    assert "PCT_HIPS_OFFSET = 0.08" in source


def test_rig_script_has_weight_cleanup_stage():
    source = RIG_SCRIPT.read_text(encoding="utf-8")
    assert "MIDLINE_HALF_BAND_PCT = 0.035" in source
    assert "HEAD_REGION_BONES" in source
    assert 'HEAD_REGION_BONES = ("Head", "Neck", "Chest")' in source
    assert "def _weight_cleanup(" in source
    for key in (
        "cross_side_bleed_count_before_cleanup",
        "cross_side_bleed_max_weight_before_cleanup",
        "cross_side_bleed_count_after_cleanup",
        "cross_side_bleed_max_weight_after_cleanup",
        "head_to_arm_max_weight_before_cleanup",
        "head_to_arm_max_weight_after_cleanup",
        "removed_weight_assignment_count",
        "repaired_unweighted_vertex_count",
        "midline_half_band_abs",
    ):
        assert key in source, key
    # the cleanup must run AFTER automatic weights and BEFORE the final
    # limit/normalize (ARMATURE_AUTO < _weight_cleanup < _limit_and_normalize)
    auto = source.index('type="ARMATURE_AUTO"')
    cleanup = source.index("removed_assignments, repaired_unweighted")
    limit = source.index("_limit_and_normalize(mesh_obj, rows)")
    assert auto < cleanup < limit


def test_rig_script_has_task9d_landmark_rules():
    """Task 9D: limb landmarks come from geometry, and the report proves them."""
    source = RIG_SCRIPT.read_text(encoding="utf-8")
    # anatomy proportions as starting points
    assert "ARM_UPPER_PCT = 0.42" in source
    assert "ARM_FORE_PCT = 0.33" in source
    assert "ARM_HAND_PCT = 0.25" in source
    assert "HIP_JOINT_OFFSET_PCT = 0.035" in source
    assert "FOOT_BALL_PCT = 0.75" in source
    # cross-section samplers (median centres), shoe extent, silhouette proof
    for helper in (
        "def _median(",
        "def _leg_axis(",
        "def _foot_extent(",
        "def _silhouette_contains(",
    ):
        assert helper in source, helper
    # proof fields in the report
    for key in (
        "limb_landmarks",
        "fingertip_lateral",
        "wrist_lateral",
        "hand_length",
        "toe_tip_mesh_forward",
        "toe_tail_forward",
        "arm_center_offset_max",
        "knee_inside_silhouette",
        "ankle_inside_silhouette",
        "vertex_group_count",
        "bones_without_weight",
    ):
        assert key in source, key
    # weight cleanup rules must stay untouched (Task 9C)
    assert "MIDLINE_HALF_BAND_PCT = 0.035" in source
    assert "def _weight_cleanup(" in source


def test_weight_cleanup_rules_are_applied(tmp_path):
    """Exercise the real cleanup helpers with a stubbed bpy/mathutils."""
    import types

    class Vec:
        def __init__(self, x=0.0, y=0.0, z=0.0):
            if isinstance(x, (tuple, list)):
                x, y, z = x
            self.x, self.y, self.z = float(x), float(y), float(z)

        def __sub__(self, other):
            return Vec(self.x - other.x, self.y - other.y, self.z - other.z)

        def __add__(self, other):
            return Vec(self.x + other.x, self.y + other.y, self.z + other.z)

        def __mul__(self, k):
            return Vec(self.x * k, self.y * k, self.z * k)

        def __getitem__(self, i):
            return (self.x, self.y, self.z)[i]

        def __setitem__(self, i, value):
            if i == 0:
                self.x = value
            elif i == 1:
                self.y = value
            else:
                self.z = value

        def dot(self, other):
            return self.x * other.x + self.y * other.y + self.z * other.z

        @property
        def length_squared(self):
            return self.dot(self)

        @property
        def length(self):
            return self.length_squared ** 0.5

    class Identity:
        def __matmul__(self, vec):
            return vec

    fake_bpy = types.ModuleType("bpy")
    fake_bpy.ops = SimpleNamespace()
    fake_bpy.data = SimpleNamespace()
    fake_bpy.context = SimpleNamespace()
    fake_mathutils = types.ModuleType("mathutils")
    fake_mathutils.Vector = Vec
    fake_mathutils.Matrix = object
    sys.modules["bpy"] = fake_bpy
    sys.modules["mathutils"] = fake_mathutils

    mod = _load_module(RIG_SCRIPT, "_blender_test_rig_script_cleanup")

    class Group:
        def __init__(self, index, name):
            self.index = index
            self.name = name
            self.weights = {}

        def add(self, indices, weight, mode):
            for index in indices:
                self.weights[index] = weight

        def remove(self, indices):
            for index in indices:
                self.weights.pop(index, None)

    class VertexGroupList:
        def __init__(self):
            self._items = {}

        def get(self, name):
            return self._items.get(name)

        def new(self, name):
            group = Group(len(self._items), name)
            self._items[name] = group
            return group

        def __iter__(self):
            return iter(self._items.values())

    class Mesh:
        def __init__(self, vertices):
            self.data = SimpleNamespace(vertices=vertices)
            self.matrix_world = Identity()
            self.vertex_groups = VertexGroupList()

    class Bone:
        def __init__(self, name, head, tail):
            self.name = name
            self.head_local = Vec(*head)
            self.tail_local = Vec(*tail)
            self.use_deform = True

    class BoneCollection(dict):
        def __iter__(self):
            return iter(self.values())

    class Armature:
        def __init__(self, names):
            self.matrix_world = Identity()
            self.data = SimpleNamespace(
                bones=BoneCollection({
                    name: Bone(name, (0.0, 0.0, 0.0), (0.0, 0.0, 1.0))
                    for name in names
                })
            )

    bone_names = [name for name, _parent in BONE_PARENTS]
    arm = Armature(bone_names)
    vertices = [
        SimpleNamespace(index=i, co=Vec(*co)) for i, co in enumerate([
            (-0.45, 0.0, 1.05),   # 0: left arm region
            (0.45, 0.0, 1.05),    # 1: right arm region
            (0.0, 0.0, 1.55),     # 2: head region (above neck 1.521)
            (0.0, 0.0, 0.90),     # 3: pelvis / midline
            (-0.20, 0.0, 0.90),   # 4: left leg side
            (-0.45, 0.0, 1.30),   # 5: left side, arm weight only (repair case)
            (-0.30, 0.0, 1.32),   # 6: below neck, Head + arm bleed
        ])
    ]
    mesh = Mesh(vertices)
    rows = {
        0: {"UpperArm.L": 0.6, "UpperArm.R": 0.4},
        1: {"UpperArm.R": 0.7, "UpperArm.L": 0.3},
        2: {"Head": 0.4, "UpperArm.L": 0.3, "Hand.R": 0.3},
        3: {"UpperLeg.L": 0.5, "UpperLeg.R": 0.5},
        4: {"LowerLeg.L": 0.8, "LowerLeg.R": 0.2},
        5: {"UpperArm.R": 1.0},
        6: {"Head": 0.2, "UpperArm.L": 0.8},
    }
    removed, repaired, half_band = mod._weight_cleanup(
        mesh, arm, rows, centre=0.0, lr_index=0,
        neck_z=1.521, height=1.8,
    )
    assert half_band == pytest.approx(0.035 * 1.8)

    def weights(index):
        entry = {}
        for group in mesh.vertex_groups:
            if index in group.weights:
                entry[group.name] = group.weights[index]
        return entry

    # left vertex keeps only the left bone, right only the right bone
    assert set(weights(0)) == {"UpperArm.L"}
    assert set(weights(1)) == {"UpperArm.R"}
    # head region keeps only Head/Neck/Chest (arm bones removed)
    assert set(weights(2)) == {"Head"}
    # midline/pelvis may keep both sides (shared left-right)
    assert set(weights(3)) == {"UpperLeg.L", "UpperLeg.R"}
    assert sum(weights(3).values()) == pytest.approx(1.0)
    # left side vertex drops right-side leg weight
    assert set(weights(4)) == {"LowerLeg.L"}
    # vertex whose only weight was illegal gets the nearest allowed bone
    repaired_entry = weights(5)
    assert repaired_entry and sum(repaired_entry.values()) == pytest.approx(1.0)
    names = list(repaired_entry)
    assert all(not name.endswith(".R") for name in names), names
    # vertex 6 (Head + arm bleed below the neck): weaker side dropped so
    # Head and an arm bone never coexist on one vertex
    entry6 = weights(6)
    head6 = entry6.get("Head", 0.0)
    arm6 = sum(v for k, v in entry6.items() if "Arm" in k or "Hand" in k)
    assert not (head6 > 0.0 and arm6 > 0.0), entry6
    assert repaired >= 1
    assert removed >= 5

    sys.modules.pop("bpy", None)
    sys.modules.pop("mathutils", None)


# --------------------------------------------------------------------------- #
# 2. service delegation + defaults
# --------------------------------------------------------------------------- #
def test_rig_auto_humanoid_defaults_and_report(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).rig_auto_humanoid(
        path=blend.name, output_path="rigged.fbx"
    )

    assert out["status"] == "ok"
    assert out["tool"] == "blender.coder.rig_auto_humanoid"
    assert out["source_untouched"] is True
    assert out["detected_pose"] == "t_pose"
    assert out["bone_count"] == 19
    assert out["max_influences_after"] == 4
    assert out["unweighted_vertex_count_after"] == 0
    assert out["armature_modifier"]["use_bone_envelopes"] is False
    assert out["mesh_parent"] == "Armature"
    assert out["deformation_test"]["pose_reset_residual_max"] == 0.0
    # Task 9C weight cleanup report fields
    assert out["head_to_arm_max_weight_after_cleanup"] == 0.0
    assert out["cross_side_bleed_count_before_cleanup"] == 344
    assert out["cross_side_bleed_count_after_cleanup"] == 12
    assert out["cross_side_bleed_max_weight_before_cleanup"] == 0.217
    assert out["cross_side_bleed_max_weight_after_cleanup"] == 0.0
    assert out["head_to_arm_max_weight_before_cleanup"] == 0.484
    assert out["removed_weight_assignment_count"] == 1087
    assert out["repaired_unweighted_vertex_count"] == 4
    assert out["cross_side_bleed_outside_midline_count_after_cleanup"] == 0
    assert out["weight_cleanup"]["midline_half_band_pct_of_height"] == 0.035
    assert out["weight_cleanup"]["head_region_allowed_bones"] == [
        "Head", "Neck", "Chest"
    ]

    assert len(calls) == 1
    args = _script_args(calls[0])
    assert args[0] == str(blend)
    assert args[1] == str(tmp_path / "rigged.fbx")
    assert args[2] == "fbx"
    assert args[3] == "auto"
    assert args[4] == "auto"
    assert args[5] == "Armature"
    assert args[6] == "true"


def test_rig_auto_humanoid_forwards_options(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).rig_auto_humanoid(
        path=blend.name,
        output_path="rigged.glb",
        overwrite=True,
        pose_mode="a_pose",
        forward_axis="-y",
        armature_name="Rig",
        report_deformation_test=False,
    )

    assert out["status"] == "ok"
    args = _script_args(calls[0])
    assert args[3] == "a_pose"
    assert args[4] == "-Y"
    assert args[5] == "Rig"
    assert args[6] == "false"


# --------------------------------------------------------------------------- #
# 3. pre-Blender validation (no command may be issued)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"pose_mode": "sitting"}, "pose_mode"),
        ({"forward_axis": "+Z"}, "forward_axis"),
    ],
)
def test_rig_auto_humanoid_rejects_bad_options(
    tmp_path, monkeypatch, kwargs, expected
):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).rig_auto_humanoid(
        path=blend.name, output_path="rigged.fbx", **kwargs
    )

    assert out["status"] == "error"
    assert expected in out["reason"]
    assert calls == []


def test_rig_auto_humanoid_rejects_same_output_path(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).rig_auto_humanoid(
        path=blend.name, output_path=blend.name, overwrite=True
    )

    assert out["status"] == "error"
    assert "tidak boleh ditimpa" in out["reason"]
    assert calls == []


def test_rig_auto_humanoid_rejects_existing_output_without_overwrite(
    tmp_path, monkeypatch
):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    (tmp_path / "rigged.fbx").write_bytes(b"existing")
    calls = _mock_blender(monkeypatch, svc_mod)

    out = svc_mod.BlenderCoderService(root=tmp_path).rig_auto_humanoid(
        path=blend.name, output_path="rigged.fbx"
    )

    assert out["status"] == "error"
    assert "sudah ada" in out["reason"]
    assert calls == []


def test_rig_auto_humanoid_surfaces_script_rejection(tmp_path, monkeypatch):
    svc_mod = _service_module()
    blend = _make_blend(tmp_path)
    payload = {
        "ok": False,
        "error_type": "RigRejected",
        "error": "Armature sudah ada (Rig) — rig otomatis tidak menimpa rig yang sudah ada.",
        "where": "",
    }
    calls = _mock_blender(monkeypatch, svc_mod, payload=payload, writes=False)

    out = svc_mod.BlenderCoderService(root=tmp_path).rig_auto_humanoid(
        path=blend.name, output_path="rigged.fbx"
    )

    assert out["status"] == "error"
    assert "Armature sudah ada" in out["reason"]
    assert not (tmp_path / "rigged.fbx").exists()
    args = _script_args(calls[0])
    assert args[1].endswith("rigged.fbx")


# --------------------------------------------------------------------------- #
# 4. tool layer wiring
# --------------------------------------------------------------------------- #
def test_tools_expose_rig_auto_humanoid(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _tools_module()
    _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)
    by_name = {
        t.name: t for t in tools_mod.build_blender_tools(service, root=tmp_path)
    }

    tool = by_name["blender.coder.rig_auto_humanoid"]
    assert len(tool.description) < 900
    assert tool.action_class.value == "command_execution"
    assert tool.requires_approval is True
    assert tool.input_schema["required"] == ["path", "output_path"]
    props = tool.input_schema["properties"]
    assert set(props) >= {
        "path",
        "output_path",
        "overwrite",
        "pose_mode",
        "forward_axis",
        "armature_name",
        "report_deformation_test",
    }
    assert props["pose_mode"]["enum"] == ["auto", "t_pose", "a_pose", "arms_down"]
    assert props["forward_axis"]["enum"] == ["auto", "+Y", "-Y", "+X", "-X"]


def test_rig_tool_executes_through_service(tmp_path, monkeypatch):
    svc_mod = _service_module()
    tools_mod = _tools_module()
    blend = _make_blend(tmp_path)
    calls = _mock_blender(monkeypatch, svc_mod)
    service = svc_mod.BlenderCoderService(root=tmp_path)
    by_name = {
        t.name: t for t in tools_mod.build_blender_tools(service, root=tmp_path)
    }

    out = by_name["blender.coder.rig_auto_humanoid"].execute(
        path=blend.name, output_path="rigged.fbx", overwrite=False
    )

    assert out["status"] == "ok"
    args = _script_args(calls[0])
    assert args[3] == "auto"
    assert args[4] == "auto"
    assert args[5] == "Armature"
