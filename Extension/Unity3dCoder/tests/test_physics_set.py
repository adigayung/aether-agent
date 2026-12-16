"""Mocked-CLI tests for the 31st Unity3dCoder tool ``unity3d.coder.physics_set``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_PhysicsSet.cs`` script and writes the Unity
``-logFile`` + the JSON result file (``<logFile>.result.json``) that mirrors the
Rigidbody / Collider / layer / tag / isStatic read-back of the C# script.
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

if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from agent_ai.tools.base import ToolValidationError  # noqa: E402

TOOLS_PATH = EXT_DIR / "tools" / "unity_tools.py"
SERVICE_PATH = EXT_DIR / "services" / "unity_service.py"

SCRIPT_NAME = "AetherTools_PhysicsSet.cs"
METHOD = "AetherTools_PhysicsSet.SetPhysics"
TIMEOUT = 120
LOG_NAME = "unity_physics_set.log"

SCENE_REL = "Assets/Scenes/SampleScene.unity"
TARGET = "Player"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _scene_text(*blocks) -> str:
    header = "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n"
    return header + "".join(blocks)


def _go_block(
    name: str,
    file_id: int = 100,
    transform_id: int = 101,
    tag: str = "Untagged",
    layer: int = 0,
) -> str:
    return (
        f"--- !u!1 &{file_id}\n"
        "GameObject:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_Name: {name}\n"
        f"  m_TagString: {tag}\n"
        f"  m_Layer: {layer}\n"
        "  m_IsActive: 1\n"
        f"--- !u!4 &{transform_id}\n"
        "Transform:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {file_id}}}\n"
        "  m_LocalPosition: {x: 0, y: 0, z: 0}\n"
        "  m_Father: {fileID: 0}\n"
    )


def _collider_block(class_id: int, name: str, file_id: int, go_id: int) -> str:
    return (
        f"--- !u!{class_id} &{file_id}\n"
        f"{name}:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {go_id}}}\n"
        "  m_Enabled: 1\n"
        "  m_IsTrigger: 0\n"
    )


def _rigidbody_block(file_id: int, go_id: int) -> str:
    return (
        f"--- !u!54 &{file_id}\n"
        "Rigidbody:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {go_id}}}\n"
        "  m_Mass: 1\n"
        "  m_Drag: 0\n"
        "  m_UseGravity: 1\n"
        "  m_IsKinematic: 0\n"
    )


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


@pytest.fixture(scope="module")
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_physics_set_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_physics_set_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


def _build_scene(tag: str = "Untagged", layer: int = 0) -> str:
    return _scene_text(
        _go_block("Ground", file_id=900, transform_id=901),
        _collider_block(65, "BoxCollider", 902, 900),
        _go_block("Batu", file_id=800, transform_id=801),
        _collider_block(135, "SphereCollider", 802, 800),
        _go_block(
            TARGET,
            file_id=100,
            transform_id=101,
            tag=tag,
            layer=layer,
        ),
        _rigidbody_block(102, 100),
        _collider_block(65, "BoxCollider", 103, 100),
    )


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    scene = _write(root / SCENE_REL, _build_scene())
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "scene": scene, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.PhysicsSetTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + writes log/result JSON."""

    def __init__(self, workspace, *, result=None, log_text="", raises=None, returncode=0) -> None:
        self.root = Path(workspace["root"])
        self.result = result
        self.log_text = log_text
        self.raises = raises
        self.returncode = returncode
        self.commands = []
        self.timeouts = []
        self.script_existed = []
        self.script_texts = []

    @staticmethod
    def _value_after(command, flag):
        return command[command.index(flag) + 1]

    def __call__(self, command, timeout):
        self.commands.append(list(command))
        self.timeouts.append(timeout)
        script = self.root / "Assets" / "Editor" / SCRIPT_NAME
        existed = script.is_file()
        self.script_existed.append(existed)
        self.script_texts.append(script.read_text(encoding="utf-8") if existed else "")
        if existed:
            _write(
                script.with_name(script.name + ".meta"),
                "fileFormatVersion: 2\nguid: " + "9" * 32 + "\n",
            )
        log_path = Path(self._value_after(command, "-logFile"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(self.log_text, encoding="utf-8")
        if self.raises is not None:
            raise self.raises
        if self.result is not None:
            result_path = log_path.with_name(log_path.name + ".result.json")
            result_path.write_text(json.dumps(self.result), encoding="utf-8")
        return subprocess.CompletedProcess(command, self.returncode, "", "")


def _ok_result(**overrides):
    base = {
        "status": "ok",
        "game_object": TARGET,
        "file_id": "100",
        "saved": True,
        "rigidbody_added": False,
        "collider_added": False,
        "has_rigidbody": True,
        "mass": 1.0,
        "drag": 0.0,
        "angular_drag": 0.05,
        "use_gravity": True,
        "is_kinematic": False,
        "collider_type": "BoxCollider",
        "is_trigger": False,
        "center_x": 0.0,
        "center_y": 0.0,
        "center_z": 0.0,
        "size_x": 1.0,
        "size_y": 2.0,
        "size_z": 1.0,
        "layer": 0,
        "layer_name": "Default",
        "tag": "Untagged",
        "is_static": False,
    }
    base.update(overrides)
    return base


def _run(tool, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {"target": TARGET}
    arguments.update(overrides)
    if arguments.get("editor_path") is None:
        arguments.pop("editor_path", None)
    return tool.execute(**arguments)


PLAYER_RIGIDBODY = {
    "mass": 1,
    "drag": 0,
    "angular_drag": 0.05,
    "use_gravity": True,
    "is_kinematic": False,
}
PLAYER_COLLIDER = {"type": "BoxCollider", "is_trigger": False, "size": {"x": 1, "y": 2, "z": 1}}


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.physics_set"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in ("target", "rigidbody", "collider", "layer", "tag", "is_static", "scene_path"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"target"}


def test_generated_script_sets_components(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody=PLAYER_RIGIDBODY,
        collider=PLAYER_COLLIDER,
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_PhysicsSet" in script
    assert "public static void SetPhysics()" in script
    assert "EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single)" in script
    assert "go.GetComponent<Rigidbody>()" in script
    assert "go.AddComponent<Rigidbody>()" in script
    assert "go.GetComponent<Collider>()" in script
    assert "go.AddComponent<BoxCollider>()" in script
    assert "go.AddComponent<SphereCollider>()" in script
    assert "go.AddComponent<CapsuleCollider>()" in script
    assert "body.mass = RbMassValue;" in script
    assert "body.drag = RbDragValue;" in script
    assert "body.angularDrag = RbAngularDragValue;" in script
    assert "body.useGravity = RbUseGravityValue;" in script
    assert "body.isKinematic = RbIsKinematicValue;" in script
    assert "collider.isTrigger = ColliderIsTriggerValue;" in script
    assert "box.size = size;" in script
    assert "LayerMask.NameToLayer(LayerName)" in script
    assert "TagExistsInTagManager(TagName)" in script
    assert "go.isStatic = IsStaticValue;" in script
    assert "EditorSceneManager.SaveScene(scene)" in script
    assert out["status"] == "ok", out


def test_generated_script_embeds_requested_values(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result())
    _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody=PLAYER_RIGIDBODY,
        collider=PLAYER_COLLIDER,
        layer="Default",
        tag="Untagged",
        is_static=False,
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert 'private const string ObjectName = @"' + TARGET + '";' in script
    assert 'private const string RigidbodyFlags = @"mass drag angular_drag use_gravity is_kinematic";' in script
    assert "private const float RbMassValue = 1.0f;" in script
    assert "private const float RbDragValue = 0.0f;" in script
    assert "private const float RbAngularDragValue = 0.05f;" in script
    assert "private const bool RbUseGravityValue = true;" in script
    assert "private const bool RbIsKinematicValue = false;" in script
    assert 'private const string ColliderTypeName = @"BoxCollider";' in script
    assert 'private const string ColliderFlags = @"is_trigger size";' in script
    assert "private const bool ColliderIsTriggerValue = false;" in script
    assert "private const float ColliderSizeX = 1.0f;" in script
    assert "private const float ColliderSizeY = 2.0f;" in script
    assert "private const float ColliderSizeZ = 1.0f;" in script
    assert 'private const string LayerName = @"Default";' in script
    assert 'private const string MiscFlags = @"is_static";' in script


def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), log_text="Unity batchmode log\n")
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody=PLAYER_RIGIDBODY,
        collider=PLAYER_COLLIDER,
        editor_path=str(workspace["editor"]),
    )
    assert cli.script_existed == [True]
    command = cli.commands[0]
    assert command[1:5] == ["-batchmode", "-nographics", "-quit", "-projectPath"]
    assert command[6] == "-executeMethod"
    assert command[7] == METHOD
    assert command[9].replace("\\", "/").endswith(LOG_NAME)
    assert cli.timeouts == [TIMEOUT]
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()
    assert out["tool"] == "unity3d.coder.physics_set"
    assert out["scene"].replace("\\", "/").endswith(SCENE_REL)
    assert out["game_object"] == TARGET
    assert out["physics_verified"] is True
    assert out["unity_status"] == "ok"


# ---------------------------------------------------------------------------
# the required examples
# ---------------------------------------------------------------------------
def test_player_example(tool, workspace, tools_module, monkeypatch):
    """Player: mass 1, drag 0, angular_drag 0.05, gravity, Box (1,2,1), tag Player."""
    _write(workspace["scene"], _build_scene(tag="Player", layer=0))
    cli = FakeCli(workspace, result=_ok_result(tag="Player"))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody=PLAYER_RIGIDBODY,
        collider=PLAYER_COLLIDER,
        layer="Default",
        tag="Player",
        is_static=False,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["rigidbody"]["mass"] == 1.0
    assert out["rigidbody"]["drag"] == 0.0
    assert out["rigidbody"]["angular_drag"] == 0.05
    assert out["rigidbody"]["use_gravity"] is True
    assert out["rigidbody"]["is_kinematic"] is False
    assert out["collider"]["type"] == "BoxCollider"
    assert out["collider"]["is_trigger"] is False
    assert out["collider"]["size"] == [1.0, 2.0, 1.0]
    assert out["layer_name"] == "Default"
    assert out["tag"] == "Player"
    assert out["is_static"] is False


def test_player_terbang_example(tool, workspace, tools_module, monkeypatch):
    """Player Terbang: mass 1, drag 1, use_gravity false, is_kinematic false."""
    cli = FakeCli(
        workspace,
        result=_ok_result(drag=1.0, use_gravity=False, is_kinematic=False),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody={
            "mass": 1,
            "drag": 1,
            "use_gravity": False,
            "is_kinematic": False,
        },
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert 'private const string RigidbodyFlags = @"mass drag use_gravity is_kinematic";' in script
    assert "private const bool RbUseGravityValue = false;" in script
    assert out["status"] == "ok", out
    assert out["rigidbody"]["use_gravity"] is False
    assert out["rigidbody"]["drag"] == 1.0


def test_batu_example(tool, workspace, tools_module, monkeypatch):
    """Batu: mass 0.5, drag 0, gravity true, Sphere radius 0.3, is_trigger false."""
    cli = FakeCli(
        workspace,
        result=_ok_result(
            game_object="Batu",
            file_id="800",
            mass=0.5,
            drag=0.0,
            collider_type="SphereCollider",
            radius=0.3,
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        target="Batu",
        rigidbody={"mass": 0.5, "drag": 0, "use_gravity": True},
        collider={"type": "SphereCollider", "radius": 0.3, "is_trigger": False},
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert 'private const string ColliderTypeName = @"SphereCollider";' in script
    assert "private const float ColliderRadiusValue = 0.3f;" in script
    assert out["status"] == "ok", out
    assert out["collider"]["type"] == "SphereCollider"
    assert out["collider"]["radius"] == 0.3
    assert out["rigidbody"]["mass"] == 0.5


def test_trigger_pintu_example(tool, workspace, tools_module, monkeypatch):
    """Trigger Pintu: mass 0, is_kinematic true, Box, is_trigger true, size (2,3,0.5)."""
    _write(
        workspace["scene"],
        _scene_text(
            _go_block("Gedung", file_id=900, transform_id=901),
            _go_block("Trigger Pintu", file_id=700, transform_id=701),
            _rigidbody_block(702, 700),
            _collider_block(65, "BoxCollider", 703, 700),
        ),
    )
    cli = FakeCli(
        workspace,
        result=_ok_result(
            game_object="Trigger Pintu",
            file_id="700",
            mass=0.0,
            drag=0.0,
            angular_drag=0.05,
            use_gravity=True,
            is_kinematic=True,
            is_trigger=True,
            size_x=2.0,
            size_y=3.0,
            size_z=0.5,
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        target="Trigger Pintu",
        rigidbody={"mass": 0, "is_kinematic": True},
        collider={
            "type": "BoxCollider",
            "is_trigger": True,
            "size": {"x": 2, "y": 3, "z": 0.5},
        },
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert 'private const string RigidbodyFlags = @"mass is_kinematic";' in script
    assert "private const bool RbIsKinematicValue = true;" in script
    assert "private const bool ColliderIsTriggerValue = true;" in script
    assert out["status"] == "ok", out
    assert out["rigidbody"]["is_kinematic"] is True
    assert out["collider"]["is_trigger"] is True
    assert out["collider"]["size"] == [2.0, 3.0, 0.5]


def test_ground_example(tool, workspace, tools_module, monkeypatch):
    """Ground: mass 0, is_kinematic true, Box, is_trigger false, is_static true."""
    cli = FakeCli(
        workspace,
        result=_ok_result(
            game_object="Ground",
            file_id="900",
            mass=0.0,
            is_kinematic=True,
            is_static=True,
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        target="Ground",
        rigidbody={"mass": 0, "is_kinematic": True},
        collider={"type": "BoxCollider", "is_trigger": False},
        is_static=True,
        editor_path=str(workspace["editor"]),
    )
    assert 'private const bool IsStaticValue = true;' in cli.script_texts[0]
    assert out["status"] == "ok", out
    assert out["is_static"] is True


def test_capsule_collider_radius_and_height(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(
            collider_type="CapsuleCollider",
            radius=0.5,
            height=2.0,
            size_x=None,
            size_y=None,
            size_z=None,
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        collider={"type": "CapsuleCollider", "radius": 0.5, "height": 2.0},
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert 'private const string ColliderFlags = @"radius height";' in script
    assert "private const float ColliderHeightValue = 2.0f;" in script
    assert out["status"] == "ok", out
    assert out["collider"]["type"] == "CapsuleCollider"
    assert out["collider"]["height"] == 2.0


def test_existing_collider_is_used_when_type_is_omitted(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(is_trigger=True))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        collider={"is_trigger": True},
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert 'private const string ColliderTypeName = @"";' in script
    assert out["status"] == "ok", out
    assert out["collider"]["type"] == "BoxCollider"


def test_rigidbody_only_leaves_collider_untouched(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(mass=2.0))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody={"mass": 2},
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert 'private const string ColliderFlags = @"";' in script
    assert out["status"] == "ok", out


def test_center_is_forwarded(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(center_x=0.0, center_y=1.0, center_z=0.0),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        collider={"center": {"x": 0, "y": 1, "z": 0}},
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert 'private const string ColliderFlags = @"center";' in script
    assert "private const float ColliderCenterY = 1.0f;" in script
    assert out["status"] == "ok", out


def test_camel_case_keys_are_accepted(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody={"mass": 1, "angularDrag": 0.05, "useGravity": True},
        collider={"isTrigger": False},
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert 'private const string RigidbodyFlags = @"mass angular_drag use_gravity";' in script
    assert out["status"] == "ok", out


# ---------------------------------------------------------------------------
# verification failures
# ---------------------------------------------------------------------------
def test_wrong_mass_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(mass=5.0))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody=PLAYER_RIGIDBODY,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Verifikasi physics_set gagal" in out["reason"]
    assert "Rigidbody.mass" in out["reason"]


def test_wrong_use_gravity_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(use_gravity=False))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody=PLAYER_RIGIDBODY,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Rigidbody.use_gravity" in out["reason"]


def test_missing_rigidbody_in_read_back_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(has_rigidbody=False))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody=PLAYER_RIGIDBODY,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Rigidbody tidak ada" in out["reason"]


def test_wrong_is_trigger_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(is_trigger=True))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        collider=PLAYER_COLLIDER,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Collider.isTrigger" in out["reason"]


def test_wrong_size_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(size_y=9.0))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        collider=PLAYER_COLLIDER,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Collider.size.y" in out["reason"]


def test_wrong_collider_type_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(collider_type="SphereCollider"))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        collider={"type": "BoxCollider", "is_trigger": False},
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Collider terbaca" in out["reason"]


def test_size_on_sphere_is_reported_as_not_applicable(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result(
            collider_type="SphereCollider",
            radius=0.3,
            size_x=None,
            size_y=None,
            size_z=None,
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        collider={"type": "SphereCollider", "radius": 0.3, "size": {"x": 1, "y": 1, "z": 1}},
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "collider.size diabaikan" in out["reason"]


def test_wrong_is_static_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(is_static=False))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        is_static=True,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "isStatic" in out["reason"]


def test_wrong_tag_in_read_back_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(tag="Untagged"))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        tag="Player",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "GameObject.tag" in out["reason"]


def test_tag_mismatch_in_scene_yaml_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    """Unity reports tag=Player tapi scene YAML masih Untagged -> gagal."""
    cli = FakeCli(workspace, result=_ok_result(tag="Player"))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        tag="Player",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "m_TagString" in out["reason"]


def test_wrong_layer_name_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(layer=3, layer_name="Water"))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        layer="Default",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "GameObject.layer" in out["reason"]


# ---------------------------------------------------------------------------
# argument / path guards
# ---------------------------------------------------------------------------
def test_blank_target_raises_validation_error(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            target="   ",
            rigidbody=PLAYER_RIGIDBODY,
            editor_path=str(workspace["editor"]),
        )
    assert cli.commands == []


def test_unknown_target_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        target="TidakAda",
        rigidbody=PLAYER_RIGIDBODY,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "NOT_FOUND"
    assert cli.commands == []


def test_unknown_rigidbody_key_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody={"massa": 1},
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "rigidbody.massa tidak dikenal" in out["reason"]
    assert cli.commands == []


def test_unknown_collider_key_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        collider={"diameter": 1},
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "collider.diameter tidak dikenal" in out["reason"]
    assert cli.commands == []


def test_negative_mass_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody={"mass": -1},
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "mass" in out["reason"]
    assert cli.commands == []


def test_unknown_collider_type_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        collider={"type": "MeshCollider"},
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "tidak dikenal" in out["reason"]
    assert cli.commands == []


def test_empty_request_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Tidak ada yang di-setting" in out["reason"]
    assert cli.commands == []


def test_blank_layer_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        layer="   ",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "layer" in out["reason"]
    assert cli.commands == []


def test_non_boolean_is_static_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        is_static="mungkin",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "is_static" in out["reason"]
    assert cli.commands == []


def test_missing_editor_path_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody=PLAYER_RIGIDBODY,
        editor_path=str(workspace["tmp"] / "NoSuch" / "Unity.exe"),
    )
    assert out["status"] == "error"
    assert "editor_path tidak ditemukan" in out["reason"]
    assert cli.commands == []


# ---------------------------------------------------------------------------
# Unity Editor lock guard
# ---------------------------------------------------------------------------
def test_open_unity_editor_blocks_the_cli(tool, workspace, tools_module, monkeypatch):
    """Temp/UnityLockfile ada -> Unity Editor masih terbuka, CLI tidak dijalankan."""
    _write(workspace["root"] / "Temp" / "UnityLockfile", "lock")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody=PLAYER_RIGIDBODY,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "masih terbuka" in out["reason"]
    assert cli.commands == []


# ---------------------------------------------------------------------------
# Unity statuses / CLI failures
# ---------------------------------------------------------------------------
def test_unity_collider_not_found_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result={"status": "COLLIDER_NOT_FOUND", "game_object": TARGET})
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody=PLAYER_RIGIDBODY,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "COLLIDER_NOT_FOUND"
    assert "Collider" in out["reason"]


def test_unity_tag_not_found_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "TAG_NOT_FOUND", "tag": "Player"})
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        tag="Player",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "TAG_NOT_FOUND"
    assert "TagManager" in out["reason"]


def test_unity_layer_not_found_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result={"status": "LAYER_NOT_FOUND", "layer": "Hutan"})
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        layer="Hutan",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "LAYER_NOT_FOUND"
    assert "Hutan" in out["reason"]


def test_unity_error_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "ERROR", "reason": "boom"})
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody=PLAYER_RIGIDBODY,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "boom" in out["reason"]


def test_timeout_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace, raises=subprocess.TimeoutExpired(cmd=["Unity.exe"], timeout=TIMEOUT)
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody=PLAYER_RIGIDBODY,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "timeout" in out["reason"].lower()


def test_temp_script_removed_when_cli_raises(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, raises=OSError("unity exploded"))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        rigidbody=PLAYER_RIGIDBODY,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "gagal dijalankan" in out["reason"]
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()
