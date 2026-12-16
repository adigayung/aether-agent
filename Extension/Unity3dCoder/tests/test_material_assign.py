"""Mocked-CLI tests for the 20th Unity3dCoder tool ``unity3d.coder.material_assign``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_MaterialAssign.cs`` script, writes the Unity
``-logFile`` plus the JSON result file (``<logFile>.result.json``) and rewrites
the ``.unity`` scene the way ``renderer.sharedMaterial = material`` +
``EditorSceneManager.SaveScene`` would (the material GUID ends up in the
MeshRenderer document). Verification is read-only: ``scene_parse`` component
list + material GUID in the scene YAML + the material name Unity read back.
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

SCRIPT_NAME = "AetherTools_MaterialAssign.cs"
METHOD = "AetherTools_MaterialAssign.Assign"
TIMEOUT = 120
LOG_NAME = "unity_material_assign.log"

SCENE_REL = "Assets/Scenes/SampleScene.unity"
MATERIAL_REL = "Assets/Materials/Kayu.mat"
MATERIAL_GUID = "a" * 32
EMPTY_GUID = "0" * 32

GO_ID, GO_TRANSFORM, RENDERER_ID = 100, 400, 2300


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _renderer_block(go_id, renderer_id, guid) -> str:
    return (
        f"--- !u!23 &{renderer_id}\n"
        "MeshRenderer:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {go_id}}}\n"
        "  m_Enabled: 1\n"
        "  m_Materials:\n"
        f"  - {{fileID: 2100000, guid: {guid}, type: 2}}\n"
    )


def _go_block(name, file_id=GO_ID, transform_id=GO_TRANSFORM) -> str:
    return (
        f"--- !u!1 &{file_id}\n"
        "GameObject:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_Name: {name}\n"
        "  m_TagString: Untagged\n"
        "  m_IsActive: 1\n"
        f"--- !u!4 &{transform_id}\n"
        "Transform:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {file_id}}}\n"
        "  m_LocalPosition: {x: 0, y: 0, z: 0}\n"
        "  m_Father: {fileID: 0}\n"
    )


def _scene_text(name="Meja", *, guid=EMPTY_GUID, with_renderer=True) -> str:
    header = "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n"
    body = _go_block(name)
    if with_renderer:
        body += _renderer_block(GO_ID, RENDERER_ID, guid)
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
    return _load_module(TOOLS_PATH, "_unity3d_coder_material_assign_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_material_assign_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    scene = _write(root / SCENE_REL, _scene_text())
    material = _write(root / MATERIAL_REL, "%YAML 1.1\n--- !u!21 &2100000\nMaterial:\n  m_Name: Kayu\n")
    _write(
        root / (MATERIAL_REL + ".meta"),
        "fileFormatVersion: 2\nguid: " + MATERIAL_GUID + "\n",
    )
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {
        "root": root,
        "scene": scene,
        "material": material,
        "editor": editor,
        "tmp": tmp_path,
    }


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.MaterialAssignTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + simulates sharedMaterial."""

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
                "fileFormatVersion: 2\nguid: " + "2" * 32 + "\n",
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


def _ok_result(material_name="Kayu", go_name="Meja"):
    return {
        "status": "ok",
        "game_object": go_name,
        "material": MATERIAL_REL,
        "material_name": material_name,
        "renderer": "MeshRenderer",
        "file_id": str(GO_ID),
        "saved": True,
    }


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "target": "Meja",
        "material_path": str(workspace["material"]),
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.material_assign"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in ("target", "material_path", "scene_path", "editor_path"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"target", "material_path"}


# ---------------------------------------------------------------------------
# generated C# script (Renderer.sharedMaterial, NOT manual YAML editing)
# ---------------------------------------------------------------------------
def test_generated_script_uses_renderer_shared_material(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(guid=MATERIAL_GUID),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_MaterialAssign" in script
    assert "public static void Assign()" in script
    assert 'private const string ScenePath = @"' + SCENE_REL + '";' in script
    assert 'private const string ObjectName = @"Meja";' in script
    assert 'private const string MaterialPath = @"' + MATERIAL_REL + '";' in script
    assert "AssetDatabase.LoadAssetAtPath<Material>(MaterialPath)" in script
    assert "go.GetComponent<Renderer>()" in script
    assert "renderer.sharedMaterial = material;" in script
    assert "renderer.sharedMaterial;" in script  # read-back
    assert 'Field("status", "RENDERER_NOT_FOUND")' in script
    assert "EditorSceneManager.SaveScene(scene)" in script
    assert out["status"] == "ok", out


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(),
        scene_after=_scene_text(guid=MATERIAL_GUID),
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
    assert out["tool"] == "unity3d.coder.material_assign"
    assert out["game_object"] == "Meja"
    assert out["material_name"] == "Kayu"
    assert out["material_guid"] == MATERIAL_GUID
    assert out["renderer"] == "MeshRenderer"
    assert out["assigned"] is True
    assert out["scene_verified"] is True
    assert out["unity_status"] == "ok"
    assert out["unity_launched"] is True


def test_default_scene_is_used_when_scene_path_is_omitted(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(), scene_after=_scene_text(guid=MATERIAL_GUID))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "ok", out
    assert out["scene"].replace("\\", "/").endswith(SCENE_REL)


@pytest.mark.parametrize(
    ("material_name", "target"),
    [("Kayu", "Meja"), ("Tanah", "Ground"), ("Besi", "Pedang"), ("Kulit", "Karakter")],
)
def test_documented_examples_work(
    tool, workspace, tools_module, monkeypatch, material_name, target
):
    """Kayu->Meja, Tanah->Ground, Besi->Pedang, Kulit->Karakter must all work."""
    mat_rel = f"Assets/Materials/{material_name}.mat"
    material = _write(
        workspace["root"] / mat_rel,
        f"%YAML 1.1\n--- !u!21 &2100000\nMaterial:\n  m_Name: {material_name}\n",
    )
    _write(
        workspace["root"] / (mat_rel + ".meta"),
        "fileFormatVersion: 2\nguid: " + MATERIAL_GUID + "\n",
    )
    _write(workspace["scene"], _scene_text(name=target))
    cli = FakeCli(
        workspace,
        result=_ok_result(material_name=material_name, go_name=target),
        scene_after=_scene_text(name=target, guid=MATERIAL_GUID),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        target=target,
        material_path=str(material),
    )
    assert out["status"] == "ok", out
    assert out["material_name"] == material_name
    assert out["game_object"] == target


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
def test_missing_material_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        material_path=str(workspace["root"] / "Assets" / "Materials" / "Hilang.mat"),
    )
    assert out["status"] == "error"
    assert "tidak ditemukan" in out["reason"]
    assert cli.commands == []


def test_non_material_suffix_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        material_path=str(workspace["scene"]),
    )
    assert out["status"] == "error"
    assert "bukan file .mat" in out["reason"]
    assert cli.commands == []


def test_material_in_library_is_rejected(tool, workspace, tools_module, monkeypatch):
    cached = _write(workspace["root"] / "Library" / "Kayu.mat", "%YAML 1.1\n")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        material_path=str(cached),
    )
    assert out["status"] == "error"
    assert "library/" in out["reason"].lower()
    assert cli.commands == []


def test_missing_default_scene_is_rejected(tool, workspace, tools_module, monkeypatch):
    workspace["scene"].unlink()
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "scene default" in out["reason"]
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
    assert "tidak ditemukan di scene" in out["reason"]
    assert cli.commands == []


def test_target_without_renderer_is_rejected(tool, workspace, tools_module, monkeypatch):
    _write(workspace["scene"], _scene_text(with_renderer=False))
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert out["unity_status"] == "RENDERER_NOT_FOUND"
    assert "Renderer" in out["reason"]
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
            target="   ",
        )
    assert cli.commands == []


# ---------------------------------------------------------------------------
# verification + Unity statuses + CLI failures
# ---------------------------------------------------------------------------
def test_missing_material_guid_in_scene_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(), scene_after=_scene_text(guid=EMPTY_GUID))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi material gagal" in out["reason"]
    assert "GUID" in out["reason"]


def test_wrong_material_name_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(material_name="Tanah"),
        scene_after=_scene_text(guid=MATERIAL_GUID),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi material gagal" in out["reason"]
    assert "Tanah" in out["reason"]


def test_unity_material_not_found_status_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace, result={"status": "MATERIAL_NOT_FOUND", "material": MATERIAL_REL}
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "MATERIAL_NOT_FOUND" in out["reason"]
    assert out["unity_status"] == "MATERIAL_NOT_FOUND"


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
