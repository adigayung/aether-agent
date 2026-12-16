"""Mocked-CLI tests for the 30th Unity3dCoder tool ``unity3d.coder.animator_set``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_AnimatorSet.cs`` script and writes the Unity
``-logFile`` + the JSON result file (``<logFile>.result.json``) that mirrors the
``AnimatorController`` read-back of the C# script (parameters, transitions,
blend trees).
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

SCRIPT_NAME = "AetherTools_AnimatorSet.cs"
METHOD = "AetherTools_AnimatorSet.SetAnimator"
TIMEOUT = 120
LOG_NAME = "unity_animator_set.log"

CONTROLLER_REL = "Assets/Animators/Karakter.controller"

PARAMETERS = [
    {"name": "Speed", "type": "Float", "default": 0},
    {"name": "Jump", "type": "Trigger", "default": False},
]

TRANSITIONS = [
    {
        "from_state": "Jalan",
        "to_state": "Lari",
        "has_exit_time": False,
        "duration": 0.1,
        "interruption": "none",
        "conditions": [{"parameter": "Speed", "mode": "greater", "threshold": 5}],
    },
    {
        "from_state": "Lari",
        "to_state": "Jalan",
        "has_exit_time": False,
        "duration": 0.1,
        "interruption": "none",
        "conditions": [{"parameter": "Speed", "mode": "less", "threshold": 5}],
    },
    {
        "from_state": "Jalan",
        "to_state": "Loncat",
        "has_exit_time": False,
        "duration": 0.05,
        "interruption": "none",
        "conditions": [{"parameter": "Jump", "mode": "if", "threshold": 0}],
    },
]

BLEND_TREE = {
    "type": "1D",
    "name": "Blend Tree",
    "parameter": "Speed",
    "motions": [
        {"threshold": 0, "state": "Jalan"},
        {"threshold": 5, "state": "Lari"},
        {"threshold": 10, "state": "Lari Cepet"},
    ],
}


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
    return _load_module(TOOLS_PATH, "_unity3d_coder_animator_set_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_animator_set_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "UnityProject"
    _write(root / CONTROLLER_REL, "%YAML 1.1\n--- !u!91 &1\nAnimatorController:\n  m_Name: Karakter\n")
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.AnimatorSetTool(service, root=workspace["root"])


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
                "fileFormatVersion: 2\nguid: " + "8" * 32 + "\n",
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
        "controller": CONTROLLER_REL,
        "layer_index": 0,
        "parameters_added": 2,
        "parameters_existing": 0,
        "states_created": 0,
        "transitions_added": 3,
        "blend_tree_created": True,
        "parameters": [
            {"name": "Speed", "type": "Float", "default": 0.0},
            {"name": "Jump", "type": "Trigger", "default": False},
        ],
        "transitions": [
            {
                "from": "Jalan",
                "to": "Lari",
                "has_exit_time": False,
                "duration": 0.1,
                "interruption": "None",
                "conditions": [{"parameter": "Speed", "mode": "Greater", "threshold": 5.0}],
            },
            {
                "from": "Lari",
                "to": "Jalan",
                "has_exit_time": False,
                "duration": 0.1,
                "interruption": "None",
                "conditions": [{"parameter": "Speed", "mode": "Less", "threshold": 5.0}],
            },
            {
                "from": "Jalan",
                "to": "Loncat",
                "has_exit_time": False,
                "duration": 0.05,
                "interruption": "None",
                "conditions": [{"parameter": "Jump", "mode": "If", "threshold": 0.0}],
            },
        ],
        "blend_trees": [
            {
                "name": "Blend Tree",
                "state": "Blend Tree",
                "blend_type": "Simple1D",
                "blend_parameter": "Speed",
                "children": [
                    {"threshold": 0.0, "motion": "Jalan", "state": "Jalan"},
                    {"threshold": 5.0, "motion": "Lari", "state": "Lari"},
                    {"threshold": 10.0, "motion": "Lari Cepet", "state": "Lari Cepet"},
                ],
            }
        ],
        "saved": True,
    }
    base.update(overrides)
    return base


def _run(tool, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "controller_path": CONTROLLER_REL,
        "parameters": overrides.pop("parameters", PARAMETERS),
        "transitions": overrides.pop("transitions", TRANSITIONS),
        "blend_tree": overrides.pop("blend_tree", BLEND_TREE),
    }
    arguments.update(overrides)
    if arguments.get("editor_path") is None:
        arguments.pop("editor_path", None)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.animator_set"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in ("controller_path", "parameters", "transitions", "blend_tree", "layer"):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"controller_path"}


def test_generated_script_edits_controller(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert script, "temporary script was never written"
    assert "public static class AetherTools_AnimatorSet" in script
    assert "public static void SetAnimator()" in script
    assert "AssetDatabase.LoadAssetAtPath<AnimatorController>(ControllerPath)" in script
    assert "controller.AddParameter(created);" in script
    assert "from.AddTransition(to);" in script
    assert "transition.hasExitTime =" in script
    assert "transition.duration =" in script
    assert "transition.interruptionSource =" in script
    assert "transition.conditions = conditions.ToArray();" in script
    assert "AssetDatabase.AddObjectToAsset(tree, controller);" in script
    assert "tree.AddChild(motion, threshold);" in script
    assert "EditorUtility.SetDirty(controller);" in script
    assert "AssetDatabase.SaveAssets();" in script
    assert 'private const string ControllerPath = @"' + CONTROLLER_REL + '";' in script
    assert out["status"] == "ok", out


def test_generated_script_embeds_requested_values(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert 'new string[] { "Speed", "Jump" }' in script
    assert 'new string[] { "Float", "Trigger" }' in script
    assert 'new string[] { "Jalan", "Lari", "Jalan" }' in script
    assert 'new string[] { "Lari", "Jalan", "Loncat" }' in script
    assert "new bool[] { false, false, false }" in script
    assert "new float[] { 0.1f, 0.1f, 0.05f }" in script
    assert 'new string[] { "0|Speed|Greater|5.0", "1|Speed|Less|5.0", "2|Jump|If|0.0" }' in script
    assert "new float[] { 0.0f, 5.0f, 10.0f }" in script
    assert 'new string[] { "Jalan", "Lari", "Lari Cepet" }' in script
    assert 'private const string BlendTypeValue = @"1D";' in script
    assert 'private const string BlendParameterValue = @"Speed";' in script


def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(), log_text="Unity batchmode log\n")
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
    assert out["tool"] == "unity3d.coder.animator_set"
    assert out["controller"] == CONTROLLER_REL
    assert out["parameters"] == ["Speed", "Jump"]
    assert out["transitions"] == ["Jalan -> Lari", "Lari -> Jalan", "Jalan -> Loncat"]
    assert out["animator_verified"] is True
    assert out["unity_status"] == "ok"


# ---------------------------------------------------------------------------
# the required Jalan / Lari / Loncat example
# ---------------------------------------------------------------------------
def test_jalan_ke_lari_example(tool, workspace, tools_module, monkeypatch):
    """Jalan -> Lari: Has Exit Time false, Duration 0.1, Speed (Float) > 5."""
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["transitions_added"] == 3
    assert out["parameters_added"] == 2


def test_lari_ke_jalan_and_loncat_example(tool, workspace, tools_module, monkeypatch):
    """Lari -> Jalan (Speed < 5) dan Jalan -> Loncat (Jump Trigger), duration 0.05."""
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert "new float[] { 0.1f, 0.1f, 0.05f }" in cli.script_texts[0]


def test_blend_tree_1d_example(tool, workspace, tools_module, monkeypatch):
    """Blend Tree 1D: Speed 0 = Jalan, 5 = Lari, 10 = Lari Cepet."""
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["blend_tree_created"] is True
    assert out["blend_tree"]["type"] == "1D"
    assert out["blend_tree"]["thresholds"] == [0.0, 5.0, 10.0]
    assert out["blend_tree"]["states"] == ["Jalan", "Lari", "Lari Cepet"]


def test_blend_tree_2d_uses_simple_directional_2d(
    tool, workspace, tools_module, monkeypatch
):
    _write(
        workspace["root"] / "Assets" / "Animators" / "Kendaraan.controller",
        "%YAML 1.1\n--- !u!91 &1\nAnimatorController:\n  m_Name: Kendaraan\n",
    )
    cli = FakeCli(
        workspace,
        result=_ok_result(
            controller="Assets/Animators/Kendaraan.controller",
            blend_trees=[
                {
                    "name": "Move",
                    "state": "Move",
                    "blend_type": "SimpleDirectional2D",
                    "blend_parameter": "Speed",
                    "children": [
                        {"threshold": 0.0, "motion": "Diam", "state": "Diam"},
                        {"threshold": 5.0, "motion": "Jalan", "state": "Jalan"},
                    ],
                }
            ],
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        controller_path="Assets/Animators/Kendaraan.controller",
        blend_tree={
            "type": "2D",
            "name": "Move",
            "parameter": "Speed",
            "motions": [
                {"threshold": 0, "state": "Diam"},
                {"threshold": 5, "state": "Jalan"},
            ],
        },
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert "BlendTreeType.SimpleDirectional2D" in script
    assert 'private const string BlendTypeValue = @"2D";' in script
    assert out["status"] == "ok", out


def test_parameters_and_transitions_only_without_blend_tree(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(blend_trees=[], blend_tree_created=False))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        blend_tree=None,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["blend_tree"] is None
    assert out["blend_tree_created"] is False


def test_int_and_bool_parameters_are_checked(tool, workspace, tools_module, monkeypatch):
    parameters = [
        {"name": "Nyawa", "type": "Int", "default": 3},
        {"name": "Lapar", "type": "Bool", "default": True},
    ]
    cli = FakeCli(
        workspace,
        result=_ok_result(
            parameters=[
                {"name": "Nyawa", "type": "Int", "default": 3},
                {"name": "Lapar", "type": "Bool", "default": True},
            ],
            parameters_added=2,
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        parameters=parameters,
        transitions=[],
        blend_tree=None,
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert 'new string[] { "Int", "Bool" }' in script
    assert 'new string[] { "3", "true" }' in script
    assert out["status"] == "ok", out


def test_existing_parameters_are_reported_separately(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(parameters_added=0, parameters_existing=2))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "ok", out
    assert out["parameters_added"] == 0
    assert out["parameters_existing"] == 2


def test_interruption_source_and_exit_time_are_forwarded(
    tool, workspace, tools_module, monkeypatch
):
    transitions = [
        {
            "from_state": "Jalan",
            "to_state": "Lari",
            "has_exit_time": True,
            "duration": 0.25,
            "interruption": "source_then_destination",
            "conditions": [{"parameter": "Speed", "mode": "greater", "threshold": 5}],
        }
    ]
    cli = FakeCli(
        workspace,
        result=_ok_result(
            transitions_added=1,
            transitions=[
                {
                    "from": "Jalan",
                    "to": "Lari",
                    "has_exit_time": True,
                    "duration": 0.25,
                    "interruption": "SourceThenDestination",
                    "conditions": [
                        {"parameter": "Speed", "mode": "Greater", "threshold": 5.0}
                    ],
                }
            ],
            blend_trees=[],
            blend_tree_created=False,
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        parameters=[],
        transitions=transitions,
        blend_tree=None,
        editor_path=str(workspace["editor"]),
    )
    script = cli.script_texts[0]
    assert "new bool[] { true }" in script
    assert "new float[] { 0.25f }" in script
    assert 'new string[] { "SourceThenDestination" }' in script
    assert out["status"] == "ok", out


def test_flat_condition_shorthand_is_accepted(tool, workspace, tools_module, monkeypatch):
    transitions = [
        {
            "from_state": "Jalan",
            "to_state": "Lari",
            "has_exit_time": False,
            "duration": 0.1,
            "parameter": "Speed",
            "mode": "greater",
            "threshold": 5,
        }
    ]
    cli = FakeCli(
        workspace,
        result=_ok_result(
            transitions_added=1,
            transitions=[
                {
                    "from": "Jalan",
                    "to": "Lari",
                    "has_exit_time": False,
                    "duration": 0.1,
                    "interruption": "None",
                    "conditions": [
                        {"parameter": "Speed", "mode": "Greater", "threshold": 5.0}
                    ],
                }
            ],
            blend_trees=[],
            blend_tree_created=False,
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        parameters=[],
        transitions=transitions,
        blend_tree=None,
        editor_path=str(workspace["editor"]),
    )
    assert 'new string[] { "0|Speed|Greater|5.0" }' in cli.script_texts[0]
    assert out["status"] == "ok", out


# ---------------------------------------------------------------------------
# verification failures
# ---------------------------------------------------------------------------
def test_missing_parameter_in_read_back_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result(parameters=[{"name": "Jump", "type": "Trigger"}]))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Verifikasi animator_set gagal" in out["reason"]
    assert "parameter 'Speed' tidak ada" in out["reason"]


def test_wrong_parameter_type_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(
            parameters=[
                {"name": "Speed", "type": "Int", "default": 0},
                {"name": "Jump", "type": "Trigger", "default": False},
            ]
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "bertipe 'Int'" in out["reason"]


def test_wrong_parameter_default_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result(
            parameters=[
                {"name": "Speed", "type": "Float", "default": 7.5},
                {"name": "Jump", "type": "Trigger", "default": False},
            ]
        ),
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "default parameter 'Speed'" in out["reason"]


def test_wrong_has_exit_time_fails_verification(tool, workspace, tools_module, monkeypatch):
    result = _ok_result()
    result["transitions"][0]["has_exit_time"] = True
    cli = FakeCli(workspace, result=result)
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Has Exit Time" in out["reason"]


def test_wrong_duration_fails_verification(tool, workspace, tools_module, monkeypatch):
    result = _ok_result()
    result["transitions"][2]["duration"] = 0.5
    cli = FakeCli(workspace, result=result)
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Duration" in out["reason"]


def test_wrong_interruption_source_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    result = _ok_result()
    result["transitions"][1]["interruption"] = "Destination"
    cli = FakeCli(workspace, result=result)
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Interruption Source" in out["reason"]


def test_wrong_condition_threshold_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    result = _ok_result()
    result["transitions"][0]["conditions"][0]["threshold"] = 2.0
    cli = FakeCli(workspace, result=result)
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "threshold" in out["reason"]


def test_missing_transition_fails_verification(tool, workspace, tools_module, monkeypatch):
    result = _ok_result()
    result["transitions"] = result["transitions"][:1]
    cli = FakeCli(workspace, result=result)
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "tidak ada di controller" in out["reason"]


def test_missing_blend_tree_fails_verification(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(blend_trees=[]))
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Blend Tree" in out["reason"]
    assert "tidak ditemukan" in out["reason"]


def test_wrong_blend_child_threshold_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    result = _ok_result()
    result["blend_trees"][0]["children"][1]["threshold"] = 7.0
    cli = FakeCli(workspace, result=result)
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "threshold child[1]" in out["reason"]


def test_wrong_blend_child_state_fails_verification(
    tool, workspace, tools_module, monkeypatch
):
    result = _ok_result()
    result["blend_trees"][0]["children"][2]["state"] = "Lari"
    cli = FakeCli(workspace, result=result)
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "child[2] menunjuk state" in out["reason"]


# ---------------------------------------------------------------------------
# argument / path guards
# ---------------------------------------------------------------------------
def test_missing_controller_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        controller_path="Assets/Animators/TidakAda.controller",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "tidak ditemukan" in out["reason"]
    assert cli.commands == []


def test_non_controller_file_is_rejected(tool, workspace, tools_module, monkeypatch):
    _write(workspace["root"] / "Assets" / "Animators" / "Musuh.prefab", "prefab")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        controller_path="Assets/Animators/Musuh.prefab",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert ".controller" in out["reason"]
    assert cli.commands == []


def test_controller_outside_assets_is_rejected(tool, workspace, tools_module, monkeypatch):
    _write(workspace["root"] / "docs" / "Karakter.controller", "yaml")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        controller_path="docs/Karakter.controller",
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Assets/" in out["reason"]
    assert cli.commands == []


def test_empty_request_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        parameters=[],
        transitions=[],
        blend_tree=None,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "Tidak ada yang di-setting" in out["reason"]
    assert cli.commands == []


def test_unknown_parameter_type_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        parameters=[{"name": "Speed", "type": "String", "default": "x"}],
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "tidak dikenal" in out["reason"]
    assert cli.commands == []


def test_unknown_condition_mode_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        transitions=[
            {
                "from_state": "Jalan",
                "to_state": "Lari",
                "duration": 0.1,
                "conditions": [{"parameter": "Speed", "mode": "kadang", "threshold": 5}],
            }
        ],
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "mode 'kadang'" in out["reason"]
    assert cli.commands == []


def test_unknown_interruption_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        transitions=[
            {
                "from_state": "Jalan",
                "to_state": "Lari",
                "duration": 0.1,
                "interruption": "kacau",
            }
        ],
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "interruption 'kacau'" in out["reason"]
    assert cli.commands == []


def test_unknown_blend_type_is_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        blend_tree={
            "type": "3D",
            "parameter": "Speed",
            "motions": [{"threshold": 0, "state": "Jalan"}],
        },
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert "blend_tree.type '3D'" in out["reason"]
    assert cli.commands == []


def test_blank_controller_path_raises_validation_error(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            controller_path="   ",
            editor_path=str(workspace["editor"]),
        )
    assert cli.commands == []


def test_missing_editor_path_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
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
    cli = FakeCli(workspace, result=_ok_result())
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
def test_unity_controller_not_found_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace, result={"status": "CONTROLLER_NOT_FOUND", "controller": CONTROLLER_REL}
    )
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "CONTROLLER_NOT_FOUND"
    assert CONTROLLER_REL in out["reason"]


def test_unity_motion_not_found_status_is_reported(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(workspace, result={"status": "MOTION_NOT_FOUND", "state": "Jalan"})
    out = _run(
        tool,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(workspace["editor"]),
    )
    assert out["status"] == "error"
    assert out["unity_status"] == "MOTION_NOT_FOUND"
    assert "motion" in out["reason"].lower()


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
