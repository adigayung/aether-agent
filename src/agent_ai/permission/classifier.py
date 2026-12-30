"""ActionClassifier: klasifikasi action/tool -> ActionClass (#54).

Deterministik, provider-agnostic. Klasifikasi TIDAK mengubah ToolRegistry dan
TIDAK mengeksekusi apa pun. Ia hanya memetakan nama action/tool (dan argumen
bila perlu) ke ActionClass.

Sumber klasifikasi:
    - Peta nama tool bawaan (read-only / write / delete-move / command /
      project-map).
    - Heuristik nama action untuk tool kustom (mis. mengandung "delete"/"move").
    - Argumen (mis. action "run_command" -> COMMAND_EXECUTION).

Bila tidak dapat diklasifikasi -> ActionClass.UNKNOWN (default aman).
"""

from __future__ import annotations

from typing import Dict, Optional

from agent_ai.permission.models import ActionClass

#: Tool read-only bawaan (lihat tools/filesystem.py).
_READ_ONLY_TOOLS = frozenset({
    "list_files",
    "read_file",
    "search_code",
})

#: Tool tulis workspace bawaan (lihat tools/workspace.py).
_WORKSPACE_WRITE_TOOLS = frozenset({
    "write_file",
    "edit_file",
})

#: Tool hapus/pindah bawaan (lihat tools/workspace.py).
_DELETE_MOVE_TOOLS = frozenset({
    "delete_file",
    "move_file",
})

#: Tool command/terminal bawaan (lihat tools/terminal.py).
_COMMAND_TOOLS = frozenset({
    "run_command",
})

#: Tool Project Map read-only (lihat tools/project_map.py): navigasi codebase
#: (atlas) + relationship graph (rig) + status map. Tidak mengubah apa pun.
_PROJECT_MAP_READ_TOOLS = frozenset({
    "atlas_query",
    "rig_query",
    "project_map_status",
})

#: Tool "aktivasi" yang TIDAK mengubah file apa pun: hanya menyalakan state
#: per-task di memori proses (mis. ``enable_tool_group`` -> mengaktifkan grup
#: tool Extension untuk task berjalan, lihat tools/tool_groups.py). Tidak ada
#: tulis/hapus file, tidak ada command, tidak ada network -> aman seperti tool
#: baca, sehingga tidak boleh memicu prompt approval (sebelumnya jatuh ke
#: ActionClass.UNKNOWN -> require_approval).
_SAFE_ACTIVATION_TOOLS = frozenset({
    "enable_tool_group",
})

#: Tool review read-only (lihat tools/review.py): hanya membaca perubahan /
#: diff (git diff / diff internal), tanpa menulis apa pun.
_REVIEW_READ_TOOLS = frozenset({
    "review_changes",
    "diff_file",
})

#: Tool Project Map yang MENULIS file map di dalam project
#: (`<root>/.aether/map/*.json`) lewat engine Atlas/RIG (lihat
#: tools/project_map.py + projects/project_map.py). Hanya Agent yang punya.
_PROJECT_MAP_WRITE_TOOLS = frozenset({
    "refresh_project_map",
})

#: Tool Skill System (Task 04): catalog + progressive loading — READ-ONLY,
#: dipakai Agent & Consultant via SATU SkillStore yang sama (thin adapter
#: di `tools/skills.py`). Tidak ada heuristic / auto-selector.
_SKILL_READ_TOOLS = frozenset({
    "skill_catalog",
    "load_skill",
    "load_skill_reference",
    "load_reference",
})

#: Tool Skill lifecycle (Task 05): mutasi persistent via SkillStore existing.
#: Hanya tersedia pada Agent; Consultant tetap read-only.
#: create_skill / update_skill -> WORKSPACE_WRITE, delete_skill -> DELETE_MOVE
#: (sejajar dengan write_file/edit_file vs delete_file).
_SKILL_LIFECYCLE_WRITE_TOOLS = frozenset({
    "create_skill",
    "update_skill",
})

_SKILL_LIFECYCLE_DELETE_TOOLS = frozenset({
    "delete_skill",
})

#: Kata kunci nama action untuk heuristik tool kustom.
_DELETE_MOVE_KEYWORDS = ("delete", "remove", "move", "rename", "unlink", "rmdir")
_WRITE_KEYWORDS = ("write", "edit", "create", "append", "patch", "save")
_READ_KEYWORDS = ("read", "list", "search", "get", "find", "view", "show", "grep")
_COMMAND_KEYWORDS = ("command", "exec", "shell", "terminal", "run", "spawn")
_NETWORK_KEYWORDS = ("http", "fetch", "request", "download", "upload", "network", "web", "curl")


class ActionClassifier:
    """Klasifikasi action/tool menjadi ActionClass (deterministik)."""

    def classify(
        self,
        action: str,
        arguments: Optional[Dict] = None,
    ) -> ActionClass:
        """Klasifikasi sebuah action/tool.

        Args:
            action: nama action/tool.
            arguments: argumen action (opsional; dipakai untuk heuristik).

        Returns:
            ActionClass (UNKNOWN bila tidak dapat diklasifikasi).
        """
        name = (action or "").strip().lower()
        if not name:
            return ActionClass.UNKNOWN

        # 1) Peta tool bawaan (paling akurat).
        if name in _READ_ONLY_TOOLS:
            return ActionClass.READ_ONLY
        if name in _WORKSPACE_WRITE_TOOLS:
            return ActionClass.WORKSPACE_WRITE
        if name in _DELETE_MOVE_TOOLS:
            return ActionClass.DELETE_MOVE
        if name in _COMMAND_TOOLS:
            return ActionClass.COMMAND_EXECUTION
        if name in _PROJECT_MAP_READ_TOOLS:
            return ActionClass.READ_ONLY
        if name in _SAFE_ACTIVATION_TOOLS:
            return ActionClass.READ_ONLY
        if name in _REVIEW_READ_TOOLS:
            return ActionClass.READ_ONLY
        if name in _PROJECT_MAP_WRITE_TOOLS:
            return ActionClass.WORKSPACE_WRITE
        if name in _SKILL_READ_TOOLS:
            return ActionClass.READ_ONLY
        if name in _SKILL_LIFECYCLE_WRITE_TOOLS:
            return ActionClass.WORKSPACE_WRITE
        if name in _SKILL_LIFECYCLE_DELETE_TOOLS:
            return ActionClass.DELETE_MOVE

        # 2) Heuristik nama action (untuk tool kustom).
        #    Urutan penting: delete/move diperiksa sebelum write/read.
        if any(k in name for k in _DELETE_MOVE_KEYWORDS):
            return ActionClass.DELETE_MOVE
        if any(k in name for k in _COMMAND_KEYWORDS):
            return ActionClass.COMMAND_EXECUTION
        if any(k in name for k in _NETWORK_KEYWORDS):
            return ActionClass.EXTERNAL_NETWORK
        if any(k in name for k in _WRITE_KEYWORDS):
            return ActionClass.WORKSPACE_WRITE
        if any(k in name for k in _READ_KEYWORDS):
            return ActionClass.READ_ONLY

        # 3) Tidak terklasifikasi -> UNKNOWN (default aman).
        return ActionClass.UNKNOWN
