"""A metadata-only handoff to an operator-selected ISyMem project hub.

Project labels in the shared machine bank are not access controls. Do not
guess a hub from the workspace name or publish to the HIVE. This formatter
does not launch ISyMem; the TUI can preview its output before an explicit
clipboard action and the operator can choose a destination independently.
"""

from __future__ import annotations

import re

from isycode.cases import Case, KINDS, VERDICT_OUTCOMES

_CASE_ID = re.compile(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")
_COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_STATUSES = (
    *VERDICT_OUTCOMES, "open", "fix_proposed", "pr_linked", "merged_elsewhere",
    "main_review_pending",
)


def format_case_memory_handoff(case: Case) -> str:
    """Return a single-line snapshot, never imported text or the workspace key."""
    status = case.status
    if not _CASE_ID.fullmatch(case.id) or case.kind not in KINDS or status not in _STATUSES:
        raise ValueError("Case metadata cannot be shared.")

    prefix = f"ISyCode case {case.id} ({case.kind})"
    if status == "verified":
        sha = case.verdicts[-1].sha
        if not _COMMIT.fullmatch(sha):
            raise ValueError("A full reviewed commit is required for a verified handoff.")
        target = "main commit" if case.kind == "security" else "commit"
        return f"{prefix}: user recorded verification at {target} {sha}; historical snapshot."
    label = "PR linked" if status == "pr_linked" else status.replace("_", " ")
    return f"{prefix}: {label}; snapshot, see local case for details."
