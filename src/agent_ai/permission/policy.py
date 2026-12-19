"""PermissionPolicy: memutuskan apakah action/tool boleh dijalankan (#54).

Provider-agnostic, deterministik. Policy TIDAK mengeksekusi apa pun; ia hanya
memutuskan (allow / deny / require_approval) berdasarkan ActionClass dan
PermissionConfig.

Prinsip:
    - Default aman & backward-compatible: bila policy tidak diaktifkan
      (config.enabled=False), semua action diizinkan (perilaku existing).
    - Klasifikasi action memakai ActionClassifier (tidak mengubah ToolRegistry).
    - Keputusan dapat dipakai executor/runtime sebelum eksekusi tool.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from agent_ai.permission.classifier import ActionClassifier
from agent_ai.permission.matrix import (
    PermissionMatrix,
    resolve_matrix_action,
    resolve_scope,
)
from agent_ai.permission.models import (
    ActionClass,
    ActionScope,
    PermissionConfig,
    PermissionDecision,
    PermissionRequest,
    PolicyMode,
)


def _default_approval_exempt_resolver(
    action: str, arguments: Optional[Dict[str, Any]] = None
) -> bool:
    """Resolver default: apakah ``action`` dikecualikan dari prompt approval.

    Membaca SETTING GLOBAL YANG SUDAH ADA (`data/settings.json` ->
    `tool_approval.exempt_extensions`) lewat loader existing
    (`agent_ai.config.settings.tool_approval_config`). Daftar berisi id
    Extension (mis. ``blender.coder``), sehingga SEMUA tool Extension tersebut
    — termasuk yang ditambahkan nanti — ikut dikenali (pencocokan namespace).

    Khusus tool ``enable_tool_group``: pengecualian diberikan bila grup yang
    diminta (argumen ``group``) milik Extension yang dikecualikan, mis.
    ``group="blender"`` untuk Extension ``blender.coder``. Grup lain (mis.
    ``unity``/``playwright``) TIDAK ikut dikecualikan.

    Import dilakukan lazy agar layer permission tetap ringan & bebas
    import-cycle. Kegagalan apa pun -> False (tidak pernah memaksa ALLOW).
    """
    try:
        from agent_ai.config.settings import tool_approval_config

        cfg = tool_approval_config()
        if cfg.is_exempt(action):
            return True
        if str(action or "").strip().lower() != "enable_tool_group":
            return False
        raw = (arguments or {}).get("group")
        if isinstance(raw, (list, tuple)):
            groups = [str(item) for item in raw]
        elif raw is None:
            groups = []
        else:
            groups = [str(raw)]
        groups = [item.strip() for item in groups if str(item).strip()]
        if not groups:
            return False
        return all(cfg.is_exempt_group(group) for group in groups)
    except Exception:  # noqa: BLE001 - resolver tidak boleh membuat evaluasi crash
        return False


def _default_extension_tool_resolver(action: str) -> bool:
    """Resolver default: apakah ``action`` adalah tool Extension ENABLED.

    Memakai mekanisme registrasi Extension yang SUDAH ADA — keanggotaan registry
    tool Extension bersama (``agent_ai.tools.registry.is_extension_tool``) —
    BUKAN daftar nama Extension (mis. "playwright"). Import dilakukan lazily agar
    Permission Policy Layer tetap ringan, bebas import-cycle, dan tidak menambah
    dependency keras ke layer tool. Kegagalan apa pun -> False (pakai policy
    normal; aman, tidak pernah memaksa ALLOW).
    """
    try:
        from agent_ai.tools.registry import is_extension_tool

        return bool(is_extension_tool(action))
    except Exception:  # noqa: BLE001 - resolver tidak boleh membuat evaluasi crash
        return False


class PermissionPolicy:
    """Memutuskan apakah sebuah action/tool boleh dijalankan.

    Args:
        config: PermissionConfig (policy default per ActionClass). Default:
            PermissionConfig() (semua diizinkan kecuali UNKNOWN -> require_approval).
        classifier: ActionClassifier opsional (default: ActionClassifier()).
        extension_tool_resolver: callable opsional ``(action: str) -> bool`` yang
            menentukan apakah sebuah action adalah tool dari Extension yang
            ENABLED. Tool Extension yang enabled SELALU diizinkan (ALLOW) tanpa
            approval, terlepas dari PermissionConfig — karena Extension hanya
            bisa mengaktifkan tool-nya bila user ENABLE extension tersebut
            (mekanisme registrasi Extension existing). Default: resolver yang
            membaca registry tool Extension bersama (generik untuk SEMUA
            Extension, bukan logic khusus Extension tertentu).
        matrix: Project Permission Matrix opsional (aksi x inside/outside).
            Bila diberikan, matrix MENJADI sumber keputusan untuk aksi yang
            tercakup matrix (read/modify/delete/move file + terminal
            read/mutating); action lain (network/unknown) tetap memakai
            PermissionConfig. Bila None, perilaku existing tidak berubah.
        approval_exempt_resolver: callable opsional ``(action, arguments) ->
            bool`` yang menentukan apakah action TIDAK perlu prompt approval
            karena Extension-nya dikecualikan di setting global
            (`data/settings.json` -> `tool_approval.exempt_extensions`).
            Hanya melonggarkan langkah APPROVAL (ASK -> ALLOW): DENY tidak
            pernah dilonggarkan, dan guard workspace/path di dalam tool tetap
            berjalan. Default: resolver yang membaca setting global existing.

    Catatan precedence:
        - Tool Extension enabled -> ALLOW (tidak berubah).
        - ``config.enabled`` False -> ALLOW (tidak berubah).
        - ``request.project_matrix`` (project-local) MENANG atas ``self.matrix``
          (global), sehingga policy project selalu berlaku untuk project itu.
    """

    def __init__(
        self,
        config: Optional[PermissionConfig] = None,
        classifier: Optional[ActionClassifier] = None,
        extension_tool_resolver: Optional[Callable[[str], bool]] = None,
        matrix: Optional[PermissionMatrix] = None,
        approval_exempt_resolver: Optional[Callable[[str, Optional[Dict[str, Any]]], bool]] = None,
    ) -> None:
        self.config = config or PermissionConfig()
        self.classifier = classifier or ActionClassifier()
        self.matrix = matrix
        self.extension_tool_resolver = (
            extension_tool_resolver or _default_extension_tool_resolver
        )
        self.approval_exempt_resolver = (
            approval_exempt_resolver or _default_approval_exempt_resolver
        )

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #
    def is_extension_tool(self, action: str) -> bool:
        """True bila ``action`` adalah tool dari Extension yang ENABLED.

        Memakai resolver yang dikonfigurasi (default: keanggotaan registry tool
        Extension bersama). Aman: kegagalan resolver -> False.
        """
        try:
            return bool(self.extension_tool_resolver(action))
        except Exception:  # noqa: BLE001 - jangan crash saat evaluasi
            return False

    def evaluate(self, request: PermissionRequest) -> PermissionDecision:
        """Evaluasi sebuah PermissionRequest -> PermissionDecision.

        Args:
            request: PermissionRequest (action + arguments + konteks).

        Returns:
            PermissionDecision (allowed/mode/action_class/reason).
        """
        # Klasifikasi action (pakai yang sudah ada bila diberikan).
        action_class = request.action_class or self.classifier.classify(
            request.action, request.arguments
        )

        # Tool Extension ENABLED -> SELALU ALLOW (tanpa approval).
        #
        # Alasan: tool Extension hanya bisa aktif bila user ENABLE extension
        # tersebut (mekanisme registrasi/capability Extension existing); begitu
        # enabled, extension itu trusted. Deteksi memakai KEANGGOTAAN registry
        # tool Extension (bukan nama Extension tertentu) sehingga berlaku
        # GENERIC untuk semua Extension. Tool bawaan AETHER TIDAK terdaftar di
        # registry itu, sehingga tetap mengikuti policy normal di bawah.
        if self.is_extension_tool(request.action):
            return PermissionDecision(
                allowed=True,
                mode=PolicyMode.ALLOW,
                action_class=action_class,
                reason=(
                    f"Tool '{request.action}' berasal dari Extension yang enabled; "
                    "diizinkan otomatis."
                ),
                metadata={"enforced": True, "source": "extension"},
            )

        # Policy tidak aktif -> izinkan (backward compatible).
        if not self.config.enabled:
            return PermissionDecision(
                allowed=True,
                mode=PolicyMode.ALLOW,
                action_class=action_class,
                reason="Permission policy tidak aktif; action diizinkan.",
                metadata={"enforced": False},
            )

        # Project Permission Matrix (aksi x inside/outside): berlaku bila matrix
        # diberikan (project-local menang atas global). Aksi yang tercakup
        # matrix diputuskan oleh matrix; aksi lain (network/unknown) memakai
        # PermissionConfig existing.
        # Setting approval Extension (`tool_approval.exempt_extensions`):
        # HANYA melonggarkan langkah approval (ASK -> ALLOW) untuk tool milik
        # Extension yang dikecualikan. DENY (guard workspace / path terlarang /
        # policy project) TIDAK pernah dilonggarkan.
        def _final(decision: PermissionDecision) -> PermissionDecision:
            return self._apply_approval_exemption(decision, request)

        matrix = request.project_matrix or self.matrix
        if matrix is not None:
            decision = self._decide_with_matrix(
                matrix, action_class, request
            )
            if decision is not None:
                return _final(decision)

        mode = self.config.mode_for(action_class)
        return _final(self._decide(mode, action_class, request))

    def is_allowed(self, request: PermissionRequest) -> bool:
        """True bila action boleh dijalankan (tanpa approval)."""
        return self.evaluate(request).allowed

    # ------------------------------------------------------------------ #
    # Internal
    # ------------------------------------------------------------------ #
    def is_approval_exempt(
        self, action: str, arguments: Optional[Dict[str, Any]] = None
    ) -> bool:
        """True bila ``action`` dikecualikan dari prompt approval (setting global).

        Memakai resolver yang dikonfigurasi (default: membaca
        ``data/settings.json`` -> ``tool_approval.exempt_extensions``). Aman:
        kegagalan resolver -> False (tidak pernah memaksa ALLOW).
        """
        try:
            return bool(self.approval_exempt_resolver(action, arguments))
        except Exception:  # noqa: BLE001 - jangan crash saat evaluasi
            return False

    def _apply_approval_exemption(
        self, decision: PermissionDecision, request: PermissionRequest
    ) -> PermissionDecision:
        """Ubah ASK -> ALLOW untuk tool Extension yang dikecualikan approval.

        Hanya berlaku bila keputusan saat ini ``requires_approval`` (mode ASK).
        DENY (mis. path di luar workspace / policy project) TIDAK diubah, dan
        guard workspace di dalam tool tetap berjalan seperti biasa.
        """
        if not getattr(decision, "requires_approval", False):
            return decision
        if not self.is_approval_exempt(request.action, request.arguments):
            return decision
        decision.allowed = True
        decision.mode = PolicyMode.ALLOW
        decision.requires_approval = False
        decision.reason = (
            f"Action '{request.action}' milik Extension yang dikecualikan "
            "approval di setting global; diizinkan tanpa prompt approval."
        )
        decision.metadata = {
            **decision.metadata,
            "source": "tool_approval_setting",
        }
        return decision

    def _decide_with_matrix(
        self,
        matrix: PermissionMatrix,
        action_class: ActionClass,
        request: PermissionRequest,
    ) -> Optional[PermissionDecision]:
        """Keputusan dari Project Permission Matrix, atau None bila tak tercakup.

        Menentukan aksi matrix (read/modify/delete/move file, terminal
        read/mutating) + scope (inside/outside workspace), lalu membaca mode
        dari matrix. Mengembalikan None bila aksi di luar lingkup matrix
        (mis. network/unknown) sehingga pemanggil memakai policy existing.
        """
        matrix_action = resolve_matrix_action(
            request.action, action_class, request.arguments
        )
        if matrix_action is None:
            return None
        scope = resolve_scope(
            request.action, action_class, request.arguments, request.workspace_root
        )
        mode = matrix.mode_for(matrix_action, scope)
        decision = self._decide(mode, action_class, request)
        decision.matrix_action = matrix_action
        decision.scope = scope
        decision.metadata = {
            **decision.metadata,
            "matrix_action": matrix_action.value,
            "scope": scope.value,
            "source": "matrix",
        }
        return decision

    @staticmethod
    def _decide(
        mode: PolicyMode,
        action_class: ActionClass,
        request: PermissionRequest,
    ) -> PermissionDecision:
        """Bangun PermissionDecision dari mode + action_class."""
        if mode == PolicyMode.ALLOW:
            return PermissionDecision(
                allowed=True,
                mode=mode,
                action_class=action_class,
                reason=f"Action '{request.action}' ({action_class.value}) diizinkan.",
                metadata={"enforced": True},
            )
        if mode == PolicyMode.DENY:
            return PermissionDecision(
                allowed=False,
                mode=mode,
                action_class=action_class,
                reason=f"Action '{request.action}' ({action_class.value}) ditolak oleh policy.",
                metadata={"enforced": True},
            )
        # REQUIRE_APPROVAL: belum ada UI approval -> tidak dijalankan (aman).
        return PermissionDecision(
            allowed=False,
            mode=mode,
            action_class=action_class,
            reason=(
                f"Action '{request.action}' ({action_class.value}) butuh persetujuan "
                "dan belum disetujui."
            ),
            requires_approval=True,
            metadata={"enforced": True},
        )
