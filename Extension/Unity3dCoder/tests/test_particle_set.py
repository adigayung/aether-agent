"""Mocked-CLI tests for the 24th Unity3dCoder tool ``unity3d.coder.particle_set``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_ParticleSet.cs`` script, writes the Unity
``-logFile`` plus the JSON result file (``<logFile>.result.json``) and rewrites
the ``.unity`` scene the way ``GetComponent<ParticleSystem>() ??
AddComponent<ParticleSystem>()`` + the main/shape/emission modules +
``EditorSceneManager.SaveScene`` would.

Verification is read-back based: the tool compares the color / speed / size /
lifetime / shape / emission Unity read back with the request, and checks that
the ParticleSystem component really is on the GameObject (``scene_parse``).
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

SCRIPT_NAME = "AetherTools_ParticleSet.cs"
METHOD = "AetherTools_ParticleSet.SetParticle"
TIMEOUT = 120
LOG_NAME = "unity_particle_set.log"

SCENE_REL = "Assets/Scenes/SampleScene.unity"

GO_ID, GO_TRANSFORM, PARTICLE_ID = 100, 400, 1980000

#: The 7 examples the tool must handle (name, hex color, speed, size, lifetime,
#: shape, emission rate).
EXAMPLES = [
    ("Api", "#FF4500", 7, 0.5, 0.5, "Cone", 25),
    ("Air", "#00BFFF", 5, 0.4, 1.0, "Sphere", 20),
    ("Es", "#ADD8E6", 5, 0.3, 1.0, "Sphere", 15),
    ("Tanah", "#8B4513", 3, 0.8, 0.8, "Sphere", 12),
    ("Petir", "#FFFF00", 10, 0.2, 0.3, "Cone", 40),
    ("Kayu", "#D2B48C", 3, 0.5, 0.5, "Cone", 10),
    ("Besi", "#C0C0C0", 8, 0.25, 0.3, "Cone", 30),
]


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _go_block(name) -> str:
    return (
        f"--- !u!1 &{GO_ID}\n"
        "GameObject:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_Name: {name}\n"
        "  m_TagString: Untagged\n"
        "  m_IsActive: 1\n"
        f"--- !u!4 &{GO_TRANSFORM}\n"
        "Transform:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {GO_ID}}}\n"
        "  m_LocalPosition: {x: 0, y: 0, z: 0}\n"
        "  m_Father: {fileID: 0}\n"
    )


def _particle_block(particle_id=PARTICLE_ID) -> str:
    return (
        f"--- !u!198 &{particle_id}\n"
        "ParticleSystem:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {GO_ID}}}\n"
        "  m_Enabled: 1\n"
        "  InitialModule:\n"
        "    startLifetime: 0.5\n"
    )


def _scene_text(name, *, with_particles=False) -> str:
    header = "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n"
    body = _go_block(name)
    if with_particles:
        body += _particle_block()
    return header + body


def _hex_to_rgba(value: str):
    text = value.lstrip("#")
    channels = [int(text[i : i + 2], 16) / 255.0 for i in range(0, 6, 2)]
    return channels[0], channels[1], channels[2], 1.0


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


@pytest.fixture(scope="module")
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_particle_set_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_particle_set_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    scene = _write(root / SCENE_REL, _scene_text("Api"))
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "scene": scene, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.ParticleSetTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + simulates the ParticleSystem."""

    def __init__(
        self,
        workspace,
        *,
        result=None,
        scene_after=None,
        log_text="",
        raises=None,
        returncode=0,
    ) -> None:
        self.root = Path(workspace["root"])
        self.scene = Path(workspace["scene"])
        self.result = result
        self.scene_after = scene_after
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
                "fileFormatVersion: 2\nguid: " + "6" * 36 + "\n",
            )
        log_path = Path(self._value_after(command, "-logFile"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(self.log_text, encoding="utf-8")
        if self.raises is not None:
            raise self.raises
        if self.scene_after is not None:
            self.scene.write_text(self.scene_after, encoding="utf-8")
        if self.result is not None:
            result_path = log_path.with_name(log_path.name + ".result.json")
            result_path.write_text(json.dumps(self.result), encoding="utf-8")
        return subprocess.CompletedProcess(command, self.returncode, "", "")


def _readback_result(
    name, color, speed, size, lifetime, shape, emission, *, added=True, **overrides
):
    r, g, b, a = _hex_to_rgba(color)
    payload = {
        "status": "ok",
        "game_object": name,
        "shape": shape,
        "file_id": str(GO_ID),
        "added": added,
        "saved": True,
        "r": r,
        "g": g,
        "b": b,
        "a": a,
        "speed": speed,
        "size": size,
        "lifetime": lifetime,
        "emission": emission,
    }
    payload.update(overrides)
    return payload


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "target": "Api",
        "color": "#FF4500",
        "speed": 7,
        "size": 0.5,
        "lifetime": 0.5,
        "shape": "Cone",
        "emission": 25,
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.particle_set"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in (
        "target",
        "color",
        "speed",
        "size",
        "lifetime",
        "shape",
        "emission",
        "scene_path",
        "editor_path",
    ):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {
        "target",
        "color",
        "speed",
        "size",
        "lifetime",
        "shape",
        "emission",
    }


# ---------------------------------------------------------------------------
# generated C# script (main / shape / emission modules)
# ---------------------------------------------------------------------------
def test_generated_script_sets_particle_modules(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_readback_result("Api", "#FF4500", 7, 0.5, 0.5, "Cone", 25),
        scene_after=_scene_text("Api", with_particles=True),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_ParticleSet" in script
    assert "public static void SetParticle()" in script
    assert 'private const string ScenePath = @"' + SCENE_REL + '";' in script
    assert 'private const string ObjectName = @"Api";' in script
    assert "private const bool SphereFlag = false;" in script
    assert "private const float SpeedValue = 7.0f;" in script
    assert "private const float SizeValue = 0.5f;" in script
    assert "private const float LifetimeValue = 0.5f;" in script
    assert "private const float RateValue = 25.0f;" in script
    assert "main.startColor = new Color(" in script
    assert "main.startSpeed = SpeedValue;" in script
    assert "main.startSize = SizeValue;" in script
    assert "main.startLifetime = LifetimeValue;" in script
    assert "shape.shapeType = SphereFlag" in script
    assert "ParticleSystemShapeType.Sphere" in script
    assert "ParticleSystemShapeType.Cone" in script
    assert "emission.rateOverTime = RateValue;" in script
    assert "go.GetComponent<ParticleSystem>()" in script
    assert "go.AddComponent<ParticleSystem>()" in script
    assert "EditorSceneManager.SaveScene(scene)" in script
    assert 'NumberField("speed"' in script
    assert out["status"] == "ok", out


def test_sphere_shape_sets_the_flag(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_readback_result("Api", "#00BFFF", 5, 0.4, 1.0, "Sphere", 20),
        scene_after=_scene_text("Api", with_particles=True),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        color="#00BFFF",
        speed=5,
        size=0.4,
        lifetime=1.0,
        shape="Sphere",
        emission=20,
    )
    assert "private const bool SphereFlag = true;" in cli.script_texts[0]
    assert out["status"] == "ok", out
    assert out["shape"] == "Sphere"


# ---------------------------------------------------------------------------
# the 7 documented examples must all work
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("name", "color", "speed", "size", "lifetime", "shape", "emission"), EXAMPLES
)
def test_documented_examples_work(
    tool, workspace, tools_module, monkeypatch, name, color, speed, size, lifetime, shape, emission
):
    """Api / Air / Es / Tanah / Petir / Kayu / Besi must all be settable."""
    _write(workspace["scene"], _scene_text(name))
    cli = FakeCli(
        workspace,
        result=_readback_result(name, color, speed, size, lifetime, shape, emission),
        scene_after=_scene_text(name, with_particles=True),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        target=name,
        color=color,
        speed=speed,
        size=size,
        lifetime=lifetime,
        shape=shape,
        emission=emission,
    )
    assert out["status"] == "ok", out
    assert out["game_object"] == name
    assert out["color"] == color
    assert out["speed"] == speed
    assert out["size"] == size
    assert out["lifetime"] == lifetime
    assert out["shape"] == shape
    assert out["emission"] == emission
    assert out["particle_system_added"] is True
    assert out["scene_verified"] is True


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_readback_result("Api", "#FF4500", 7, 0.5, 0.5, "Cone", 25),
        scene_after=_scene_text("Api", with_particles=True),
        log_text="Unity batchmode log\nExiting batchmode.\n",
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)

    assert cli.script_existed == [True]
    command = cli.commands[0]
    assert command[0] == str(workspace["editor"])
    assert command[1:5] == ["-batchmode", "-nographics", "-quit", "-projectPath"]
    assert command[5] == str(workspace["root"])
    assert command[6] == "-executeMethod"
    assert command[7] == METHOD
    assert command[8] == "-logFile"
    assert command[9].replace("\\", "/").endswith(LOG_NAME)
    assert cli.timeouts == [TIMEOUT]

    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()

    assert out["status"] == "ok", out
    assert out["tool"] == "unity3d.coder.particle_set"
    assert out["particle_set"] is True
    assert out["unity_status"] == "ok"
    assert out["unity_launched"] is True


def test_lowercase_hex_and_shape_are_accepted(tool, workspace, tools_module, monkeypatch):
    # Unity always reports the canonical enum name ("Cone"), even when the
    # argument was written in lowercase.
    cli = FakeCli(
        workspace,
        result=_readback_result("Api", "#ff4500", 7, 0.5, 0.5, "Cone", 25),
        scene_after=_scene_text("Api", with_particles=True),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        color="#ff4500",
        shape="cone",
    )
    assert out["status"] == "ok", out
    assert out["color"] == "#FF4500"
    assert out["shape"] == "Cone"


def test_temp_script_removed_when_cli_raises(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, raises=OSError("unity exploded"))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "gagal dijalankan" in out["reason"]
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()


# ---------------------------------------------------------------------------
# pre-flight checks
# ---------------------------------------------------------------------------
def test_invalid_color_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_readback_result("Api", "#FF4500", 7, 0.5, 0.5, "Cone", 25))
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module, color="merah"
    )
    assert out["status"] == "error"
    assert "color" in out["reason"]
    assert cli.commands == []


def test_short_hex_color_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_readback_result("Api", "#FF4500", 7, 0.5, 0.5, "Cone", 25))
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module, color="#F40"
    )
    assert out["status"] == "error"
    assert "hex" in out["reason"]
    assert cli.commands == []


def test_unknown_shape_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_readback_result("Api", "#FF4500", 7, 0.5, 0.5, "Cone", 25))
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module, shape="Box"
    )
    assert out["status"] == "error"
    assert "Cone" in out["reason"] and "Sphere" in out["reason"]
    assert cli.commands == []


def test_negative_speed_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_readback_result("Api", "#FF4500", 7, 0.5, 0.5, "Cone", 25))
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module, speed=-1
    )
    assert out["status"] == "error"
    assert "speed" in out["reason"]
    assert cli.commands == []


def test_zero_lifetime_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_readback_result("Api", "#FF4500", 7, 0.5, 0.5, "Cone", 25))
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module, lifetime=0
    )
    assert out["status"] == "error"
    assert "lifetime" in out["reason"]
    assert cli.commands == []


def test_missing_target_game_object_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_readback_result("Api", "#FF4500", 7, 0.5, 0.5, "Cone", 25))
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        target="TidakAda",
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "NOT_FOUND"
    assert cli.commands == []


def test_blank_target_raises_validation_error(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_readback_result("Api", "#FF4500", 7, 0.5, 0.5, "Cone", 25))
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            target="   ",
        )
    assert cli.commands == []


def test_missing_default_scene_is_rejected(tool, workspace, tools_module, monkeypatch):
    workspace["scene"].unlink()
    cli = FakeCli(workspace, result=_readback_result("Api", "#FF4500", 7, 0.5, 0.5, "Cone", 25))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "scene default" in out["reason"]
    assert cli.commands == []


# ---------------------------------------------------------------------------
# verification (read-back values + scene_parse component)
# ---------------------------------------------------------------------------
def test_wrong_color_read_back_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_readback_result(
            "Api", "#FF4500", 7, 0.5, 0.5, "Cone", 25, r=0.0, g=0.0, b=1.0
        ),
        scene_after=_scene_text("Api", with_particles=True),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi particle gagal" in out["reason"]
    assert "warna" in out["reason"]


def test_wrong_speed_read_back_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_readback_result("Api", "#FF4500", 3, 0.5, 0.5, "Cone", 25),
        scene_after=_scene_text("Api", with_particles=True),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi particle gagal" in out["reason"]
    assert "speed" in out["reason"]


def test_wrong_shape_read_back_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_readback_result("Api", "#FF4500", 7, 0.5, 0.5, "Sphere", 25),
        scene_after=_scene_text("Api", with_particles=True),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi particle gagal" in out["reason"]
    assert "shape" in out["reason"]


def test_missing_particle_system_in_scene_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_readback_result("Api", "#FF4500", 7, 0.5, 0.5, "Cone", 25),
        scene_after=_scene_text("Api", with_particles=False),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi particle gagal" in out["reason"]
    assert "ParticleSystem" in out["reason"]


# ---------------------------------------------------------------------------
# Unity statuses + CLI failures
# ---------------------------------------------------------------------------
def test_unity_error_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "ERROR", "reason": "boom"})
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "boom" in out["reason"]


def test_unity_component_failed_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result={"status": "COMPONENT_FAILED", "game_object": "Api"})
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "COMPONENT_FAILED" in out["reason"]


def test_timeout_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace, raises=subprocess.TimeoutExpired(cmd=["Unity.exe"], timeout=TIMEOUT)
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "timeout" in out["reason"].lower()
    assert out["command"][7] == METHOD


def test_missing_result_json_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=None, log_text="some unity log\n")
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "tidak menulis file hasil JSON" in out["reason"]
    assert out["log_tail"] == ["some unity log"]


def test_missing_editor_path_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_readback_result("Api", "#FF4500", 7, 0.5, 0.5, "Cone", 25))
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["tmp"] / "NoSuch" / "Unity.exe"),
    )
    assert out["status"] == "error"
    assert "editor_path tidak ditemukan" in out["reason"]
    assert cli.commands == []
