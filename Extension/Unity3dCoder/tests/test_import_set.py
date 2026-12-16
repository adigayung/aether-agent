"""Mocked-CLI tests for the 29th Unity3dCoder tool ``unity3d.coder.import_set``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_ImportSet.cs`` script and writes the Unity
``-logFile`` + the JSON result file (``<logFile>.result.json``) that mirrors the
importer read-back of the C# script (``ModelImporter`` / ``TextureImporter`` /
``AudioImporter``).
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

SCRIPT_NAME = "AetherTools_ImportSet.cs"
METHOD = "AetherTools_ImportSet.SetImport"
TIMEOUT = 180
LOG_NAME = "unity_import_set.log"

FBX_REL = "Assets/Models/Karakter.fbx"
PNG_REL = "Assets/Textures/Baju.png"
WAV_REL = "Assets/Audio/Musik.wav"
SFX_REL = "Assets/Audio/SFX_Tembak.wav"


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
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_import_set_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_import_set_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    _write(root / FBX_REL, "fbx bytes")
    _write(root / PNG_REL, "png bytes")
    _write(root / "Assets" / "Textures" / "Baju_Normal.png", "png bytes")
    _write(root / WAV_REL, "wav bytes")
    _write(root / SFX_REL, "wav bytes")
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.ImportSetTool(service, root=workspace["root"])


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
                "fileFormatVersion: 2\nguid: " + "7" * 32 + "\n",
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


def _model_result(**overrides):
    base = {
        "status": "ok",
        "asset": FBX_REL,
        "kind": "model",
        "profile": "karakter",
        "mesh_size": 1.8,
        "has_bones": True,
        "has_animation": True,
        "scale_factor": 1.0,
        "rig": "Humanoid",
        "animation_type": "Humanoid",
        "import_materials": True,
        "material_location": "InPrefab",
        "mesh_compression": "Off",
        "external_materials": 0,
        "saved": True,
    }
    base.update(overrides)
    return base


def _texture_result(**overrides):
    base = {
        "status": "ok",
        "asset": PNG_REL,
        "kind": "texture",
        "profile": "baju",
        "source_width": 2048,
        "source_height": 2048,
        "texture_type": "Default",
        "max_size": 1024,
        "compression": "Compressed",
        "wrap_mode": "Clamp",
        "filter_mode": "Bilinear",
        "saved": True,
    }
    base.update(overrides)
    return base


def _audio_result(**overrides):
    base = {
        "status": "ok",
        "asset": WAV_REL,
        "kind": "audio",
        "profile": "musik",
        "duration": 30.0,
        "load_type": "Streaming",
        "compression_format": "Vorbis",
        "sample_rate": 44100,
        "force_to_mono": False,
        "saved": True,
    }
    base.update(overrides)
    return base


def _run(tool, cli, *, monkeypatch, tools_module, asset_path=FBX_REL, profile="auto", **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "asset_path": asset_path,
        "profile": profile,
        "editor_path": overrides.pop("editor_path", None),
    }
    arguments.update(overrides)
    if arguments.get("editor_path") is None:
        arguments.pop("editor_path")
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.import_set"
    assert tool.requires_approval is True
    schema = tool.input_schema
    assert "asset_path" in schema["properties"]
    assert "profile" in schema["properties"]
    assert set(schema["required"]) == {"asset_path", "profile"}


def test_generated_script_uses_asset_importer(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_model_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_ImportSet" in script
    assert "public static void SetImport()" in script
    assert "AssetImporter.GetAtPath(AssetPath)" in script
    assert "AssetDatabase.ImportAsset(AssetPath, ImportAssetOptions.ForceUpdate)" in script
    assert "mi.SaveAndReimport();" in script
    assert "ti.SaveAndReimport();" in script
    assert "ai.SaveAndReimport();" in script
    assert 'private const string AssetPath = @"' + FBX_REL + '";' in script
    assert 'private const string KindValue = @"model";' in script
    assert 'private const string ProfileValue = @"karakter";' in script
    assert out["status"] == "ok", out


def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_model_result(), log_text="Unity batchmode log\n")
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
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
    assert out["tool"] == "unity3d.coder.import_set"
    assert out["asset"] == FBX_REL
    assert out["kind"] == "model"
    assert out["import_settings_verified"] is True
    assert out["copied"] is False
    assert out["unity_status"] == "ok"


# ---------------------------------------------------------------------------
# 29a. FBX (ModelImporter)
# ---------------------------------------------------------------------------
def test_karakter_fbx_example(tool, workspace, tools_module, monkeypatch):
    """Karakter.fbx (tulang + animasi Jalan) -> Humanoid, Materials true, Compression Off."""
    cli = FakeCli(workspace, result=_model_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert "mi.importMaterials = true;" in script
    assert "mi.meshCompression = ModelImporterMeshCompression.Off;" in script
    assert "ModelImporterAnimationType.Humanoid" in script
    assert out["status"] == "ok", out
    assert out["profile"] == "karakter"
    assert out["settings"]["scale_factor"] == 1.0
    assert out["settings"]["rig"] == "Humanoid"
    assert out["settings"]["animation_type"] == "Humanoid"
    assert out["settings"]["import_materials"] is True
    assert out["settings"]["mesh_compression"] == "Off"


def test_fbx_large_mesh_scales_down_to_001(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_model_result(mesh_size=950.0, scale_factor=0.01),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["settings"]["scale_factor"] == 0.01


def test_fbx_tiny_mesh_scales_up_to_100(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_model_result(mesh_size=0.05, scale_factor=100.0))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["settings"]["scale_factor"] == 100.0


def test_fbx_animation_without_bones_is_generic(tool, workspace, tools_module, monkeypatch):
    """Mobil / pintu: ada animasi tapi tanpa tulang humanoid -> Generic."""
    _write(workspace["root"] / "Assets" / "Models" / "Pintu.fbx", "fbx bytes")
    cli = FakeCli(
        workspace,
        result=_model_result(
            asset="Assets/Models/Pintu.fbx",
            profile="karakter",
            has_bones=False,
            has_animation=True,
            rig="Generic",
            animation_type="Generic",
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path="Assets/Models/Pintu.fbx",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["settings"]["rig"] == "Generic"
    assert out["settings"]["animation_type"] == "Generic"


def test_fbx_without_bones_and_animation_is_none(tool, workspace, tools_module, monkeypatch):
    _write(workspace["root"] / "Assets" / "Models" / "Batu.fbx", "fbx bytes")
    cli = FakeCli(
        workspace,
        result=_model_result(
            asset="Assets/Models/Batu.fbx",
            has_bones=False,
            has_animation=False,
            rig="None",
            animation_type="None",
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path="Assets/Models/Batu.fbx",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["settings"]["rig"] == "None"
    assert out["settings"]["animation_type"] == "None"


def test_gedung_profile_uses_external_materials(tool, workspace, tools_module, monkeypatch):
    _write(workspace["root"] / "Assets" / "Models" / "Gedung.fbx", "fbx bytes")
    _write(workspace["root"] / "Assets" / "Models" / "Gedung.mat", "mat")
    cli = FakeCli(
        workspace,
        result=_model_result(
            asset="Assets/Models/Gedung.fbx",
            profile="gedung",
            external_materials=1,
            material_location="External",
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path="Assets/Models/Gedung.fbx",
        profile="gedung",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["settings"]["use_external_materials"] is True
    assert out["settings"]["material_location"] == "External"


def test_gedung_without_mat_files_keeps_embedded_materials(
    tool, workspace, tools_module, monkeypatch
):
    _write(workspace["root"] / "Assets" / "Models" / "Gedung2.fbx", "fbx bytes")
    cli = FakeCli(
        workspace,
        result=_model_result(
            asset="Assets/Models/Gedung2.fbx",
            profile="gedung",
            external_materials=0,
            material_location="InPrefab",
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path="Assets/Models/Gedung2.fbx",
        profile="gedung",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["settings"]["use_external_materials"] is False


def test_wrong_scale_read_back_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_model_result(mesh_size=950.0, scale_factor=1.0))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Verifikasi import_set gagal" in out["reason"]
    assert "globalScale" in out["reason"]


def test_import_materials_false_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_model_result(import_materials=False))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "importMaterials" in out["reason"]


# ---------------------------------------------------------------------------
# 29b. Texture (TextureImporter)
# ---------------------------------------------------------------------------
def test_baju_png_example(tool, workspace, tools_module, monkeypatch):
    """Baju.png (buat baju) -> Default, Max Size 1024, Normal, Clamp, Bilinear."""
    cli = FakeCli(workspace, result=_texture_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path=PNG_REL,
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert 'private const string KindValue = @"texture";' in script
    assert "ti.maxTextureSize = maxSize;" in script
    assert "TextureImporterCompression.Compressed;" in script
    assert "TextureWrapMode.Clamp;" in script
    assert "FilterMode.Bilinear;" in script
    assert out["status"] == "ok", out
    assert out["profile"] == "baju"
    assert out["settings"]["texture_type"] == "Default"
    assert out["settings"]["max_size"] == 1024
    assert out["settings"]["compression"] == "Compressed"
    assert out["settings"]["wrap_mode"] == "Clamp"
    assert out["settings"]["filter_mode"] == "Bilinear"


def test_gedung_png_example(tool, workspace, tools_module, monkeypatch):
    """Gedung: Repeat + Trilinear + Compression High, Max Size dari ukuran sumber."""
    _write(workspace["root"] / "Assets" / "Textures" / "Gedung.png", "png bytes")
    cli = FakeCli(
        workspace,
        result=_texture_result(
            asset="Assets/Textures/Gedung.png",
            profile="gedung",
            source_width=800,
            source_height=800,
            max_size=512,
            compression="CompressedHQ",
            wrap_mode="Repeat",
            filter_mode="Trilinear",
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path="Assets/Textures/Gedung.png",
        profile="gedung",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["settings"]["max_size"] == 512
    assert out["settings"]["compression"] == "CompressedHQ"
    assert out["settings"]["wrap_mode"] == "Repeat"
    assert out["settings"]["filter_mode"] == "Trilinear"


def test_sprite_png_uses_sprite_type(tool, workspace, tools_module, monkeypatch):
    _write(workspace["root"] / "Assets" / "Textures" / "Koin.png", "png bytes")
    cli = FakeCli(
        workspace,
        result=_texture_result(
            asset="Assets/Textures/Koin.png",
            profile="sprite",
            source_width=256,
            source_height=256,
            texture_type="Sprite",
            max_size=256,
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path="Assets/Textures/Koin.png",
        profile="sprite",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["settings"]["texture_type"] == "Sprite"
    assert out["settings"]["max_size"] == 256


def test_normal_map_detected_from_file_name(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_texture_result(
            asset="Assets/Textures/Baju_Normal.png",
            profile="baju",
            texture_type="NormalMap",
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path="Assets/Textures/Baju_Normal.png",
        profile="baju",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["settings"]["texture_type"] == "NormalMap"


def test_ui_profile_uses_uncompressed(tool, workspace, tools_module, monkeypatch):
    _write(workspace["root"] / "Assets" / "Textures" / "TombolUI.png", "png bytes")
    cli = FakeCli(
        workspace,
        result=_texture_result(
            asset="Assets/Textures/TombolUI.png",
            profile="ui",
            texture_type="Sprite",
            compression="Uncompressed",
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path="Assets/Textures/TombolUI.png",
        profile="ui",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["settings"]["compression"] == "Uncompressed"
    assert out["settings"]["texture_type"] == "Sprite"


def test_pixel_art_profile_uses_point_filter(tool, workspace, tools_module, monkeypatch):
    _write(workspace["root"] / "Assets" / "Textures" / "PixelArt.png", "png bytes")
    cli = FakeCli(
        workspace,
        result=_texture_result(
            asset="Assets/Textures/PixelArt.png",
            profile="pixel_art",
            filter_mode="Point",
            source_width=64,
            source_height=64,
            max_size=256,
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path="Assets/Textures/PixelArt.png",
        profile="pixel_art",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["settings"]["filter_mode"] == "Point"


def test_wrong_wrap_mode_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_texture_result(wrap_mode="Repeat"))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path=PNG_REL,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Wrap Mode" in out["reason"]


# ---------------------------------------------------------------------------
# 29c. Audio (AudioImporter)
# ---------------------------------------------------------------------------
def test_musik_wav_example(tool, workspace, tools_module, monkeypatch):
    """Musik.wav (30 detik) -> Streaming, Vorbis, 44100, Force Mono false."""
    cli = FakeCli(workspace, result=_audio_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path=WAV_REL,
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert 'private const string KindValue = @"audio";' in script
    assert "AudioClipLoadType.Streaming;" in script
    assert "AudioCompressionFormat.Vorbis;" in script
    assert "ai.forceToMono = forceMono;" in script
    assert out["status"] == "ok", out
    assert out["profile"] == "musik"
    assert out["settings"]["load_type"] == "Streaming"
    assert out["settings"]["compression_format"] == "Vorbis"
    assert out["settings"]["sample_rate"] == 44100
    assert out["settings"]["force_to_mono"] is False


def test_sfx_tembak_wav_example(tool, workspace, tools_module, monkeypatch):
    """SFX_Tembak.wav (0.5 detik) -> DecompressOnLoad, PCM, 44100, Force Mono true."""
    cli = FakeCli(
        workspace,
        result=_audio_result(
            asset=SFX_REL,
            profile="sfx",
            duration=0.5,
            load_type="DecompressOnLoad",
            compression_format="PCM",
            force_to_mono=True,
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path=SFX_REL,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["profile"] == "sfx"
    assert out["settings"]["load_type"] == "DecompressOnLoad"
    assert out["settings"]["compression_format"] == "PCM"
    assert out["settings"]["sample_rate"] == 44100
    assert out["settings"]["force_to_mono"] is True


def test_long_sfx_uses_adpcm_and_22050(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_audio_result(
            asset=SFX_REL,
            profile="sfx",
            duration=5.0,
            load_type="CompressedInMemory",
            compression_format="ADPCM",
            sample_rate=22050,
            force_to_mono=True,
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path=SFX_REL,
        profile="sfx",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["settings"]["load_type"] == "CompressedInMemory"
    assert out["settings"]["compression_format"] == "ADPCM"
    assert out["settings"]["sample_rate"] == 22050


def test_sample_rate_override_is_embedded(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_audio_result(sample_rate=48000))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path=WAV_REL,
        sample_rate=48000,
        editor_path=str(workspace["editor"]),
    )
    assert "private const int SampleRateValue = 48000;" in cli.script_texts[0]
    assert out["status"] == "ok", out
    assert out["settings"]["sample_rate"] == 48000


def test_wrong_force_to_mono_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_audio_result(force_to_mono=True))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path=WAV_REL,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Force To Mono" in out["reason"]


# ---------------------------------------------------------------------------
# argument / path guards
# ---------------------------------------------------------------------------
def test_missing_asset_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_model_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path="Assets/Models/TidakAda.fbx",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "tidak ditemukan" in out["reason"]
    assert cli.commands == []


def test_unsupported_suffix_is_rejected(tool, workspace, tools_module, monkeypatch):
    _write(workspace["root"] / "Assets" / "Data" / "Catatan.txt", "text")
    cli = FakeCli(workspace, result=_model_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path="Assets/Data/Catatan.txt",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "bukan aset yang didukung" in out["reason"]
    assert cli.commands == []


def test_asset_outside_assets_is_rejected(tool, workspace, tools_module, monkeypatch):
    _write(workspace["root"] / "docs" / "Karakter.fbx", "fbx bytes")
    cli = FakeCli(workspace, result=_model_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path="docs/Karakter.fbx",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Assets/" in out["reason"]
    assert cli.commands == []


def test_unknown_profile_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_model_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        profile="kuda_terbang",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "tidak dikenal" in out["reason"]
    assert cli.commands == []


def test_blank_asset_path_raises_validation_error(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_model_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            asset_path="   ",
            editor_path=str(workspace["editor"]),
        )
    assert cli.commands == []


def test_missing_editor_path_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_model_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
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
    cli = FakeCli(workspace, result=_model_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "masih terbuka" in out["reason"]
    assert cli.commands == []


# ---------------------------------------------------------------------------
# Unity statuses / CLI failures
# ---------------------------------------------------------------------------
def test_unity_asset_not_found_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result={"status": "ASSET_NOT_FOUND", "asset": FBX_REL})
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "ASSET_NOT_FOUND"
    assert "ASSET_NOT_FOUND" in out["reason"]


def test_unity_importer_mismatch_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result={
            "status": "IMPORTER_MISMATCH",
            "expected": "TextureImporter",
            "importer": "ModelImporter",
        },
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        asset_path=PNG_REL,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "IMPORTER_MISMATCH"
    assert "TextureImporter" in out["reason"]


def test_unity_error_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "ERROR", "reason": "boom"})
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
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
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "gagal dijalankan" in out["reason"]
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()
