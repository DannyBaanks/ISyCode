"""The ISyMem handoff is explicit, bounded and never includes freeform data."""
import re

import pytest

from isycode.case_memory import format_case_memory_handoff
from isycode.cases import Case, Evidence, Fix, Verdict

CASE_ID = "f329bf2b532e4d48932c09926dc38e09"
SHA = "9f" * 20
OTHER_SHA = "8e" * 20


def test_memory_handoff_excludes_user_and_imported_content():
    case = Case(
        CASE_ID, "security", "do-not-share-title", "do-not-share-summary", "critical",
        "do-not-share-source", "do-not-share-source-id",
        (Evidence("do-not-share-evidence", "private/path.py", 8, OTHER_SHA),),
        (Fix("do-not-share-fix", "https://example.test/private/pull/1", OTHER_SHA, "main"),),
        (Verdict("verified", "do-not-share-verdict", SHA, "2026-12-08T21:41:49+00:00"),),
    )
    text = format_case_memory_handoff(case)
    assert text == (
        f"ISyCode case {CASE_ID} (security): user recorded verification at main commit "
        f"{SHA}; historical snapshot."
    )
    assert re.fullmatch(r"[A-Za-z0-9 ();:.-]+", text)


def test_merge_into_main_does_not_export_a_verified_verdict():
    case = Case(
        CASE_ID, "security", "Sensitive title", fixes=(Fix("private fix", merge_sha=SHA,
                                                           target_ref="main"),),
    )
    text = format_case_memory_handoff(case)
    assert "main review pending" in text
    assert SHA not in text
    assert "verified" not in text


def test_pr_linked_does_not_emit_url_or_claim_live_status():
    case = Case(
        CASE_ID, "security", "Sensitive title",
        fixes=(Fix("private fix", "https://example.test/private/pull/1"),),
    )
    assert format_case_memory_handoff(case) == (
        f"ISyCode case {CASE_ID} (security): PR linked; snapshot, see local case for details."
    )


def test_reopened_case_does_not_export_prior_verified_commit():
    case = Case(
        CASE_ID, "security", "Sensitive title",
        verdicts=(Verdict("verified", "old", SHA), Verdict("reopened", "new")),
    )
    assert format_case_memory_handoff(case) == (
        f"ISyCode case {CASE_ID} (security): reopened; snapshot, see local case for details."
    )


@pytest.mark.parametrize("case", [
    Case("not-a-local-case-id", "security", "Title"),
    Case(CASE_ID, "unknown", "Title"),
    Case(CASE_ID, "security", "Title", verdicts=(Verdict("custom status", "Note"),)),
    Case(CASE_ID, "security", "Title", verdicts=(Verdict("verified", "Note", "12345"),)),
])
def test_handoff_rejects_unrecognized_metadata(case):
    with pytest.raises(ValueError):
        format_case_memory_handoff(case)
