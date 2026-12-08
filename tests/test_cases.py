from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path

import pytest

from isycode.cases import CaseError, CaseStore, MAX_IMPORT_BYTES


FEATURE_SHA = "1" * 40
MAIN_SHA = "2" * 40
NEXT_SHA = "3" * 40


def _report(*cases):
    return json.dumps({"version": 1, "cases": list(cases)})


def _finding(**changes):
    return {
        "kind": "security",
        "title": "Router boundary review",
        "source": "audit-fixture",
        "source_id": "case-42",
        **changes,
    }


@pytest.fixture
def store(tmp_path):
    return CaseStore(tmp_path.resolve() / "private-cases" / "cases.sqlite3", project="workspace")


def test_store_is_private_and_reads_do_not_initialize_it(store):
    assert store.list_cases() == []
    assert store.get_case("absent") is None
    assert not store.path.parent.exists()
    store.add_case(kind="regression", title="Visual spacing")
    if os.name == "posix":
        assert store.path.stat().st_mode & 0o077 == 0
        assert store.path.parent.stat().st_mode & 0o077 == 0


def test_source_identity_deduplicates_and_case_is_project_scoped(store):
    first, = store.import_json(_report(_finding(evidence=[{"text": "Review receipt"}])))
    same, = store.import_json(_report(_finding(
        title="Updated review",
        evidence=[{"text": "Review receipt"}, {"text": "Additional review"}],
    )))
    assert same.id == first.id
    assert same.title == "Updated review"
    assert [item.text for item in same.evidence] == ["Review receipt", "Additional review"]
    other = CaseStore(store.path, project="another")
    assert other.list_cases() == []
    assert other.get_case(first.id) is None
    with pytest.raises(CaseError, match="not found"):
        other.add_evidence(first.id, text="Wrong project")
    separate, = other.import_json(_report(_finding()))
    assert separate.id != first.id
    assert store.list_cases("security") == [same]
    assert store.list_cases("regression") == []


def test_local_fix_and_pr_link_are_distinct_from_verification(store):
    case = store.add_case(kind="security", title="Boundary review")
    assert case.status == "open"
    proposal = store.add_fix(case.id, text="Review the guard")
    assert proposal.status == "fix_proposed"
    linked = store.add_fix(case.id, text="Review PR", pr_url="https://example.com/repo/pull/1")
    assert linked.status == "pr_linked"
    assert not linked.verdicts


def test_merge_on_feature_branch_then_main_never_implies_verified(store):
    first, = store.import_json(_report(_finding(fixes=[{
        "text": "Merged on feature branch (reported)",
        "pr_url": "https://example.com/org/repo/pull/153",
        "merge_sha": FEATURE_SHA,
        "target_ref": "feature/guard",
    }])))
    assert first.status == "merged_elsewhere"
    same, = store.import_json(_report(_finding(fixes=[{
        "text": "Merged on main (reported)",
        "pr_url": "https://example.com/org/repo/pull/154",
        "merge_sha": MAIN_SHA,
        "target_ref": "main",
    }])))
    assert same.id == first.id
    assert same.status_at(MAIN_SHA) == "main_review_pending"
    assert not same.verdicts
    with pytest.raises(CaseError, match="commit SHA"):
        store.record_verdict(same.id, outcome="verified", text="Checked")
    with pytest.raises(CaseError, match="verdict text"):
        store.record_verdict(same.id, outcome="verified", text=" ", sha=MAIN_SHA)

    checked = store.record_verdict(same.id, outcome="verified", text="Reviewed guard", sha=MAIN_SHA)
    assert checked.status_at(MAIN_SHA) == "verified"
    assert checked.status_at(NEXT_SHA) == checked.status_at(None) == "verified_historical"
    reviewed_again = store.record_verdict(
        same.id, outcome="verified", text="Reviewed again", sha=NEXT_SHA
    )
    assert [row.sha for row in reviewed_again.verdicts] == [MAIN_SHA, NEXT_SHA]
    assert all(row.recorded_at for row in reviewed_again.verdicts)
    same_again, = store.import_json(_report(_finding()))
    assert same_again.verdicts == reviewed_again.verdicts


def test_hypothesis_can_be_refuted_and_regression_inconclusive(store):
    hypothesis = store.add_case(kind="hypothesis", title="Layout theory")
    result = store.record_verdict(hypothesis.id, outcome="refuted", text="Contrary evidence")
    assert result.status == "refuted"
    regression = store.add_case(kind="regression", title="Layout issue")
    result = store.record_verdict(regression.id, outcome="inconclusive", text="Need more data")
    assert result.status == "inconclusive"
    finding = store.add_case(kind="security", title="Boundary review")
    with pytest.raises(CaseError, match="security case"):
        store.record_verdict(finding.id, outcome="confirmed", text="Different lifecycle")


def test_rollback_entire_import_if_an_existing_identity_conflicts(store):
    original, = store.import_json(_report(_finding()))
    with pytest.raises(CaseError, match="cannot change"):
        store.import_json(_report(_finding(source_id="new"), _finding(kind="hypothesis")))
    assert store.list_cases() == [original]


@pytest.mark.parametrize("payload", [
    _report(_finding(verdicts=[{"outcome": "verified", "sha": MAIN_SHA}])),
    _report(_finding(source_id="")),
    _report(_finding(title="hidden\x1b[1A")),
    _report(_finding(title="isolated surrogate \udfff")),
    _report(_finding(evidence=[{"text": "Location", "path": "../outside.txt"}])),
    _report(_finding(evidence=[{"text": "Location", "path": "C:/outside.txt"}])),
    _report(_finding(evidence=[{"text": "Location", "line": 1}])),
    _report(_finding(evidence=[{"text": "Location", "path": "src/example.py", "line": True}])),
    _report(_finding(fixes=[{"text": "Patch", "pr_url": "https://token@example.com/pull/1"}])),
    _report(_finding(fixes=[{"text": "Patch", "pr_url": "https://example.com/pull/1?token=one"}])),
    _report(_finding(fixes=[{"text": "Patch", "merge_sha": "2" * 40}])),
    '{"version": 1, "cases": [], "cases": []}',
    '{"version": true, "cases": []}',
    '[' * 2048,
    ' ' * (MAX_IMPORT_BYTES + 1),
])
def test_rejects_malformed_and_untrusted_import_before_creating_state(store, payload):
    with pytest.raises(CaseError):
        store.import_json(payload)
    assert not store.path.exists()


def test_concurrent_mutations_keep_every_evidence_record(store):
    case = store.add_case(kind="regression", title="Layout")

    def add(number):
        writer = CaseStore(store.path, project=store.project)
        writer.add_evidence(case.id, text=f"Receipt {number}")

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(add, range(20)))

    assert {row.text for row in store.get_case(case.id).evidence} == {
        f"Receipt {number}" for number in range(20)
    }


@pytest.mark.skipif(os.name != "posix", reason="POSIX links and permissions")
@pytest.mark.parametrize("link_type", ["file", "directory", "hardlink", "journal"])
def test_state_rejects_linked_file_or_parent(store, tmp_path, link_type):
    state_dir = store.path.parent
    target = tmp_path.resolve() / "destination"
    if link_type == "directory":
        target.mkdir(mode=0o700)
        state_dir.symlink_to(target, target_is_directory=True)
    else:
        state_dir.mkdir(mode=0o700)
        target.touch(mode=0o600)
        if link_type == "hardlink":
            os.link(target, store.path)
        elif link_type == "journal":
            journal = Path(f"{store.path}-journal")
            journal.symlink_to(target)
        else:
            store.path.symlink_to(target)
    with pytest.raises(ValueError, match="private|links"):
        store.add_case(kind="regression", title="Unsafe state")
