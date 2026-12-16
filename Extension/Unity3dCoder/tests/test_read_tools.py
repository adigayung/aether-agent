"""Behaviour tests for the 4 READ-ONLY Unity3dCoder tools (v0.2.0).

A fake Unity project is created *inside* a pytest ``tmp_path`` and that folder
is used as the AETHER workspace root (``unity_tools._DEFAULT_ROOT`` is
monkeypatched for the test), so:

* the real AETHER boundary helper ``_resolve_within_root`` still runs and
  rejects path traversal / symlink escape;
* nothing outside the temporary folder is ever read or written — no real Unity
  project is touched and the Unity Editor is never launched.

Covered: ``project_scan``, ``scene_parse``, ``script_scan``, ``meta_check``
plus their error paths (wrong suffix, missing file, traversal).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_THIS = Path(__file__).resolve()
EXT_DIR = _THIS.parents[1]
REPO_ROOT = _THIS.parents[3]

if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

TOOLS_PATH = EXT_DIR / "tools" / "unity_tools.py"
SERVICE_PATH = EXT_DIR / "services" / "unity_service.py"

#: Minimal but realistic Unity scene (multi-document YAML, Unity tags/anchors).
SCENE_TEXT = """%YAML 1.1
%TAG !u! tag:unity3d.com,2011:
--- !u!29 &1
OcclusionCullingSettings:
  m_ObjectHideFlags: 0
  serializedVersion: 2
  m_OcclusionBakeSettings:
    smallestOccluder: 5
  m_SceneGUID: 00000000000000000000000000000000
--- !u!1 &963194225
GameObject:
  m_ObjectHideFlags: 0
  m_CorrespondingSourceObject: {fileID: 0}
  m_PrefabInstance: {fileID: 0}
  m_PrefabAsset: {fileID: 0}
  serializedVersion: 6
  m_Component:
  - component: {fileID: 963194227}
  - component: {fileID: 963194228}
  m_Layer: 0
  m_Name: Player
  m_TagString: Player
  m_IsActive: 1
--- !u!4 &963194227
Transform:
  m_ObjectHideFlags: 0
  m_GameObject: {fileID: 963194225}
  m_LocalRotation: {x: 0, y: 0, z: 0, w: 1}
  m_LocalPosition: {x: 0, y: 1, z: 0}
  m_Children: []
--- !u!114 &963194228
MonoBehaviour:
  m_ObjectHideFlags: 0
  m_GameObject: {fileID: 963194225}
  m_Enabled: 1
  m_EditorHideFlags: 0
  m_Script: {fileID: 11500000, guid: 1a2b3c4d5e6f708192a3b4c5d6e7f809, type: 3}
  m_Name: PlayerController
  m_EditorClassIdentifier:
--- !u!1 &1234567
GameObject:
  m_ObjectHideFlags: 0
  m_PrefabInstance: {fileID: 0}
  m_PrefabAsset: {fileID: 0}
  m_Name: Enemy
--- !u!114 &1234568
MonoBehaviour:
  m_ObjectHideFlags: 0
  m_GameObject: {fileID: 1234567}
  m_Enabled: 1
  m_Script: {fileID: 11500000, guid: , type: 3}
  m_Name:
--- !u!1 &1234999
GameObject:
  m_ObjectHideFlags: 0
  m_Name: BrokenScript
--- !u!114 &1235000
MonoBehaviour:
  m_ObjectHideFlags: 0
  m_GameObject: {fileID: 1234999}
  m_Script: {fileID: 0}
  m_PrefabAsset: {fileID: 0, guid: '', type: 0}
--- !u!1001 &2000001
PrefabInstance:
  m_ObjectHideFlags: 0
  serializedVersion: 2
  m_Modification:
    m_TransformParent: {fileID: 0}
  m_SourcePrefab: {fileID: 100100000, guid: , type: 3}
"""

SCRIPT_TEXT = """using System.Collections.Generic;
using UnityEngine;

namespace FakeGame
{
    public class PlayerController : MonoBehaviour
    {
        [SerializeField]
        private float speed = 5f;

        [SerializeField] private string label;

        public int health = 100;
        public static readonly string Tag = "Player";

        private void Awake()
        {
            health = 100;
        }

        void Start()
        {
            Debug.Log("start");
        }

        private void Update()
        {
            transform.Translate(Vector3.forward * speed);
        }

        public void OnTriggerEnter(Collider other)
        {
            other.SendMessage("Hit", SendMessageOptions.DontRequireReceiver);
        }
    }
}
"""

GENERATED_SCRIPT_TEXT = """using UnityEngine;

public class Generated : ScriptableObject
{
    public void Refresh()
    {
    }
}
"""

META_TEMPLATE = """fileFormatVersion: 2
guid: {guid}
{extra}"""


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _meta(guid: str, extra: str = "") -> str:
    return META_TEMPLATE.format(guid=guid, extra=extra)


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


@pytest.fixture(scope="module")
def tools_module():
    return _load_module(TOOLS_PATH, "_unity3d_coder_read_tools")


@pytest.fixture(scope="module")
def service_module():
    return _load_module(SERVICE_PATH, "_unity3d_coder_read_service")


@pytest.fixture(scope="module")
def service(service_module):
    return service_module.Unity3dCoderService()


@pytest.fixture(scope="module")
def tools(tools_module, service):
    return {tool.name: tool for tool in tools_module.build_unity_tools(service)}


@pytest.fixture
def workspace(tmp_path, tools_module, monkeypatch):
    """A fake Unity project inside ``tmp_path`` used as the workspace root."""
    # Root validasi di-INJECT (bukan lagi install dir lewat _DEFAULT_ROOT):
    # pemanggil (registry) menyuntikkan workspace root aktif ke tool Unity.
    monkeypatch.setattr(tools_module, "_INJECTED_ROOT", tmp_path)
    project = tmp_path / "FakeUnity"

    _write(
        project / "ProjectSettings" / "ProjectVersion.txt",
        "m_EditorVersion: 6000.0.23f1\n"
        "m_EditorVersionWithRevision: 6000.0.23f1 (1234abcd5678)\n",
    )
    _write(
        project / "Packages" / "manifest.json",
        json.dumps(
            {
                "dependencies": {
                    "com.unity.textmeshpro": "3.0.6",
                    "com.unity.ugui": "2.0.0",
                }
            },
            indent=2,
        ),
    )

    # --- Assets tree -----------------------------------------------------
    _write(project / "Assets" / "Scenes" / "Main.unity", SCENE_TEXT)
    _write(
        project / "Assets" / "Scenes" / "Main.unity.meta",
        _meta("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"),
    )
    _write(project / "Assets" / "Scripts" / "PlayerController.cs", SCRIPT_TEXT)
    _write(
        project / "Assets" / "Scripts" / "PlayerController.cs.meta",
        _meta("bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"),
    )
    _write(
        project / "Assets" / "Scripts" / "Game.asmdef",
        json.dumps({"name": "Game", "rootNamespace": "FakeGame"}, indent=2),
    )
    _write(
        project / "Assets" / "Scripts" / "Game.asmdef.meta",
        _meta("cccccccccccccccccccccccccccccccc"),
    )
    # asmdef that is not valid JSON → assembly name falls back to the file stem
    _write(project / "Assets" / "Tools" / "BrokenAsm.asmdef", "{ this is not json ")
    _write(
        project / "Assets" / "Tools" / "BrokenAsm.asmdef.meta",
        _meta("cdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcd"),
    )
    # asset without .meta → missing_meta
    _write(project / "Assets" / "Sprites" / "player.png", "not-a-real-png")
    # .meta without a guid → invalid_meta
    _write(project / "Assets" / "Data" / "broken.txt", "data")
    _write(
        project / "Assets" / "Data" / "broken.txt.meta",
        "fileFormatVersion: 2\nguid:\n",
    )
    # duplicated guid
    _write(project / "Assets" / "Dupe" / "one.txt", "one")
    _write(project / "Assets" / "Dupe" / "one.txt.meta", _meta("deadbeefdeadbeefdeadbeefdeadbeef"))
    _write(project / "Assets" / "Dupe" / "two.txt", "two")
    _write(project / "Assets" / "Dupe" / "two.txt.meta", _meta("deadbeefdeadbeefdeadbeefdeadbeef"))
    # Obj/ inside Assets → must be skipped by every scanner
    _write(project / "Assets" / "Obj" / "Generated.cs", GENERATED_SCRIPT_TEXT)
    _write(
        project / "Assets" / "Obj" / "Generated.cs.meta",
        _meta("eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"),
    )
    # Library/ at the project root → must never be scanned
    _write(project / "Library" / "ScriptAssemblies" / "Junk.asmdef", json.dumps({"name": "Junk"}))
    _write(project / "Temp" / "Temp.cs", GENERATED_SCRIPT_TEXT)

    return project


def _snapshot(root: Path):
    return sorted(
        (str(p.relative_to(root)), p.stat().st_size) for p in root.rglob("*") if p.is_file()
    )


# --------------------------------------------------------------------------- #
# 1. unity3d.coder.project_scan
# --------------------------------------------------------------------------- #
def test_project_scan_reports_version_packages_and_asmdefs(tools, workspace):
    result = tools["unity3d.coder.project_scan"].execute(project_root=str(workspace))

    assert result["status"] == "ok"
    assert result["unity_version"] == "6000.0.23f1"
    assert result["has_assets"] is True
    assert result["has_packages"] is True
    assert result["has_project_settings"] is True
    assert result["packages"] == {"com.unity.textmeshpro": "3.0.6", "com.unity.ugui": "2.0.0"}

    asmdefs = {item["path"]: item["name"] for item in result["asmdefs"]}
    assert asmdefs == {
        "Assets/Scripts/Game.asmdef": "Game",
        "Assets/Tools/BrokenAsm.asmdef": "BrokenAsm",
    }
    # only paths relative to project_root, Library/ never scanned
    for path in asmdefs:
        assert path.startswith("Assets/")
        assert "library" not in path.lower()
        assert Path(path).is_absolute() is False

    json.dumps(result)  # JSON-serialisable


def test_project_scan_tolerates_missing_version_and_manifest(tools, tmp_path, workspace):
    bare = tmp_path / "BareUnity"
    (bare / "Assets").mkdir(parents=True)

    result = tools["unity3d.coder.project_scan"].execute(project_root=str(bare))

    assert result["status"] == "ok"
    assert result["unity_version"] == "unknown"
    assert result["has_assets"] is True
    assert result["has_packages"] is False
    assert result["has_project_settings"] is False
    assert result["packages"] == {}
    assert result["asmdefs"] == []


def test_project_scan_missing_folder_is_an_error_not_a_crash(tools, workspace):
    result = tools["unity3d.coder.project_scan"].execute(project_root="FakeUnity/NoSuchDir")
    assert result["status"] == "error"
    assert result["reason"]
    json.dumps(result)


# --------------------------------------------------------------------------- #
# 2. unity3d.coder.scene_parse
# --------------------------------------------------------------------------- #
def test_scene_parse_reports_game_objects_and_components(tools, workspace):
    scene = workspace / "Assets" / "Scenes" / "Main.unity"
    result = tools["unity3d.coder.scene_parse"].execute(scene_path=str(scene))

    assert result["status"] == "ok"
    assert result["scene"].endswith("Assets/Scenes/Main.unity")

    objects = {item["name"]: item for item in result["game_objects"]}
    assert set(objects) == {"Player", "Enemy", "BrokenScript"}
    assert objects["Player"]["file_id"] == "963194225"
    assert objects["Player"]["components"] == ["Transform", "PlayerController"]
    assert objects["Enemy"]["components"] == ["MonoBehaviour"]
    json.dumps(result)


def test_scene_parse_reports_monobehaviour_guid(tools, workspace):
    scene = workspace / "Assets" / "Scenes" / "Main.unity"
    result = tools["unity3d.coder.scene_parse"].execute(scene_path=str(scene))

    scripts = {item["component_file_id"]: item for item in result["monobehaviours"]}
    player_script = scripts["963194228"]
    assert player_script["game_object"] == "Player"
    assert player_script["name"] == "PlayerController"
    assert player_script["guid"] == "1a2b3c4d5e6f708192a3b4c5d6e7f809"
    assert player_script["script_file_id"] == "11500000"


def test_scene_parse_detects_missing_scripts(tools, workspace):
    scene = workspace / "Assets" / "Scenes" / "Main.unity"
    result = tools["unity3d.coder.scene_parse"].execute(scene_path=str(scene))

    missing = {item["game_object"]: item for item in result["missing_scripts"]}
    assert set(missing) == {"Enemy", "BrokenScript"}
    for item in missing.values():
        assert item["guid"] in ("", "0")
        assert item["reason"]
    # the healthy Player script is NOT reported
    assert "Player" not in missing


def test_scene_parse_detects_broken_prefab_refs(tools, workspace):
    scene = workspace / "Assets" / "Scenes" / "Main.unity"
    result = tools["unity3d.coder.scene_parse"].execute(scene_path=str(scene))

    keys = sorted(item["key"] for item in result["broken_prefab_refs"])
    assert keys == ["m_PrefabAsset", "m_SourcePrefab"]
    for item in result["broken_prefab_refs"]:
        assert item["guid"] == ""
        assert item["reason"]


def test_scene_parse_falls_back_when_pyyaml_is_unavailable(tools, workspace, monkeypatch):
    scene = workspace / "Assets" / "Scenes" / "Main.unity"
    monkeypatch.setitem(sys.modules, "yaml", None)  # makes "import yaml" fail

    result = tools["unity3d.coder.scene_parse"].execute(scene_path=str(scene))

    assert result["status"] == "ok"
    assert result["parser"] == "fallback"
    objects = {item["name"]: item for item in result["game_objects"]}
    assert {"Player", "Enemy"} <= set(objects)
    assert "Transform" in objects["Player"]["components"]
    assert {item["game_object"] for item in result["missing_scripts"]} == {
        "Enemy",
        "BrokenScript",
    }
    json.dumps(result)


def test_scene_parse_rejects_non_unity_file(tools, workspace):
    result = tools["unity3d.coder.scene_parse"].execute(
        scene_path=str(workspace / "Assets" / "Data" / "broken.txt")
    )
    assert result["status"] == "error"
    assert ".unity" in result["reason"]


def test_scene_parse_rejects_missing_file(tools, workspace):
    result = tools["unity3d.coder.scene_parse"].execute(
        scene_path=str(workspace / "Assets" / "Scenes" / "Ghost.unity")
    )
    assert result["status"] == "error"
    assert result["reason"]


def test_scene_parse_rejects_unparseable_scene(tools, workspace):
    _write(workspace / "Assets" / "Scenes" / "Empty.unity", "not a unity scene at all\n")
    result = tools["unity3d.coder.scene_parse"].execute(
        scene_path=str(workspace / "Assets" / "Scenes" / "Empty.unity")
    )
    assert result["status"] == "error"
    assert result["reason"]


# --------------------------------------------------------------------------- #
# 3. unity3d.coder.script_scan
# --------------------------------------------------------------------------- #
def test_script_scan_single_file(tools, workspace):
    script = workspace / "Assets" / "Scripts" / "PlayerController.cs"
    result = tools["unity3d.coder.script_scan"].execute(path=str(script))

    assert result["status"] == "ok"
    assert len(result["files"]) == 1
    scanned = result["files"][0]
    assert scanned["path"] == "Assets/Scripts/PlayerController.cs"
    assert scanned["usings"] == ["System.Collections.Generic", "UnityEngine"]

    assert len(scanned["classes"]) == 1
    cls = scanned["classes"][0]
    assert cls["name"] == "PlayerController"
    assert cls["base"] == "MonoBehaviour"
    assert cls["methods"] == ["Awake", "Start", "Update", "OnTriggerEnter"]
    assert {"type": "float", "name": "speed"} in cls["serialize_fields"]
    assert {"type": "string", "name": "label"} in cls["serialize_fields"]
    assert {"type": "int", "name": "health"} in cls["public_fields"]
    assert {"type": "string", "name": "Tag"} in cls["public_fields"]
    assert any("void Awake" in sig for sig in cls["method_signatures"])
    json.dumps(result)


def test_script_scan_folder_skips_obj_and_reports_relative_paths(tools, workspace):
    result = tools["unity3d.coder.script_scan"].execute(path=str(workspace / "Assets"))

    assert result["status"] == "ok"
    paths = [item["path"] for item in result["files"]]
    assert paths == ["Assets/Scripts/PlayerController.cs"]
    assert not any("/Obj/" in path for path in paths)


def test_script_scan_reports_base_class_absence(tools, workspace):
    result = tools["unity3d.coder.script_scan"].execute(
        path=str(workspace / "Assets" / "Obj" / "Generated.cs")
    )
    assert result["status"] == "ok"
    cls = result["files"][0]["classes"][0]
    assert cls["name"] == "Generated"
    assert cls["base"] == "ScriptableObject"
    assert cls["methods"] == ["Refresh"]


def test_script_scan_rejects_non_cs_file(tools, workspace):
    result = tools["unity3d.coder.script_scan"].execute(
        path=str(workspace / "Assets" / "Data" / "broken.txt")
    )
    assert result["status"] == "error"
    assert ".cs" in result["reason"]


def test_script_scan_rejects_missing_path(tools, workspace):
    result = tools["unity3d.coder.script_scan"].execute(
        path=str(workspace / "Assets" / "Scripts" / "Ghost.cs")
    )
    assert result["status"] == "error"
    assert result["reason"]


# --------------------------------------------------------------------------- #
# 4. unity3d.coder.meta_check
# --------------------------------------------------------------------------- #
def test_meta_check_reports_missing_invalid_and_duplicate_guids(tools, workspace):
    result = tools["unity3d.coder.meta_check"].execute(project_root=str(workspace))

    assert result["status"] == "ok"
    # Files under Assets/ except the skipped Obj/ folder (8 assets, 7 .meta).
    assert result["total_files"] == 8
    assert result["total_meta"] == 7

    assert [item["path"] for item in result["missing_meta"]] == ["Assets/Sprites/player.png"]
    assert [item["path"] for item in result["invalid_meta"]] == ["Assets/Data/broken.txt"]
    assert result["invalid_meta"][0]["reason"]

    assert result["duplicate_guid"] == [
        {
            "guid": "deadbeefdeadbeefdeadbeefdeadbeef",
            "files": ["Assets/Dupe/one.txt", "Assets/Dupe/two.txt"],
        }
    ]
    # Obj/ is skipped by every scanner
    assert not any("Obj/" in item["path"] for item in result["missing_meta"])
    json.dumps(result)


def test_meta_check_requires_assets_folder(tools, tmp_path, workspace):
    empty = tmp_path / "NoAssets"
    empty.mkdir()
    result = tools["unity3d.coder.meta_check"].execute(project_root=str(empty))
    assert result["status"] == "error"
    assert "Assets" in result["reason"]


# --------------------------------------------------------------------------- #
# Shared rules: boundary, read-only, error payloads
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "tool_name, argument",
    [
        ("unity3d.coder.project_scan", "project_root"),
        ("unity3d.coder.scene_parse", "scene_path"),
        ("unity3d.coder.script_scan", "path"),
        ("unity3d.coder.meta_check", "project_root"),
    ],
)
def test_path_traversal_is_rejected(tools, workspace, tool_name, argument):
    from agent_ai.tools.base import ToolValidationError

    tool = tools[tool_name]
    with pytest.raises(ToolValidationError):
        tool.execute(**{argument: "../outside-workspace"})
    with pytest.raises(ToolValidationError):
        tool.execute(**{argument: "FakeUnity/../../etc/passwd"})
    # absolute path pointing outside the workspace root
    with pytest.raises(ToolValidationError):
        tool.execute(**{argument: str(workspace.parent.parent / "elsewhere")})


@pytest.mark.parametrize(
    "tool_name, argument",
    [
        ("unity3d.coder.project_scan", "project_root"),
        ("unity3d.coder.scene_parse", "scene_path"),
        ("unity3d.coder.script_scan", "path"),
        ("unity3d.coder.meta_check", "project_root"),
    ],
)
def test_empty_path_argument_is_rejected(tools, workspace, tool_name, argument):
    from agent_ai.tools.base import ToolValidationError

    with pytest.raises(ToolValidationError):
        tools[tool_name].execute(**{argument: "   "})


def test_read_tools_write_nothing_to_disk(tools, workspace):
    before = _snapshot(workspace)

    assert tools["unity3d.coder.project_scan"].execute(project_root=str(workspace))["status"] == "ok"
    assert (
        tools["unity3d.coder.scene_parse"].execute(
            scene_path=str(workspace / "Assets" / "Scenes" / "Main.unity")
        )["status"]
        == "ok"
    )
    assert (
        tools["unity3d.coder.script_scan"].execute(path=str(workspace / "Assets"))["status"] == "ok"
    )
    assert tools["unity3d.coder.meta_check"].execute(project_root=str(workspace))["status"] == "ok"

    assert _snapshot(workspace) == before


def test_skeleton_tools_still_answer_not_implemented(tools, workspace):
    # compile_check is implemented now: without an editor_path it refuses to run
    compile_result = tools["unity3d.coder.compile_check"].execute(
        project_root=str(workspace)
    )
    assert compile_result["status"] in {"error", "skipped"}
    assert compile_result["reason"]
    # editor_dump is implemented too: without an editor_path it refuses to run
    # (Unity is never launched here) and an unknown dump_type is an error.
    dump_result = tools["unity3d.coder.editor_dump"].execute(
        project_root=str(workspace), dump_type="scene"
    )
    assert dump_result["status"] in {"error", "skipped"}
    assert dump_result["reason"]
    assert (
        tools["unity3d.coder.editor_dump"].execute(
            project_root=str(workspace), dump_type="not-a-dump-type"
        )["status"]
        == "error"
    )


def test_service_reports_partial_implementation_state(service):
    info = service.info()
    assert info["status"] == "complete"
    assert sorted(info["implemented_tools"]) == [
        "compile_check",
        "editor_dump",
        "meta_check",
        "project_scan",
        "safe_edit",
        "scene_parse",
        "script_scan",
    ]
    assert info["skeleton_tools"] == []
    assert sorted(service.implemented_methods()) == [
        "compile_check",
        "editor_dump",
        "meta_check",
        "project_scan",
        "safe_edit",
        "scene_parse",
        "script_scan",
    ]
    assert service.placeholder_methods() == []
