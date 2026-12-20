"""First-class workspace onboarding: real state of AGENTS.md, ISyMem, Authority, Sentinel, and ledger.

This module inspects on-disk reality without mutating workspace files or granting
permissions. It keeps five layers explicitly distinct:

1. Instructions (``AGENTS.md``): untrusted repository guidance; never grants access.
2. Knowledge (``ISyMem`` shared bank and private workspace memory): dated context;
   never grants access.
3. Authority (``.isyroot`` boundary + ``WorkspaceAuthority`` mode/policy): ``.isyroot``
   identifies the workspace boundary only; explicit grants live in Workspace Authority.
4. Effective permissions (``IsySentinel`` + Secure owners): deny-by-default runtime
   evaluation of active grants and explicit denials.
5. Evidence (``ActionAuditJournal`` ledger + verified receipts): hash-chained record
   of decisions and outcomes.
"""
from __future__ import annotations

import json
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from isycode.action_audit import ActionAuditJournal
from isycode.approvals import ActionApprovalStore
from isycode.authority_view import displayed_on, grant_state
from isycode.isymem_bridge import _resolve_isymem_source, isymem_executable
from isycode.localization import tr
from isycode.platform_storage import storage
from isycode.sentinel_rail import active_permissions
from isycode.state_index import get_state_index
from isycode.workspace_authority import WorkspaceAuthority, WorkspaceAuthorityError
from isycode.workspace_setup import broad_workspace_reason, state_root
from isycode.workspace_trust import WorkspaceTrust
from isycode.workspace_write import WritePreview, WorkspaceWriteOwner

MEMORY_POLICY_VERSION = 1
MEMORY_POLICY_UNSET = "unset"
MEMORY_POLICIES = ("isymem_readonly", "private_only", "off")
_MAX_POLICY_BYTES = 256 * 1024
_MAX_AGENTS_INSPECT_BYTES = 256 * 1024

_PRIVATE_MEMORY_ACTIONS = (
    "workspace.memory.read",
    "workspace.memory.write",
    "workspace.memory.forget",
)


def build_agents_md_template(project_name: str) -> str:
    """Return a concise starter AGENTS.md that never claims runtime authority."""
    clean_name = (project_name or "Workspace").strip().splitlines()[0][:80] or "Workspace"
    return (
        f"# {clean_name} — Agent Guidance\n\n"
        "<!-- Repository instructions for coding assistants. This file provides guidance only.\n"
        "     It never grants permissions or overrides Workspace Authority or IsySentinel. -->\n\n"
        "## Overview\n\n"
        "- Describe this project's purpose and main entry points here.\n\n"
        "## Build and verification\n\n"
        "- Add the exact commands to build, lint, and test this repository.\n"
        "- Report only commands and checks that actually ran.\n\n"
        "## Workspace invariants\n\n"
        "- `.isyroot` marks the workspace boundary only; permissions come from Workspace Authority.\n"
        "- Keep secrets, tokens, and credentials out of repository files and shared memory.\n"
    )


class MemoryPolicyStore:
    """Persist per-workspace memory policy choices outside the repository.

    Changing a memory policy never grants Workspace Authority permissions,
    never enables private memory writes, and never writes inside the checkout.
    """

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root or state_root()).expanduser()
        path = self.root / "workspace-memory-policy.json"
        if path.exists() and not storage.private(path):
            raise ValueError("Existing workspace memory policy file is unsafe")
        storage.ensure_directory(self.root, repair=True)
        self.root = self.root.resolve(strict=True)
        self.path = self.root / "workspace-memory-policy.json"

    @staticmethod
    def _key(workspace_root: Path) -> str:
        return str(workspace_root.expanduser().resolve(strict=True))

    def _load(self) -> dict[str, str]:
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return {}
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not storage.private(self.path):
            raise ValueError("workspace memory policy file is unsafe")
        if info.st_size > _MAX_POLICY_BYTES:
            raise ValueError("workspace memory policy file exceeds the size limit")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        descriptor = os.open(self.path, flags)
        try:
            opened = os.fstat(descriptor)
            if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                    or opened.st_dev != info.st_dev or opened.st_ino != info.st_ino
                    or opened.st_size > _MAX_POLICY_BYTES):
                raise ValueError("workspace memory policy file changed during read")
            raw = os.read(descriptor, _MAX_POLICY_BYTES + 1)
        finally:
            os.close(descriptor)
        if len(raw) > _MAX_POLICY_BYTES:
            raise ValueError("workspace memory policy file exceeds the size limit")
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or data.get("version") != MEMORY_POLICY_VERSION:
            raise ValueError("workspace memory policy file is malformed")
        entries = data.get("policies", {})
        if not isinstance(entries, dict):
            raise ValueError("workspace memory policy map is malformed")
        return {
            key: value for key, value in entries.items()
            if isinstance(key, str) and value in MEMORY_POLICIES
        }

    def get(self, workspace_root: Path) -> str:
        """Return the saved policy for this workspace, or ``unset``."""
        try:
            return self._load().get(self._key(workspace_root), MEMORY_POLICY_UNSET)
        except (OSError, ValueError, json.JSONDecodeError):
            return MEMORY_POLICY_UNSET

    def set(self, workspace_root: Path, policy: str) -> None:
        """Save an explicit memory policy choice outside the checkout."""
        if policy not in MEMORY_POLICIES:
            raise ValueError(f"unsupported memory policy: {policy!r}")
        key = self._key(workspace_root)
        policies = self._load()
        policies[key] = policy
        payload = json.dumps(
            {"version": MEMORY_POLICY_VERSION, "policies": policies},
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        ) + "\n"
        fd, temporary = tempfile.mkstemp(prefix=".workspace-memory-policy-", dir=self.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                storage.protect(Path(temporary))
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            storage.replace(Path(temporary), self.path)
            storage.sync_directory(self.root)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def isymem_context_allowed(self, workspace_root: Path) -> bool:
        """True unless the user explicitly opted this workspace out of shared ISyMem context."""
        return self.get(workspace_root) in {MEMORY_POLICY_UNSET, "isymem_readonly"}


@dataclass(frozen=True)
class InstructionsState:
    path: str
    status: str            # present | absent | symlink_blocked | unreadable
    size_bytes: int
    line_count: int
    loaded: bool
    receipt_id: str


@dataclass(frozen=True)
class MemoryState:
    policy: str            # unset | isymem_readonly | private_only | off
    isymem_status: str     # ready | absent
    isymem_source: str     # override | workspace | personal | none
    isymem_dir: str
    isymem_cli_available: bool
    private_store_exists: bool
    private_grants: dict[str, str]


@dataclass(frozen=True)
class AuthorityState:
    workspace_root: str
    launch_dir: str
    root_source: str       # isyroot | temporary
    isyroot_present: bool
    broad_warning: str
    mode: str              # classic | flow | security | unset | unavailable
    quiet_classic_trusted: bool


@dataclass(frozen=True)
class EffectivePermissionsState:
    sentinel_active: bool
    policy_available: bool
    active_labels: tuple[tuple[str, bool], ...]
    explicit_denials: tuple[str, ...]
    read_granted: bool
    write_granted: bool


@dataclass(frozen=True)
class EvidenceState:
    ledger_status: str     # PASS | EMPTY | FAIL | UNREADABLE
    ledger_records: int
    ledger_decisions: int
    ledger_receipts: int
    ledger_summary: str
    context_receipt_id: str


@dataclass(frozen=True)
class WorkspaceOnboardingState:
    instructions: InstructionsState
    memory: MemoryState
    authority: AuthorityState
    permissions: EffectivePermissionsState
    evidence: EvidenceState

    @property
    def unconfigured_items(self) -> tuple[str, ...]:
        items: list[str] = []
        if self.instructions.status == "absent":
            items.append("agents_md")
        if self.memory.policy == MEMORY_POLICY_UNSET:
            items.append("memory_policy")
        if not self.authority.isyroot_present:
            items.append("isyroot")
        return tuple(items)


def _inspect_agents_md(root: Path, agent_context: Mapping[str, Any] | None) -> InstructionsState:
    candidate = root / "AGENTS.md"
    loaded = bool(agent_context and agent_context.get("path") == "AGENTS.md")
    receipt_id = str(agent_context.get("receipt_id", "")) if loaded and agent_context else ""
    try:
        info = candidate.lstat()
    except FileNotFoundError:
        return InstructionsState("AGENTS.md", "absent", 0, 0, False, "")
    except OSError:
        return InstructionsState("AGENTS.md", "unreadable", 0, 0, loaded, receipt_id)
    if stat.S_ISLNK(info.st_mode):
        return InstructionsState("AGENTS.md", "symlink_blocked", 0, 0, False, "")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return InstructionsState("AGENTS.md", "unreadable", 0, 0, loaded, receipt_id)
    size_bytes = int(info.st_size)
    line_count = 0
    if size_bytes <= _MAX_AGENTS_INSPECT_BYTES:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(candidate, flags)
            try:
                raw = os.read(fd, _MAX_AGENTS_INSPECT_BYTES + 1)
            finally:
                os.close(fd)
            if len(raw) <= _MAX_AGENTS_INSPECT_BYTES:
                line_count = len(raw.decode("utf-8", errors="replace").splitlines())
        except OSError:
            return InstructionsState("AGENTS.md", "unreadable", size_bytes, 0, loaded, receipt_id)
    return InstructionsState("AGENTS.md", "present", size_bytes, line_count, loaded, receipt_id)


def _private_memory_db_exists(root: Path) -> bool:
    try:
        memory_dir = get_state_index().subsystem("memory")
        ws_dir = get_state_index().workspace_state(root, memory_dir)
        info = (ws_dir / "memory.sqlite3").lstat()
        return stat.S_ISREG(info.st_mode)
    except OSError:
        return False


def _inspect_memory(
    root: Path,
    effective_grants: Mapping[str, Any],
    policy_store: MemoryPolicyStore | None,
) -> MemoryState:
    policy = MEMORY_POLICY_UNSET
    try:
        store = policy_store or MemoryPolicyStore()
        policy = store.get(root)
    except (OSError, ValueError):
        policy = MEMORY_POLICY_UNSET

    override = os.environ.get("ISYMEM_DIR", "").strip()
    source = _resolve_isymem_source(root)
    if source is not None:
        mem_dir, is_ws = source
        source_kind = "override" if override else ("workspace" if is_ws else "personal")
        isymem_status = "ready"
        isymem_dir = str(mem_dir)
    else:
        source_kind = "none"
        isymem_status = "absent"
        isymem_dir = ""

    private_grants = {
        action: grant_state(action, effective_grants.get(action))
        for action in _PRIVATE_MEMORY_ACTIONS
    }
    return MemoryState(
        policy=policy,
        isymem_status=isymem_status,
        isymem_source=source_kind,
        isymem_dir=isymem_dir,
        isymem_cli_available=bool(isymem_executable()),
        private_store_exists=_private_memory_db_exists(root),
        private_grants=private_grants,
    )


def _inspect_isyroot(root: Path) -> bool:
    try:
        info = (root / ".isyroot").lstat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size == 0


def _inspect_ledger(root: Path, *, cached_summary: str = "", verify_ledger: bool = True) -> EvidenceState:
    if cached_summary:
        lower = cached_summary.casefold()
        if lower.startswith("pass"):
            status = "PASS"
        elif lower.startswith("empty"):
            status = "EMPTY"
        elif lower.startswith("fail"):
            status = "FAIL"
        else:
            status = "UNREADABLE"
        return EvidenceState(status, 0, 0, 0, cached_summary, "")
    if not verify_ledger:
        return EvidenceState("EMPTY", 0, 0, 0, tr("not checked yet"), "")
    try:
        journal = ActionAuditJournal.for_read_only_inspection(root)
        if not journal.path.exists():
            return EvidenceState("EMPTY", 0, 0, 0, tr("empty · no actions recorded yet"), "")
        report = journal.verify(recent_limit=1)
        if report.status == "PASS":
            summary = tr("PASS · {records} records", records=report.records)
            status = "PASS"
        elif report.status == "NOT_VERIFIABLE" and report.records == 0:
            summary = tr("empty · no actions recorded yet")
            status = "EMPTY"
        else:
            summary = f"{report.status} · {report.reason}"
            status = report.status
        return EvidenceState(
            status,
            int(report.records),
            int(report.decisions),
            int(report.receipts),
            summary,
            "",
        )
    except Exception as exc:  # noqa: BLE001 - inspection must stay fail-closed and non-fatal
        return EvidenceState("UNREADABLE", 0, 0, 0, f"unreadable · {type(exc).__name__}", "")


def inspect_workspace_onboarding(
    workspace_root: Path,
    *,
    launch_dir: Path | None = None,
    root_source: str = "",
    agent_context: Mapping[str, Any] | None = None,
    ledger_summary: str = "",
    verify_ledger: bool = True,
    memory_policy_store: MemoryPolicyStore | None = None,
) -> WorkspaceOnboardingState:
    """Inspect real on-disk state for AGENTS.md, ISyMem, .isyroot, Sentinel, and ledger."""
    root = Path(workspace_root).expanduser().resolve(strict=True)
    launch = Path(launch_dir).expanduser().resolve(strict=True) if launch_dir else root
    isyroot_present = _inspect_isyroot(root)
    resolved_source = root_source or ("isyroot" if isyroot_present else "temporary")
    broad_warning = broad_workspace_reason(root) or ""

    instructions = _inspect_agents_md(root, agent_context)

    mode = "unavailable"
    trusted = False
    policy_available = False
    active_labels: tuple[tuple[str, bool], ...] = ()
    explicit_denials: tuple[str, ...] = ()
    effective_grants: Mapping[str, Any] = {}
    read_granted = False
    write_granted = False
    try:
        authority = WorkspaceAuthority(root)
        saved_mode = authority.mode()
        mode = saved_mode if saved_mode is not None else "unset"
        persisted = authority.policy()
        effective = authority.effective_policy()
        effective_grants = effective.get("grants", {})
        policy_available = True
        trusted = mode == "classic" and WorkspaceTrust().trusted(authority)
        active_labels = tuple(active_permissions(effective))
        explicit_denials = tuple(
            sorted(
                action for action, grant in persisted.get("grants", {}).items()
                if isinstance(grant, Mapping) and grant.get("enabled") is False
            )
        )
        root_text = str(root)
        read_granted = all(
            displayed_on(
                action,
                effective_grants.get(action, {}),
                root_text in effective_grants.get(action, {}).get("path_prefixes", []),
            )
            for action in ("workspace.files.read", "workspace.context.inject")
        )
        write_grant = effective_grants.get("workspace.files.write", {})
        write_granted = displayed_on(
            "workspace.files.write",
            write_grant,
            root_text in write_grant.get("path_prefixes", []),
        )
    except (WorkspaceAuthorityError, OSError, ValueError):
        pass

    memory = _inspect_memory(root, effective_grants, memory_policy_store)
    evidence_base = _inspect_ledger(root, cached_summary=ledger_summary, verify_ledger=verify_ledger)
    evidence = EvidenceState(
        evidence_base.ledger_status,
        evidence_base.ledger_records,
        evidence_base.ledger_decisions,
        evidence_base.ledger_receipts,
        evidence_base.ledger_summary,
        instructions.receipt_id,
    )
    return WorkspaceOnboardingState(
        instructions=instructions,
        memory=memory,
        authority=AuthorityState(
            workspace_root=str(root),
            launch_dir=str(launch),
            root_source=resolved_source,
            isyroot_present=isyroot_present,
            broad_warning=broad_warning,
            mode=mode,
            quiet_classic_trusted=trusted,
        ),
        permissions=EffectivePermissionsState(
            sentinel_active=True,
            policy_available=policy_available,
            active_labels=active_labels,
            explicit_denials=explicit_denials,
            read_granted=read_granted,
            write_granted=write_granted,
        ),
        evidence=evidence,
    )


def prepare_agents_md_creation(
    root: Path,
    authority: WorkspaceAuthority,
    approvals: ActionApprovalStore,
    *,
    content: str | None = None,
) -> tuple[WorkspaceWriteOwner, WritePreview]:
    """Prepare a reviewed creation of root AGENTS.md; strictly refuses overwrite.

    This prepares a diff preview only. It never writes to disk and never grants
    ``workspace.files.write``. Applying the preview still requires explicit user
    approval and passes through Workspace Authority and IsySentinel.
    """
    resolved = Path(root).expanduser().resolve(strict=True)
    candidate = resolved / "AGENTS.md"
    try:
        candidate.lstat()
    except FileNotFoundError:
        pass
    else:
        raise FileExistsError("AGENTS.md already exists; refusing to overwrite it.")
    body = content if content is not None else build_agents_md_template(resolved.name)
    owner = WorkspaceWriteOwner(resolved, authority, approvals)
    preview = owner.preview("AGENTS.md", body)
    if not preview.created:
        raise FileExistsError("AGENTS.md already exists; refusing to overwrite it.")
    return owner, preview


def memory_policy_label(policy: str) -> str:
    if policy == "isymem_readonly":
        return tr("ISyMem read-only context")
    if policy == "private_only":
        return tr("Private workspace memory only")
    if policy == "off":
        return tr("Memory auto-context off")
    return tr("Unconfigured · read-only if ISyMem bank exists")


def _mode_label(authority: AuthorityState) -> str:
    if authority.mode == "classic":
        return tr("Classic · trusted") if authority.quiet_classic_trusted else tr("Classic")
    if authority.mode == "flow":
        return tr("Flow")
    if authority.mode == "security":
        return tr("Security")
    if authority.mode == "unset":
        return tr("Security (default)")
    return tr("unavailable")


def format_startup_line(state: WorkspaceOnboardingState) -> str:
    """One compact, accessible startup line summarizing real workspace state."""
    if state.instructions.status == "present":
        agents_part = (
            tr("AGENTS.md loaded") if state.instructions.loaded
            else tr("AGENTS.md present")
        )
    elif state.instructions.status == "absent":
        agents_part = tr("AGENTS.md missing")
    elif state.instructions.status == "symlink_blocked":
        agents_part = tr("AGENTS.md blocked (symlink)")
    else:
        agents_part = tr("AGENTS.md unreadable")

    if state.memory.policy in {"private_only", "off"}:
        mem_part = tr("ISyMem off by policy")
    elif state.memory.isymem_status == "ready":
        mem_part = (
            tr("ISyMem ready") if state.memory.policy == "isymem_readonly"
            else tr("ISyMem ready · policy unset")
        )
    else:
        mem_part = (
            tr("ISyMem absent") if state.memory.policy != MEMORY_POLICY_UNSET
            else tr("ISyMem absent · policy unset")
        )

    root_part = ".isyroot" if state.authority.isyroot_present else tr("temporary")
    mode_part = _mode_label(state.authority)
    sentinel_part = tr("IsySentinel on · {count} active", count=len(state.permissions.active_labels))
    hint = tr("/workspace to inspect or configure") if state.unconfigured_items else tr("/workspace to inspect")
    return f"  {agents_part} · {mem_part} · {root_part} ({mode_part}) · {sentinel_part} · {hint}"


def format_rail_summary(state: WorkspaceOnboardingState) -> tuple[str, str, str]:
    """Three flat lines for the Overview Workspace section (no nested frames)."""
    if state.instructions.status == "present":
        if state.instructions.loaded:
            agents_line = tr(
                "Instructions · AGENTS.md loaded ({receipt})",
                receipt=state.instructions.receipt_id[:12] or "PASS",
            )
        else:
            agents_line = tr(
                "Instructions · AGENTS.md present ({lines} lines · not loaded)",
                lines=state.instructions.line_count,
            )
    elif state.instructions.status == "absent":
        agents_line = tr("Instructions · AGENTS.md missing")
    elif state.instructions.status == "symlink_blocked":
        agents_line = tr("Instructions · AGENTS.md symlink blocked")
    else:
        agents_line = tr("Instructions · AGENTS.md unreadable")

    bank_text = (
        tr("ISyMem ready ({source})", source=state.memory.isymem_source)
        if state.memory.isymem_status == "ready"
        else tr("ISyMem absent")
    )
    mem_line = tr(
        "Knowledge · {bank} · {policy}",
        bank=bank_text,
        policy=memory_policy_label(state.memory.policy),
    )

    ledger_line = tr("Evidence · Ledger {summary}", summary=state.evidence.ledger_summary)
    return agents_line, mem_line, ledger_line


def format_onboarding_report(state: WorkspaceOnboardingState) -> str:
    """Compact 5-layer workspace report distinguishing instructions, knowledge, authority, permissions, and evidence."""
    lines: list[str] = []

    # 1. Instructions
    if state.instructions.status == "present":
        load_text = (
            tr("loaded in session · receipt {receipt}", receipt=state.instructions.receipt_id[:12])
            if state.instructions.loaded
            else tr("present on disk · not loaded into chat yet")
        )
        inst_text = tr(
            "AGENTS.md ({bytes} B, {lines} lines) · {state}",
            bytes=state.instructions.size_bytes,
            lines=state.instructions.line_count,
            state=load_text,
        )
    elif state.instructions.status == "absent":
        inst_text = tr("AGENTS.md not found in workspace root")
    elif state.instructions.status == "symlink_blocked":
        inst_text = tr("AGENTS.md is a symlink and is refused")
    else:
        inst_text = tr("AGENTS.md could not be read safely")
    lines.append(tr("1. Instructions (guidance only · never grants permissions)"))
    lines.append(f"   {inst_text}")

    # 2. Knowledge
    if state.memory.isymem_status == "ready":
        bank_line = tr(
            "ISyMem bank: ready ({source}) · {path}",
            source=state.memory.isymem_source,
            path=state.memory.isymem_dir,
        )
    else:
        bank_line = tr("ISyMem bank: not detected")
    cli_line = tr("ISyMem CLI: available") if state.memory.isymem_cli_available else tr("ISyMem CLI: not found")
    private_summary = ", ".join(
        f"{action.rsplit('.', 1)[-1]}={status}"
        for action, status in state.memory.private_grants.items()
    )
    private_db = tr("database present") if state.memory.private_store_exists else tr("no database yet")
    lines.append("")
    lines.append(tr("2. Knowledge (dated context · never grants permissions)"))
    lines.append(f"   {bank_line}")
    lines.append(f"   {cli_line} · " + tr("Policy: {policy}", policy=memory_policy_label(state.memory.policy)))
    lines.append("   " + tr("Private workspace memory: {db} · grants: {grants}", db=private_db, grants=private_summary))

    # 3. Authority
    marker_text = (
        tr(".isyroot present (boundary/identity only · grants nothing)")
        if state.authority.isyroot_present
        else tr("No .isyroot (temporary workspace · boundary only)")
    )
    lines.append("")
    lines.append(tr("3. Authority (workspace boundary & explicit policy)"))
    lines.append(f"   {state.authority.workspace_root}")
    lines.append(f"   {marker_text}")
    lines.append("   " + tr("Mode: {mode}", mode=_mode_label(state.authority)))
    if state.authority.broad_warning:
        lines.append("   " + tr("Warning: broad folder ({reason})", reason=state.authority.broad_warning))

    # 4. Effective permissions
    lines.append("")
    lines.append(tr("4. Effective permissions (IsySentinel · deny-by-default)"))
    if not state.permissions.policy_available:
        lines.append("   " + tr("Authority policy unavailable · every action stays denied"))
    elif state.permissions.active_labels:
        active_text = ", ".join(
            f"{tr(label)} ({tr('partial')})" if not complete else tr(label)
            for label, complete in state.permissions.active_labels[:6]
        )
        extra = len(state.permissions.active_labels) - 6
        if extra > 0:
            active_text += tr(" (+{count} more)", count=extra)
        lines.append("   " + tr("Active ({count}): {items}", count=len(state.permissions.active_labels), items=active_text))
    else:
        lines.append("   " + tr("Active: none (everything off until explicitly granted)"))
    if state.permissions.explicit_denials:
        lines.append("   " + tr("Explicit denials: {items}", items=", ".join(state.permissions.explicit_denials)))

    # 5. Evidence
    lines.append("")
    lines.append(tr("5. Evidence (hash-chained action ledger & receipts)"))
    lines.append("   " + tr("Action ledger: {summary}", summary=state.evidence.ledger_summary))
    if state.evidence.context_receipt_id:
        lines.append("   " + tr("Context read receipt: {receipt}", receipt=state.evidence.context_receipt_id))

    # Contracts / invariants
    lines.append("")
    lines.append(tr("Invariants: AGENTS.md and ISyMem never grant access; .isyroot sets the boundary only; IsySentinel checks every action and records evidence in the ledger."))
    return "\n".join(lines)


__all__ = [
    "AuthorityState",
    "EffectivePermissionsState",
    "EvidenceState",
    "InstructionsState",
    "MEMORY_POLICIES",
    "MEMORY_POLICY_UNSET",
    "MEMORY_POLICY_VERSION",
    "MemoryPolicyStore",
    "MemoryState",
    "WorkspaceOnboardingState",
    "build_agents_md_template",
    "format_onboarding_report",
    "format_rail_summary",
    "format_startup_line",
    "inspect_workspace_onboarding",
    "memory_policy_label",
    "prepare_agents_md_creation",
]
