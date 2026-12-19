"""Mocked-CLI tests for the 32nd & 33rd Unity3dCoder tools.

* ``unity3d.coder.lod_group_set``  (LODGroup LOD0/LOD1/LOD2 di scene/prefab)
* ``unity3d.coder.animator_create`` (AnimatorController BARU dari clip)

Unity is NEVER launched: the CLI runner is monkeypatched by a fake that records
the command, inspects the temporary ``Assets/Editor/AetherTools_*.cs`` script
and writes the Unity ``-logFile`` plus the JSON result file that mirrors the
read-back of the C# script.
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

if str(EXT_DIR / "tools") not in sys.path:
    sys.path.insert(0, str(EXT_DIR / "tools"))

from agent_ai.tools.base import ToolValidationError  # noqa: E402

TOOLS_PATH = EXT_DIR / "tools" / "lod_animator_tools.py"
SERVICE_PATH = EXT_DIR / "services" / "unity_service.py"

LOD_SCRIPT_NAME = "AetherTools_LodGroupSet.cs"
LOD_METHOD = "AetherTools_LodGroupSet.SetLodGroup"
LOD_TIMEOUT = 180
LOD_LOG_NAME = "unity_lod_group_set.log"

ANIM_SCRIPT_NAME = "AetherTools_AnimatorCreate.cs"
ANIM_METHOD = "AetherTools_AnimatorCreate.CreateController"
ANIM_TIMEOUT = 180
ANIM_LOG_NAME = "unity_animator_create.log"

SCENE_REL = "Assets/Scenes/SampleScene.unity"
PREFAB_REL = "Assets/Prefabs/Pohon.prefab"
CONTROLLER_REL = "Assets/Animators/Musuh.controller"
CLIP_FBX_REL = "Assets/Models/Nathan/rp_nathan_animated_003_walking.fbx"

TARGET = "Pohon"
GO_ID = 100


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _scene_text(*blocks) -> str:
    header = "%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n"
    return header + "".join(blocks)


def _go_block(name: str, file_id: int = GO_ID, transform_id: int = 101) -> str:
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


def _renderer_block(class_id: int, name: str, file_id: int, go_id: int) -> str:
    return (
        f"--- !u!{class_id} &{file_id}\n"
        f"{name}:\n"
        "  m_ObjectHideFlags: 0\n"
        f"  m_GameObject: {{fileID: {go_id}}}\n"
        "  m_Enabled: 1\n"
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
    return _load_module(TOOLS_PATH, "_unity3d_coder_lod_animator_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_lod_animator_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    scene = _write(
        root / SCENE_REL,
        _scene_text(
            _go_block(TARGET),
            _renderer_block(23, "MeshRenderer", 102, GO_ID),
        ),
    )
    prefab = _write(
        root / PREFAB_REL,
        _scene_text(_go_block("Pohon"), _renderer_block(23, "MeshRenderer", 202, GO_ID)),
    )
    _write(root / (PREFAB_REL + ".meta"), "fileFormatVersion: 2\nguid: " + "p" * 32 + "\n")
    _write(root / CLIP_FBX_REL, "stub fbx bytes")
    _write(root / (CLIP_FBX_REL + ".meta"), "fileFormatVersion: 2\nguid: " + "a" * 32 + "\n")
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {
        "root": root,
        "scene": scene,
        "prefab": prefab,
        "editor": editor,
        "tmp": tmp_path,
    }


@pytest.fixture
def lod_tool(tools_module, service, workspace):
    return tools_module.LodGroupSetTool(service, root=workspace["root"])


@pytest.fixture
def anim_tool(tools_module, service, workspace):
    return tools_module.AnimatorCreateTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for the CLI runner — records + writes log/result JSON."""

    def __init__(
        self,
        workspace,
        script_name,
        *,
        result=None,
        log_text="",
        raises=None,
        returncode=0,
    ) -> None:
        self.root = Path(workspace["root"])
        self.script_name = script_name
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
        script = self.root / "Assets" / "Editor" / self.script_name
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


# ---------------------------------------------------------------------------
# lod_group_set
# ---------------------------------------------------------------------------
LODS_TWO = [
    {"renderers": ["Pohon_LOD0"], "transition": 60},
    {"renderers": ["Pohon_LOD1"], "transition": 30},
]


def _lod_ok_result(**overrides):
    base = {
        "status": "ok",
        "asset": SCENE_REL,
        "game_object": TARGET,
        "file_id": str(GO_ID),
        "level_count": 2,
        "component_added": True,
        "levels": [
            {
                "level": 0,
                "transition": 60.0,
                "renderers": [{"name": "Pohon_LOD0"}],
            },
            {
                "level": 1,
                "transition": 30.0,
                "renderers": [{"name": "Pohon_LOD1"}],
            },
        ],
        "saved": True,
    }
    base.update(overrides)
    return base


def _run_lod(lod_tool, cli, *, monkeypatch, **overrides):
    monkeypatch.setattr(
        "scene_tools._run_unity_cli", cli, raising=True
    )
    arguments = {"asset_path": overrides.pop("asset_path", SCENE_REL), "target": TARGET}
    arguments.update(overrides)
    if arguments.get("editor_path") is None:
        arguments.pop("editor_path", None)
    return lod_tool.execute(**arguments)


def test_lod_tool_contract(lod_tool):
    assert lod_tool.name == "unity3d.coder.lod_group_set"
    assert lod_tool.requires_approval is True
    schema = lod_tool.input_schema
    for key in ("asset_path", "target", "lods", "editor_path"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"asset_path", "target", "lods"}


def test_lod_generated_script_and_cli(lod_tool, workspace, monkeypatch):
    cli = FakeCli(workspace, LOD_SCRIPT_NAME, result=_lod_ok_result())
    out = _run_lod(
        lod_tool,
        cli,
        monkeypatch=monkeypatch,
        lods=LODS_TWO,
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_LodGroupSet" in script
    assert "public static void SetLodGroup()" in script
    assert "target.AddComponent<LODGroup>()" in script
    assert "group.SetLODs(lods.ToArray())" in script
    assert "EditorSceneManager.SaveScene(scene)" in script
    assert 'private const string ObjectName = @"' + TARGET + '";' in script
    assert "new string[] { \"Pohon_LOD0\" }" in script
    assert "new string[] { \"Pohon_LOD1\" }" in script
    assert "60.0f, 30.0f" in script
    command = cli.commands[0]
    assert command[1:5] == ["-batchmode", "-nographics", "-quit", "-projectPath"]
    assert command[7] == LOD_METHOD
    assert cli.timeouts == [LOD_TIMEOUT]
    assert cli.script_existed == [True]
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / LOD_SCRIPT_NAME).exists()
    assert not (editor_dir / (LOD_SCRIPT_NAME + ".meta")).exists()
    assert out["status"] == "ok", out
    assert out["tool"] == "unity3d.coder.lod_group_set"
    assert out["level_count"] == 2
    assert out["lod_verified"] is True


def test_lod_default_transitions(lod_tool, workspace, monkeypatch):
    """Transition kosong -> default menurun (60/30 untuk 2 level)."""
    cli = FakeCli(workspace, LOD_SCRIPT_NAME, result=_lod_ok_result())
    out = _run_lod(
        lod_tool,
        cli,
        monkeypatch=monkeypatch,
        lods=[
            {"renderers": ["Pohon_LOD0"]},
            {"renderers": ["Pohon_LOD1"]},
        ],
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert "60.0f, 30.0f" in script
    assert out["status"] == "ok", out
    assert out["levels"][0]["transition"] == 60.0
    assert out["levels"][1]["transition"] == 30.0


def test_lod_transition_must_decrease(lod_tool, workspace, monkeypatch):
    """Unity LODGroup menolak transisi yang tidak menurun -> ditolak jelas."""
    out = _run_lod(
        lod_tool,
        FakeCli(workspace, LOD_SCRIPT_NAME),
        monkeypatch=monkeypatch,
        lods=[
            {"renderers": ["Pohon_LOD0"], "transition": 60},
            {"renderers": ["Pohon_LOD1"], "transition": 100},
        ],
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error", out
    assert "harus LEBIH KECIL" in out["reason"]


def test_lod_renderer_not_found_lists_available(lod_tool, workspace, monkeypatch):
    cli = FakeCli(
        workspace,
        LOD_SCRIPT_NAME,
        result={
            "status": "RENDERER_NOT_FOUND",
            "game_object": TARGET,
            "asset": SCENE_REL,
            "missing": "Pohon_LOD0",
            "available": "Pohon_LOD0_hi, Pohon_LOD1",
            "available_count": 2,
        },
    )
    out = _run_lod(
        lod_tool,
        cli,
        monkeypatch=monkeypatch,
        lods=[
            {"renderers": ["Pohon_LOD0"], "transition": 60},
            {"renderers": ["Pohon_LOD1"], "transition": 30},
        ],
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error", out
    assert out["unity_status"] == "RENDERER_NOT_FOUND"
    assert "Pohon_LOD0" in out["reason"]
    assert "renderer yang ada" in out["reason"]
    assert "Pohon_LOD0_hi" in out["reason"]


def test_lod_prefab_path(lod_tool, workspace, monkeypatch):
    cli = FakeCli(
        workspace,
        LOD_SCRIPT_NAME,
        result=_lod_ok_result(asset=PREFAB_REL),
    )
    out = _run_lod(
        lod_tool,
        cli,
        monkeypatch=monkeypatch,
        asset_path=PREFAB_REL,
        lods=LODS_TWO,
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert "PrefabUtility.LoadPrefabContents(AssetPath)" in script
    assert "PrefabUtility.SaveAsPrefabAsset(prefabRoot, AssetPath)" in script
    assert out["status"] == "ok", out
    assert out["asset_kind"] == "prefab"


def test_lod_bad_arguments(lod_tool, workspace, monkeypatch):
    base = {"editor_path": str(workspace["editor"])}
    out = lod_tool.execute(asset_path=SCENE_REL, target=TARGET, lods=[], **base)
    assert out["status"] == "error"
    out = lod_tool.execute(
        asset_path=SCENE_REL, target=TARGET, lods=[{"renderers": []}], **base
    )
    assert out["status"] == "error"
    out = lod_tool.execute(
        asset_path=SCENE_REL,
        target=TARGET,
        lods=[{"renderers": ["A"], "transition": 500}],
        **base,
    )
    assert out["status"] == "error"
    out = lod_tool.execute(
        asset_path=SCENE_REL,
        target=TARGET,
        lods=[{"renderers": ["A"]}, {"renderers": ["B"]}, {"renderers": ["C"]},
              {"renderers": ["D"]}, {"renderers": ["E"]}],
        **base,
    )
    assert out["status"] == "error"
    assert "tidak didukung" in out["reason"]
    with pytest.raises(ToolValidationError):
        lod_tool.execute(asset_path=SCENE_REL, lods=LODS_TWO, **base)
    out = lod_tool.execute(
        asset_path="Assets/Pohon.txt", target=TARGET, lods=LODS_TWO, **base
    )
    assert out["status"] == "error"
    assert "bukan scene .unity atau prefab .prefab" in out["reason"]


def test_lod_verification_failure(lod_tool, workspace, monkeypatch):
    cli = FakeCli(
        workspace,
        LOD_SCRIPT_NAME,
        result=_lod_ok_result(level_count=1),
    )
    out = _run_lod(
        lod_tool,
        cli,
        monkeypatch=monkeypatch,
        lods=LODS_TWO,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error", out
    assert "Verifikasi lod_group_set gagal" in out["reason"]
    assert "Jumlah level LODGroup terbaca 1, bukan 2" in out["reason"]


# ---------------------------------------------------------------------------
# animator_create
# ---------------------------------------------------------------------------
CLIPS = [
    {"path": CLIP_FBX_REL, "clip": "Take 001", "state": "Walk"},
    {"path": CLIP_FBX_REL, "clip": "Take 001", "state": "Run"},
]


def _anim_ok_result(**overrides):
    base = {
        "status": "ok",
        "controller": CONTROLLER_REL,
        "controller_name": "Musuh",
        "state_count": 2,
        "states": [
            {"name": "Walk", "motion": "Take 001", "is_default": True},
            {"name": "Run", "motion": "Take 001", "is_default": False},
        ],
        "parameters_added": 1,
        "transitions_added": 1,
        "default_set": True,
        "default_state": "Walk",
        "target": "",
        "assigned": False,
        "saved": True,
    }
    base.update(overrides)
    return base


def _run_anim(anim_tool, cli, *, monkeypatch, **overrides):
    monkeypatch.setattr("scene_tools._run_unity_cli", cli, raising=True)
    arguments = {"controller_path": CONTROLLER_REL, "clips": CLIPS}
    arguments.update(overrides)
    if arguments.get("editor_path") is None:
        arguments.pop("editor_path", None)
    return anim_tool.execute(**arguments)


def test_animator_tool_contract(anim_tool):
    assert anim_tool.name == "unity3d.coder.animator_create"
    assert anim_tool.requires_approval is True
    schema = anim_tool.input_schema
    for key in (
        "controller_path",
        "clips",
        "default_state",
        "parameters",
        "transitions",
        "overwrite",
        "target",
        "scene_path",
        "editor_path",
    ):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"controller_path", "clips"}


def test_animator_generated_script_and_cli(anim_tool, workspace, monkeypatch):
    cli = FakeCli(workspace, ANIM_SCRIPT_NAME, result=_anim_ok_result())
    out = _run_anim(
        anim_tool,
        cli,
        monkeypatch=monkeypatch,
        parameters=[{"name": "isWalking", "type": "Bool"}],
        transitions=["Walk>Run:isWalking"],
        default_state="Walk",
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_AnimatorCreate" in script
    assert "public static void CreateController()" in script
    assert "AnimatorController.CreateAnimatorControllerAtPath(ControllerPath)" in script
    assert "state.motion = clip;" in script
    assert "from.AddTransition(to)" in script
    assert "animator.runtimeAnimatorController = controller;" in script
    assert 'private const string ControllerPath = @"' + CONTROLLER_REL + '";' in script
    assert 'private const string ClipPaths0 = @"";' not in script
    assert '"Assets/Models/Nathan/rp_nathan_animated_003_walking.fbx"' in script
    assert '"Walk", "Run"' in script
    assert '"isWalking"' in script
    assert '"Walk", "Run"' in script  # transition from/to
    assert 'private const bool AllowOverwrite = false;' in script
    command = cli.commands[0]
    assert command[7] == ANIM_METHOD
    assert cli.timeouts == [ANIM_TIMEOUT]
    assert out["status"] == "ok", out
    assert out["tool"] == "unity3d.coder.animator_create"
    assert out["state_count"] == 2
    assert out["states"] == ["Walk", "Run"]
    assert out["default_state"] == "Walk"
    assert out["controller_verified"] is True


def test_animator_existing_controller_not_overwritten(anim_tool, workspace, monkeypatch):
    controller = workspace["root"] / CONTROLLER_REL
    _write(controller, "%YAML 1.1\n--- !u!91 &9100000\nAnimatorController:\n  m_Name: Musuh\n")
    out = _run_anim(
        anim_tool,
        FakeCli(workspace, ANIM_SCRIPT_NAME),
        monkeypatch=monkeypatch,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error", out
    assert out.get("controller_exists") is True
    assert out["unity_status"] == "CONTROLLER_EXISTS"
    assert "sudah ada" in out["reason"]
    assert "TIDAK ditimpa diam-diam" in out["reason"]
    assert controller.read_text(encoding="utf-8").find("AnimatorController") >= 0


def test_animator_overwrite_allowed(anim_tool, workspace, monkeypatch):
    controller = workspace["root"] / CONTROLLER_REL
    _write(controller, "%YAML 1.1\n--- !u!91 &9100000\nAnimatorController:\n  m_Name: Musuh\n")
    cli = FakeCli(workspace, ANIM_SCRIPT_NAME, result=_anim_ok_result())
    out = _run_anim(
        anim_tool,
        cli,
        monkeypatch=monkeypatch,
        overwrite=True,
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert 'private const bool AllowOverwrite = true;' in script
    assert out["status"] == "ok", out
    assert out["overwritten"] is True


def test_animator_clip_not_found_lists_available(anim_tool, workspace, monkeypatch):
    cli = FakeCli(
        workspace,
        ANIM_SCRIPT_NAME,
        result={
            "status": "CLIP_NOT_FOUND",
            "controller": CONTROLLER_REL,
            "clip_path": "Assets/Models/Nathan/rp_nathan_animated_003_walking.fbx",
            "available": "Take 001, Idle",
            "available_count": 2,
        },
    )
    out = _run_anim(
        anim_tool,
        cli,
        monkeypatch=monkeypatch,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error", out
    assert out["unity_status"] == "CLIP_NOT_FOUND"
    assert "Clip yang ada" in out["reason"]
    assert "Take 001" in out["reason"]
    assert "Daftar AnimationClip di project" in out["reason"]


def test_animator_bad_arguments(anim_tool, workspace, monkeypatch):
    base = {"editor_path": str(workspace["editor"])}
    out = anim_tool.execute(controller_path=CONTROLLER_REL, clips=[], **base)
    assert out["status"] == "error"
    out = anim_tool.execute(
        controller_path=CONTROLLER_REL,
        clips=[{"path": "Assets/Models/model.txt", "clip": "Take 001"}],
        **base,
    )
    assert out["status"] == "error"
    assert ".fbx atau .anim" in out["reason"]
    out = anim_tool.execute(
        controller_path=CONTROLLER_REL,
        clips=[{"path": CLIP_FBX_REL}],  # fbx tanpa clip
        **base,
    )
    assert out["status"] == "error"
    out = anim_tool.execute(
        controller_path=CONTROLLER_REL,
        clips=CLIPS,
        default_state="NgadaDulu",
        **base,
    )
    assert out["status"] == "error"
    out = anim_tool.execute(
        controller_path=CONTROLLER_REL,
        clips=CLIPS,
        transitions=["NgadaDulu>Run"],
        **base,
    )
    assert out["status"] == "error"
    out = anim_tool.execute(
        controller_path=CONTROLLER_REL,
        clips=CLIPS,
        parameters=[{"name": "speed"}],
        transitions=["Walk>Run:belumAda"],
        **base,
    )
    assert out["status"] == "error"
    assert "belum dideklarasikan" in out["reason"]
    out = anim_tool.execute(
        controller_path=CONTROLLER_REL,
        clips=CLIPS,
        parameters=[{"name": "speed", "type": "Ganda"}],
        **base,
    )
    assert out["status"] == "error"
    out = anim_tool.execute(
        controller_path="Assets/Animators/Musuh.txt",
        clips=CLIPS,
        **base,
    )
    assert out["status"] == "error"
    assert "bukan file .controller" in out["reason"]


def test_animator_verification_failure(anim_tool, workspace, monkeypatch):
    cli = FakeCli(
        workspace,
        ANIM_SCRIPT_NAME,
        result=_anim_ok_result(state_count=1, states=[{"name": "Walk"}]),
    )
    out = _run_anim(
        anim_tool,
        cli,
        monkeypatch=monkeypatch,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error", out
    assert "Verifikasi animator_create gagal" in out["reason"]


def test_animator_bad_controller_suffix(anim_tool, workspace, monkeypatch):
    """Suffix bukan .controller ditolak sebelum Unity dijalankan."""
    out = anim_tool.execute(
        controller_path="Assets/Animators/Musuh.txt",
        clips=CLIPS,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "bukan file .controller" in out["reason"]



def test_animator_target_missing_object(anim_tool, workspace, monkeypatch):
    out = _run_anim(
        anim_tool,
        FakeCli(workspace, ANIM_SCRIPT_NAME),
        monkeypatch=monkeypatch,
        target="TidakAdaObjectGitu",
        scene_path=SCENE_REL,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error", out
    assert "tidak ditemukan di scene" in out["reason"]
