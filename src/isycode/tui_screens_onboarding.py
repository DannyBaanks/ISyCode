"""Accessible Dialog screens for workspace onboarding and memory policy."""
from __future__ import annotations

from isycode.localization import tr
from isycode.tui_dialog import Dialog, DialogAction
from isycode.workspace_onboarding import (
    MEMORY_POLICY_UNSET,
    WorkspaceOnboardingState,
    format_onboarding_report,
    memory_policy_label,
)


class WorkspaceOnboardingDialog(Dialog):
    """Inspect real workspace state (AGENTS.md, ISyMem, .isyroot, Sentinel, ledger) and opt-in setup."""

    dialog_title = "Workspace · AGENTS.md, ISyMem & Sentinel"
    dialog_width = "wide"
    dialog_height = "fit"
    dialog_cancel_result = None

    def __init__(self, state: WorkspaceOnboardingState) -> None:
        self.state = state
        super().__init__(id="workspace-onboarding-dialog")

    def dialog_note(self) -> str:
        return format_onboarding_report(self.state)

    def dialog_hint(self) -> str:
        return tr("Tab move · Enter select · Esc close · No permissions change without confirmation.")

    def dialog_actions(self) -> tuple[DialogAction, ...]:
        actions: list[DialogAction] = [
            DialogAction(
                "onboarding-close",
                tr("Close"),
                "default" if self.state.instructions.status == "absent" else "primary",
                focused=True,
            ),
        ]
        if self.state.instructions.status == "absent":
            actions.append(DialogAction("onboarding-create-agents", tr("Create AGENTS.md…"), "primary"))
        elif self.state.instructions.status == "present":
            label = tr("Inspect AGENTS.md") if self.state.instructions.loaded else tr("Load AGENTS.md")
            actions.append(DialogAction("onboarding-load-agents", label))
        actions.append(DialogAction("onboarding-memory-policy", tr("Memory policy…")))
        actions.append(DialogAction("onboarding-permissions", tr("Permissions")))
        return tuple(actions)

    def dismiss_action(self, action_id: str) -> None:
        mapping = {
            "onboarding-create-agents": "create_agents",
            "onboarding-load-agents": "load_agents",
            "onboarding-memory-policy": "memory_policy",
            "onboarding-permissions": "permissions",
        }
        self.dismiss(mapping.get(action_id))


class MemoryPolicyDialog(Dialog):
    """Explicitly configure how this workspace uses shared ISyMem context without granting permissions."""

    dialog_title = "Workspace memory policy"
    dialog_width = "normal"
    dialog_height = "fit"
    dialog_cancel_result = None

    def __init__(self, state: WorkspaceOnboardingState) -> None:
        self.state = state
        super().__init__(id="memory-policy-dialog")

    def dialog_note(self) -> str:
        memory = self.state.memory
        bank = (
            tr("Detected ({source}): {path}", source=memory.isymem_source, path=memory.isymem_dir)
            if memory.isymem_status == "ready"
            else tr("Not detected on disk")
        )
        grants = ", ".join(
            f"{action.rsplit('.', 1)[-1]}={status}"
            for action, status in memory.private_grants.items()
        )
        return "\n".join([
            tr("Workspace: {root}", root=self.state.authority.workspace_root),
            tr("Current policy: {policy}", policy=memory_policy_label(memory.policy)),
            tr("ISyMem bank: {bank}", bank=bank),
            tr("Private workspace memory grants: {grants}", grants=grants),
            "",
            tr("ISyMem read-only: include concise read-only ISyMem context excerpts when a verified bank exists."),
            tr("Private only: skip shared ISyMem auto-context; private memory follows Authority grants."),
            tr("Off: disable shared ISyMem auto-context for this workspace."),
            "",
            tr("Choosing a policy never overwrites repository files and never grants Workspace Authority permissions."),
        ])

    def dialog_hint(self) -> str:
        return tr("Stored outside this repository · Never grants permissions.")

    def dialog_actions(self) -> tuple[DialogAction, ...]:
        current = self.state.memory.policy
        return (
            DialogAction(
                "policy-isymem",
                tr("ISyMem read-only"),
                "primary" if current in {MEMORY_POLICY_UNSET, "isymem_readonly"} else "default",
                focused=current in {MEMORY_POLICY_UNSET, "isymem_readonly"},
            ),
            DialogAction(
                "policy-private",
                tr("Private only"),
                "primary" if current == "private_only" else "default",
                focused=current == "private_only",
            ),
            DialogAction(
                "policy-off",
                tr("Off"),
                "primary" if current == "off" else "default",
                focused=current == "off",
            ),
            DialogAction("policy-cancel", tr("Cancel")),
        )

    def dismiss_action(self, action_id: str) -> None:
        mapping = {
            "policy-isymem": "isymem_readonly",
            "policy-private": "private_only",
            "policy-off": "off",
        }
        self.dismiss(mapping.get(action_id))


__all__ = ["MemoryPolicyDialog", "WorkspaceOnboardingDialog"]
