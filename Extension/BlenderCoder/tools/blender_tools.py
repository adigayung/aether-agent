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


def _mesh_schema(extra: "Dict[str, Any] | None" = None) -> Dict[str, Any]:
    """Shared input schema for the mesh group (path + output_path)."""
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


class _BlenderMeshTool(_BlenderTool):
    """Base for the mesh group: same schema, different operation."""

    operation = ""
    input_schema = _mesh_schema()

    def execute(self, **arguments: Any) -> Any:
        service = self._service
        if self._root is not None and hasattr(service, "with_root"):
            service = service.with_root(self._root)
        return service._mesh_one(  # noqa: SLF001 - shared mesh runner
            self.operation,
            arguments.get("path", ""),
            arguments.get("output_path", ""),
            overwrite=arguments.get("overwrite", False),
            merge_distance=arguments.get("merge_distance"),
            target_triangles=arguments.get("target_triangles"),
            ratio=arguments.get("ratio"),
            mode=arguments.get("mode", ""),
            angle_deg=arguments.get("angle_deg"),
            voxel_size_m=arguments.get("voxel_size_m"),
            method=arguments.get("method", ""),
            margin=arguments.get("margin"),
            from_name=arguments.get("from_name", ""),
            to_name=arguments.get("to_name", ""),
            max_size=arguments.get("max_size"),
            layer_name=arguments.get("layer_name", ""),
            color_hex=arguments.get("color_hex", ""),
            max_influences=arguments.get("max_influences"),
            remove_empty=arguments.get("remove_empty"),
            remove_without_bone=arguments.get("remove_without_bone"),
            action_name=arguments.get("action_name", ""),
            frame_offset=arguments.get("frame_offset"),
            factor=arguments.get("factor"),
            anchor_frame=arguments.get("anchor_frame"),
            frame_start=arguments.get("frame_start"),
            frame_end=arguments.get("frame_end"),
            assign_target=arguments.get("target", ""),
            image_path=arguments.get("image_path", ""),
            map_type=arguments.get("map_type", "base_color"),
            pairs=arguments.get("pairs"),
            find_text=arguments.get("find_text", ""),
            replace_text=arguments.get("replace_text", ""),
            outputs=arguments.get("outputs"),
            tool=self.name,
        )


class BlenderCleanupMeshTool(_BlenderMeshTool):
    name = NAMESPACE + "cleanup_mesh"
    operation = "cleanup_mesh"
    description = (
        "Clean a 3D file's meshes: merge vertices closer than merge_distance "
        "(default 0.0001), remove loose vertices/edges, degenerate and "
        "duplicate faces, then recalculate outward normals. Keeps UV, "
        "materials, vertex groups and armature binding. Reports object/mesh/"
        "vertex/face/triangle/ngon/material counts and UV presence before and "
        "after plus merged/loose/face counts. Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "merge_distance": {
                "type": "number",
                "description": (
                    "Jarak gabung vertex sangat berdekatan (default 0.0001). "
                    "Harus lebih besar dari 0."
                ),
            }
        }
    )


class BlenderDecimateTool(_BlenderMeshTool):
    name = NAMESPACE + "decimate"
    operation = "decimate"
    description = (
        "Reduce triangle count of a 3D file. Set EXACTLY ONE of "
        "target_triangles (final triangle target) or ratio (kept fraction, "
        "e.g. 0.25 leaves a quarter). 0 < ratio <= 1, target_triangles > 0. "
        "UV bounds and materials are preserved as far as possible. Reports "
        "triangles before/after and achieved ratio, plus scene counts and UV "
        "presence. Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "target_triangles": {
                "type": "integer",
                "description": (
                    "Jumlah triangle akhir yang dikejar (harus lebih besar "
                    "dari 0). Isi salah satu dari target_triangles atau ratio."
                ),
            },
            "ratio": {
                "type": "number",
                "description": (
                    "Pecahan yang dipertahankan, 0 < ratio <= 1 (mis. 0.25 "
                    "berarti tersisa seperempat). Isi salah satu dari "
                    "target_triangles atau ratio."
                ),
            },
        }
    )


class BlenderTriangulateTool(_BlenderMeshTool):
    name = NAMESPACE + "triangulate"
    operation = "triangulate"
    description = (
        "Convert every face of a 3D file's meshes (quads and ngons) into "
        "triangles; ngons become 0 afterwards. UV and materials are kept. "
        "Reports object/mesh/vertex/face/triangle/ngon/material counts and UV "
        "presence before and after. Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL


class BlenderSmoothShadeTool(_BlenderMeshTool):
    name = NAMESPACE + "smooth_shade"
    operation = "smooth_shade"
    description = (
        "Set shading of a 3D file's meshes: mode auto (default) smooths faces "
        "and marks edges sharper than angle_deg as sharp, smooth makes "
        "everything smooth, flat makes everything flat. Unknown mode is "
        "rejected. Reports counts before/after, UV presence, sharp edge count. "
        "Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "mode": {
                "type": "string",
                "enum": ["auto", "smooth", "flat"],
                "description": (
                    "Mode shading: auto (bawaan), smooth, atau flat."
                ),
            },
            "angle_deg": {
                "type": "number",
                "description": (
                    "Sudut batas halus/tajam dalam derajat untuk mode auto "
                    "(bawaan 30)."
                ),
            },
        }
    )


class BlenderSeparateMergeTool(_BlenderMeshTool):
    name = NAMESPACE + "separate_merge"
    operation = "separate_merge"
    description = (
        "Restructure a 3D file's meshes: separate_loose (default) splits "
        "disconnected parts into their own objects, separate_material splits "
        "by material, merge_all joins all meshes into one object keeping "
        "materials as separate slots. Unknown mode is rejected. Reports "
        "object counts before/after plus scene counts and UV presence. Source "
        "never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "mode": {
                "type": "string",
                "enum": ["separate_loose", "separate_material", "merge_all"],
                "description": (
                    "Mode: separate_loose (bawaan), separate_material, atau "
                    "merge_all."
                ),
            }
        }
    )


class BlenderRemeshTool(_BlenderMeshTool):
    name = NAMESPACE + "remesh"
    operation = "remesh"
    description = (
        "Voxel-remesh a 3D file's meshes into a closed, evenly structured "
        "mesh (real voxel remesh, not a decimate). voxel_size_m > 0; leave it "
        "out to auto-size from the model bounding box (value reported). "
        "WARNING: voxel remesh usually drops UV, per-face materials and "
        "vertex weights - lost data is reported as warnings, never hidden. "
        "Reports counts before/after plus closed/non-manifold edges. Source "
        "never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "voxel_size_m": {
                "type": "number",
                "description": (
                    "Ukuran voxel dalam meter (harus lebih besar dari 0). "
                    "Kosongkan untuk dihitung otomatis dari ukuran model."
                ),
            }
        }
    )


class BlenderUvUnwrapTool(_BlenderMeshTool):
    name = NAMESPACE + "uv_unwrap"
    operation = "uv_unwrap"
    description = (
        "Replace the UV layer (or create the first one) and unwrap every "
        "mesh: method smart (default, smart project) or cube (cube project + "
        "pack), margin >= 0 (default 0.003). Unknown method and negative "
        "margin are rejected before Blender runs. Materials and triangle "
        "count are unchanged. Reports counts before/after, which meshes were "
        "unwrapped, the resulting UV layer name and whether a UV existed "
        "before. Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "method": {
                "type": "string",
                "enum": ["smart", "cube"],
                "description": "Metode unwrap: smart (bawaan) atau cube.",
            },
            "margin": {
                "type": "number",
                "description": (
                    "Margin antar island UV, nol atau lebih (bawaan 0.003)."
                ),
            },
        }
    )


def _lod_schema() -> Dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": (
                    "Path file 3D masuk (relatif workspace atau absolut). "
                    "Format: .fbx, .obj, .gltf, .glb, .blend."
                ),
            },
            "output_dir": {
                "type": "string",
                "description": (
                    "Folder tujuan file LOD. Nama file mengikuti "
                    "<nama>_LOD0, <nama>_LOD1, ..."
                ),
            },
            "overwrite": {
                "type": "boolean",
                "description": "Timpa file LOD bila sudah ada (default false).",
            },
            "ratios": {
                "type": "array",
                "items": {"type": "number"},
                "description": (
                    "Daftar ratio per LOD, tiap nilai 0 < ratio <= 1 "
                    "(bawaan [1.0, 0.5, 0.25]). LOD0 ratio 1.0 = model asal."
                ),
            },
            "format": {
                "type": "string",
                "enum": ["fbx", "glb", "obj", "blend"],
                "description": "Format keluaran file LOD (bawaan fbx).",
            },
        },
        "required": ["path", "output_dir"],
    }


class BlenderLodCreateTool(_BlenderTool):
    name = NAMESPACE + "lod_create"
    description = (
        "Create LOD files: one per ratio in output_dir named <name>_LOD0, "
        "<name>_LOD1, ... with the chosen format (default fbx). ratios must "
        "be non-empty and each 0 < ratio <= 1 (default [1.0, 0.5, 0.25]); "
        "LOD0 ratio 1.0 is the untouched original, not a decimate. One LOD "
        "failing does not stop the others and is reported. Reports per LOD: "
        "file name, byte size, triangles before/after and achieved ratio, "
        "plus scene counts before/after. Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _lod_schema()

    def execute(self, **arguments: Any) -> Any:
        service = self._service
        if self._root is not None and hasattr(service, "with_root"):
            service = service.with_root(self._root)
        return service.lod_create(  # noqa: SLF001 - service entry point
            path=arguments.get("path", ""),
            output_dir=arguments.get("output_dir", ""),
            overwrite=arguments.get("overwrite", False),
            ratios=arguments.get("ratios"),
            format=arguments.get("format", "fbx"),
        )


class BlenderMaterialRenameTool(_BlenderMeshTool):
    name = NAMESPACE + "material_rename"
    operation = "material_rename"
    description = (
        "Rename materials whose name matches from_name EXACTLY to to_name. "
        "Fails with a clear message (and writes nothing) when no material "
        "matches, and fails before changing anything when to_name is already "
        "used by another material. Geometry and UV are untouched. Reports "
        "renamed_count, from_name, to_name, the material_names after rename, "
        "and whether materials/UV/triangles changed. Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "from_name": {
                "type": "string",
                "description": (
                    "Nama material lama yang harus cocok persis "
                    "(mis. 'Material.001')."
                ),
            },
            "to_name": {
                "type": "string",
                "description": (
                    "Nama material baru; harus belum dipakai material lain."
                ),
            },
        }
    )
    input_schema["required"] = ["path", "output_path", "from_name", "to_name"]


def _outputs_prop() -> Dict[str, Any]:
    return {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            "Path keluaran tambahan (boleh banyak); akhiran menentukan "
            "format (.fbx, .glb, .obj, .blend)."
        ),
    }


class BlenderTextureAssignTool(_BlenderMeshTool):
    name = NAMESPACE + "texture_assign"
    operation = "texture_assign"
    description = (
        "Attach an image file to a material of an object as one PBR map: "
        "base_color, roughness, metallic, normal or emission. target is an "
        "object name OR a material name (exact); missing image, object or "
        "material fails with a clear message listing what exists. Creates a "
        "Principled BSDF (and Material Output) when the material has none, "
        "adds an Image Texture node and links it to the right input; normal "
        "maps go through a Normal Map node. Reports the material, the added "
        "nodes and the linked input. Outputs: output_path plus optional "
        "outputs list. Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "target": {
                "type": "string",
                "description": (
                    "Nama object ATAU nama material yang mau dipasangi "
                    "tekstur (cocok persis)."
                ),
            },
            "image_path": {
                "type": "string",
                "description": (
                    "Path file gambar (mis. 'tekstur/tembok.png')."
                ),
            },
            "map_type": {
                "type": "string",
                "enum": [
                    "base_color",
                    "roughness",
                    "metallic",
                    "normal",
                    "emission",
                ],
                "description": "Jenis map PBR (bawaan base_color).",
            },
            "outputs": _outputs_prop(),
        }
    )
    input_schema["required"] = [
        "path", "output_path", "target", "image_path",
    ]


class BlenderObjectRenameTool(_BlenderMeshTool):
    name = NAMESPACE + "object_rename"
    operation = "object_rename"
    description = (
        "Rename objects in a 3D file. Give pairs (list of 'old=new') and/or "
        "a bulk find_text/replace_text text substitution on object names. "
        "Old names that are not found are reported (never silently ignored). "
        "When a requested name collides with another object a numeric suffix "
        "(_1, _2, ...) is added and the final name is reported. Geometry, "
        "materials and UV are untouched. Outputs: output_path plus optional "
        "outputs list. Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "pairs": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Daftar 'nama_lama=nama_baru' (boleh diulang).",
            },
            "find_text": {
                "type": "string",
                "description": (
                    "Teks yang dicari di nama object untuk rename massal."
                ),
            },
            "replace_text": {
                "type": "string",
                "description": "Teks pengganti untuk find_text.",
            },
            "outputs": _outputs_prop(),
        }
    )


class BlenderTexturePackTool(_BlenderMeshTool):
    name = NAMESPACE + "texture_pack"
    operation = "texture_pack"
    description = (
        "Pack every external image used by a material into the output .blend "
        "(only .blend output accepted, because packed textures live inside "
        "the blend). Original texture files on disk are never modified, and "
        "images already packed are not packed again. Reports packed_count, "
        "already_packed_count, missing_textures (clearly listed, never faked) "
        "and texture_names. Materials/UV/triangles unchanged. Source never "
        "overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema()


class BlenderTextureResizeTool(_BlenderMeshTool):
    name = NAMESPACE + "texture_resize"
    operation = "texture_resize"
    description = (
        "Downscale textures whose longest side exceeds max_size (integer 64.."
        "8192, validated before Blender runs). Aspect ratio kept, smaller "
        "textures never enlarged, original texture files on disk never "
        "overwritten: the resized pixels are packed into the output .blend, "
        "so only .blend output is accepted (other formats are rejected with a "
        "clear message). Reports resized_count, skipped_count and each "
        "texture's old/new size. Materials/UV/triangles unchanged. Source "
        "never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "max_size": {
                "type": "integer",
                "description": (
                    "Ukuran sisi terpanjang maksimum dalam pixel; bilangan "
                    "bulat 64 sampai 8192 (contoh: 1024)."
                ),
            }
        }
    )
    input_schema["required"] = ["path", "output_path", "max_size"]


class BlenderVertexColorTool(_BlenderMeshTool):
    name = NAMESPACE + "vertex_color"
    operation = "vertex_color"
    description = (
        "Fill or clear a color attribute named layer_name (default 'Color') "
        "on every mesh. mode fill creates/replaces the attribute and writes "
        "color_hex ('#FF8800' or '#FF8800FF', validated before Blender runs) "
        "on every loop; mode clear removes the attribute and reports 0 removed "
        "when it is absent (not an error). Materials, UV and geometry are "
        "untouched. Reports mode, layer_name, mesh_count, changed_mesh_count "
        "and the normalized color_hex. Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "mode": {
                "type": "string",
                "enum": ["fill", "clear"],
                "description": "fill (isi warna) atau clear (hapus layer).",
            },
            "layer_name": {
                "type": "string",
                "description": "Nama color attribute (bawaan 'Color').",
            },
            "color_hex": {
                "type": "string",
                "description": (
                    "Warna hex saat mode fill: '#RRGGBB' atau '#RRGGBBAA' "
                    "(contoh: '#FF8800')."
                ),
            },
        }
    )


class BlenderArmatureInspectTool(_BlenderTool):
    name = NAMESPACE + "armature_inspect"
    description = (
        "Read-only inspection of rigging data: armatures (names, bone count, "
        "each bone's name/parent/use_deform/head/tail/length), meshes with "
        "vertex group counts/names, armature modifier names, unweighted "
        "vertex count and max bone influences per mesh, plus mismatches "
        "(bones without a matching vertex group and vertex groups without a "
        "matching deform bone). When there is no armature it still reports "
        "ok with armature_count 0 and readable mesh/weight info. Writes "
        "nothing."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": (
                    "Path file 3D relatif workspace atau absolut. "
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
        return service.armature_inspect(path=arguments.get("path", ""))


class BlenderBoneRenameTool(_BlenderMeshTool):
    name = NAMESPACE + "bone_rename"
    operation = "bone_rename"
    description = (
        "Rename a bone matching from_name EXACTLY to to_name, and rename the "
        "matching vertex groups on every mesh so weights stay connected. "
        "Fails clearly (writes nothing) when the bone is not found, and fails "
        "before changing anything when to_name is already used by another "
        "bone or when a destination vertex group already exists. Reports "
        "renamed_bone_count, renamed_vertex_group_count, from_name, to_name "
        "and bone_names after the rename. Geometry/material/UV untouched. "
        "Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "from_name": {
                "type": "string",
                "description": "Nama bone lama yang harus cocok persis.",
            },
            "to_name": {
                "type": "string",
                "description": (
                    "Nama bone baru; harus belum dipakai bone/vertex group lain."
                ),
            },
        }
    )
    input_schema["required"] = ["path", "output_path", "from_name", "to_name"]


class BlenderWeightNormalizeTool(_BlenderMeshTool):
    name = NAMESPACE + "weight_normalize"
    operation = "weight_normalize"
    description = (
        "Normalize every vertex's vertex-group weights so their total is 1 "
        "on all meshes. Vertices with zero total weight are left at zero "
        "(never given invented weights) and counted. Zero-valued weight "
        "assignments are removed. Geometry, materials, UV, armature and bone "
        "names are untouched. Reports mesh_count, changed_vertex_count, "
        "zero_weight_vertex_count, max_total_weight_before and after. "
        "Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema()


class BlenderWeightLimitTool(_BlenderMeshTool):
    name = NAMESPACE + "weight_limit"
    operation = "weight_limit"
    description = (
        "Limit bone influences per vertex to max_influences (integer 1..8, "
        "default 4; validated before Blender runs) — Unity commonly uses 4. "
        "Keeps only the largest weights, drops the rest, then renormalizes "
        "the remaining weights to total 1. Vertices without weights are left "
        "alone and counted. Geometry/material/UV/armature untouched. Reports "
        "max_influences, changed_vertex_count, removed_influence_count, "
        "zero_weight_vertex_count and max influences before/after. Source "
        "never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "max_influences": {
                "type": "integer",
                "description": (
                    "Jumlah maksimum bone influence per vertex; bilangan bulat "
                    "1 sampai 8 (bawaan 4 untuk Unity)."
                ),
            }
        }
    )


class BlenderVertexGroupCleanupTool(_BlenderMeshTool):
    name = NAMESPACE + "vertex_group_cleanup"
    operation = "vertex_group_cleanup"
    description = (
        "Clean vertex groups on all meshes. remove_empty (default true) drops "
        "groups with no vertex weighted above 0. remove_without_bone (default "
        "false) additionally drops groups whose name matches no deform bone — "
        "kept false by default so non-rigging groups are not lost. When "
        "remove_without_bone is true but the file has no armature, the tool "
        "fails clearly instead of deleting every group. Reports "
        "removed_group_count, removed_group_names and remaining_group_names "
        "per mesh. Geometry/material/UV untouched. Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "remove_empty": {
                "type": "boolean",
                "description": (
                    "Hapus vertex group tanpa vertex ber-weight > 0 (bawaan true)."
                ),
            },
            "remove_without_bone": {
                "type": "boolean",
                "description": (
                    "Hapus vertex group yang tidak cocok dengan bone deform mana "
                    "pun (bawaan false)."
                ),
            },
        }
    )


class BlenderAnimationInspectTool(_BlenderTool):
    name = NAMESPACE + "animation_inspect"
    description = (
        "Read-only inspection of animation data: every action's name, frame "
        "start/end, duration_frames, fcurve_count, keyframe_count and the "
        "objects using it, plus scene frame_start/frame_end/fps, objects with "
        "animation_data and their NLA tracks/strips. Reports ok with "
        "action_count 0 when the file has no action. Writes nothing, creates "
        "no output and never modifies the file."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": (
                    "Path file 3D relatif workspace atau absolut. "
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
        return service.animation_inspect(path=arguments.get("path", ""))


class BlenderAnimationRenameTool(_BlenderMeshTool):
    name = NAMESPACE + "animation_rename"
    operation = "animation_rename"
    description = (
        "Rename an action matching from_name EXACTLY to to_name. Fails clearly "
        "and writes no output when the action is not found, and fails before "
        "changing anything when to_name is already used by another action. "
        "Reports renamed_count, from_name, to_name and action_names after the "
        "rename. Geometry/material/UV/bones/weights untouched. Source never "
        "overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "from_name": {
                "type": "string",
                "description": "Nama action lama yang harus cocok persis.",
            },
            "to_name": {
                "type": "string",
                "description": (
                    "Nama action baru; harus belum dipakai action lain."
                ),
            },
        }
    )
    input_schema["required"] = ["path", "output_path", "from_name", "to_name"]


class BlenderAnimationShiftTool(_BlenderMeshTool):
    name = NAMESPACE + "animation_shift"
    operation = "animation_shift"
    description = (
        "Shift every keyframe of ONE action (action_name, exact match) by "
        "frame_offset (integer, may be negative, never 0; validated before "
        "Blender runs). Only keyframe times change — keyframe values are "
        "untouched and other actions are never modified. Fails clearly with no "
        "output when the action is missing. Reports action_name, frame_offset "
        "and frame start/end before and after plus moved_keyframe_count. "
        "Geometry/material/UV/bones/weights untouched. Source never "
        "overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "action_name": {
                "type": "string",
                "description": "Nama action yang digeser (harus cocok persis).",
            },
            "frame_offset": {
                "type": "integer",
                "description": (
                    "Jumlah frame geseran; bilangan bulat, boleh negatif, "
                    "tidak boleh 0 (contoh: 12 atau -8)."
                ),
            },
        }
    )
    input_schema["required"] = [
        "path",
        "output_path",
        "action_name",
        "frame_offset",
    ]


class BlenderAnimationScaleTimeTool(_BlenderMeshTool):
    name = NAMESPACE + "animation_scale_time"
    operation = "animation_scale_time"
    description = (
        "Scale keyframe times of ONE action (action_name, exact match) around "
        "anchor_frame (default the action's frame_start). factor must be > 0 "
        "(validated before Blender runs): factor 2 doubles the duration from "
        "the anchor, 0.5 halves it. Keyframe values are untouched and handles "
        "are scaled so the curve shape survives. Other actions never change. "
        "Reports action_name, factor, anchor_frame, frame start/end before and "
        "after and scaled_keyframe_count. Geometry/material/UV/bones/weights "
        "untouched. Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "action_name": {
                "type": "string",
                "description": "Nama action yang diskalakan waktunya.",
            },
            "factor": {
                "type": "number",
                "description": (
                    "Faktor skala waktu, harus lebih besar dari 0 "
                    "(contoh: 2 membuat dua kali lebih lama, 0.5 setengah)."
                ),
            },
            "anchor_frame": {
                "type": "number",
                "description": (
                    "Frame acuan skala; kosongkan untuk memakai frame_start "
                    "action (contoh: 1)."
                ),
            },
        }
    )
    input_schema["required"] = ["path", "output_path", "action_name", "factor"]


class BlenderAnimationTrimTool(_BlenderMeshTool):
    name = NAMESPACE + "animation_trim"
    operation = "animation_trim"
    description = (
        "Delete keyframes of ONE action (action_name, exact match) outside "
        "frame_start..frame_end inclusive; keyframes exactly on either "
        "boundary are kept and the remaining keyframes are never moved. "
        "frame_end must be greater than frame_start (validated before Blender "
        "runs). Fails clearly with no output when the action is missing or "
        "when every keyframe would be removed. Reports action_name, "
        "frame_start, frame_end, removed_keyframe_count, "
        "remaining_keyframe_count and the frame range after. "
        "Geometry/material/UV/bones/weights untouched. Source never "
        "overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "action_name": {
                "type": "string",
                "description": "Nama action yang dipotong (harus cocok persis).",
            },
            "frame_start": {
                "type": "number",
                "description": "Batas awal rentang yang dipertahankan.",
            },
            "frame_end": {
                "type": "number",
                "description": (
                    "Batas akhir rentang; harus lebih besar dari frame_start."
                ),
            },
        }
    )
    input_schema["required"] = [
        "path",
        "output_path",
        "action_name",
        "frame_start",
        "frame_end",
    ]


class BlenderRigAutoHumanoidTool(_BlenderMeshTool):
    name = NAMESPACE + "rig_auto_humanoid"
    operation = "rig_auto_humanoid"
    description = (
        "Build a procedural 19 bone humanoid rig (Hips..Toe.R) on exactly one "
        "mesh, using bone-heat automatic weights (no Rigify, no envelope "
        "fallback), max 4 influences, renormalized, unweighted vertices fixed "
        "from the nearest deform bone, plus an Armature modifier and parenting "
        "for FBX Unity export. Landmarks come from geometry (crotch, knee, "
        "ankle, shoulders) and audit percentages (chest, neck, head base). "
        "Rejects clearly and writes no output when there is no mesh, more than "
        "one mesh, an armature already, ambiguous forward_axis or pose, no "
        "crotch, non-humanoid bounding box, or automatic weights fail. Reports "
        "detected_pose, arm_angle_deg, forward_axis, left_right_axis, "
        "landmarks, bone list with head/tail/parent, weight stats, bleed and "
        "optional deformation test (pose reset before export). Geometry, "
        "materials and UV untouched. Source never overwritten."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "pose_mode": {
                "type": "string",
                "enum": ["auto", "t_pose", "a_pose", "arms_down"],
                "description": (
                    "Pose sumber; bawaan auto (deteksi dari sudut lengan PCA): "
                    "t_pose <= 20 derajat, a_pose 20-60, arms_down > 60."
                ),
            },
            "forward_axis": {
                "type": "string",
                "enum": ["auto", "+Y", "-Y", "+X", "-X"],
                "description": (
                    "Arah depan model; bawaan auto (band kepala + band kaki, "
                    "ditolak bila bertentangan)."
                ),
            },
            "armature_name": {
                "type": "string",
                "description": "Nama armature yang dibuat (bawaan 'Armature').",
            },
            "report_deformation_test": {
                "type": "boolean",
                "description": (
                    "Jalankan uji deformasi (ForeArm.L, UpperLeg.L, Head, "
                    "Spine) lalu kembalikan pose netral sebelum ekspor "
                    "(bawaan true)."
                ),
            },
        }
    )

    def execute(self, **arguments: Any) -> Any:
        service = self._service
        if self._root is not None and hasattr(service, "with_root"):
            service = service.with_root(self._root)
        return service.rig_auto_humanoid(
            arguments.get("path", ""),
            arguments.get("output_path", ""),
            overwrite=arguments.get("overwrite", False),
            pose_mode=arguments.get("pose_mode", "auto"),
            forward_axis=arguments.get("forward_axis", "auto"),
            armature_name=arguments.get("armature_name", "Armature"),
            report_deformation_test=arguments.get(
                "report_deformation_test", True
            ),
        )


class _BlenderCreateTool(_BlenderTool):
    """Base for the group 6 (procedural modeling) tools."""

    operation = ""
    input_schema: Dict[str, Any] = {
        "type": "object",
        "properties": {},
        "required": [],
    }

    def execute(self, **arguments: Any) -> Any:
        service = self._service
        if self._root is not None and hasattr(service, "with_root"):
            service = service.with_root(self._root)
        return self._run(service, arguments)

    def _run(self, service: Any, arguments: Dict[str, Any]) -> Any:
        raise NotImplementedError


class BlenderCreatePrimitiveTool(_BlenderCreateTool):
    name = NAMESPACE + "create_primitive"
    operation = "create_primitive"
    description = (
        "Create one procedural primitive mesh in Blender headless (balok, "
        "silinder, bola, kerucut, papan, tiang) at a given size/position/"
        "rotation and export it to .blend/.fbx/.glb. Bukan membuka file; "
        "scene dikosongkan dulu lalu object dibuat."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "jenis": {"type": "string",
                      "description": "balok|silinder|bola|kerucut|papan|tiang"},
            "ukuran": {"type": "string",
                       "description": '"X,Y,Z" ukuran penuh (meter)'},
            "posisi": {"type": "string", "description": '"X,Y,Z" lokasi'},
            "rotasi": {"type": "string",
                       "description": '"RX,RY,RZ" derajat'},
            "nama": {"type": "string", "description": "nama object"},
            "warna": {"type": "string",
                      "description": '"R,G,B" atau "#RRGGBB"'},
            "segments": {"type": "integer",
                         "description": "jumlah segmen (default 32)"},
            "output_path": {"type": "string",
                            "description": "path keluaran (.blend/.fbx/.glb)"},
            "outputs": {"type": "array", "items": {"type": "string"},
                        "description": "beberapa path keluaran sekaligus"},
            "overwrite": {"type": "boolean",
                          "description": "timpa keluaran (default false)"},
        },
        "required": ["output_path"],
    }

    def _run(self, service: Any, arguments: Dict[str, Any]) -> Any:
        return service.create_primitive(
            jenis=arguments.get("jenis", "balok"),
            ukuran=arguments.get("ukuran"),
            posisi=arguments.get("posisi"),
            rotasi=arguments.get("rotasi"),
            nama=arguments.get("nama"),
            warna=arguments.get("warna"),
            segments=arguments.get("segments", 32),
            output_path=arguments.get("output_path", ""),
            outputs=arguments.get("outputs"),
            overwrite=arguments.get("overwrite", False),
            tool=self.name,
        )


class BlenderCreateBuildingTool(_BlenderCreateTool):
    name = NAMESPACE + "create_building"
    operation = "create_building"
    description = (
        "Create a simple building (rumah|warung) out of boxes in Blender "
        "headless: walls with door/window openings, floor and roof. Export "
        "to .blend/.fbx/.glb. Reports every created object with dimensions."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "jenis": {"type": "string", "description": "rumah|warung"},
            "lebar": {"type": "number", "description": "ukuran sumbu X (m)"},
            "panjang": {"type": "number", "description": "ukuran sumbu Y (m)"},
            "tinggi_tembok": {"type": "number", "description": "tinggi tembok"},
            "tebal_tembok": {"type": "number", "description": "tebal tembok"},
            "tebal_lantai": {"type": "number", "description": "tebal lantai"},
            "ada_atap": {"type": "string", "description": "ya|tidak"},
            "bentuk_atap": {"type": "string", "description": "pelana|datar"},
            "tinggi_atap": {"type": "number", "description": "tinggi atap"},
            "overstek": {"type": "number", "description": "overstek atap"},
            "pintu": {"type": "array", "items": {"type": "string"},
                      "description": "lubang pintu 'SISI:LEBAR:TINGGI:POSISI'"},
            "jendela": {"type": "array", "items": {"type": "string"},
                        "description": "lubang jendela 'SISI:LEBAR:TINGGI:POSISI[:Z]'"},
            "warna_tembok": {"type": "string"},
            "warna_atap": {"type": "string"},
            "warna_lantai": {"type": "string"},
            "output_path": {"type": "string",
                            "description": "path keluaran (.blend/.fbx/.glb)"},
            "outputs": {"type": "array", "items": {"type": "string"},
                        "description": "beberapa path keluaran sekaligus"},
            "overwrite": {"type": "boolean",
                          "description": "timpa keluaran (default false)"},
        },
        "required": ["output_path"],
    }

    def _run(self, service: Any, arguments: Dict[str, Any]) -> Any:
        return service.create_building(
            jenis=arguments.get("jenis", "warung"),
            lebar=arguments.get("lebar"),
            panjang=arguments.get("panjang"),
            tinggi_tembok=arguments.get("tinggi_tembok"),
            tebal_tembok=arguments.get("tebal_tembok"),
            tebal_lantai=arguments.get("tebal_lantai"),
            ada_atap=arguments.get("ada_atap", "ya"),
            bentuk_atap=arguments.get("bentuk_atap"),
            tinggi_atap=arguments.get("tinggi_atap"),
            overstek=arguments.get("overstek"),
            pintu=arguments.get("pintu"),
            jendela=arguments.get("jendela"),
            warna_tembok=arguments.get("warna_tembok"),
            warna_atap=arguments.get("warna_atap"),
            warna_lantai=arguments.get("warna_lantai"),
            output_path=arguments.get("output_path", ""),
            outputs=arguments.get("outputs"),
            overwrite=arguments.get("overwrite", False),
            tool=self.name,
        )


class BlenderBooleanCutTool(_BlenderCreateTool):
    name = NAMESPACE + "boolean_cut"
    operation = "boolean_cut"
    description = (
        "Open an existing model (.blend/.fbx/.glb), cut a real through hole "
        "in the named object with a box boolean DIFFERENCE (applied), then "
        "export to one or more output files. The cutter object is deleted and "
        "never exported. Unknown object name reports the available objects."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "nama": {"type": "string",
                     "description": "nama object yang akan dipotong"},
            "ukuran": {"type": "string",
                       "description": '"X,Y,Z" ukuran lubang (meter)'},
            "posisi": {"type": "string",
                       "description": '"X,Y,Z" posisi pusat lubang'},
            "rotasi": {"type": "string",
                       "description": '"RX,RY,RZ" rotasi lubang (derajat)'},
            "outputs": {"type": "array", "items": {"type": "string"},
                        "description": "beberapa path keluaran sekaligus"},
        }
    )

    def _run(self, service: Any, arguments: Dict[str, Any]) -> Any:
        return service.boolean_cut(
            path=arguments.get("path", ""),
            nama=arguments.get("nama", ""),
            ukuran=arguments.get("ukuran"),
            posisi=arguments.get("posisi"),
            rotasi=arguments.get("rotasi"),
            output_path=arguments.get("output_path", ""),
            outputs=arguments.get("outputs"),
            overwrite=arguments.get("overwrite", False),
            tool=self.name,
        )


class BlenderModifierSetTool(_BlenderCreateTool):
    name = NAMESPACE + "modifier_set"
    operation = "modifier_set"
    description = (
        "Open an existing model (.blend/.fbx/.glb) and add a modifier to the "
        "named object: bevel, mirror, array, solidify or subdivision. apply=true "
        "bakes it into the mesh; apply=false keeps the modifier, so the output "
        "must be .blend (FBX/GLB cannot store modifiers)."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "nama": {"type": "string",
                     "description": "nama object yang diberi modifier"},
            "modifier": {"type": "string",
                         "description": "bevel|mirror|array|solidify|subdivision"},
            "settings": {
                "type": "object",
                "description": (
                    "setting modifier: width/segments (bevel), axis (mirror), "
                    "count/offset (array), thickness/offset (solidify), "
                    "levels (subdivision)"
                ),
            },
            "apply": {"type": "boolean",
                      "description": "apply ke mesh (default true)"},
            "outputs": {"type": "array", "items": {"type": "string"},
                        "description": "beberapa path keluaran sekaligus"},
        }
    )

    def _run(self, service: Any, arguments: Dict[str, Any]) -> Any:
        return service.modifier_set(
            path=arguments.get("path", ""),
            nama=arguments.get("nama", ""),
            modifier=arguments.get("modifier", ""),
            settings=arguments.get("settings"),
            apply=arguments.get("apply", True),
            output_path=arguments.get("output_path", ""),
            outputs=arguments.get("outputs"),
            overwrite=arguments.get("overwrite", False),
            tool=self.name,
        )


class BlenderImportTool(_BlenderCreateTool):
    name = NAMESPACE + "import"
    operation = "import"
    description = (
        "Import a model file (.fbx/.glb/.gltf/.obj/.blend) in Blender "
        "headless, optionally normalise its scale (skala), then save it to "
        "one or more outputs (.blend/.fbx/.glb/.obj). Source file is never "
        "modified."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "outputs": {"type": "array", "items": {"type": "string"},
                        "description": "beberapa path keluaran sekaligus"},
            "skala": {"type": "number",
                      "description": "faktor skala seragam (default 1.0)"},
            "file": {"type": "string",
                     "description": "alias untuk path (file input)"},
        }
    )

    def _run(self, service: Any, arguments: Dict[str, Any]) -> Any:
        return service.import_model(
            path=arguments.get("path") or arguments.get("file") or "",
            output_path=arguments.get("output_path", ""),
            outputs=arguments.get("outputs"),
            skala=arguments.get("skala"),
            overwrite=arguments.get("overwrite", False),
            tool=self.name,
        )


class BlenderRenderPreviewTool(_BlenderCreateTool):
    name = NAMESPACE + "render_preview"
    operation = "render_preview"
    description = (
        "Render one PNG preview of a model file (.fbx/.glb/.obj/.blend) in "
        "Blender headless. Camera and lights are created automatically, the "
        "model is framed fully (not cropped, not too small). Choose camera "
        "angle (depan/samping/atas/isometrik/belakang), resolution and "
        "transparent background."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string",
                     "description": "file model masuk (path)"},
            "file": {"type": "string",
                     "description": "alias untuk path (file input)"},
            "output_path": {"type": "string",
                            "description": "path file keluaran .png"},
            "resolusi": {"type": "string",
                         "description": '"512" atau "800x600"'},
            "sudut": {"type": "string",
                      "description": "depan|samping|atas|isometrik|belakang"},
            "transparan": {"type": "boolean",
                           "description": "latar transparan (default true)"},
            "overwrite": {"type": "boolean",
                          "description": "timpa keluaran (default false)"},
        },
        "required": ["file", "output_path"],
    }

    def _run(self, service: Any, arguments: Dict[str, Any]) -> Any:
        return service.render_preview(
            path=arguments.get("path") or arguments.get("file") or "",
            output_path=arguments.get("output_path", ""),
            resolusi=arguments.get("resolusi", 512),
            sudut=arguments.get("sudut", "isometrik"),
            transparan=arguments.get("transparan", True),
            overwrite=arguments.get("overwrite", False),
            tool=self.name,
        )


class BlenderTurntableTool(_BlenderCreateTool):
    name = NAMESPACE + "turntable"
    operation = "turntable"
    description = (
        "Render a 360 degree turntable of a model file (.fbx/.glb/.obj/"
        ".blend) as sequential PNG frames (frame_001.png, frame_002.png, ...) "
        "into an output folder, headless in Blender. Camera + lights are "
        "created automatically; the model is rotated through 360 degrees."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string",
                     "description": "file model masuk (path)"},
            "file": {"type": "string",
                     "description": "alias untuk path (file input)"},
            "output_dir": {"type": "string",
                           "description": "folder keluaran PNG"},
            "folder": {"type": "string",
                       "description": "alias untuk output_dir"},
            "frames": {"type": "integer",
                       "description": "jumlah frame (default 8)"},
            "resolusi": {"type": "string",
                         "description": '"512" atau "800x600"'},
            "transparan": {"type": "boolean",
                           "description": "latar transparan (default true)"},
            "overwrite": {"type": "boolean",
                          "description": "timpa keluaran (default false)"},
        },
        "required": ["file"],
    }

    def _run(self, service: Any, arguments: Dict[str, Any]) -> Any:
        return service.turntable(
            path=arguments.get("path") or arguments.get("file") or "",
            output_dir=(arguments.get("output_dir")
                        or arguments.get("folder") or ""),
            frames=arguments.get("frames", 8),
            resolusi=arguments.get("resolusi", 512),
            transparan=arguments.get("transparan", True),
            overwrite=arguments.get("overwrite", False),
            tool=self.name,
        )


class BlenderBindWeightsTool(_BlenderCreateTool):
    name = NAMESPACE + "bind_weights"
    operation = "bind_weights"
    description = (
        "Bind a mesh object to an armature object using Blender automatic "
        "weights (ARMATURE_AUTO) in headless Blender. Opens a model file "
        "(.blend/.fbx/.glb), removes existing Armature modifiers (never "
        "duplicates), clears old vertex groups, parents mesh -> armature and "
        "exports to one or more outputs (.blend/.fbx/.glb). Reports vertex "
        "counts, weighted/unweighted vertices and bones that received "
        "vertices. Source file is never modified."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "mesh_name": {"type": "string",
                          "description": "nama object mesh yang diikat"},
            "armature_name": {"type": "string",
                              "description": "nama object armature target"},
            "outputs": {"type": "array", "items": {"type": "string"},
                        "description": "beberapa path keluaran sekaligus"},
            "file": {"type": "string",
                     "description": "alias untuk path (file input)"},
        }
    )

    def _run(self, service: Any, arguments: Dict[str, Any]) -> Any:
        return service.bind_weights(
            path=arguments.get("path") or arguments.get("file") or "",
            mesh_name=arguments.get("mesh_name", ""),
            armature_name=arguments.get("armature_name", ""),
            output_path=arguments.get("output_path", ""),
            outputs=arguments.get("outputs"),
            overwrite=arguments.get("overwrite", False),
            tool=self.name,
        )


class BlenderPoseSetTool(_BlenderCreateTool):
    name = NAMESPACE + "pose_set"
    operation = "pose_set"
    description = (
        "Set bone rotations on an armature inside a model file "
        "(.blend/.fbx/.glb) in headless Blender, at a chosen frame, and "
        "keyframe them. Pose entries have the form "
        "'nama_bone:rx,ry,rz' in degrees and may be repeated (or given as a "
        "list). Missing bone names are reported clearly with the full bone "
        "list. Use it for T-Pose / A-Pose before export."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "pose": {
                "type": "array", "items": {"type": "string"},
                "description": (
                    "\"nama_bone:rx,ry,rz\" derajat; boleh diulang / list"
                ),
            },
            "poses": {"type": "array", "items": {"type": "string"},
                      "description": "alias untuk pose"},
            "armature_name": {"type": "string",
                              "description": "nama armature (opsional)"},
            "frame": {"type": "number",
                      "description": "frame keyframe pose (default 1)"},
            "outputs": {"type": "array", "items": {"type": "string"},
                        "description": "beberapa path keluaran sekaligus"},
            "file": {"type": "string",
                     "description": "alias untuk path (file input)"},
        }
    )

    def _run(self, service: Any, arguments: Dict[str, Any]) -> Any:
        return service.pose_set(
            path=arguments.get("path") or arguments.get("file") or "",
            armature_name=arguments.get("armature_name", ""),
            pose=arguments.get("pose"),
            poses=arguments.get("poses"),
            frame=arguments.get("frame"),
            output_path=arguments.get("output_path", ""),
            outputs=arguments.get("outputs"),
            overwrite=arguments.get("overwrite", False),
            tool=self.name,
        )


class BlenderAnimBakeTool(_BlenderCreateTool):
    name = NAMESPACE + "anim_bake"
    operation = "anim_bake"
    description = (
        "Bake the armature animation of a model file (.blend/.fbx/.glb) into "
        "direct per-frame keyframes on every bone in headless Blender. Frame "
        "start / end / step are selectable (defaults come from the active "
        "action). Reports the number of baked frames and keyframes before "
        "and after. Clean keyframes are safe for export."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = _mesh_schema(
        {
            "armature_name": {"type": "string",
                              "description": "nama armature (opsional)"},
            "frame_start": {"type": "number",
                            "description": "frame awal bake (alias start)"},
            "frame_end": {"type": "number",
                          "description": "frame akhir bake (alias end)"},
            "start": {"type": "number",
                      "description": "alias untuk frame_start"},
            "end": {"type": "number",
                    "description": "alias untuk frame_end"},
            "step": {"type": "number",
                     "description": "langkah frame bake (default 1)"},
            "outputs": {"type": "array", "items": {"type": "string"},
                        "description": "beberapa path keluaran sekaligus"},
            "file": {"type": "string",
                     "description": "alias untuk path (file input)"},
        }
    )

    def _run(self, service: Any, arguments: Dict[str, Any]) -> Any:
        return service.anim_bake(
            path=arguments.get("path") or arguments.get("file") or "",
            armature_name=arguments.get("armature_name", ""),
            frame_start=arguments.get("frame_start"),
            start=arguments.get("start"),
            frame_end=arguments.get("frame_end"),
            end=arguments.get("end"),
            step=arguments.get("step"),
            output_path=arguments.get("output_path", ""),
            outputs=arguments.get("outputs"),
            overwrite=arguments.get("overwrite", False),
            tool=self.name,
        )


class BlenderAnimRetargetTool(_BlenderCreateTool):
    name = NAMESPACE + "anim_retarget"
    operation = "anim_retarget"
    description = (
        "Copy the animation from a source armature file onto the armature of "
        "a target file (.blend/.fbx/.glb) in headless Blender. Bone mapping "
        "entries have the form 'bone_sumber=bone_target' and may be repeated "
        "(or given as a list). When the mapping is empty, bones with "
        "identical names are mapped automatically. Bones without a partner "
        "are always reported (source_without_target / "
        "target_without_source) so nothing fails silently."
    )
    action_class = ActionClass.COMMAND_EXECUTION
    approval_mode = PolicyMode.REQUIRE_APPROVAL
    input_schema = {
        "type": "object",
        "properties": {
            "source_path": {"type": "string",
                            "description": "file sumber animasi (path)"},
            "source": {"type": "string",
                       "description": "alias untuk source_path"},
            "target_path": {"type": "string",
                            "description": "file target yang menerima animasi"},
            "target": {"type": "string",
                       "description": "alias untuk target_path"},
            "armature_name": {"type": "string",
                              "description": "nama armature (opsional)"},
            "map": {"type": "array", "items": {"type": "string"},
                    "description": (
                        "\"bone_sumber=bone_target\"; boleh diulang / list; "
                        "kosong = nama sama otomatis"
                    )},
            "mapping": {"type": "array", "items": {"type": "string"},
                        "description": "alias untuk map"},
            "output_path": {"type": "string",
                            "description": "path file keluaran"},
            "outputs": {"type": "array", "items": {"type": "string"},
                        "description": "beberapa path keluaran sekaligus"},
            "overwrite": {"type": "boolean",
                          "description": "timpa keluaran (default false)"},
        },
        "required": ["source_path", "target_path", "output_path"],
    }

    def _run(self, service: Any, arguments: Dict[str, Any]) -> Any:
        return service.anim_retarget(
            source_path=(arguments.get("source_path")
                         or arguments.get("source") or ""),
            target_path=(arguments.get("target_path")
                         or arguments.get("target") or ""),
            armature_name=arguments.get("armature_name", ""),
            map=arguments.get("map"),
            mapping=arguments.get("mapping"),
            output_path=arguments.get("output_path", ""),
            outputs=arguments.get("outputs"),
            overwrite=arguments.get("overwrite", False),
            tool=self.name,
        )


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
        BlenderCleanupMeshTool(service, root=root),
        BlenderDecimateTool(service, root=root),
        BlenderTriangulateTool(service, root=root),
        BlenderSmoothShadeTool(service, root=root),
        BlenderSeparateMergeTool(service, root=root),
        BlenderRemeshTool(service, root=root),
        BlenderLodCreateTool(service, root=root),
        BlenderUvUnwrapTool(service, root=root),
        BlenderMaterialRenameTool(service, root=root),
        BlenderTextureAssignTool(service, root=root),
        BlenderObjectRenameTool(service, root=root),
        BlenderTexturePackTool(service, root=root),
        BlenderTextureResizeTool(service, root=root),
        BlenderVertexColorTool(service, root=root),
        BlenderArmatureInspectTool(service, root=root),
        BlenderBoneRenameTool(service, root=root),
        BlenderWeightNormalizeTool(service, root=root),
        BlenderWeightLimitTool(service, root=root),
        BlenderVertexGroupCleanupTool(service, root=root),
        BlenderAnimationInspectTool(service, root=root),
        BlenderAnimationRenameTool(service, root=root),
        BlenderAnimationShiftTool(service, root=root),
        BlenderAnimationScaleTimeTool(service, root=root),
        BlenderAnimationTrimTool(service, root=root),
        BlenderRigAutoHumanoidTool(service, root=root),
        BlenderCreatePrimitiveTool(service, root=root),
        BlenderCreateBuildingTool(service, root=root),
        BlenderBooleanCutTool(service, root=root),
        BlenderModifierSetTool(service, root=root),
        BlenderImportTool(service, root=root),
        BlenderRenderPreviewTool(service, root=root),
        BlenderTurntableTool(service, root=root),
        BlenderBindWeightsTool(service, root=root),
        BlenderPoseSetTool(service, root=root),
        BlenderAnimBakeTool(service, root=root),
        BlenderAnimRetargetTool(service, root=root),
    ]


__all__ = [
    "BlenderImportTool",
    "BlenderBindWeightsTool",
    "BlenderPoseSetTool",
    "BlenderAnimBakeTool",
    "BlenderAnimRetargetTool",
    "BlenderRenderPreviewTool",
    "BlenderTurntableTool",
    "BlenderRigAutoHumanoidTool",
    "BlenderCreatePrimitiveTool",
    "BlenderCreateBuildingTool",
    "BlenderBooleanCutTool",
    "BlenderModifierSetTool",
    "BlenderAnimationInspectTool",
    "BlenderAnimationRenameTool",
    "BlenderAnimationScaleTimeTool",
    "BlenderAnimationShiftTool",
    "BlenderAnimationTrimTool",
    "BlenderArmatureInspectTool",
    "BlenderBatchConvertTool",
    "BlenderBoneRenameTool",
    "BlenderCenterGroundTool",
    "BlenderCleanupMeshTool",
    "BlenderConvertTool",
    "BlenderDecimateTool",
    "BlenderExportFbxUnityTool",
    "BlenderExportGlbTool",
    "BlenderFixOriginTool",
    "BlenderFixTransformTool",
    "BlenderInspectTool",
    "BlenderLodCreateTool",
    "BlenderMaterialRenameTool",
    "BlenderObjectRenameTool",
    "BlenderNormalizeSizeTool",
    "BlenderRemeshTool",
    "BlenderSeparateMergeTool",
    "BlenderSmoothShadeTool",
    "BlenderStatusTool",
    "BlenderTextureAssignTool",
    "BlenderTexturePackTool",
    "BlenderTextureResizeTool",
    "BlenderThumbnailTool",
    "BlenderTriangulateTool",
    "BlenderUvUnwrapTool",
    "BlenderValidateTool",
    "BlenderVertexColorTool",
    "BlenderVertexGroupCleanupTool",
    "BlenderWeightLimitTool",
    "BlenderWeightNormalizeTool",
    "NAMESPACE",
    "build_blender_tools",
]
