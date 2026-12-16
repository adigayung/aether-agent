"""Unity3dCoder service (v0.2.0) — read-only project intelligence.

Implemented (READ ONLY — never writes a file, never launches Unity):

* :meth:`Unity3dCoderService.project_scan` — Unity version, folder layout,
  ``Packages/manifest.json`` dependencies and ``*.asmdef`` assemblies;
* :meth:`Unity3dCoderService.scene_parse` — GameObjects, components,
  MonoBehaviour script GUIDs and broken prefab references of a ``.unity`` file;
* :meth:`Unity3dCoderService.script_scan` — regex based C# scan (classes,
  serialized / public fields, methods, ``using`` namespaces);
* :meth:`Unity3dCoderService.meta_check` — missing / invalid / duplicated
  ``.meta`` GUIDs under ``Assets/``.

Still SKELETON (untouched by this version, they answer ``not_implemented``):

* ``safe_edit``, ``compile_check``, ``editor_dump``.

Hard guarantees:

* importing this module has **no side effects**;
* it NEVER launches the Unity Editor, never spawns a child process and never
  writes anything (no process API is imported or used anywhere here);
* cache folders (``Library/``, ``Temp/``, ``Build/``, ``Obj/``) are never
  entered, never read;
* every failure is returned as ``{"status": "error", "reason": ...}`` — the
  public methods never raise;
* every payload is plain JSON-serialisable data (``str`` / ``int`` / ``bool`` /
  ``list`` / ``dict``).

Extra dependency: **none**. Unity scenes and ``.meta`` files are parsed with
PyYAML when it is importable (already available in the environment) and with a
small built-in line parser when it is not.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

#: Tool namespace used by the payloads.
NAMESPACE = "unity3d.coder."

#: Marker returned by the not-yet-implemented (skeleton) operations.
STATUS_NOT_IMPLEMENTED = "not_implemented"

#: Unity cache / temp / output folders that must never be entered or read.
SKIP_DIR_NAMES = frozenset({"library", "temp", "build", "obj"})

#: Unity class-id → component name (only the ids this extension reports).
_CLASS_ID_NAMES: Dict[str, str] = {
    "1": "GameObject",
    "4": "Transform",
    "20": "Camera",
    "23": "MeshRenderer",
    "33": "MeshFilter",
    "50": "Rigidbody2D",
    "54": "Rigidbody",
    "58": "CircleCollider2D",
    "61": "BoxCollider2D",
    "64": "MeshCollider",
    "65": "BoxCollider",
    "82": "AudioSource",
    "95": "Animator",
    "108": "Light",
    "114": "MonoBehaviour",
    "135": "SphereCollider",
    "136": "CapsuleCollider",
    "137": "SkinnedMeshRenderer",
    "143": "CharacterController",
    "212": "SpriteRenderer",
    "224": "RectTransform",
    "1001": "PrefabInstance",
}

#: Keys that carry a prefab link inside a scene document.
_PREFAB_KEYS = ("m_PrefabInstance", "m_PrefabAsset", "m_SourcePrefab")
#: Prefab keys where a *missing* ``guid`` key means "not a prefab link".
_PREFAB_KEYS_GUID_REQUIRED = ("m_SourcePrefab",)

#: ``--- !u!114 &123456`` document header of a Unity YAML file.
_DOC_HEADER_RE = re.compile(r"^--- !u!(\d+) &(-?\d+)(.*)$", re.MULTILINE)
#: Fallback (no-PyYAML) document splitter.
_DOC_SPLIT_RE = re.compile(r"^---\s*(?:!u!(\d+)\s+&(-?\d+).*)?$", re.MULTILINE)

#: C# helpers.
_USING_RE = re.compile(r"^\s*using\s+(?:static\s+)?([A-Za-z_][\w.]*)\s*;", re.MULTILINE)
_CLASS_RE = re.compile(
    r"\bclass\s+([A-Za-z_]\w*)\s*(?:<[^>{]*>)?\s*(?::\s*([^\{]+?))?\s*(?:\{|\bwhere\b)",
    re.MULTILINE,
)
_FIELD_DECL_RE = re.compile(
    r"^(?:(?:public|private|protected|internal|static|readonly|new|volatile)\s+)*"
    r"(?P<type>[A-Za-z_][\w.\[\]<>,\s]*?)\s+(?P<name>[A-Za-z_]\w*)\s*(?:=|;)"
)
_PUBLIC_FIELD_RE = re.compile(
    r"^\s*public\s+(?:(?:static|readonly|const|new|volatile)\s+)*"
    r"(?P<type>[A-Za-z_][\w.\[\]<>,\s]*?)\s+(?P<name>[A-Za-z_]\w*)\s*(?:=|;)"
)
_METHOD_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|internal|static|virtual|override|abstract"
    r"|sealed|async|extern|unsafe|partial|new)\s+)*"
    r"(?P<ret>[A-Za-z_][\w.\[\]<>,\s]*?)\s+(?P<name>[A-Za-z_]\w*)\s*(?:<[^>]*>)?\s*\(",
    re.MULTILINE,
)
_NON_METHOD_WORDS = frozenset(
    {
        "if", "for", "foreach", "while", "switch", "catch", "lock", "using",
        "fixed", "return", "new", "do", "else", "try", "nameof", "typeof",
        "sizeof", "await", "throw", "yield", "case", "goto",
    }
)

#: ``guid: <hex>`` line of a Unity ``.meta`` file.
_META_GUID_RE = re.compile(r"^\s*guid:\s*([0-9a-fA-F]*)\s*$", re.MULTILINE)
#: ``m_EditorVersion: 6000.0.23f1`` line of ProjectSettings/ProjectVersion.txt.
_EDITOR_VERSION_RE = re.compile(
    r"^\s*m_EditorVersion:\s*(\S+)\s*$", re.MULTILINE
)


class _UnityScanError(Exception):
    """Internal error → converted into a ``status: error`` JSON payload."""


# --------------------------------------------------------------------------- #
# Path helpers
# --------------------------------------------------------------------------- #
def _rel_posix(path: Path, root: Path) -> str:
    """``path`` as a POSIX string relative to ``root`` (best effort)."""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except Exception:
        try:
            return path.relative_to(root).as_posix()
        except Exception:
            return path.as_posix()


def _within(path: Path, root: Path) -> bool:
    """True when ``path`` (resolved) stays inside ``root`` (resolved)."""
    try:
        resolved = path.resolve()
        root_resolved = root.resolve()
    except Exception:
        return False
    return resolved == root_resolved or root_resolved in resolved.parents


def _walk_files(base: Path) -> Iterator[Path]:
    """Yield files below ``base``, never entering cache / temp / output dirs.

    ``os.walk`` is used with ``followlinks=False`` so a symlinked/junction
    directory is never descended into; symlinked entries are skipped too.
    """
    if not base.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(str(base), followlinks=False):
        kept: List[str] = []
        for name in sorted(dirnames):
            if name.lower() in SKIP_DIR_NAMES:
                continue
            candidate = Path(dirpath) / name
            if candidate.is_symlink():
                continue
            kept.append(name)
        dirnames[:] = kept
        for filename in sorted(filenames):
            candidate = Path(dirpath) / filename
            if candidate.is_symlink():
                continue
            yield candidate


def _read_text(path: Path, limit: int = 8_000_000) -> str:
    """Read a text file defensively (never raises on decode errors)."""
    with open(path, "rb") as handle:
        raw = handle.read(limit)
    return raw.decode("utf-8", errors="replace")


def _script_base(target: Path) -> Path:
    """Base folder used to render ``script_scan`` paths.

    Paths are reported the Unity way: relative to the project root (the parent
    of the nearest ``Assets`` ancestor) when the target lives inside a Unity
    ``Assets`` tree, otherwise relative to the input folder itself (or the
    file's own folder for a single-file input).
    """
    for candidate in [target] + list(target.parents):
        if candidate.name == "Assets":
            return candidate.parent
    try:
        return target if target.is_dir() else target.parent
    except Exception:  # pragma: no cover - defensive
        return target


def _file_id_of(value: Any) -> str:
    """Extract the ``fileID`` of a ``{fileID: N}`` mapping (or '')."""
    if isinstance(value, dict):
        fid = value.get("fileID")
        if fid is not None:
            return str(fid)
    return ""


def _guid_of(value: Any) -> Tuple[bool, str]:
    """Return ``(has_guid_key, guid)`` for a ``{fileID: N, guid: G}`` mapping."""
    if isinstance(value, dict):
        if "guid" in value:
            return True, str(value.get("guid") or "").strip()
        return False, ""
    return False, ""


def _int_or_str_key(value: str) -> Tuple[int, str]:
    try:
        return (int(value), "")
    except Exception:
        return (0, str(value))


# --------------------------------------------------------------------------- #
# Service
# --------------------------------------------------------------------------- #
class Unity3dCoderService:
    """Service for the Unity3dCoder extension.

    Args:
        storage: optional AETHER Extension storage facade (``context.storage``).
        extension_id: identity of the owning extension.
        editor_path: path to the Unity Editor executable (config, unused here).
        compile_check_enabled: whether compile checks are allowed (config).
        compile_timeout: compile-check timeout in seconds (config).
    """

    #: Operations implemented in this version (READ ONLY).
    IMPLEMENTED_METHODS: Tuple[str, ...] = (
        "project_scan",
        "scene_parse",
        "script_scan",
        "meta_check",
    )
    #: Operations that are still skeleton placeholders.
    SKELETON_METHODS: Tuple[str, ...] = (
        "safe_edit",
        "compile_check",
        "editor_dump",
    )

    def __init__(
        self,
        storage: Any = None,
        extension_id: str = "unity3d.coder",
        editor_path: str = "",
        compile_check_enabled: bool = True,
        compile_timeout: int = 300,
        **kwargs: Any,
    ) -> None:
        self._storage = storage
        self._extension_id = extension_id or "unity3d.coder"
        self._editor_path = str(editor_path or "")
        self._compile_check_enabled = bool(compile_check_enabled)
        try:
            self._compile_timeout = int(compile_timeout)
        except (TypeError, ValueError):
            self._compile_timeout = 300
        self._extra: Dict[str, Any] = dict(kwargs)
        self._shutdown = False

    # -----------------------------------------------------------------
    # Introspection
    # -----------------------------------------------------------------
    @property
    def extension_id(self) -> str:
        return self._extension_id

    @property
    def editor_path(self) -> str:
        return self._editor_path

    @property
    def compile_check_enabled(self) -> bool:
        return self._compile_check_enabled

    @property
    def compile_timeout(self) -> int:
        return self._compile_timeout

    @property
    def is_shutdown(self) -> bool:
        return self._shutdown

    def info(self) -> Dict[str, Any]:
        """Plain-dict description of the service state (never raises)."""
        return {
            "extension_id": self._extension_id,
            "editor_path": self._editor_path,
            "compile_check_enabled": self._compile_check_enabled,
            "compile_timeout": self._compile_timeout,
            "status": "partial",
            "implemented_tools": list(self.IMPLEMENTED_METHODS),
            "skeleton_tools": list(self.SKELETON_METHODS),
            "shutdown": self._shutdown,
        }

    # -----------------------------------------------------------------
    # Lifecycle
    # -----------------------------------------------------------------
    def shutdown(self) -> Dict[str, Any]:
        """Release service state. Nothing was launched, so this is a no-op."""
        self._shutdown = True
        return {"shutdown": True, "tool": NAMESPACE + "shutdown"}

    # -----------------------------------------------------------------
    # Error helpers (never raise to the caller)
    # -----------------------------------------------------------------
    @staticmethod
    def _error(tool: str, reason: str, **extra: Any) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "status": "error",
            "tool": NAMESPACE + tool,
            "reason": reason,
        }
        payload.update(extra)
        return payload

    @staticmethod
    def _require_dir(value: Any, what: str) -> Path:
        raw = "" if value is None else str(value).strip()
        if not raw:
            raise _UnityScanError(f"Path '{what}' wajib diisi dan tidak boleh kosong.")
        path = Path(raw)
        if not path.exists():
            raise _UnityScanError(f"Path '{what}' tidak ditemukan: {raw}")
        if not path.is_dir():
            raise _UnityScanError(f"Path '{what}' bukan sebuah folder: {raw}")
        return path

    @staticmethod
    def _require_file(value: Any, what: str, suffix: str) -> Path:
        raw = "" if value is None else str(value).strip()
        if not raw:
            raise _UnityScanError(f"Path '{what}' wajib diisi dan tidak boleh kosong.")
        path = Path(raw)
        if path.suffix.lower() != suffix:
            raise _UnityScanError(
                f"File '{path.name}' bukan file {suffix} — tool ini hanya menerima {suffix}."
            )
        if not path.is_file():
            raise _UnityScanError(f"File '{what}' tidak ditemukan: {raw}")
        return path

    # =================================================================
    # 1. project_scan  (READ ONLY)
    # =================================================================
    def project_scan(self, project_root: str) -> Dict[str, Any]:
        """Scan a Unity project: version, folders, packages, ``*.asmdef``."""
        try:
            result = self._project_scan(project_root)
        except _UnityScanError as exc:
            return self._error("project_scan", str(exc), project_root=str(project_root))
        except Exception as exc:  # noqa: BLE001 - never crash the Agent
            return self._error(
                "project_scan",
                f"Gagal memindai project: {type(exc).__name__}: {exc}",
                project_root=str(project_root),
            )
        return result

    def _project_scan(self, project_root: Any) -> Dict[str, Any]:
        root = self._require_dir(project_root, "project_root")
        settings_dir = root / "ProjectSettings"
        packages_dir = root / "Packages"
        assets_dir = root / "Assets"

        version_file = settings_dir / "ProjectVersion.txt"
        unity_version = "unknown"
        if version_file.is_file() and _within(version_file, root):
            try:
                match = _EDITOR_VERSION_RE.search(_read_text(version_file, 65536))
                if match and match.group(1).strip():
                    unity_version = match.group(1).strip()
            except Exception:
                unity_version = "unknown"

        packages: Dict[str, str] = {}
        manifest = packages_dir / "manifest.json"
        if manifest.is_file() and _within(manifest, root):
            try:
                data = json.loads(_read_text(manifest, 2_000_000))
            except Exception:
                data = {}
            deps = data.get("dependencies") if isinstance(data, dict) else None
            if isinstance(deps, dict):
                for name in sorted(deps, key=str):
                    packages[str(name)] = str(deps[name])

        asmdefs: List[Dict[str, str]] = []
        if assets_dir.is_dir():
            for path in _walk_files(assets_dir):
                if path.suffix.lower() != ".asmdef" or not _within(path, root):
                    continue
                asm_name = path.stem
                try:
                    payload = json.loads(_read_text(path, 1_000_000))
                    if isinstance(payload, dict):
                        declared = payload.get("name")
                        if isinstance(declared, str) and declared.strip():
                            asm_name = declared.strip()
                except Exception:
                    asm_name = path.stem
                asmdefs.append({"path": _rel_posix(path, root), "name": asm_name})
            asmdefs.sort(key=lambda item: item["path"])

        return {
            "status": "ok",
            "unity_version": unity_version,
            "has_assets": assets_dir.is_dir(),
            "has_packages": packages_dir.is_dir(),
            "has_project_settings": settings_dir.is_dir(),
            "packages": packages,
            "asmdefs": asmdefs,
        }

    # =================================================================
    # 2. scene_parse  (READ ONLY)
    # =================================================================
    def scene_parse(self, scene_path: str) -> Dict[str, Any]:
        """Parse a ``.unity`` scene: GameObjects, components, prefab refs."""
        try:
            result = self._scene_parse(scene_path)
        except _UnityScanError as exc:
            return self._error("scene_parse", str(exc), scene_path=str(scene_path))
        except Exception as exc:  # noqa: BLE001
            return self._error(
                "scene_parse",
                f"Gagal mem-parse scene: {type(exc).__name__}: {exc}",
                scene_path=str(scene_path),
            )
        return result

    def _scene_parse(self, scene_path: Any) -> Dict[str, Any]:
        path = self._require_file(scene_path, "scene_path", ".unity")
        text = _read_text(path)
        documents, parser = self._scene_documents(text)
        if not documents:
            raise _UnityScanError(
                f"File scene '{path.name}' tidak berisi dokumen YAML yang bisa dibaca."
            )
        analysis = self._analyse_scene(documents)
        return {
            "status": "ok",
            "scene": path.as_posix(),
            "parser": parser,
            "game_objects": analysis["game_objects"],
            "monobehaviours": analysis["monobehaviours"],
            "missing_scripts": analysis["missing_scripts"],
            "broken_prefab_refs": analysis["broken_prefab_refs"],
        }

    # -- document extraction ------------------------------------------------
    def _scene_documents(self, text: str) -> Tuple[List[Dict[str, Any]], str]:
        """Return ``(documents, parser_name)`` for the scene text.

        Each document is a dict ``{"__unity_file_id__": str, "__unity_class_id__":
        str, "<DocKey>": {...}}``. PyYAML is used when available; otherwise a
        small line parser extracts the same keys.
        """
        try:
            import yaml  # type: ignore

            documents = self._scene_documents_yaml(text, yaml)
            if documents:
                return documents, "pyyaml"
        except Exception:
            pass
        return self._scene_documents_fallback(text), "fallback"

    @staticmethod
    def _scene_documents_yaml(text: str, yaml_module: Any) -> List[Dict[str, Any]]:
        """Parse Unity's multi-document YAML with PyYAML.

        Unity tags every document (``--- !u!114 &123``). The tag/anchor is
        rewritten into two plain keys so ``yaml.safe_load_all`` never needs a
        custom constructor and the ``fileID``/class id survive the parse.
        """

        def _replace(match: "re.Match[str]") -> str:
            return (
                "---\n__unity_class_id__: '%s'\n__unity_file_id__: '%s'"
                % (match.group(1), match.group(2))
            )

        rewritten = _DOC_HEADER_RE.sub(_replace, text)
        documents: List[Dict[str, Any]] = []
        for raw in yaml_module.safe_load_all(rewritten):
            if not isinstance(raw, dict):
                continue
            item = dict(raw)
            item["__unity_class_id__"] = str(item.get("__unity_class_id__", "") or "")
            item["__unity_file_id__"] = str(item.get("__unity_file_id__", "") or "")
            if item.get("__unity_class_id__") or item.get("__unity_file_id__"):
                documents.append(item)
        return documents

    @staticmethod
    def _scene_documents_fallback(text: str) -> List[Dict[str, Any]]:
        """Line based fallback parser (used when PyYAML is unavailable)."""
        documents: List[Dict[str, Any]] = []
        chunks = _DOC_SPLIT_RE.split(text)
        # ``re.split`` with 2 groups → [pre, class_id, file_id, body, class_id, ...]
        index = 1
        while index + 2 < len(chunks):
            class_id = chunks[index] or ""
            file_id = chunks[index + 1] or ""
            body = chunks[index + 2] or ""
            index += 3
            doc_key = ""
            for line in body.splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and stripped.endswith(":"):
                    doc_key = stripped[:-1].strip()
                    break
            if not doc_key:
                continue
            payload: Dict[str, Any] = {}

            def _scalar(key: str) -> Optional[str]:
                match = re.search(
                    r"^\s*%s:[ \t]*(.*)$" % re.escape(key), body, re.MULTILINE
                )
                return match.group(1).strip() if match else None

            name = _scalar("m_Name")
            if name is not None:
                payload["m_Name"] = name.strip("'\"")

            def _ref(key: str) -> Optional[Dict[str, str]]:
                match = re.search(
                    r"^\s*%s:[ \t]*\{(.*)\}\s*$" % re.escape(key), body, re.MULTILINE
                )
                if not match:
                    return None
                inner = match.group(1)
                ref: Dict[str, str] = {}
                fid = re.search(r"fileID:\s*(-?\d+)", inner)
                if fid:
                    ref["fileID"] = fid.group(1)
                guid = re.search(r"guid:\s*([0-9a-fA-F]*)", inner)
                if guid:
                    ref["guid"] = guid.group(1)
                return ref

            for key in (
                "m_GameObject",
                "m_Script",
                "m_PrefabInstance",
                "m_PrefabAsset",
                "m_SourcePrefab",
            ):
                ref = _ref(key)
                if ref is not None:
                    payload[key] = ref

            document: Dict[str, Any] = {
                "__unity_class_id__": str(class_id),
                "__unity_file_id__": str(file_id),
                doc_key: payload,
            }
            documents.append(document)
        return documents

    # -- shared analysis ----------------------------------------------------
    def _analyse_scene(self, documents: List[Dict[str, Any]]) -> Dict[str, Any]:
        game_objects: Dict[str, Dict[str, Any]] = {}
        components: List[Tuple[str, str, str, Dict[str, Any]]] = []
        broken_prefab_refs: List[Dict[str, Any]] = []
        monobehaviours: List[Dict[str, Any]] = []
        missing_scripts: List[Dict[str, Any]] = []

        for document in documents:
            class_id = str(document.get("__unity_class_id__") or "")
            file_id = str(document.get("__unity_file_id__") or "")
            doc_key, payload = self._doc_body(document, class_id)
            if not doc_key:
                continue

            if doc_key == "GameObject":
                name = payload.get("m_Name")
                game_objects[file_id] = {
                    "name": str(name).strip() if isinstance(name, (str, int, float)) else "",
                    "file_id": file_id,
                    "components": [],
                }
                continue

            components.append((doc_key, class_id, file_id, payload))

            for key in _PREFAB_KEYS:
                if key not in payload:
                    continue
                value = payload.get(key)
                has_guid_key, guid = _guid_of(value)
                empty_value = value is None or value == "" or value == {}
                broken = empty_value or (has_guid_key and guid in ("", "0"))
                if not broken and not has_guid_key and key in _PREFAB_KEYS_GUID_REQUIRED:
                    broken = True
                if broken:
                    broken_prefab_refs.append(
                        {
                            "key": key,
                            "document": doc_key,
                            "file_id": file_id,
                            "game_object_file_id": _file_id_of(payload.get("m_GameObject")),
                            "guid": guid,
                            "reason": "referensi prefab tanpa guid",
                        }
                    )

        # Attach components to their GameObject and collect MonoBehaviour info.
        for doc_key, class_id, file_id, payload in components:
            go_id = _file_id_of(payload.get("m_GameObject"))
            go_name = game_objects.get(go_id, {}).get("name", "")
            label = doc_key if doc_key not in ("", class_id) else _CLASS_ID_NAMES.get(
                class_id, class_id or "Unknown"
            )
            if doc_key == "MonoBehaviour":
                script = payload.get("m_Script")
                _, guid = _guid_of(script)
                script_file_id = _file_id_of(script)
                declared_name = payload.get("m_Name")
                script_name = (
                    str(declared_name).strip()
                    if isinstance(declared_name, (str, int, float)) and str(declared_name).strip()
                    else ""
                )
                label = script_name or "MonoBehaviour"
                monobehaviours.append(
                    {
                        "game_object": go_name,
                        "game_object_file_id": go_id,
                        "component_file_id": file_id,
                        "name": script_name,
                        "guid": guid,
                        "script_file_id": script_file_id,
                    }
                )
                if guid in ("", "0"):
                    missing_scripts.append(
                        {
                            "game_object": go_name,
                            "game_object_file_id": go_id,
                            "component_file_id": file_id,
                            "guid": guid,
                            "script_file_id": script_file_id,
                            "reason": "m_Script kosong atau guid = 0",
                        }
                    )
            target = game_objects.get(go_id)
            if target is not None and label:
                target["components"].append(label)

        ordered_objects = sorted(
            game_objects.values(), key=lambda item: _int_or_str_key(item["file_id"])
        )
        monobehaviours.sort(
            key=lambda item: (
                _int_or_str_key(str(item["component_file_id"])),
                str(item["game_object"]),
            )
        )
        missing_scripts.sort(key=lambda item: _int_or_str_key(str(item["component_file_id"])))
        broken_prefab_refs.sort(key=lambda item: _int_or_str_key(str(item["file_id"])))
        return {
            "game_objects": ordered_objects,
            "monobehaviours": monobehaviours,
            "missing_scripts": missing_scripts,
            "broken_prefab_refs": broken_prefab_refs,
        }

    @staticmethod
    def _doc_body(document: Dict[str, Any], class_id: str) -> Tuple[str, Dict[str, Any]]:
        """Return ``(doc_key, payload_mapping)`` of one scene document."""
        for key, value in document.items():
            if key.startswith("__unity_"):
                continue
            if isinstance(value, dict):
                return str(key), value
            return str(key), {}
        return _CLASS_ID_NAMES.get(class_id, ""), {}

    # =================================================================
    # 3. script_scan  (READ ONLY)
    # =================================================================
    def script_scan(self, path: str) -> Dict[str, Any]:
        """Regex scan of one ``.cs`` file or every ``.cs`` under a folder."""
        try:
            result = self._script_scan(path)
        except _UnityScanError as exc:
            return self._error("script_scan", str(exc), path=str(path))
        except Exception as exc:  # noqa: BLE001
            return self._error(
                "script_scan",
                f"Gagal memindai script: {type(exc).__name__}: {exc}",
                path=str(path),
            )
        return result

    def _script_scan(self, path_value: Any) -> Dict[str, Any]:
        raw = "" if path_value is None else str(path_value).strip()
        if not raw:
            raise _UnityScanError("Path 'path' wajib diisi dan tidak boleh kosong.")
        target = Path(raw)
        if not target.exists():
            raise _UnityScanError(f"Path tidak ditemukan: {raw}")

        if target.is_file():
            if target.suffix.lower() != ".cs":
                raise _UnityScanError(
                    f"File '{target.name}' bukan file .cs — tool ini hanya menerima "
                    ".cs atau sebuah folder."
                )
            files = [target]
        elif target.is_dir():
            files = [p for p in _walk_files(target) if p.suffix.lower() == ".cs"]
        else:
            raise _UnityScanError(f"Path bukan file .cs atau folder: {raw}")

        base = _script_base(target)
        scanned = [self._scan_cs_file(item, base) for item in files]
        scanned.sort(key=lambda item: item["path"])
        return {"status": "ok", "files": scanned}

    def _scan_cs_file(self, path: Path, base: Path) -> Dict[str, Any]:
        text = _read_text(path)
        lines = text.splitlines()
        usings = sorted({match.strip() for match in _USING_RE.findall(text)})

        class_matches = list(_CLASS_RE.finditer(text))
        line_starts = [0]
        for index, line in enumerate(lines):
            line_starts.append(line_starts[-1] + len(line) + 1)

        def _line_of(offset: int) -> int:
            # 1-based line number of a character offset
            lo, hi = 0, len(line_starts) - 1
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if line_starts[mid] <= offset:
                    lo = mid
                else:
                    hi = mid - 1
            return lo + 1

        classes: List[Dict[str, Any]] = []
        for order, match in enumerate(class_matches):
            start_line = _line_of(match.start())
            end_line = (
                _line_of(class_matches[order + 1].start()) - 1
                if order + 1 < len(class_matches)
                else len(lines)
            )
            bases = match.group(2) or ""
            base_name = ""
            for item in bases.split(","):
                cleaned = re.sub(r"<.*?>", "", item).strip()
                if cleaned:
                    base_name = cleaned
                    break
            body_lines = lines[max(start_line - 1, 0):max(end_line, 0)]
            classes.append(
                {
                    "name": match.group(1),
                    "base": base_name,
                    "methods": self._extract_methods(body_lines),
                    "method_signatures": self._extract_method_signatures(body_lines),
                    "serialize_fields": self._extract_serialize_fields(body_lines),
                    "public_fields": self._extract_public_fields(body_lines),
                }
            )
        return {"path": _rel_posix(path, base), "classes": classes, "usings": usings}

    @staticmethod
    def _extract_methods(body_lines: List[str]) -> List[str]:
        names: List[str] = []
        for match in _METHOD_RE.finditer("\n".join(body_lines)):
            name = match.group("name")
            ret = match.group("ret").strip()
            if name.lower() in _NON_METHOD_WORDS or ret in _NON_METHOD_WORDS:
                continue
            if name not in names:
                names.append(name)
        return names

    @staticmethod
    def _extract_method_signatures(body_lines: List[str]) -> List[str]:
        signatures: List[str] = []
        for line in body_lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("//"):
                continue
            match = _METHOD_RE.match(line)
            if not match:
                continue
            name = match.group("name")
            ret = match.group("ret").strip()
            if name.lower() in _NON_METHOD_WORDS or ret in _NON_METHOD_WORDS:
                continue
            if stripped not in signatures:
                signatures.append(stripped)
        return signatures

    @staticmethod
    def _extract_serialize_fields(body_lines: List[str]) -> List[Dict[str, str]]:
        fields: List[Dict[str, str]] = []
        for index, raw in enumerate(body_lines):
            stripped = raw.strip()
            if "[SerializeField]" not in stripped.replace(" ", ""):
                continue
            remainder = stripped.replace("[SerializeField]", "").strip()
            candidates = [remainder] if remainder else []
            for follow in body_lines[index + 1:index + 4]:
                follow_stripped = follow.strip()
                if not follow_stripped:
                    continue
                if follow_stripped.startswith("["):
                    continue
                candidates.append(follow_stripped)
                break
            for candidate in candidates:
                match = _FIELD_DECL_RE.match(candidate)
                if match:
                    entry = {
                        "type": match.group("type").strip(),
                        "name": match.group("name"),
                    }
                    if entry not in fields:
                        fields.append(entry)
                    break
        return fields

    @staticmethod
    def _extract_public_fields(body_lines: List[str]) -> List[Dict[str, str]]:
        fields: List[Dict[str, str]] = []
        for line in body_lines:
            match = _PUBLIC_FIELD_RE.match(line)
            if not match:
                continue
            entry = {"type": match.group("type").strip(), "name": match.group("name")}
            if entry not in fields:
                fields.append(entry)
        return fields

    # =================================================================
    # 4. meta_check  (READ ONLY)
    # =================================================================
    def meta_check(self, project_root: str) -> Dict[str, Any]:
        """Report missing / invalid ``.meta`` files and duplicated GUIDs."""
        try:
            result = self._meta_check(project_root)
        except _UnityScanError as exc:
            return self._error("meta_check", str(exc), project_root=str(project_root))
        except Exception as exc:  # noqa: BLE001
            return self._error(
                "meta_check",
                f"Gagal memeriksa .meta: {type(exc).__name__}: {exc}",
                project_root=str(project_root),
            )
        return result

    def _meta_check(self, project_root: Any) -> Dict[str, Any]:
        root = self._require_dir(project_root, "project_root")
        assets_dir = root / "Assets"
        if not assets_dir.is_dir():
            raise _UnityScanError(
                f"Folder 'Assets/' tidak ditemukan di project_root: {root.as_posix()}"
            )

        total_files = 0
        total_meta = 0
        missing_meta: List[Dict[str, str]] = []
        invalid_meta: List[Dict[str, str]] = []
        guid_map: Dict[str, List[str]] = {}

        for path in _walk_files(assets_dir):
            if not _within(path, root):
                continue
            if path.suffix.lower() == ".meta":
                total_meta += 1
                continue
            total_files += 1
            asset_rel = _rel_posix(path, root)
            meta_path = Path(str(path) + ".meta")
            if not meta_path.is_file() or not _within(meta_path, root):
                missing_meta.append({"path": asset_rel})
                continue
            meta_rel = _rel_posix(meta_path, root)
            try:
                meta_text = _read_text(meta_path, 200_000)
            except Exception as exc:  # unreadable .meta is an invalid .meta
                invalid_meta.append(
                    {"path": asset_rel, "meta": meta_rel, "reason": f"tidak bisa dibaca: {exc}"}
                )
                continue
            match = _META_GUID_RE.search(meta_text)
            guid = (match.group(1) or "").strip() if match else ""
            if not guid:
                invalid_meta.append(
                    {
                        "path": asset_rel,
                        "meta": meta_rel,
                        "reason": "guid kosong atau tidak ditemukan di .meta",
                    }
                )
                continue
            guid_map.setdefault(guid, []).append(asset_rel)

        duplicate_guid = [
            {"guid": guid, "files": sorted(files)}
            for guid, files in sorted(guid_map.items())
            if len(files) > 1
        ]
        missing_meta.sort(key=lambda item: item["path"])
        invalid_meta.sort(key=lambda item: item["path"])

        return {
            "status": "ok",
            "total_files": total_files,
            "total_meta": total_meta,
            "missing_meta": missing_meta,
            "invalid_meta": invalid_meta,
            "duplicate_guid": duplicate_guid,
        }

    # -----------------------------------------------------------------
    # Skeleton operation methods (NOT implemented — unchanged)
    # -----------------------------------------------------------------
    def _not_implemented(self, tool: str, **context: Any) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "status": STATUS_NOT_IMPLEMENTED,
            "tool": NAMESPACE + tool,
            "message": "Unity3dCoder skeleton — not implemented yet.",
        }
        payload.update(context)
        return payload

    def safe_edit(self, file_path: str, edit_instruction: str) -> Dict[str, Any]:
        """[placeholder] guarded edit. The skeleton edits nothing."""
        return self._not_implemented(
            "safe_edit",
            file_path=file_path,
            edit_instruction=edit_instruction,
        )

    def compile_check(self, project_root: str, editor_path: Optional[str] = None) -> Dict[str, Any]:
        """[placeholder] Unity compile check. Never starts the Unity Editor here."""
        return self._not_implemented(
            "compile_check",
            project_root=project_root,
            editor_path=editor_path or self._editor_path,
        )

    def editor_dump(self, project_root: str, dump_type: str) -> Dict[str, Any]:
        """[placeholder] Editor dump. Never writes an editor script / runs Unity here."""
        return self._not_implemented(
            "editor_dump",
            project_root=project_root,
            dump_type=dump_type,
        )

    # -----------------------------------------------------------------
    # Introspection helpers (tests / docs)
    # -----------------------------------------------------------------
    def placeholder_methods(self) -> List[str]:
        """Names of the operations that are still placeholders."""
        return list(self.SKELETON_METHODS)

    def implemented_methods(self) -> List[str]:
        """Names of the operations implemented in this version."""
        return list(self.IMPLEMENTED_METHODS)


__all__ = [
    "Unity3dCoderService",
    "NAMESPACE",
    "STATUS_NOT_IMPLEMENTED",
    "SKIP_DIR_NAMES",
]
