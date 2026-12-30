"""
Unity3dCoder Extension — skeleton (v0.1.0).

The extension is intentionally thin (same shape as ``Extension/playwright``):

* ``register`` declares ONLY the config keys (``editor_path``,
  ``compile_check_enabled``, ``compile_timeout``). No tool, no skill, no UI and
  no service capability is registered here.
* ``enable`` lazily builds the :class:`Unity3dCoderService` (nothing is started —
  Unity is NEVER launched) and registers the Unity tool layer through the
  Extension API (``context.tools.register``).
* ``disable`` shuts the service down and resets the tool-registration flag.

The skill of this extension lives at ``skills/unity/skill.md`` and is **NOT**
registered through ``context.skills.register`` (same convention as Playwright).

Importing this module has **no side effects**: neither the service nor any tool
is instantiated at import time.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from typing import Any, Dict, List

from agent_ai.extensions import Extension

#: Directory containing this extension (robust for both package import and the
#: loader's standalone ``spec_from_file_location`` execution).
_HERE = Path(__file__).resolve().parent


def _load_local(rel_path: str, dotted_suffix: str) -> Any:
    """Import a sibling module of this extension.

    Works both when the extension is imported as a package and when the
    AETHER loader executes ``extension.py`` as a standalone module (where
    relative imports are unavailable). Falls back to file-path loading.
    """
    package = __package__ or ""
    if package:
        try:
            return importlib.import_module("." + dotted_suffix, package)
        except Exception:
            pass
    mod_name = "_aether_unity3d_coder_" + dotted_suffix.replace(".", "_")
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    target = _HERE / rel_path
    spec = importlib.util.spec_from_file_location(mod_name, str(target))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load extension module '{rel_path}'")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    try:
        spec.loader.exec_module(module)  # type: ignore[attr-defined]
    except Exception:
        sys.modules.pop(mod_name, None)
        raise
    return module


class Unity3dCoderExtension(Extension):
    id: str = "unity3d.coder"

    #: Namespaced capability id for the lifecycle service.
    SERVICE_CAPABILITY_ID = "unity3d.coder.unity_service"

    #: Effective defaults for the three config keys declared in ``register``.
    _CONFIG_DEFAULTS: Dict[str, Any] = {
        "editor_path": "",
        "compile_check_enabled": True,
        "compile_timeout": 300,
        "editor_dump_enabled": True,
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # NOTE: kept ``None`` until ``enable``/``get_service`` so that merely
        # registering the extension instantiates nothing.
        self._service = None
        self._context = None
        self._tools: List[Any] = []
        self._tools_registered = False

    # -----------------------------------------------------------------
    # Lazy service ownership
    # -----------------------------------------------------------------
    def _read_config(self, context) -> Dict[str, Any]:
        """Build the effective service config from the Extension config store."""
        config: Dict[str, Any] = dict(self._CONFIG_DEFAULTS)
        getter = getattr(getattr(context, "config", None), "get", None)
        if callable(getter):
            for key in list(config):
                try:
                    value = getter(key)
                except Exception:
                    value = None
                if value is not None:
                    config[key] = value
        return config

    def get_service(self, context=None):
        """Return the Unity3dCoderService, creating it lazily on first use.

        Nothing is launched here: the skeleton service only holds config state.
        """
        if self._service is None:
            ctx = context or self._context
            module = _load_local("services/unity_service.py", "services.unity_service")
            config = self._read_config(ctx) if ctx is not None else {}
            storage = getattr(ctx, "storage", None) if ctx is not None else None
            try:
                self._service = module.Unity3dCoderService(
                    storage=storage, extension_id=self.extension_id, **config
                )
            except TypeError:
                # Older service signature without persistence params.
                self._service = module.Unity3dCoderService(**config)
        return self._service

    @property
    def service(self):
        """The cached Unity3dCoderService instance (or ``None`` before enable)."""
        return self._service

    # -----------------------------------------------------------------
    # Lifecycle
    # -----------------------------------------------------------------
    def register(self, context):
        self._context = context
        # Config keys ONLY (no tools, no skills, no UI, no service capability).
        editor_description = (
            "Path to the Unity Editor executable "
            "(e.g. C:/Program Files/Unity/Hub/Editor/2022.3.0f1/Editor/Unity.exe)"
        )
        try:
            context.config.register(
                key="editor_path",
                type="path",
                default="",
                description=editor_description,
            )
        except Exception:
            # AETHER's "path" type rejects an empty default (""). Keep the key
            # available with the requested default by falling back to string.
            try:
                context.config.register(
                    key="editor_path",
                    type="string",
                    default="",
                    description=editor_description,
                )
            except Exception:
                pass
        try:
            context.config.register(
                key="compile_check_enabled",
                type="boolean",
                default=True,
                description="Allow compile checks (launching the Unity Editor) for this extension",
            )
        except Exception:
            pass
        try:
            context.config.register(
                key="compile_timeout",
                type="integer",
                default=300,
                description="Timeout for a Unity compile check (seconds)",
            )
        except Exception:
            pass
        try:
            context.config.register(
                key="editor_dump_enabled",
                type="boolean",
                default=True,
                description="Allow editor dumps (temporary editor script + Unity batchmode run) for this extension",
            )
        except Exception:
            pass

    def _ensure_service_capability(self, context):
        """Lazily expose the service capability record (called from ``enable``).

        The capability is intentionally NOT registered in ``register`` — the
        record is created on demand in ``enable`` and the live service instance
        is attached to ``metadata["service_instance"]`` (same shape Playwright
        uses for ``rec.metadata["service_instance"]``).
        """
        try:
            services = getattr(context, "services", None)
            getter = getattr(services, "get", None)
            if not callable(getter):
                return None
            rec = getter(self.SERVICE_CAPABILITY_ID)
            if rec is None:
                try:
                    services.register(
                        self.SERVICE_CAPABILITY_ID,
                        type="service",
                        description="Service owning Unity project intelligence (skeleton)",
                    )
                except Exception:
                    pass
                rec = getter(self.SERVICE_CAPABILITY_ID)
            return rec
        except Exception:
            return None

    def _register_tools(self, context, root=None) -> None:
        """Register the Unity tool layer via the Extension API (once).

        ``root`` is the workspace root the Unity path guards must stay inside
        of (di-inject dari registry lewat ``build_registry(root=...)``). Bila
        ``None``, tool memakai fallback default root AETHER (perilaku lama);
        root per-task tetap bisa di-inject lewat ``tool.with_root(root)``.
        """
        if self._tools_registered:
            return
        try:
            module = _load_local("tools/unity_tools.py", "tools.unity_tools")
            tools = module.build_unity_tools(self.get_service(context), root=root)
        except Exception:
            return
        # Tool ke-8 (write): ``scene_attach`` didaftarkan terpisah supaya kontrak
        # ``build_unity_tools`` (7 tool lama) tidak berubah.
        try:
            extra_builder = getattr(module, "build_scene_attach_tool", None)
            if callable(extra_builder):
                tools = list(tools) + [
                    extra_builder(self.get_service(context), root=root)
                ]
        except Exception:
            pass
        # Tool ke-9 (write): ``scene_detach`` — pola sama, tetap terpisah supaya
        # kontrak ``build_unity_tools`` + tool ke-8 tidak berubah.
        try:
            detach_builder = getattr(module, "build_scene_detach_tool", None)
            if callable(detach_builder):
                tools = list(tools) + [
                    detach_builder(self.get_service(context), root=root)
                ]
        except Exception:
            pass
        # Tool ke-10 (write): ``scene_create`` — pola sama, tetap terpisah supaya
        # kontrak ``build_unity_tools`` + tool ke-8/ke-9 tidak berubah.
        try:
            create_builder = getattr(module, "build_scene_create_tool", None)
            if callable(create_builder):
                tools = list(tools) + [
                    create_builder(self.get_service(context), root=root)
                ]
        except Exception:
            pass
        # Tool ke-11 (write): ``scene_move`` — pola sama, tetap terpisah supaya
        # kontrak ``build_unity_tools`` + tool ke-8/9/10 tidak berubah.
        try:
            move_builder = getattr(module, "build_scene_move_tool", None)
            if callable(move_builder):
                tools = list(tools) + [
                    move_builder(self.get_service(context), root=root)
                ]
        except Exception:
            pass
        # Tool ke-12 (write): ``scene_delete`` — pola sama.
        try:
            delete_builder = getattr(module, "build_scene_delete_tool", None)
            if callable(delete_builder):
                tools = list(tools) + [
                    delete_builder(self.get_service(context), root=root)
                ]
        except Exception:
            pass
        # Tool ke-13 (write): ``scene_set_parent`` — additive, 12 tool lama utuh.
        try:
            set_parent_builder = getattr(module, "build_scene_set_parent_tool", None)
            if callable(set_parent_builder):
                tools = list(tools) + [
                    set_parent_builder(self.get_service(context), root=root)
                ]
        except Exception:
            pass
        # Tool ke-14 (write): ``scene_set_tag`` — additive.
        try:
            set_tag_builder = getattr(module, "build_scene_set_tag_tool", None)
            if callable(set_tag_builder):
                tools = list(tools) + [
                    set_tag_builder(self.get_service(context), root=root)
                ]
        except Exception:
            pass
        # Tool ke-15 (write): ``scene_add_component`` — additive.
        try:
            add_component_builder = getattr(module, "build_scene_add_component_tool", None)
            if callable(add_component_builder):
                tools = list(tools) + [
                    add_component_builder(self.get_service(context), root=root)
                ]
        except Exception:
            pass
        # Tool ke-16 (write): ``prefab_set_field`` — additive.
        try:
            prefab_field_builder = getattr(module, "build_prefab_set_field_tool", None)
            if callable(prefab_field_builder):
                tools = list(tools) + [
                    prefab_field_builder(self.get_service(context), root=root)
                ]
        except Exception:
            pass
        # Tool ke-17..ke-24 (write) — additive, satu builder per tool; 16 tool
        # lama tetap utuh karena tiap builder didaftarkan terpisah.
        for builder_name in (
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
        ):
            try:
                extra_builder = getattr(module, builder_name, None)
                if callable(extra_builder):
                    tools = list(tools) + [
                        extra_builder(self.get_service(context), root=root)
                    ]
            except Exception:
                pass
        # Tool ke-29..ke-31 (write): ``import_set``, ``animator_set``, ``physics_set``
        # — loop TERPISAH, additive; loop tool ke-17..ke-28 di atas tidak diubah.
        for setting_builder_name in (
            # FIX: rig-setting — rig_setting didaftarkan lewat loader modul terpisah di bawah.
            "build_import_set_tool",
            "build_animator_set_tool",
            "build_physics_set_tool",
            # Tool ke-32..ke-33 (write): ``lod_group_set`` + ``animator_create``
            # — additive; loop lama di atas tidak berubah, tidak ada rename.
            "build_lod_group_set_tool",
            "build_animator_create_tool",
        ):
            try:
                setting_builder = getattr(module, setting_builder_name, None)
                if callable(setting_builder):
                    tools = list(tools) + [
                        setting_builder(self.get_service(context), root=root)
                    ]
            except Exception:
                pass
        # FIX: rig-setting — tool ke-45 rig_setting (FBX ModelImporter lengkap) additive.
        try:
            rig_module = _load_local(
                "tools/rig_setting_tools.py", "tools.rig_setting_tools"
            )
            rig_builder = getattr(rig_module, "build_rig_setting_tool", None)
            if callable(rig_builder):
                tools = list(tools) + [
                    rig_builder(self.get_service(context), root=root, base_module=module)
                ]
        except Exception:
            pass
        # FIX: ui-build-save — tool ke-32..ke-44 (UI, Build, Save/Load) additive.
        try:
            extra_module = _load_local(
                "tools/ui_build_save_tools.py", "tools.ui_build_save_tools"
            )
            extra_builder = getattr(extra_module, "build_ui_build_save_tools", None)
            if callable(extra_builder):
                tools = list(tools) + list(
                    extra_builder(self.get_service(context), root=root, base_module=module)
                )
        except Exception:
            pass
        # FIX: asset-inspect — tool READ-ONLY ``asset_inspect_fbx`` (baca isi FBX -> JSON).
        # Additive, modul terpisah, loop lama tidak diubah.
        try:
            inspect_module = _load_local(
                "tools/asset_inspect_tools.py", "tools.asset_inspect_tools"
            )
            inspect_builder = getattr(
                inspect_module, "build_asset_inspect_fbx_tool", None
            )
            if callable(inspect_builder):
                tools = list(tools) + [
                    inspect_builder(self.get_service(context), root=root)
                ]
        except Exception:
            pass
        # FIX: component-set — 3 tool komponen baru (``camera_set``,
        # ``character_controller_set``, ``navmesh_agent_set``). Additive, modul
        # terpisah; semua builder lama di atas tidak diubah, tidak ada rename.
        for component_builder_name in (
            "build_camera_set_tool",
            "build_character_controller_set_tool",
            "build_navmesh_agent_set_tool",
        ):
            try:
                component_builder = getattr(module, component_builder_name, None)
                if callable(component_builder):
                    tools = list(tools) + [
                        component_builder(self.get_service(context), root=root)
                    ]
            except Exception:
                pass
        # Tool ke-46 (render, ADDITIVE): ``screenshot`` — pola sama, builder
        # terpisah supaya semua builder lama di atas tidak berubah.
        try:
            screenshot_builder = getattr(module, "build_screenshot_tool", None)
            if callable(screenshot_builder):
                tools = list(tools) + [
                    screenshot_builder(self.get_service(context), root=root)
                ]
        except Exception:
            pass
        # Tool ke-47 (run, ADDITIVE): ``play_mode`` — menjalankan scene di play
        # mode (PlayMode test batchmode), timeboxed, dengan pembersihan temp.
        # Builder terpisah supaya semua builder lama di atas tidak berubah.
        try:
            play_mode_builder = getattr(module, "build_play_mode_tool", None)
            if callable(play_mode_builder):
                tools = list(tools) + [
                    play_mode_builder(self.get_service(context), root=root)
                ]
        except Exception:
            pass
        # Batch 2 Unity3dCoder (ADDITIVE): ``scene_new`` (buat file .unity baru
        # berisi Main Camera + Directional Light) dan ``script_create`` (buat
        # file .cs MonoBehaviour baru + refresh Unity). Builder terpisah supaya
        # semua builder lama di atas tidak berubah.
        for batch2_builder_name in (
            "build_scene_new_tool",
            "build_script_create_tool",
        ):
            try:
                batch2_builder = getattr(module, batch2_builder_name, None)
                if callable(batch2_builder):
                    tools = list(tools) + [
                        batch2_builder(self.get_service(context), root=root)
                    ]
            except Exception:
                pass
        registered: List[Any] = []
        for tool in tools:
            try:
                context.tools.register(tool)
                registered.append(tool)
            except Exception:
                pass
        self._tools = registered
        self._tools_registered = True

    def enable(self, context, root=None):
        self._context = context
        # Build the service (still nothing launched) and expose the live
        # instance through the service capability metadata.
        try:
            service = self.get_service(context)
            rec = self._ensure_service_capability(context)
            if rec is not None:
                rec.metadata["service_instance"] = service
        except Exception:
            pass
        # Wire the LLM-facing tool layer (7 skeleton tools, prefixed
        # "unity3d.coder."); root di-inject bila pemanggil menyediakannya.
        self._register_tools(context, root=root)

    def disable(self, context):
        # Shut the skeleton service down; no Unity process / file is involved.
        if self._service is not None:
            try:
                self._service.shutdown()
            except Exception:
                pass
        self._tools_registered = False


extension = Unity3dCoderExtension()
