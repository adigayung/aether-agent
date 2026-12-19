"""BlenderCoder service (v0.2.0) — locate, probe and run scripts headless.

Operations:

* :meth:`BlenderCoderService.status` — locate ``blender.exe`` in a
  deterministic order (env ``AETHER_BLENDER_EXE`` -> standard "Blender
  Foundation" install dirs, highest version first -> ``PATH``) and probe it
  with ``--background --version``;
* :meth:`BlenderCoderService.run_script` — the shared pattern for **every**
  future Blender tool: write the script to a temp file, run
  ``blender --background --python <script> -- <args...>`` with a hard timeout,
  and read the JSON block the script prints between marker lines;
* :meth:`BlenderCoderService.inspect` — read a 3D file (FBX/OBJ/GLTF/GLB/
  BLEND) and report its contents. Never writes to the inspected file.

Hard guarantees:

* importing this module has **no side effects**;
* the Blender process is always started headless (``--background``) and is
  killed when it overruns the timeout (pattern of
  ``Unity3dCoderService._kill_process``);
* every failure is returned as ``{"status": "error", ...}`` — no raw
  subprocess traceback reaches the Agent.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: Tool namespace used by the payloads.
NAMESPACE = "blender.coder."

#: Environment variable that overrides the Blender executable path.
ENV_BLENDER_EXE = "AETHER_BLENDER_EXE"

#: Default timeout (seconds) for a headless Blender call.
DEFAULT_TIMEOUT = 60

#: Markers the in-Blender script prints around its JSON payload. Must match
#: ``scripts/inspect_model.py``.
JSON_BEGIN = "<<<BLENDERCODER_JSON_BEGIN>>>"
JSON_END = "<<<BLENDERCODER_JSON_END>>>"

#: 3D formats ``blender.coder.inspect`` accepts.
SUPPORTED_FORMATS = (".fbx", ".obj", ".gltf", ".glb", ".blend")

#: Target formats ``blender.coder.convert`` can write.
SUPPORTED_OUTPUT_FORMATS = (".fbx", ".glb", ".obj", ".blend")

#: Shorthand target formats for ``blender.coder.batch_convert``.
TARGET_FORMATS = (".fbx", ".glb", ".obj", ".blend")

#: Map types accepted by ``blender.coder.texture_assign``.
TEXTURE_ASSIGN_MAPS = (
    "base_color",
    "roughness",
    "metallic",
    "normal",
    "emission",
)

#: Directory holding the in-Blender scripts (sibling of ``services/``).
SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"

#: ``Blender 5.3.1`` (or ``Blender 4.2.0 Alpha``) -> version string.
_VERSION_RE = re.compile(r"Blender\s+([0-9][0-9A-Za-z._+\-]*)")


def _run_blender_cli(command: List[str], timeout: int) -> Any:  # noqa: ARG001
    """Run headless Blender CLI (thin wrapper so tests can mock it)."""
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout)


class BlenderCoderService:
    """Locate + probe the local Blender installation (nothing else yet)."""

    def __init__(
        self,
        blender_path: str = "",
        timeout: int = DEFAULT_TIMEOUT,
        storage: Any = None,
        extension_id: str = "",
        root: Any = None,
    ) -> None:
        self._blender_path = str(blender_path or "").strip()
        try:
            self._timeout = int(timeout)
        except Exception:  # noqa: BLE001 - config aneh tidak boleh crash
            self._timeout = DEFAULT_TIMEOUT
        if self._timeout <= 0:
            self._timeout = DEFAULT_TIMEOUT
        self._storage = storage
        self._extension_id = extension_id
        #: Workspace root used to resolve relative paths (set by the tool layer).
        self._root = Path(root) if root is not None else None

    def with_root(self, root: Any) -> "BlenderCoderService":
        """Return a copy of this service bound to ``root`` (per-task workspace)."""
        clone = type(self)(
            blender_path=self._blender_path,
            timeout=self._timeout,
            storage=self._storage,
            extension_id=self._extension_id,
            root=root,
        )
        return clone

    # ------------------------------------------------------------------
    # Locating blender.exe
    # ------------------------------------------------------------------
    @staticmethod
    def _version_key(name: str) -> Tuple[int, ...]:
        """``'Blender 5.3'`` -> ``(5, 3)`` for sorting (highest wins)."""
        numbers = re.findall(r"\d+", name)
        return tuple(int(n) for n in numbers[:3]) or (0,)

    def _standard_install_candidates(self) -> List[Path]:
        """Every ``<Program Files>/Blender Foundation/Blender */blender.exe``."""
        roots: List[Path] = []
        for env_key, default in (
            ("PROGRAMFILES", r"C:\Program Files"),
            ("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        ):
            value = os.environ.get(env_key, "").strip() or default
            roots.append(Path(value))
        found: List[Path] = []
        seen = set()
        for root in roots:
            base = root / "Blender Foundation"
            try:
                if not base.is_dir():
                    continue
                children = [p for p in base.iterdir() if p.is_dir()]
            except OSError:
                continue
            children.sort(key=lambda p: self._version_key(p.name), reverse=True)
            for folder in children:
                exe = folder / "blender.exe"
                key = str(exe).lower()
                if exe.is_file() and key not in seen:
                    seen.add(key)
                    found.append(exe)
        return found

    def _locate(self) -> Tuple[Optional[Path], str, List[str]]:
        """Locate the Blender executable.

        Returns ``(path, source, tried)`` where ``tried`` lists every location
        that was checked (for the "not found" error message).
        """
        tried: List[str] = []

        # 1. Explicit override: env AETHER_BLENDER_EXE (and config key).
        for source, raw in (
            ("env:" + ENV_BLENDER_EXE, os.environ.get(ENV_BLENDER_EXE, "")),
            ("config:blender_path", self._blender_path),
        ):
            value = str(raw or "").strip()
            if not value:
                continue
            candidate = Path(value)
            tried.append(f"{source} -> {value}")
            if candidate.is_file():
                return candidate, source, tried

        # 2. Standard Blender Foundation install dirs (highest version first).
        for exe in self._standard_install_candidates():
            tried.append(f"standard install -> {exe}")
            return exe, "standard_install", tried

        # 3. PATH.
        which = shutil.which("blender")
        if which:
            tried.append(f"PATH -> {which}")
            return Path(which), "PATH", tried
        tried.append("PATH -> blender (tidak ditemukan)")

        return None, "", tried

    # ------------------------------------------------------------------
    # Probing
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_version(output: str) -> str:
        match = _VERSION_RE.search(output or "")
        return match.group(1) if match else ""

    @staticmethod
    def _kill_process(process: Any) -> None:
        """Kill a Blender process that overran the timeout (best effort)."""
        try:
            process.kill()
        except Exception:  # pragma: no cover - best effort
            pass
        try:
            process.wait(timeout=10)
        except Exception:  # pragma: no cover - best effort
            pass

    def status(self) -> Dict[str, Any]:
        """Locate Blender and probe it headless (``--background --version``)."""
        tool = NAMESPACE + "status"
        exe, source, tried = self._locate()

        if exe is None:
            return {
                "status": "error",
                "tool": tool,
                "available": False,
                "blender_path": "",
                "version": "",
                "searched": tried,
                "reason": (
                    "Blender tidak ditemukan. Jalur yang sudah dicoba: "
                    + "; ".join(tried)
                    + ". Set variabel lingkungan "
                    f"{ENV_BLENDER_EXE}=C:\\\\Program Files\\\\Blender Foundation"
                    "\\\\Blender 5.3\\\\blender.exe (atau isi config 'blender_path') "
                    "lalu coba lagi."
                ),
            }

        command = [str(exe), "--background", "--version"]
        try:
            completed = _run_blender_cli(command, self._timeout)
        except subprocess.TimeoutExpired:
            return {
                "status": "timeout",
                "tool": tool,
                "available": False,
                "blender_path": str(exe),
                "version": "",
                "source": source,
                "timeout": self._timeout,
                "reason": (
                    f"Blender tidak menjawab dalam {self._timeout} detik "
                    f"({exe}); proses dihentikan."
                ),
            }
        except Exception as exc:  # noqa: BLE001 - never leak raw subprocess error
            return {
                "status": "error",
                "tool": tool,
                "available": False,
                "blender_path": str(exe),
                "version": "",
                "source": source,
                "reason": (
                    f"Gagal menjalankan Blender headless ({exe}): "
                    f"{type(exc).__name__}: {exc}. Periksa apakah file bisa "
                    f"dijalankan, atau set {ENV_BLENDER_EXE} ke path lain."
                ),
            }

        stdout = getattr(completed, "stdout", "") or ""
        stderr = getattr(completed, "stderr", "") or ""
        returncode = getattr(completed, "returncode", None)
        version = self._parse_version(stdout + "\n" + stderr)

        if returncode not in (0, None):
            return {
                "status": "error",
                "tool": tool,
                "available": False,
                "blender_path": str(exe),
                "version": version,
                "source": source,
                "exit_code": returncode,
                "reason": (
                    f"Blender dijalankan headless tetapi keluar dengan kode "
                    f"{returncode} ({exe})."
                ),
            }

        return {
            "status": "ok",
            "tool": tool,
            "available": True,
            "blender_path": str(exe),
            "version": version or "unknown",
            "version_raw": (stdout or stderr).strip().splitlines()[0]
            if (stdout or stderr).strip()
            else "",
            "source": source,
            "exit_code": returncode,
        }

    # ------------------------------------------------------------------
    # Shared pattern: run a Python script inside headless Blender
    # ------------------------------------------------------------------
    @staticmethod
    def _extract_json_payload(output: str) -> Tuple[Optional[Dict[str, Any]], str]:
        """Pull the marked JSON block out of Blender's mixed stdout.

        Returns ``(payload, message)``. ``payload`` is ``None`` when no
        complete, parseable block was found; ``message`` then explains why.
        """
        text = output or ""
        start = text.find(JSON_BEGIN)
        if start == -1:
            return None, (
                "Script tidak mencetak hasil berpenanda (penanda awal "
                f"'{JSON_BEGIN}' tidak ditemukan)."
            )
        end = text.find(JSON_END, start + len(JSON_BEGIN))
        if end == -1:
            return None, (
                "Hasil script terpotong: penanda akhir "
                f"'{JSON_END}' tidak ditemukan (kemungkinan Blender berhenti "
                "sebelum script selesai)."
            )
        body = text[start + len(JSON_BEGIN) : end].strip()
        if not body:
            return None, "Blok JSON dari script kosong."
        try:
            payload = json.loads(body)
        except Exception as exc:  # noqa: BLE001 - never leak raw traceback
            return None, (
                "JSON dari script tidak bisa dibaca: "
                f"{type(exc).__name__}: {exc}"
            )
        if not isinstance(payload, dict):
            return None, "JSON dari script bukan object."
        return payload, ""

    def _script_path(self, script: str) -> Optional[Path]:
        """Resolve ``script`` — either a path to an existing file or Python source."""
        candidate = Path(str(script))
        if candidate.is_file():
            return candidate
        sibling = SCRIPTS_DIR / str(script)
        if sibling.is_file():
            return sibling
        return None

    def run_script(
        self,
        script: str,
        arguments: Optional[Sequence[Any]] = None,
        timeout: Optional[int] = None,
        tool: str = "",
    ) -> Dict[str, Any]:
        """Run a Python script inside headless Blender and return its JSON.

        ``script`` is either the source code itself or the name/path of a file
        (e.g. ``"inspect_model.py"``). The source is written to a temp file and
        Blender is started as::

            blender --background --python <temp script> -- <arguments...>

        The script is expected to print its result as JSON between
        :data:`JSON_BEGIN` and :data:`JSON_END`, so it can be separated from
        Blender's own output. Returns ``{"ok": True, "payload": {...}}`` or
        ``{"ok": False, "status": ..., "reason": ...}`` — never a raw traceback.
        """
        tool = tool or (NAMESPACE + "run")
        limit = self._timeout if timeout is None else int(timeout)

        source = ""
        resolved = self._script_path(script)
        if resolved is not None:
            try:
                source = resolved.read_text(encoding="utf-8")
            except OSError as exc:
                return {
                    "ok": False,
                    "status": "error",
                    "tool": tool,
                    "reason": f"Gagal membaca script '{resolved}': {exc}",
                }
        else:
            source = str(script or "")
        if not source.strip():
            return {
                "ok": False,
                "status": "error",
                "tool": tool,
                "reason": "Script Blender kosong / tidak ditemukan.",
            }

        exe, source_kind, tried = self._locate()
        if exe is None:
            return {
                "ok": False,
                "status": "error",
                "tool": tool,
                "blender_path": "",
                "searched": tried,
                "reason": (
                    "Blender tidak ditemukan. Jalur yang sudah dicoba: "
                    + "; ".join(tried)
                    + f". Set variabel lingkungan {ENV_BLENDER_EXE} lalu coba lagi."
                ),
            }

        temp_path = ""
        try:
            handle = tempfile.NamedTemporaryFile(
                mode="w", suffix=".py", delete=False, encoding="utf-8"
            )
            handle.write(source)
            handle.close()
            temp_path = handle.name
        except OSError as exc:
            return {
                "ok": False,
                "status": "error",
                "tool": tool,
                "blender_path": str(exe),
                "reason": f"Gagal menulis script sementara: {exc}",
            }

        command = [str(exe), "--background", "--python", temp_path]
        extra = [str(arg) for arg in (arguments or [])]
        if extra:
            command.append("--")
            command.extend(extra)

        try:
            completed = _run_blender_cli(command, limit)
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "status": "timeout",
                "tool": tool,
                "blender_path": str(exe),
                "source": source_kind,
                "timeout": limit,
                "reason": (
                    f"Script Blender tidak selesai dalam {limit} detik "
                    f"({exe}); proses dihentikan."
                ),
            }
        except Exception as exc:  # noqa: BLE001 - never leak raw subprocess error
            return {
                "ok": False,
                "status": "error",
                "tool": tool,
                "blender_path": str(exe),
                "source": source_kind,
                "reason": (
                    f"Gagal menjalankan Blender headless ({exe}): "
                    f"{type(exc).__name__}: {exc}."
                ),
            }
        finally:
            if temp_path:
                try:
                    os.unlink(temp_path)
                except OSError:  # pragma: no cover - best effort
                    pass

        stdout = getattr(completed, "stdout", "") or ""
        stderr = getattr(completed, "stderr", "") or ""
        returncode = getattr(completed, "returncode", None)
        payload, parse_problem = self._extract_json_payload(stdout + "\n" + stderr)

        if payload is None:
            return {
                "ok": False,
                "status": "error",
                "tool": tool,
                "blender_path": str(exe),
                "source": source_kind,
                "exit_code": returncode,
                "reason": (
                    parse_problem
                    + " Blender mungkin gagal memulai script atau file 3D "
                    "bermasalah."
                ),
            }

        if payload.get("ok") is False:
            detail = str(payload.get("error") or "tanpa keterangan")
            return {
                "ok": False,
                "status": "error",
                "tool": tool,
                "blender_path": str(exe),
                "source": source_kind,
                "exit_code": returncode,
                "error_type": payload.get("error_type", ""),
                "where": payload.get("where", ""),
                "reason": f"Script Blender gagal: {payload.get('error_type') or 'Error'}: {detail}",
            }

        return {
            "ok": True,
            "status": "ok",
            "tool": tool,
            "blender_path": str(exe),
            "source": source_kind,
            "exit_code": returncode,
            "payload": payload.get("report", payload),
        }

    # ------------------------------------------------------------------
    # blender.coder.inspect
    # ------------------------------------------------------------------
    def inspect(self, path: str = "", **_: Any) -> Dict[str, Any]:
        """Read a 3D file and report its contents (never modifies the file)."""
        tool = NAMESPACE + "inspect"
        raw = str(path or "").strip()
        if not raw:
            return {
                "status": "error",
                "tool": tool,
                "reason": (
                    "Path file 3D wajib diisi (mis. 'model.fbx'). Format yang "
                    "didukung: " + ", ".join(SUPPORTED_FORMATS) + "."
                ),
            }

        target = Path(raw)
        if self._root is not None and not target.is_absolute():
            target = Path(self._root) / target
        try:
            target = target.expanduser().resolve()
        except OSError:  # pragma: no cover - resolve rarely fails
            target = target.absolute()

        if not target.exists():
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "reason": (
                    f"File tidak ditemukan: {target}. Periksa path-nya lalu "
                    "coba lagi."
                ),
            }
        if not target.is_file():
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "reason": f"Path bukan file: {target}.",
            }

        ext = target.suffix.lower()
        if ext not in SUPPORTED_FORMATS:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "format": ext,
                "supported_formats": list(SUPPORTED_FORMATS),
                "reason": (
                    f"Format '{ext or '(tanpa ekstensi)'}' tidak didukung. "
                    "Format yang didukung: " + ", ".join(SUPPORTED_FORMATS) + "."
                ),
            }

        result = self.run_script(
            "inspect_model.py", arguments=[str(target)], tool=tool
        )
        if not result.get("ok"):
            return {
                "status": result.get("status", "error"),
                "tool": tool,
                "file": str(target),
                "format": ext,
                "reason": result.get("reason", "Gagal membaca file 3D."),
            }

        report = result.get("payload") or {}
        report_out: Dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "file": str(target),
            "format": ext,
            "readonly": True,
        }
        report_out.update(report)
        report_out["file"] = str(target)
        report_out["format"] = ext
        return report_out

    # ------------------------------------------------------------------
    # Shared input validation for the read-only 3D tools
    # ------------------------------------------------------------------
    def _resolve_3d_file(self, path: str, tool: str):
        """Resolve + validate ``path``; returns ``(target, ext, error)``."""
        raw = str(path or "").strip()
        if not raw:
            return None, "", {
                "status": "error",
                "tool": tool,
                "reason": (
                    "Path file 3D wajib diisi (mis. 'model.fbx'). Format yang "
                    "didukung: " + ", ".join(SUPPORTED_FORMATS) + "."
                ),
            }
        target = Path(raw)
        if self._root is not None and not target.is_absolute():
            target = Path(self._root) / target
        try:
            target = target.expanduser().resolve()
        except OSError:  # pragma: no cover
            target = target.absolute()
        if not target.exists():
            return None, "", {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "reason": (
                    f"File tidak ditemukan: {target}. Periksa path-nya lalu "
                    "coba lagi."
                ),
            }
        if not target.is_file():
            return None, "", {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "reason": f"Path bukan file: {target}.",
            }
        ext = target.suffix.lower()
        if ext not in SUPPORTED_FORMATS:
            return None, ext, {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "format": ext,
                "supported_formats": list(SUPPORTED_FORMATS),
                "reason": (
                    f"Format '{ext or '(tanpa ekstensi)'}' tidak didukung. "
                    "Format yang didukung: " + ", ".join(SUPPORTED_FORMATS) + "."
                ),
            }
        return target, ext, None

    # ------------------------------------------------------------------
    # blender.coder.thumbnail
    # ------------------------------------------------------------------
    def thumbnail(
        self,
        path: str = "",
        output_dir: str = "",
        size: Any = 512,
        **_: Any,
    ) -> Dict[str, Any]:
        """Render four preview PNGs; never modifies the source 3D file."""
        tool = NAMESPACE + "thumbnail"
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error

        try:
            pixel_size = int(size)
        except Exception:  # noqa: BLE001 - config aneh -> default
            pixel_size = 512
        if pixel_size <= 0:
            pixel_size = 512

        out_raw = str(output_dir or "").strip() or "blender_thumbnails"
        out_path = Path(out_raw)
        if self._root is not None and not out_path.is_absolute():
            out_path = Path(self._root) / out_path
        try:
            out_path = out_path.expanduser().resolve()
        except OSError:  # pragma: no cover
            out_path = out_path.absolute()

        result = self.run_script(
            "thumbnail_model.py",
            arguments=[str(target), str(out_path), str(pixel_size)],
            tool=tool,
        )
        if not result.get("ok"):
            return {
                "status": result.get("status", "error"),
                "tool": tool,
                "file": str(target),
                "format": ext,
                "output_dir": str(out_path),
                "reason": result.get("reason", "Gagal membuat thumbnail."),
            }

        report = result.get("payload") or {}
        report_out: Dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "file": str(target),
            "format": ext,
            "output_dir": str(out_path),
            "readonly": True,
        }
        report_out.update(report)
        report_out["file"] = str(target)
        report_out["format"] = ext
        report_out["output_dir"] = str(out_path)
        return report_out

    # ------------------------------------------------------------------
    # blender.coder.validate
    # ------------------------------------------------------------------
    def validate(self, path: str = "", **_: Any) -> Dict[str, Any]:
        """Deeper read-only validation; issues grouped by severity."""
        tool = NAMESPACE + "validate"
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error

        result = self.run_script(
            "validate_model.py", arguments=[str(target)], tool=tool
        )
        if not result.get("ok"):
            return {
                "status": result.get("status", "error"),
                "tool": tool,
                "file": str(target),
                "format": ext,
                "reason": result.get("reason", "Gagal memvalidasi file 3D."),
            }

        report = result.get("payload") or {}
        report_out: Dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "file": str(target),
            "format": ext,
            "readonly": True,
        }
        report_out.update(report)
        report_out["file"] = str(target)
        report_out["format"] = ext
        return report_out

    # ------------------------------------------------------------------
    # Shared output helpers for export / convert
    # ------------------------------------------------------------------
    def _resolve_output_path(self, output_path: str) -> Optional[Path]:
        raw = str(output_path or "").strip()
        if not raw:
            return None
        target = Path(raw)
        if self._root is not None and not target.is_absolute():
            target = Path(self._root) / target
        try:
            return target.expanduser().resolve()
        except OSError:  # pragma: no cover
            return target.absolute()

    @staticmethod
    def _truthy(value: Any, default: bool = False) -> bool:
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        text = str(value).strip().lower()
        if text in ("1", "true", "yes", "y", "on"):
            return True
        if text in ("0", "false", "no", "n", "off", ""):
            return False
        return default

    def _convert_one(
        self,
        path: str,
        output_path: str,
        overwrite: Any = False,
        bake_anim: Any = True,
        selected_only: Any = False,
        tool: str = "",
    ) -> Dict[str, Any]:
        tool = tool or (NAMESPACE + "convert")
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error

        out_path = self._resolve_output_path(output_path)
        if out_path is None:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "reason": (
                    "output_path wajib diisi. Format tujuan didukung: "
                    + ", ".join(SUPPORTED_OUTPUT_FORMATS)
                    + "."
                ),
            }

        out_ext = out_path.suffix.lower()
        if out_ext not in SUPPORTED_OUTPUT_FORMATS:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_path": str(out_path),
                "format": out_ext,
                "supported_formats": list(SUPPORTED_OUTPUT_FORMATS),
                "reason": (
                    f"Akhiran tujuan '{out_ext or '(tanpa ekstensi)'}' tidak "
                    "didukung. Format tujuan yang didukung: "
                    + ", ".join(SUPPORTED_OUTPUT_FORMATS)
                    + "."
                ),
            }

        if out_path == target:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_path": str(out_path),
                "reason": (
                    "output_path sama dengan file masuk; file asli tidak boleh "
                    "ditimpa. Pilih path keluaran lain."
                ),
            }

        overwrite_flag = self._truthy(overwrite, False)
        if out_path.exists() and not overwrite_flag:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_path": str(out_path),
                "reason": (
                    f"File keluaran sudah ada: {out_path}. Set overwrite=true "
                    "untuk menimpanya."
                ),
            }

        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_path": str(out_path),
                "reason": f"Gagal membuat folder keluaran '{out_path.parent}': {exc}",
            }

        fmt = out_ext.lstrip(".")
        result = self.run_script(
            "export_model.py",
            arguments=[
                str(target),
                str(out_path),
                fmt,
                "1" if self._truthy(bake_anim, True) else "0",
                "1" if self._truthy(selected_only, False) else "0",
            ],
            tool=tool,
        )
        if not result.get("ok"):
            return {
                "status": result.get("status", "error"),
                "tool": tool,
                "file": str(target),
                "format": ext,
                "output_path": str(out_path),
                "reason": result.get("reason", "Gagal mengekspor file 3D."),
            }

        report = result.get("payload") or {}
        out: Dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "file": str(target),
            "format": ext,
            "input": str(target),
            "output_path": str(out_path),
            "output_format": out_ext,
        }
        out.update(report)
        out["file"] = str(target)
        out["format"] = ext
        out["input"] = str(target)
        out["output_path"] = str(out_path)
        out["output_format"] = out_ext
        return out

    # ------------------------------------------------------------------
    # blender.coder.export_fbx_unity
    # ------------------------------------------------------------------
    def export_fbx_unity(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        bake_anim: Any = True,
        selected_only: Any = False,
        **_: Any,
    ) -> Dict[str, Any]:
        """Import a 3D file and export FBX tuned for Unity (axes/scale)."""
        tool = NAMESPACE + "export_fbx_unity"
        out_path = self._resolve_output_path(output_path)
        if out_path is None:
            target, ext, error = self._resolve_3d_file(path, tool)
            if error is not None:
                return error
            out_path = target.with_suffix(".fbx")
        elif out_path.suffix.lower() != ".fbx":
            out_path = out_path.with_suffix(".fbx")
        return self._convert_one(
            path,
            str(out_path),
            overwrite=overwrite,
            bake_anim=bake_anim,
            selected_only=selected_only,
            tool=tool,
        )

    # ------------------------------------------------------------------
    # blender.coder.export_glb
    # ------------------------------------------------------------------
    def export_glb(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        bake_anim: Any = True,
        selected_only: Any = False,
        **_: Any,
    ) -> Dict[str, Any]:
        """Import a 3D file and export binary glTF (.glb) with textures."""
        tool = NAMESPACE + "export_glb"
        out_path = self._resolve_output_path(output_path)
        if out_path is None:
            target, ext, error = self._resolve_3d_file(path, tool)
            if error is not None:
                return error
            out_path = target.with_suffix(".glb")
        elif out_path.suffix.lower() != ".glb":
            out_path = out_path.with_suffix(".glb")
        return self._convert_one(
            path,
            str(out_path),
            overwrite=overwrite,
            bake_anim=bake_anim,
            selected_only=selected_only,
            tool=tool,
        )

    # ------------------------------------------------------------------
    # blender.coder.convert
    # ------------------------------------------------------------------
    def convert(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        bake_anim: Any = True,
        selected_only: Any = False,
        **_: Any,
    ) -> Dict[str, Any]:
        """Convert a 3D file to the format implied by ``output_path``."""
        tool = NAMESPACE + "convert"
        return self._convert_one(
            path,
            output_path,
            overwrite=overwrite,
            bake_anim=bake_anim,
            selected_only=selected_only,
            tool=tool,
        )

    # ------------------------------------------------------------------
    # blender.coder.batch_convert
    # ------------------------------------------------------------------
    def batch_convert(
        self,
        input_dir: str = "",
        output_dir: str = "",
        format: str = "",
        overwrite: Any = False,
        bake_anim: Any = True,
        **_: Any,
    ) -> Dict[str, Any]:
        """Convert every supported 3D file in ``input_dir`` one by one."""
        tool = NAMESPACE + "batch_convert"
        raw_in = str(input_dir or "").strip()
        if not raw_in:
            return {
                "status": "error",
                "tool": tool,
                "reason": "input_dir wajib diisi.",
            }
        in_path = Path(raw_in)
        if self._root is not None and not in_path.is_absolute():
            in_path = Path(self._root) / in_path
        try:
            in_path = in_path.expanduser().resolve()
        except OSError:  # pragma: no cover
            in_path = in_path.absolute()
        if not in_path.is_dir():
            return {
                "status": "error",
                "tool": tool,
                "input_dir": str(in_path),
                "reason": f"Folder masuk tidak ditemukan / bukan folder: {in_path}.",
            }

        out_raw = str(output_dir or "").strip()
        if not out_raw:
            return {
                "status": "error",
                "tool": tool,
                "input_dir": str(in_path),
                "reason": "output_dir wajib diisi.",
            }
        out_dir = self._resolve_output_path(out_raw)
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {
                "status": "error",
                "tool": tool,
                "input_dir": str(in_path),
                "output_dir": str(out_dir),
                "reason": f"Gagal membuat folder keluaran '{out_dir}': {exc}",
            }

        fmt = "." + str(format or "").strip().lower().lstrip(".")
        if fmt not in TARGET_FORMATS:
            return {
                "status": "error",
                "tool": tool,
                "input_dir": str(in_path),
                "output_dir": str(out_dir),
                "format": fmt or "(kosong)",
                "supported_formats": list(TARGET_FORMATS),
                "reason": (
                    f"Format tujuan '{fmt or '(kosong)'}' tidak didukung. "
                    "Format tujuan yang didukung: "
                    + ", ".join(name.lstrip(".") for name in TARGET_FORMATS)
                    + "."
                ),
            }

        files = sorted(
            item
            for item in in_path.iterdir()
            if item.is_file() and item.suffix.lower() in SUPPORTED_FORMATS
        )
        results: List[Dict[str, Any]] = []
        succeeded = 0
        failed = 0
        for item in files:
            dest = out_dir / (item.stem + fmt)
            outcome = self._convert_one(
                str(item),
                str(dest),
                overwrite=overwrite,
                bake_anim=bake_anim,
                tool=tool,
            )
            if outcome.get("status") == "ok":
                succeeded += 1
                results.append(
                    {
                        "input": str(item),
                        "output": str(dest),
                        "output_name": dest.name,
                        "ok": True,
                        "bytes": outcome.get("output_bytes"),
                    }
                )
            else:
                failed += 1
                results.append(
                    {
                        "input": str(item),
                        "output": str(dest),
                        "output_name": dest.name,
                        "ok": False,
                        "error": outcome.get("reason", "Gagal mengonversi file."),
                    }
                )

        return {
            "status": "ok",
            "tool": tool,
            "input_dir": str(in_path),
            "output_dir": str(out_dir),
            "format": fmt.lstrip("."),
            "files": results,
            "summary": {
                "total": len(files),
                "succeeded": succeeded,
                "failed": failed,
            },
            "succeeded": succeeded,
            "failed": failed,
        }

    # ------------------------------------------------------------------
    # Shared runner for the transform group
    # (fix_transform / fix_origin / normalize_size / center_ground)
    # ------------------------------------------------------------------
    def _transform_one(
        self,
        operation: str,
        path: str,
        output_path: str,
        overwrite: Any = False,
        target_height_m: Any = None,
        mode: Any = "",
        rotation_deg: Any = None,
        tool: str = "",
    ) -> Dict[str, Any]:
        """Run one transform operation in ``scripts/transform_model.py``.

        The source file is only read: the result is exported to the format
        implied by ``output_path`` using the same exporters as ``convert``.
        """
        tool = tool or (NAMESPACE + operation)
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error

        out_path = self._resolve_output_path(output_path)
        if out_path is None:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "reason": (
                    "output_path wajib diisi. Format tujuan didukung: "
                    + ", ".join(SUPPORTED_OUTPUT_FORMATS)
                    + "."
                ),
            }

        out_ext = out_path.suffix.lower()
        if out_ext not in SUPPORTED_OUTPUT_FORMATS:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_path": str(out_path),
                "format": out_ext,
                "supported_formats": list(SUPPORTED_OUTPUT_FORMATS),
                "reason": (
                    f"Akhiran tujuan '{out_ext or '(tanpa ekstensi)'}' tidak "
                    "didukung. Format tujuan yang didukung: "
                    + ", ".join(SUPPORTED_OUTPUT_FORMATS)
                    + "."
                ),
            }

        if out_path == target:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_path": str(out_path),
                "reason": (
                    "output_path sama dengan file masuk; file asli tidak boleh "
                    "ditimpa. Pilih path keluaran lain."
                ),
            }

        overwrite_flag = self._truthy(overwrite, False)
        if out_path.exists() and not overwrite_flag:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_path": str(out_path),
                "reason": (
                    f"File keluaran sudah ada: {out_path}. Set overwrite=true "
                    "untuk menimpanya."
                ),
            }

        height_target: Optional[float] = None
        if operation == "normalize_size":
            if target_height_m is None or (
                isinstance(target_height_m, str) and not target_height_m.strip()
            ):
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        "target_height_m wajib diisi untuk normalize_size dan "
                        "harus lebih besar dari 0 (contoh: 1.75)."
                    ),
                }
            try:
                height_target = float(target_height_m)
            except (TypeError, ValueError):
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        f"target_height_m '{target_height_m}' bukan angka yang "
                        "valid (contoh: 1.75)."
                    ),
                }
            if height_target <= 0:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        "target_height_m harus lebih besar dari 0 (contoh: 1.75)."
                    ),
                }

        origin_mode = str(mode or "feet").strip().lower()
        if operation == "fix_origin" and origin_mode not in ("feet", "center", "bottom"):
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "reason": (
                    f"mode '{mode}' tidak didukung. Pilihan: feet (bawaan), "
                    "center, bottom."
                ),
            }

        rotation_values = ""
        if operation == "fix_transform" and rotation_deg is not None:
            if isinstance(rotation_deg, str):
                raw_parts = [p.strip() for p in rotation_deg.replace(";", ",").split(",")]
                if not rotation_deg.strip():
                    raw_parts = []
            else:
                try:
                    raw_parts = [str(p).strip() for p in rotation_deg]
                except TypeError:
                    raw_parts = []
            if raw_parts:
                if len(raw_parts) != 3:
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            "rotation_deg harus berisi tiga angka derajat X Y Z "
                            "(contoh: [0, 0, 90])."
                        ),
                    }
                try:
                    numbers = [float(p) for p in raw_parts]
                except (TypeError, ValueError):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            f"rotation_deg '{rotation_deg}' berisi nilai yang "
                            "bukan angka derajat."
                        ),
                    }
                rotation_values = ",".join(str(v) for v in numbers)

        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_path": str(out_path),
                "reason": f"Gagal membuat folder keluaran '{out_path.parent}': {exc}",
            }

        fmt = out_ext.lstrip(".")
        script_args = [
            operation,
            str(target),
            str(out_path),
            fmt,
            "" if height_target is None else str(height_target),
            origin_mode,
            rotation_values,
        ]
        result = self.run_script(
            "transform_model.py",
            arguments=script_args,
            tool=tool,
        )
        if not result.get("ok"):
            return {
                "status": result.get("status", "error"),
                "tool": tool,
                "operation": operation,
                "file": str(target),
                "format": ext,
                "output_path": str(out_path),
                "reason": result.get("reason", "Gagal menjalankan operasi transform."),
            }

        report = result.get("payload") or {}
        out: Dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "operation": operation,
            "file": str(target),
            "format": ext,
            "input": str(target),
            "output_path": str(out_path),
            "output_format": out_ext,
            "source_untouched": True,
        }
        out.update(report)
        out["status"] = "ok"
        out["tool"] = tool
        out["operation"] = operation
        out["file"] = str(target)
        out["format"] = ext
        out["input"] = str(target)
        out["output_path"] = str(out_path)
        out["output_format"] = out_ext
        out["source_untouched"] = True
        return out

    # ------------------------------------------------------------------
    # blender.coder.fix_transform
    # ------------------------------------------------------------------
    def fix_transform(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        rotation_deg: Any = None,
        **_: Any,
    ) -> Dict[str, Any]:
        """Apply scale + rotation so scale becomes 1 and rotation 0.

        ``rotation_deg`` (optional, three degrees X Y Z) is applied to the model
        first, before scale and rotation are baked.
        """
        return self._transform_one(
            "fix_transform",
            path,
            output_path,
            overwrite=overwrite,
            rotation_deg=rotation_deg,
            tool=NAMESPACE + "fix_transform",
        )

    # ------------------------------------------------------------------
    # blender.coder.fix_origin
    # ------------------------------------------------------------------
    def fix_origin(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        mode: Any = "feet",
        **_: Any,
    ) -> Dict[str, Any]:
        """Move each mesh origin to an anchor; geometry stays in place.

        ``mode``: ``feet`` (bottom-center, default) | ``center`` (bbox center)
        | ``bottom`` (lowest point of the model).
        """
        return self._transform_one(
            "fix_origin",
            path,
            output_path,
            overwrite=overwrite,
            mode=mode,
            tool=NAMESPACE + "fix_origin",
        )

    # ------------------------------------------------------------------
    # blender.coder.normalize_size
    # ------------------------------------------------------------------
    def normalize_size(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        target_height_m: Any = None,
        **_: Any,
    ) -> Dict[str, Any]:
        """Scale uniformly so the model's Z height equals ``target_height_m``."""
        return self._transform_one(
            "normalize_size",
            path,
            output_path,
            overwrite=overwrite,
            target_height_m=target_height_m,
            tool=NAMESPACE + "normalize_size",
        )

    # ------------------------------------------------------------------
    # blender.coder.center_ground
    # ------------------------------------------------------------------
    def center_ground(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        **_: Any,
    ) -> Dict[str, Any]:
        """Move the model so its bottom-center sits on the world origin."""
        return self._transform_one(
            "center_ground",
            path,
            output_path,
            overwrite=overwrite,
            tool=NAMESPACE + "center_ground",
        )

    # ------------------------------------------------------------------
    # Mesh edit group (cleanup_mesh / decimate / triangulate /
    # smooth_shade / separate_merge) — one shared runner.
    # ------------------------------------------------------------------
    def _mesh_one(
        self,
        operation: str,
        path: str,
        output_path: str,
        overwrite: Any = False,
        merge_distance: Any = None,
        target_triangles: Any = None,
        ratio: Any = None,
        mode: Any = "",
        angle_deg: Any = None,
        voxel_size_m: Any = None,
        method: Any = "",
        margin: Any = None,
        from_name: Any = "",
        to_name: Any = "",
        max_size: Any = None,
        layer_name: Any = "",
        color_hex: Any = "",
        max_influences: Any = None,
        remove_empty: Any = None,
        remove_without_bone: Any = None,
        action_name: Any = "",
        frame_offset: Any = None,
        factor: Any = None,
        anchor_frame: Any = None,
        frame_start: Any = None,
        frame_end: Any = None,
        assign_target: Any = "",
        image_path: Any = "",
        map_type: Any = "base_color",
        pairs: Any = None,
        find_text: Any = "",
        replace_text: Any = "",
        outputs: Any = None,
        tool: str = "",
    ) -> Dict[str, Any]:
        """Run one mesh operation in ``scripts/mesh_model.py``.

        The source file is only read: the result is exported to the format
        implied by ``output_path`` using the same exporters as ``convert``.
        Extra outputs may be given through ``outputs`` (list or single path).
        """
        tool = tool or (NAMESPACE + operation)
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error

        out_list = self._create_outputs(output_path, outputs)
        if not out_list:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "reason": (
                    "output_path wajib diisi. Format tujuan didukung: "
                    + ", ".join(SUPPORTED_OUTPUT_FORMATS)
                    + "."
                ),
            }

        overwrite_flag = self._truthy(overwrite, False)
        for candidate in out_list:
            cand_ext = candidate.suffix.lower()
            if cand_ext not in SUPPORTED_OUTPUT_FORMATS:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "output_path": str(candidate),
                    "format": cand_ext,
                    "supported_formats": list(SUPPORTED_OUTPUT_FORMATS),
                    "reason": (
                        f"Akhiran tujuan "
                        f"'{cand_ext or '(tanpa ekstensi)'}' tidak "
                        "didukung. Format tujuan yang didukung: "
                        + ", ".join(SUPPORTED_OUTPUT_FORMATS)
                        + "."
                    ),
                }
            if candidate == target:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "output_path": str(candidate),
                    "reason": (
                        "output_path sama dengan file masuk; file asli tidak "
                        "boleh ditimpa. Pilih path keluaran lain."
                    ),
                }
            if candidate.exists() and not overwrite_flag:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "output_path": str(candidate),
                    "reason": (
                        f"File keluaran sudah ada: {candidate}. Set "
                        "overwrite=true untuk menimpanya."
                    ),
                }

        def _blank(value: Any) -> bool:
            return value is None or (isinstance(value, str) and not value.strip())

        arg1 = ""
        arg2 = ""
        arg3 = ""
        validated: Dict[str, Any] = {}
        if operation == "cleanup_mesh":
            if _blank(merge_distance):
                md = 0.0001
            else:
                try:
                    md = float(merge_distance)
                except (TypeError, ValueError):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            f"merge_distance '{merge_distance}' bukan angka "
                            "yang valid (contoh: 0.0001)."
                        ),
                    }
                if md <= 0:
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": "merge_distance harus lebih besar dari 0.",
                    }
            arg1 = str(md)
            validated["merge_distance"] = md
        elif operation == "decimate":
            has_target = not _blank(target_triangles)
            has_ratio = not _blank(ratio)
            if not has_target and not has_ratio:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        "decimate butuh TEPAT SATU dari target_triangles atau "
                        "ratio (contoh: target_triangles=500 atau ratio=0.25)."
                    ),
                }
            if has_target and has_ratio:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        "decimate hanya menerima SATU dari target_triangles "
                        "atau ratio, bukan keduanya. Kosongkan salah satu."
                    ),
                }
            if has_target:
                try:
                    tt = int(float(target_triangles))
                except (TypeError, ValueError):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            f"target_triangles '{target_triangles}' bukan "
                            "angka yang valid (contoh: 500)."
                        ),
                    }
                if tt <= 0:
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": "target_triangles harus lebih besar dari 0.",
                    }
                arg1 = str(tt)
                validated["target_triangles"] = tt
            else:
                try:
                    rt = float(ratio)
                except (TypeError, ValueError):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            f"ratio '{ratio}' bukan angka yang valid "
                            "(contoh: 0.25)."
                        ),
                    }
                if not (0 < rt <= 1):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            "ratio harus lebih dari 0 dan tidak lebih dari 1 "
                            "(contoh: 0.25 berarti tersisa seperempat)."
                        ),
                    }
                arg2 = str(rt)
                validated["ratio"] = rt
        elif operation == "smooth_shade":
            smooth_mode = str(mode or "auto").strip().lower()
            if smooth_mode not in ("auto", "smooth", "flat"):
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        f"mode '{mode}' tidak didukung. Pilihan: auto "
                        "(bawaan), smooth, flat."
                    ),
                }
            if _blank(angle_deg):
                ad = 30.0
            else:
                try:
                    ad = float(angle_deg)
                except (TypeError, ValueError):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            f"angle_deg '{angle_deg}' bukan angka yang valid "
                            "(contoh: 30)."
                        ),
                    }
                if ad <= 0 or ad >= 180:
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": "angle_deg harus lebih dari 0 dan kurang dari 180.",
                    }
            arg1 = smooth_mode
            arg2 = str(ad)
            validated["mode"] = smooth_mode
            validated["angle_deg"] = ad
        elif operation == "separate_merge":
            sep_mode = str(mode or "separate_loose").strip().lower()
            if sep_mode not in ("separate_loose", "separate_material", "merge_all"):
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        f"mode '{mode}' tidak didukung. Pilihan: "
                        "separate_loose (bawaan), separate_material, merge_all."
                    ),
                }
            arg1 = sep_mode
            validated["mode"] = sep_mode
        elif operation == "remesh":
            vs = None
            if not _blank(voxel_size_m):
                try:
                    vs = float(voxel_size_m)
                except (TypeError, ValueError):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            f"voxel_size_m '{voxel_size_m}' bukan angka yang "
                            "valid (contoh: 0.01)."
                        ),
                    }
                if vs <= 0:
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            "voxel_size_m harus lebih besar dari 0 (satuan "
                            "meter). Kosongkan untuk hitung otomatis."
                        ),
                    }
                arg1 = str(vs)
            validated["voxel_size_m"] = vs
        elif operation == "uv_unwrap":
            uv_method = str(method or "smart").strip().lower()
            if uv_method not in ("smart", "cube"):
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        f"method '{method}' tidak didukung. Pilihan: smart "
                        "(bawaan), cube."
                    ),
                }
            mg = 0.003
            if not _blank(margin):
                try:
                    mg = float(margin)
                except (TypeError, ValueError):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            f"margin '{margin}' bukan angka yang valid "
                            "(contoh: 0.003)."
                        ),
                    }
                if mg < 0:
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": "margin harus nol atau lebih (contoh: 0.003).",
                    }
            arg1 = uv_method
            arg2 = str(mg)
            validated["method"] = uv_method
            validated["margin"] = mg
        elif operation in ("texture_pack", "texture_resize"):
            bad_outs = [
                str(p) for p in out_list if p.suffix.lower() != ".blend"
            ]
            if bad_outs:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "output_path": ", ".join(bad_outs),
                    "format": ", ".join(
                        sorted({Path(b).suffix.lower() for b in bad_outs})
                    ),
                    "reason": (
                        f"{operation} hanya menerima output .blend "
                        f"(diminta: {', '.join(bad_outs)}). "
                        "Tekstur yang dipack/di-resize disimpan di dalam file "
                        "blend supaya file texture asli di disk tidak diubah."
                    ),
                }
            if operation == "texture_resize":
                if _blank(max_size):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            "max_size wajib diisi: bilangan bulat 64 sampai "
                            "8192 (sisi terpanjang dalam pixel)."
                        ),
                    }
                if isinstance(max_size, bool):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": "max_size harus bilangan bulat 64 sampai 8192.",
                    }
                try:
                    if isinstance(max_size, float) and not float(max_size).is_integer():
                        raise ValueError
                    ms = int(str(max_size).strip())
                except (TypeError, ValueError):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            f"max_size '{max_size}' bukan bilangan bulat "
                            "(contoh: 1024)."
                        ),
                    }
                if ms < 64 or ms > 8192:
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            "max_size harus bilangan bulat 64 sampai 8192 "
                            f"(diminta: {ms})."
                        ),
                    }
                arg1 = str(ms)
                validated["max_size"] = ms
        elif operation == "material_rename":
            fn = str(from_name or "").strip()
            tn = str(to_name or "").strip()
            if not fn:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        "from_name wajib diisi (nama material yang mau "
                        "diganti, harus cocok persis)."
                    ),
                }
            if not tn:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        "to_name wajib diisi (nama material yang baru)."
                    ),
                }
            if fn == tn:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        f"from_name dan to_name sama ('{fn}'); tidak ada yang "
                        "bisa diganti."
                    ),
                }
            arg1 = fn
            arg2 = tn
            validated["from_name"] = fn
            validated["to_name"] = tn
        elif operation == "texture_assign":
            tgt = str(assign_target or "").strip()
            if not tgt:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        "target wajib diisi: nama object ATAU nama material "
                        "yang mau dipasang teksturnya (harus cocok persis)."
                    ),
                }
            img_raw = str(image_path or "").strip()
            if not img_raw:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        "image_path wajib diisi: path file gambar yang mau "
                        "dipasang (mis. 'tekstur/tembok.png')."
                    ),
                }
            img = Path(img_raw)
            if self._root is not None and not img.is_absolute():
                img = Path(self._root) / img
            try:
                img = img.expanduser().resolve()
            except OSError:  # pragma: no cover
                img = img.absolute()
            if not img.is_file():
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "image_path": str(img),
                    "reason": (
                        f"File gambar tidak ditemukan: {img}. Periksa "
                        "path image_path lalu coba lagi."
                    ),
                }
            mt = str(map_type or "base_color").strip().lower() or "base_color"
            if mt not in TEXTURE_ASSIGN_MAPS:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        f"map_type '{map_type}' tidak didukung. Pilihan: "
                        + ", ".join(TEXTURE_ASSIGN_MAPS)
                        + "."
                    ),
                }
            arg1 = tgt
            arg2 = str(img)
            arg3 = mt
            validated["target"] = tgt
            validated["image_path"] = str(img)
            validated["map_type"] = mt
        elif operation == "object_rename":
            rename_pairs = []
            if isinstance(pairs, (list, tuple)):
                items = list(pairs)
            elif isinstance(pairs, str) and pairs.strip():
                items = [pairs]
            else:
                items = []
            for item in items:
                if isinstance(item, dict):
                    old_name = str(item.get("from") or "").strip()
                    new_name = str(item.get("to") or "").strip()
                elif isinstance(item, (list, tuple)) and len(item) == 2:
                    old_name = str(item[0] or "").strip()
                    new_name = str(item[1] or "").strip()
                else:
                    text = str(item or "").strip()
                    if not text:
                        continue
                    if "=" not in text:
                        return {
                            "status": "error",
                            "tool": tool,
                            "file": str(target),
                            "reason": (
                                f"Rename '{text}' harus berbentuk "
                                "'nama_lama=nama_baru'."
                            ),
                        }
                    old_name, _, new_name = text.partition("=")
                    old_name = old_name.strip()
                    new_name = new_name.strip()
                if not old_name or not new_name:
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            "Setiap rename harus punya nama_lama dan "
                            "nama_baru (contoh: 'Tembok_xMin=Dinding_Kiri')."
                        ),
                    }
                rename_pairs.append((old_name, new_name))
            ft = str(find_text or "").strip()
            rt = str(replace_text or "")
            if "=" in ft:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        f"find_text '{ft}' tidak boleh mengandung '='. "
                        "Daftar 'nama_lama=nama_baru' ditaruh di pairs."
                    ),
                }
            if not rename_pairs and not ft:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        "Isi minimal satu dari: pairs (daftar "
                        "'nama_lama=nama_baru') atau find_text (pola "
                        "cari-ganti teks di nama object)."
                    ),
                }
            arg1 = ";".join(f"{a}={b}" for a, b in rename_pairs)
            arg2 = ft
            arg3 = rt
            validated["pairs"] = [
                {"from": a, "to": b} for a, b in rename_pairs
            ]
            validated["find_text"] = ft
            validated["replace_text"] = rt
        elif operation == "vertex_color":
            vc_mode = str(mode or "").strip().lower()
            if vc_mode not in ("fill", "clear"):
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        f"mode '{mode}' tidak didukung. Pilihan: fill, clear."
                    ),
                }
            ln = str(layer_name or "").strip() or "Color"
            arg1 = vc_mode
            arg2 = ln
            validated["mode"] = vc_mode
            validated["layer_name"] = ln
            if vc_mode == "fill":
                raw_hex = str(color_hex or "").strip()
                if not raw_hex:
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            "color_hex wajib diisi saat mode fill "
                            "(contoh: '#FF8800' atau '#FF8800FF')."
                        ),
                    }
                digits = raw_hex.lstrip("#").upper()
                if len(digits) == 6:
                    digits += "FF"
                ok_hex = len(digits) == 8 and all(
                    ch in "0123456789ABCDEF" for ch in digits
                )
                if not ok_hex:
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            f"color_hex '{color_hex}' tidak valid. Pakai "
                            "'#RRGGBB' atau '#RRGGBBAA' (contoh: '#FF8800')."
                        ),
                    }
                arg3 = "#" + digits
                validated["color_hex"] = "#" + digits
        elif operation == "bone_rename":
            fn = str(from_name or "").strip()
            tn = str(to_name or "").strip()
            if not fn:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        "from_name wajib diisi (nama bone yang mau diganti, "
                        "harus cocok persis)."
                    ),
                }
            if not tn:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": "to_name wajib diisi (nama bone yang baru).",
                }
            if fn == tn:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        f"from_name dan to_name sama ('{fn}'); tidak ada yang "
                        "bisa diganti."
                    ),
                }
            arg1 = fn
            arg2 = tn
            validated["from_name"] = fn
            validated["to_name"] = tn
        elif operation == "weight_limit":
            if _blank(max_influences):
                mi = 4
            else:
                if isinstance(max_influences, bool):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            "max_influences harus bilangan bulat 1 sampai 8 "
                            "(contoh: 4)."
                        ),
                    }
                try:
                    if (
                        isinstance(max_influences, float)
                        and not float(max_influences).is_integer()
                    ):
                        raise ValueError
                    mi = int(str(max_influences).strip())
                except (TypeError, ValueError):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            f"max_influences '{max_influences}' bukan bilangan "
                            "bulat 1 sampai 8 (contoh: 4)."
                        ),
                    }
            if mi < 1 or mi > 8:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        "max_influences harus bilangan bulat 1 sampai 8 "
                        f"(diminta: {mi})."
                    ),
                }
            arg1 = str(mi)
            validated["max_influences"] = mi
        elif operation == "vertex_group_cleanup":
            re_flag = self._truthy(remove_empty, True)
            rwb_flag = self._truthy(remove_without_bone, False)
            arg1 = "true" if re_flag else "false"
            arg2 = "true" if rwb_flag else "false"
            validated["remove_empty"] = re_flag
            validated["remove_without_bone"] = rwb_flag
        elif operation == "animation_rename":
            fn = str(from_name or "").strip()
            tn = str(to_name or "").strip()
            if not fn:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        "from_name wajib diisi (nama action yang mau "
                        "diganti, harus cocok persis)."
                    ),
                }
            if not tn:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": "to_name wajib diisi (nama action yang baru).",
                }
            if fn == tn:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        f"from_name dan to_name sama ('{fn}'); tidak ada yang "
                        "bisa diganti."
                    ),
                }
            arg1 = fn
            arg2 = tn
            validated["from_name"] = fn
            validated["to_name"] = tn
        elif operation in (
            "animation_shift",
            "animation_scale_time",
            "animation_trim",
        ):
            an = str(action_name or "").strip()
            if not an:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "reason": (
                        "action_name wajib diisi (nama action yang mau "
                        "diubah, harus cocok persis)."
                    ),
                }
            arg1 = an
            validated["action_name"] = an
            if operation == "animation_shift":
                if _blank(frame_offset) or isinstance(frame_offset, bool):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            "frame_offset wajib diisi: bilangan bulat, boleh "
                            "negatif, tidak boleh 0 (contoh: 12 atau -8)."
                        ),
                    }
                try:
                    if isinstance(frame_offset, float) and not float(
                        frame_offset
                    ).is_integer():
                        raise ValueError
                    fo = int(str(frame_offset).strip())
                except (TypeError, ValueError):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            f"frame_offset '{frame_offset}' bukan bilangan "
                            "bulat (contoh: 12 atau -8)."
                        ),
                    }
                if fo == 0:
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            "frame_offset tidak boleh 0; tidak ada keyframe "
                            "yang bergeser."
                        ),
                    }
                arg2 = str(fo)
                validated["frame_offset"] = fo
            elif operation == "animation_scale_time":
                if _blank(factor) or isinstance(factor, bool):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            "factor wajib diisi dan harus lebih besar dari 0 "
                            "(contoh: 2 atau 0.5)."
                        ),
                    }
                try:
                    fc_value = float(factor)
                except (TypeError, ValueError):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            f"factor '{factor}' bukan angka yang valid "
                            "(contoh: 2 atau 0.5)."
                        ),
                    }
                if fc_value <= 0:
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            "factor harus lebih besar dari 0 "
                            f"(diminta: {fc_value})."
                        ),
                    }
                arg2 = str(fc_value)
                validated["factor"] = fc_value
                if _blank(anchor_frame):
                    arg3 = ""
                else:
                    if isinstance(anchor_frame, bool):
                        return {
                            "status": "error",
                            "tool": tool,
                            "file": str(target),
                            "reason": (
                                f"anchor_frame '{anchor_frame}' bukan angka "
                                "yang valid (contoh: 1)."
                            ),
                        }
                    try:
                        af = float(anchor_frame)
                    except (TypeError, ValueError):
                        return {
                            "status": "error",
                            "tool": tool,
                            "file": str(target),
                            "reason": (
                                f"anchor_frame '{anchor_frame}' bukan angka "
                                "yang valid (contoh: 1)."
                            ),
                        }
                    arg3 = str(af)
                    validated["anchor_frame"] = af
            else:  # animation_trim
                if _blank(frame_start) or _blank(frame_end):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            "frame_start dan frame_end wajib diisi untuk "
                            "animation_trim (contoh: 1 dan 20)."
                        ),
                    }
                try:
                    fs = float(frame_start)
                except (TypeError, ValueError):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            f"frame_start '{frame_start}' bukan angka yang "
                            "valid (contoh: 1)."
                        ),
                    }
                try:
                    fe = float(frame_end)
                except (TypeError, ValueError):
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            f"frame_end '{frame_end}' bukan angka yang valid "
                            "(contoh: 20)."
                        ),
                    }
                if fe <= fs:
                    return {
                        "status": "error",
                        "tool": tool,
                        "file": str(target),
                        "reason": (
                            "frame_end harus lebih besar dari frame_start "
                            f"(diminta: {fs} sampai {fe})."
                        ),
                    }
                arg2 = str(fs)
                arg3 = str(fe)
                validated["frame_start"] = fs
                validated["frame_end"] = fe

        out: Dict[str, Any] = {}
        extra_outputs: List[str] = []
        for idx, out_path in enumerate(out_list):
            out_ext = out_path.suffix.lower()
            if out_ext not in SUPPORTED_OUTPUT_FORMATS:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "output_path": str(out_path),
                    "format": out_ext,
                    "supported_formats": list(SUPPORTED_OUTPUT_FORMATS),
                    "reason": (
                        f"Akhiran tujuan '{out_ext or '(tanpa ekstensi)'}' "
                        "tidak didukung. Format tujuan yang didukung: "
                        + ", ".join(SUPPORTED_OUTPUT_FORMATS)
                        + "."
                    ),
                }
            if out_path == target:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "output_path": str(out_path),
                    "reason": (
                        "output_path sama dengan file masuk; file asli tidak "
                        "boleh ditimpa. Pilih path keluaran lain."
                    ),
                }
            if out_path.exists() and not overwrite_flag:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "output_path": str(out_path),
                    "reason": (
                        f"File keluaran sudah ada: {out_path}. Set "
                        "overwrite=true untuk menimpanya."
                    ),
                }
            try:
                out_path.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "output_path": str(out_path),
                    "reason": (
                        f"Gagal membuat folder keluaran "
                        f"'{out_path.parent}': {exc}"
                    ),
                }

            fmt = out_ext.lstrip(".")
            script_args = [
                operation,
                str(target),
                str(out_path),
                fmt,
                arg1,
                arg2,
                arg3,
            ]
            result = self.run_script(
                "mesh_model.py",
                arguments=script_args,
                tool=tool,
            )
            if not result.get("ok"):
                return {
                    "status": result.get("status", "error"),
                    "tool": tool,
                    "operation": operation,
                    "file": str(target),
                    "format": ext,
                    "output_path": str(out_path),
                    "reason": result.get(
                        "reason", "Gagal menjalankan operasi mesh."
                    ),
                }
            report = result.get("payload") or {}
            if idx == 0:
                out = {
                    "status": "ok",
                    "tool": tool,
                    "operation": operation,
                    "file": str(target),
                    "format": ext,
                    "input": str(target),
                    "output_path": str(out_path),
                    "output_format": out_ext,
                    "source_untouched": True,
                }
                out.update(report)
                out["status"] = "ok"
                out["tool"] = tool
                out["operation"] = operation
                out["file"] = str(target)
                out["format"] = ext
                out["input"] = str(target)
                out["output_path"] = str(out_path)
                out["output_format"] = out_ext
                out["source_untouched"] = True
                out.update(validated)
                # Surface the operation detail fields (renamed_count,
                # packed_count, ...) at the top level too; the nested
                # 'detail' block stays as-is.
                detail = out.get("detail")
                if isinstance(detail, dict):
                    for key, value in detail.items():
                        out.setdefault(key, value)
            else:
                extra_outputs.append(str(out_path))
        if extra_outputs:
            out["outputs"] = extra_outputs
        return out

    # ------------------------------------------------------------------
    # blender.coder.cleanup_mesh
    # ------------------------------------------------------------------
    def cleanup_mesh(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        merge_distance: Any = 0.0001,
        **_: Any,
    ) -> Dict[str, Any]:
        """Merge close verts, drop loose/degenerate/duplicate faces, recalc normals."""
        return self._mesh_one(
            "cleanup_mesh",
            path,
            output_path,
            overwrite=overwrite,
            merge_distance=merge_distance,
            tool=NAMESPACE + "cleanup_mesh",
        )

    # ------------------------------------------------------------------
    # blender.coder.decimate
    # ------------------------------------------------------------------
    def decimate(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        target_triangles: Any = None,
        ratio: Any = None,
        **_: Any,
    ) -> Dict[str, Any]:
        """Reduce triangle count; set exactly one of target_triangles or ratio."""
        return self._mesh_one(
            "decimate",
            path,
            output_path,
            overwrite=overwrite,
            target_triangles=target_triangles,
            ratio=ratio,
            tool=NAMESPACE + "decimate",
        )

    # ------------------------------------------------------------------
    # blender.coder.triangulate
    # ------------------------------------------------------------------
    def triangulate(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        **_: Any,
    ) -> Dict[str, Any]:
        """Convert every quad/ngon face to triangles (UV/material preserved)."""
        return self._mesh_one(
            "triangulate",
            path,
            output_path,
            overwrite=overwrite,
            tool=NAMESPACE + "triangulate",
        )

    # ------------------------------------------------------------------
    # blender.coder.smooth_shade
    # ------------------------------------------------------------------
    def smooth_shade(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        mode: Any = "auto",
        angle_deg: Any = 30,
        **_: Any,
    ) -> Dict[str, Any]:
        """Shading: mode auto (angle_deg boundary) | smooth | flat."""
        return self._mesh_one(
            "smooth_shade",
            path,
            output_path,
            overwrite=overwrite,
            mode=mode,
            angle_deg=angle_deg,
            tool=NAMESPACE + "smooth_shade",
        )

    # ------------------------------------------------------------------
    # blender.coder.separate_merge
    # ------------------------------------------------------------------
    def separate_merge(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        mode: Any = "separate_loose",
        **_: Any,
    ) -> Dict[str, Any]:
        """separate_loose | separate_material | merge_all."""
        return self._mesh_one(
            "separate_merge",
            path,
            output_path,
            overwrite=overwrite,
            mode=mode,
            tool=NAMESPACE + "separate_merge",
        )

    # ------------------------------------------------------------------
    # blender.coder.remesh
    # ------------------------------------------------------------------
    def remesh(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        voxel_size_m: Any = None,
        **_: Any,
    ) -> Dict[str, Any]:
        """Voxel remesh into a closed mesh; UV/material/weights usually lost."""
        return self._mesh_one(
            "remesh",
            path,
            output_path,
            overwrite=overwrite,
            voxel_size_m=voxel_size_m,
            tool=NAMESPACE + "remesh",
        )

    # ------------------------------------------------------------------
    # blender.coder.uv_unwrap
    # ------------------------------------------------------------------
    def uv_unwrap(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        method: Any = "smart",
        margin: Any = 0.003,
        **_: Any,
    ) -> Dict[str, Any]:
        """Replace/create a UV layer and unwrap with smart (default) or cube."""
        return self._mesh_one(
            "uv_unwrap",
            path,
            output_path,
            overwrite=overwrite,
            method=method,
            margin=margin,
            tool=NAMESPACE + "uv_unwrap",
        )

    # ------------------------------------------------------------------
    # blender.coder.material_rename
    # ------------------------------------------------------------------
    def material_rename(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        from_name: Any = "",
        to_name: Any = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Rename materials matching ``from_name`` exactly to ``to_name``."""
        return self._mesh_one(
            "material_rename",
            path,
            output_path,
            overwrite=overwrite,
            from_name=from_name,
            to_name=to_name,
            tool=NAMESPACE + "material_rename",
        )

    # ------------------------------------------------------------------
    # blender.coder.texture_assign
    # ------------------------------------------------------------------
    def texture_assign(
        self,
        path: str = "",
        output_path: str = "",
        outputs: Any = None,
        overwrite: Any = False,
        target: Any = "",
        image_path: Any = "",
        map_type: Any = "base_color",
        **_: Any,
    ) -> Dict[str, Any]:
        """Attach an image file to a material as one PBR map type.

        ``target`` is an object name OR a material name (exact match).
        ``map_type`` is one of base_color, roughness, metallic, normal,
        emission; normal maps are wired through a Normal Map node.
        """
        return self._mesh_one(
            "texture_assign",
            path,
            output_path,
            overwrite=overwrite,
            outputs=outputs,
            assign_target=target,
            image_path=image_path,
            map_type=map_type,
            tool=NAMESPACE + "texture_assign",
        )

    # ------------------------------------------------------------------
    # blender.coder.object_rename
    # ------------------------------------------------------------------
    def object_rename(
        self,
        path: str = "",
        output_path: str = "",
        outputs: Any = None,
        overwrite: Any = False,
        pairs: Any = None,
        find_text: Any = "",
        replace_text: Any = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Rename scene objects via 'old=new' pairs and/or bulk find/replace.

        Names that are not found are reported (never silently ignored); a
        requested name that collides with another object gets a _N suffix and
        the final name is reported.
        """
        return self._mesh_one(
            "object_rename",
            path,
            output_path,
            overwrite=overwrite,
            outputs=outputs,
            pairs=pairs,
            find_text=find_text,
            replace_text=replace_text,
            tool=NAMESPACE + "object_rename",
        )

    # ------------------------------------------------------------------
    # blender.coder.texture_pack
    # ------------------------------------------------------------------
    def texture_pack(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        **_: Any,
    ) -> Dict[str, Any]:
        """Pack every external material texture into a .blend output."""
        return self._mesh_one(
            "texture_pack",
            path,
            output_path,
            overwrite=overwrite,
            tool=NAMESPACE + "texture_pack",
        )

    # ------------------------------------------------------------------
    # blender.coder.texture_resize
    # ------------------------------------------------------------------
    def texture_resize(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        max_size: Any = None,
        **_: Any,
    ) -> Dict[str, Any]:
        """Shrink textures longer than ``max_size``; packed into the .blend."""
        return self._mesh_one(
            "texture_resize",
            path,
            output_path,
            overwrite=overwrite,
            max_size=max_size,
            tool=NAMESPACE + "texture_resize",
        )

    # ------------------------------------------------------------------
    # blender.coder.vertex_color
    # ------------------------------------------------------------------
    def vertex_color(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        mode: Any = "",
        layer_name: Any = "Color",
        color_hex: Any = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Fill or clear a color attribute named ``layer_name`` on every mesh."""
        return self._mesh_one(
            "vertex_color",
            path,
            output_path,
            overwrite=overwrite,
            mode=mode,
            layer_name=layer_name,
            color_hex=color_hex,
            tool=NAMESPACE + "vertex_color",
        )

    # ------------------------------------------------------------------
    # blender.coder.armature_inspect
    # ------------------------------------------------------------------
    def armature_inspect(self, path: str = "", **_: Any) -> Dict[str, Any]:
        """Read-only report of armatures, bones, vertex groups and weights."""
        tool = NAMESPACE + "armature_inspect"
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error
        result = self.run_script(
            "inspect_model.py", arguments=["armature", str(target)], tool=tool
        )
        if not result.get("ok"):
            return {
                "status": result.get("status", "error"),
                "tool": tool,
                "file": str(target),
                "format": ext,
                "reason": result.get("reason", "Gagal membaca armature file 3D."),
            }
        report = result.get("payload") or {}
        out: Dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "file": str(target),
            "format": ext,
            "readonly": True,
        }
        out.update(report)
        out["status"] = "ok"
        out["tool"] = tool
        out["file"] = str(target)
        out["format"] = ext
        out["readonly"] = True
        return out

    # ------------------------------------------------------------------
    # blender.coder.bone_rename
    # ------------------------------------------------------------------
    def bone_rename(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        from_name: Any = "",
        to_name: Any = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Rename an exactly-matching bone and its matching vertex groups."""
        return self._mesh_one(
            "bone_rename",
            path,
            output_path,
            overwrite=overwrite,
            from_name=from_name,
            to_name=to_name,
            tool=NAMESPACE + "bone_rename",
        )

    # ------------------------------------------------------------------
    # blender.coder.weight_normalize
    # ------------------------------------------------------------------
    def weight_normalize(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        **_: Any,
    ) -> Dict[str, Any]:
        """Normalize every vertex's vertex-group weights to total 1."""
        return self._mesh_one(
            "weight_normalize",
            path,
            output_path,
            overwrite=overwrite,
            tool=NAMESPACE + "weight_normalize",
        )

    # ------------------------------------------------------------------
    # blender.coder.weight_limit
    # ------------------------------------------------------------------
    def weight_limit(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        max_influences: Any = 4,
        **_: Any,
    ) -> Dict[str, Any]:
        """Keep the N largest weights per vertex, then renormalize to 1."""
        return self._mesh_one(
            "weight_limit",
            path,
            output_path,
            overwrite=overwrite,
            max_influences=max_influences,
            tool=NAMESPACE + "weight_limit",
        )

    # ------------------------------------------------------------------
    # blender.coder.vertex_group_cleanup
    # ------------------------------------------------------------------
    def vertex_group_cleanup(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        remove_empty: Any = True,
        remove_without_bone: Any = False,
        **_: Any,
    ) -> Dict[str, Any]:
        """Remove empty vertex groups and optionally groups without a bone."""
        return self._mesh_one(
            "vertex_group_cleanup",
            path,
            output_path,
            overwrite=overwrite,
            remove_empty=remove_empty,
            remove_without_bone=remove_without_bone,
            tool=NAMESPACE + "vertex_group_cleanup",
        )

    # ------------------------------------------------------------------
    # blender.coder.lod_create
    # ------------------------------------------------------------------
    def lod_create(
        self,
        path: str = "",
        output_dir: str = "",
        overwrite: Any = False,
        ratios: Any = None,
        format: Any = "fbx",
        **_: Any,
    ) -> Dict[str, Any]:
        """Export one LOD file per ratio into ``output_dir``."""
        tool = NAMESPACE + "lod_create"
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error

        out_dir = self._resolve_output_path(output_dir)
        if out_dir is None:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "reason": "output_dir wajib diisi (folder tujuan file LOD).",
            }
        if out_dir.exists() and out_dir.is_file():
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_dir": str(out_dir),
                "reason": f"output_dir adalah sebuah file, bukan folder: {out_dir}.",
            }

        fmt = str(format or "fbx").strip().lower().lstrip(".")
        if fmt not in ("fbx", "glb", "obj", "blend"):
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_dir": str(out_dir),
                "reason": (
                    f"format '{format}' tidak didukung. Format tujuan yang "
                    "didukung: fbx (bawaan), glb, obj, blend."
                ),
            }

        if ratios is None:
            ratio_values = [1.0, 0.5, 0.25]
        elif isinstance(ratios, str):
            ratio_values = [c.strip() for c in ratios.replace(";", ",").split(",")]
            ratio_values = [c for c in ratio_values if c]
        elif isinstance(ratios, (list, tuple)):
            ratio_values = list(ratios)
        else:
            ratio_values = [ratios]

        if not ratio_values:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_dir": str(out_dir),
                "reason": (
                    "ratios tidak boleh kosong. Contoh: [1.0, 0.5, 0.25]."
                ),
            }

        cleaned = []
        for raw in ratio_values:
            try:
                value = float(raw)
            except (TypeError, ValueError):
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "output_dir": str(out_dir),
                    "reason": (
                        f"ratio '{raw}' bukan angka yang valid "
                        "(contoh: 0.5)."
                    ),
                }
            if not (0 < value <= 1):
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "output_dir": str(out_dir),
                    "reason": (
                        f"ratio '{raw}' di luar batas: setiap ratio harus "
                        "lebih dari 0 dan tidak lebih dari 1."
                    ),
                }
            cleaned.append(value)

        overwrite_flag = self._truthy(overwrite, False)
        base_name = target.stem
        for index in range(len(cleaned)):
            candidate = out_dir / f"{base_name}_LOD{index}.{fmt}"
            if candidate.exists() and not overwrite_flag:
                return {
                    "status": "error",
                    "tool": tool,
                    "file": str(target),
                    "output_dir": str(out_dir),
                    "reason": (
                        f"File LOD sudah ada: {candidate}. Set overwrite=true "
                        "untuk menimpanya."
                    ),
                }

        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_dir": str(out_dir),
                "reason": f"Gagal membuat folder keluaran '{out_dir}': {exc}",
            }

        ratio_text = ",".join(str(v) for v in cleaned)
        result = self.run_script(
            "mesh_model.py",
            arguments=[
                "lod_create",
                str(target),
                str(out_dir),
                fmt,
                ratio_text,
                "true" if overwrite_flag else "false",
                "",
            ],
            tool=tool,
        )
        if not result.get("ok"):
            return {
                "status": result.get("status", "error"),
                "tool": tool,
                "operation": "lod_create",
                "file": str(target),
                "format": ext,
                "output_dir": str(out_dir),
                "reason": result.get(
                    "reason", "Gagal membuat LOD."
                ),
            }

        report = result.get("payload") or {}
        out: Dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "operation": "lod_create",
            "file": str(target),
            "format": ext,
            "input": str(target),
            "output_dir": str(out_dir),
            "output_format": "." + fmt,
            "source_untouched": True,
            "ratios": cleaned,
            "overwrite": overwrite_flag,
        }
        out.update(report)
        out["status"] = "ok"
        out["tool"] = tool
        out["operation"] = "lod_create"
        out["file"] = str(target)
        out["format"] = ext
        out["input"] = str(target)
        out["output_dir"] = str(out_dir)
        out["output_format"] = "." + fmt
        out["source_untouched"] = True
        out["ratios"] = cleaned
        out["overwrite"] = overwrite_flag
        return out

    # ------------------------------------------------------------------
    # blender.coder.animation_inspect
    # ------------------------------------------------------------------
    def animation_inspect(self, path: str = "", **_: Any) -> Dict[str, Any]:
        """Read-only report of actions, frame ranges, FPS and NLA stacks."""
        tool = NAMESPACE + "animation_inspect"
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error
        result = self.run_script(
            "inspect_model.py", arguments=["animation", str(target)], tool=tool
        )
        if not result.get("ok"):
            return {
                "status": result.get("status", "error"),
                "tool": tool,
                "file": str(target),
                "format": ext,
                "reason": result.get("reason", "Gagal membaca animasi file 3D."),
            }
        report = result.get("payload") or {}
        out: Dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "file": str(target),
            "format": ext,
            "readonly": True,
        }
        out.update(report)
        out["status"] = "ok"
        out["tool"] = tool
        out["file"] = str(target)
        out["format"] = ext
        out["readonly"] = True
        out.setdefault("action_count", 0)
        out.setdefault("actions", [])
        return out

    # ------------------------------------------------------------------
    # blender.coder.animation_rename
    # ------------------------------------------------------------------
    def animation_rename(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        from_name: Any = "",
        to_name: Any = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Rename an exactly-matching action; other actions untouched."""
        return self._mesh_one(
            "animation_rename",
            path,
            output_path,
            overwrite=overwrite,
            from_name=from_name,
            to_name=to_name,
            tool=NAMESPACE + "animation_rename",
        )

    # ------------------------------------------------------------------
    # blender.coder.animation_shift
    # ------------------------------------------------------------------
    def animation_shift(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        action_name: Any = "",
        frame_offset: Any = None,
        **_: Any,
    ) -> Dict[str, Any]:
        """Shift all keyframe times of ONE action by ``frame_offset``."""
        return self._mesh_one(
            "animation_shift",
            path,
            output_path,
            overwrite=overwrite,
            action_name=action_name,
            frame_offset=frame_offset,
            tool=NAMESPACE + "animation_shift",
        )

    # ------------------------------------------------------------------
    # blender.coder.animation_scale_time
    # ------------------------------------------------------------------
    def animation_scale_time(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        action_name: Any = "",
        factor: Any = None,
        anchor_frame: Any = None,
        **_: Any,
    ) -> Dict[str, Any]:
        """Scale keyframe times of ONE action around ``anchor_frame``."""
        return self._mesh_one(
            "animation_scale_time",
            path,
            output_path,
            overwrite=overwrite,
            action_name=action_name,
            factor=factor,
            anchor_frame=anchor_frame,
            tool=NAMESPACE + "animation_scale_time",
        )

    # ------------------------------------------------------------------
    # blender.coder.animation_trim
    # ------------------------------------------------------------------
    def animation_trim(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        action_name: Any = "",
        frame_start: Any = None,
        frame_end: Any = None,
        **_: Any,
    ) -> Dict[str, Any]:
        """Drop keyframes outside [frame_start, frame_end] of ONE action."""
        return self._mesh_one(
            "animation_trim",
            path,
            output_path,
            overwrite=overwrite,
            action_name=action_name,
            frame_start=frame_start,
            frame_end=frame_end,
            tool=NAMESPACE + "animation_trim",
        )

    # ------------------------------------------------------------------
    # blender.coder.rig_auto_humanoid
    # ------------------------------------------------------------------
    def rig_auto_humanoid(
        self,
        path: str = "",
        output_path: str = "",
        overwrite: Any = False,
        pose_mode: Any = "auto",
        forward_axis: Any = "auto",
        armature_name: Any = "Armature",
        report_deformation_test: Any = True,
        **_: Any,
    ) -> Dict[str, Any]:
        """Build a procedural 19 bone humanoid rig with bone-heat weights.

        Runs ``scripts/rig_model.py``. Rejects clearly (no output written)
        when there is no mesh / several meshes / an armature already, when the
        forward axis or the pose is ambiguous, when the crotch is not found,
        when the bounding box is not humanoid-like, or when automatic weights
        fail. Geometry, materials and UVs are never modified.
        """
        tool = NAMESPACE + "rig_auto_humanoid"
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error

        out_path = self._resolve_output_path(output_path)
        if out_path is None:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "reason": (
                    "output_path wajib diisi. Format tujuan didukung: "
                    + ", ".join(SUPPORTED_OUTPUT_FORMATS)
                    + "."
                ),
            }
        out_ext = out_path.suffix.lower()
        if out_ext not in SUPPORTED_OUTPUT_FORMATS:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_path": str(out_path),
                "format": out_ext,
                "supported_formats": list(SUPPORTED_OUTPUT_FORMATS),
                "reason": (
                    f"Akhiran tujuan '{out_ext or '(tanpa ekstensi)'}' tidak "
                    "didukung. Format tujuan yang didukung: "
                    + ", ".join(SUPPORTED_OUTPUT_FORMATS)
                    + "."
                ),
            }
        if out_path == target:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_path": str(out_path),
                "reason": (
                    "output_path sama dengan file masuk; file asli tidak boleh "
                    "ditimpa. Pilih path keluaran lain."
                ),
            }
        if out_path.exists() and not self._truthy(overwrite, False):
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_path": str(out_path),
                "reason": (
                    f"File keluaran sudah ada: {out_path}. Set overwrite=true "
                    "untuk menimpanya."
                ),
            }

        pose_value = str(pose_mode or "auto").strip().lower() or "auto"
        if pose_value not in ("auto", "t_pose", "a_pose", "arms_down"):
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "reason": (
                    f"pose_mode '{pose_mode}' tidak didukung. Pilihan: auto, "
                    "t_pose, a_pose, arms_down."
                ),
            }

        axis_value = str(forward_axis or "auto").strip().lower() or "auto"
        if axis_value != "auto" and axis_value not in ("+y", "-y", "+x", "-x"):
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "reason": (
                    f"forward_axis '{forward_axis}' tidak didukung. Pilihan: "
                    "auto, +Y, -Y, +X, -X."
                ),
            }
        axis_arg = "auto" if axis_value == "auto" else axis_value.upper()

        name_value = str(armature_name or "").strip() or "Armature"
        test_flag = self._truthy(report_deformation_test, True)

        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {
                "status": "error",
                "tool": tool,
                "file": str(target),
                "output_path": str(out_path),
                "reason": f"Gagal membuat folder keluaran '{out_path.parent}': {exc}",
            }

        fmt = out_ext.lstrip(".")
        result = self.run_script(
            "rig_model.py",
            arguments=[
                str(target),
                str(out_path),
                fmt,
                pose_value,
                axis_arg,
                name_value,
                "true" if test_flag else "false",
            ],
            tool=tool,
        )
        if not result.get("ok"):
            return {
                "status": result.get("status", "error"),
                "tool": tool,
                "operation": "rig_auto_humanoid",
                "file": str(target),
                "format": ext,
                "output_path": str(out_path),
                "reason": result.get(
                    "reason", "Gagal menjalankan rig_auto_humanoid."
                ),
            }

        report = result.get("payload") or {}
        out: Dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "operation": "rig_auto_humanoid",
            "input": str(target),
            "output_path": str(out_path),
            "output_format": out_ext,
            "source_untouched": True,
        }
        out.update(report)
        out["status"] = "ok"
        out["tool"] = tool
        out["operation"] = "rig_auto_humanoid"
        out["file"] = str(target)
        out["format"] = ext
        out["input"] = str(target)
        out["output_path"] = str(out_path)
        out["output_format"] = out_ext
        out["source_untouched"] = True
        return out

    # ------------------------------------------------------------------
    # Group 6: procedural modeling (create_model.py)
    # ------------------------------------------------------------------
    def _create_outputs(self, output_path: Any, outputs: Any = None) -> List[Path]:
        """Normalise output_path / outputs (boleh diulang) into Path list."""
        raw_list: List[Any] = []
        if isinstance(output_path, (list, tuple)):
            raw_list.extend(output_path)
        elif output_path:
            raw_list.append(output_path)
        if isinstance(outputs, (list, tuple)):
            raw_list.extend(outputs)
        elif outputs:
            raw_list.append(outputs)
        resolved: List[Path] = []
        for raw in raw_list:
            path = self._resolve_output_path(raw)
            if path is not None:
                resolved.append(path)
        return resolved

    def _run_create_model(
        self, tool: str, operation: str, script_args: List[str],
        out_paths: List[Path], extra: Dict[str, Any] = None,
    ) -> Dict[str, Any]:
        for path in out_paths:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return {
                    "status": "error",
                    "tool": tool,
                    "operation": operation,
                    "reason": f"Gagal membuat folder keluaran "
                              f"'{path.parent}': {exc}",
                }
            if path.exists() and not self._truthy(
                (extra or {}).get("overwrite"), False
            ):
                return {
                    "status": "error",
                    "tool": tool,
                    "operation": operation,
                    "output_path": str(path),
                    "reason": (
                        f"File keluaran sudah ada: {path}. Set overwrite=true "
                        "untuk menimpanya."
                    ),
                }

        arguments = list(script_args)
        for path in out_paths:
            arguments.extend(["--output", str(path)])

        result = self.run_script("create_model.py", arguments=arguments,
                                 tool=tool)
        if not result.get("ok"):
            return {
                "status": result.get("status", "error"),
                "tool": tool,
                "operation": operation,
                "reason": result.get("reason", f"Gagal menjalankan {operation}."),
            }
        report = result.get("payload") or {}
        out: Dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "operation": operation,
            "outputs": [str(p) for p in out_paths],
            "output_files": [
                {"path": str(p), "bytes": p.stat().st_size if p.exists() else 0}
                for p in out_paths
            ],
        }
        out.update(extra or {})
        out.update(report)
        out["status"] = "ok"
        out["tool"] = tool
        out["operation"] = operation
        out["outputs"] = [str(p) for p in out_paths]
        out["output_files"] = [
            {"path": str(p), "bytes": p.stat().st_size if p.exists() else 0}
            for p in out_paths
        ]
        return out

    def create_primitive(
        self,
        jenis: Any = "balok",
        ukuran: Any = None,
        posisi: Any = None,
        rotasi: Any = None,
        nama: Any = None,
        warna: Any = None,
        segments: Any = 32,
        output_path: Any = "",
        outputs: Any = None,
        overwrite: Any = False,
        tool: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Create one primitive object and export it (create_model.py)."""
        tool = tool or (NAMESPACE + "create_primitive")
        kind = str(jenis or "balok").strip().lower()
        if kind not in ("balok", "silinder", "bola", "kerucut", "papan", "tiang"):
            return {
                "status": "error",
                "tool": tool,
                "operation": "create_primitive",
                "reason": (
                    f"jenis '{jenis}' tidak didukung. Pilihan: balok, "
                    "silinder, bola, kerucut, papan, tiang."
                ),
            }
        out_paths = self._create_outputs(output_path, outputs)
        args = ["--operasi", "create_primitive", "--jenis", kind]
        if ukuran not in (None, ""):
            args.extend(["--ukuran", str(ukuran)])
        if posisi not in (None, ""):
            args.extend(["--posisi", str(posisi)])
        if rotasi not in (None, ""):
            args.extend(["--rotasi", str(rotasi)])
        if nama:
            args.extend(["--nama", str(nama)])
        if warna:
            args.extend(["--warna", str(warna)])
        if segments not in (None, ""):
            args.extend(["--segments", str(int(segments))])
        return self._run_create_model(
            tool, "create_primitive", args, out_paths,
            extra={"jenis": kind, "overwrite": overwrite},
        )

    def create_building(
        self,
        jenis: Any = "warung",
        lebar: Any = None,
        panjang: Any = None,
        tinggi_tembok: Any = None,
        tebal_tembok: Any = None,
        tebal_lantai: Any = None,
        ada_atap: Any = "ya",
        bentuk_atap: Any = None,
        tinggi_atap: Any = None,
        overstek: Any = None,
        pintu: Any = None,
        jendela: Any = None,
        warna_tembok: Any = None,
        warna_atap: Any = None,
        warna_lantai: Any = None,
        output_path: Any = "",
        outputs: Any = None,
        overwrite: Any = False,
        tool: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Create a building (rumah/warung) from boxes (create_model.py)."""
        tool = tool or (NAMESPACE + "create_building")
        kind = str(jenis or "warung").strip().lower()
        if kind not in ("rumah", "warung"):
            return {
                "status": "error",
                "tool": tool,
                "operation": "create_building",
                "reason": (
                    f"jenis bangunan '{jenis}' tidak didukung. Pilihan: "
                    "rumah, warung."
                ),
            }
        out_paths = self._create_outputs(output_path, outputs)
        args = ["--operasi", "create_building", "--bangunan", kind]
        numeric = (
            ("--lebar", lebar), ("--panjang", panjang),
            ("--tinggi-tembok", tinggi_tembok),
            ("--tebal-tembok", tebal_tembok),
            ("--tebal-lantai", tebal_lantai),
            ("--tinggi-atap", tinggi_atap), ("--overstek", overstek),
        )
        for flag, value in numeric:
            if value not in (None, ""):
                args.extend([flag, str(value)])
        if ada_atap not in (None, ""):
            args.extend(["--ada-atap", str(ada_atap)])
        if bentuk_atap:
            args.extend(["--bentuk-atap", str(bentuk_atap)])
        for value in (pintu if isinstance(pintu, (list, tuple)) else [pintu]):
            if value:
                args.extend(["--pintu", str(value)])
        for value in (jendela if isinstance(jendela, (list, tuple)) else [jendela]):
            if value:
                args.extend(["--jendela", str(value)])
        colors = (
            ("--warna-tembok", warna_tembok),
            ("--warna-atap", warna_atap),
            ("--warna-lantai", warna_lantai),
        )
        for flag, value in colors:
            if value:
                args.extend([flag, str(value)])
        return self._run_create_model(
            tool, "create_building", args, out_paths,
            extra={"jenis_bangunan": kind, "overwrite": overwrite},
        )

    def boolean_cut(
        self,
        path: Any = "",
        nama: Any = "",
        ukuran: Any = None,
        posisi: Any = None,
        rotasi: Any = None,
        output_path: Any = "",
        outputs: Any = None,
        overwrite: Any = False,
        tool: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Cut a through hole in a named object of a 3D file."""
        tool = tool or (NAMESPACE + "boolean_cut")
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error
        if not str(nama or "").strip():
            return {
                "status": "error",
                "tool": tool,
                "operation": "boolean_cut",
                "file": str(target),
                "reason": "nama object wajib diisi (data 'nama').",
            }
        out_paths = self._create_outputs(output_path, outputs)
        if not out_paths:
            return {
                "status": "error",
                "tool": tool,
                "operation": "boolean_cut",
                "file": str(target),
                "reason": (
                    "output_path wajib diisi (.blend/.fbx/.glb). Boleh "
                    "diberikan beberapa lewat 'outputs'."
                ),
            }
        for out in out_paths:
            if out == target:
                return {
                    "status": "error",
                    "tool": tool,
                    "operation": "boolean_cut",
                    "file": str(target),
                    "output_path": str(out),
                    "reason": (
                        "output_path sama dengan file masuk; file asli tidak "
                        "boleh ditimpa."
                    ),
                }
        args = [
            "--operasi", "boolean_cut",
            "--input", str(target),
            "--nama", str(nama),
        ]
        if ukuran not in (None, ""):
            args.extend(["--ukuran", str(ukuran)])
        if posisi not in (None, ""):
            args.extend(["--posisi", str(posisi)])
        if rotasi not in (None, ""):
            args.extend(["--rotasi", str(rotasi)])
        return self._run_create_model(
            tool, "boolean_cut", args, out_paths,
            extra={"file": str(target), "format": ext,
                   "overwrite": overwrite, "source_untouched": True},
        )

    def modifier_set(
        self,
        path: Any = "",
        nama: Any = "",
        modifier: Any = "",
        settings: Any = None,
        apply: Any = True,
        output_path: Any = "",
        outputs: Any = None,
        overwrite: Any = False,
        tool: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Add a modifier (bevel/mirror/array/solidify/subdivision)."""
        tool = tool or (NAMESPACE + "modifier_set")
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error
        kind = str(modifier or "").strip().lower()
        if kind not in ("bevel", "mirror", "array", "solidify", "subdivision"):
            return {
                "status": "error",
                "tool": tool,
                "operation": "modifier_set",
                "file": str(target),
                "reason": (
                    f"jenis modifier '{modifier}' tidak didukung. Pilihan: "
                    "bevel, mirror, array, solidify, subdivision."
                ),
            }
        if not str(nama or "").strip():
            return {
                "status": "error",
                "tool": tool,
                "operation": "modifier_set",
                "file": str(target),
                "reason": "nama object wajib diisi (data 'nama').",
            }
        out_paths = self._create_outputs(output_path, outputs)
        if not out_paths:
            return {
                "status": "error",
                "tool": tool,
                "operation": "modifier_set",
                "file": str(target),
                "reason": ("output_path wajib diisi (.blend/.fbx/.glb). Boleh "
                           "diberikan beberapa lewat 'outputs'."),
            }
        apply_flag = self._truthy(apply, True)
        if not apply_flag:
            bad = [str(p) for p in out_paths
                   if p.suffix.lower() not in (".blend", "")]
            if bad:
                return {
                    "status": "error",
                    "tool": tool,
                    "operation": "modifier_set",
                    "file": str(target),
                    "output_path": ", ".join(bad),
                    "reason": (
                        "apply=false hanya boleh output .blend, karena FBX dan "
                        "GLB tidak menyimpan modifier. Diminta: "
                        + ", ".join(bad)
                    ),
                }
        for out in out_paths:
            if out == target:
                return {
                    "status": "error",
                    "tool": tool,
                    "operation": "modifier_set",
                    "file": str(target),
                    "output_path": str(out),
                    "reason": (
                        "output_path sama dengan file masuk; file asli tidak "
                        "boleh ditimpa."
                    ),
                }
        cfg = settings if isinstance(settings, dict) else {}
        args = [
            "--operasi", "modifier_set",
            "--input", str(target),
            "--nama", str(nama),
            "--modifier", kind,
            "--apply", "ya" if apply_flag else "tidak",
        ]
        mapping = (
            ("width", "--bevel-width"), ("segments", "--bevel-segments"),
            ("axis", "--mirror-axis"), ("count", "--array-count"),
            ("offset", "--array-offset"),
            ("thickness", "--solidify-thickness"),
            ("levels", "--subdiv-levels"),
        )
        for key, flag in mapping:
            value = cfg.get(key)
            if value in (None, ""):
                continue
            if key == "offset":
                if kind == "solidify":
                    args.extend(["--solidify-offset", str(value)])
                    continue
                if isinstance(value, (list, tuple)):
                    value = ",".join(str(v) for v in value)
            args.extend([flag, str(value)])
        return self._run_create_model(
            tool, "modifier_set", args, out_paths,
            extra={"file": str(target), "format": ext, "modifier": kind,
                   "applied": apply_flag, "overwrite": overwrite,
                   "source_untouched": True},
        )

    # ------------------------------------------------------------------
    # Group 7: import / render_preview / turntable
    # ------------------------------------------------------------------
    def import_model(
        self,
        path: Any = "",
        output_path: Any = "",
        outputs: Any = None,
        skala: Any = None,
        overwrite: Any = False,
        tool: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Import .fbx/.glb/.obj/.blend lalu simpan ulang ke format lain."""
        tool = tool or (NAMESPACE + "import")
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error
        out_paths = self._create_outputs(output_path, outputs)
        if not out_paths:
            return {
                "status": "error",
                "tool": tool,
                "operation": "import",
                "file": str(target),
                "reason": (
                    "output_path wajib diisi (.blend/.fbx/.glb/.obj). Boleh "
                    "diberikan beberapa lewat 'outputs'."
                ),
            }
        for out in out_paths:
            if out == target:
                return {
                    "status": "error",
                    "tool": tool,
                    "operation": "import",
                    "file": str(target),
                    "output_path": str(out),
                    "reason": (
                        "output_path sama dengan file masuk; file asli tidak "
                        "boleh ditimpa."
                    ),
                }
        args = ["--operasi", "import", "--input", str(target)]
        if skala not in (None, ""):
            args.extend(["--skala", str(skala)])
        return self._run_create_model(
            tool, "import", args, out_paths,
            extra={"file": str(target), "format": ext,
                   "overwrite": overwrite, "source_untouched": True},
        )

    def _resolve_dir(self, raw: Any, default: str = "") -> Path:
        text = str(raw or "").strip() or default
        out_path = Path(text)
        if self._root is not None and not out_path.is_absolute():
            out_path = Path(self._root) / out_path
        try:
            return out_path.expanduser().resolve()
        except OSError:  # pragma: no cover
            return out_path.absolute()

    def render_preview(
        self,
        path: Any = "",
        output_path: Any = "",
        resolusi: Any = 512,
        sudut: Any = "isometrik",
        transparan: Any = True,
        overwrite: Any = False,
        tool: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Render satu PNG preview (kamera + lampu otomatis)."""
        tool = tool or (NAMESPACE + "render_preview")
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error
        view = str(sudut or "isometrik").strip().lower()
        allowed = ("depan", "belakang", "samping", "atas", "isometrik")
        if view not in allowed:
            return {
                "status": "error",
                "tool": tool,
                "operation": "render_preview",
                "file": str(target),
                "reason": (
                    f"sudut '{sudut}' tidak dikenal. Pilihan: "
                    + ", ".join(allowed)
                ),
            }
        out_path = self._resolve_output_path(output_path)
        if out_path is None:
            return {
                "status": "error",
                "tool": tool,
                "operation": "render_preview",
                "file": str(target),
                "reason": "output_path wajib diisi (path file .png).",
            }
        if out_path.suffix.lower() != ".png":
            out_path = Path(str(out_path) + ".png")
        if out_path.exists() and not self._truthy(overwrite, False):
            return {
                "status": "error",
                "tool": tool,
                "operation": "render_preview",
                "file": str(target),
                "output_path": str(out_path),
                "reason": (
                    f"File keluaran sudah ada: {out_path}. Set overwrite=true "
                    "untuk menimpanya."
                ),
            }
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {
                "status": "error",
                "tool": tool,
                "operation": "render_preview",
                "file": str(target),
                "reason": f"Gagal membuat folder keluaran: {exc}",
            }
        args = [
            "--operasi", "render_preview",
            "--input", str(target),
            "--output", str(out_path),
            "--resolusi", str(resolusi if resolusi not in (None, "") else 512),
            "--sudut", view,
            "--transparan", "ya" if self._truthy(transparan, True) else "tidak",
        ]
        result = self.run_script("render_model.py", arguments=args, tool=tool)
        if not result.get("ok"):
            return {
                "status": result.get("status", "error"),
                "tool": tool,
                "operation": "render_preview",
                "file": str(target),
                "reason": result.get("reason", "Gagal render preview."),
            }
        report = result.get("payload") or {}
        out: Dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "operation": "render_preview",
            "file": str(target),
            "format": ext,
            "output_path": str(out_path),
            "sudut": view,
            "readonly": True,
        }
        out.update(report)
        out["status"] = "ok"
        out["tool"] = tool
        out["operation"] = "render_preview"
        out["file"] = str(target)
        out["format"] = ext
        out["output_path"] = str(out_path)
        out["output_files"] = [{
            "path": str(out_path),
            "bytes": out_path.stat().st_size if out_path.exists() else 0,
        }]
        return out

    def turntable(
        self,
        path: Any = "",
        output_dir: Any = "",
        frames: Any = 8,
        resolusi: Any = 512,
        transparan: Any = True,
        overwrite: Any = False,
        tool: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Render rangkaian PNG model berputar 360 derajat."""
        tool = tool or (NAMESPACE + "turntable")
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error
        try:
            total = int(frames)
        except Exception:  # noqa: BLE001
            total = 8
        if total <= 0:
            total = 8
        out_dir = self._resolve_dir(output_dir, "blender_turntable")
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {
                "status": "error",
                "tool": tool,
                "operation": "turntable",
                "file": str(target),
                "reason": f"Gagal membuat folder keluaran: {exc}",
            }
        first = out_dir / "frame_001.png"
        if first.exists() and not self._truthy(overwrite, False):
            return {
                "status": "error",
                "tool": tool,
                "operation": "turntable",
                "file": str(target),
                "output_dir": str(out_dir),
                "reason": (
                    f"File keluaran sudah ada: {first}. Set overwrite=true "
                    "untuk menimpanya."
                ),
            }
        args = [
            "--operasi", "turntable",
            "--input", str(target),
            "--output", str(out_dir),
            "--resolusi", str(resolusi if resolusi not in (None, "") else 512),
            "--frames", str(total),
            "--transparan", "ya" if self._truthy(transparan, True) else "tidak",
        ]
        result = self.run_script("render_model.py", arguments=args, tool=tool)
        if not result.get("ok"):
            return {
                "status": result.get("status", "error"),
                "tool": tool,
                "operation": "turntable",
                "file": str(target),
                "reason": result.get("reason", "Gagal render turntable."),
            }
        report = result.get("payload") or {}
        images = report.get("images") or []
        out: Dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "operation": "turntable",
            "file": str(target),
            "format": ext,
            "output_dir": str(out_dir),
            "frames": total,
            "readonly": True,
        }
        out.update(report)
        out["status"] = "ok"
        out["tool"] = tool
        out["operation"] = "turntable"
        out["file"] = str(target)
        out["format"] = ext
        out["output_dir"] = str(out_dir)
        out["frames"] = total
        out["frame_count"] = len(images)
        out["output_files"] = [
            {"path": str(out_dir / ("frame_%03d.png" % (i + 1))),
             "frame": i + 1,
             "bytes": (out_dir / ("frame_%03d.png" % (i + 1))).stat().st_size
             if (out_dir / ("frame_%03d.png" % (i + 1))).exists() else 0}
            for i in range(total)
        ]
        return out

    # ------------------------------------------------------------------
    # Group 8: bind_weights / pose_set / anim_bake / anim_retarget
    # ------------------------------------------------------------------
    def _run_script_outputs(
        self, tool: str, operation: str, script_args: List[str],
        out_paths: List[Path], overwrite: Any = False,
        extra: Dict[str, Any] = None,
    ) -> Dict[str, Any]:
        """Run anim_model.py / bind_weights.py and wrap its JSON report."""
        for path in out_paths:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return {
                    "status": "error",
                    "tool": tool,
                    "operation": operation,
                    "reason": f"Gagal membuat folder keluaran "
                              f"'{path.parent}': {exc}",
                }
            if path.exists() and not self._truthy(overwrite, False):
                return {
                    "status": "error",
                    "tool": tool,
                    "operation": operation,
                    "output_path": str(path),
                    "reason": (
                        f"File keluaran sudah ada: {path}. Set overwrite=true "
                        "untuk menimpanya."
                    ),
                }
        arguments = list(script_args)
        for path in out_paths:
            arguments.extend(["--output", str(path)])
        script = "bind_weights.py" if operation == "bind_weights" \
            else "anim_model.py"
        result = self.run_script(script, arguments=arguments, tool=tool)
        if not result.get("ok"):
            return {
                "status": result.get("status", "error"),
                "tool": tool,
                "operation": operation,
                "reason": result.get("reason", f"Gagal menjalankan {operation}."),
            }
        report = result.get("payload") or {}
        # the scripts emit {"ok": true, "report": {...}}
        if isinstance(report.get("report"), dict):
            report = report["report"]
        out: Dict[str, Any] = {
            "status": "ok",
            "tool": tool,
            "operation": operation,
            "outputs": [str(p) for p in out_paths],
            "output_files": [
                {"path": str(p),
                 "bytes": p.stat().st_size if p.exists() else 0}
                for p in out_paths
            ],
        }
        out.update(extra or {})
        out.update(report)
        out["status"] = "ok"
        out["tool"] = tool
        out["operation"] = operation
        out["outputs"] = [str(p) for p in out_paths]
        out["output_files"] = [
            {"path": str(p), "bytes": p.stat().st_size if p.exists() else 0}
            for p in out_paths
        ]
        return out

    def _validate_out_paths(
        self, tool: str, operation: str, target: Path,
        output_path: Any, outputs: Any, overwrite: Any = False,
    ):
        """Normalise outputs; returns (out_paths, error_dict)."""
        out_paths = self._create_outputs(output_path, outputs)
        if not out_paths:
            return None, {
                "status": "error",
                "tool": tool,
                "operation": operation,
                "file": str(target),
                "reason": (
                    "output_path wajib diisi (.blend/.fbx/.glb). Boleh "
                    "diberikan beberapa lewat 'outputs'."
                ),
            }
        for out in out_paths:
            if out == target:
                return None, {
                    "status": "error",
                    "tool": tool,
                    "operation": operation,
                    "file": str(target),
                    "output_path": str(out),
                    "reason": (
                        "output_path sama dengan file masuk; file asli tidak "
                        "boleh ditimpa."
                    ),
                }
        return out_paths, None

    @staticmethod
    def _string_list(value: Any) -> List[str]:
        """Normalise a repeated CLI value (str / list / tuple) -> list[str]."""
        if value is None:
            return []
        if isinstance(value, (list, tuple)):
            return [str(v) for v in value if str(v or "").strip()]
        text = str(value).strip()
        return [text] if text else []

    def bind_weights(
        self,
        path: Any = "",
        mesh_name: Any = "",
        armature_name: Any = "",
        output_path: Any = "",
        outputs: Any = None,
        overwrite: Any = False,
        tool: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Bind a mesh to an armature with automatic weights (bind_weights)."""
        tool = tool or (NAMESPACE + "bind_weights")
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error
        out_paths, err = self._validate_out_paths(
            tool, "bind_weights", target, output_path, outputs, overwrite)
        if err is not None:
            return err
        if not str(mesh_name or "").strip():
            return {
                "status": "error",
                "tool": tool,
                "operation": "bind_weights",
                "file": str(target),
                "reason": (
                    "mesh_name wajib diisi (nama object mesh yang diikat ke "
                    "armature)."
                ),
            }
        if not str(armature_name or "").strip():
            return {
                "status": "error",
                "tool": tool,
                "operation": "bind_weights",
                "file": str(target),
                "reason": (
                    "armature_name wajib diisi (nama object armature target)."
                ),
            }
        args = [
            "--operasi", "bind_weights",
            "--input", str(target),
            "--mesh", str(mesh_name),
            "--armature", str(armature_name),
        ]
        return self._run_script_outputs(
            tool, "bind_weights", args, out_paths, overwrite,
            extra={"file": str(target), "format": ext,
                   "mesh": str(mesh_name), "armature": str(armature_name),
                   "source_untouched": True},
        )

    def pose_set(
        self,
        path: Any = "",
        armature_name: Any = "",
        pose: Any = None,
        poses: Any = None,
        frame: Any = None,
        output_path: Any = "",
        outputs: Any = None,
        overwrite: Any = False,
        tool: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Set bone rotations (degrees) at a frame (pose_set)."""
        tool = tool or (NAMESPACE + "pose_set")
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error
        out_paths, err = self._validate_out_paths(
            tool, "pose_set", target, output_path, outputs, overwrite)
        if err is not None:
            return err
        pose_items = self._string_list(pose) or self._string_list(poses)
        if not pose_items:
            return {
                "status": "error",
                "tool": tool,
                "operation": "pose_set",
                "file": str(target),
                "reason": (
                    "pose wajib diisi minimal satu, format "
                    "'nama_bone:rx,ry,rz' (derajat). Boleh berupa list."
                ),
            }
        args = [
            "--operasi", "pose_set",
            "--input", str(target),
        ]
        if str(armature_name or "").strip():
            args.extend(["--armature", str(armature_name)])
        for item in pose_items:
            args.extend(["--pose", item])
        if frame not in (None, ""):
            args.extend(["--frame", str(frame)])
        return self._run_script_outputs(
            tool, "pose_set", args, out_paths, overwrite,
            extra={"file": str(target), "format": ext,
                   "pose": pose_items,
                   "source_untouched": True},
        )

    def anim_bake(
        self,
        path: Any = "",
        armature_name: Any = "",
        frame_start: Any = None,
        start: Any = None,
        frame_end: Any = None,
        end: Any = None,
        step: Any = None,
        output_path: Any = "",
        outputs: Any = None,
        overwrite: Any = False,
        tool: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Bake the armature animation into keyframes on every bone."""
        tool = tool or (NAMESPACE + "anim_bake")
        target, ext, error = self._resolve_3d_file(path, tool)
        if error is not None:
            return error
        out_paths, err = self._validate_out_paths(
            tool, "anim_bake", target, output_path, outputs, overwrite)
        if err is not None:
            return err
        args = [
            "--operasi", "anim_bake",
            "--input", str(target),
        ]
        if str(armature_name or "").strip():
            args.extend(["--armature", str(armature_name)])
        start_value = frame_start if frame_start not in (None, "") else start
        end_value = frame_end if frame_end not in (None, "") else end
        if start_value not in (None, ""):
            args.extend(["--start", str(start_value)])
        if end_value not in (None, ""):
            args.extend(["--end", str(end_value)])
        if step not in (None, ""):
            args.extend(["--step", str(step)])
        return self._run_script_outputs(
            tool, "anim_bake", args, out_paths, overwrite,
            extra={"file": str(target), "format": ext,
                   "source_untouched": True},
        )

    def anim_retarget(
        self,
        source_path: Any = "",
        target_path: Any = "",
        armature_name: Any = "",
        map: Any = None,  # noqa: A002 - mirrors the CLI flag name
        mapping: Any = None,
        output_path: Any = "",
        outputs: Any = None,
        overwrite: Any = False,
        tool: str = "",
        **_: Any,
    ) -> Dict[str, Any]:
        """Copy the animation of a source armature onto a target armature."""
        tool = tool or (NAMESPACE + "anim_retarget")
        src_target, src_ext, src_error = self._resolve_3d_file(source_path, tool)
        if src_error is not None:
            return src_error
        out_paths, err = self._validate_out_paths(
            tool, "anim_retarget", src_target, output_path, outputs, overwrite)
        if err is not None:
            return err
        if not str(target_path or "").strip():
            return {
                "status": "error",
                "tool": tool,
                "operation": "anim_retarget",
                "file": str(src_target),
                "reason": (
                    "target_path wajib diisi (file model target yang menerima "
                    "animasi)."
                ),
            }
        dst_target, dst_ext, dst_error = self._resolve_3d_file(
            target_path, tool)
        if dst_error is not None:
            return dst_error
        map_items = self._string_list(map) or self._string_list(mapping)
        args = [
            "--operasi", "anim_retarget",
            "--source", str(src_target),
            "--target", str(dst_target),
        ]
        if str(armature_name or "").strip():
            args.extend(["--armature", str(armature_name)])
        for item in map_items:
            args.extend(["--map", item])
        return self._run_script_outputs(
            tool, "anim_retarget", args, out_paths, overwrite,
            extra={"source": str(src_target), "target": str(dst_target),
                   "source_format": src_ext, "target_format": dst_ext,
                   "source_untouched": True,
                   "target_modified": True},
        )

    def shutdown(self) -> None:
        """Nothing to shut down yet (stateless service)."""
        return None
