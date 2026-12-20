"""Partial pytest untuk 3 tool komponen baru (BUKAN full suite).

Cakupan HANYA:
  * ``unity3d.coder.camera_set``
  * ``unity3d.coder.character_controller_set``
  * ``unity3d.coder.navmesh_agent_set``

Unity TIDAK pernah dijalankan: ``scene_tools._run_unity_cli`` di-monkeypatch
dengan fake yang mencatat command, membaca script sementara
``Assets/Editor/AetherTools_ComponentSet.cs`` yang dihasilkan, lalu menulis
``-logFile`` + ``<logFile>.result.json`` yang meniru read-back script C#.

Jalankan hanya file ini (bukan full pytest):

    python -m pytest Extension/Unity3dCoder/tests/test_component_set_tools.py -q
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

_THIS = Path(__file__).resolve()
EXT_DIR = _THIS.parents[1]
REPO_ROOT = _THIS.parents[3]

TOOLS_DIR = EXT_DIR / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from agent_ai.tools.base import ToolValidationError  # noqa: E402

COMPONENTS_PATH = TOOLS_DIR / "components_tools.py"
SERVICE_PATH = EXT_DIR / "services" / "unity_service.py"

SCRIPT_NAME = "AetherTools_ComponentSet.cs"
METHOD = "AetherTools_ComponentSet.SetComponent"
SCENE_REL = "Assets/Scenes/SampleScene.unity"
PREFAB_REL = "Assets/Prefabs/Player.prefab"
TARGET = "Player"


# ---------------------------------------------------------------------------
# helper
# ---------------------------------------------------------------------------
def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _scene_text(*blocks: str) -> str:
    return "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n" + "".join(blocks)


def _go_block(name: str, file_id: int, transform_id: int) -> str:
    return (
        f"--- !u!1 &{file_id}\n"
        "GameObject:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_Name: {name}\n"
        "  m_TagString: Untagged\n"
        "  m_Layer: 0\n"
        "  m_IsActive: 1\n"
        f"--- !u!4 &{transform_id}\n"
        "Transform:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {file_id}}}\n"
        "  m_LocalPosition: {x: 0, y: 0, z: 0}\n"
        "  m_Father: {fileID: 0}\n"
    )


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


@pytest.fixture(scope="module")
def components_module():
    return _load_module(COMPONENTS_PATH, "_unity3d_coder_components_tools")


@pytest.fixture(scope="module")
def scene_tools_module():
    # modul scene_tools SUNGGUHAN (sama dengan yang dipakai components_tools)
    import scene_tools  # noqa: F401

    return sys.modules["scene_tools"]


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_components_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    scene = _write(
        root / SCENE_REL,
        _scene_text(
            _go_block("Main Camera", 200, 201),
            _go_block(TARGET, 100, 101),
            _go_block("BalokKayu", 300, 301),
        ),
    )
    prefab = _write(root / PREFAB_REL, _scene_text(_go_block(TARGET, 500, 501)))
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "scene": scene, "prefab": prefab, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def camera_tool(components_module, service_module, workspace):
    svc = service_module.Unity3dCoderService(editor_path=str(workspace["editor"]))
    return components_module.CameraSetTool(svc, root=workspace["root"])


@pytest.fixture
def cc_tool(components_module, service_module, workspace):
    svc = service_module.Unity3dCoderService(editor_path=str(workspace["editor"]))
    return components_module.CharacterControllerSetTool(svc, root=workspace["root"])


@pytest.fixture
def nav_tool(components_module, service_module, workspace):
    svc = service_module.Unity3dCoderService(editor_path=str(workspace["editor"]))
    return components_module.NavMeshAgentSetTool(svc, root=workspace["root"])


class FakeCli:
    """Pengganti ``scene_tools._run_unity_cli`` — catat + tulis log/result JSON."""

    def __init__(self, workspace, *, result=None, log_text="", raises=None, returncode=0) -> None:
        self.root = Path(workspace["root"])
        self.result = result
        self.log_text = log_text
        self.raises = raises
        self.returncode = returncode
        self.commands = []
        self.script_texts = []

    @staticmethod
    def _value_after(command, flag):
        return command[command.index(flag) + 1]

    def __call__(self, command, timeout):
        self.commands.append(list(command))
        script = self.root / "Assets" / "Editor" / SCRIPT_NAME
        existed = script.is_file()
        self.script_texts.append(script.read_text(encoding="utf-8") if existed else "")
        if existed:
            _write(script.with_name(script.name + ".meta"), "fileFormatVersion: 2\nguid: " + "9" * 32 + "\n")
        log_path = Path(self._value_after(command, "-logFile"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(self.log_text, encoding="utf-8")
        if self.raises is not None:
            raise self.raises
        if self.result is not None:
            result_path = log_path.with_name(log_path.name + ".result.json")
            result_path.write_text(json.dumps(self.result), encoding="utf-8")
        return subprocess.CompletedProcess(command, self.returncode, "", "")


def _install(monkeypatch, scene_tools_module, cli):
    monkeypatch.setattr(scene_tools_module, "_run_unity_cli", cli)


def _call(tool, workspace, **arguments):
    """execute + editor_path default (stub Unity.exe di workspace test)."""
    arguments.setdefault("editor_path", str(workspace["editor"]))
    return tool.execute(**arguments)


def _camera_result(**overrides):
    base = {
        "status": "ok",
        "asset": SCENE_REL,
        "game_object": TARGET,
        "kind": "camera",
        "file_id": "100",
        "component_type": "Camera",
        "component_added": False,
        "saved": True,
        "before_fov": 60.0,
        "before_near": 0.3,
        "before_far": 1000.0,
        "before_depth": 0.0,
        "before_clear_flags": "Skybox",
        "before_bg_r": 0.19,
        "before_bg_g": 0.3,
        "before_bg_b": 0.47,
        "before_bg_a": 1.0,
        "fov": 75.0,
        "near": 0.1,
        "far": 500.0,
        "depth": -1.0,
        "clear_flags": "SolidColor",
        "bg_r": 0.1,
        "bg_g": 0.2,
        "bg_b": 0.3,
        "bg_a": 1.0,
    }
    base.update(overrides)
    return base


def _cc_result(**overrides):
    base = {
        "status": "ok",
        "asset": SCENE_REL,
        "game_object": TARGET,
        "kind": "character_controller",
        "file_id": "100",
        "component_type": "CharacterController",
        "component_added": True,
        "saved": True,
        "before_radius": 0.0,
        "before_height": 0.0,
        "before_center_x": 0.0,
        "before_center_y": 0.0,
        "before_center_z": 0.0,
        "before_slope_limit": 0.0,
        "before_step_offset": 0.0,
        "before_skin_width": 0.0,
        "radius": 0.4,
        "height": 1.9,
        "center_x": 0.0,
        "center_y": 0.95,
        "center_z": 0.0,
        "slope_limit": 45.0,
        "step_offset": 0.3,
        "skin_width": 0.08,
    }
    base.update(overrides)
    return base


def _nav_result(**overrides):
    base = {
        "status": "ok",
        "asset": SCENE_REL,
        "game_object": TARGET,
        "kind": "navmesh_agent",
        "file_id": "100",
        "component_type": "NavMeshAgent",
        "component_added": True,
        "saved": True,
        "before_radius": 0.5,
        "before_height": 2.0,
        "before_speed": 3.5,
        "before_angular_speed": 120.0,
        "before_acceleration": 8.0,
        "before_stopping_distance": 0.0,
        "radius": 0.6,
        "height": 1.8,
        "speed": 5.0,
        "angular_speed": 240.0,
        "acceleration": 12.0,
        "stopping_distance": 0.5,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# 1. kontrak tool + registrasi
# ---------------------------------------------------------------------------
def test_three_tools_have_namespaced_contract(camera_tool, cc_tool, nav_tool):
    assert camera_tool.name == "unity3d.coder.camera_set"
    assert cc_tool.name == "unity3d.coder.character_controller_set"
    assert nav_tool.name == "unity3d.coder.navmesh_agent_set"
    for tool in (camera_tool, cc_tool, nav_tool):
        assert tool.requires_approval is True
        assert tool.input_schema["required"] == ["asset_path", "target"]


def test_builders_are_registered_in_unity_tools_module(components_module):
    import unity_tools  # modul sungguhan (jalur registrasi extension.py)

    names = [cls.__name__ for cls in unity_tools.COMPONENT_TOOL_CLASSES]
    assert names == ["CameraSetTool", "CharacterControllerSetTool", "NavMeshAgentSetTool"]
    for builder in (
        "build_camera_set_tool",
        "build_character_controller_set_tool",
        "build_navmesh_agent_set_tool",
    ):
        assert callable(getattr(unity_tools, builder)), builder
    # tool lama tidak hilang / tidak di-rename
    assert "PhysicsSetTool" in [cls.__name__ for cls in unity_tools.SETTING_TOOL_CLASSES]
    for legacy in ("build_physics_set_tool", "build_lod_group_set_tool", "build_animator_set_tool"):
        assert callable(getattr(unity_tools, legacy)), legacy


def test_tools_are_actually_registered_through_extension(workspace):
    """Bukti jalur registrasi nyata: extension.py -> context.tools.register."""
    ext_spec = importlib.util.spec_from_file_location(
        "_aether_unity3d_coder_extension_component_test", str(EXT_DIR / "extension.py")
    )
    assert ext_spec is not None and ext_spec.loader is not None
    ext_mod = importlib.util.module_from_spec(ext_spec)
    sys.modules[ext_spec.name] = ext_mod
    ext_spec.loader.exec_module(ext_mod)  # type: ignore[attr-defined]

    class _Config:
        def get(self, key, default=None):
            return str(workspace["editor"]) if key == "editor_path" else default

        def register(self, **kwargs):
            return None

    class _Tools:
        def __init__(self):
            self.registered = []

        def register(self, tool):
            self.registered.append(tool)

    class _Context:
        def __init__(self):
            self.tools = _Tools()
            self.config = _Config()
            self.storage = None

    ctx = _Context()
    ext = ext_mod.Unity3dCoderExtension()
    ext.enable(ctx, root=str(workspace["root"]))
    names = [getattr(tool, "name", "") for tool in ctx.tools.registered]
    assert "unity3d.coder.camera_set" in names
    assert "unity3d.coder.character_controller_set" in names
    assert "unity3d.coder.navmesh_agent_set" in names
    # tool lama tetap terdaftar
    assert "unity3d.coder.physics_set" in names


# ---------------------------------------------------------------------------
# 2. validasi nilai (ditolak SEBELUM Unity dijalankan)
# ---------------------------------------------------------------------------
def test_camera_rejects_fov_out_of_range(camera_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace)
    _install(monkeypatch, scene_tools_module, cli)
    for bad in (0, 180, -5, 360):
        out = camera_tool.execute(asset_path=SCENE_REL, target=TARGET, fov=bad)
        assert out["status"] == "error", bad
        assert "fov" in out["reason"]
    assert cli.commands == [], "Unity tidak boleh dijalankan saat argumen tidak valid"


def test_camera_rejects_bad_near_far_clear_flags(camera_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace)
    _install(monkeypatch, scene_tools_module, cli)
    assert camera_tool.execute(asset_path=SCENE_REL, target=TARGET, near=0)["status"] == "error"
    assert camera_tool.execute(asset_path=SCENE_REL, target=TARGET, far=-1)["status"] == "error"
    out = camera_tool.execute(asset_path=SCENE_REL, target=TARGET, near=10, far=5)
    assert out["status"] == "error" and "far" in out["reason"]
    out = camera_tool.execute(asset_path=SCENE_REL, target=TARGET, clear_flags="kuning")
    assert out["status"] == "error" and "clear_flags" in out["reason"]
    out = camera_tool.execute(asset_path=SCENE_REL, target=TARGET, background_color="#zzz")
    assert out["status"] == "error" and "background_color" in out["reason"]
    out = camera_tool.execute(asset_path=SCENE_REL, target=TARGET, background_color={"r": 2})
    assert out["status"] == "error"
    assert cli.commands == []


def test_character_controller_rejects_negative_radius(cc_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace)
    _install(monkeypatch, scene_tools_module, cli)
    out = cc_tool.execute(asset_path=SCENE_REL, target=TARGET, radius=-1)
    assert out["status"] == "error" and "radius" in out["reason"]
    assert cc_tool.execute(asset_path=SCENE_REL, target=TARGET, height=0)["status"] == "error"
    assert cc_tool.execute(asset_path=SCENE_REL, target=TARGET, slope_limit=120)["status"] == "error"
    assert cc_tool.execute(asset_path=SCENE_REL, target=TARGET, step_offset=-0.5)["status"] == "error"
    assert cc_tool.execute(asset_path=SCENE_REL, target=TARGET, skin_width=-1)["status"] == "error"
    out = cc_tool.execute(asset_path=SCENE_REL, target=TARGET, center="tengah")
    assert out["status"] == "error" and "center" in out["reason"]
    assert cli.commands == []


def test_navmesh_agent_rejects_negative_values(nav_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace)
    _install(monkeypatch, scene_tools_module, cli)
    for key in (
        "radius",
        "height",
        "speed",
        "angular_speed",
        "acceleration",
        "stopping_distance",
    ):
        out = nav_tool.execute(asset_path=SCENE_REL, target=TARGET, **{key: -2})
        assert out["status"] == "error", key
        assert key in out["reason"]
    out = nav_tool.execute(asset_path=SCENE_REL, target=TARGET, jump_power=5)
    assert out["status"] == "error" and "jump_power" in out["reason"]
    assert cli.commands == []


def test_requires_at_least_one_field(camera_tool, cc_tool, nav_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace)
    _install(monkeypatch, scene_tools_module, cli)
    for tool in (camera_tool, cc_tool, nav_tool):
        out = tool.execute(asset_path=SCENE_REL, target=TARGET)
        assert out["status"] == "error"
        assert "Tidak ada yang di-setting" in out["reason"]
    assert cli.commands == []


def test_missing_target_raises_validation_error(camera_tool):
    with pytest.raises(ToolValidationError):
        camera_tool.execute(asset_path=SCENE_REL, target="   ")


# ---------------------------------------------------------------------------
# 3. object tidak ketemu -> error jelas + sebut object yang ada, tanpa Unity
# ---------------------------------------------------------------------------
def test_target_not_found_lists_existing_objects(camera_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace)
    _install(monkeypatch, scene_tools_module, cli)
    out = camera_tool.execute(asset_path=SCENE_REL, target="TidakAda", fov=70)
    assert out["status"] == "error"
    assert out["unity_status"] == "NOT_FOUND"
    assert "TidakAda" in out["reason"]
    for expected in ("Main Camera", TARGET, "BalokKayu"):
        assert expected in out["reason"], expected
    assert sorted(out["available_objects"]) == sorted(["Main Camera", TARGET, "BalokKayu"])
    assert cli.commands == [], "Unity tidak boleh dijalankan saat object tidak ada"


def test_target_not_found_also_for_new_component_tools(cc_tool, nav_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace)
    _install(monkeypatch, scene_tools_module, cli)
    for tool, extra in ((cc_tool, {"radius": 0.5}), (nav_tool, {"speed": 4})):
        out = tool.execute(asset_path=SCENE_REL, target="Ghost", **extra)
        assert out["status"] == "error"
        assert "BalokKayu" in out["reason"]
    assert cli.commands == []


# ---------------------------------------------------------------------------
# 4. jalur sukses: field terkirim di script, read-back sebelum/sesudah
# ---------------------------------------------------------------------------
def test_camera_set_partial_fields_success(camera_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_camera_result())
    _install(monkeypatch, scene_tools_module, cli)
    out = camera_tool.execute(
        asset_path=SCENE_REL,
        target=TARGET,
        fov=75,
        near=0.1,
        far=500,
        clear_flags="solidcolor",
        background_color="#1A334D",
        depth=-1,
    )
    assert out["status"] == "ok", out
    assert out["component"] == "Camera"
    assert out["fields_set"] == ["fov", "near", "far", "depth", "clear_flags", "background_color"]
    assert out["before"]["fov"] == 60.0
    assert out["after"]["fov"] == 75.0
    assert out["after"]["clear_flags"] == "SolidColor"
    assert out["verified"] is True

    script = cli.script_texts[0]
    assert "AetherTools_ComponentSet" in script
    assert 'Kind = @"camera"' in script
    assert "fov near far depth clear_flags background_color" in script
    assert "CameraClearFlags.SolidColor" in script
    command = cli.commands[0]
    assert METHOD in " ".join(command)
    assert command[command.index("-logFile") + 1]


def test_camera_set_only_sent_fields_are_touched(camera_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_camera_result(fov=90.0))
    _install(monkeypatch, scene_tools_module, cli)
    out = camera_tool.execute(asset_path=SCENE_REL, target=TARGET, fov=90)
    assert out["status"] == "ok", out
    assert out["fields_set"] == ["fov"]
    # flag yang tidak dikirim TIDAK boleh masuk daftar flag script C#
    flags_line = [line for line in cli.script_texts[0].splitlines() if "Flags =" in line][0]
    assert '"fov"' in flags_line
    for absent in ("near", "far", "depth", "clear_flags", "background_color"):
        assert absent not in flags_line


def test_camera_set_readback_mismatch_is_error(camera_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_camera_result(fov=60.0))
    _install(monkeypatch, scene_tools_module, cli)
    out = camera_tool.execute(asset_path=SCENE_REL, target=TARGET, fov=75)
    assert out["status"] == "error"
    assert "Verifikasi camera_set gagal" in out["reason"]
    assert "fov" in out["reason"]


def test_camera_set_missing_component_is_clear_error(camera_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "COMPONENT_NOT_FOUND", "components": "Transform, MeshFilter"})
    _install(monkeypatch, scene_tools_module, cli)
    out = camera_tool.execute(asset_path=SCENE_REL, target=TARGET, fov=70)
    assert out["status"] == "error"
    assert "Camera" in out["reason"]
    assert "Transform, MeshFilter" in out["reason"]


def test_character_controller_set_adds_component(cc_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_cc_result())
    _install(monkeypatch, scene_tools_module, cli)
    out = cc_tool.execute(
        asset_path=SCENE_REL,
        target=TARGET,
        radius=0.4,
        height=1.9,
        center={"x": 0, "y": 0.95, "z": 0},
        slope_limit=45,
        step_offset=0.3,
        skin_width=0.08,
    )
    assert out["status"] == "ok", out
    assert out["component"] == "CharacterController"
    assert out["component_added"] is True
    assert out["after"]["radius"] == 0.4
    assert out["after"]["height"] == 1.9
    assert out["after"]["center_y"] == 0.95
    assert out["after"]["slope_limit"] == 45.0
    assert out["before"]["height"] == 0.0  # komponen baru dipasang
    script = cli.script_texts[0]
    assert "AddComponent<CharacterController>" in script
    assert 'Kind = @"character_controller"' in script


def test_navmesh_agent_set_adds_component(nav_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_nav_result())
    _install(monkeypatch, scene_tools_module, cli)
    out = nav_tool.execute(
        asset_path=SCENE_REL,
        target=TARGET,
        radius=0.6,
        height=1.8,
        speed=5,
        angular_speed=240,
        acceleration=12,
        stopping_distance=0.5,
    )
    assert out["status"] == "ok", out
    assert out["component"] == "NavMeshAgent"
    assert out["component_added"] is True
    assert out["before"]["speed"] == 3.5
    assert out["after"]["speed"] == 5.0
    assert out["after"]["stopping_distance"] == 0.5
    assert "AddComponent<NavMeshAgent>" in cli.script_texts[0]


def test_navmesh_partial_only_speed(nav_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_nav_result(speed=9.0, height=2.0, radius=0.5,
                                                 angular_speed=120.0, acceleration=8.0,
                                                 stopping_distance=0.0))
    _install(monkeypatch, scene_tools_module, cli)
    out = nav_tool.execute(asset_path=SCENE_REL, target=TARGET, speed=9)
    assert out["status"] == "ok", out
    assert out["fields_set"] == ["speed"]
    flags_line = [line for line in cli.script_texts[0].splitlines() if "Flags =" in line][0]
    assert "speed" in flags_line
    for absent in ("radius", "height", "angular_speed", "acceleration", "stopping_distance"):
        assert absent not in flags_line


# ---------------------------------------------------------------------------
# 5. prefab didukung (tanpa scene_parse)
# ---------------------------------------------------------------------------
def test_camera_set_works_on_prefab(camera_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_camera_result(asset=PREFAB_REL))
    _install(monkeypatch, scene_tools_module, cli)
    out = camera_tool.execute(asset_path=PREFAB_REL, target=TARGET, fov=75)
    assert out["status"] == "ok", out
    assert out["asset_kind"] == "prefab"
    script = cli.script_texts[0]
    assert "IsPrefab = true" in script
    assert "PrefabUtility.LoadPrefabContents" in script
    assert "PrefabUtility.SaveAsPrefabAsset" in script


def test_character_controller_works_on_prefab(cc_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_cc_result(asset=PREFAB_REL))
    _install(monkeypatch, scene_tools_module, cli)
    out = cc_tool.execute(asset_path=PREFAB_REL, target=TARGET, radius=0.4)
    assert out["status"] == "ok", out
    assert out["asset_kind"] == "prefab"
    assert "IsPrefab = true" in cli.script_texts[0]


def test_wrong_asset_suffix_rejected(camera_tool, workspace):
    out = camera_tool.execute(asset_path=PREFAB_REL.replace(".prefab", ".txt"), target=TARGET, fov=70)
    assert out["status"] == "error"
    assert ".unity" in out["reason"] or "bukan scene" in out["reason"]


# ---------------------------------------------------------------------------
# 6. kegagalan Unity tetap error (tidak ada sukses palsu)
# ---------------------------------------------------------------------------
def test_unity_error_status_becomes_tool_error(camera_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "ERROR", "reason": "NullReferenceException: boom"})
    _install(monkeypatch, scene_tools_module, cli)
    out = camera_tool.execute(asset_path=SCENE_REL, target=TARGET, fov=70)
    assert out["status"] == "error"
    assert "NullReferenceException" in out["reason"]


def test_unity_reads_no_result_is_error(nav_tool, workspace, scene_tools_module, monkeypatch):
    cli = FakeCli(workspace, result=None)
    _install(monkeypatch, scene_tools_module, cli)
    out = nav_tool.execute(asset_path=SCENE_REL, target=TARGET, speed=4)
    assert out["status"] == "error"
    assert "JSON" in out["reason"]
