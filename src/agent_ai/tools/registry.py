"""Registry tool.

Mendaftarkan tool berdasarkan nama, mengambilnya kembali, dan mengeksekusinya
melalui interface yang konsisten.

    from agent_ai.tools import ToolRegistry

    registry = ToolRegistry()
    registry.register(MyTool())
    result = registry.execute("my_tool", {"arg": 1})
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List

from agent_ai.tools.base import (
    BaseTool,
    ToolExecutionError,
    ToolNotFoundError,
    ToolValidationError,
)


class ToolRegistry:
    """Kumpulan tool yang terdaftar, diakses lewat nama unik."""

    def __init__(self) -> None:
        self._tools: Dict[str, BaseTool] = {}
        #: Cache retrieval (ToolReadCache) yang dipakai tool read/search registry
        #: ini, bila ada. Dibiarkan `None` secara default sehingga registry
        #: generik/uji tetap berperilaku sama. `build_registry()` mengisinya agar
        #: runtime dapat MENYELARASKAN tanda "tersedia" dengan konteks yang
        #: benar-benar dikirim ke LLM (menghindari false positive saat context
        #: compaction membuang detail sumber). Bukan subsystem baru: hanya
        #: referensi ke cache yang sudah dipakai tool.
        self.read_cache: Any = None
        #: State grup tool PER-TASK (lihat `agent_ai.tools.tool_groups`).
        #: `None` = registry generik/uji: seluruh tool selalu boleh dikirim dan
        #: dieksekusi (perilaku lama). `build_registry()` mengisinya sehingga
        #: tool Extension hanya dikirim/dieksekusi bila grupnya diaktifkan pada
        #: task itu. Tidak ada state proses-wide di sini.
        self.tool_group_state: Any = None
        #: Peta grup -> nama tool (hasil `discover_tool_groups`), untuk
        #: deskripsi `enable_tool_group` dan observability.
        self.tool_groups: Dict[str, List[str]] = {}

    def register(self, tool: BaseTool) -> None:
        """Daftarkan sebuah tool berdasarkan atribut `name`.

        Raises:
            ValueError: bila nama tool kosong atau masih "base".
        """
        name = getattr(tool, "name", None)
        if not name or name == "base":
            raise ValueError("Tool harus punya atribut 'name' yang unik dan bukan 'base'.")
        self._tools[name.lower()] = tool

    def get(self, name: str) -> BaseTool:
        """Ambil tool berdasarkan nama.

        Raises:
            ToolNotFoundError: bila nama tool belum terdaftar.
        """
        key = (name or "").lower()
        if key not in self._tools:
            available = ", ".join(sorted(self._tools)) or "(kosong)"
            raise ToolNotFoundError(f"Tool '{name}' tidak terdaftar. Tersedia: {available}")
        return self._tools[key]

    def has(self, name: str) -> bool:
        """Cek apakah tool terdaftar."""
        return (name or "").lower() in self._tools

    def list(self) -> List[str]:
        """Daftar nama tool yang terdaftar."""
        return sorted(self._tools)

    def specs(self) -> List[Dict[str, Any]]:
        """Daftar spesifikasi semua tool (untuk dokumentasi/LLM)."""
        return [tool.to_spec() for tool in self._tools.values()]

    def execute(self, name: str, arguments: Dict[str, Any] | None = None) -> Any:
        """Eksekusi tool berdasarkan nama.

        Args:
            name: nama tool.
            arguments: argumen untuk tool (dict).

        Returns:
            Hasil eksekusi tool.

        Raises:
            ToolNotFoundError: bila tool tidak terdaftar.
            ToolValidationError: bila argumen tidak valid.
            ToolExecutionError: bila eksekusi gagal (error asli di __cause__).
        """
        tool = self.get(name)
        args = arguments or {}

        # Tool-group LAZY (per-task): tool Extension yang grupnya BELUM
        # diaktifkan pada task ini tidak boleh dieksekusi, walau model tetap
        # memanggilnya. Registry Extension sendiri tidak diubah (tetap
        # proses-wide); yang diperiksa hanya `tool_group_state` milik registry
        # PER-TASK ini. Registry tanpa `tool_group_state` (registry generik/uji)
        # berperilaku sama seperti sebelumnya.
        group_state = getattr(self, "tool_group_state", None)
        if group_state is not None and not group_state.is_tool_allowed(name):
            raise ToolExecutionError(group_state.blocked_message(name))

        tool.validate(args)

        try:
            output = tool.execute(**args)
        except (ToolValidationError, ToolNotFoundError):
            # Error tool yang sudah jelas: teruskan apa adanya.
            raise
        except Exception as exc:  # noqa: BLE001 - bungkus error asli, jangan ditelan
            raise ToolExecutionError(
                f"Tool '{name}' gagal dieksekusi: {type(exc).__name__}: {exc}"
            ) from exc
        self._mark_change_cache(name, args, output)
        return output

    @staticmethod
    @staticmethod
    def _mark_change_cache(
        name: str, args: Dict[str, Any], output: Any
    ) -> None:
        """Tandai mutasi tool pada cache fingerprint ChangeTracker (best-effort).

        Mutasi yang dilakukan proses ini diketahui PERSIS, sehingga tidak perlu
        menunggu `key` filesystem: entri cache fingerprint path terkait dibuang
        agar snapshot berikutnya menghitung ulang SHA-1 dari isi nyata — bahkan
        bila `size`/`mtime_ns` kebetulan identik.

        Deterministik dari nama tool + argumen (bukan deteksi heuristik) dan
        memakai `_mark_change_cache` pada `_WorkspaceChangeTool` yang sudah ada.
        Read-only terhadap project; kegagalan apa pun diabaikan.
        """
        key = (name or "").lower()
        if key not in ("write_file", "edit_file", "delete_file", "move_file"):
            return
        mark = getattr(output, "get", None)
        if not callable(mark):
            return
        try:
            from agent_ai.changes.tracker import mark_deleted, mark_moved, mark_mutated

            root = mark("root")
            if not root:
                return
            if mark("deleted"):
                rel = mark("path")
                if rel:
                    mark_deleted(root, rel)
                return
            destination = mark("destination")
            if destination:
                source = mark("source")
                if source:
                    mark_moved(root, source, destination)
                else:
                    mark_mutated(root, destination)
                return
            rel = mark("path")
            if rel:
                mark_mutated(root, rel)
        except Exception:  # noqa: BLE001 - cache mark tidak boleh crash tool
            return


# ---------------------------------------------------------------------------
# Tool yang dikontribusikan Extension (shared, process-wide)
# ---------------------------------------------------------------------------
#: Registry bersama tempat Extension yang ENABLED mendaftarkan tool-nya lewat
#: mekanisme Extension yang SUDAH ADA (``ExtensionContext.tools`` -> ToolsFacade
#: -> ToolRegistry). Registry ini sengaja terpisah dari registry bawaan karena
#: ``build_registry()`` membangun registry BARU per task; isinya lalu
#: DIGABUNGKAN ke toolset Agent di dalam ``build_registry()``.
#:
#: Dengan seam ini: (a) Extension (mis. ``aether.playwright``) tetap package
#: mandiri dan memakai API registration Extension yang sudah ada, (b) tool
#: Extension ENABLED benar-benar tersedia pada toolset Agent, (c) lifecycle
#: ENABLE/DISABLE Extension mengelola isi registry ini (lihat
#: ``ExtensionManager._enable_capabilities/_disable_capabilities``).
#:
#: Tidak ada import balik ke package Extension di sini (mencegah import cycle):
#: populasi registry dilakukan oleh layer Extension/gateway
#: (``agent_ai.extensions.agent_bridge``).
_extension_tool_registry: "ToolRegistry | None" = None


def get_extension_tool_registry() -> "ToolRegistry":
    """Registry bersama untuk tool yang didaftarkan Extension.

    Dipakai dua sisi:
        * ExtensionLoader/ExtensionManager (layer Extension) MENULIS tool
          Extension ke sini saat Extension ENABLED;
        * ``build_registry()`` (Agent) MEMBACA dari sini agar tool Extension
          muncul pada toolset Agent.

    Returns:
        Satu instance ToolRegistry yang stabil selama proses hidup.
    """
    global _extension_tool_registry
    if _extension_tool_registry is None:
        _extension_tool_registry = ToolRegistry()
    return _extension_tool_registry


def is_extension_tool(name: str) -> bool:
    """True bila ``name`` adalah tool yang dikontribusikan Extension ENABLED.

    Identifikasi memakai MEKANISME REGISTRASI Extension yang SUDAH ADA (registry
    bersama di atas), BUKAN pencocokan nama/pola Extension tertentu: Extension
    yang ENABLED mendaftarkan tool-nya ke registry bersama ini saat aktivasi dan
    DISABLE mencabutnya kembali (lihat ``ExtensionManager._enable_capabilities``
    / ``_disable_capabilities``). Karena itu keanggotaan registry ini persis
    merepresentasikan "tool Extension yang enabled" — berlaku GENERIC untuk
    seluruh Extension (bukan logic khusus Playwright dsb.).

    Tidak pernah membuat registry baru: bila registry bersama belum pernah
    dibuat (belum ada Extension yang ter-load), hasilnya False.

    Returns:
        True bila ``name`` terdaftar sebagai tool Extension (enabled), else False.
    """
    reg = _extension_tool_registry
    if reg is None:
        return False
    try:
        return bool(reg.has(name))
    except Exception:
        return False


# ---------------------------------------------------------------------------

# Registry global + pendaftaran tool bawaan (read-only filesystem tools).
# ---------------------------------------------------------------------------
registry = ToolRegistry()

#: Sentinel: "buat ToolReadCache baru" (per-task default). Bila pemanggil
#: mengirim `read_cache=None` eksplisit, dedup duplicate-read DIMATIKAN.
_AUTO_READ_CACHE = object()


def build_registry(
    root: "Path | None" = None,
    change_sink: "Callable[[dict], None] | None" = None,
    cancel_token: "Any | None" = None,
    read_cache: "Any" = _AUTO_READ_CACHE,
) -> ToolRegistry:
    """Bangun ToolRegistry dengan semua tool bawaan.

    Args:
        root: workspace root opsional untuk tool filesystem/workspace. Bila
            None, tool memakai default root-nya (root project AETHER). Bila
            diisi (mis. active project root), semua operasi file dibatasi ke
            root tersebut. Ini TIDAK membuat tool/subsystem baru: hanya
            mengarahkan root tool yang sudah ada.
        change_sink: callback opsional `(payload: dict) -> None` yang dipanggil
            tool mutasi workspace (write/edit/delete/move) SEGERA setelah
            operasi file berhasil. Dipakai untuk live filesystem event
            (Explorer/Changes) tanpa menunggu task selesai. Bila None,
            tool berperilaku persis seperti sebelumnya (backward compatible).
        cancel_token: token pembatalan kooperatif opsional (CancellationToken).
            Diteruskan ke `run_command` agar proses yang sedang berjalan dapat
            dihentikan saat user Stop (bukan hanya menunggu timeout). Bila None,
            perilaku run_command persis seperti sebelumnya.
        read_cache: cache duplicate-read opsional (ToolReadCache). Default
            (sentinel internal) = buat instance BARU per build_registry, sehingga
            dedup read_file ter-scope per task/session (build_registry dipanggil
            per task). Kirim `None` eksplisit untuk MEMATIKAN dedup (dipakai
            untuk registry global; agar tidak ada cache lintas task).

    Returns:
        ToolRegistry baru berisi seluruh tool bawaan.

    Catatan Project Map: capability `atlas_query`, `rig_query`,
    `project_map_status`, dan `refresh_project_map` terdaftar di sini (Agent).
    Tool ini hanya bekerja bila `root` project diketahui (lokasi
    `<root>/.aether/map/`). Registry Consultant dibangun terpisah
    (`agent_ai.consultant.tools.build_consultant_registry`) TANPA
    `refresh_project_map`, sehingga Consultant tetap read-only terhadap map.

    Skill System (Task 04): capability `skill_catalog`, `load_skill`,
    `load_skill_reference` terdaftar di sini (Agent) dan juga di registry
    Consultant via `build_skill_tools` yang sama — SATU mekanisme Skill
    (SkillStore) tanpa storage/loader baru, tanpa auto-selector heuristic.

    Extension (Task 08+): tool yang didaftarkan Extension ENABLED (mis.
    `aether.playwright.browser_*`) ikut digabungkan ke registry ini dari
    `get_extension_tool_registry()`. Extension tetap memakai API registration
    yang sudah ada (`ExtensionContext.tools`); `build_registry()` hanya membaca
    registry bersama tersebut.
    """
    from pathlib import Path as _Path

    from agent_ai.tools.filesystem import (
        ListFilesTool,
        ReadFileTool,
        SearchCodeTool,
    )
    from agent_ai.tools.project_map import build_project_map_tools
    from agent_ai.tools.read_cache import ToolReadCache
    from agent_ai.tools.terminal import RunCommandTool
    from agent_ai.tools.vision import ViewImageTool
    from agent_ai.tools.workspace import (
        DeleteFileTool,
        EditFileTool,
        MoveFileTool,
        WriteFileTool,
    )

    resolved = _Path(root) if root is not None else None
    # Cache duplicate-read: SATU instance per build_registry (= per task), dibagi
    # antara ReadFileTool (yang mengisi) dan tool mutasi (yang menginvalidasi).
    # Scope task-scoped, bukan singleton global.
    if read_cache is _AUTO_READ_CACHE:
        read_cache = ToolReadCache()
    reg = ToolRegistry()
    # Ekspos cache ke runtime (AgentRuntime -> AgentOrchestrator) via registry
    # agar runtime dapat menyelaraskan tanda "tersedia" dengan konteks yang
    # benar-benar dikirim ke LLM saat compaction membuang detail sumber.
    reg.read_cache = read_cache
    reg.register(ListFilesTool(root=resolved, read_cache=read_cache))
    reg.register(ReadFileTool(root=resolved, read_cache=read_cache))
    reg.register(SearchCodeTool(root=resolved, read_cache=read_cache))
    reg.register(WriteFileTool(root=resolved, change_sink=change_sink, read_cache=read_cache))
    reg.register(EditFileTool(root=resolved, change_sink=change_sink, read_cache=read_cache))
    reg.register(DeleteFileTool(root=resolved, change_sink=change_sink, read_cache=read_cache))
    reg.register(MoveFileTool(root=resolved, change_sink=change_sink, read_cache=read_cache))
    reg.register(RunCommandTool(root=resolved, cancel_token=cancel_token))
    # Vision (Agent): tool generik `view_image(path)` membaca image lokal di
    # workspace (workspace boundary) dan menyiapkannya sebagai input multimodal
    # lewat mekanisme Vision existing (ImageInputLoader + ImagePreprocessor).
    # Reuse jalur Consultant, TANPA mengubahnya; Agent-only.
    reg.register(ViewImageTool(root=resolved))
    # Project Map (Agent): termasuk refresh_project_map (Agent-only).
    for tool in build_project_map_tools(root=resolved, include_refresh=True):
        reg.register(tool)
    # Skill System (Agent): SATU mekanisme Skill yang sama — catalog + progressive
    # loading di atas SkillStore existing. Thin adapter, tidak ada heuristic.
    # Task 05: lifecycle (create/update/delete) hanya tersedia pada Agent,
    #         LLM-driven, thin wrapper di atas SkillStore existing. Consultant
    #         tetap read-only (build_skill_tools default tanpa lifecycle).
    from agent_ai.tools.skills import build_skill_tools

    for tool in build_skill_tools(root=resolved, include_lifecycle=True):
        reg.register(tool)
    # Review capability (Agent): read-only, LLM-driven. Tool ini OPTIONAL
    # dan hanya dimuat bila eksplisit diaktifkan (untuk menghindari overhead
    # token definisi tool yang memengaruhi budget compaction existing test).
    # Aktifkan dengan AETHER_ENABLE_REVIEW_TOOLS=1.
    import os as _os
    if _os.environ.get("AETHER_ENABLE_REVIEW_TOOLS") == "1":
        from agent_ai.tools.review import build_review_tools
        for tool in build_review_tools(root=resolved, change_tracker=None):
            reg.register(tool)
    # Gabungkan tool yang dikontribusikan Extension (mis. `aether.playwright`)
    # ke toolset Agent. Registry Extension bersifat proses-wide dan hanya
    # memuat tool Extension ENABLED (enable/disable mengelola isinya). Nama
    # tool Extension WAJIB namespaced (mis. "aether.playwright.browser_launch")
    # sehingga tidak bertabrakan dengan tool bawaan; `reg.has` menjamin tidak
    # ada duplikasi. Ini TIDAK menambah subsystem baru — hanya menggabungkan
    # registry yang sudah ada.
    ext_registry = _extension_tool_registry
    if ext_registry is not None:
        for _name in ext_registry.list():
            if reg.has(_name):
                continue
            try:
                _ext_tool = ext_registry.get(_name)
                # Tool Extension yang bisa di-rebind ke workspace root (mis.
                # unity3d.coder.*) dibuat instance BARU per-task lewat
                # `with_root(resolved)` agar guard-nya memakai root project
                # aktif, bukan install dir. Registry Extension tetap proses-wide;
                # instance per-task tidak disimpan global sehingga tidak bocor
                # antar workspace. Tool Extension lain (tanpa `with_root`)
                # didaftarkan persis seperti sebelumnya.
                if resolved is not None:
                    _with_root = getattr(_ext_tool, "with_root", None)
                    if callable(_with_root):
                        _ext_tool = _with_root(resolved)
                reg.register(_ext_tool)
            except Exception:
                # Satu Extension bermasalah tidak boleh menggagalkan registry Agent.
                continue
    # Tool-group LAZY: tool extension TIDAK dikirim ke semua task. Grup tool
    # diaktifkan per-task lewat tool `enable_tool_group` (lihat
    # `agent_ai.tools.tool_groups`). State grup MENEMPEL pada registry ini
    # (registry ini per-task, jadi dua task paralel tidak saling
    # mengaktifkan grup). Registry Extension sendiri TETAP proses-wide.
    # Grup dihitung DARI tool yang benar-benar ADA di registry ini, sehingga
    # grup tanpa tool (mis. Blender) tidak pernah ditawarkan ke model.
    from agent_ai.tools.tool_groups import (
        ENABLE_TOOL_GROUP_NAME,
        EnableToolGroupTool,
        ToolGroupState,
        discover_tool_groups,
        is_unity_project,
    )

    _group_state = ToolGroupState()
    if is_unity_project(resolved if resolved is not None else root):
        _group_state.enable("unity")
    _group_groups = discover_tool_groups(reg)
    if not reg.has(ENABLE_TOOL_GROUP_NAME):
        reg.register(EnableToolGroupTool(_group_state, _group_groups))
    reg.tool_group_state = _group_state
    reg.tool_groups = _group_groups
    return reg


# Daftarkan tool bawaan ke registry global (default root = project AETHER).
# read_cache=None -> dedup duplicate-read DIMATIKAN untuk registry global agar
# tidak ada cache read lintas task yang bocor antar task fallback.
for _tool in build_registry(read_cache=None)._tools.values():  # noqa: SLF001 - internal init
    registry.register(_tool)
