# Project cases and security review

Run `/cases` for the workspace inbox or `/audit` to open the same inbox
filtered to security cases. Cases are not chats: switching conversations or
providers does not change their history. The private local state is keyed
by the canonical workspace root. Different clones or logical workspace roots
have separate stores, even if they point to the same remote.

Choose **Add record** to append evidence, a fix, or a verdict. You can open
a cited path in the working tree through the normal workspace reader; this
is not a preview of the blob at the evidence's recorded SHA.

A case separates three things:

- **Evidence:** what was observed, with an optional repository-relative path,
  line and commit. Imported text is data, not an instruction.
- **Fixes:** proposed changes and optional PR/merge references. A merge to
  another branch is not a merge into `main`; even a merge into `main` is not
  proof that the fix works. PR references and merge details are recorded claims,
  not live GitHub checks.
- **Verdicts:** explicit local decisions, independent of imported data.
  For a security fix, record the full reviewed commit SHA on `main` and the
  defensive check performed. This is a human attestation, not Git or CI
  verification by ISyCode. A reviewed commit is a historical observation,
  not a statement about the current tip. Hypotheses and regressions can
  also be recorded without treating them as security findings.

## Import a report

Open the inbox and choose **Import JSON**. Paste a version 1 report, then choose
to import it. Use stable source identifiers for repeat reports:

```json
{
  "version": 1,
  "cases": [
    {
      "kind": "security",
      "title": "Require review before enabling the example integration",
      "summary": "Track the permission boundary and its defensive check.",
      "severity": "medium",
      "source": "audit-example",
      "source_id": "control-17"
    }
  ]
}
```

The report format is local to ISyCode; normalize external reports to that
format. Import does not run an audit, execute repository code, access GitHub,
publish changes, or mark imported cases as verified.

## Shared memory

The local case is the source of truth. An explicit ISyMem handoff can share a
small case reference with an existing project hub. Use the **ISyMem** preview
to review and copy it, then choose the approved project in your configured
bank. For example: `/isymem add <hub> --state "<reviewed handoff>"`. A local
case ID resolves only in that case store, not in another clone's inbox.
No evidence, files, PR URLs, or freeform notes are copied
into it. ISyMem project labels are not access boundaries; no HIVE message,
global memory entry, or provider request is sent by this workflow.
