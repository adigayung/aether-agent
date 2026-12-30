"""Regression tests for the three audit fixes (2025 audit round).

Covers exactly three behaviours, one per audit finding — nothing else:

1. ``ui_create_canvas`` must add an ``EventSystem`` + ``StandaloneInputModule``
   when the scene has none, and must never duplicate an existing one.
2. Every ``scene_*`` C# template must resolve the target through the recursive
   ``FindDeep`` helper instead of ``GameObject.Find`` (which only sees ROOT
   objects, so anything inside a Canvas / Panel / Button was never found).
3. ``audio_set_clip`` must ensure the scene has an ``AudioListener`` (added on
   the Main Camera when missing) so the assigned clip can actually be heard.

Unity is NEVER launched here — the tests assert on the generated C# script
text, which is the actual code Unity compiles and runs.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_THIS = Path(__file__).resolve()
EXT_DIR = _THIS.parents[1]
REPO_ROOT = _THIS.parents[3]

if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))


def _load_module(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    assert spec is not None and spec.loader is not None, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


@pytest.fixture(scope="module")
def scene_tools():
    """Modul ``scene_tools`` yang KANONIK.

    Sengaja TIDAK di-load ulang lewat ``_load_module``: ``scene_tools``
    mendeteksi mock test lewat ``_patched_unity_runner()`` yang memindai
    ``sys.modules`` untuk modul di ``/unity3dcoder/tools/``. Salinan kedua dari
    file yang sama akan membuat runner memanggil dirinya sendiri
    (``RecursionError``). Jadi modul asli di ``sys.modules`` dipakai (dan
    di-load sekali kalau belum ada).
    """
    tools_dir = str(EXT_DIR / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    module = sys.modules.get("scene_tools")
    if module is None:
        module = _load_module(EXT_DIR / "tools" / "scene_tools.py", "scene_tools")
    return module


@pytest.fixture(scope="module")
def ui_tools():
    return _load_module(
        EXT_DIR / "tools" / "ui_build_save_tools.py", "_audit_fix_ui_tools"
    )


@pytest.fixture(scope="module")
def remaining_tools():
    return _load_module(
        EXT_DIR / "tools" / "remaining_tools.py", "_audit_fix_remaining_tools"
    )


# ===========================================================================
# 1) ui_create_canvas -> EventSystem + StandaloneInputModule (no duplicates)
# ===========================================================================
def _verbatim(value: object) -> str:
    """Escape like ``scene_tools._verbatim`` (C# verbatim string literal)."""
    quote = chr(34)
    return str(value).replace(quote, quote + quote).replace("\r", " ").replace("\n", " ")


def _cs_float(value: object) -> str:
    """C# float literal used by the UI script placeholders."""
    return str(float(value)) + "f"


def _ui_canvas_script(ui_tools) -> str:
    return ui_tools._ui_script(
        "AetherTools_UI",
        "r.json",
        "Assets/Scenes/SampleScene.unity",
        "canvas",
        "HUD_Canvas",
        "HUD_Canvas",
        "",
        "",
        "",
        "",
        "",
        24.0,
        "middlecenter",
        "",
        "",
        (0.0, 0.0),
        (100.0, 100.0),
        1.0,
        0.0,
        100.0,
        "ScreenSpaceOverlay",
        (1920.0, 1080.0),
        _verbatim,
        _cs_float,
    )


class TestUiCreateCanvasEventSystem:
    def test_canvas_script_ensures_event_system(self, ui_tools):
        script = _ui_canvas_script(ui_tools)
        assert script, "ui script was never rendered"
        # the using directive for the EventSystem namespace is present
        assert "using UnityEngine.EventSystems;" in script
        # an EventSystem + StandaloneInputModule are added when missing
        assert "private static void EnsureEventSystem()" in script
        assert "go.AddComponent<EventSystem>();" in script
        assert "go.AddComponent<StandaloneInputModule>();" in script

    def test_event_system_lookup_is_scoped_to_active_scene(self, ui_tools):
        script = _ui_canvas_script(ui_tools)
        # FIX: ui-event-system — Resources.FindObjectsOfTypeAll ikut mengembalikan
        # EventSystem dari prefab/asset di luar scene -> tidak boleh dipakai lagi.
        assert "Resources.FindObjectsOfTypeAll(typeof(EventSystem))" not in script
        # lookup hanya lewat hierarchy scene aktif ...
        assert "private static EventSystem FindEventSystemInScene()" in script
        assert "UnityEngine.SceneManagement.SceneManager.GetActiveScene()" in script
        assert "scene.GetRootGameObjects()" in script
        # ... termasuk object inactive dan child-nya
        assert "GetComponentInChildren<EventSystem>(true)" in script

    def test_canvas_script_does_not_duplicate_existing_event_system(self, ui_tools):
        script = _ui_canvas_script(ui_tools)
        # the guard: an EventSystem in the active scene short-circuits creation
        assert "EventSystem existing = FindEventSystemInScene();" in script
        assert "if (existing != null)" in script
        # the module is only added when the component is absent
        assert (
            "if (go.GetComponent<StandaloneInputModule>() == null)" in script
        )

    def test_existing_event_system_is_activated_not_recreated(self, ui_tools):
        script = _ui_canvas_script(ui_tools)
        ensure = script.split("private static void EnsureEventSystem()")[1]
        reuse_branch = ensure.split("if (existing != null)")[1].split("return;")[0]
        # GameObject / component inactive -> diaktifkan, bukan dibuat ulang
        assert "existing.gameObject.SetActive(true);" in reuse_branch
        assert "existing.enabled = true;" in reuse_branch
        # EventSystem ada tapi StandaloneInputModule belum ada -> ditambahkan
        # ke object yang sama (bukan EventSystem kedua)
        assert (
            "existing.GetComponent<StandaloneInputModule>() == null" in reuse_branch
        )
        assert "existing.gameObject.AddComponent<StandaloneInputModule>();" in reuse_branch
        # new GameObject("EventSystem") hanya dibuat di luar branch reuse
        assert "new GameObject(\"EventSystem\")" not in reuse_branch

    def test_ensure_event_system_runs_only_for_canvas_kind(self, ui_tools):
        script = _ui_canvas_script(ui_tools)
        # EnsureEventSystem() is called in the canvas branch only
        canvas_branch = script.split('if (Kind == "canvas")')[1].split("else if")[0]
        assert "EnsureEventSystem();" in canvas_branch
        # ... and nowhere else in the script body
        assert script.count("EnsureEventSystem();") == 1

    def test_canvas_script_reports_event_system_in_result(self, ui_tools):
        script = _ui_canvas_script(ui_tools)
        assert 'BoolField("has_event_system", HasEventSystem())' in script
        # HasEventSystem() memakai lookup scene aktif yang sama (bukan Resources)
        has = script.split("private static bool HasEventSystem()")[1].split("}")[0]
        assert "FindEventSystemInScene() != null" in has


# ===========================================================================
# 2) scene_* templates -> FindDeep (recursive) instead of GameObject.Find
# ===========================================================================
class TestSceneTemplatesUseFindDeep:
    def test_find_deep_helper_is_shared(self, scene_tools):
        block = scene_tools._find_deep_cs()
        # recursive overload, same shape as components_tools.py
        assert "private static GameObject FindDeep(GameObject root, string name)" in block
        # scene-root overload that walks every root GameObject
        assert "private static GameObject FindDeep(string name)" in block
        assert "GetRootGameObjects()" in block

    @pytest.mark.parametrize(
        "builder,args",
        [
            ("_build_attach_script", ("r.json", "Assets/Scenes/S.unity", "Player", "PlayerMove", {})),
            ("_build_detach_script", ("r.json", "Assets/Scenes/S.unity", "Player", "PlayerMove")),
            (
                "_build_create_script",
                (
                    "r.json",
                    "Assets/Scenes/S.unity",
                    "Player",
                    "Empty",
                    (0.0, 0.0, 0.0),
                    (0.0, 0.0, 0.0),
                    (1.0, 1.0, 1.0),
                    "",
                ),
            ),
            (
                "_build_move_script",
                (
                    "r.json",
                    "Assets/Scenes/S.unity",
                    "Player",
                    (0.0, 0.0, 0.0),
                    (0.0, 0.0, 0.0),
                    (1.0, 1.0, 1.0),
                    False,
                    False,
                ),
            ),
            ("_build_delete_script", ("r.json", "Assets/Scenes/S.unity", "Player")),
            ("_build_set_parent_script", ("r.json", "Assets/Scenes/S.unity", "Player", "Vehicle")),
            ("_build_set_tag_script", ("r.json", "Assets/Scenes/S.unity", "Player", "Enemy")),
            (
                "_build_add_component_script",
                ("r.json", "Assets/Scenes/S.unity", "Player", "Rigidbody"),
            ),
        ],
    )
    def test_every_scene_template_uses_find_deep(self, scene_tools, builder, args):
        script = getattr(scene_tools, builder)(*args)
        assert script, f"{builder} rendered an empty script"
        # the helper is embedded and used for the lookup
        assert "private static GameObject FindDeep(GameObject root, string name)" in script
        assert "FindDeep(ObjectName)" in script
        # GameObject.Find only finds ROOT objects — it must be gone
        assert "GameObject.Find(" not in script, f"{builder} still uses GameObject.Find"
        # no unresolved placeholder left behind
        assert "__FIND_DEEP__" not in script

    def test_create_template_finds_deep_parent_and_duplicate(self, scene_tools):
        script = scene_tools._build_create_script(
            "r.json",
            "Assets/Scenes/S.unity",
            "Player",
            "Empty",
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0),
            (1.0, 1.0, 1.0),
            "HUD_Panel",
        )
        # the parent lookup (a child of a Canvas in real scenes) is deep too
        assert "parentGo = FindDeep(ParentName);" in script
        # and so is the ALREADY_EXISTS duplicate check
        assert "if (FindDeep(ObjectName) != null)" in script

    def test_set_parent_template_finds_both_sides_deep(self, scene_tools):
        script = scene_tools._build_set_parent_script(
            "r.json", "Assets/Scenes/S.unity", "Button", "HUD_Panel"
        )
        assert "GameObject go = FindDeep(ObjectName);" in script
        assert "GameObject parent = FindDeep(ParentName);" in script

    def test_components_tools_find_deep_shape_is_preserved(self):
        # the reference implementation the helper was copied from must stay
        source = (EXT_DIR / "tools" / "components_tools.py").read_text(
            encoding="utf-8"
        )
        assert (
            "private static GameObject FindDeep(GameObject root, string name)"
            in source
        )
        assert "if (root.name == name) { return root; }" in source


# ===========================================================================
# 3) audio_set_clip -> AudioListener ensured on Main Camera
# ===========================================================================
class TestAudioSetClipListener:
    def test_script_ensures_listener_on_main_camera(self, remaining_tools):
        script = remaining_tools._build_audio_set_clip_script(
            "r.json", "Assets/Scenes/S.unity", "Speaker", "Assets/Audio/Musik.wav", True, 0.8
        )
        assert script, "audio script was never rendered"
        # guard: any existing AudioListener anywhere in the scene is enough
        assert (
            "UnityEngine.Object.FindObjectOfType(typeof(AudioListener)) == null"
            in script
        )
        # when missing, the listener lands on the Main Camera
        assert 'GameObject.Find("Main Camera")' in script
        assert "host.AddComponent<AudioListener>();" in script
        # never duplicated on a host that already has one
        assert "if (host.GetComponent<AudioListener>() == null)" in script

    def test_listener_is_added_before_the_scene_is_saved(self, remaining_tools):
        script = remaining_tools._build_audio_set_clip_script(
            "r.json", "Assets/Scenes/S.unity", "Speaker", "Assets/Audio/Musik.wav", False, 0.35
        )
        assert script.index("AudioListener") < script.index(
            "EditorSceneManager.SaveScene(scene)"
        )

    def test_script_reports_listener_added(self, remaining_tools):
        script = remaining_tools._build_audio_set_clip_script(
            "r.json", "Assets/Scenes/S.unity", "Speaker", "Assets/Audio/Musik.wav", True, 0.8
        )
        assert 'BoolField("listener_added", listenerAdded)' in script

    def test_fallback_camera_host_when_main_camera_missing(self, remaining_tools):
        script = remaining_tools._build_audio_set_clip_script(
            "r.json", "Assets/Scenes/S.unity", "Speaker", "Assets/Audio/Musik.wav", True, 0.8
        )
        # another camera is used when there is no "Main Camera" object
        assert "FindObjectOfType(typeof(Camera)) as Camera" in script
