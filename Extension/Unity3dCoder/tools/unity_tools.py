"""Unity3dCoder tool layer (v0.2.0).

Same shape as ``Extension/playwright/tools/playwright_tools.py``:

* every tool has a **namespaced** name (``unity3d.coder.<action>``) so it is a
  valid AETHER capability and can live in the shared ToolRegistry next to the
  Playwright / built-in tools without clashing;
* every tool exposes a JSON-schema-like ``input_schema``;
* every tool delegates to :class:`Unity3dCoderService` and returns plain dicts.

Implemented READ-ONLY tools (v0.2.0): ``project_scan``, ``scene_parse``,
``script_scan``, ``meta_check`` — they really scan the Unity project (nothing
is written, Unity is never launched). Still skeleton (answer
``{"status": "not_implemented", ...}``): ``safe_edit``, ``compile_check``,
``editor_dump``.

Workspace root: the root every path guard validates against is the one INJECTED
by the caller (``build_unity_tools(service, root=...)`` / ``tool.with_root(root)``
from ``agent_ai.tools.registry.build_registry(root=...)``). Only when nothing is
injected the tools fall back to the AETHER default root (backward compatible).

Hard guarantees:

* nothing here launches the Unity Editor, writes a file or creates a C# editor
  script;
* every incoming path goes through the EXISTING AETHER workspace boundary
  helper (``agent_ai.tools.filesystem._resolve_within_root``), so path
  traversal and symlink escape are rejected with ``ToolValidationError``;
* every other failure (wrong suffix, missing file, unparseable content) is
  returned as ``{"status": "error", "reason": ...}`` — never raised, so the
  Agent loop cannot crash;
* ``action_class`` / ``approval_mode`` are declared declaratively: read tools
  are ``ActionClass.READ_ONLY``, write / Unity-launching tools ask for approval
  (``PolicyMode.REQUIRE_APPROVAL``).
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from agent_ai.permission.models import ActionClass, PolicyMode
from agent_ai.tools.base import BaseTool, ToolValidationError

try:  # workspace boundary helper yang sudah ada di AETHER core
    from agent_ai.tools.filesystem import _resolve_within_root
except Exception:  # pragma: no cover - boundary helper tidak tersedia

    def _resolve_within_root(path: str, root: Path) -> Path:  # type: ignore[misc]
        raise ToolValidationError(
            "AETHER workspace boundary helper tidak tersedia; path ditolak."
        )

if TYPE_CHECKING:  # pragma: no cover - typing only, avoids runtime import
    from ..services.unity_service import Unity3dCoderService


# --- Tahap 4: ``_asset_guid`` dipindah ke scene_tools.py --------------------
# Definisi lama di sini sudah TIDAK ADA lagi; helper bersama itu sekarang
# tinggal di scene_tools.py (dekat ``_META_GUID_RE``) supaya bisa dipakai
# bareng modul material_tools.py tanpa import circular. Nama ``_asset_guid``
# di-rebind dari scene_tools.py sehingga AudioSetClipTool / AnimatorAssignTool
# di file ini memakai implementasi yang sama (tidak diduplikasi).
# Tidak circular: scene_tools.py tidak meng-import unity_tools.py.
try:  # jalur normal: direktori tools/ ada di sys.path
    from scene_tools import _asset_guid  # noqa: E402,F401
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    import importlib.util as _ilu_guid
    import sys as _sys_guid

    _st_mod_guid = _sys_guid.modules.get("scene_tools")
    if _st_mod_guid is None:
        _spec_guid = _ilu_guid.spec_from_file_location(
            "scene_tools", str(Path(__file__).resolve().parent / "scene_tools.py")
        )
        if _spec_guid is None or _spec_guid.loader is None:  # pragma: no cover
            raise ImportError("Cannot load scene_tools.py")
        _st_mod_guid = _ilu_guid.module_from_spec(_spec_guid)
        _sys_guid.modules["scene_tools"] = _st_mod_guid
        _spec_guid.loader.exec_module(_st_mod_guid)
    _asset_guid = _st_mod_guid._asset_guid


def _scene_component_doc(asset: Path, go_file_id: str, doc_key: str) -> str:
    """Body dokumen ``doc_key`` (mis. ``'AudioSource:'``) milik GameObject ``go_file_id``."""
    if not go_file_id:
        return ""
    try:
        text = asset.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - best effort
        return ""
    docs = list(_SCENE_DOC_RE.finditer(text))
    for index, match in enumerate(docs):
        start = match.end()
        end = docs[index + 1].start() if index + 1 < len(docs) else len(text)
        body = text[start:end]
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        if not lines or lines[0] != doc_key + ":":
            continue
        ref = _SCENE_GO_REF_RE.search(body)
        if ref is not None and ref.group(1) == go_file_id:
            return body
    return ""


def _doc_number(doc: str, key: str) -> Optional[float]:
    """Nilai numerik field ``key`` (``Key:`` atau ``m_Key:``) dalam dokumen komponen."""
    if not doc:
        return None
    match = re.search(
        r"^[ \t]*(?:m_)?" + re.escape(key) + r":[ \t]*([-0-9.eE+]+)[ \t]*$", doc, re.M
    )
    if match is None:
        return None
    try:
        return float(match.group(1))
    except Exception:  # noqa: BLE001 - bukan angka
        return None


def _scene_name_candidates(root: Path, scene_name: str) -> List[Path]:
    """Semua ``<scene_name>.unity`` di bawah ``Assets/`` (sorted, dedup)."""
    assets = root / "Assets"
    if not assets.is_dir():
        return []
    wanted = scene_name.lower()
    try:
        found = sorted(
            path for path in assets.rglob("*.unity") if path.stem.lower() == wanted
        )
    except Exception:  # noqa: BLE001 - best effort
        return []
    return found


# --- Tahap 1 pemecahan unity_tools.py ---------------------------------------
# Tool Scene (parse / attach / detach / create / move / delete / set_parent /
# set_tag / add_component + factory ``build_scene_*``) sekarang tinggal di
# ``scene_tools.py``. Definisi lama di file ini SENGAJA belum dihapus (tahap 1);
# import di bawah me-rebind nama publik Scene ke implementasi scene_tools.py.
# Tidak circular: scene_tools.py tidak meng-import unity_tools.py.
_SCENE_PUBLIC_NAMES = (
    "SceneParseTool",
    "SceneAttachTool",
    "SceneDetachTool",
    "SceneCreateTool",
    "SceneMoveTool",
    "SceneDeleteTool",
    "SceneSetParentTool",
    "SceneSetTagTool",
    "SceneAddComponentTool",
    "SceneNewTool",
    "build_scene_attach_tool",
    "build_scene_detach_tool",
    "build_scene_create_tool",
    "build_scene_move_tool",
    "build_scene_delete_tool",
    "build_scene_set_parent_tool",
    "build_scene_set_tag_tool",
    "build_scene_add_component_tool",
    "build_scene_new_tool",
)

try:  # jalur normal: direktori tools/ ada di sys.path
    from scene_tools import (  # noqa: E402,F401
        SceneParseTool,
        SceneAttachTool,
        SceneDetachTool,
        SceneCreateTool,
        SceneMoveTool,
        SceneDeleteTool,
        SceneSetParentTool,
        SceneSetTagTool,
        SceneAddComponentTool,
        SceneNewTool,
        build_scene_attach_tool,
        build_scene_detach_tool,
        build_scene_create_tool,
        build_scene_move_tool,
        build_scene_delete_tool,
        build_scene_set_parent_tool,
        build_scene_set_tag_tool,
        build_scene_add_component_tool,
        build_scene_new_tool,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    import importlib.util as _ilu
    import sys as _sys

    _st_mod = _sys.modules.get("scene_tools")
    if _st_mod is None:
        _spec = _ilu.spec_from_file_location(
            "scene_tools", str(Path(__file__).resolve().parent / "scene_tools.py")
        )
        if _spec is None or _spec.loader is None:  # pragma: no cover
            raise ImportError("Cannot load scene_tools.py")
        _st_mod = _ilu.module_from_spec(_spec)
        _sys.modules["scene_tools"] = _st_mod
        _spec.loader.exec_module(_st_mod)
    globals().update({_n: getattr(_st_mod, _n) for _n in _SCENE_PUBLIC_NAMES})


# --- Tahap 2 pemecahan unity_tools.py ---------------------------------------
# Tool Prefab (prefab_set_field / prefab_create_from_fbx / prefab_instantiate +
# factory build_prefab_*) sekarang tinggal di prefab_tools.py. Definisi lama di
# file ini SENGAJA belum dihapus (tahap 2); import di bawah me-rebind nama
# publik Prefab ke implementasi prefab_tools.py.
# Tidak circular: prefab_tools.py tidak meng-import unity_tools.py.
_PREFAB_PUBLIC_NAMES = (
    "PrefabSetFieldTool",
    "PrefabCreateFromFbxTool",
    "PrefabInstantiateTool",
    "build_prefab_set_field_tool",
    "build_prefab_create_from_fbx_tool",
    "build_prefab_instantiate_tool",
)

try:  # jalur normal: direktori tools/ ada di sys.path
    from prefab_tools import (  # noqa: E402,F401
        PrefabSetFieldTool,
        PrefabCreateFromFbxTool,
        PrefabInstantiateTool,
        build_prefab_set_field_tool,
        build_prefab_create_from_fbx_tool,
        build_prefab_instantiate_tool,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    import importlib.util as _ilu
    import sys as _sys

    _pf_mod = _sys.modules.get("prefab_tools")
    if _pf_mod is None:
        _spec = _ilu.spec_from_file_location(
            "prefab_tools", str(Path(__file__).resolve().parent / "prefab_tools.py")
        )
        if _spec is None or _spec.loader is None:  # pragma: no cover
            raise ImportError("Cannot load prefab_tools.py")
        _pf_mod = _ilu.module_from_spec(_spec)
        _sys.modules["prefab_tools"] = _pf_mod
        _spec.loader.exec_module(_pf_mod)
    globals().update({_n: getattr(_pf_mod, _n) for _n in _PREFAB_PUBLIC_NAMES})


# --- Tahap 3 pemecahan unity_tools.py ---------------------------------------
# Tool Asset Import (asset_import + factory build_asset_import_tool) sekarang
# tinggal di asset_import_tools.py. Definisi lama di file ini SENGAJA belum
# dihapus (tahap 3); import di bawah me-rebind nama publik Asset Import ke
# implementasi asset_import_tools.py.
# Tidak circular: asset_import_tools.py tidak meng-import unity_tools.py.
_ASSET_IMPORT_PUBLIC_NAMES = (
    "AssetImportTool",
    "build_asset_import_tool",
)

try:  # jalur normal: direktori tools/ ada di sys.path
    from asset_import_tools import (  # noqa: E402,F401
        AssetImportTool,
        build_asset_import_tool,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    import importlib.util as _ilu
    import sys as _sys

    _ai_mod = _sys.modules.get("asset_import_tools")
    if _ai_mod is None:
        _spec = _ilu.spec_from_file_location(
            "asset_import_tools",
            str(Path(__file__).resolve().parent / "asset_import_tools.py"),
        )
        if _spec is None or _spec.loader is None:  # pragma: no cover
            raise ImportError("Cannot load asset_import_tools.py")
        _ai_mod = _ilu.module_from_spec(_spec)
        _sys.modules["asset_import_tools"] = _ai_mod
        _spec.loader.exec_module(_ai_mod)
    globals().update({_n: getattr(_ai_mod, _n) for _n in _ASSET_IMPORT_PUBLIC_NAMES})


# --- Tahap 4 pemecahan unity_tools.py ---------------------------------------
# Tool Material (material_assign + factory build_material_assign_tool +
# helper _build_material_assign_script) sekarang tinggal di material_tools.py.
# Definisi lama di file ini SENGAJA belum dihapus (tahap 4); import di bawah
# me-rebind nama publik Material ke implementasi material_tools.py.
# Tidak circular: material_tools.py tidak meng-import unity_tools.py (helper
# bersama _asset_guid diambil dari scene_tools.py).
_MATERIAL_PUBLIC_NAMES = (
    "MaterialAssignTool",
    "build_material_assign_tool",
    "_build_material_assign_script",
)

try:  # jalur normal: direktori tools/ ada di sys.path
    from material_tools import (  # noqa: E402,F401
        MaterialAssignTool,
        build_material_assign_tool,
        _build_material_assign_script,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    import importlib.util as _ilu
    import sys as _sys

    _mt_mod = _sys.modules.get("material_tools")
    if _mt_mod is None:
        _spec = _ilu.spec_from_file_location(
            "material_tools", str(Path(__file__).resolve().parent / "material_tools.py")
        )
        if _spec is None or _spec.loader is None:  # pragma: no cover
            raise ImportError("Cannot load material_tools.py")
        _mt_mod = _ilu.module_from_spec(_spec)
        _sys.modules["material_tools"] = _mt_mod
        _spec.loader.exec_module(_mt_mod)
    globals().update({_n: getattr(_mt_mod, _n) for _n in _MATERIAL_PUBLIC_NAMES})


# --- Tahap 5 pemecahan unity_tools.py ---------------------------------------
# Kelompok Animation (animator_assign + bagian script-builder animator_set)
# sekarang tinggal di animation_tools.py. Definisi lama di file ini SENGAJA
# belum dihapus (tahap 5); import di bawah me-rebind nama publik Animation ke
# implementasi animation_tools.py.
# AnimatorSetTool + build_animator_set_tool SENGAJA DITINGGAL di file ini
# karena masih memakai helper bersama SET_VALUE_TOLERANCE / _set_number /
# _set_int / _set_bool / _set_as_number / _set_as_int / _set_as_bool / _unq /
# _unity_lock_message yang juga dipakai ImportSetTool + PhysicsSetTool.
# Tidak circular: animation_tools.py tidak meng-import unity_tools.py (helper
# bersama diambil dari scene_tools.py / prefab_tools.py).
_ANIMATION_PUBLIC_NAMES = (
    "_ANIMATOR_ASSIGN_SCRIPT_NAME",
    "_ANIMATOR_ASSIGN_METHOD",
    "_ANIMATOR_ASSIGN_TIMEOUT",
    "_ANIMATOR_ASSIGN_SCRIPT_TEMPLATE",
    "_build_animator_assign_script",
    "AnimatorAssignTool",
    "build_animator_assign_tool",
    "ANIMATOR_PARAM_TYPES",
    "ANIMATOR_CONDITION_MODES",
    "ANIMATOR_INTERRUPTION_SOURCES",
    "_ANIMATOR_SET_SCRIPT_NAME",
    "_ANIMATOR_SET_METHOD",
    "_ANIMATOR_SET_TIMEOUT",
    "_ANIMATOR_SET_SCRIPT_TEMPLATE",
    "_cs_string_array",
    "_cs_bool_array",
    "_cs_float_array",
    "_build_animator_set_script",
)

try:  # jalur normal: direktori tools/ ada di sys.path
    from animation_tools import (  # noqa: E402,F401
        _ANIMATOR_ASSIGN_SCRIPT_NAME,
        _ANIMATOR_ASSIGN_METHOD,
        _ANIMATOR_ASSIGN_TIMEOUT,
        _ANIMATOR_ASSIGN_SCRIPT_TEMPLATE,
        _build_animator_assign_script,
        AnimatorAssignTool,
        build_animator_assign_tool,
        ANIMATOR_PARAM_TYPES,
        ANIMATOR_CONDITION_MODES,
        ANIMATOR_INTERRUPTION_SOURCES,
        _ANIMATOR_SET_SCRIPT_NAME,
        _ANIMATOR_SET_METHOD,
        _ANIMATOR_SET_TIMEOUT,
        _ANIMATOR_SET_SCRIPT_TEMPLATE,
        _cs_string_array,
        _cs_bool_array,
        _cs_float_array,
        _build_animator_set_script,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    import importlib.util as _ilu3
    import sys as _sys3

    _at_mod = _sys3.modules.get("animation_tools")
    if _at_mod is None:
        _spec = _ilu3.spec_from_file_location(
            "animation_tools",
            str(Path(__file__).resolve().parent / "animation_tools.py"),
        )
        if _spec is None or _spec.loader is None:  # pragma: no cover
            raise ImportError("Cannot load animation_tools.py")
        _at_mod = _ilu3.module_from_spec(_spec)
        _sys3.modules["animation_tools"] = _at_mod
        _spec.loader.exec_module(_at_mod)
    globals().update({_n: getattr(_at_mod, _n) for _n in _ANIMATION_PUBLIC_NAMES})


# --- Tahap 6 pemecahan unity_tools.py ---------------------------------------
# SEMUA Set-tool (ImportSetTool / AnimatorSetTool / PhysicsSetTool + factory
# build_*_set_tool) DAN helper bersama SET_VALUE_TOLERANCE / PHYSICS_COLLIDER_TYPES
# / _unity_lock_message / _unq / _set_number / _set_int / _set_bool /
# _set_as_number / _set_as_int / _set_as_bool + IMPORT_* / _import_* +
# _IMPORT_SET_* + _PHYSICS_* / _physics_key / _scene_go_layer sekarang tinggal
# di ``set_tools.py``. Definisi lama di file ini SENGAJA belum dihapus (tahap 6);
# import di bawah me-rebind nama publik Set ke implementasi set_tools.py.
# Semua helper di atas dicek dengan AST: hanya dipakai ImportSetTool /
# AnimatorSetTool / PhysicsSetTool, jadi tidak ada tool lain yang kehilangan
# helper (tidak perlu definisi lama diganti import ulang satu per satu).
# Tidak circular: set_tools.py tidak meng-import unity_tools.py.
_SET_PUBLIC_NAMES = (
    "SET_VALUE_TOLERANCE",
    "PHYSICS_COLLIDER_TYPES",
    "_unity_lock_message",
    "_unq",
    "_set_number",
    "_set_int",
    "_set_bool",
    "_set_as_number",
    "_set_as_int",
    "_set_as_bool",
    "IMPORT_PROFILES",
    "IMPORT_MODEL_SUFFIXES",
    "IMPORT_TEXTURE_SUFFIXES",
    "IMPORT_AUDIO_SUFFIXES",
    "_import_kind",
    "_import_profile_from_name",
    "_import_model_scale",
    "_import_model_rig",
    "_import_texture_max_size",
    "_import_texture_type",
    "_import_texture_compression",
    "_import_texture_wrap",
    "_import_texture_filter",
    "_import_audio_load_type",
    "_import_audio_compression",
    "_import_audio_sample_rate",
    "_import_audio_force_mono",
    "_IMPORT_SET_SCRIPT_NAME",
    "_IMPORT_SET_METHOD",
    "_IMPORT_SET_TIMEOUT",
    "_IMPORT_SET_SCRIPT_TEMPLATE",
    "_build_import_set_script",
    "ImportSetTool",
    "build_import_set_tool",
    "AnimatorSetTool",
    "build_animator_set_tool",
    "_PHYSICS_SET_SCRIPT_NAME",
    "_PHYSICS_SET_METHOD",
    "_PHYSICS_SET_TIMEOUT",
    "_PHYSICS_RIGIDBODY_KEYS",
    "_PHYSICS_COLLIDER_KEYS",
    "_PHYSICS_SET_SCRIPT_TEMPLATE",
    "_physics_key",
    "_build_physics_set_script",
    "_scene_go_layer",
    "PhysicsSetTool",
    "build_physics_set_tool",
 )

try:  # jalur normal: direktori tools/ ada di sys.path
    from set_tools import (  # noqa: E402,F401
        SET_VALUE_TOLERANCE,
        PHYSICS_COLLIDER_TYPES,
        _unity_lock_message,
        _unq,
        _set_number,
        _set_int,
        _set_bool,
        _set_as_number,
        _set_as_int,
        _set_as_bool,
        IMPORT_PROFILES,
        IMPORT_MODEL_SUFFIXES,
        IMPORT_TEXTURE_SUFFIXES,
        IMPORT_AUDIO_SUFFIXES,
        _import_kind,
        _import_profile_from_name,
        _import_model_scale,
        _import_model_rig,
        _import_texture_max_size,
        _import_texture_type,
        _import_texture_compression,
        _import_texture_wrap,
        _import_texture_filter,
        _import_audio_load_type,
        _import_audio_compression,
        _import_audio_sample_rate,
        _import_audio_force_mono,
        _IMPORT_SET_SCRIPT_NAME,
        _IMPORT_SET_METHOD,
        _IMPORT_SET_TIMEOUT,
        _IMPORT_SET_SCRIPT_TEMPLATE,
        _build_import_set_script,
        ImportSetTool,
        build_import_set_tool,
        AnimatorSetTool,
        build_animator_set_tool,
        _PHYSICS_SET_SCRIPT_NAME,
        _PHYSICS_SET_METHOD,
        _PHYSICS_SET_TIMEOUT,
        _PHYSICS_RIGIDBODY_KEYS,
        _PHYSICS_COLLIDER_KEYS,
        _PHYSICS_SET_SCRIPT_TEMPLATE,
        _physics_key,
        _build_physics_set_script,
        _scene_go_layer,
        PhysicsSetTool,
        build_physics_set_tool,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    import importlib.util as _ilu6
    import sys as _sys6

    _set_mod = _sys6.modules.get("set_tools")
    if _set_mod is None:
        _spec = _ilu6.spec_from_file_location(
            "set_tools",
            str(Path(__file__).resolve().parent / "set_tools.py"),
        )
        if _spec is None or _spec.loader is None:  # pragma: no cover
            raise ImportError("Cannot load set_tools.py")
        _set_mod = _ilu6.module_from_spec(_spec)
        _sys6.modules["set_tools"] = _set_mod
        _spec.loader.exec_module(_set_mod)
    globals().update({_n: getattr(_set_mod, _n) for _n in _SET_PUBLIC_NAMES})


# --- Tahap 11: 2 tool tambahan (additive, modul terpisah) -------------------
# ``lod_group_set`` (pasangan blender.coder.lod_create) + ``animator_create``
# (bikin AnimatorController BARU dari clip yang ada). Modul ini berdiri sendiri
# (tools/lod_animator_tools.py); nama di sini hanya di re-export supaya
# extension.py bisa mendaftarkannya lewat ``getattr(module, builder_name)``
# tanpa mengubah kontrak tool lama.
_LOD_ANIMATOR_PUBLIC_NAMES = (
    "LodGroupSetTool",
    "AnimatorCreateTool",
    "build_lod_group_set_tool",
    "build_animator_create_tool",
)

try:  # jalur normal: direktori tools/ ada di sys.path
    from lod_animator_tools import (  # noqa: E402,F401
        LodGroupSetTool,
        AnimatorCreateTool,
        build_lod_group_set_tool,
        build_animator_create_tool,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    import importlib.util as _ilu11
    import sys as _sys11

    _lod_mod = _sys11.modules.get("lod_animator_tools")
    if _lod_mod is None:
        _spec = _ilu11.spec_from_file_location(
            "lod_animator_tools",
            str(Path(__file__).resolve().parent / "lod_animator_tools.py"),
        )
        if _spec is None or _spec.loader is None:  # pragma: no cover
            raise ImportError("Cannot load lod_animator_tools.py")
        _lod_mod = _ilu11.module_from_spec(_spec)
        _sys11.modules["lod_animator_tools"] = _lod_mod
        _spec.loader.exec_module(_lod_mod)
    globals().update({_n: getattr(_lod_mod, _n) for _n in _LOD_ANIMATOR_PUBLIC_NAMES})


# --- Tahap 8 pemecahan unity_tools.py ---------------------------------------
# Sisa tool yang BELUM dipecah di Tahap 1-6 sekarang tinggal di
# ``remaining_tools.py``: kelompok Scan/utility (ProjectScanTool, ScriptScanTool,
# MetaCheckTool, SafeEditTool, CompileCheckTool, EditorDumpTool), Audio
# (AudioSetClipTool + _build_audio_set_clip_script + build_audio_set_clip_tool),
# NavMesh (NavMeshBakeTool + _build_navmesh_bake_script +
# build_navmesh_bake_tool), Particle (ParticleSetTool +
# _build_particle_set_script + build_particle_set_tool) dan Terrain
# (TerrainCreateTool / TerrainSetHeightTool / TerrainPaintTool /
# TerrainPlaceTreeTool + _UnityTerrainTool + 4 script builder + 4 factory) beserta
# konstanta/template _AUDIO_SET_CLIP_* / _NAVMESH_* / _PARTICLE_SET_* /
# _TERRAIN_* / TERRAIN_* + PARTICLE_SHAPES / _hex_color / _color_literal.
# TAHAP 9 (terakhir): definisi lama kelompok "remaining" di file ini SUDAH
# DIHAPUS; yang tersisa hanya re-export di bawah (import + rebind nama publik
# kelompok "remaining" ke implementasi remaining_tools.py).
# DITINGGAL di file ini: _UnityTool & _UnityCliWriteTool (base class), juga
# _FORBIDDEN_DIR_PARTS / _FORBIDDEN_SUFFIXES / _FORBIDDEN_REL_PATHS +
# _META_GUID_RE / _FIELD_NAME_RE (helper bersama; remaining_tools.py mengambil
# yang tersedia dari scene_tools.py dan menyalin dua konstanta kecil sisanya).
# Tidak circular: remaining_tools.py tidak meng-import unity_tools.py.
_REMAINING_PUBLIC_NAMES = (
    "ProjectScanTool",
    "ScriptScanTool",
    "MetaCheckTool",
    "SafeEditTool",
    "CompileCheckTool",
    "EditorDumpTool",
    "_AUDIO_SET_CLIP_SCRIPT_NAME",
    "_AUDIO_SET_CLIP_METHOD",
    "_AUDIO_SET_CLIP_TIMEOUT",
    "_AUDIO_SET_CLIP_SCRIPT_TEMPLATE",
    "_build_audio_set_clip_script",
    "AudioSetClipTool",
    "build_audio_set_clip_tool",
    "_NAVMESH_BAKE_SCRIPT_NAME",
    "_NAVMESH_BAKE_METHOD",
    "_NAVMESH_BAKE_TIMEOUT",
    "NAVMESH_GROUND_NAME",
    "_NAVMESH_BAKE_SCRIPT_TEMPLATE",
    "_build_navmesh_bake_script",
    "NavMeshBakeTool",
    "build_navmesh_bake_tool",
    "PARTICLE_SHAPES",
    "_hex_color",
    "_color_literal",
    "_PARTICLE_SET_SCRIPT_NAME",
    "_PARTICLE_SET_METHOD",
    "_PARTICLE_SET_TIMEOUT",
    "_PARTICLE_SET_SCRIPT_TEMPLATE",
    "_build_particle_set_script",
    "ParticleSetTool",
    "build_particle_set_tool",
    "_TERRAIN_CS_HELPERS",
    "_TERRAIN_CREATE_SCRIPT_NAME",
    "_TERRAIN_CREATE_METHOD",
    "_TERRAIN_CREATE_TIMEOUT",
    "_TERRAIN_SET_HEIGHT_SCRIPT_NAME",
    "_TERRAIN_SET_HEIGHT_METHOD",
    "_TERRAIN_SET_HEIGHT_TIMEOUT",
    "_TERRAIN_PAINT_SCRIPT_NAME",
    "_TERRAIN_PAINT_METHOD",
    "_TERRAIN_PAINT_TIMEOUT",
    "_TERRAIN_PLACE_TREE_SCRIPT_NAME",
    "_TERRAIN_PLACE_TREE_METHOD",
    "_TERRAIN_PLACE_TREE_TIMEOUT",
    "TERRAIN_HEIGHT_MODES",
    "TERRAIN_TEXTURE_SUFFIXES",
    "TERRAIN_DATA_FOLDER",
    "_TERRAIN_CREATE_SCRIPT_TEMPLATE",
    "_TERRAIN_SET_HEIGHT_SCRIPT_TEMPLATE",
    "_TERRAIN_PAINT_SCRIPT_TEMPLATE",
    "_TERRAIN_PLACE_TREE_SCRIPT_TEMPLATE",
    "_build_terrain_create_script",
    "_build_terrain_set_height_script",
    "_build_terrain_paint_script",
    "_build_terrain_place_tree_script",
    "_UnityTerrainTool",
    "TerrainCreateTool",
    "TerrainSetHeightTool",
    "TerrainPaintTool",
    "TerrainPlaceTreeTool",
    "build_terrain_create_tool",
    "build_terrain_set_height_tool",
    "build_terrain_paint_tool",
    "build_terrain_place_tree_tool",
)

try:  # jalur normal: direktori tools/ ada di sys.path
    from remaining_tools import (  # noqa: E402,F401
        ProjectScanTool,
        ScriptScanTool,
        MetaCheckTool,
        SafeEditTool,
        CompileCheckTool,
        EditorDumpTool,
        _AUDIO_SET_CLIP_SCRIPT_NAME,
        _AUDIO_SET_CLIP_METHOD,
        _AUDIO_SET_CLIP_TIMEOUT,
        _AUDIO_SET_CLIP_SCRIPT_TEMPLATE,
        _build_audio_set_clip_script,
        AudioSetClipTool,
        build_audio_set_clip_tool,
        _NAVMESH_BAKE_SCRIPT_NAME,
        _NAVMESH_BAKE_METHOD,
        _NAVMESH_BAKE_TIMEOUT,
        NAVMESH_GROUND_NAME,
        _NAVMESH_BAKE_SCRIPT_TEMPLATE,
        _build_navmesh_bake_script,
        NavMeshBakeTool,
        build_navmesh_bake_tool,
        PARTICLE_SHAPES,
        _hex_color,
        _color_literal,
        _PARTICLE_SET_SCRIPT_NAME,
        _PARTICLE_SET_METHOD,
        _PARTICLE_SET_TIMEOUT,
        _PARTICLE_SET_SCRIPT_TEMPLATE,
        _build_particle_set_script,
        ParticleSetTool,
        build_particle_set_tool,
        _TERRAIN_CS_HELPERS,
        _TERRAIN_CREATE_SCRIPT_NAME,
        _TERRAIN_CREATE_METHOD,
        _TERRAIN_CREATE_TIMEOUT,
        _TERRAIN_SET_HEIGHT_SCRIPT_NAME,
        _TERRAIN_SET_HEIGHT_METHOD,
        _TERRAIN_SET_HEIGHT_TIMEOUT,
        _TERRAIN_PAINT_SCRIPT_NAME,
        _TERRAIN_PAINT_METHOD,
        _TERRAIN_PAINT_TIMEOUT,
        _TERRAIN_PLACE_TREE_SCRIPT_NAME,
        _TERRAIN_PLACE_TREE_METHOD,
        _TERRAIN_PLACE_TREE_TIMEOUT,
        TERRAIN_HEIGHT_MODES,
        TERRAIN_TEXTURE_SUFFIXES,
        TERRAIN_DATA_FOLDER,
        _TERRAIN_CREATE_SCRIPT_TEMPLATE,
        _TERRAIN_SET_HEIGHT_SCRIPT_TEMPLATE,
        _TERRAIN_PAINT_SCRIPT_TEMPLATE,
        _TERRAIN_PLACE_TREE_SCRIPT_TEMPLATE,
        _build_terrain_create_script,
        _build_terrain_set_height_script,
        _build_terrain_paint_script,
        _build_terrain_place_tree_script,
        _UnityTerrainTool,
        TerrainCreateTool,
        TerrainSetHeightTool,
        TerrainPaintTool,
        TerrainPlaceTreeTool,
        build_terrain_create_tool,
        build_terrain_set_height_tool,
        build_terrain_paint_tool,
        build_terrain_place_tree_tool,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    import importlib.util as _ilu8
    import sys as _sys8

    _rm_mod = _sys8.modules.get("remaining_tools")
    if _rm_mod is None:
        _spec = _ilu8.spec_from_file_location(
            "remaining_tools",
            str(Path(__file__).resolve().parent / "remaining_tools.py"),
        )
        if _spec is None or _spec.loader is None:  # pragma: no cover
            raise ImportError("Cannot load remaining_tools.py")
        _rm_mod = _ilu8.module_from_spec(_spec)
        _sys8.modules["remaining_tools"] = _rm_mod
        _spec.loader.exec_module(_rm_mod)
    globals().update({_n: getattr(_rm_mod, _n) for _n in _REMAINING_PUBLIC_NAMES})


# --- Tahap 12: 3 tool komponen (additive, modul terpisah) -------------------
# ``camera_set``, ``character_controller_set``, ``navmesh_agent_set`` tinggal di
# ``tools/components_tools.py``. Nama di sini hanya di re-export supaya
# extension.py bisa mendaftarkannya lewat ``getattr(module, builder_name)``
# tanpa mengubah kontrak tool lama (tidak ada rename).
_COMPONENT_PUBLIC_NAMES = (
    "CameraSetTool",
    "CharacterControllerSetTool",
    "NavMeshAgentSetTool",
    "build_camera_set_tool",
    "build_character_controller_set_tool",
    "build_navmesh_agent_set_tool",
)

try:  # jalur normal: direktori tools/ ada di sys.path
    from components_tools import (  # noqa: E402,F401
        CameraSetTool,
        CharacterControllerSetTool,
        NavMeshAgentSetTool,
        build_camera_set_tool,
        build_character_controller_set_tool,
        build_navmesh_agent_set_tool,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    import importlib.util as _ilu12
    import sys as _sys12

    _cmp_mod = _sys12.modules.get("components_tools")
    if _cmp_mod is None:
        _spec = _ilu12.spec_from_file_location(
            "components_tools",
            str(Path(__file__).resolve().parent / "components_tools.py"),
        )
        if _spec is None or _spec.loader is None:  # pragma: no cover
            raise ImportError("Cannot load components_tools.py")
        _cmp_mod = _ilu12.module_from_spec(_spec)
        _sys12.modules["components_tools"] = _cmp_mod
        _spec.loader.exec_module(_cmp_mod)
    globals().update({_n: getattr(_cmp_mod, _n) for _n in _COMPONENT_PUBLIC_NAMES})


#: 3 tool komponen (camera_set / character_controller_set / navmesh_agent_set)
#: — daftar TERPISAH supaya ``EXTRA_TOOL_CLASSES`` / ``SETTING_TOOL_CLASSES``
#: tidak berubah sama sekali.
COMPONENT_TOOL_CLASSES: List[type] = [
    CameraSetTool,
    CharacterControllerSetTool,
    NavMeshAgentSetTool,
]


# --- Tahap 13: tool screenshot (additive, modul terpisah) -------------------
# ``unity3d.coder.screenshot`` tinggal di ``tools/screenshot_tools.py``. Nama di
# sini hanya di re-export supaya ``extension.py`` bisa mendaftarkannya lewat
# ``getattr(module, builder_name)`` tanpa mengubah kontrak tool lama (tidak ada
# rename, tidak ada perubahan pada COMPONENT_TOOL_CLASSES / EXTRA_TOOL_CLASSES /
# SETTING_TOOL_CLASSES).
_SCREENSHOT_PUBLIC_NAMES = (
    "ScreenshotTool",
    "build_screenshot_tool",
)

try:  # jalur normal: direktori tools/ ada di sys.path
    from screenshot_tools import (  # noqa: E402,F401
        ScreenshotTool,
        build_screenshot_tool,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    import importlib.util as _ilu13
    import sys as _sys13

    _shot_mod = _sys13.modules.get("screenshot_tools")
    if _shot_mod is None:
        _spec13 = _ilu13.spec_from_file_location(
            "screenshot_tools",
            str(Path(__file__).resolve().parent / "screenshot_tools.py"),
        )
        if _spec13 is None or _spec13.loader is None:  # pragma: no cover
            raise ImportError("Cannot load screenshot_tools.py")
        _shot_mod = _ilu13.module_from_spec(_spec13)
        _sys13.modules["screenshot_tools"] = _shot_mod
        _spec13.loader.exec_module(_shot_mod)
    globals().update({_n: getattr(_shot_mod, _n) for _n in _SCREENSHOT_PUBLIC_NAMES})


def build_component_tools(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> List[BaseTool]:
    """Instantiate the 3 komponen tools (separate loop, tool lama utuh)."""
    if root is not None:
        set_injected_root(root)
    return [cls(service, root=root) for cls in COMPONENT_TOOL_CLASSES]


# --- Tahap 14: tool play_mode (additive, modul terpisah) -------------------
# ``unity3d.coder.play_mode`` tinggal di ``tools/play_mode_tools.py``. Nama di
# sini hanya di re-export supaya ``extension.py`` bisa mendaftarkannya lewat
# ``getattr(module, builder_name)`` tanpa mengubah kontrak tool lama.
_PLAY_MODE_PUBLIC_NAMES = (
    "PlayModeTool",
    "build_play_mode_tool",
)

try:  # jalur normal: direktori tools/ ada di sys.path
    from play_mode_tools import (  # noqa: E402,F401
        PlayModeTool,
        build_play_mode_tool,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    import importlib.util as _ilu14
    import sys as _sys14

    _play_mod = _sys14.modules.get("play_mode_tools")
    if _play_mod is None:
        _spec14 = _ilu14.spec_from_file_location(
            "play_mode_tools",
            str(Path(__file__).resolve().parent / "play_mode_tools.py"),
        )
        if _spec14 is None or _spec14.loader is None:  # pragma: no cover
            raise ImportError("Cannot load play_mode_tools.py")
        _play_mod = _ilu14.module_from_spec(_spec14)
        _sys14.modules["play_mode_tools"] = _play_mod
        _spec14.loader.exec_module(_play_mod)
    globals().update({_n: getattr(_play_mod, _n) for _n in _PLAY_MODE_PUBLIC_NAMES})


# --- Tahap 10: rebind nama duplikat ke file pecahan (definisi lama dihapus) ---
# Definisi tunggal tiap nama ada di file pecahan; di sini hanya import ulang.
from scene_tools import (  # noqa: E402,F401
    ADDABLE_COMPONENTS,
    NAMESPACE,
    _ADD_COMPONENT_METHOD,
    _ADD_COMPONENT_SCRIPT_NAME,
    _ADD_COMPONENT_SCRIPT_TEMPLATE,
    _ADD_COMPONENT_TIMEOUT,
    _ATTACH_METHOD,
    _ATTACH_RESULT_SUFFIX,
    _ATTACH_SCRIPT_NAME,
    _ATTACH_SCRIPT_TEMPLATE,
    _ATTACH_TIMEOUT,
    _CREATE_EXPECTED_COMPONENTS,
    _CREATE_METHOD,
    _CREATE_OBJECT_TYPES,
    _CREATE_RESULT_SUFFIX,
    _CREATE_SCRIPT_NAME,
    _CREATE_SCRIPT_TEMPLATE,
    _CREATE_TIMEOUT,
    _DELETE_METHOD,
    _DELETE_RESULT_SUFFIX,
    _DELETE_SCRIPT_NAME,
    _DELETE_SCRIPT_TEMPLATE,
    _DELETE_TIMEOUT,
    _DETACH_METHOD,
    _DETACH_RESULT_SUFFIX,
    _DETACH_SCRIPT_NAME,
    _DETACH_SCRIPT_TEMPLATE,
    _DETACH_TIMEOUT,
    _FIELD_NAME_RE,
    _FORBIDDEN_DIR_PARTS,
    _INJECTED_ROOT,
    _META_GUID_RE,
    _MOVE_METHOD,
    _MOVE_RESULT_SUFFIX,
    _MOVE_SCRIPT_NAME,
    _MOVE_SCRIPT_TEMPLATE,
    _MOVE_TIMEOUT,
    _SCENE_DOC_RE,
    _SCENE_FATHER_RE,
    _SCENE_GO_REF_RE,
    _SCENE_LOCAL_POSITION_RE,
    _SCENE_NEW_EXPECTED_OBJECTS,
    _SCENE_NEW_METHOD,
    _SCENE_NEW_SCRIPT_NAME,
    _SCENE_NEW_SCRIPT_TEMPLATE,
    _SCENE_NEW_TIMEOUT,
    _SCENE_TAG_RE,
    _SET_PARENT_METHOD,
    _SET_PARENT_SCRIPT_NAME,
    _SET_PARENT_SCRIPT_TEMPLATE,
    _SET_PARENT_TIMEOUT,
    _SET_TAG_METHOD,
    _SET_TAG_SCRIPT_NAME,
    _SET_TAG_SCRIPT_TEMPLATE,
    _SET_TAG_TIMEOUT,
    _UnityCliWriteTool,
    _UnityTool,
    _build_add_component_script,
    _build_attach_script,
    _build_create_script,
    _build_delete_script,
    _build_detach_script,
    _build_move_script,
    _build_set_parent_script,
    _build_set_tag_script,
    _cs_float,
    _cs_literal,
    _default_root,
    _parse_vector,
    _require_path_argument,
    _resolve_in_workspace,
    _run_unity_cli,
    _scene_go_tag,
    _scene_transform_ref,
    _vector_literal,
    _vectors_close,
    _verbatim,
    _workspace_root,
    set_injected_root,
)
from prefab_tools import (  # noqa: E402,F401
    MODEL_SUFFIXES,
    _PREFAB_FROM_FBX_METHOD,
    _PREFAB_FROM_FBX_SCRIPT_NAME,
    _PREFAB_FROM_FBX_SCRIPT_TEMPLATE,
    _PREFAB_FROM_FBX_TIMEOUT,
    _PREFAB_INSTANTIATE_METHOD,
    _PREFAB_INSTANTIATE_SCRIPT_NAME,
    _PREFAB_INSTANTIATE_SCRIPT_TEMPLATE,
    _PREFAB_INSTANTIATE_TIMEOUT,
    _PREFAB_SET_FIELD_METHOD,
    _PREFAB_SET_FIELD_SCRIPT_NAME,
    _PREFAB_SET_FIELD_SCRIPT_TEMPLATE,
    _PREFAB_SET_FIELD_TIMEOUT,
    _UnityCliAssetTool,
    _build_prefab_from_fbx_script,
    _build_prefab_instantiate_script,
    _build_prefab_set_field_script,
    _prefab_field_values,
    _scalar_text,
    _value_matches,
)
from asset_import_tools import (  # noqa: E402,F401
    _ASSET_IMPORT_METHOD,
    _ASSET_IMPORT_SCRIPT_NAME,
    _ASSET_IMPORT_SCRIPT_TEMPLATE,
    _ASSET_IMPORT_TIMEOUT,
    _FORBIDDEN_SUFFIXES,
    _build_asset_import_script,
)
# --- Batch 2: ``script_create`` (additive, modul asset_import_tools.py) -----
# Definisi tunggal ada di asset_import_tools.py; di sini hanya re-export supaya
# extension.py bisa mendaftarkannya lewat ``getattr(module, builder_name)``
# tanpa mengubah kontrak tool lama (tidak ada rename).
_SCRIPT_CREATE_PUBLIC_NAMES = (
    "ScriptCreateTool",
    "build_script_create_tool",
)

try:  # jalur normal: direktori tools/ ada di sys.path
    from asset_import_tools import (  # noqa: E402,F401
        ScriptCreateTool,
        build_script_create_tool,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    import importlib.util as _ilu15
    import sys as _sys15

    _sc_mod = _sys15.modules.get("asset_import_tools")
    if _sc_mod is None:
        _spec15 = _ilu15.spec_from_file_location(
            "asset_import_tools",
            str(Path(__file__).resolve().parent / "asset_import_tools.py"),
        )
        if _spec15 is None or _spec15.loader is None:  # pragma: no cover
            raise ImportError("Cannot load asset_import_tools.py")
        _sc_mod = _ilu15.module_from_spec(_spec15)
        _sys15.modules["asset_import_tools"] = _sc_mod
        _spec15.loader.exec_module(_sc_mod)
    globals().update({_n: getattr(_sc_mod, _n) for _n in _SCRIPT_CREATE_PUBLIC_NAMES})
from material_tools import (  # noqa: E402,F401
    RENDERER_COMPONENTS,
    _MATERIAL_ASSIGN_METHOD,
    _MATERIAL_ASSIGN_SCRIPT_NAME,
    _MATERIAL_ASSIGN_SCRIPT_TEMPLATE,
    _MATERIAL_ASSIGN_TIMEOUT,
)
from remaining_tools import (  # noqa: E402,F401
    _FORBIDDEN_REL_PATHS,
)
try:  # jalur normal: direktori tools/ ada di sys.path
    from ui_build_save_tools import (  # noqa: E402,F401
        DEFAULT_SCENE_REL,
    )
except Exception:  # pragma: no cover - AETHER loader memuat modul via file path
    import importlib.util as _ilu_ui
    import sys as _sys_ui

    _ub_mod_ui = _sys_ui.modules.get("ui_build_save_tools")
    if _ub_mod_ui is None:
        _spec_ui = _ilu_ui.spec_from_file_location(
            "ui_build_save_tools",
            str(Path(__file__).resolve().parent / "ui_build_save_tools.py"),
        )
        if _spec_ui is None or _spec_ui.loader is None:  # pragma: no cover
            raise ImportError("Cannot load ui_build_save_tools.py")
        _ub_mod_ui = _ilu_ui.module_from_spec(_spec_ui)
        _sys_ui.modules["ui_build_save_tools"] = _ub_mod_ui
        _spec_ui.loader.exec_module(_ub_mod_ui)
    DEFAULT_SCENE_REL = _ub_mod_ui.DEFAULT_SCENE_REL


#: 3 tool setting tambahan (29..31) — daftar TERPISAH supaya ``EXTRA_TOOL_CLASSES``
#: (tool ke-8..ke-28) tidak berubah sama sekali.
SETTING_TOOL_CLASSES: List[type] = [
    ImportSetTool,
    AnimatorSetTool,
    PhysicsSetTool,
]


def build_setting_tools(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> List[BaseTool]:
    """Instantiate the 29..31 setting tools (separate loop, tool 1..28 utuh)."""
    if root is not None:
        set_injected_root(root)
    return [cls(service, root=root) for cls in SETTING_TOOL_CLASSES]


#: Extra tool classes registered on top of :data:`TOOL_CLASSES` (kept separate so
#: the 7 existing tools / ``build_unity_tools`` contract stay untouched).
EXTRA_TOOL_CLASSES: List[type] = [
    SceneAttachTool,
    SceneDetachTool,
    SceneCreateTool,
    SceneMoveTool,
    SceneDeleteTool,
    SceneSetParentTool,
    SceneSetTagTool,
    SceneAddComponentTool,
    PrefabSetFieldTool,
    AssetImportTool,
    PrefabCreateFromFbxTool,
    PrefabInstantiateTool,
    MaterialAssignTool,
    AudioSetClipTool,
    AnimatorAssignTool,
    NavMeshBakeTool,
    ParticleSetTool,
    TerrainCreateTool,
    TerrainSetHeightTool,
    TerrainPaintTool,
    TerrainPlaceTreeTool,
    # --- Batch 2 Unity3dCoder: scene_new + script_create (additive) ---
    SceneNewTool,
    ScriptCreateTool,
]


#: Ordered list of tool classes exposed by this extension (4 read tools
#: implemented + 3 skeleton tools: safe_edit, compile_check, editor_dump).
TOOL_CLASSES: List[type] = [
    ProjectScanTool,
    SceneParseTool,
    ScriptScanTool,
    MetaCheckTool,
    SafeEditTool,
    CompileCheckTool,
    EditorDumpTool,
]


def build_unity_tools(
    service: "Unity3dCoderService", root: "Path | str | None" = None
) -> List[BaseTool]:
    """Instantiate every Unity tool bound to ``service``.

    Args:
        service: the Unity3dCoderService instance.
        root: workspace root the path guards must stay inside of (di-inject dari
            registry / extension). ``None`` -> fallback ke default root AETHER
            (perilaku lama, backward compatible).
    """
    if root is not None:
        set_injected_root(root)
    return [cls(service, root=root) for cls in TOOL_CLASSES]


__all__ = [
    "build_unity_tools",
    "build_scene_attach_tool",
    "build_scene_detach_tool",
    "build_scene_create_tool",
    "build_scene_move_tool",
    "build_scene_delete_tool",
    "build_scene_set_parent_tool",
    "build_scene_set_tag_tool",
    "build_scene_add_component_tool",
    "build_scene_new_tool",
    "build_script_create_tool",
    "build_prefab_set_field_tool",
    "build_asset_import_tool",
    "build_prefab_create_from_fbx_tool",
    "build_prefab_instantiate_tool",
    "build_material_assign_tool",
    "build_audio_set_clip_tool",
    "build_animator_assign_tool",
    "build_navmesh_bake_tool",
    "build_particle_set_tool",
    "build_terrain_create_tool",
    "build_terrain_set_height_tool",
    "build_terrain_paint_tool",
    "build_terrain_place_tree_tool",
    "build_import_set_tool",
    "build_animator_set_tool",
    "build_physics_set_tool",
    "build_lod_group_set_tool",
    "build_animator_create_tool",
    "build_camera_set_tool",
    "build_character_controller_set_tool",
    "build_navmesh_agent_set_tool",
    "build_screenshot_tool",
    "build_play_mode_tool",
    "build_component_tools",
    "build_setting_tools",
    "ADDABLE_COMPONENTS",
    "AssetImportTool",
    "PrefabCreateFromFbxTool",
    "PrefabInstantiateTool",
    "MaterialAssignTool",
    "AudioSetClipTool",
    "AnimatorAssignTool",
    "NavMeshBakeTool",
    "ParticleSetTool",
    "TerrainCreateTool",
    "TerrainSetHeightTool",
    "TerrainPaintTool",
    "TerrainPlaceTreeTool",
    "ImportSetTool",
    "AnimatorSetTool",
    "PhysicsSetTool",
    "LodGroupSetTool",
    "AnimatorCreateTool",
    "CameraSetTool",
    "CharacterControllerSetTool",
    "NavMeshAgentSetTool",
    "ScreenshotTool",
    "PlayModeTool",
    "COMPONENT_TOOL_CLASSES",
    "SETTING_TOOL_CLASSES",
    "IMPORT_PROFILES",
    "IMPORT_MODEL_SUFFIXES",
    "IMPORT_TEXTURE_SUFFIXES",
    "IMPORT_AUDIO_SUFFIXES",
    "ANIMATOR_PARAM_TYPES",
    "ANIMATOR_CONDITION_MODES",
    "ANIMATOR_INTERRUPTION_SOURCES",
    "PHYSICS_COLLIDER_TYPES",
    "SET_VALUE_TOLERANCE",
    "DEFAULT_SCENE_REL",
    "MODEL_SUFFIXES",
    "PARTICLE_SHAPES",
    "TERRAIN_HEIGHT_MODES",
    "TERRAIN_TEXTURE_SUFFIXES",
    "RENDERER_COMPONENTS",
    "NAVMESH_GROUND_NAME",
    "SceneSetParentTool",
    "SceneSetTagTool",
    "SceneAddComponentTool",
    "SceneNewTool",
    "ScriptCreateTool",
    "PrefabSetFieldTool",
    "set_injected_root",
    "TOOL_CLASSES",
    "EXTRA_TOOL_CLASSES",
    "SceneAttachTool",
    "SceneDetachTool",
    "SceneCreateTool",
    "SceneMoveTool",
    "SceneDeleteTool",
    "NAMESPACE",
    "ProjectScanTool",
    "SceneParseTool",
    "ScriptScanTool",
    "MetaCheckTool",
    "SafeEditTool",
    "CompileCheckTool",
    "EditorDumpTool",
]
