"""BlenderCoder Extension — skeleton (v0.1.0).

The extension is intentionally thin (same shape as ``Extension/Unity3dCoder``):

* ``register`` declares ONLY the config keys (``blender_path``, ``timeout``).
  No tool, no skill, no UI and no service capability is registered here.
* ``enable`` lazily builds the :class:`BlenderCoderService` (nothing is started
  — Blender is NEVER launched at enable time) and registers the Blender tool
  layer through the Extension API (``context.tools.register``).
* ``disable`` shuts the service down and resets the tool-registration flag.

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
    mod_name = "_aether_blender_coder_" + dotted_suffix.replace(".", "_")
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


class BlenderCoderExtension(Extension):
    id: str = "blender.coder"

    #: Namespaced capability id for the lifecycle service.
    SERVICE_CAPABILITY_ID = "blender.coder.blender_service"

    #: Effective defaults for the config keys declared in ``register``.
    _CONFIG_DEFAULTS: Dict[str, Any] = {
        "blender_path": "",
        "timeout": 60,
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
        """Return the BlenderCoderService, creating it lazily on first use.

        Nothing is launched here: the skeleton service only holds config state.
        """
        if self._service is None:
            ctx = context or self._context
            module = _load_local(
                "services/blender_service.py", "services.blender_service"
            )
            config = self._read_config(ctx) if ctx is not None else {}
            storage = getattr(ctx, "storage", None) if ctx is not None else None
            try:
                self._service = module.BlenderCoderService(
                    storage=storage, extension_id=self.extension_id, **config
                )
            except TypeError:
                # Older service signature without persistence params.
                self._service = module.BlenderCoderService(**config)
        return self._service

    @property
    def service(self):
        """The cached BlenderCoderService instance (or ``None`` before enable)."""
        return self._service

    # -----------------------------------------------------------------
    # Lifecycle
    # -----------------------------------------------------------------
    def register(self, context):
        self._context = context
        # Config keys ONLY (no tools, no skills, no UI, no service capability).
        blender_description = (
            "Path to the Blender executable "
            "(e.g. C:/Program Files/Blender Foundation/Blender 5.3/blender.exe). "
            "Env AETHER_BLENDER_EXE menang bila di-set."
        )
        try:
            context.config.register(
                key="blender_path",
                type="path",
                default="",
                description=blender_description,
            )
        except Exception:
            # AETHER's "path" type rejects an empty default (""). Keep the key
            # available with the requested default by falling back to string.
            try:
                context.config.register(
                    key="blender_path",
                    type="string",
                    default="",
                    description=blender_description,
                )
            except Exception:
                pass
        try:
            context.config.register(
                key="timeout",
                type="integer",
                default=60,
                description="Timeout for a headless Blender call (seconds)",
            )
        except Exception:
            pass

    def _ensure_service_capability(self, context):
        """Lazily expose the service capability record (called from ``enable``)."""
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
                        description="Service owning Blender headless access (skeleton)",
                    )
                except Exception:
                    pass
                rec = getter(self.SERVICE_CAPABILITY_ID)
            return rec
        except Exception:
            return None

    def _register_tools(self, context, root=None) -> None:
        """Register the Blender tool layer via the Extension API (once)."""
        if self._tools_registered:
            return
        try:
            module = _load_local("tools/blender_tools.py", "tools.blender_tools")
            tools = module.build_blender_tools(self.get_service(context), root=root)
        except Exception:
            return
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
        # Wire the LLM-facing tool layer (1 skeleton tool, prefixed
        # "blender.coder.").
        self._register_tools(context, root=root)

    def disable(self, context):
        # Shut the skeleton service down; no Blender process / file is involved.
        if self._service is not None:
            try:
                self._service.shutdown()
            except Exception:
                pass
        self._tools_registered = False


extension = BlenderCoderExtension()
