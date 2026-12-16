"""Mocked-CLI tests for the 10th Unity3dCoder tool ``unity3d.coder.scene_create``.

Unity is NEVER launched: ``unity_tools._run_unity_cli`` is monkeypatched by a
fake that records the command, inspects the temporary
``Assets/Editor/AetherTools_Create.cs`` script, writes the Unity ``-logFile``
and the JSON result file (``<logFile>.result.json``) the real batchmode run
would write, and optionally appends the new GameObject to the scene so the
``scene_parse`` verification can succeed.

Covered: temp script created in ``Assets/Editor/`` with the right C# entry
point, CLI arguments (``-batchmode`` / ``-nographics`` / ``-quit`` /
``-projectPath`` / ``-executeMethod`` / ``-logFile``, 120s timeout), temp script
+ ``.meta`` removal (also when the CLI raises), JSON result parsing, every
supported ``object_type``, PARENT_NOT_FOUND / ALREADY_EXISTS / missing-result /
license handling, duplicate GameObject name rejection, unknown ``object_type``
rejection, ``Library/`` guard and path escape, ``scene_parse`` verification.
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

SCRIPT_NAME = "AetherTools_Create.cs"
METHOD = "AetherTools_Create.CreateGameObject"
CREATE_TIMEOUT = 120

#: fileID base of the GameObject the fake Unity run "creates".
NEW_GO_FILE_ID = 200000

#: Existing GameObject of the fixture scene (also the parent used in tests).
CAMERA_NAME = "Main Camera"

#: Components a real Unity run would leave on each object_type.
UNITY_COMPONENTS = {
    "Empty": ["Transform"],
    "Cube": ["Transform", "MeshFilter", "MeshRenderer", "BoxCollider"],
    "Sphere": ["Transform", "MeshFilter", "MeshRenderer", "SphereCollider"],
    "Capsule": ["Transform", "MeshFilter", "MeshRenderer", "CapsuleCollider"],
    "Cylinder": ["Transform", "MeshFilter", "MeshRenderer", "CapsuleCollider"],
    "Plane": ["Transform", "MeshFilter", "MeshRenderer", "MeshCollider"],
    "Light": ["Transform", "Light"],
    "Camera": ["Transform", "Camera"],
}

#: C# snippet the generated script must contain for each object_type.
UNITY_SCRIPT_SNIPPET = {
    "Empty": "go = new GameObject(ObjectName);",
    "Cube": "GameObject.CreatePrimitive(PrimitiveType.Cube)",
    "Sphere": "GameObject.CreatePrimitive(PrimitiveType.Sphere)",
    "Capsule": "GameObject.CreatePrimitive(PrimitiveType.Capsule)",
    "Cylinder": "GameObject.CreatePrimitive(PrimitiveType.Cylinder)",
    "Plane": "GameObject.CreatePrimitive(PrimitiveType.Plane)",
    "Light": "go.AddComponent<Light>();",
    "Camera": "go.AddComponent<Camera>();",
}

_CLASS_IDS = {
    "Transform": 4,
    "Light": 108,
    "Camera": 20,
    "MeshRenderer": 23,
    "MeshFilter": 33,
    "MeshCollider": 64,
    "BoxCollider": 65,
    "SphereCollider": 135,
    "CapsuleCollider": 136,
}


def _scene_yaml_for(file_id: int, name: str, components) -> str:
    """Unity-like YAML documents for one GameObject + its components."""
    refs = "".join(
        f"  - component: {{fileID: {file_id + 1 + index}}}\n"
        for index, _ in enumerate(components)
    )
    text = (
        f"--- !u!1 &{file_id}\n"
        "GameObject:\n"
        "  m_ObjectHideFlags: 0\n"
        "  m_Component:\n"
        f"{refs}"
        f"  m_Name: {name}\n"
        "  m_IsActive: 1\n"
    )
    for index, key in enumerate(components):
        class_id = _CLASS_IDS.get(key, 114)
        text += (
            f"--- !u!{class_id} &{file_id + 1 + index}\n"
            f"{key}:\n"
            "  m_ObjectHideFlags: 0\n"
            f"  m_GameObject: {{fileID: {file_id}}}\n"
        )
    return text


SCENE_TEXT = (
    "%YAML 1.1\n"
    "%TAG !u! tag:unity3d.com,2011:\n"
    + _scene_yaml_for(100000, CAMERA_NAME, ["Transform", "Camera"])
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
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_scene_create_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_scene_create_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture
def workspace(tmp_path):
    """Fake Unity project + fake Unity.exe; root is the injected workspace root."""
    root = tmp_path / "UnityProject"
    scene = _write(root / "Assets" / "Scenes" / "SampleScene.unity", SCENE_TEXT)
    editor = _write(tmp_path / "Unity" / "Unity.exe", "stub editor binary")
    return {"root": root, "scene": scene, "editor": editor, "tmp": tmp_path}


@pytest.fixture
def tool(tools_module, service, workspace):
    return tools_module.SceneCreateTool(service, root=workspace["root"])


class FakeCli:
    """Stand-in for ``_run_unity_cli`` — records + inspects, never runs Unity."""

    def __init__(
        self,
        workspace,
        *,
        result=None,
        append_yaml=None,
        log_text="",
        raises=None,
        write_meta=True,
        returncode=0,
    ) -> None:
        self.root = Path(workspace["root"])
        self.scene = Path(workspace["scene"])
        self.result = result
        self.append_yaml = append_yaml
        self.log_text = log_text
        self.raises = raises
        self.write_meta = write_meta
        self.returncode = returncode
        self.commands = []
        self.timeouts = []
        self.script_existed = []
        self.script_texts = []

    @staticmethod
    def _value_after(command, flag):
        return command[command.index(flag) + 1]

    def _log_path(self, command) -> Path:
        return Path(self._value_after(command, "-logFile"))

    def __call__(self, command, timeout):
        self.commands.append(list(command))
        self.timeouts.append(timeout)
        script = self.root / "Assets" / "Editor" / SCRIPT_NAME
        existed = script.is_file()
        self.script_existed.append(existed)
        self.script_texts.append(script.read_text(encoding="utf-8") if existed else "")
        if existed and self.write_meta:
            _write(script.with_name(script.name + ".meta"), "fileFormatVersion: 2\nguid: " + "a" * 32 + "\n")
        log_path = self._log_path(command)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(self.log_text, encoding="utf-8")
        if self.raises is not None:
            raise self.raises
        if self.result is not None:
            result_path = log_path.with_name(log_path.name + ".result.json")
            result_path.write_text(json.dumps(self.result), encoding="utf-8")
        if self.append_yaml:
            self.scene.write_text(
                self.scene.read_text(encoding="utf-8") + self.append_yaml, encoding="utf-8"
            )
        return subprocess.CompletedProcess(command, self.returncode, "", "")


def _ok_result(name="GameManager", object_type="Empty", position="0, 0, 0"):
    return {
        "status": "ok",
        "game_object": name,
        "object_type": object_type,
        "position": position,
        "file_id": str(NEW_GO_FILE_ID),
    }


def _run(tool, workspace, cli, *, monkeypatch, tools_module, **overrides):
    monkeypatch.setattr(tools_module, "_run_unity_cli", cli)
    arguments = {
        "scene_path": str(workspace["scene"]),
        "game_object": "GameManager",
        "object_type": "Empty",
        "editor_path": str(workspace["editor"]),
    }
    arguments.update(overrides)
    return tool.execute(**arguments)


# ---------------------------------------------------------------------------
# tool contract
# ---------------------------------------------------------------------------
def test_tool_contract(tool):
    assert tool.name == "unity3d.coder.scene_create"
    assert tool.requires_approval is True
    schema = tool.input_schema
    for key in (
        "scene_path",
        "game_object",
        "object_type",
        "position",
        "rotation",
        "scale",
        "parent",
        "editor_path",
    ):
        assert key in schema["properties"], key
    assert set(schema["required"]) == {"scene_path", "game_object", "object_type"}


# ---------------------------------------------------------------------------
# happy path: temp script + CLI command + cleanup + JSON parsing
# ---------------------------------------------------------------------------
def test_temp_script_and_cli_command(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result("GameManager", "Cube"),
        append_yaml=_scene_yaml_for(NEW_GO_FILE_ID, "GameManager", UNITY_COMPONENTS["Cube"]),
        log_text="Unity batchmode log\nExiting batchmode.\n",
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        game_object="GameManager",
        object_type="Cube",
        position={"x": 1, "y": 2, "z": 3},
        rotation={"x": 0, "y": 45, "z": 0},
        scale={"x": 2, "y": 2, "z": 2},
    )

    # 1. temporary script really existed in Assets/Editor during the Unity run
    assert cli.script_existed == [True]
    script_text = cli.script_texts[0]
    assert "public static class AetherTools_Create" in script_text
    assert "public static void CreateGameObject()" in script_text
    assert "EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single)" in script_text
    assert "EditorSceneManager.SaveScene(scene)" in script_text
    assert "AssetDatabase.SaveAssets();" in script_text
    assert "GameObject.CreatePrimitive(PrimitiveType.Cube)" in script_text
    assert "go.transform.position = Position;" in script_text
    assert "go.transform.eulerAngles = Rotation;" in script_text
    assert "go.transform.localScale = Scale;" in script_text
    assert "new Vector3(1.0f, 2.0f, 3.0f)" in script_text
    assert "new Vector3(0.0f, 45.0f, 0.0f)" in script_text
    assert "new Vector3(2.0f, 2.0f, 2.0f)" in script_text
    assert "SampleScene.unity" in script_text

    # 2. the CLI command is exactly the documented batchmode invocation
    command = cli.commands[0]
    assert command[0] == str(workspace["editor"])
    assert command[1:5] == ["-batchmode", "-nographics", "-quit", "-projectPath"]
    assert command[5] == str(workspace["root"])
    assert command[6] == "-executeMethod"
    assert command[7] == METHOD
    assert command[8] == "-logFile"
    assert command[9].endswith(".log")
    assert cli.timeouts == [CREATE_TIMEOUT]

    # 3. temp script (+ .meta) and the created Assets/Editor folder are gone again
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()

    # 4. Unity JSON result is parsed and reported
    assert out["status"] == "ok", out
    assert out["tool"] == "unity3d.coder.scene_create"
    assert out["game_object"] == "GameManager"
    assert out["object_type"] == "Cube"
    assert out["position"] == {"x": 1.0, "y": 2.0, "z": 3.0}
    assert out["rotation"] == {"x": 0.0, "y": 45.0, "z": 0.0}
    assert out["scale"] == {"x": 2.0, "y": 2.0, "z": 2.0}
    assert out["unity_status"] == "ok"
    assert out["unity_result"]["game_object"] == "GameManager"
    assert out["unity_result"]["object_type"] == "Cube"
    # 5. scene_parse verification (file_id + components taken from the scene)
    assert out["scene_parse_verified"] is True
    assert out["file_id"] == str(NEW_GO_FILE_ID)
    assert "MeshRenderer" in out["components"]
    assert "BoxCollider" in out["components"]
    assert out["command"] == command
    assert out["unity_launched"] is True
    assert out["log_tail"]


def test_defaults_are_zero_position_and_unit_scale(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result("GameManager", "Empty"),
        append_yaml=_scene_yaml_for(NEW_GO_FILE_ID, "GameManager", UNITY_COMPONENTS["Empty"]),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    script_text = cli.script_texts[0]
    assert "new Vector3(0.0f, 0.0f, 0.0f)" in script_text
    assert "new Vector3(1.0f, 1.0f, 1.0f)" in script_text
    assert out["status"] == "ok", out
    assert out["position"] == {"x": 0.0, "y": 0.0, "z": 0.0}
    assert out["rotation"] == {"x": 0.0, "y": 0.0, "z": 0.0}
    assert out["scale"] == {"x": 1.0, "y": 1.0, "z": 1.0}


def test_temp_script_removed_when_cli_raises(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, raises=OSError("unity exploded"))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "gagal dijalankan" in out["reason"]
    editor_dir = workspace["root"] / "Assets" / "Editor"
    assert not (editor_dir / SCRIPT_NAME).exists()
    assert not (editor_dir / (SCRIPT_NAME + ".meta")).exists()
    assert not editor_dir.exists()


def test_timeout_is_reported(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        raises=subprocess.TimeoutExpired(cmd=["Unity.exe"], timeout=CREATE_TIMEOUT),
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


def test_license_problem_hint(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=None,
        log_text="[Licensing::Module] No valid Unity Editor license found.\n",
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "lisensi" in out["reason"]


# ---------------------------------------------------------------------------
# Unity statuses
# ---------------------------------------------------------------------------
def test_parent_not_found_is_handled(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result={
            "status": "PARENT_NOT_FOUND",
            "game_object": "GameManager",
            "parent": "NoSuchParent",
        },
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        parent="NoSuchParent",
    )
    assert out["status"] == "error"
    assert "PARENT_NOT_FOUND" in out["reason"]
    assert "NoSuchParent" in out["reason"]
    assert out["unity_status"] == "PARENT_NOT_FOUND"
    assert out["unity_result"]["parent"] == "NoSuchParent"
    # the temp script was still cleaned up after the failed Unity run
    assert not (workspace["root"] / "Assets" / "Editor" / SCRIPT_NAME).exists()


def test_parent_is_wired_in_generated_script(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result("GameManager", "Empty"),
        append_yaml=_scene_yaml_for(NEW_GO_FILE_ID, "GameManager", UNITY_COMPONENTS["Empty"]),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        parent=CAMERA_NAME,
    )
    script_text = cli.script_texts[0]
    assert f'private const string ParentName = @"{CAMERA_NAME}";' in script_text
    assert "parentGo = GameObject.Find(ParentName);" in script_text
    assert 'Field("status", "PARENT_NOT_FOUND")' in script_text
    assert "go.transform.SetParent(parentGo.transform, false);" in script_text
    assert out["status"] == "ok", out
    assert out["parent"] == CAMERA_NAME


def test_already_exists_status_from_unity(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result={"status": "ALREADY_EXISTS", "game_object": "GameManager"},
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "ALREADY_EXISTS" in out["reason"]


def test_unknown_status_from_unity(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result={"status": "WHATEVER"})
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "WHATEVER" in out["reason"]


# ---------------------------------------------------------------------------
# duplicate GameObject name is refused (never duplicated)
# ---------------------------------------------------------------------------
def test_duplicate_gameobject_name_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result(CAMERA_NAME))
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        game_object=CAMERA_NAME,
    )
    assert out["status"] == "error"
    assert out["reason"] == f"GameObject '{CAMERA_NAME}' sudah ada, pakai nama lain."
    # Unity is never launched for a duplicate name
    assert cli.commands == []
    assert not (workspace["root"] / "Assets" / "Editor").exists()


# ---------------------------------------------------------------------------
# object_type validation + every supported type
# ---------------------------------------------------------------------------
def test_unknown_object_type_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        object_type="Pyramid",
    )
    assert out["status"] == "error"
    assert "Pyramid" in out["reason"]
    assert "tidak dikenal" in out["reason"]
    assert cli.commands == []


@pytest.mark.parametrize("object_type", sorted(UNITY_COMPONENTS))
def test_every_object_type_is_supported(tool, workspace, tools_module, monkeypatch, object_type):
    cli = FakeCli(
        workspace,
        result=_ok_result("NewObject", object_type),
        append_yaml=_scene_yaml_for(
            NEW_GO_FILE_ID, "NewObject", UNITY_COMPONENTS[object_type]
        ),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        game_object="NewObject",
        object_type=object_type,
    )
    assert out["status"] == "ok", out
    assert out["object_type"] == object_type
    assert UNITY_SCRIPT_SNIPPET[object_type] in cli.script_texts[0]
    assert out["components"][0] == "Transform"
    assert out["scene_parse_verified"] is True


def test_lowercase_object_type_is_accepted(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result("NewSphere", "Sphere"),
        append_yaml=_scene_yaml_for(
            NEW_GO_FILE_ID, "NewSphere", UNITY_COMPONENTS["Sphere"]
        ),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        game_object="NewSphere",
        object_type="sphere",
    )
    assert out["status"] == "ok", out
    assert out["object_type"] == "Sphere"
    assert "GameObject.CreatePrimitive(PrimitiveType.Sphere)" in cli.script_texts[0]


# ---------------------------------------------------------------------------
# scene_parse verification
# ---------------------------------------------------------------------------
def test_verification_fails_when_gameobject_missing(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result("GameManager", "Empty"))
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "Verifikasi scene_parse gagal" in out["reason"]
    assert "tidak ditemukan" in out["reason"]


def test_verification_fails_when_components_wrong(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(
        workspace,
        result=_ok_result("GameManager", "Cube"),
        # Unity claims a Cube but the scene only shows an Empty object
        append_yaml=_scene_yaml_for(NEW_GO_FILE_ID, "GameManager", ["Transform"]),
    )
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        object_type="Cube",
    )
    assert out["status"] == "error"
    assert "Verifikasi scene_parse gagal" in out["reason"]
    assert "MeshRenderer" in out["reason"]


def test_verification_fails_when_empty_has_extra_components(
    tool, workspace, tools_module, monkeypatch
):
    cli = FakeCli(
        workspace,
        result=_ok_result("GameManager", "Empty"),
        append_yaml=_scene_yaml_for(
            NEW_GO_FILE_ID, "GameManager", ["Transform", "MeshRenderer"]
        ),
    )
    out = _run(tool, workspace, cli, monkeypatch=monkeypatch, tools_module=tools_module)
    assert out["status"] == "error"
    assert "hanya punya Transform" in out["reason"]


# ---------------------------------------------------------------------------
# path guards
# ---------------------------------------------------------------------------
def test_library_guard_rejects_cache_dir(tool, workspace, tools_module, monkeypatch):
    cached = _write(workspace["root"] / "Library" / "Cache" / "Cached.unity", SCENE_TEXT)
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        scene_path=str(cached),
    )
    assert out["status"] == "error"
    assert "library/" in out["reason"].lower()
    assert cli.commands == []


def test_temp_dir_guard_rejects_temp_dir(tool, workspace, tools_module, monkeypatch):
    temp_scene = _write(workspace["root"] / "Temp" / "Scratch.unity", SCENE_TEXT)
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        scene_path=str(temp_scene),
    )
    assert out["status"] == "error"
    assert "temp/" in out["reason"].lower()
    assert cli.commands == []


def test_path_escape_rejected(tool, workspace, tools_module, monkeypatch):
    outside = _write(workspace["tmp"].parent / "Outside.unity", SCENE_TEXT)
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            scene_path=str(outside),
        )
    assert cli.commands == []


def test_relative_escape_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            scene_path="../../evil.unity",
        )
    assert cli.commands == []


def test_non_unity_scene_rejected(tool, workspace, tools_module, monkeypatch):
    txt = _write(workspace["root"] / "Assets" / "Scenes" / "notes.txt", "not a scene")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        scene_path=str(txt),
    )
    assert out["status"] == "error"
    assert "bukan file .unity" in out["reason"]
    assert cli.commands == []


def test_missing_scene_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        scene_path=str(workspace["root"] / "Assets" / "Scenes" / "Ghost.unity"),
    )
    assert out["status"] == "error"
    assert "tidak ditemukan" in out["reason"]
    assert cli.commands == []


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


def test_non_unity_editor_rejected(tool, workspace, tools_module, monkeypatch):
    other = _write(workspace["tmp"] / "Unity" / "UnityEditor.exe", "stub")
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        editor_path=str(other),
    )
    assert out["status"] == "error"
    assert "Unity.exe" in out["reason"]
    assert cli.commands == []


# ---------------------------------------------------------------------------
# argument validation
# ---------------------------------------------------------------------------
def test_invalid_position_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        position={"x": "abc", "y": 0, "z": 0},
    )
    assert out["status"] == "error"
    assert "position.x" in out["reason"]
    assert cli.commands == []


def test_non_dict_scale_rejected(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    out = _run(
        tool,
        workspace,
        cli,
        monkeypatch=monkeypatch,
        tools_module=tools_module,
        scale=[1, 1, 1],
    )
    assert out["status"] == "error"
    assert "scale" in out["reason"]
    assert cli.commands == []


def test_missing_game_object_raises_validation_error(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            game_object="   ",
        )
    assert cli.commands == []


def test_missing_object_type_raises_validation_error(tool, workspace, tools_module, monkeypatch):
    cli = FakeCli(workspace, result=_ok_result())
    with pytest.raises(ToolValidationError):
        _run(
            tool,
            workspace,
            cli,
            monkeypatch=monkeypatch,
            tools_module=tools_module,
            object_type="",
        )
    assert cli.commands == []
