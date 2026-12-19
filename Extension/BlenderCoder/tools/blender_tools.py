"""BlenderCoder tool layer (v0.1.0) — skeleton.

Same shape as ``Extension/Unity3dCoder/tools``:

* every tool has a **namespaced** name (``blender.coder.<action>``) so it is a
  valid AETHER capability and can live in the shared ToolRegistry next to the
  Unity / Playwright / built-in tools without clashing;
* every tool exposes a JSON-schema-like ``input_schema``;
* every tool delegates to :class:`BlenderCoderService` and returns plain dicts.

Tools: ``blender.coder.status`` (locate + probe Blender) and
``blender.coder.inspect`` (read a 3D file and report its contents).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List

from agent_ai.permission.models import ActionClass, PolicyMode
from agent_ai.tools.base import BaseTool

if TYPE_CHECKING:  # pragma: no cover - typing only, avoids runtime import
    from ..services.blender_service import BlenderCoderService

#: Tool namespace prefix (must match the extension id).
NAMESPACE = "blender.coder."


class _BlenderTool(BaseTool):
    """Common base for Blender tools: holds the shared service instance."""

    name: str = NAMESPACE + "tool"
    description: str = ""
    input_schema: Dict[str, Any] = {"type": "object", "properties": {}}

    #: Declarative impact class (read vs write/run) — same enum used by the
    #: AETHER permission layer.
    action_class: ActionClass = ActionClass.READ_ONLY
    #: Declarative approval requirement (tools that launch Blender ask).
    approval_mode: PolicyMode = PolicyMode.ALLOW

    def __init__(
        self, service: "BlenderCoderService", root: "Path | str | None" = None
    ) -> None:
        self._service = service
        self._root = Path(root) if root is not None else None

    @property
    def service(self) -> "BlenderCoderService":
        return self._service

    def with_root(self, root: "Path | str | None") -> "_BlenderTool":
        """Return a copy of this tool bound to ``root`` (per-task workspace)."""
        return type(self)(self._service, root)

    @property
    def requires_approval(self) -> bool:
        return self.approval_mode == PolicyMode.REQUIRE_APPROVAL


class BlenderStatusTool(_BlenderTool):
    name = NAMESPACE + "status"
    description = (
        "Locate the local Blender executable (AETHER_BLENDER_EXE -> standard "
        "Blender Foundation install, highest version -> PATH) and probe it "
        "headless with '--background --version' (bounded timeout). Reports the "
        "path used, the Blender version and whether it can be launched. "
        "Read-only: no mesh/rig/export operation and nothing is written."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {"type": "object", "properties": {}, "required": []}

    def execute(self, **arguments: Any) -> Any:  # noqa: ARG002
        return self._service.status()


class BlenderInspectTool(_BlenderTool):
    name = NAMESPACE + "inspect"
    description = (
        "Read a 3D file (.fbx/.obj/.gltf/.glb/.blend) headless and report its "
        "contents: objects, mesh counts (vertex/face/triangle/ngon), UV, "
        "materials, bounding box, scale/rotation, armature bones, animation "
        "actions and image textures, plus short health warnings. Read-only."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": (
                    "Path file 3D relatif ke workspace atau absolut. "
                    "Format: .fbx, .obj, .gltf, .glb, .blend."
                ),
            }
        },
        "required": ["path"],
    }

    def execute(self, **arguments: Any) -> Any:
        service = self._service
        if self._root is not None and hasattr(service, "with_root"):
            service = service.with_root(self._root)
        return service.inspect(path=arguments.get("path", ""))


class BlenderThumbnailTool(_BlenderTool):
    name = NAMESPACE + "thumbnail"
    description = (
        "Render four preview PNGs of a 3D file (.fbx/.obj/.gltf/.glb/.blend) "
        "headless: front, side, back, top. Camera auto-fits the model bbox; "
        "output_dir is created if needed. Read-only for the source file."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": (
                    "Path file 3D relatif ke workspace atau absolut. "
                    "Format: .fbx, .obj, .gltf, .glb, .blend."
                ),
            },
            "output_dir": {
                "type": "string",
                "description": (
                    "Folder tujuan PNG (dibuat bila belum ada). "
                    "Default: 'blender_thumbnails'."
                ),
            },
            "size": {
                "type": "integer",
                "description": "Lebar/tinggi gambar dalam piksel (default 512).",
            },
        },
        "required": ["path"],
    }

    def execute(self, **arguments: Any) -> Any:
        service = self._service
        if self._root is not None and hasattr(service, "with_root"):
            service = service.with_root(self._root)
        return service.thumbnail(
            path=arguments.get("path", ""),
            output_dir=arguments.get("output_dir", ""),
            size=arguments.get("size", 512),
        )


class BlenderValidateTool(_BlenderTool):
    name = NAMESPACE + "validate"
    description = (
        "Deeper read-only validation of a 3D file (.fbx/.obj/.gltf/.glb/.blend): "
        "mesh topology, UV/material/texture, transform, rig weights and triangle "
        "count. Returns issues with severity error/warning/info + summary counts."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": (
                    "Path file 3D relatif ke workspace atau absolut. "
                    "Format: .fbx, .obj, .gltf, .glb, .blend."
                ),
            }
        },
        "required": ["path"],
    }

    def execute(self, **arguments: Any) -> Any:
        service = self._service
        if self._root is not None and hasattr(service, "with_root"):
            service = service.with_root(self._root)
        return service.validate(path=arguments.get("path", ""))


class BlenderExportFbxUnityTool(_BlenderTool):
    name = NAMESPACE + "export_fbx_unity"
    description = (
        "Import a 3D file (.fbx/.obj/.gltf/.glb/.blend) and export FBX tuned "
        "for Unity (-Z forward, Y up, FBX_SCALE_ALL, unit scale): armature, "
        "animations and materials included, names preserved. No mesh/transform "
        "repair. Reports bytes, objects, meshes, triangles, bones and "
        "animations before/after. Never overwrites the source file."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Path file 3D masuk (relatif workspace atau absolut).",
            },
            "output_path": {
                "type": "string",
                "description": "Path keluaran .fbx. Default: nama sama dengan akhiran .fbx.",
            },
            "overwrite": {
                "type": "boolean",
                "description": "Timpa file keluaran bila sudah ada (default false).",
            },
            "bake_anim": {
                "type": "boolean",
                "description": "Sertakan/bake animasi (default true).",
            },
            "selected_only": {
                "type": "boolean",
                "description": "Ekspor hanya object terpilih (default false).",
            },
        },
        "required": ["path"],
    }

    def execute(self, **arguments: Any) -> Any:
        service = self._service
        if self._root is not None and hasattr(service, "with_root"):
            service = service.with_root(self._root)
        return service.export_fbx_unity(
            path=arguments.get("path", ""),
            output_path=arguments.get("output_path", ""),
            overwrite=arguments.get("overwrite", False),
            bake_anim=arguments.get("bake_anim", True),
            selected_only=arguments.get("selected_only", False),
        )


class BlenderExportGlbTool(_BlenderTool):
    name = NAMESPACE + "export_glb"
    description = (
        "Import a 3D file (.fbx/.obj/.gltf/.glb/.blend) and export binary glTF "
        "(.glb) with materials and textures packed. Reports bytes, objects, "
        "meshes, triangles, bones and animations before/after. Never "
        "overwrites the source file."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Path file 3D masuk (relatif workspace atau absolut).",
            },
            "output_path": {
                "type": "string",
                "description": "Path keluaran .glb. Default: nama sama dengan akhiran .glb.",
            },
            "overwrite": {
                "type": "boolean",
                "description": "Timpa file keluaran bila sudah ada (default false).",
            },
            "bake_anim": {
                "type": "boolean",
                "description": "Sertakan animasi (default true).",
            },
            "selected_only": {
                "type": "boolean",
                "description": "Ekspor hanya object terpilih (default false).",
            },
        },
        "required": ["path"],
    }

    def execute(self, **arguments: Any) -> Any:
        service = self._service
        if self._root is not None and hasattr(service, "with_root"):
            service = service.with_root(self._root)
        return service.export_glb(
            path=arguments.get("path", ""),
            output_path=arguments.get("output_path", ""),
            overwrite=arguments.get("overwrite", False),
            bake_anim=arguments.get("bake_anim", True),
            selected_only=arguments.get("selected_only", False),
        )


class BlenderConvertTool(_BlenderTool):
    name = NAMESPACE + "convert"
    description = (
        "Convert a 3D file (.fbx/.obj/.gltf/.glb/.blend) to the format implied "
        "by output_path: .fbx (Unity settings), .glb (GLB), .obj, .blend. "
        "Reports bytes, objects, meshes, triangles, bones and animations "
        "before/after. Never overwrites the source file."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Path file 3D masuk (relatif workspace atau absolut).",
            },
            "output_path": {
                "type": "string",
                "description": (
                    "Path keluaran; akhiran menentukan format tujuan "
                    "(.fbx, .glb, .obj, .blend)."
                ),
            },
            "overwrite": {
                "type": "boolean",
                "description": "Timpa file keluaran bila sudah ada (default false).",
            },
            "bake_anim": {
                "type": "boolean",
                "description": "Sertakan animasi (default true).",
            },
            "selected_only": {
                "type": "boolean",
                "description": "Ekspor hanya object terpilih (default false).",
            },
        },
        "required": ["path", "output_path"],
    }

    def execute(self, **arguments: Any) -> Any:
        service = self._service
        if self._root is not None and hasattr(service, "with_root"):
            service = service.with_root(self._root)
        return service.convert(
            path=arguments.get("path", ""),
            output_path=arguments.get("output_path", ""),
            overwrite=arguments.get("overwrite", False),
            bake_anim=arguments.get("bake_anim", True),
            selected_only=arguments.get("selected_only", False),
        )


class BlenderBatchConvertTool(_BlenderTool):
    name = NAMESPACE + "batch_convert"
    description = (
        "Convert every supported 3D file in input_dir to one target format "
        "(fbx|glb|obj|blend). One failing file does not stop the rest. "
        "Reports per file: ok/failed, output name, bytes, short error; plus "
        "succeeded/failed totals. Creates output_dir if missing."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "input_dir": {
                "type": "string",
                "description": "Folder berisi file 3D masuk.",
            },
            "output_dir": {
                "type": "string",
                "description": "Folder tujuan (dibuat bila belum ada).",
            },
            "format": {
                "type": "string",
                "description": "Format tujuan: fbx, glb, obj, atau blend.",
            },
            "overwrite": {
                "type": "boolean",
                "description": "Timpa file keluaran bila sudah ada (default false).",
            },
            "bake_anim": {
                "type": "boolean",
                "description": "Sertakan animasi (default true).",
            },
        },
        "required": ["input_dir", "output_dir", "format"],
    }

    def execute(self, **arguments: Any) -> Any:
        service = self._service
        if self._root is not None and hasattr(service, "with_root"):
            service = service.with_root(self._root)
        return service.batch_convert(
            input_dir=arguments.get("input_dir", ""),
            output_dir=arguments.get("output_dir", ""),
            format=arguments.get("format", ""),
            overwrite=arguments.get("overwrite", False),
            bake_anim=arguments.get("bake_anim", True),
        )


def _transform_schema(extra: "Dict[str, Any] | None" = None) -> Dict[str, Any]:
    """Shared input schema for the transform group (path + output_path)."""
    properties: Dict[str, Any] = {
        "path": {
            "type": "string",
            "description": (
                "Path file 3D masuk (relatif workspace atau absolut). "
                "Format: .fbx, .obj, .gltf, .glb, .blend."
            ),
        },
        "output_path": {
            "type": "string",
            "description": (
                "Path keluaran; akhiran menentukan format tujuan "
                "(.fbx, .glb, .obj, .blend). Tidak boleh sama dengan path."
            ),
        },
        "overwrite": {
            "type": "boolean",
            "description": "Timpa file keluaran bila sudah ada (default false).",
        },
    }
    if extra:
        properties.update(extra)
    return {
        "type": "object",
        "properties": properties,
        "required": ["path", "output_path"],
    }


class _BlenderTransformTool(_BlenderTool):
    """Base for the transform group: same schema, different operation."""

    operation = ""
    input_schema = _transform_schema()

    def execute(self, **arguments: Any) -> Any:
        service = self._service
        if self._root is not None and hasattr(service, "with_root"):
            service = service.with_root(self._root)
        return service._transform_one(  # noqa: SLF001 - shared transform runner
            self.operation,
            arguments.get("path", ""),
            arguments.get("output_path", ""),
            overwrite=arguments.get("overwrite", False),
            target_height_m=arguments.get("target_height_m"),
            mode=arguments.get("mode", "feet"),
            rotation_deg=arguments.get("rotation_deg"),
            tool=self.name,
        )


class BlenderFixTransformTool(_BlenderTransformTool):
    name = NAMESPACE + "fix_transform"
    operation = "fix_transform"
    description = (
        "Apply object scale and rotation of a 3D file so scale becomes 1 and "
        "rotation 0, optionally straightening the model first with "
        "rotation_deg (three degrees X Y Z, applied before scale/rotation are "
        "baked). Then export per output_path suffix (.fbx Unity, .glb, .obj, "
        ".blend). Reports bbox, size, bottom point, center, object scale and "
        "triangles before/after. Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _transform_schema(
        {
            "rotation_deg": {
                "type": "array",
                "items": {"type": "number"},
                "minItems": 3,
                "maxItems": 3,
                "description": (
                    "Koreksi rotasi tiga angka derajat X Y Z yang diterapkan ke "
                    "model sebelum scale dan rotation di-apply (contoh: [0, 0, 90] "
                    "atau [180, 0, 0]). Kosongkan untuk tanpa koreksi (bawaan)."
                ),
            }
        }
    )


class BlenderFixOriginTool(_BlenderTransformTool):
    name = NAMESPACE + "fix_origin"
    operation = "fix_origin"
    description = (
        "Set each mesh origin of a 3D file to a chosen anchor while the "
        "geometry stays in place (world position unchanged): mode feet = "
        "bottom-center (default), center = bounding box center, bottom = "
        "lowest point of the model. Export per output_path suffix (.fbx Unity, "
        ".glb, .obj, .blend). Reports bbox, size, bottom point, center, object "
        "scale and triangles before/after. Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _transform_schema(
        {
            "mode": {
                "type": "string",
                "enum": ["feet", "center", "bottom"],
                "description": (
                    "Titik origin baru: feet = bawah tengah model (bawaan), "
                    "center = tengah bounding box, bottom = titik terendah model."
                ),
            }
        }
    )


class BlenderNormalizeSizeTool(_BlenderTransformTool):
    name = NAMESPACE + "normalize_size"
    operation = "normalize_size"
    description = (
        "Scale a 3D file uniformly (X Y Z equally) so the model's Z height "
        "equals target_height_m exactly, with object scale 1, then export per "
        "output_path suffix (.fbx Unity, .glb, .obj, .blend). Reports the "
        "model height before/after plus bbox, size, bottom point, center, "
        "object scale and triangles. Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _transform_schema(
        {
            "target_height_m": {
                "type": "number",
                "description": (
                    "Tinggi model pada sumbu Z Blender sesudah operasi, dalam "
                    "meter (wajib, harus lebih besar dari 0; contoh: 1.75)."
                ),
            }
        }
    )
    input_schema["required"] = ["path", "output_path", "target_height_m"]


class BlenderCenterGroundTool(_BlenderTransformTool):
    name = NAMESPACE + "center_ground"
    operation = "center_ground"
    description = (
        "Move a 3D file so the model's bottom-center sits on the world origin "
        "(z = 0, centered on X/Y) without changing its size, then export per "
        "output_path suffix (.fbx Unity, .glb, .obj, .blend). Reports bbox, "
        "size, bottom point, center, object scale and triangles before/after. "
        "Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL


def build_blender_tools(
    service: "BlenderCoderService", root: "Path | str | None" = None
) -> List[BaseTool]:
    """Instantiate every Blender tool bound to ``service``."""
    return [
        BlenderStatusTool(service, root=root),
        BlenderInspectTool(service, root=root),
        BlenderThumbnailTool(service, root=root),
        BlenderValidateTool(service, root=root),
        BlenderExportFbxUnityTool(service, root=root),
        BlenderExportGlbTool(service, root=root),
        BlenderConvertTool(service, root=root),
        BlenderBatchConvertTool(service, root=root),
        BlenderFixTransformTool(service, root=root),
        BlenderFixOriginTool(service, root=root),
        BlenderNormalizeSizeTool(service, root=root),
        BlenderCenterGroundTool(service, root=root),
    ]


__all__ = [
    "BlenderBatchConvertTool",
    "BlenderCenterGroundTool",
    "BlenderConvertTool",
    "BlenderExportFbxUnityTool",
    "BlenderExportGlbTool",
    "BlenderFixOriginTool",
    "BlenderFixTransformTool",
    "BlenderInspectTool",
    "BlenderNormalizeSizeTool",
    "BlenderStatusTool",
    "BlenderThumbnailTool",
    "BlenderValidateTool",
    "NAMESPACE",
    "build_blender_tools",
]
