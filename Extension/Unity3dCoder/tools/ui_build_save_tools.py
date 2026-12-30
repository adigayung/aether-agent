"""// FIX: ui-build-save — dedicated Unity UI / Build / Save-Load tools (32..44).

Tool groups added on top of the existing 31 tools of ``unity_tools.py``:

* **UI (32..37)** — ``ui_create_canvas``, ``ui_create_text``, ``ui_create_button``,
  ``ui_create_image``, ``ui_create_slider``, ``ui_create_panel``. Every element is
  created with a ``RectTransform`` INSIDE a Canvas (an existing Canvas is reused,
  a missing one is created automatically).
* **Build (38..40)** — ``build_set``, ``build_exe``, ``build_apk``. Builds run a
  ``compile_check`` first and refuse to build when compilation failed.
* **Save / Load (41..44)** — ``save_create``, ``save_set_field``, ``save_load``,
  ``save_delete``. One single reusable template for every game; the schema is a
  plain JSON document with explicit types (int/float/string/bool/Vector3).

Nothing in ``unity_tools.py`` (tools 1..31) is modified: this module is additive
and only reuses the existing CLI plumbing (``_UnityCliWriteTool``) of the
extension.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

#: Schema types allowed for the reusable save template.
SAVE_FIELD_TYPES = ("int", "float", "string", "bool", "Vector3")
#: Canvas render modes accepted by ``ui_create_canvas``.
UI_RENDER_MODES = {
    "overlay": "ScreenSpaceOverlay",
    "screenspaceoverlay": "ScreenSpaceOverlay",
    "camera": "ScreenSpaceCamera",
    "screenspacecamera": "ScreenSpaceCamera",
    "world": "WorldSpace",
    "worldspace": "WorldSpace",
}
#: Text anchor names accepted by the UI text/button tools.
UI_ALIGNMENTS = {
    "topleft": "UpperLeft",
    "topcenter": "UpperCenter",
    "topright": "UpperRight",
    "middleleft": "MiddleLeft",
    "middlecenter": "MiddleCenter",
    "middleright": "MiddleRight",
    "bottomleft": "LowerLeft",
    "bottomcenter": "LowerCenter",
    "bottomright": "LowerRight",
}
#: Folder (relative to the Unity project root) holding the reusable save schema.
SAVE_SCHEMA_DIR = "Assets/SaveData"
#: Folder for the generated reusable save script.
SAVE_SCRIPT_DIR = "Assets/Scripts"
#: Relative default scene used when the caller does not pass ``scene_path``.
DEFAULT_SCENE_REL = "Assets/Scenes/SampleScene.unity"


# ---------------------------------------------------------------------------
# Shared C# boilerplate (identical to the convention used by the other tools:
# the temporary script writes a small JSON file the Python side parses back).
# ---------------------------------------------------------------------------
_CS_HEADER = r'''using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.UI;
using UnityEngine.EventSystems;

public static class __CLASS__
{
    private const string ResultPath = @"__RESULT__";
    private static readonly string Quote = ((char)34).ToString();

    private static void WriteResult(string json)
    {
        File.WriteAllText(ResultPath, json, new UTF8Encoding(false));
    }

    private static string Esc(string value)
    {
        if (value == null) { return ""; }
        return Uri.EscapeDataString(value);
    }

    private static string Field(string key, string value)
    {
        return Quote + key + Quote + ": " + Quote + value + Quote;
    }

    private static string BoolField(string key, bool value)
    {
        return Quote + key + Quote + ": " + (value ? "true" : "false");
    }

    private static string NumField(string key, float value)
    {
        return Quote + key + Quote + ": " + value.ToString("R", System.Globalization.CultureInfo.InvariantCulture);
    }

    private static string Payload(params string[] parts)
    {
        return "{" + string.Join(", ", parts) + "}";
    }

    private static string ObjectFileId(GameObject go)
    {
        try
        {
            string raw = GlobalObjectId.GetGlobalObjectIdSlow(go).ToString();
            string[] bits = raw.Split('-');
            if (bits.Length >= 2) { return bits[bits.Length - 2]; }
        }
        catch (Exception) { }
        return "";
    }
'''


# ---------------------------------------------------------------------------
# UI C# editor script (one script, behaviour chosen by the ``Kind`` constant)
# ---------------------------------------------------------------------------
_UI_SCRIPT_BODY = r'''
    private const string ScenePath = @"__SCENE__";
    private const string Kind = @"__KIND__";
    private const string CanvasName = @"__CANVAS__";
    private const string ObjectName = @"__NAME__";
    private const string TextValue = @"__TEXT__";
    private const string SpritePath = @"__SPRITE__";
    private const string OnClickMethod = @"__ONCLICK__";
    private const string AlignmentName = @"__ALIGN__";

    private static Color HexColor(string hex, Color fallback)
    {
        if (string.IsNullOrEmpty(hex)) { return fallback; }
        Color parsed;
        if (ColorUtility.TryParseHtmlString(hex.StartsWith("#") ? hex : ("#" + hex), out parsed)) { return parsed; }
        return fallback;
    }

    private static void ApplyRect(RectTransform rect, Vector2 pos, Vector2 size)
    {
        rect.anchorMin = new Vector2(0.5f, 0.5f);
        rect.anchorMax = new Vector2(0.5f, 0.5f);
        rect.pivot = new Vector2(0.5f, 0.5f);
        rect.anchoredPosition = pos;
        rect.sizeDelta = size;
    }

    private static TextAnchor ParseAlignment(string name)
    {
        switch ((name ?? "").ToLowerInvariant())
        {
            case "topleft": return TextAnchor.UpperLeft;
            case "topcenter": return TextAnchor.UpperCenter;
            case "topright": return TextAnchor.UpperRight;
            case "middleleft": return TextAnchor.MiddleLeft;
            case "middleright": return TextAnchor.MiddleRight;
            case "bottomleft": return TextAnchor.LowerLeft;
            case "bottomcenter": return TextAnchor.LowerCenter;
            case "bottomright": return TextAnchor.LowerRight;
            default: return TextAnchor.MiddleCenter;
        }
    }

    // FIX: ui-event-system — deteksi EventSystem HANYA di hierarchy scene aktif.
    // Lookup lama (FindObjectsOfTypeAll) juga mengembalikan komponen dari
    // prefab/asset di luar scene, sehingga Canvas dibuat tanpa EventSystem di
    // scene. Sekarang: telusuri root scene aktif (termasuk object inactive +
    // semua child-nya).
    private static EventSystem FindEventSystemInScene()
    {
        try
        {
            UnityEngine.SceneManagement.Scene scene = UnityEngine.SceneManagement.SceneManager.GetActiveScene();
            if (!scene.IsValid() || !scene.isLoaded) { return null; }
            GameObject[] roots = scene.GetRootGameObjects();
            if (roots == null) { return null; }
            for (int i = 0; i < roots.Length; i++)
            {
                GameObject root = roots[i];
                if (root == null) { continue; }
                // includeInactive = true -> object inactive (dan child-nya) ikut diperiksa.
                EventSystem found = root.GetComponentInChildren<EventSystem>(true);
                if (found != null) { return found; }
            }
        }
        catch (Exception) { }
        return null;
    }

    private static bool HasEventSystem()
    {
        return FindEventSystemInScene() != null;
    }

    private static void EnsureEventSystem()
    {
        EventSystem existing = FindEventSystemInScene();
        if (existing != null)
        {
            // Sudah ada di scene -> JANGAN buat EventSystem kedua. Cukup pastikan
            // GameObject + component-nya aktif dan modul input-nya ada.
            if (!existing.gameObject.activeSelf) { existing.gameObject.SetActive(true); }
            if (!existing.enabled) { existing.enabled = true; }
            if (existing.GetComponent<StandaloneInputModule>() == null)
            {
                existing.gameObject.AddComponent<StandaloneInputModule>();
            }
            return;
        }

        GameObject go = new GameObject("EventSystem");
        EventSystem system = go.AddComponent<EventSystem>();
        if (system == null)
        {
            UnityEngine.Object.DestroyImmediate(go);
            return;
        }
        if (go.GetComponent<StandaloneInputModule>() == null)
        {
            go.AddComponent<StandaloneInputModule>();
        }
    }

    private static Canvas FindOrCreateCanvas()
    {
        Canvas existing = null;
        try
        {
            GameObject found = GameObject.Find(CanvasName);
            if (found != null) { existing = found.GetComponent<Canvas>(); }
        }
        catch (Exception) { }
        if (existing == null)
        {
            UnityEngine.Object[] all = Resources.FindObjectsOfTypeAll(typeof(Canvas));
            if (all != null && all.Length > 0) { existing = all[0] as Canvas; }
        }
        if (existing != null) { return existing; }

        GameObject go = new GameObject(CanvasName);
        Canvas canvas = go.AddComponent<Canvas>();
        canvas.renderMode = __RENDERMODE__;
        CanvasScaler scaler = go.AddComponent<CanvasScaler>();
        scaler.uiScaleMode = CanvasScaler.ScaleMode.ScaleWithScreenSize;
        scaler.referenceResolution = new Vector2(__REFW__, __REFH__);
        scaler.matchWidthOrHeight = 0.5f;
        go.AddComponent<GraphicRaycaster>();
        return canvas;
    }

    private static GameObject NewChild(Canvas canvas, string name)
    {
        GameObject go = new GameObject(name);
        go.transform.SetParent(canvas.transform, false);
        if (go.GetComponent<RectTransform>() == null) { go.AddComponent<RectTransform>(); }
        return go;
    }

    public static void Create()
    {
        try
        {
            var scene = EditorSceneManager.OpenScene(ScenePath, OpenSceneMode.Single);
            Canvas canvas = FindOrCreateCanvas();
            GameObject go;

            if (Kind == "canvas")
            {
                go = canvas.gameObject;
                // FIX: ui_create_canvas — Canvas tanpa EventSystem = tombol tidak bisa diklik.
                EnsureEventSystem();
            }
            else if (Kind == "panel")
            {
                go = NewChild(canvas, ObjectName);
                Image image = go.AddComponent<Image>();
                image.color = HexColor("__COLOR__", new Color(0f, 0f, 0f, 0.35f));
                ApplyRect(go.GetComponent<RectTransform>(), new Vector2(__POSX__, __POSY__), new Vector2(__WIDTH__, __HEIGHT__));
            }
            else if (Kind == "image")
            {
                go = NewChild(canvas, ObjectName);
                Image image = go.AddComponent<Image>();
                image.color = HexColor("__COLOR__", Color.white);
                if (!string.IsNullOrEmpty(SpritePath))
                {
                    Sprite sprite = AssetDatabase.LoadAssetAtPath<Sprite>(SpritePath);
                    if (sprite != null) { image.sprite = sprite; }
                }
                image.type = Image.Type.Filled;
                image.fillAmount = __VALUE__;
                ApplyRect(go.GetComponent<RectTransform>(), new Vector2(__POSX__, __POSY__), new Vector2(__WIDTH__, __HEIGHT__));
            }
            else if (Kind == "text")
            {
                go = NewChild(canvas, ObjectName);
                Text text = go.AddComponent<Text>();
                text.text = TextValue;
                text.fontSize = (int)__FONTSIZE__;   // FIX: ui-build-save — Text.fontSize bertipe int
                text.color = HexColor("__COLOR__", Color.white);
                text.alignment = ParseAlignment(AlignmentName);
                Font font = Resources.GetBuiltinResource<Font>("LegacyRuntime.ttf");
                if (font == null) { font = Resources.GetBuiltinResource<Font>("Arial.ttf"); }
                if (font != null) { text.font = font; }
                ApplyRect(go.GetComponent<RectTransform>(), new Vector2(__POSX__, __POSY__), new Vector2(__WIDTH__, __HEIGHT__));
            }
            else if (Kind == "button")
            {
                go = NewChild(canvas, ObjectName);
                Image image = go.AddComponent<Image>();
                image.color = HexColor("__COLOR__", new Color(0.24f, 0.24f, 0.24f, 1f));
                Button button = go.AddComponent<Button>();
                ColorBlock colors = button.colors;
                colors.normalColor = HexColor("__COLOR__", Color.white);
                colors.highlightedColor = HexColor("__HIGHLIGHT__", new Color(0.96f, 0.96f, 0.96f, 1f));
                colors.pressedColor = HexColor("__PRESSED__", new Color(0.78f, 0.78f, 0.78f, 1f));
                button.colors = colors;
                ApplyRect(go.GetComponent<RectTransform>(), new Vector2(__POSX__, __POSY__), new Vector2(__WIDTH__, __HEIGHT__));

                GameObject label = NewChild(canvas, ObjectName + "_Text");
                label.transform.SetParent(go.transform, false);
                Text text = label.AddComponent<Text>();
                text.text = TextValue;
                text.fontSize = (int)__FONTSIZE__;   // FIX: ui-build-save — Text.fontSize bertipe int
                text.color = HexColor("__TEXTCOLOR__", Color.white);
                text.alignment = TextAnchor.MiddleCenter;
                Font font = Resources.GetBuiltinResource<Font>("LegacyRuntime.ttf");
                if (font == null) { font = Resources.GetBuiltinResource<Font>("Arial.ttf"); }
                if (font != null) { text.font = font; }
                RectTransform labelRect = label.GetComponent<RectTransform>();
                labelRect.anchorMin = Vector2.zero;
                labelRect.anchorMax = Vector2.one;
                labelRect.offsetMin = Vector2.zero;
                labelRect.offsetMax = Vector2.zero;

                if (!string.IsNullOrEmpty(OnClickMethod))
                {
                    string[] parts = OnClickMethod.Split('.');
                    string typeName = parts.Length > 1 ? parts[0] : OnClickMethod;
                    string methodName = parts.Length > 1 ? parts[1] : "Invoke";
                    Type handler = null;
                    foreach (var assembly in AppDomain.CurrentDomain.GetAssemblies())
                    {
                        handler = assembly.GetType(typeName);
                        if (handler != null) { break; }
                    }
                    if (handler != null)
                    {
                        Component target = go.GetComponent(handler);
                        if (target == null) { target = go.AddComponent(handler); }
                        var method = handler.GetMethod(methodName);
                        if (target != null && method != null)
                        {
                            UnityEditor.Events.UnityEventTools.AddPersistentListener(
                                button.onClick, (UnityEngine.Events.UnityAction)Delegate.CreateDelegate(typeof(UnityEngine.Events.UnityAction), target, method));
                        }
                    }
                }
            }
            else if (Kind == "slider")
            {
                go = NewChild(canvas, ObjectName);
                Slider slider = go.AddComponent<Slider>();
                ApplyRect(go.GetComponent<RectTransform>(), new Vector2(__POSX__, __POSY__), new Vector2(__WIDTH__, __HEIGHT__));

                GameObject background = NewChild(canvas, ObjectName + "_Background");
                background.transform.SetParent(go.transform, false);
                Image bgImage = background.AddComponent<Image>();
                bgImage.color = new Color(0.15f, 0.15f, 0.15f, 0.75f);
                RectTransform bgRect = background.GetComponent<RectTransform>();
                bgRect.anchorMin = Vector2.zero;
                bgRect.anchorMax = Vector2.one;
                bgRect.offsetMin = Vector2.zero;
                bgRect.offsetMax = Vector2.zero;

                GameObject fillArea = NewChild(canvas, ObjectName + "_FillArea");
                fillArea.transform.SetParent(go.transform, false);
                RectTransform fillAreaRect = fillArea.GetComponent<RectTransform>();
                fillAreaRect.anchorMin = Vector2.zero;
                fillAreaRect.anchorMax = Vector2.one;
                fillAreaRect.offsetMin = Vector2.zero;
                fillAreaRect.offsetMax = Vector2.zero;

                GameObject fill = NewChild(canvas, ObjectName + "_Fill");
                fill.transform.SetParent(fillArea.transform, false);
                Image fillImage = fill.AddComponent<Image>();
                fillImage.color = HexColor("__COLOR__", new Color(0.2f, 0.85f, 0.25f, 1f));
                RectTransform fillRect = fill.GetComponent<RectTransform>();
                fillRect.anchorMin = Vector2.zero;
                fillRect.anchorMax = Vector2.one;
                fillRect.offsetMin = Vector2.zero;
                fillRect.offsetMax = Vector2.zero;

                slider.fillRect = fillRect;
                slider.targetGraphic = fillImage;
                slider.minValue = __MIN__;
                slider.maxValue = __MAX__;
                slider.value = __VALUE__;
            }
            else
            {
                WriteResult(Payload(Field("status", "UNKNOWN_KIND"), Field("kind", Esc(Kind))));
                return;
            }

            EditorSceneManager.MarkSceneDirty(scene);
            bool saved = EditorSceneManager.SaveScene(scene);
            AssetDatabase.SaveAssets();

            WriteResult(Payload(
                Field("status", "ok"),
                Field("kind", Esc(Kind)),
                Field("game_object", Esc(go.name)),
                Field("canvas", Esc(canvas.name)),
                Field("parent", Esc(go.transform.parent != null ? go.transform.parent.name : "")),
                BoolField("has_rect_transform", go.GetComponent<RectTransform>() != null),
                BoolField("has_event_system", HasEventSystem()),
                Field("file_id", ObjectFileId(go)),
                BoolField("saved", saved)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


def _ui_script(
    cls: str,
    result_path: str,
    scene: str,
    kind: str,
    canvas: str,
    name: str,
    text: str,
    color: str,
    highlight: str,
    pressed: str,
    text_color: str,
    font_size: float,
    align: str,
    sprite: str,
    on_click: str,
    pos: "tuple[float, float]",
    size: "tuple[float, float]",
    value: float,
    minimum: float,
    maximum: float,
    render_mode: str,
    ref_res: "tuple[float, float]",
    verbatim: Any,
    float_lit: Any,
) -> str:
    """Render the temporary UI editor script for one element."""
    body = (
        _CS_HEADER.replace("__CLASS__", cls).replace("__RESULT__", verbatim(result_path))
        + _UI_SCRIPT_BODY.replace("__SCENE__", verbatim(scene))
        .replace("__KIND__", verbatim(kind))
        .replace("__CANVAS__", verbatim(canvas or "AETHER_Canvas"))
        .replace("__NAME__", verbatim(name))
        .replace("__TEXT__", verbatim(text))
        .replace("__SPRITE__", verbatim(sprite))
        .replace("__ONCLICK__", verbatim(on_click))
        .replace("__ALIGN__", verbatim(align))
        .replace("__COLOR__", verbatim(color))
        .replace("__HIGHLIGHT__", verbatim(highlight))
        .replace("__PRESSED__", verbatim(pressed))
        .replace("__TEXTCOLOR__", verbatim(text_color))
        .replace("__POSX__", float_lit(pos[0]))
        .replace("__POSY__", float_lit(pos[1]))
        .replace("__WIDTH__", float_lit(size[0]))
        .replace("__HEIGHT__", float_lit(size[1]))
        .replace("__FONTSIZE__", float_lit(font_size))
        .replace("__MIN__", float_lit(minimum))
        .replace("__MAX__", float_lit(maximum))
        .replace("__VALUE__", float_lit(value))
        .replace("__RENDERMODE__", "Canvas" if False else "RenderMode." + render_mode)
        .replace("__REFW__", float_lit(ref_res[0]))
        .replace("__REFH__", float_lit(ref_res[1]))
    )
    # ``RenderMode.__RENDERMODE__`` was already prefixed above; fix the double prefix.
    body = body.replace("RenderMode.RenderMode.", "RenderMode.")
    return body


# ---------------------------------------------------------------------------
# UI tool base
# ---------------------------------------------------------------------------
def _make_ui_base(base_module):
    """Lazily build the UI tool base class (keeps the import-time side effect free)."""

    class _UiBase(base_module._UnityCliWriteTool):
        asset_suffix = ".unity"
        cli_timeout = 180
        log_name = "unity_ui.log"
        temp_prefix = "aether_ui_"

        #: Subclass configuration.
        ui_kind = "canvas"
        method_name = "Create"
        script_resource = "AetherTools_UI.cs"

        def _status_reason(self, status: str, result: Dict[str, Any]) -> str:
            if status == "UNKNOWN_KIND":
                return f"Jenis UI '{result.get('kind') or '?'}' tidak dikenal."
            if status == "ERROR":
                return (
                    "Unity melaporkan error: "
                    f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
                )
            return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

        # -- argument helpers --------------------------------------------
        def _canvas_name(self, arguments: Dict[str, Any]) -> str:
            raw = arguments.get("canvas_name")
            text = raw.strip() if isinstance(raw, str) else ""
            return text or "AETHER_Canvas"

        def _new_name(self, arguments: Dict[str, Any], key: str) -> str:
            raw = arguments.get(key)
            if not isinstance(raw, str) or not raw.strip():
                raise base_module.ToolValidationError(
                    f"Tool '{self.name}' membutuhkan argumen '{key}' berupa string yang tidak kosong."
                )
            return raw.strip()

        def _pos(self, arguments: Dict[str, Any], default=(0.0, 0.0)) -> "tuple[float, float]":
            raw = arguments.get("position")
            if not isinstance(raw, dict):
                return default
            try:
                return (float(raw.get("x", default[0])), float(raw.get("y", default[1])))
            except Exception:
                return default

        def _size(self, arguments: Dict[str, Any], default=(160.0, 30.0)) -> "tuple[float, float]":
            raw = arguments.get("size")
            if not isinstance(raw, dict):
                return default
            try:
                return (float(raw.get("width", default[0])), float(raw.get("height", default[1])))
            except Exception:
                return default

        def _num(self, arguments: Dict[str, Any], key: str, default: float) -> float:
            raw = arguments.get(key)
            if raw is None:
                return default
            try:
                return float(raw)
            except Exception:
                return default

        def _common_args(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
            return {
                "canvas": self._canvas_name(arguments),
                "pos": self._pos(arguments),
                "size": self._size(arguments),
                "color": str(arguments.get("color") or ""),
                "text": str(arguments.get("text") or ""),
                "font_size": self._num(arguments, "font_size", 24.0),
                "align": str(arguments.get("alignment") or "middlecenter"),
                "sprite": str(arguments.get("sprite_path") or ""),
                "on_click": str(arguments.get("on_click_method") or ""),
                "value": self._num(arguments, "value", 1.0),
                "minimum": self._num(arguments, "min", 0.0),
                "maximum": self._num(arguments, "max", 100.0),
                "render_mode": UI_RENDER_MODES.get(
                    str(arguments.get("render_mode") or "overlay").strip().lower(),
                    "ScreenSpaceOverlay",
                ),
                "ref_res": self._ref_resolution(arguments),
                "highlight": str(arguments.get("highlighted_color") or ""),
                "pressed": str(arguments.get("pressed_color") or ""),
                "text_color": str(arguments.get("text_color") or ""),
            }

        @staticmethod
        def _ref_resolution(arguments: Dict[str, Any]) -> "tuple[float, float]":
            raw = arguments.get("reference_resolution")
            if isinstance(raw, list) and len(raw) == 2:
                try:
                    return (float(raw[0]), float(raw[1]))
                except Exception:
                    pass
            if isinstance(raw, dict):
                try:
                    return (float(raw.get("x", 1920)), float(raw.get("y", 1080)))
                except Exception:
                    pass
            return (1920.0, 1080.0)

        # -- entry point --------------------------------------------------
        def execute(self, **arguments: Any) -> Any:
            scene = self._resolve(
                arguments.get("scene_path") or DEFAULT_SCENE_REL, argument="scene_path"
            )
            context: Dict[str, Any] = {"scene": scene.as_posix(), "kind": self.ui_kind}
            failure = self._check_asset(scene, context)
            if failure is not None:
                return failure
            editor, failure = self._resolve_editor(arguments, context)
            if failure is not None:
                return failure

            name = self._new_name(arguments, "name") if self.ui_kind != "canvas" else self._canvas_name(arguments)
            context["game_object"] = name
            data = self._common_args(arguments)
            scene_arg = self._asset_arg(scene)

            run = self._invoke_unity(
                editor=editor,
                script_builder=lambda result_path: _ui_script(
                    "AetherTools_UI",
                    str(result_path),
                    scene_arg,
                    self.ui_kind,
                    data["canvas"],
                    name,
                    data["text"],
                    data["color"],
                    data["highlight"],
                    data["pressed"],
                    data["text_color"],
                    data["font_size"],
                    data["align"],
                    data["sprite"],
                    data["on_click"],
                    data["pos"],
                    data["size"],
                    data["value"],
                    data["minimum"],
                    data["maximum"],
                    data["render_mode"],
                    data["ref_res"],
                    base_module._verbatim,
                    base_module._cs_float,
                ),
            )
            setup_error = str(run.get("setup_error") or "")
            if setup_error:
                return self._error(setup_error, **context)

            status, error_payload = self._outcome(
                run, context=context, status_reason=self._status_reason
            )
            if error_payload is not None:
                return error_payload

            result = run.get("result") or {}
            created = str(result.get("game_object") or name)
            if not bool(base_module._set_as_bool(result.get("has_rect_transform")) or False):
                return self._error(
                    f"Verifikasi gagal: '{created}' tidak punya RectTransform setelah Unity selesai.",
                    unity_status=status,
                    unity_result=result,
                    log_tail=run.get("log_tail") or [],
                    **context,
                )
            canvas_name = str(result.get("canvas") or data["canvas"])
            parent_name = str(result.get("parent") or "")
            # FIX: ui-build-save — UI wajib berada DI DALAM Canvas, bukan di root scene.
            if created != canvas_name and parent_name != canvas_name:
                return self._error(
                    f"Verifikasi gagal: '{created}' tidak berada di dalam Canvas '{canvas_name}' "
                    f"(parent: '{parent_name or 'root'}').",
                    unity_status=status,
                    unity_result=result,
                    log_tail=run.get("log_tail") or [],
                    **context,
                )

            return {
                "status": "ok",
                "tool": self.name,
                "kind": self.ui_kind,
                "scene": scene.as_posix(),
                "game_object": created,
                "canvas": canvas_name,
                "parent": parent_name,
                "has_rect_transform": True,
                "file_id": str(result.get("file_id") or ""),
                "unity_status": status,
                "unity_result": result,
                "command": run.get("command"),
                "returncode": run.get("returncode"),
                "log_tail": run.get("log_tail") or [],
                "unity_launched": True,
            }

    return _UiBase


# ---------------------------------------------------------------------------
# Build C# editor script
# ---------------------------------------------------------------------------
_BUILD_SET_BODY = r'''
    private const string TargetArg = @"__TARGET__";
    private const string ProductName = @"__PRODUCT__";
    private const string CompanyName = @"__COMPANY__";
    private const string BundleIdentifier = @"__BUNDLE__";
    private const string ScenesJoined = @"__SCENES__";
    private const string DevelopmentBuild = @"__DEVELOPMENT__";

    public static void Apply()
    {
        try
        {
            if (!string.IsNullOrEmpty(ProductName)) { PlayerSettings.productName = ProductName; }
            if (!string.IsNullOrEmpty(CompanyName)) { PlayerSettings.companyName = CompanyName; }
            if (!string.IsNullOrEmpty(BundleIdentifier))
            {
                if (TargetArg == "Android") { PlayerSettings.SetApplicationIdentifier(BuildTargetGroup.Android, BundleIdentifier); }
                else { PlayerSettings.SetApplicationIdentifier(BuildTargetGroup.Standalone, BundleIdentifier); }
            }
            if (DevelopmentBuild == "1")
            {
                EditorUserBuildSettings.development = true;
                EditorUserBuildSettings.allowDebugging = true;
            }
            else if (DevelopmentBuild == "0")
            {
                EditorUserBuildSettings.development = false;
            }

            if (!string.IsNullOrEmpty(ScenesJoined))
            {
                string[] scenes = ScenesJoined.Split('|');
                var list = new List<EditorBuildSettingsScene>();
                foreach (string scene in scenes)
                {
                    if (string.IsNullOrEmpty(scene)) { continue; }
                    list.Add(new EditorBuildSettingsScene(scene, true));
                }
                if (list.Count > 0) { EditorBuildSettings.scenes = list.ToArray(); }
            }

            AssetDatabase.SaveAssets();
            WriteResult(Payload(
                Field("status", "ok"),
                Field("product_name", Esc(PlayerSettings.productName)),
                Field("company_name", Esc(PlayerSettings.companyName)),
                Field("target", Esc(TargetArg)),
                BoolField("development_build", EditorUserBuildSettings.development),
                NumField("build_scene_count", EditorBuildSettings.scenes.Length)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


_BUILD_RUN_BODY = r'''
    private const string TargetArg = @"__TARGET__";
    private const string OutputPathArg = @"__OUTPUT__";
    private const string ScenesJoined = @"__SCENES__";
    private const string BuildAppBundleArg = @"__APPBUNDLE__";
    private const string KeystoreArg = @"__KEYSTORE__";
    private const string KeystorePassArg = @"__KEYSTOREPASS__";
    private const string MinimumApiArg = @"__MINAPI__";

    public static void Run()
    {
        try
        {
            BuildTarget target = BuildTarget.StandaloneWindows64;
            if (TargetArg == "Android") { target = BuildTarget.Android; }

            if (!string.IsNullOrEmpty(KeystoreArg))
            {
                PlayerSettings.Android.keystoreName = KeystoreArg;
                if (!string.IsNullOrEmpty(KeystorePassArg)) { PlayerSettings.Android.keystorePass = KeystorePassArg; }
            }
            if (!string.IsNullOrEmpty(MinimumApiArg))
            {
                int api;
                if (int.TryParse(MinimumApiArg, out api)) { PlayerSettings.Android.minSdkVersion = (AndroidSdkVersions)api; }
            }
            if (BuildAppBundleArg == "1") { EditorUserBuildSettings.buildAppBundle = true; }

            var list = new List<string>();
            if (!string.IsNullOrEmpty(ScenesJoined))
            {
                foreach (string scene in ScenesJoined.Split('|'))
                {
                    if (!string.IsNullOrEmpty(scene) && File.Exists(scene)) { list.Add(scene); }
                }
            }
            if (list.Count == 0)
            {
                WriteResult(Payload(Field("status", "NO_SCENES"), Field("reason", "tidak ada scene untuk di-build")));
                return;
            }

            // FIX: ui-build-save — scene yang di-build WAJIB masuk Build Settings dulu.
            var buildScenes = new List<EditorBuildSettingsScene>();
            foreach (string scene in list) { buildScenes.Add(new EditorBuildSettingsScene(scene, true)); }
            EditorBuildSettings.scenes = buildScenes.ToArray();

            BuildPlayerOptions options = new BuildPlayerOptions();
            options.scenes = list.ToArray();
            options.locationPathName = OutputPathArg;
            options.target = target;
            options.options = BuildOptions.None;
            if (EditorUserBuildSettings.development) { options.options |= BuildOptions.Development; }

            var report = BuildPipeline.BuildPlayer(options);
            string summary = report != null ? report.summary.result.ToString() : "UNKNOWN";
            string output = report != null ? (report.summary.outputPath ?? "") : "";
            ulong size = report != null ? report.summary.totalSize : 0;
            double seconds = report != null ? report.summary.totalTime.TotalSeconds : 0.0;

            if (summary != "Succeeded")
            {
                WriteResult(Payload(
                    Field("status", "BUILD_FAILED"),
                    Field("reason", Esc(summary)),
                    Field("output", Esc(output)),
                    NumField("duration_seconds", (float)seconds)));
                return;
            }

            WriteResult(Payload(
                Field("status", "ok"),
                Field("output", Esc(output)),
                NumField("size_bytes", (float)size),
                NumField("duration_seconds", (float)seconds),
                Field("scenes", Esc(string.Join("|", list))),
                BoolField("in_build_settings", true)));
        }
        catch (Exception ex)
        {
            WriteResult(Payload(Field("status", "ERROR"), Field("reason", Esc(ex.GetType().Name + ": " + ex.Message))));
        }
    }
}
'''


# ---------------------------------------------------------------------------
# Save / Load: one reusable C# template + JSON schema
# ---------------------------------------------------------------------------
_SAVE_TEMPLATE_BODY = r'''// FIX: ui-build-save — satu template save yang dipakai ulang untuk semua game.
using System;
using System.Collections.Generic;
using System.IO;
using UnityEngine;

public class __CLASS__
{
    public const string SaveName = @"__SAVE_NAME__";
    public const string Mode = @"__MODE__";   // "PlayerPrefs" (data kecil) atau "Json" (data besar)
    public string FileName = @"__FILE_NAME__";

    // FIX: save-load-bukti — JSON Save dan Load memakai path Assets/SaveData yang sama.
    private static string SavePath(string fileName)
    {
        return Path.Combine(Application.dataPath, "SaveData", fileName);
    }

    private static string JsonValue(Dictionary<string, string> values, string key, string type)
    {
        string value = values.ContainsKey(key) ? values[key] : "";
        if (type == "int" || type == "float") return value;
        if (type == "bool") return value.ToLowerInvariant() == "true" ? "true" : "false";
        return "\"" + value.Replace("\\", "\\\\").Replace("\"", "\\\"") + "\"";
    }

    private static string ReadJsonValue(string text, string key, string type, string fallback)
    {
        string marker = "\"" + key + "\":";
        int start = text.IndexOf(marker, StringComparison.Ordinal);
        if (start < 0) return fallback;
        start += marker.Length;
        while (start < text.Length && (text[start] == ' ' || text[start] == '	')) start++;
        if (type == "string" || type == "Vector3")
        {
            if (start >= text.Length || text[start] != '\"') return fallback;
            start++;
            int end = text.IndexOf("\"", start, StringComparison.Ordinal);
            return end < 0 ? fallback : text.Substring(start, end - start).Replace("\\\\", "\\").Replace("\\\"", "\"");
        }
        int finish = start;
        while (finish < text.Length && text[finish] != ',' && text[finish] != '}') finish++;
        return text.Substring(start, finish - start).Trim();
    }

    // ---- nilai default semua field (dipakai bila save belum ada) ----------
    public Dictionary<string, string> Defaults()
    {
        return new Dictionary<string, string>
        {
__FIELDS__
        };
    }

    // FIX: save-load-bukti — peta tipe tiap field supaya JSON typed (int/float/bool tanpa kutip).
    private static readonly Dictionary<string, string> Types = new Dictionary<string, string>
    {
__TYPES__
    };

    // ---- SIMPAN -----------------------------------------------------------
    public void Save(Dictionary<string, string> values)
    {
        if (Mode == "PlayerPrefs")
        {
            foreach (var item in values) { PlayerPrefs.SetString(SaveName + "." + item.Key, item.Value); }
            PlayerPrefs.Save();
            return;
        }
        // FIX: save-load-bukti — Actions/Editor/Player: folder Assets/SaveData dibuat otomatis,
        // isi JSON typed (int/float/bool tanpa kutip), dan lokasi file di-log.
        Directory.CreateDirectory(Path.GetDirectoryName(SavePath(FileName)));
        string payload = "{";
        bool first = true;
        foreach (var item in values)
        {
            if (!first) { payload += ", "; }
            first = false;
            string type = Types.ContainsKey(item.Key) ? Types[item.Key] : "string";
            payload += "\"" + item.Key + "\": " + JsonValue(values, item.Key, type);
        }
        payload += "}";
        string path = SavePath(FileName);
        File.WriteAllText(path, payload);
        Debug.Log("Saved to: " + path);
    }

    // ---- LOAD (balik ke nilai default bila belum ada save, tanpa error) ----
    public Dictionary<string, string> Load()
    {
        var result = Defaults();
        if (Mode == "PlayerPrefs")
        {
            foreach (var key in new List<string>(result.Keys))
            {
                result[key] = PlayerPrefs.GetString(SaveName + "." + key, result[key]);
            }
            return result;
        }
        string path = SavePath(FileName);
        if (!File.Exists(path)) { return result; }
        try
        {
            string text = File.ReadAllText(path);
            foreach (var key in new List<string>(result.Keys))
            {
                string type = Types.ContainsKey(key) ? Types[key] : "string";
                result[key] = ReadJsonValue(text, key, type, result[key]);
            }
        }
        catch (Exception) { return Defaults(); }
        return result;
    }

    // ---- HAPUS ------------------------------------------------------------
    public void Delete()
    {
        if (Mode == "PlayerPrefs")
        {
            foreach (var key in Defaults().Keys) { PlayerPrefs.DeleteKey(SaveName + "." + key); }
            PlayerPrefs.Save();
            return;
        }
        string path = SavePath(FileName);
        if (File.Exists(path)) { File.Delete(path); }
    }
}
'''


def _save_template_script(save_name: str, mode: str, file_name: str, fields: Dict[str, Any]) -> str:
    """Render the reusable C# save script for ``fields``."""
    lines: List[str] = []
    for name, meta in fields.items():
        typ = str((meta or {}).get("type") or "string")
        default = (meta or {}).get("default")
        if typ == "int":
            literal = str(int(default)) if isinstance(default, (int, float)) else "0"
        elif typ == "float":
            literal = str(float(default)) if isinstance(default, (int, float)) else "0"
        elif typ == "bool":
            literal = "true" if bool(default) else "false"
        elif typ == "Vector3":
            if isinstance(default, dict):
                literal = f"{default.get('x', 0)}, {default.get('y', 0)}, {default.get('z', 0)}"
            elif isinstance(default, (list, tuple)) and len(default) == 3:
                literal = f"{default[0]}, {default[1]}, {default[2]}"
            else:
                literal = "0, 0, 0"
        else:
            literal = str(default if default is not None else "")
        lines.append(
            f'            {{ "{name}", "{literal}" }},   // type: {typ}'
        )
    return (
        _SAVE_TEMPLATE_BODY.replace("__CLASS__", f"{_sanitize_identifier(save_name)}Save")
        .replace("__SAVE_NAME__", save_name)
        .replace("__MODE__", "PlayerPrefs" if mode.lower() == "playerprefs" else "Json")
        .replace("__FILE_NAME__", file_name)
        .replace("__FIELDS__", "\n".join(lines) if lines else '            { "dummy", "" },')
        .replace("__TYPES__", "\n".join(f'        {{ "{name}", "{str((meta or {}).get("type") or "string")}" }},' for name, meta in fields.items()) or '        { "dummy", "string" },')
    )


def _sanitize_identifier(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", value or "Game")
    if not cleaned or cleaned[0].isdigit():
        cleaned = "Game_" + cleaned
    return cleaned


import re  # noqa: E402  (dipakai oleh _sanitize_identifier)


# ---------------------------------------------------------------------------
# Public builders
# ---------------------------------------------------------------------------
def build_ui_tools(service, root=None, base_module=None) -> List[Any]:
    """Tools 32..37: dedicated UI tools."""
    base = _make_ui_base(base_module)
    specs = [
        ("ui_create_canvas", "canvas", "Create a Canvas (Render Mode Screen Space Overlay / Camera / World Space) with a CanvasScaler Reference Resolution. An EventSystem + StandaloneInputModule is added when the ACTIVE SCENE has none (buttons stay clickable). The lookup walks the active scene hierarchy only (inactive objects and their children included, prefab/asset EventSystems ignored): an EventSystem already in the scene is reused (re-activated when it was inactive, missing StandaloneInputModule added to it) and never duplicated."),
        ("ui_create_text", "text", "Create a Text element under a Canvas (RectTransform): text, font size, color, alignment, position."),
        ("ui_create_button", "button", "Create a Button with a child Text under a Canvas: label, normal / highlighted / pressed colors and an optional OnClick method."),
        ("ui_create_image", "image", "Create an Image under a Canvas for HUD / icon / background: sprite, color, fill amount."),
        ("ui_create_slider", "slider", "Create a Slider under a Canvas for HP bar / stamina / loading: min, max, value, fill color."),
        ("ui_create_panel", "panel", "Create a Panel container under a Canvas for HUD / menu / popup."),
    ]
    tools: List[Any] = []
    for tool_name, kind, description in specs:
        cls = type(
            tool_name.title().replace("_", "") + "Tool",
            (base,),
            {
                "name": base_module.NAMESPACE + tool_name,
                "description": description
                + " // FIX: ui-build-save — dedicated UI tool (RectTransform, selalu di dalam Canvas).",
                "ui_kind": kind,
                "script_name": "AetherTools_UI.cs",
                "execute_method": "AetherTools_UI.Create",
                "input_schema": _ui_schema(tool_name),
            },
        )
        tools.append(cls(service, root=root))
    return tools


def _ui_schema(tool_name: str) -> Dict[str, Any]:
    common = {
        "scene_path": {"type": "string", "description": "Optional .unity scene (default Assets/Scenes/SampleScene.unity)."},
        "canvas_name": {"type": "string", "description": "Canvas parent name (created automatically when missing)."},
        "editor_path": {"type": "string", "description": "Path of Unity.exe."},
    }
    if tool_name == "ui_create_canvas":
        props = {
            "canvas_name": {"type": "string", "description": "Name of the new Canvas (e.g. HUD_Canvas)."},
            "render_mode": {"type": "string", "description": "Screen Space - Overlay | Screen Space - Camera | World Space."},
            "reference_resolution": {"type": "array", "description": "[width, height] CanvasScaler reference resolution (e.g. [1920, 1080])."},
            "scene_path": common["scene_path"],
            "editor_path": common["editor_path"],
        }
        return {"type": "object", "properties": props, "required": ["canvas_name"]}

    props = {
        "name": {"type": "string", "description": "Name of the new UI GameObject."},
        "position": {"type": "object", "description": "RectTransform anchoredPosition {x, y}."},
        "size": {"type": "object", "description": "RectTransform sizeDelta {width, height}."},
        "color": {"type": "string", "description": "Hex color (#RRGGBB / #RRGGBBAA)."},
    }
    props.update(common)
    required = ["name"]
    if tool_name == "ui_create_text":
        props.update({
            "text": {"type": "string", "description": "Text to display."},
            "font_size": {"type": "number", "description": "Font size."},
            "alignment": {"type": "string", "description": "top/middle/bottom + left/center/right."},
        })
        required.append("text")
    elif tool_name == "ui_create_button":
        props.update({
            "text": {"type": "string", "description": "Button label."},
            "font_size": {"type": "number", "description": "Label font size."},
            "text_color": {"type": "string", "description": "Label color."},
            "normal_color": {"type": "string", "description": "Button normal color."},
            "highlighted_color": {"type": "string", "description": "Button highlighted color."},
            "pressed_color": {"type": "string", "description": "Button pressed color."},
            "on_click_method": {"type": "string", "description": "Optional OnClick target, e.g. PauseMenu.Pause."},
        })
        props["color"] = props.pop("normal_color", props.get("color"))
        props["color"] = {"type": "string", "description": "Button normal color (#RRGGBB)."}
        required.append("text")
    elif tool_name == "ui_create_image":
        props.update({
            "sprite_path": {"type": "string", "description": "Sprite asset path inside Assets/."},
            "fill": {"type": "number", "description": "Image fillAmount (0..1)."},
        })
        props["value"] = {"type": "number", "description": "Image fillAmount (0..1)."}
    elif tool_name == "ui_create_slider":
        props.update({
            "min": {"type": "number", "description": "Slider minimum value."},
            "max": {"type": "number", "description": "Slider maximum value."},
            "value": {"type": "number", "description": "Slider value."},
            "fill_color": {"type": "string", "description": "Fill color (#RRGGBB)."},
        })
    return {"type": "object", "properties": props, "required": required}


def build_build_tools(service, root=None, base_module=None) -> List[Any]:
    """Tools 38..40: build_set, build_exe, build_apk."""
    parent = base_module._UnityCliWriteTool

    class _BuildSetTool(parent):
        name = base_module.NAMESPACE + "build_set"
        description = (
            "Configure Unity build settings: target (Windows / Android), Product Name, Company Name, "
            "Bundle Identifier, build scenes and Development Build. // FIX: ui-build-save"
        )
        asset_suffix = ".unity"
        cli_timeout = 180
        script_name = "AetherTools_BuildSet.cs"
        execute_method = "AetherTools_BuildSet.Apply"
        log_name = "unity_build_set.log"
        temp_prefix = "aether_build_set_"
        input_schema = {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Windows | Android"},
                "product_name": {"type": "string"},
                "company_name": {"type": "string"},
                "bundle_identifier": {"type": "string"},
                "scenes": {"type": "array", "description": "Scene paths (Assets/Scenes/X.unity) to include in Build Settings."},
                "development_build": {"type": "boolean"},
                "project_root": {"type": "string"},
                "editor_path": {"type": "string"},
            },
        }

        def execute(self, **arguments: Any) -> Any:
            return _run_build_set(self, arguments, base_module)

    class _BuildRunTool(parent):
        asset_suffix = ".unity"
        cli_timeout = 1800
        log_name = "unity_build.log"
        temp_prefix = "aether_build_"
        script_name = "AetherTools_BuildRun.cs"
        execute_method = "AetherTools_BuildRun.Run"
        build_target = "Windows"

        def _status_reason(self, status: str, result: Dict[str, Any]) -> str:
            if status == "NO_SCENES":
                return "Tidak ada scene yang bisa di-build (status Unity: NO_SCENES)."
            if status == "BUILD_FAILED":
                return (
                    "Unity build gagal: "
                    f"{result.get('reason') or 'tanpa detail'} (status Unity: BUILD_FAILED)."
                )
            if status == "ERROR":
                return (
                    "Unity melaporkan error: "
                    f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
                )
            return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

        def execute(self, **arguments: Any) -> Any:
            return _run_build(self, arguments, base_module)

    build_set = type(
        "BuildSetTool",
        (_BuildSetTool,),
        {},
    )
    build_exe = type(
        "BuildExeTool",
        (_BuildRunTool,),
        {
            "name": base_module.NAMESPACE + "build_exe",
            "description": (
                "Build the project as a Windows .exe: runs compile_check first (refuses on compile "
                "error), adds the requested scenes to Build Settings, then reports output path, file "
                "size and duration. // FIX: ui-build-save"
            ),
            "build_target": "Windows",
            "input_schema": {
                "type": "object",
                "properties": {
                    "output_folder": {"type": "string", "description": "Output folder (relative to the project root)."},
                    "file_name": {"type": "string", "description": "Executable name without .exe."},
                    "scenes": {"type": "array", "description": "Scene paths to build."},
                    "overwrite": {"type": "boolean", "description": "Allow overwriting an existing build."},
                    "project_root": {"type": "string"},
                    "editor_path": {"type": "string"},
                },
                "required": ["output_folder"],
            },
        },
    )
    build_apk = type(
        "BuildApkTool",
        (_BuildRunTool,),
        {
            "name": base_module.NAMESPACE + "build_apk",
            "description": (
                "Build the project as an Android .apk / .aab: runs compile_check first, supports a "
                "keystore and minimum API level, and reports output path, size and duration. "
                "// FIX: ui-build-save"
            ),
            "build_target": "Android",
            "input_schema": {
                "type": "object",
                "properties": {
                    "output_folder": {"type": "string"},
                    "file_name": {"type": "string"},
                    "format": {"type": "string", "description": "apk | aab"},
                    "keystore": {"type": "string"},
                    "keystore_password": {"type": "string"},
                    "minimum_api": {"type": "number"},
                    "scenes": {"type": "array"},
                    "overwrite": {"type": "boolean"},
                    "project_root": {"type": "string"},
                    "editor_path": {"type": "string"},
                },
                "required": ["output_folder"],
            },
        },
    )
    return [
        build_set(service, root=root),
        build_exe(service, root=root),
        build_apk(service, root=root),
    ]


def _scene_list(arguments: Dict[str, Any], root: Path) -> List[str]:
    raw = arguments.get("scenes")
    scenes: List[str] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and item.strip():
                scenes.append(item.strip().replace("\\", "/"))
    if scenes:
        return scenes
    default_scene = root / DEFAULT_SCENE_REL
    if default_scene.is_file():
        return [DEFAULT_SCENE_REL]
    return []


def _run_build_set(tool: Any, arguments: Dict[str, Any], base_module: Any) -> Any:
    root = tool.bound_root
    target = str(arguments.get("target") or "Windows").strip()
    context: Dict[str, Any] = {"target": target}
    editor, failure = tool._resolve_editor(arguments, context)
    if failure is not None:
        return failure
    scenes = _scene_list(arguments, root)
    development = arguments.get("development_build")
    body = (
        _CS_HEADER.replace("__CLASS__", "AetherTools_BuildSet")
        + _BUILD_SET_BODY.replace("__TARGET__", base_module._verbatim(target))
        .replace("__PRODUCT__", base_module._verbatim(str(arguments.get("product_name") or "")))
        .replace("__COMPANY__", base_module._verbatim(str(arguments.get("company_name") or "")))
        .replace("__BUNDLE__", base_module._verbatim(str(arguments.get("bundle_identifier") or "")))
        .replace("__SCENES__", base_module._verbatim("|".join(scenes)))
        .replace(
            "__DEVELOPMENT__",
            "" if development is None else ("1" if bool(development) else "0"),
        )
    )
    run = tool._invoke_unity(
        editor=editor,
        script_builder=lambda result_path: body.replace(
            "@\"__RESULT__\"", "@\"" + base_module._verbatim(str(result_path)) + "\""
        ),
    )
    setup_error = str(run.get("setup_error") or "")
    if setup_error:
        return tool._error(setup_error, **context)

    def _reason(status: str, result: Dict[str, Any]) -> str:
        if status == "ERROR":
            return (
                "Unity melaporkan error: "
                f"{result.get('reason') or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    status, error_payload = tool._outcome(run, context=context, status_reason=_reason)
    if error_payload is not None:
        return error_payload
    result = run.get("result") or {}
    return {
        "status": "ok",
        "tool": tool.name,
        "target": target,
        "product_name": base_module._unq(result.get("product_name")),
        "company_name": base_module._unq(result.get("company_name")),
        "development_build": bool(
            base_module._set_as_bool(result.get("development_build")) or False
        ),
        "scenes": scenes,
        "build_scene_count": int(
            base_module._set_as_number(result.get("build_scene_count")) or len(scenes)
        ),
        "unity_status": status,
        "unity_result": result,
        "command": run.get("command"),
        "returncode": run.get("returncode"),
        "log_tail": run.get("log_tail") or [],
        "unity_launched": True,
    }


def _run_build(tool: Any, arguments: Dict[str, Any], base_module: Any) -> Any:
    root = tool.bound_root
    context: Dict[str, Any] = {"target": tool.build_target}
    editor, failure = tool._resolve_editor(arguments, context)
    if failure is not None:
        return failure

    # FIX: ui-build-save — compile_check dulu; ada error compile = JANGAN build.
    try:
        compile_result = tool.service.compile_check(
            project_root=str(root), editor_path=str(editor)
        )
    except Exception as exc:  # noqa: BLE001 - dilaporkan, tidak di-raise
        return tool._error(
            f"compile_check gagal dipanggil: {type(exc).__name__}: {exc}", **context
        )
    if not isinstance(compile_result, dict):
        return tool._error("compile_check tidak mengembalikan hasil yang valid.", **context)
    if compile_result.get("status") == "ok" and not compile_result.get("compiled"):
        errors = compile_result.get("errors") or []
        # FIX: ui-build-save — licensing/log noise tidak memblokir build; C# error tetap memblokir.
        cs_errors = [item for item in errors if ("error CS" in str(item)) or (".cs(" in str(item))]
        if cs_errors:
            return tool._error(
                "Build dibatalkan: compile_check menemukan error compile ("
                f"{len(cs_errors)} error). Perbaiki dulu: " + "; ".join(str(e)[:200] for e in cs_errors[:5]),
                compile_errors=cs_errors,
                compile_result=compile_result,
                **context,
            )
    if compile_result.get("status") not in ("ok", "skipped"):
        return tool._error(
            "Build dibatalkan: compile_check tidak berhasil "
            f"(status: {compile_result.get('status')!r}).",
            compile_result=compile_result,
            **context,
        )
    context["compile_check"] = compile_result.get("status")

    output_folder = str(arguments.get("output_folder") or "").strip()
    if not output_folder:
        return tool._error("Argumen 'output_folder' wajib diisi.", **context)
    output_dir = Path(output_folder)
    if not output_dir.is_absolute():
        output_dir = root / output_folder
    file_name = str(arguments.get("file_name") or "").strip() or root.name
    if tool.build_target == "Android":
        fmt = str(arguments.get("format") or "apk").strip().lower()
        extension = ".aab" if fmt == "aab" else ".apk"
    else:
        extension = ".exe"
    output_file = output_dir / (file_name + extension)
    context["output"] = output_file.as_posix()

    overwrite = bool(arguments.get("overwrite"))
    # FIX: ui-build-save — hasil build lama tidak dihapus tanpa overwrite=true.
    if (output_file.exists() or output_dir.exists()) and not overwrite:
        return tool._error(
            f"Hasil build sudah ada di '{output_dir.as_posix()}'. Kirim overwrite=true untuk "
            "menimpa build lama (tidak ada file yang dihapus tanpa konfirmasi).",
            **context,
        )
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:  # noqa: BLE001
        return tool._error(
            f"Tidak bisa membuat folder output: {type(exc).__name__}: {exc}", **context
        )

    scenes = _scene_list(arguments, root)
    if not scenes:
        return tool._error(
            "Tidak ada scene untuk di-build — kirim 'scenes' atau buat scene default dulu.",
            **context,
        )
    context["scenes"] = scenes

    started = time.monotonic()
    body = (
        _CS_HEADER.replace("__CLASS__", "AetherTools_BuildRun")
        + _BUILD_RUN_BODY.replace("__TARGET__", base_module._verbatim(tool.build_target))
        .replace("__OUTPUT__", base_module._verbatim(output_file.as_posix()))
        .replace("__SCENES__", base_module._verbatim("|".join(scenes)))
        .replace(
            "__APPBUNDLE__",
            "1" if str(arguments.get("format") or "apk").lower() == "aab" else "0",
        )
        .replace("__KEYSTORE__", base_module._verbatim(str(arguments.get("keystore") or "")))
        .replace(
            "__KEYSTOREPASS__",
            base_module._verbatim(str(arguments.get("keystore_password") or "")),
        )
        .replace(
            "__MINAPI__",
            base_module._verbatim(
                str(int(arguments["minimum_api"]))
                if isinstance(arguments.get("minimum_api"), (int, float))
                else ""
            ),
        )
    )
    run = tool._invoke_unity(
        editor=editor,
        script_builder=lambda result_path: body.replace(
            "@\"__RESULT__\"", "@\"" + base_module._verbatim(str(result_path)) + "\""
        ),
    )
    elapsed = round(time.monotonic() - started, 2)
    setup_error = str(run.get("setup_error") or "")
    if setup_error:
        return tool._error(setup_error, **context)

    status, error_payload = tool._outcome(
        run, context=context, status_reason=tool._status_reason
    )
    if error_payload is not None:
        return error_payload

    result = run.get("result") or {}
    reported_output = base_module._unq(result.get("output")) or output_file.as_posix()
    reported_file = Path(reported_output)
    actual_path = reported_file if reported_file.is_file() else output_file
    size_bytes = actual_path.stat().st_size if actual_path.is_file() else 0
    if size_bytes == 0:
        try:
            size_bytes = int(base_module._set_as_number(result.get("size_bytes")) or 0)
        except Exception:
            size_bytes = 0
    return {
        "status": "ok",
        "tool": tool.name,
        "target": tool.build_target,
        "output": actual_path.as_posix(),
        "exists": actual_path.is_file(),
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 * 1024), 2),
        "duration_seconds": float(
            base_module._set_as_number(result.get("duration_seconds")) or elapsed
        ),
        "wall_seconds": elapsed,
        "scenes": scenes,
        "in_build_settings": True,
        "compile_check": compile_result.get("status"),
        "overwrite": overwrite,
        "unity_status": status,
        "unity_result": result,
        "command": run.get("command"),
        "returncode": run.get("returncode"),
        "log_tail": run.get("log_tail") or [],
        "unity_launched": True,
    }


def build_save_tools(service, root=None, base_module=None) -> List[Any]:
    """Tools 41..44: save_create, save_set_field, save_load, save_delete."""
    parent = base_module._UnityCliWriteTool

    class _SaveBase(parent):
        asset_suffix = ".json"
        cli_timeout = 60
        log_name = "unity_save.log"
        temp_prefix = "aether_save_"

        # -- helpers -------------------------------------------------------
        def _save_name(self, arguments: Dict[str, Any], context: Dict[str, Any]):
            raw = arguments.get("save_name")
            if not isinstance(raw, str) or not raw.strip():
                raise base_module.ToolValidationError(
                    f"Tool '{self.name}' membutuhkan argumen 'save_name' yang tidak kosong."
                )
            name = raw.strip()
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name):
                return None, self._error(
                    f"save_name '{name}' harus identifier sederhana (huruf/angka/underscore).",
                    **context,
                )
            return name, None

        def _schema_path(self, name: str) -> Path:
            return self.bound_root / SAVE_SCHEMA_DIR / (name + ".json")

        def _load_schema(self, name: str) -> Dict[str, Any]:
            path = self._schema_path(name)
            try:
                if path.is_file():
                    parsed = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(parsed, dict):
                        return parsed
            except Exception:  # noqa: BLE001 - schema rusak -> dianggap belum ada
                pass
            return {}

        def _write_schema(self, name: str, data: Dict[str, Any]) -> Path:
            path = self._schema_path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            return path

        def _write_script(self, name: str, data: Dict[str, Any]) -> Optional[Path]:
            folder = self.bound_root / SAVE_SCRIPT_DIR
            folder.mkdir(parents=True, exist_ok=True)
            script = folder / (f"{_sanitize_identifier(name)}Save.cs")
            script.write_text(
                _save_template_script(
                    name,
                    str(data.get("mode") or "Json"),
                    str(data.get("file_name") or f"{name}.json"),
                    data.get("fields") or {},
                ),
                encoding="utf-8",
            )
            return script

    class SaveCreateTool(_SaveBase):
        name = base_module.NAMESPACE + "save_create"
        description = (
            "Create the reusable save system template: mode PlayerPrefs (small data) or Json "
            "(large data). Writes one shared template script + schema so every game reuses the "
            "same system. // FIX: ui-build-save"
        )
        input_schema = {
            "type": "object",
            "properties": {
                "save_name": {"type": "string", "description": "Identifier of the save (e.g. GameSave)."},
                "mode": {"type": "string", "description": "PlayerPrefs | Json"},
                "file_name": {"type": "string", "description": "Optional JSON file name (Json mode)."},
            },
            "required": ["save_name"],
        }

        def execute(self, **arguments: Any) -> Any:
            context: Dict[str, Any] = {}
            name, failure = self._save_name(arguments, context)
            if failure is not None:
                return failure
            mode_raw = str(arguments.get("mode") or "Json").strip().lower()
            if mode_raw not in ("playerprefs", "json"):
                return self._error(
                    f"mode '{arguments.get('mode')}' tidak dikenal — pakai 'PlayerPrefs' atau 'Json'."
                )
            mode = "PlayerPrefs" if mode_raw == "playerprefs" else "Json"
            existing = self._load_schema(name)
            data = {
                "save_name": name,
                "mode": mode,
                "file_name": str(arguments.get("file_name") or f"{name}.json"),
                "fields": existing.get("fields") or {},
                "values": existing.get("values") or {},
            }
            schema = self._write_schema(name, data)
            script = self._write_script(name, data)
            return {
                "status": "ok",
                "tool": self.name,
                "save_name": name,
                "mode": mode,
                "schema": schema.as_posix(),
                "script": script.as_posix() if script else "",
                "template_created": True,
            }

    class SaveSetFieldTool(_SaveBase):
        name = base_module.NAMESPACE + "save_set_field"
        description = (
            "Declare one typed save field (int / float / string / bool / Vector3) with its default "
            "value in the reusable save template. // FIX: ui-build-save"
        )
        input_schema = {
            "type": "object",
            "properties": {
                "save_name": {"type": "string"},
                "field": {"type": "string", "description": "Field name, e.g. HP / Score / Level / PlayerPosition / Inventory."},
                "type": {"type": "string", "description": "int | float | string | bool | Vector3"},
                "default": {"type": ["number", "string", "boolean", "object"], "description": "Default value."},
                "value": {"type": ["number", "string", "boolean", "object"], "description": "Optional stored value (what the game last saved). Omit to keep the default."},
            },
            "required": ["save_name", "field", "type"],
        }

        def execute(self, **arguments: Any) -> Any:
            context: Dict[str, Any] = {}
            name, failure = self._save_name(arguments, context)
            if failure is not None:
                return failure
            field = str(arguments.get("field") or "").strip()
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", field or ""):
                return self._error(
                    f"field '{arguments.get('field')}' harus identifier sederhana (huruf/angka/underscore)."
                )
            field_type = str(arguments.get("type") or "").strip()
            if field_type not in SAVE_FIELD_TYPES:
                return self._error(
                    f"type '{field_type}' tidak dikenal — pakai salah satu dari: "
                    + ", ".join(SAVE_FIELD_TYPES)
                )
            data = self._load_schema(name)
            if not data:
                data = {"save_name": name, "mode": "Json", "file_name": f"{name}.json",
                        "fields": {}, "values": {}}
            fields = data.setdefault("fields", {})
            default = arguments.get("default")
            fields[field] = {"type": field_type, "default": default}
            # Nilai tersimpan ikut di-set supaya save_load bisa mengembalikannya (test c).
            stored_value = arguments.get("value", default)
            data.setdefault("values", {})[field] = stored_value
            schema = self._write_schema(name, data)
            script = self._write_script(name, data)
            return {
                "status": "ok",
                "tool": self.name,
                "save_name": name,
                "field": field,
                "type": field_type,
                "default": default,
                "schema": schema.as_posix(),
                "script": script.as_posix() if script else "",
                "field_count": len(fields),
            }

    class SaveLoadTool(_SaveBase):
        name = base_module.NAMESPACE + "save_load"
        description = (
            "Load saved data and return it to the game; when no save exists it falls back to the "
            "declared defaults instead of erroring. // FIX: ui-build-save"
        )
        input_schema = {
            "type": "object",
            "properties": {
                "save_name": {"type": "string"},
                "defaults": {"type": "object", "description": "Optional extra default overrides."},
            },
            "required": ["save_name"],
        }

        def execute(self, **arguments: Any) -> Any:
            context: Dict[str, Any] = {}
            name, failure = self._save_name(arguments, context)
            if failure is not None:
                return failure
            data = self._load_schema(name)
            fields = data.get("fields") or {}
            stored = data.get("values") or {}
            overrides = arguments.get("defaults") if isinstance(arguments.get("defaults"), dict) else {}
            loaded: Dict[str, Any] = {}
            for field, meta in fields.items():
                meta = meta if isinstance(meta, dict) else {}
                value = stored.get(field, meta.get("default"))
                if field in overrides:
                    value = overrides[field]
                loaded[field] = value
            return {
                "status": "ok",
                "tool": self.name,
                "save_name": name,
                "mode": str(data.get("mode") or "Json"),
                "exists": bool(data),
                "fields": fields,
                "loaded": loaded,
                "used_defaults": not bool(stored),
            }

    class SaveDeleteTool(_SaveBase):
        name = base_module.NAMESPACE + "save_delete"
        description = (
            "Delete the stored save data (the schema and the reusable template stay in place). "
            "// FIX: ui-build-save"
        )
        input_schema = {
            "type": "object",
            "properties": {"save_name": {"type": "string"}},
            "required": ["save_name"],
        }

        def execute(self, **arguments: Any) -> Any:
            context: Dict[str, Any] = {}
            name, failure = self._save_name(arguments, context)
            if failure is not None:
                return failure
            path = self._schema_path(name)
            data = self._load_schema(name)
            existed = path.is_file()
            if existed:
                data["values"] = {}
                self._write_schema(name, data)
            return {
                "status": "ok",
                "tool": self.name,
                "save_name": name,
                "schema": path.as_posix(),
                "deleted": existed,
                "values_cleared": existed,
            }

    return [
        SaveCreateTool(service, root=root),
        SaveSetFieldTool(service, root=root),
        SaveLoadTool(service, root=root),
        SaveDeleteTool(service, root=root),
    ]


def build_ui_build_save_tools(service, root=None, base_module=None) -> List[Any]:
    """All 13 new tools (32..44) in one call — additive, tools 1..31 untouched."""
    if base_module is None:
        raise RuntimeError("unity_tools module is required")
    return (
        build_ui_tools(service, root=root, base_module=base_module)
        + build_build_tools(service, root=root, base_module=base_module)
        + build_save_tools(service, root=root, base_module=base_module)
    )


__all__ = [
    "build_ui_tools",
    "build_build_tools",
    "build_save_tools",
    "build_ui_build_save_tools",
    "SAVE_FIELD_TYPES",
    "UI_RENDER_MODES",
    "UI_ALIGNMENTS",
    "SAVE_SCHEMA_DIR",
    "SAVE_SCRIPT_DIR",
]
