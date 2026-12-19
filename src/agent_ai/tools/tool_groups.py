"""Tool group LAZY: extension tools tidak lagi dikirim ke semua task.

Latar (audit): ``orchestrator._tool_definitions()`` mengembalikan SELURUH
``registry.specs()`` tanpa filter, sementara registry Extension bersifat
proses-wide. Akibatnya tools Extension (mis. Unity 46 tool / ~17k token dan
Playwright 36 tool / ~8.7k token) ikut terkirim ke SETIAP task — bahkan task
frontend yang tidak membutuhkannya (total 101 tool, ~29.6k token per round).

Desain (TANPA subsystem baru, TANPA mengubah registry Extension):

* Registry Extension TETAP proses-wide (tidak diubah menjadi per-task).
* Yang difilter HANYA dua hal, dan keduanya PER-TASK (satu instance
  ``ToolGroupState`` per ``AgentOrchestrator``, tanpa state global):
    1. daftar tool yang DIKIRIM ke model (``_tool_definitions``);
    2. daftar tool yang BOLEH DIEKSEKUSI pada task itu.
* Di awal task hanya tool bawaan ("builtin") + satu tool ``enable_tool_group``
  yang dikirim ke model. Agent memanggil ``enable_tool_group`` bila butuh
  grup extension; round berikutnya tool grup itu ikut terkirim dan boleh
  dieksekusi.
* Jalan pintas otomatis: workspace project Unity (``Assets/`` dan
  ``ProjectSettings/ProjectVersion.txt``) -> grup "unity" aktif sejak awal.
  Tidak ada tebakan lain dari keyword task.

Grup diturunkan dari NAMESPACE tool (bukan daftar hardcode nama tool): tool
Extension di AETHER WAJIB namespaced (``<extension id>.<nama tool>``), sehingga
keanggotaan grup dihitung dari registry bersama yang merepresentasikan tool
Extension yang ENABLED. Grup yang tidak punya tool (mis. Blender yang belum
ter-install) otomatis tidak ditampilkan ke model.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from agent_ai.tools.base import BaseTool, ToolValidationError

#: Nama tool untuk mengaktifkan grup tool extension.
ENABLE_TOOL_GROUP_NAME = "enable_tool_group"

#: Label grup bawaan pada observability (baris "Tool groups: ...").
BUILTIN_GROUP_LABEL = "builtin"

#: Deskripsi singkat per grup yang DIKENAL (hanya ditampilkan bila grup itu
#: benar-benar punya tool di registry — grup tanpa tool tidak pernah muncul).
_GROUP_HINTS: Dict[str, str] = {
    "unity": (
        "Unity Editor / project Unity (scan project, scene, prefab, material, "
        "terrain, animator, UI, build) lewat unity3d.coder tools"
    ),
    "playwright": (
        "otomasi/debug browser (launch browser, session, page, click, fill, "
        "screenshot, network, console) lewat aether.playwright tools"
    ),
    "blender": (
        "Blender headless (deteksi/lokasi Blender, status, lalu operasi "
        "mesh/rig/ekspor) lewat blender.coder tools"
    ),
}

#: Pemetaan prefix nama tool Extension -> nama grup (urutan penting: longest
#: prefix menang). Dipakai untuk menurunkan grup dari registry yang ADA, bukan
#: dari daftar nama tool yang di-hardcode.
_GROUP_PREFIXES: Sequence[Tuple[str, str]] = (
    ("unity3d.coder.", "unity"),
    ("aether.playwright.", "playwright"),
    ("blender.coder.", "blender"),
)

#: Fallback generik: id Extension ber-titik (mis. "aether.playwright",
#: "unity3d.coder") -> komponen terakhir setelah titik, tanpa suffix "coder".
_GENERIC_SUFFIXES = (".coder", "coder")


def split_tool_namespace(name: str) -> Tuple[str, str]:
    """Pisahkan nama tool namespaced -> ``(namespace, tool)``.

    Contoh: ``"unity3d.coder.project_scan"`` -> ``("unity3d.coder", "project_scan")``.
    Nama tanpa titik (tool bawaan seperti ``read_file``) -> ``("", name)``.
    """
    text = str(name or "")
    if "." not in text:
        return "", text
    namespace, _, tail = text.rpartition(".")
    return namespace, tail


def group_for_tool_name(name: str) -> Optional[str]:
    """Nama grup untuk sebuah tool (``None`` = tool bawaan/bukan grup).

    Generik: dipakai HANYA untuk tool yang memang berasal dari registry
    Extension (namespace ber-titik). Tool bawaan tidak pernah punya titik pada
    namanya, sehingga tidak pernah salah dikelompokkan.
    """
    namespace, _tail = split_tool_namespace(name)
    if not namespace:
        return None
    lowered = namespace.lower()
    for prefix, group in _GROUP_PREFIXES:
        if lowered == prefix.rstrip(".") or lowered.startswith(prefix):
            return group
    # Fallback generik: komponen terakhir namespace, buang suffix "coder".
    last = lowered.rsplit(".", 1)[-1]
    for suffix in _GENERIC_SUFFIXES:
        if last.endswith(suffix):
            last = last[: -len(suffix)]
            break
    last = last.strip("._-")
    return last or None


def is_unity_project(workspace_root: Any) -> bool:
    """True bila ``workspace_root`` adalah project Unity.

    Definisi (deterministik, bukan tebakan keyword): ada direktori ``Assets/``
    DAN file ``ProjectSettings/ProjectVersion.txt``.
    """
    if not workspace_root:
        return False
    try:
        root = Path(str(workspace_root))
    except Exception:  # noqa: BLE001 - path aneh tidak boleh crash
        return False
    try:
        return bool(
            root.is_dir()
            and (root / "Assets").is_dir()
            and (root / "ProjectSettings" / "ProjectVersion.txt").is_file()
        )
    except OSError:
        return False


def discover_tool_groups(
    registry: Any,
    *,
    workspace_root: Any = None,
) -> Dict[str, List[str]]:
    """Peta ``grup -> daftar nama tool`` dari registry yang ADA.

    Keanggotaan grup diturunkan dari namespace nama tool Extensi (lihat
    ``group_for_tool_name``), sehingga grup yang tidak punya tool (mis. Blender
    yang belum ter-install) tidak pernah muncul. Fungsi ini TIDAK membuat
    registry baru dan TIDAK mengubah registry.
    """
    groups: Dict[str, List[str]] = {}
    if registry is None:
        return groups
    try:
        names = list(registry.list())
    except Exception:  # noqa: BLE001 - registry duck-typed
        return groups
    for name in names:
        group = group_for_tool_name(name)
        if group is None:
            continue
        groups.setdefault(group, []).append(name)
    for members in groups.values():
        members.sort()
    return groups


class ToolGroupState:
    """State grup tool PER-TASK (satu instance per AgentOrchestrator).

    Tidak ada state proses-wide di sini: dua task yang berjalan paralel punya
    instance sendiri, sehingga mengaktifkan grup di satu task TIDAK
    mengaktifkan grup di task lain.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        #: grup yang sudah aktif pada task ini.
        self._enabled: set[str] = set()

    # ------------------------------------------------------------------ #
    # Aktivasi
    # ------------------------------------------------------------------ #
    def enable(self, group: str) -> List[str]:
        """Aktifkan grup (idempotent). Mengaktifkan grup aktif tidak error."""
        key = str(group or "").strip().lower()
        if not key:
            return self.active_groups()
        with self._lock:
            self._enabled.add(key)
        return self.active_groups()

    def is_enabled(self, group: str) -> bool:
        with self._lock:
            return str(group or "").strip().lower() in self._enabled

    def active_groups(self) -> List[str]:
        with self._lock:
            return sorted(self._enabled)

    # ------------------------------------------------------------------ #
    # Filter (dua hal saja yang difilter; registry tidak disentuh)
    # ------------------------------------------------------------------ #
    def is_tool_allowed(self, name: str) -> bool:
        """True bila tool ``name`` boleh DIKIRIM dan DIEKSEKUSI pada task ini."""
        group = group_for_tool_name(name)
        if group is None:
            # Tool bawaan (tanpa namespace) selalu boleh.
            return True
        return self.is_enabled(group)

    def filter_names(self, names: Iterable[str]) -> List[str]:
        """Saring daftar nama tool agar hanya tool bawaan + grup aktif."""
        return [name for name in names if self.is_tool_allowed(name)]

    def blocked_message(self, name: str) -> str:
        """Pesan error JELAS untuk tool grup yang belum diaktifkan."""
        group = group_for_tool_name(name) or "extension"
        return (
            f"Tool group '{group}' belum diaktifkan pada task ini, jadi tool "
            f"'{name}' tidak boleh dieksekusi. Panggil {ENABLE_TOOL_GROUP_NAME}"
            f"(group=\"{group}\") dulu, lalu ulangi panggilan tool ini pada "
            "round berikutnya."
        )


class EnableToolGroupTool(BaseTool):
    """Tool ``enable_tool_group``: mengaktifkan grup tool extension.

    Deskripsi SENGAJA memuat DAFTAR GRUP YANG TERSEDIA (dihitung dari registry
    yang ada) sehingga model tahu grup apa saja yang bisa diminta dan kapan
    memakainya. Grup yang belum punya tool (mis. Blender) tidak ditampilkan.
    """

    name = ENABLE_TOOL_GROUP_NAME
    input_schema: Dict[str, Any] = {
        "type": "object",
        "properties": {
            "group": {
                "type": "string",
                "description": "Nama grup tool yang diaktifkan (mis. unity, playwright).",
            }
        },
        "required": ["group"],
    }

    def __init__(
        self,
        state: ToolGroupState,
        groups: Optional[Dict[str, List[str]]] = None,
    ) -> None:
        self.state = state
        self._groups: Dict[str, List[str]] = dict(groups or {})

    # ------------------------------------------------------------------ #
    @property
    def groups(self) -> Dict[str, List[str]]:
        return self._groups

    @property
    def available_groups(self) -> List[str]:
        return sorted(self._groups)

    def set_groups(self, groups: Dict[str, List[str]]) -> None:
        """Perbarui daftar grup yang tersedia (dari registry yang ada)."""
        self._groups = dict(groups or {})

    @property
    def description(self) -> str:  # type: ignore[override]
        return self._build_description()

    def _build_description(self) -> str:
        available = self.available_groups
        if not available:
            return (
                "Tidak ada grup tool extension yang tersedia pada project ini. "
                "Di awal task hanya tool bawaan yang dikirim ke model."
            )
        parts = []
        for group in available:
            hint = _GROUP_HINTS.get(group, "")
            count = len(self._groups.get(group) or [])
            if hint:
                parts.append(f"{group} ({count} tool: {hint})")
            else:
                parts.append(f"{group} ({count} tool)")
        listing = "; ".join(parts)
        return (
            "Aktifkan grup tool extension agar tool grup itu dikirim dan bisa "
            "dipakai mulai round berikutnya. Di awal task hanya tool bawaan yang "
            f"tersedia. Grup tersedia: {listing}. Panggil tool ini HANYA bila "
            "task memang membutuhkan grup tersebut (mis. task project Unity -> "
            "group \"unity\"; task otomasi/debug browser -> group \"playwright\"). "
            "Mengaktifkan grup yang sudah aktif tidak error."
        )

    # ------------------------------------------------------------------ #
    def to_spec(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self._build_description(),
            "input_schema": self.input_schema,
        }

    def execute(self, **arguments: Any) -> Dict[str, Any]:
        raw = arguments.get("group")
        if isinstance(raw, (list, tuple)):
            requested = [str(item) for item in raw]
        elif raw is None:
            requested = []
        else:
            requested = [str(raw)]
        requested = [item.strip() for item in requested if str(item).strip()]
        if not requested:
            raise ToolValidationError(
                f"Tool '{self.name}' butuh argumen 'group'. Grup tersedia: "
                f"{', '.join(self.available_groups) or '(tidak ada)'}"
            )

        valid = self.available_groups
        unknown = [g for g in requested if g.lower() not in valid]
        if unknown:
            return {
                "ok": False,
                "error": (
                    f"Grup tool tidak dikenal: {', '.join(unknown)}. "
                    f"Grup yang valid: {', '.join(valid) or '(tidak ada)'}"
                ),
                "requested": requested,
                "unknown": unknown,
                "available_groups": valid,
                "active_groups": self.state.active_groups(),
            }

        already = [g for g in requested if self.state.is_enabled(g)]
        for group in requested:
            self.state.enable(group)
        enabled = sorted({g.lower() for g in requested})
        return {
            "ok": True,
            "enabled": enabled,
            "already_active": sorted({g.lower() for g in already}),
            "available_groups": valid,
            "active_groups": self.state.active_groups(),
            "tool_count": sum(len(self._groups.get(g) or []) for g in enabled),
            "note": (
                "Tool grup ini ikut dikirim dan boleh dipakai mulai round "
                "berikutnya."
            ),
        }


__all__ = [
    "BUILTIN_GROUP_LABEL",
    "ENABLE_TOOL_GROUP_NAME",
    "EnableToolGroupTool",
    "ToolGroupState",
    "discover_tool_groups",
    "group_for_tool_name",
    "is_unity_project",
    "split_tool_namespace",
]
