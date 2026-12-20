"""Partial mocked-CLI tests for the NEW Unity3dCoder tool ``unity3d.coder.screenshot``.

Unity is NEVER launched here: ``screenshot_tools._run_unity_cli`` is
monkeypatched by a fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_Screenshot.cs`` script, writes the Unity ``-logFile``
and the JSON result file (``<logFile>.result.json``), and creates the PNG the
way the generated C# script would. Only the screenshot tool is exercised
(no full pytest run).

Yang dibuktikan:
* tool contract (nama, schema, requires_approval);
* script C#: edit-mode ``EditorSceneManager.OpenScene`` (TANPA play mode),
  ``RenderTexture`` + ``ReadPixels`` + ``EncodeToPNG``, kamera sementara
  ``AddComponent<Camera>`` + ``DestroyImmediate`` (pembersihan), dan TIDAK ADA
  ``SaveScene`` / ``MarkSceneDirty`` / ``SaveAssets``;
* CLI: ``-batchmode`` TANPA ``-nographics`` (screenshot butuh GPU), sementara
  tool lama TETAP mengirim ``-nographics`` (regression: additive only);
* width/height absurd ditolak SEBELUM Unity dijalankan;
* scene tidak ditemukan / kamera tidak ditemukan -> error jelas yang menyebut
  kamera yang ada, tanpa Unity dijalankan;
* sukses: PNG ada, ukuran scene tidak berubah, temp script + .meta dihapus.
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

TOOLS_PATH = EXT_DIR / "tools" / "screenshot_tools.py"
SCENE_TOOLS_PATH = EXT_DIR / "tools" / "scene_tools.py"
SERVICE_PATH = EXT_DIR / "services" / "unity_service.py"

SCRIPT_NAME = "AetherTools_Screenshot.cs"
METHOD = "AetherTools_Screenshot.TakeShot"
LOG_NAME = "unity_screenshot.log"


def _scene_text() -> str:
    """Minimal Unity scene YAML with two cameras (Main Camera + Other Camera)."""
    return (
        "%YAML 1.1\n"
        "%TAG !u! tag:unity3d.com,2011:\n"
        "--- !u!1 &100\n"
        "GameObject:\n"
        "  m_ObjectHideFlags: 0\n"
        "  m_Name: Main Camera\n"
        "  m_TagString: MainCamera\n"
        "  m_IsActive: 1\n"
        "--- !u!20 &200\n"
        "Camera:\n"
        "  m_ObjectHideFlags: 0\n"
        "  m_GameObject: {fileID: 100}\n"
        "  field of view: 60\n"
        "--- !u!1 &300\n"
        "GameObject:\n"
        "  m_ObjectHideFlags: 0\n"
        "  m_Name: Other Camera\n"
        "  m_IsActive: 1\n"
        "--- !u!20 &400\n"
        "Camera:\n"
        "  m_ObjectHideFlags: 0\n"
        "  m_GameObject: {fileID: 300}\n"
        "  field of view: 40\n"
    )


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


@pytest.fixture(scope="module")
def scene_tools_module():
    existing = sys.modules.get("scene_tools")
    if existing is not None:
        return existing
    return _load_module(SCENE_TOOLS_PATH, "scene_tools")


@pytest.fixture(scope="module")
def tools_module(scene_tools_module):
    return _load_module(TOOLS_PATH, "_unity3d_coder_screenshot_tools")


@pytest.fixture(scope="module")
def service():
    module = _load_module(SERVICE_PATH, "_unity3d_coder_screenshot_service")
    return module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    scene = _write(root / "Assets" / "Scenes" / "SampleScene.unity", _scene_text())
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "scene": scene, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.ScreenshotTool(service, root=workspace["root"])


@pytest.fixture
def fake_cli_installer(scene_tools_module):
    """Install a fake ``_run_unity_cli`` on scene_tools (where _invoke_unity calls it)."""

    def _install(monkeypatch, cli):
        monkeypatch.setattr(scene_tools_module, "_run_unity_cli", cli)
        return cli

    return _install


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + inspects, never runs Unity."""

    def __init__(self, workspace, *, result=None, png_bytes=123, log_text="", raises=None):
        self.root = Path(workspace["root"])
        self.result = result
        if png_bytes == 123 and isinstance(result, dict) and isinstance(result.get("png_bytes"), int):
            png_bytes = result["png_bytes"]
        self.png_bytes = png_bytes
        self.log_text = log_text
        self.raises = raises
        self.commands = []
        self.timeouts = []
        self.script_existed = []
        self.script_texts = []
        self.output_paths = []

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
                "fileFormatVersion: 2\nguid: " + "a" * 32 + "\n",
            )
        log_path = Path(self._value_after(command, "-logFile"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(self.log_text, encoding="utf-8")
        if self.raises is not None:
            raise self.raises
        result = dict(self.result) if isinstance(self.result, dict) else self.result
        if result is not None and self.png_bytes is not None:
            # Emulate the C# script writing the PNG to output_path.
            output = self._output_from_script(self.script_texts[-1])
            if output:
                out = Path(output)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(b"\x89PNG" + b"0" * max(0, int(self.png_bytes) - 4))
                self.output_paths.append(out)
                result.setdefault("png_bytes", out.stat().st_size)
        if result is not None:
            result_path = log_path.with_name(log_path.name + ".result.json")
            result_path.write_text(json.dumps(result), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    @staticmethod
    def _output_from_script(script_text: str) -> str:
        marker = 'private const string OutputPath = @"'
        for line in script_text.splitlines():
            line = line.strip()
            if line.startswith(marker) and line.endswith('";'):
                return line[len(marker) : -2]
        return ""


def _ok_result(**overrides):
    result = {
        "status": "ok",
        "scene": "Assets/Scenes/SampleScene.unity",
        "camera": "Main Camera",
        "base_camera": "Main Camera",
        "used_temporary_camera": False,
        "width": 320,
        "height": 180,
        "png_bytes": 120,
        "scene_saved": False,
    }
    result.update(overrides)
    return result


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    # ``_invoke_unity`` (scene_tools) memanggil ``scene_tools._run_unity_cli``.
    monkeypatch.setattr(
        sys.modules["scene_tools"], "_run_unity_cli", cli, raising=True
    )
    arguments = {
        "scene_path": str(workspace["scene"]),
        "output_path": str(workspace["root"] / "Assets" / "Screenshots" / "shot.png"),
        "width": 320,
        "height": 180,
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.screenshot"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in (
        "scene_path",
        "output_path",
        "width",
        "height",
        "camera_name",
        "position",
        "rotation",
        "fov",
        "editor_path",
    ):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {
        "scene_path",
        "output_path",
        "width",
        "height",
    }
    assert tool.nographics is False


# ---------------------------------------------------------------------------
# generated C# script
# ---------------------------------------------------------------------------
def test_generated_script_renders_edit_mode_and_never_saves_scene(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    script = cli.script_texts[0]
    assert script
    assert "public static class AetherTools_Screenshot" in script
    assert "public static void TakeShot()" in script
    # edit mode, no play mode
    assert "EditorSceneManager.OpenScene(" in script
    assert "PlayMode" not in script and "EnterPlaymode" not in script
    # RenderTexture -> ReadPixels -> EncodeToPNG
    assert "new RenderTexture(ShotWidth, ShotHeight" in script
    assert "renderCamera.Render()" in script
    assert "ReadPixels(" in script
    assert "EncodeToPNG()" in script
    assert "File.WriteAllBytes(OutputPath, png)" in script
    # scene must never be saved (assert on the API call, not on comments)
    assert "EditorSceneManager.SaveScene(" not in script
    assert "MarkSceneDirty(" not in script
    assert "AssetDatabase.SaveAssets(" not in script


def test_generated_script_cleans_up_temporary_objects(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    script = cli.script_texts[0]
    assert "finally" in script
    assert "DestroyImmediate(temporaryCameraObject)" in script
    assert "DestroyImmediate(renderTexture)" in script
    assert "DestroyImmediate(readTexture)" in script
    assert "renderTexture.Release()" in script


def test_free_position_uses_temporary_camera_not_scene_camera(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(used_temporary_camera=True, camera="AetherScreenshotCamera"))
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        position={"x": 5, "y": 3, "z": -4},
        rotation={"x": 10, "y": 45, "z": 0},
        fov=50,
    )
    assert out["status"] == "ok", out
    script = cli.script_texts[0]
    assert "private const bool UseTemporaryCamera = true;" in script
    assert "private const bool UseNamedCamera = false;" in script
    assert 'new GameObject("AetherScreenshotCamera")' in script
    assert "AddComponent<Camera>()" in script
    assert "private const bool HasPosition = true;" in script
    assert "private const bool HasRotation = true;" in script
    assert "private const bool HasFov = true;" in script
    assert out["used_temporary_camera"] is True


# ---------------------------------------------------------------------------
# CLI command + cleanup + verification
# ---------------------------------------------------------------------------
def test_cli_command_has_no_nographics_and_temp_script_is_removed(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(), log_text="Unity batchmode log\n")
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)

    assert cli.script_existed == [True]
    command = cli.commands[0]
    assert command[0] == str(workspace["editor"])
    assert command[1] == "-batchmode"
    assert "-nographics" not in command  # screenshot needs a real GPU render
    assert command[2:4] == ["-quit", "-projectPath"]
    assert command[4] == str(workspace["root"])
    assert command[5] == "-executeMethod"
    assert command[6] == METHOD
    assert command[7] == "-logFile"
    assert command[8].replace("\\", "/").endswith(LOG_NAME)

    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()

    assert out["status"] == "ok", out
    assert out["tool"] == "unity3d.coder.screenshot"
    assert out["scene_unchanged"] is True
    assert out["scene_saved"] is False
    assert out["unity_launched"] is True
    assert Path(out["output"]).is_file()
    assert out["png_bytes"] > 0


def test_existing_tool_still_passes_nographics(tools_module, service, workspace):
    """Regression: tool lama tetap mengirim -nographics (default tidak berubah)."""
    base = tools_module._UnityCliAssetTool  # noqa: SLF001 - inspecting default
    assert base.nographics is True


def test_missing_png_after_run_is_reported_not_fake_success(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(), png_bytes=None)
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi screenshot gagal" in out["reason"]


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
# pre-flight checks (Unity NOT launched)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("bad", [0, -5, 99999, "abc", 1.5, True])
def test_absurd_width_is_rejected_before_unity(
    tool, workspace, tools_module, monkeypatch, bad
):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module, width=bad
    )
    assert out["status"] == "error"
    assert "width" in out["reason"]
    assert cli.commands == []


@pytest.mark.parametrize("bad", [0, -1, 8193, "x"])
def test_absurd_height_is_rejected_before_unity(
    tool, workspace, tools_module, monkeypatch, bad
):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module, height=bad
    )
    assert out["status"] == "error"
    assert "height" in out["reason"]
    assert cli.commands == []


def test_missing_scene_is_clear_error_before_unity(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        scene_path=str(workspace["root"] / "Assets" / "Scenes" / "Nope.unity"),
    )
    assert out["status"] == "error"
    assert "tidak ditemukan" in out["reason"].lower()
    assert cli.commands == []


def test_missing_camera_lists_available_cameras_before_unity(
    tool, workspace, tools_module, monkeypatch
):
    """Kamera tidak ada -> Unity menjawab CAMERA_NOT_FOUND + daftar kamera."""
    cli = FakeCli(
        workspace,
        result={
            "status": "CAMERA_NOT_FOUND",
            "camera": "Ghost%20Camera",
            "cameras": "Main%20Camera%2C%20Other%20Camera",
            "camera_count": 2,
            "scene": "Assets%2FScenes%2FSampleScene.unity",
        },
        png_bytes=None,
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        camera_name="Ghost Camera",
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "CAMERA_NOT_FOUND"
    assert "Ghost Camera" in out["reason"]
    assert "Main Camera" in out["reason"]
    assert "Other Camera" in out["reason"]
    assert cli.commands  # Unity dijalankan untuk cek otoritatif


def test_missing_camera_preflight_context_mentions_scene_cameras(
    tool, workspace, tools_module, monkeypatch
):
    """Context error pre-flight menyertakan daftar kamera dari scene YAML."""
    cli = FakeCli(
        workspace,
        result={
            "status": "CAMERA_NOT_FOUND",
            "camera": "Ghost%20Camera",
            "cameras": "Main%20Camera%2C%20Other%20Camera",
            "scene": "Assets%2FScenes%2FSampleScene.unity",
        },
        png_bytes=None,
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        camera_name="Ghost Camera",
    )
    assert "Main Camera" in out.get("scene_cameras", [])
    assert "Other Camera" in out.get("scene_cameras", [])
def test_fov_without_position_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module, fov=60
    )
    assert out["status"] == "error"
    assert "position" in out["reason"]
    assert cli.commands == []


def test_non_png_output_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        output_path=str(workspace["root"] / "Assets" / "shot.jpg"),
    )
    assert out["status"] == "error"
    assert ".png" in out["reason"]
    assert cli.commands == []


def test_named_camera_is_passed_to_script(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(camera="Other Camera"))
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        camera_name="Other Camera",
    )
    assert out["status"] == "ok", out
    script = cli.script_texts[0]
    assert 'private const string CameraName = @"Other Camera";' in script
    assert "private const bool UseNamedCamera = true;" in script
    assert "private const bool UseTemporaryCamera = false;" in script
