"""Mocked-CLI tests for the 21st Unity3dCoder tool ``unity3d.coder.audio_set_clip``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_AudioSetClip.cs`` script, writes the Unity
``-logFile`` plus the JSON result file (``<logFile>.result.json``) and rewrites
the ``.unity`` scene the way ``GetComponent<AudioSource>() ??
AddComponent<AudioSource>()`` + ``clip`` / ``loop`` / ``volume`` +
``EditorSceneManager.SaveScene`` would. Verification is read-only: the
AudioSource component through ``scene_parse``, the clip GUID inside the scene
YAML and the values Unity read back.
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

SCRIPT_NAME = "AetherTools_AudioSetClip.cs"
METHOD = "AetherTools_AudioSetClip.SetClip"
TIMEOUT = 120
LOG_NAME = "unity_audio_set_clip.log"

SCENE_REL = "Assets/Scenes/SampleScene.unity"
CLIP_REL = "Assets/Audio/Musik.wav"
CLIP_GUID = "b" * 32
EMPTY_GUID = "0" * 32

GO_ID, GO_TRANSFORM, AUDIO_ID = 100, 400, 8200


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _go_block(name="Speaker") -> str:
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


def _audio_block(guid, *, loop=1, volume="0.8", audio_id=AUDIO_ID) -> str:
    return (
        f"--- !u!82 &{audio_id}\n"
        "AudioSource:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {GO_ID}}}\n"
        "  m_Enabled: 1\n"
        f"  m_audioClip: {{fileID: 8300000, guid: {guid}, type: 3}}\n"
        f"  Loop: {loop}\n"
        f"  m_Volume: {volume}\n"
    )


def _scene_text(name="Speaker", *, guid=None, loop=1, volume="0.8") -> str:
    header = "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n"
    body = _go_block(name)
    if guid is not None:
        body += _audio_block(guid, loop=loop, volume=volume)
    return header + body


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


@pytest.fixture(scope="module")
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_audio_set_clip_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_audio_set_clip_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    scene = _write(root / SCENE_REL, _scene_text())
    clip = _write(root / CLIP_REL, "RIFF fake wav payload")
    _write(root / (CLIP_REL + ".meta"), "fileFormatVersion: 2\nguid: " + CLIP_GUID + "\n")
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "scene": scene, "clip": clip, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.AudioSetClipTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + simulates the AudioSource."""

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
                "fileFormatVersion: 2\nguid: " + "3" * 32 + "\n",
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


def _ok_result(clip_name="Musik", *, loop=True, volume=0.8, added=True):
    return {
        "status": "ok",
        "game_object": "Speaker",
        "clip": CLIP_REL,
        "clip_name": clip_name,
        "file_id": str(GO_ID),
        "added": added,
        "loop": loop,
        "volume": volume,
        "saved": True,
    }


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "target": "Speaker",
        "clip_path": str(workspace["clip"]),
        "loop": True,
        "volume": 0.8,
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.audio_set_clip"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in ("target", "clip_path", "loop", "volume", "scene_path", "editor_path"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"target", "clip_path", "loop", "volume"}


# ---------------------------------------------------------------------------
# generated C# script (clip + loop + volume + SaveScene)
# ---------------------------------------------------------------------------
def test_generated_script_sets_clip_loop_and_volume(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(guid=CLIP_GUID, loop=1, volume="0.8"),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_AudioSetClip" in script
    assert "public static void SetClip()" in script
    assert 'private const string ScenePath = @"' + SCENE_REL + '";' in script
    assert 'private const string ObjectName = @"Speaker";' in script
    assert 'private const string ClipPath = @"' + CLIP_REL + '";' in script
    assert "private const bool LoopFlag = true;" in script
    assert "private const float VolumeValue = 0.8f;" in script
    assert "AssetDatabase.LoadAssetAtPath<AudioClip>(ClipPath)" in script
    assert "go.GetComponent<AudioSource>()" in script
    assert "go.AddComponent<AudioSource>()" in script
    assert "source.clip = clip;" in script
    assert "source.loop = LoopFlag;" in script
    assert "source.volume = VolumeValue;" in script
    assert "EditorSceneManager.SaveScene(scene)" in script
    assert out["status"] == "ok", out


# ---------------------------------------------------------------------------
# AudioListener guarantee (scene must have a listener, added on Main Camera)
# ---------------------------------------------------------------------------
def test_generated_script_ensures_an_audio_listener(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(guid=CLIP_GUID, loop=1, volume="0.8"),
    )
    _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert "UnityEngine.Object.FindObjectOfType(typeof(AudioListener)) == null" in script
    assert 'GameObject host = GameObject.Find("Main Camera");' in script
    assert "host.AddComponent<AudioListener>();" in script
    assert "bool listenerAdded = false;" in script
    # the listener is ensured BEFORE the scene is saved
    assert script.index("AudioListener") < script.index("EditorSceneManager.SaveScene(scene)")
    # an existing listener anywhere in the scene short-circuits the whole block
    assert script.index("typeof(AudioListener)) == null") < script.index(
        "host.AddComponent<AudioListener>();"
    )


def test_loop_false_is_embedded_in_the_script(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(loop=False, volume=0.35),
        scene_after=_scene_text(guid=CLIP_GUID, loop=0, volume="0.35"),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        loop=False,
        volume=0.35,
    )
    script = cli.script_texts[0]
    assert "private const bool LoopFlag = false;" in script
    assert "private const float VolumeValue = 0.35f;" in script
    assert out["status"] == "ok", out
    assert out["loop"] is False
    assert out["volume"] == 0.35


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(guid=CLIP_GUID),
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
    assert out["tool"] == "unity3d.coder.audio_set_clip"
    assert out["game_object"] == "Speaker"
    assert out["clip_name"] == "Musik"
    assert out["loop"] is True
    assert out["volume"] == 0.8
    assert out["audio_source_added"] is True
    assert out["clip_set"] is True
    assert out["scene_verified"] is True
    assert out["unity_status"] == "ok"
    assert out["unity_launched"] is True


def test_default_scene_is_used_when_scene_path_is_omitted(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(), scene_after=_scene_text(guid=CLIP_GUID))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    assert out["scene"].replace("\\", "/").endswith(SCENE_REL)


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
def test_missing_clip_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        clip_path=str(workspace["root"] / "Assets" / "Audio" / "Hilang.wav"),
    )
    assert out["status"] == "error"
    assert "tidak ditemukan" in out["reason"]
    assert cli.commands == []


def test_non_wav_clip_is_rejected(tool, workspace, tools_module, monkeypatch):
    ogg = _write(workspace["root"] / "Assets" / "Audio" / "Musik.ogg", "ogg")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        clip_path=str(ogg),
    )
    assert out["status"] == "error"
    assert "bukan file .wav" in out["reason"]
    assert cli.commands == []


def test_clip_in_library_is_rejected(tool, workspace, tools_module, monkeypatch):
    cached = _write(workspace["root"] / "Library" / "Musik.wav", "riff")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        clip_path=str(cached),
    )
    assert out["status"] == "error"
    assert "library/" in out["reason"].lower()
    assert cli.commands == []


def test_volume_out_of_range_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        volume=1.5,
    )
    assert out["status"] == "error"
    assert "0..1" in out["reason"]
    assert cli.commands == []


def test_invalid_loop_argument_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        loop="kadang",
    )
    assert out["status"] == "error"
    assert "loop" in out["reason"]
    assert cli.commands == []


def test_missing_target_game_object_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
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
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            target="",
        )
    assert cli.commands == []


# ---------------------------------------------------------------------------
# verification + Unity statuses + CLI failures
# ---------------------------------------------------------------------------
def test_wrong_clip_name_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(clip_name="Angin"),
        scene_after=_scene_text(guid=CLIP_GUID),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi audio gagal" in out["reason"]
    assert "Angin" in out["reason"]


def test_wrong_loop_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(loop=False),
        scene_after=_scene_text(guid=CLIP_GUID),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi audio gagal" in out["reason"]
    assert "loop" in out["reason"]


def test_wrong_volume_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(volume=0.1),
        scene_after=_scene_text(guid=CLIP_GUID),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi audio gagal" in out["reason"]
    assert "volume" in out["reason"]


def test_missing_audio_source_in_scene_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(), scene_after=_scene_text())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi audio gagal" in out["reason"]
    assert "AudioSource" in out["reason"]


def test_missing_clip_guid_in_scene_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(guid=EMPTY_GUID),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi audio gagal" in out["reason"]
    assert "GUID" in out["reason"]


def test_unity_clip_not_found_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "CLIP_NOT_FOUND", "clip": CLIP_REL})
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "CLIP_NOT_FOUND" in out["reason"]
    assert out["unity_status"] == "CLIP_NOT_FOUND"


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
    cli = FakeCli(workspace, result=_ok_result())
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
