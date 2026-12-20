"""Unity3dCoder tool layer - tool play mode (ADDITIVE).

Modul BARU berisi SATU tool yang benar-benar MENJALANKAN game, berbeda dari
semua tool lain (yang hanya mengedit scene/prefab):

* ``unity3d.coder.play_mode`` — memuat satu scene ``.unity`` ke PLAY MODE di
  Unity Editor batchmode selama ``duration_seconds`` lalu berhenti sendiri dan
  melapor.

Jalur yang dipakai (terbukti jalan di Unity 2022.3.20f1, TIDAK butuh bridge ke
editor yang sedang terbuka):

1. Tool menulis paket test PlayMode SEMENTARA di
   ``Assets/AetherPlayModeTemp/`` (``AetherPlayModeTemp.asmdef`` +
   ``AetherPlayModeTempRunner.cs``).
2. Unity dijalankan sebagai proses BARU:
   ``-batchmode -projectPath <root> -runTests -testPlatform PlayMode
   -testResults <temp>/results.xml -logFile <temp>/unity.log`` (tanpa ``-quit``;
   Unity keluar sendiri setelah test selesai). ``-nographics`` TIDAK dipakai
   karena screenshot butuh GPU render nyata.
3. Test ``[UnityTest]`` memuat scene (``EditorSceneManager.LoadSceneInPlayMode``
   di editor), menghitung FRAME dan durasi, merekam SEMUA log
   Error/Exception/Assert beserta message + stack trace, mengambil screenshot
   di akhir play (bila diminta), mengecek object yang diminta, lalu menulis JSON
   hasil dan berhenti.
4. Tool menghapus lagi ``Assets/AetherPlayModeTemp/`` (+ ``.meta``) dan
   ``Temp/UnityLockfile`` sisa — SELALU, termasuk saat gagal maupun timeout.

Jaminan:

* SCENE TIDAK PERNAH DISIMPAN — tidak ada ``SaveScene`` / ``MarkSceneDirty`` /
  ``SaveAssets``; tool memverifikasi hash scene SEBELUM == SESUDAH.
* TIDAK ada file sementara yang ditinggal di dalam project (paket test dihapus
  di blok ``finally``; sisa ``Temp/UnityLockfile`` dibersihkan juga).
* PENGAMAN TIMEOUT: proses Unity dijalankan lewat ``Popen`` dan dimatikan
  (``taskkill /F /T`` di Windows) bila melewati ``timeout_seconds``; tool
  melapor ``TIMEOUT`` dengan jelas, tidak menggantung.
* Validasi SEBELUM Unity dijalankan: scene tidak ada / bukan ``.unity`` /
  durasi tidak masuk akal / timeout tidak masuk akal / ``check_objects`` bukan
  daftar nama / ``screenshot_path`` bukan ``.png`` -> error jelas.
* Status dibedakan: ``ok`` (play selesai BERSIH) vs ``played_with_errors``
  (play selesai TAPI ada error/exception, atau object cek tidak ditemukan /
  tidak aktif).

Helper bersama dipakai ulang (tidak diduplikasi) dari ``scene_tools.py``
(NAMESPACE, set_injected_root, _verbatim, _cs_float, _unity_launch_block_reason,
_assert_unity_project_path, _UnityCliAssetTool lewat ``prefab_tools``) dan
``set_tools.py`` (_unity_lock_message, _unq) — pola yang sama dengan
``screenshot_tools.py``.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from agent_ai.permission.models import ActionClass, PolicyMode
from agent_ai.tools.base import BaseTool, ToolValidationError  # noqa: F401

__all__ = [
    "PlayModeTool",
    "build_play_mode_tool",
]


def _load_sibling(name: str):
    """Muat modul saudara di direktori ``tools/`` (fallback: loader via file path)."""
    import importlib
    import importlib.util as _ilu
    import sys as _sys

    mod = _sys.modules.get(name)
    if mod is not None:
        return mod
    try:  # jalur normal: direktori tools/ ada di sys.path
        return importlib.import_module(name)
    except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
        _spec = _ilu.spec_from_file_location(
            name, str(Path(__file__).resolve().parent / (name + ".py"))
        )
        if _spec is None or _spec.loader is None:  # pragma: no cover
            raise ImportError("Cannot load %s.py" % name)
        mod = _ilu.module_from_spec(_spec)
        _sys.modules[name] = mod
        _spec.loader.exec_module(mod)
        return mod


try:  # jalur normal: direktori tools/ ada di sys.path
    from scene_tools import (  # noqa: E402,F401
        NAMESPACE,
        set_injected_root,
        _verbatim,
        _cs_float,
        _unity_launch_block_reason,
        _assert_unity_project_path,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    _st = _load_sibling("scene_tools")
    NAMESPACE = _st.NAMESPACE
    set_injected_root = _st.set_injected_root
    _verbatim = _st._verbatim
    _cs_float = _st._cs_float
    _unity_launch_block_reason = _st._unity_launch_block_reason
    _assert_unity_project_path = _st._assert_unity_project_path

try:  # helper asset dipakai ulang dari prefab_tools.py (tidak diduplikasi)
    from prefab_tools import _UnityCliAssetTool  # noqa: E402,F401
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    _UnityCliAssetTool = getattr(_load_sibling("prefab_tools"), "_UnityCliAssetTool")

try:  # helper bersama Set-tools dipakai ulang dari set_tools.py
    from set_tools import (  # noqa: E402,F401
        _unity_lock_message,
        _unq,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    _set_mod = _load_sibling("set_tools")
    _unity_lock_message = _set_mod._unity_lock_message
    _unq = _set_mod._unq


#: Batas durasi play yang diterima (ditolak SEBELUM Unity dijalankan).
PLAY_MIN_DURATION = 0.1
PLAY_MAX_DURATION = 600.0
#: Batas timeout keseluruhan proses Unity (detik).
PLAY_MIN_TIMEOUT = 10
PLAY_MAX_TIMEOUT = 3600

#: Folder test PlayMode SEMENTARA di dalam project (dihapus lagi setelahnya).
PLAY_TEMP_DIR_REL = "Assets/AetherPlayModeTemp"
PLAY_ASMDEF_NAME = "AetherPlayModeTemp.asmdef"
PLAY_SCRIPT_NAME = "AetherPlayModeTempRunner.cs"
PLAY_ASSEMBLY_NAME = "AetherPlayModeTemp"
PLAY_TEST_NAME = "AetherPlayModeTemp.AetherPlayModeTempRunner.PlaySceneInBatchmode"


# ---------------------------------------------------------------------------
# Generated C# (PlayMode test) template
# ---------------------------------------------------------------------------
_PLAY_SCRIPT_TEMPLATE = r'''// Temporary PlayMode test generated by AETHER unity3d.coder.play_mode (deleted again).
// Plays ONE scene for a bounded duration, records frames + every error/exception,
// optionally captures a screenshot and checks GameObjects, then stops itself.
// The scene is never written back to disk (no scene saving calls at all).
using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using NUnit.Framework;
using UnityEngine;
using UnityEngine.SceneManagement;
using UnityEngine.TestTools;

namespace AetherPlayModeTemp
{
    public class AetherPlayModeTempRunner
    {
        private const string ResultPath = @"__RESULT__";
        private const string ScenePath = @"__SCENE__";
        private const float DurationSeconds = __DURATION__;
        private const float TimeoutGuardSeconds = __TIMEOUT_GUARD__;
        private const bool HasScreenshot = __HAS_SCREENSHOT__;
        private const string ScreenshotPath = @"__SCREENSHOT__";
        private static readonly string[] CheckObjects = new string[] { __CHECK_OBJECTS__ };

        private static readonly string Quote = ((char)34).ToString();
        private static readonly List<string> ErrorEntries = new List<string>();
        private static int ErrorCount = 0;

        private static void WriteResult(string json)
        {
            try { File.WriteAllText(ResultPath, json, new UTF8Encoding(false)); }
            catch (Exception) { }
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

        private static string IntField(string key, int value)
        {
            return Quote + key + Quote + ": " + value.ToString(CultureInfo.InvariantCulture);
        }

        private static string NumberField(string key, float value)
        {
            return Quote + key + Quote + ": " + value.ToString("R", CultureInfo.InvariantCulture);
        }

        private static string ListField(string key, IEnumerable<string> values)
        {
            List<string> parts = new List<string>();
            foreach (string value in values) { parts.Add(value); }
            return Quote + key + Quote + ": [" + string.Join(", ", parts.ToArray()) + "]";
        }

        private static string Payload(params string[] parts)
        {
            return "{" + string.Join(", ", parts) + "}";
        }

        private static string ErrorEntry(string message, string stackTrace, string type)
        {
            return "{" + Field("message", Esc(message)) + ", "
                + Field("stack_trace", Esc(stackTrace)) + ", "
                + Field("type", Esc(type)) + "}";
        }

        private static string ObjectEntry(string name, bool found, bool active, int matches)
        {
            return "{" + Field("name", Esc(name)) + ", "
                + BoolField("found", found) + ", "
                + BoolField("active", active) + ", "
                + IntField("matches", matches) + "}";
        }

        private static string Common(
            string status, float playedSeconds, int frames, string screenshotPath,
            bool screenshotWritten, long screenshotBytes, string message)
        {
            return Payload(
                Field("status", status),
                Field("scene", Esc(ScenePath)),
                NumberField("played_seconds", playedSeconds),
                IntField("frames", frames),
                IntField("duration_seconds_requested", 0),
                NumberField("duration_seconds", DurationSeconds),
                IntField("error_count", ErrorCount),
                ListField("errors", ErrorEntries),
                Field("screenshot_path", Esc(screenshotPath)),
                BoolField("screenshot_written", screenshotWritten),
                IntField("screenshot_bytes", (int)screenshotBytes),
                Field("message", Esc(message)));
        }

        private static void OnLog(string condition, string stackTrace, LogType type)
        {
            if (type != LogType.Error && type != LogType.Exception && type != LogType.Assert)
            {
                return;
            }
            ErrorCount += 1;
            ErrorEntries.Add(ErrorEntry(condition, stackTrace, type.ToString()));
        }

        [UnityTest]
        public IEnumerator PlaySceneInBatchmode()
        {
            ErrorEntries.Clear();
            ErrorCount = 0;
            // Error/Exception yang SENGAJA dimunculkan game TIDAK boleh
            // menggagalkan test (kita justru merekamnya untuk laporan).
            LogAssert.ignoreFailingMessages = true;
            Application.logMessageReceived += OnLog;
            IEnumerator body = Body();
            while (true)
            {
                bool moved;
                try { moved = body.MoveNext(); }
                catch (Exception ex)
                {
                    WriteResult(Common(
                        "PLAY_EXCEPTION", 0f, 0,
                        HasScreenshot ? ScreenshotPath : "", false, 0,
                        ex.GetType().Name + ": " + ex.Message));
                    break;
                }
                if (!moved) { break; }
                yield return body.Current;
            }
            Application.logMessageReceived -= OnLog;
            LogAssert.ignoreFailingMessages = false;
        }

        private static string CaptureScreenshot(string path, out long bytes)
        {
            // Render kamera utama ke RenderTexture (cara ini terbukti jalan di
            // batchmode; ScreenCapture.CaptureScreenshot tidak menulis apa pun).
            bytes = 0;
            RenderTexture renderTexture = null;
            Texture2D readTexture = null;
            RenderTexture previousActive = null;
            try
            {
                string directory = Path.GetDirectoryName(path);
                if (!string.IsNullOrEmpty(directory) && !Directory.Exists(directory))
                {
                    Directory.CreateDirectory(directory);
                }
                Camera chosen = null;
                Camera[] cameras = UnityEngine.Object.FindObjectsOfType<Camera>(true);
                foreach (Camera candidate in cameras)
                {
                    if (candidate == null) { continue; }
                    if (!candidate.gameObject.activeInHierarchy || !candidate.enabled) { continue; }
                    if (chosen == null || candidate.depth > chosen.depth) { chosen = candidate; }
                }
                if (chosen == null)
                {
                    foreach (Camera candidate in cameras)
                    {
                        if (candidate == null) { continue; }
                        if (chosen == null || candidate.depth > chosen.depth) { chosen = candidate; }
                    }
                }
                int width = Screen.width > 0 ? Screen.width : 640;
                int height = Screen.height > 0 ? Screen.height : 360;
                renderTexture = new RenderTexture(width, height, 24, RenderTextureFormat.ARGB32);
                renderTexture.antiAliasing = 4;
                if (!renderTexture.Create())
                {
                    return "RenderTexture.Create() gagal (" + width + "x" + height + ")";
                }
                if (chosen != null)
                {
                    RenderTexture previousTarget = chosen.targetTexture;
                    bool previousEnabled = chosen.enabled;
                    chosen.targetTexture = renderTexture;
                    chosen.enabled = true;
                    chosen.Render();
                    chosen.targetTexture = previousTarget;
                    chosen.enabled = previousEnabled;
                }
                previousActive = RenderTexture.active;
                RenderTexture.active = renderTexture;
                readTexture = new Texture2D(width, height, TextureFormat.RGBA32, false, false);
                readTexture.ReadPixels(new Rect(0, 0, width, height), 0, 0, false);
                readTexture.Apply(false, false);
                RenderTexture.active = previousActive;
                previousActive = null;
                byte[] png = readTexture.EncodeToPNG();
                if (png == null || png.Length == 0) { return "EncodeToPNG() menghasilkan 0 byte"; }
                File.WriteAllBytes(path, png);
                bytes = png.Length;
                return "";
            }
            catch (Exception ex)
            {
                return ex.GetType().Name + ": " + ex.Message;
            }
            finally
            {
                if (previousActive != null) { RenderTexture.active = previousActive; }
                if (readTexture != null) { UnityEngine.Object.DestroyImmediate(readTexture); }
                if (renderTexture != null)
                {
                    renderTexture.Release();
                    UnityEngine.Object.DestroyImmediate(renderTexture);
                }
            }
        }

        private static IEnumerator Body()
        {
            float started;
            int frames = 0;
#if UNITY_EDITOR
            // Editor play mode: load by ASSET PATH (tidak butuh Build Settings).
            Scene playedScene = UnityEditor.SceneManagement.EditorSceneManager.LoadSceneInPlayMode(
                ScenePath, new LoadSceneParameters(LoadSceneMode.Single));
            if (!playedScene.IsValid())
            {
                WriteResult(Common(
                    "SCENE_LOAD_FAILED", 0f, 0,
                    HasScreenshot ? ScreenshotPath : "", false, 0,
                    "LoadSceneInPlayMode mengembalikan scene tidak valid untuk '" + ScenePath + "'."));
                yield break;
            }
            yield return null;
            yield return null;
#else
            AsyncOperation load = SceneManager.LoadSceneAsync(ScenePath, LoadSceneMode.Single);
            if (load == null)
            {
                WriteResult(Common(
                    "SCENE_LOAD_FAILED", 0f, 0,
                    HasScreenshot ? ScreenshotPath : "", false, 0,
                    "LoadSceneAsync mengembalikan null untuk '" + ScenePath + "'."));
                yield break;
            }
            while (!load.isDone)
            {
                frames += 1;
                yield return null;
            }
            yield return null;
#endif
            yield return null; // beri kesempatan Awake/Start + runtime init jalan
            started = Time.realtimeSinceStartup;

            float played = 0f;
            while (true)
            {
                played = Time.realtimeSinceStartup - started;
                if (played >= DurationSeconds) { break; }
                if (TimeoutGuardSeconds > 0f && played > DurationSeconds + TimeoutGuardSeconds)
                {
                    WriteResult(Common(
                        "TIMEOUT_GUARD", played, frames,
                        HasScreenshot ? ScreenshotPath : "", false, 0,
                        "Play melewati batas internal " + DurationSeconds.ToString("R", CultureInfo.InvariantCulture)
                        + "s + " + TimeoutGuardSeconds.ToString("R", CultureInfo.InvariantCulture) + "s."));
                    yield break;
                }
                yield return null;
                frames += 1;
            }

            // Screenshot SEBELUM berhenti (setelah durasi play terpenuhi).
            bool shotOk = false;
            long shotBytes = 0;
            string shotPath = HasScreenshot ? ScreenshotPath : "";
            if (HasScreenshot)
            {
                string shotProblem = CaptureScreenshot(ScreenshotPath, out shotBytes);
                if (shotProblem.Length > 0)
                {
                    WriteResult(Common(
                        "SCREENSHOT_FAILED", played, frames, shotPath, false, 0, shotProblem));
                    yield break;
                }
                shotOk = true;
                yield return null;
            }

            // Cek object di AKHIR play: ada DAN aktif di hierarchy.
            List<string> checks = new List<string>();
            List<string> missing = new List<string>();
            List<string> inactive = new List<string>();
            GameObject[] all = UnityEngine.Object.FindObjectsOfType<GameObject>(true);
            foreach (string wanted in CheckObjects)
            {
                if (string.IsNullOrEmpty(wanted)) { continue; }
                int matches = 0;
                bool active = false;
                foreach (GameObject go in all)
                {
                    if (go == null) { continue; }
                    if (go.name != wanted) { continue; }
                    matches += 1;
                    if (go.activeInHierarchy) { active = true; }
                }
                checks.Add(ObjectEntry(wanted, matches > 0, active, matches));
                if (matches == 0) { missing.Add(Quote + Esc(wanted) + Quote); }
                else if (!active) { inactive.Add(Quote + Esc(wanted) + Quote); }
            }

            List<string> parts = new List<string>();
            parts.Add(Field("status", "ok"));
            parts.Add(Field("scene", Esc(ScenePath)));
            parts.Add(NumberField("played_seconds", played));
            parts.Add(IntField("frames", frames));
            parts.Add(NumberField("duration_seconds", DurationSeconds));
            parts.Add(IntField("error_count", ErrorCount));
            parts.Add(ListField("errors", ErrorEntries));
            parts.Add(Field("screenshot_path", Esc(shotPath)));
            parts.Add(BoolField("screenshot_written", shotOk));
            parts.Add(IntField("screenshot_bytes", (int)shotBytes));
            parts.Add(ListField("object_checks", checks));
            parts.Add(ListField("missing_objects", missing));
            parts.Add(ListField("inactive_objects", inactive));
            parts.Add(Field("message", ""));
            WriteResult(Payload(parts.ToArray()));
        }
    }
}
'''

#: ``.asmdef`` PlayMode test (bentuk yang digenerate Unity 2022 untuk test assembly).
_PLAY_ASMDEF_TEMPLATE = r'''{
    "name": "AetherPlayModeTemp",
    "rootNamespace": "AetherPlayModeTemp",
    "references": [
        "UnityEngine.TestRunner",
        "UnityEditor.TestRunner"
    ],
    "includePlatforms": [],
    "excludePlatforms": [],
    "allowUnsafeCode": false,
    "overrideReferences": true,
    "precompiledReferences": [
        "nunit.framework.dll"
    ],
    "autoReferenced": false,
    "defineConstraints": [
        "UNITY_INCLUDE_TESTS"
    ],
    "versionDefines": [],
    "noEngineReferences": false
}
'''


def _build_play_script(
    *,
    result_path: str,
    scene_arg: str,
    duration_seconds: float,
    timeout_guard_seconds: float,
    screenshot_path: Optional[str],
    check_objects: List[str],
) -> str:
    """Isi file sementara ``Assets/AetherPlayModeTemp/AetherPlayModeTempRunner.cs``."""
    import json as _json

    objects_literal = ", ".join(_json.dumps(name) for name in check_objects)
    return (
        _PLAY_SCRIPT_TEMPLATE.replace("__RESULT__", _verbatim(result_path))
        .replace("__SCENE__", _verbatim(scene_arg))
        .replace("__DURATION__", _cs_float(duration_seconds))
        .replace("__TIMEOUT_GUARD__", _cs_float(timeout_guard_seconds))
        .replace("__HAS_SCREENSHOT__", "true" if screenshot_path else "false")
        .replace("__SCREENSHOT__", _verbatim(screenshot_path or ""))
        .replace("__CHECK_OBJECTS__", objects_literal)
    )


# ---------------------------------------------------------------------------
# Killable Unity CLI (pengaman timeout)
# ---------------------------------------------------------------------------
def _patched_play_runner() -> Any:
    """Runner alternatif yang mungkin di-patch oleh test (additive, aman)."""
    import sys

    for mod in list(sys.modules.values()):
        if mod is None or mod is sys.modules.get(__name__):
            continue
        candidate = getattr(mod, "_run_play_unity", None)
        if candidate is None or not callable(candidate):
            continue
        if candidate is _run_play_unity:
            continue
        mod_file = str(getattr(mod, "__file__", "") or "").replace("\\", "/").lower()
        if "/unity3dcoder/tools/" in mod_file:
            return candidate
    return None


def _kill_process_tree(process: "subprocess.Popen[str]") -> None:
    """Matikan proses Unity + anak-anaknya (Windows: ``taskkill /F /T``)."""
    try:
        completed = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if getattr(completed, "returncode", 0) == 0:
            return
    except Exception:  # noqa: BLE001 - fallback di bawah
        pass
    try:
        process.kill()
    except Exception:  # pragma: no cover - best effort
        pass


def _run_play_unity(command: List[str], timeout: int) -> Dict[str, Any]:
    """Jalankan Unity batchmode dengan pengaman timeout (proses DIMATIKAN).

    Berbeda dari ``scene_tools._run_unity_cli`` (``subprocess.run``) karena tool
    ini harus bisa MEMBUNUH proses Unity yang nyangkut di play mode. Nama
    fungsinya sengaja bukan ``_run_unity_cli`` supaya tidak terdeteksi sebagai
    override CLI tool lain.
    """
    _assert_unity_project_path(command)
    patched = _patched_play_runner()
    if patched is not None:
        return patched(command, timeout)
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    timed_out = False
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_process_tree(process)
        try:
            stdout, stderr = process.communicate(timeout=60)
        except Exception:  # noqa: BLE001 - best effort
            stdout, stderr = "", ""
    return {
        "returncode": process.returncode,
        "stdout": stdout or "",
        "stderr": stderr or "",
        "timed_out": timed_out,
    }


class PlayModeTool(_UnityCliAssetTool):
    """Jalankan satu scene ``.unity`` dalam PLAY MODE (batchmode, timeboxed)."""

    name = NAMESPACE + "play_mode"
    description = (
        "REALLY run a Unity scene in PLAY MODE for a bounded time and report what happened. "
        "A temporary PlayMode test assembly is written to Assets/AetherPlayModeTemp/ "
        "(AetherPlayModeTemp.asmdef + AetherPlayModeTempRunner.cs), Unity is launched as a NEW "
        "batchmode process (-batchmode -projectPath <workspace> -runTests -testPlatform PlayMode "
        "-testResults <temp>/results.xml -logFile <temp>/unity.log; no -quit, Unity exits itself) "
        "and the test loads the scene via EditorSceneManager.LoadSceneInPlayMode, counts FRAMES, "
        "runs for duration_seconds, records EVERY Error/Exception/Assert log with message + stack "
        "trace, checks the requested GameObjects and stops itself. Works with the Editor CLOSED "
        "(no bridge to a running Editor). Args: scene_path (.unity), duration_seconds "
        "(0.1..600), timeout_seconds (10..3600, must exceed duration_seconds; the Unity process "
        "is KILLED and the tool answers TIMEOUT if the play hangs), optional screenshot_path "
        "(.png, captured at the END of the play BEFORE quitting) and optional check_objects "
        "(list of GameObject names that must still exist AND be active at the end of the play). "
        "Report: played_seconds, frames, error_count, errors[{message, stack_trace, type}], "
        "object_checks[{name, found, active, matches}], missing_objects, inactive_objects, "
        "screenshot_path/screenshot_bytes. Status 'ok' means the play finished CLEAN; "
        "'played_with_errors' means the play finished but errors/exceptions were logged or a "
        "checked object was missing/inactive. The scene is NEVER saved (sha256 verified "
        "identical) and the temporary test assembly folder plus any leftover Temp/UnityLockfile "
        "are removed again, also on failure or timeout. Close the Unity Editor first "
        "(HandleProjectAlreadyOpen)."
    )
    action_class = ActionClass.WORKSPACE_WRITE
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "scene_path": {
                "type": "string",
                "description": (
                    "Path of the .unity scene to play (e.g. Assets/Scenes/SampleScene.unity)."
                ),
            },
            "duration_seconds": {
                "type": "number",
                "description": "How long the scene is played, in seconds (0.1..600).",
            },
            "timeout_seconds": {
                "type": "integer",
                "description": (
                    "Hard timeout for the Unity process in seconds (10..3600). Must be greater "
                    "than duration_seconds; the process is killed on timeout."
                ),
            },
            "screenshot_path": {
                "type": "string",
                "description": (
                    "Optional .png file to write at the END of the play (e.g. "
                    "Assets/Screenshots/play_end.png)."
                ),
            },
            "check_objects": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional list of GameObject names that must still exist AND be active at "
                    "the end of the play (e.g. [\"Main Camera\", \"Player\"])."
                ),
            },
            "editor_path": {
                "type": "string",
                "description": "Path of the Unity Editor executable (Unity.exe).",
            },
        },
        "required": ["scene_path", "duration_seconds", "timeout_seconds"],
    }

    log_name = "unity_play_mode.log"
    temp_prefix = "aether_play_mode_"
    asset_suffix = ".unity"
    #: Play mode + screenshot butuh render nyata -> tanpa -nographics.
    nographics = False

    # -- status -> pesan ---------------------------------------------------
    @staticmethod
    def _status_reason(status: str, result: Dict[str, Any]) -> str:
        message = _unq(result.get("message"))
        if status == "SCENE_LOAD_FAILED":
            return (
                f"Unity gagal memuat scene '{_unq(result.get('scene'))}' ke play mode"
                f"{': ' + message if message else ''} (status Unity: SCENE_LOAD_FAILED)."
            )
        if status == "TIMEOUT_GUARD":
            return (
                "Play mode melewati batas waktu internal dan dihentikan"
                f"{': ' + message if message else ''} (status Unity: TIMEOUT_GUARD)."
            )
        if status == "SCREENSHOT_FAILED":
            return (
                f"Screenshot akhir play gagal: {message or 'tanpa detail'} "
                "(status Unity: SCREENSHOT_FAILED)."
            )
        if status == "PLAY_EXCEPTION":
            return (
                f"Runner play mode melempar exception: {message or 'tanpa detail'} "
                "(status Unity: PLAY_EXCEPTION)."
            )
        if status == "ERROR":
            return (
                f"Unity melaporkan error: {message or 'tanpa detail'} (status Unity: ERROR)."
            )
        return f"Unity mengembalikan status yang tidak dikenal: {status!r}."

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def _decode_errors(raw: Any) -> List[Dict[str, Any]]:
        """Decode URL-escaped ``errors`` dari script C# (message + stack_trace)."""
        entries: List[Dict[str, Any]] = []
        if not isinstance(raw, list):
            return entries
        for item in raw:
            if not isinstance(item, dict):
                continue
            entries.append(
                {
                    "message": _unq(item.get("message")),
                    "stack_trace": _unq(item.get("stack_trace")),
                    "type": _unq(item.get("type")),
                }
            )
        return entries

    @staticmethod
    def _decode_object_checks(raw: Any) -> List[Dict[str, Any]]:
        """Decode URL-escaped ``object_checks`` dari script C#."""
        entries: List[Dict[str, Any]] = []
        if not isinstance(raw, list):
            return entries
        for item in raw:
            if not isinstance(item, dict):
                continue
            entries.append(
                {
                    "name": _unq(item.get("name")),
                    "found": bool(item.get("found")),
                    "active": bool(item.get("active")),
                    "matches": int(item.get("matches") or 0),
                }
            )
        return entries

    def _temp_dir(self) -> Path:
        return self.bound_root / PLAY_TEMP_DIR_REL.replace("/", "\\")

    @staticmethod
    def _sha256(path: Path) -> str:
        try:
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(chunk)
            return digest.hexdigest()
        except Exception:  # noqa: BLE001 - best effort
            return ""

    @staticmethod
    def _cleanup_temp_assembly(temp_dir: Path) -> None:
        """Hapus folder test PlayMode sementara + ``.meta``-nya (selalu)."""
        meta = temp_dir.with_name(temp_dir.name + ".meta")
        try:
            if temp_dir.is_dir():
                shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception:  # pragma: no cover - best effort
            pass
        try:
            if meta.is_file():
                meta.unlink()
        except Exception:  # pragma: no cover - best effort
            pass

    @staticmethod
    def _cleanup_lockfile(root: Path) -> bool:
        """Hapus sisa ``Temp/UnityLockfile`` setelah Unity mati (True bila dihapus)."""
        lock = Path(root) / "Temp" / "UnityLockfile"
        try:
            if lock.is_file():
                lock.unlink()
                return True
        except Exception:  # noqa: BLE001 - best effort
            return False
        return False

    @staticmethod
    def _parse_test_results(results_xml: Path) -> Dict[str, Any]:
        """Ringkasan singkat ``-testResults`` XML (read-only, best effort)."""
        summary: Dict[str, Any] = {}
        try:
            if not results_xml.is_file():
                return summary
            root = ElementTree.parse(str(results_xml)).getroot()
            for key in ("total", "passed", "failed", "result", "duration"):
                value = root.get(key)
                if value is not None:
                    summary[key] = value
        except Exception:  # noqa: BLE001 - best effort
            return summary
        return summary

    @staticmethod
    def _validate_duration(value: Any) -> Tuple[Optional[float], str]:
        if isinstance(value, bool) or value is None:
            return None, "argumen 'duration_seconds' wajib berupa angka (detik)."
        try:
            number = float(value)
        except Exception:  # noqa: BLE001
            return None, "argumen 'duration_seconds' wajib berupa angka (detik)."
        if number != number or number in (float("inf"), float("-inf")):
            return None, "argumen 'duration_seconds' harus angka finite."
        if number < PLAY_MIN_DURATION or number > PLAY_MAX_DURATION:
            return (
                None,
                f"argumen 'duration_seconds' harus di antara {PLAY_MIN_DURATION:g} dan "
                f"{PLAY_MAX_DURATION:g} detik (dapat {number:g}).",
            )
        return number, ""

    @staticmethod
    def _validate_timeout(value: Any, duration: float) -> Tuple[Optional[int], str]:
        if isinstance(value, bool) or value is None:
            return None, "argumen 'timeout_seconds' wajib berupa bilangan bulat (detik)."
        try:
            number = float(value)
        except Exception:  # noqa: BLE001
            return None, "argumen 'timeout_seconds' wajib berupa bilangan bulat (detik)."
        if number != number or number in (float("inf"), float("-inf")):
            return None, "argumen 'timeout_seconds' harus angka finite."
        if number != int(number):
            return None, "argumen 'timeout_seconds' harus bilangan bulat (detik)."
        integer = int(number)
        if integer < PLAY_MIN_TIMEOUT or integer > PLAY_MAX_TIMEOUT:
            return (
                None,
                f"argumen 'timeout_seconds' harus di antara {PLAY_MIN_TIMEOUT} dan "
                f"{PLAY_MAX_TIMEOUT} detik (dapat {integer}).",
            )
        if integer <= duration:
            return (
                None,
                f"argumen 'timeout_seconds' ({integer}s) harus LEBIH BESAR dari "
                f"'duration_seconds' ({duration:g}s) supaya play tidak dipotong.",
            )
        return integer, ""

    @staticmethod
    def _normalize_check_objects(value: Any) -> Tuple[Optional[List[str]], str]:
        if value is None:
            return [], ""
        raw = value
        if isinstance(raw, str):  # toleran: satu nama atau "A,B"
            raw = [part for part in raw.replace(";", ",").split(",")]
        if not isinstance(raw, (list, tuple)):
            return None, (
                "argumen 'check_objects' harus berupa daftar nama GameObject "
                "(contoh: [\"Main Camera\", \"Player\"])."
            )
        names: List[str] = []
        for item in raw:
            if not isinstance(item, str):
                return None, "setiap isi 'check_objects' harus berupa nama GameObject (string)."
            name = item.strip()
            if not name:
                continue
            if name not in names:
                names.append(name)
        return names, ""

    # -- entry point -------------------------------------------------------
    def execute(self, **arguments: Any) -> Any:
        scene = self._resolve(arguments.get("scene_path"), argument="scene_path")
        context: Dict[str, Any] = {"scene": scene.as_posix()}

        # --- validasi durasi + timeout (SEBELUM Unity dijalankan) ----------
        duration, failure = self._validate_duration(arguments.get("duration_seconds"))
        if failure or duration is None:
            return self._error(f"Argumen tidak valid: {failure} Unity TIDAK dijalankan.", **context)
        context["duration_seconds"] = duration

        timeout, failure = self._validate_timeout(
            arguments.get("timeout_seconds"), duration
        )
        if failure or timeout is None:
            return self._error(f"Argumen tidak valid: {failure} Unity TIDAK dijalankan.", **context)
        context["timeout_seconds"] = timeout

        check_objects, failure = self._normalize_check_objects(arguments.get("check_objects"))
        if check_objects is None:
            return self._error(f"Argumen tidak valid: {failure} Unity TIDAK dijalankan.", **context)
        if check_objects:
            context["check_objects"] = check_objects[:40]

        # --- scene guard (read-only) SEBELUM Unity dijalankan --------------
        failure_payload = self._check_scene(scene, context)
        if failure_payload is not None:
            return failure_payload
        scene_sha_before = self._sha256(scene)
        scene_size_before = scene.stat().st_size

        # --- screenshot_path opsional -------------------------------------
        screenshot_path: Optional[str] = None
        screenshot_file: Optional[Path] = None
        raw_shot = arguments.get("screenshot_path")
        if raw_shot is not None and str(raw_shot).strip():
            screenshot_file = self._resolve(raw_shot, argument="screenshot_path")
            context["screenshot_path"] = screenshot_file.as_posix()
            if screenshot_file.suffix.lower() != ".png":
                return self._error(
                    f"File '{screenshot_file.name}' bukan file .png — {self._short_name} hanya "
                    "menyimpan screenshot .png.",
                    **context,
                )
            deny = self._deny_reason(screenshot_file)
            if deny:
                return self._error(deny, **context)
            if screenshot_file.exists() and screenshot_file.is_dir():
                return self._error(
                    f"screenshot_path menunjuk ke folder, bukan file PNG: "
                    f"{screenshot_file.as_posix()}",
                    **context,
                )
            screenshot_path = screenshot_file.resolve().as_posix()

        unknown = [
            key
            for key in arguments
            if key
            not in {
                "scene_path",
                "duration_seconds",
                "timeout_seconds",
                "screenshot_path",
                "check_objects",
                "editor_path",
            }
        ]
        if unknown:
            return self._error(
                f"Argumen '{unknown[0]}' tidak dikenal untuk {self._short_name} — pakai salah "
                "satu dari: scene_path, duration_seconds, timeout_seconds, screenshot_path, "
                "check_objects, editor_path.",
                **context,
            )

        editor, failure_payload = self._resolve_editor(arguments, context)
        if failure_payload is not None:
            return failure_payload
        lock_reason = _unity_lock_message(self.bound_root)
        if lock_reason:
            return self._error(lock_reason, **context)
        blocked = _unity_launch_block_reason(self.bound_root)
        if blocked:
            return self._error(blocked, **context)

        run = self._invoke_play(editor=editor, context=context, duration=duration,
                                timeout=timeout, screenshot_path=screenshot_path,
                                check_objects=check_objects)
        setup_error = str(run.get("setup_error") or "")
        if setup_error:
            return self._error(setup_error, **context)

        # --- TIMEOUT: Unity sudah dimatikan, laporkan dengan jelas ---------
        if run.get("timed_out"):
            return self._error(
                f"TIMEOUT: play mode '{scene.as_posix()}' tidak selesai dalam "
                f"{timeout} detik — proses Unity DIMATIKAN (taskkill /F /T). "
                "File sementara + Temp/UnityLockfile sudah dibersihkan.",
                unity_status="TIMEOUT",
                command=run.get("command"),
                killed=bool(run.get("killed")),
                cleanup=run.get("cleanup"),
                log_tail=run.get("log_tail") or [],
                **context,
            )

        status, error_payload = self._outcome(
            run,
            context=context,
            status_reason=lambda st, res: self._status_reason(st, res),
        )
        if error_payload is not None:
            return error_payload

        result = run.get("result") or {}
        played = float(result.get("played_seconds") or 0.0)
        frames = int(result.get("frames") or 0)
        errors = self._decode_errors(result.get("errors"))
        object_checks = self._decode_object_checks(result.get("object_checks"))
        missing = [
            _unq(item) for item in (result.get("missing_objects") or []) if str(item).strip()
        ]
        inactive = [
            _unq(item) for item in (result.get("inactive_objects") or []) if str(item).strip()
        ]

        problems: List[str] = []
        if played <= 0.0:
            problems.append("durasi play terukur 0 detik (play mode tidak benar-benar jalan)")
        if frames <= 0:
            problems.append("0 frame tercatat selama play")
        if screenshot_file is not None:
            if not screenshot_file.is_file():
                problems.append(f"screenshot tidak ditemukan di {screenshot_file.as_posix()}")
            else:
                expected = int(result.get("screenshot_bytes") or 0)
                actual = screenshot_file.stat().st_size
                if expected and actual != expected:
                    problems.append(
                        f"ukuran screenshot {actual} byte, Unity melaporkan {expected} byte"
                    )
                if actual <= 0:
                    problems.append("screenshot kosong (0 byte)")
        scene_size_after = scene.stat().st_size
        scene_sha_after = self._sha256(scene)
        if scene_sha_after != scene_sha_before or scene_size_after != scene_size_before:
            problems.append(
                "file scene BERUBAH setelah play mode "
                f"({scene_size_before} -> {scene_size_after} byte) padahal play mode tidak "
                "boleh menyimpan scene"
            )
        cleanup = run.get("cleanup") or {}
        if cleanup.get("temp_assembly_left"):
            problems.append(
                f"folder sementara {PLAY_TEMP_DIR_REL} masih ada setelah Unity selesai"
            )
        if problems:
            return self._error(
                f"Verifikasi {self._short_name} gagal: " + "; ".join(problems),
                unity_status=status,
                unity_result=result,
                log_tail=run.get("log_tail") or [],
                **context,
            )

        had_errors = bool(errors) or bool(missing) or bool(inactive)
        if had_errors:
            detail: List[str] = []
            if errors:
                detail.append(f"{len(errors)} error/exception selama play")
            if missing:
                detail.append("object tidak ditemukan: " + ", ".join(missing))
            if inactive:
                detail.append("object tidak aktif: " + ", ".join(inactive))
            play_status = "played_with_errors"
            message = (
                f"Play mode '{scene.as_posix()}' selesai ({played:.3f}s, {frames} frame) TAPI "
                + "; ".join(detail)
                + "."
            )
        else:
            play_status = "ok"
            message = (
                f"Play mode '{scene.as_posix()}' selesai BERSIH ({played:.3f}s, {frames} frame)."
            )

        payload: Dict[str, Any] = {
            "status": play_status,
            "tool": self.name,
            "success": not had_errors,
            "play_completed": True,
            "had_errors": had_errors,
            "message": message,
            "scene": scene.as_posix(),
            "scene_sha256_before": scene_sha_before,
            "scene_sha256_after": scene_sha_after,
            "scene_unchanged": scene_sha_after == scene_sha_before,
            "scene_size_before": scene_size_before,
            "scene_size_after": scene_size_after,
            "scene_saved": False,
            "duration_seconds": duration,
            "duration_seconds_requested": duration,
            "played_seconds": played,
            "frames": frames,
            "frame_count": frames,
            "error_count": int(result.get("error_count") or len(errors)),
            "errors": errors,
            "object_checks": object_checks,
            "missing_objects": missing,
            "inactive_objects": inactive,
            "check_objects": check_objects,
            "screenshot_path": screenshot_path,
            "screenshot_bytes": (
                screenshot_file.stat().st_size if screenshot_file is not None
                and screenshot_file.is_file() else 0
            ),
            "timeout_seconds": timeout,
            "unity_status": status,
            "unity_result": result,
            "test_results": run.get("test_results") or {},
            "cleanup": cleanup,
            "temp_assembly_removed": not bool(cleanup.get("temp_assembly_left")),
            "lockfile_removed": bool(cleanup.get("lockfile_removed")),
            "command": run.get("command"),
            "returncode": run.get("returncode"),
            "log_tail": run.get("log_tail") or [],
            "verified": True,
            "unity_launched": True,
        }
        return payload

    # -- Unity invocation (own killable runner) ---------------------------
    def _invoke_play(
        self,
        *,
        editor: Path,
        context: Dict[str, Any],
        duration: float,
        timeout: int,
        screenshot_path: Optional[str],
        check_objects: List[str],
    ) -> Dict[str, Any]:
        """Tulis paket test PlayMode sementara, jalankan Unity, bersihkan lagi."""
        root = self.bound_root
        temp_dir = Path(tempfile.mkdtemp(prefix=self.temp_prefix))
        log_path = temp_dir / self.log_name
        result_path = temp_dir / "play_mode.result.json"
        results_xml = temp_dir / "results.xml"

        assembly_dir = root / PLAY_TEMP_DIR_REL.replace("/", "\\")
        cleanup: Dict[str, Any] = {
            "temp_assembly_removed": False,
            "temp_assembly_left": False,
            "lockfile_removed": False,
        }
        try:
            assembly_dir.mkdir(parents=True, exist_ok=True)
            (assembly_dir / PLAY_ASMDEF_NAME).write_text(
                _PLAY_ASMDEF_TEMPLATE, encoding="utf-8"
            )
            (assembly_dir / PLAY_SCRIPT_NAME).write_text(
                _build_play_script(
                    result_path=str(result_path),
                    scene_arg=self._asset_arg(Path(context["scene"])),
                    duration_seconds=duration,
                    timeout_guard_seconds=max(10.0, float(timeout) - duration - 5.0),
                    screenshot_path=screenshot_path,
                    check_objects=check_objects,
                ),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            self._cleanup_temp_assembly(assembly_dir)
            shutil.rmtree(temp_dir, ignore_errors=True)
            return {
                "setup_error": (
                    "Gagal menulis paket test PlayMode sementara: "
                    f"{type(exc).__name__}: {exc}"
                )
            }

        command = [
            str(editor),
            "-batchmode",
            "-projectPath",
            str(root),
            "-runTests",
            "-testPlatform",
            "PlayMode",
            "-testResults",
            str(results_xml),
            "-logFile",
            str(log_path),
        ]
        outcome: Dict[str, Any] = {}
        try:
            try:
                outcome = _run_play_unity(command, timeout)
            except Exception as exc:  # noqa: BLE001 - dilaporkan sebagai error tool
                outcome = {
                    "setup_error": (
                        f"Unity CLI gagal dijalankan: {type(exc).__name__}: {exc}"
                    )
                }
            result = self._read_result(result_path)
            log_tail = self._log_tail(log_path, limit=40)
            test_results = self._parse_test_results(results_xml)
        finally:
            self._cleanup_temp_assembly(assembly_dir)
            cleanup["temp_assembly_removed"] = not assembly_dir.exists()
            cleanup["temp_assembly_left"] = assembly_dir.exists()
            cleanup["lockfile_removed"] = self._cleanup_lockfile(root)
            shutil.rmtree(temp_dir, ignore_errors=True)

        if outcome.get("setup_error"):
            return {"setup_error": outcome["setup_error"], "cleanup": cleanup}

        timed_out = bool(outcome.get("timed_out"))
        cli_error = ""
        if timed_out:
            cli_error = (
                f"Unity CLI timeout setelah {timeout} detik (proses DIMATIKAN)."
            )
        return {
            "setup_error": "",
            "command": command,
            "returncode": outcome.get("returncode"),
            "timed_out": timed_out,
            "killed": timed_out,
            "cli_error": cli_error,
            "result": result,
            "log_tail": log_tail,
            "test_results": test_results,
            "cleanup": cleanup,
        }


def build_play_mode_tool(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> BaseTool:
    """Instantiate the play mode tool ``unity3d.coder.play_mode``."""
    if root is not None:
        set_injected_root(root)
    return PlayModeTool(service, root=root)
