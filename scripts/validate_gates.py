#!/usr/bin/env python3
"""Check gate documents without confusing review with approval.

The gate files use a small YAML-like dialect (artifact path followed by an
indented sha256), not valid general YAML. Parse that dialect explicitly.

A gate may be APROBADO only with an explicit reviewer acceptance block:
``revision: aceptada`` plus a ``revisor`` identity different from ``autor``
and a ``revision_fecha_utc`` stamp. The reviewer accepts the document at its
declared sha_evaluado; any later code change needs fresh evidence. Without
that block every state above EN_REVISION is rejected, keeping the checker
fail-closed. --require-approved checks one complete, explicitly selected
release candidate. Historical evidence remains subject to integrity checks.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import stat
import sys
from pathlib import Path

SHA = re.compile(r"^[0-9a-f]{40}$")
CASE_ID = re.compile(r"^(?:G[0-9]+A?|GF)-[0-9]{2}$")
RESULTS = {"PASS", "FAIL", "UNKNOWN", "SKIP", "EN_REVISION"}
STATES = {"PENDIENTE", "EN_CURSO", "BLOQUEADO", "EN_REVISION", "APROBADO", "REABIERTO"}
REQUIRED = ("hito", "puerta", "estado", "sha_evaluado", "casos")
REVIEW_KEYS = {"revision", "revisor", "revision_fecha_utc", "revision_declaracion"}
REQUIRED_BY_GATE = {
    gate: {f"{gate}-{number:02d}" for number in range(1, count + 1)}
    for gate, count in (("G0", 4), ("G1", 4), ("G2", 5), ("G3", 6),
                        ("G4", 5), ("G5", 5), ("G6", 5), ("G6A", 8),
                        ("G7", 5), ("G8", 5), ("GF", 7), ("G9", 6), ("G10", 4))
}


def document_from_text(text: str) -> dict:
    """Bind each result and artifact to its own case; reject duplicate fields."""
    document: dict = {}
    cases: list[dict] = []
    case = None
    artifact = None
    artifact_indent = None
    dependencies = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if indent == 0:
            case = artifact = artifact_indent = None
            if ":" not in line:
                raise ValueError("invalid root field")
            key, value = line.split(":", 1)
            if key == "dependencias_estado":
                if key in document:
                    raise ValueError(f"duplicate field {key}")
                dependencies = {}
                document["dependencias_estado"] = dependencies
                continue
            dependencies = None
            if key in REQUIRED or key in REVIEW_KEYS or key in {"autor", "dependencias"}:
                if key in document:
                    raise ValueError(f"duplicate field {key}")
                document[key] = value.strip()
            continue
        if dependencies is not None and indent == 2 and ":" in line:
            name, state = line.split(":", 1)
            if name.strip() in dependencies:
                raise ValueError(f"duplicate dependency {name}")
            dependencies[name.strip()] = state.strip()
            continue
        dependencies = None
        match = re.fullmatch(r"-\s+id:\s*(\S+)", line)
        if indent == 2 and match:
            case = {"id": match.group(1), "artefactos": []}
            cases.append(case)
            artifact = artifact_indent = None
            continue
        if case is None:
            continue
        if indent == 4 and line.startswith("resultado:"):
            if "resultado" in case:
                raise ValueError("duplicate case resultado")
            case["resultado"] = line.split(":", 1)[1].strip()
        if indent == 4 and line == "artefactos:":
            artifact_indent = indent
            artifact = None
            continue
        if artifact_indent is not None and indent <= artifact_indent:
            artifact_indent = None
            artifact = None
        if artifact_indent is not None:
            if line.startswith("- "):
                artifact = {"path": line[2:].strip()}
                case["artefactos"].append(artifact)
            elif artifact is not None and line.startswith("sha256:"):
                if "sha256" in artifact:
                    raise ValueError("duplicate artifact sha256")
                artifact["sha256"] = line.split(":", 1)[1].strip()
    if any("resultado" not in item for item in cases):
        raise ValueError("each case needs one resultado")
    document["casos"] = cases
    return document


def validate_document(document: dict, *, required_ids: set[str] | None = None,
                      dependency_states: dict[str, str] | None = None) -> list[str]:
    errors: list[str] = []
    if not isinstance(document, dict):
        return ["document is not a mapping"]
    errors.extend(f"missing {key}" for key in REQUIRED if key not in document)
    state = document.get("estado")
    if state not in STATES:
        errors.append("estado is not a gate state")
    if not SHA.fullmatch(str(document.get("sha_evaluado", ""))):
        errors.append("sha_evaluado must be the full 40-character commit")
    cases = document.get("casos")
    if not isinstance(cases, list) or not cases:
        errors.append("casos must be a non-empty list")
        cases = []
    seen = set()
    for case in cases:
        if not isinstance(case, dict):
            errors.append("case is not a mapping")
            continue
        case_id = str(case.get("id", ""))
        if not CASE_ID.fullmatch(case_id):
            errors.append(f"bad case id {case_id!r}")
        if case_id in seen:
            errors.append(f"duplicate case id {case_id}")
        seen.add(case_id)
        result = case.get("resultado")
        if result not in RESULTS:
            errors.append(f"{case_id} result is missing or unknown")
        elif result in {"FAIL", "UNKNOWN", "SKIP"} or (state == "APROBADO" and result != "PASS"):
            errors.append(f"{case_id} blocks the gate because its result is {result}")
    if required_ids and required_ids - seen:
        errors.append("omitted required tests: " + ", ".join(sorted(required_ids - seen)))
    if state == "APROBADO":
        if document.get("revision") != "aceptada":
            errors.append("APROBADO needs revision: aceptada (independent reviewer acceptance)")
        reviewer = str(document.get("revisor", "")).strip()
        author = str(document.get("autor", "")).strip()
        if not author:
            errors.append("APROBADO needs an autor identity")
        if not reviewer:
            errors.append("APROBADO needs a revisor identity")
        elif author and reviewer.casefold() == author.casefold():
            errors.append("revisor must be different from autor")
        if not str(document.get("revision_fecha_utc", "")).strip():
            errors.append("APROBADO needs revision_fecha_utc")
        for name, claimed in (document.get("dependencias_estado") or {}).items():
            if claimed != "APROBADO" or (dependency_states is not None
                                         and dependency_states.get(name) != "APROBADO"):
                errors.append(f"false dependency approval: {name}")
    return errors


def _artifact_errors(root: Path, folder: Path, case: dict, *, strict: bool,
                     evaluated_sha: str | None = None) -> list[str]:
    artifacts = case.get("artefactos") or []
    if not artifacts:
        return [f"{case['id']} has no artifact evidence"] if strict else []
    errors = []
    for artifact in artifacts:
        name = artifact["path"]
        relative = Path(name)
        if not relative.parts or relative.is_absolute() or ".." in relative.parts or "\\" in name:
            errors.append("artifact path escapes the repository")
            continue
        path = root / relative if relative.parts[0] in {"docs", "scripts", "tests", "src"} else folder / relative
        try:
            walked = root
            for part in path.relative_to(root).parts:
                walked /= part
                info = os.lstat(walked)
                if (stat.S_ISLNK(info.st_mode)
                        or bool(getattr(info, "st_file_attributes", 0) & 0x400)):
                    raise ValueError("symlink artifact")
            if not path.is_file():
                raise ValueError("missing artifact")
            expected = artifact.get("sha256")
            if expected is None and not strict:
                continue  # Historical reference on a case still EN_REVISION.
            if not re.fullmatch(r"[0-9a-f]{64}", str(expected or "")):
                errors.append(f"artifact {name!r} has no valid sha256")
            else:
                payload = path.read_bytes()
                if (evaluated_sha is not None and relative.parts[0] in {"src", "scripts", "tests"}
                        and hashlib.sha256(payload).hexdigest() != expected):
                    # A source reference that drifted may be recovered exactly
                    # from the declared evaluated commit. Method/test artifacts
                    # already matching their recorded hash retain legacy behavior.
                    # Raw evidence remains checked on disk. Release checks always
                    # use the current checkout, so this grants no new approval.
                    tree = subprocess.run(["git", "ls-tree", evaluated_sha, "--", relative.as_posix()],
                                          cwd=root, capture_output=True, timeout=10)
                    if tree.returncode or not tree.stdout or tree.stdout.split()[0] not in {b"100644", b"100755"}:
                        raise ValueError("historical source is absent or not a regular tracked file")
                    blob = subprocess.run(["git", "show", evaluated_sha + ":" + relative.as_posix()],
                                          cwd=root, capture_output=True, timeout=10)
                    if blob.returncode:
                        raise ValueError("historical source cannot be read")
                    payload = blob.stdout
                if hashlib.sha256(payload).hexdigest() != expected:
                    errors.append(f"artifact {name!r} sha256 mismatch")
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            errors.append(f"artifact {name!r}: {exc}")
    return errors


def _release_candidate(root: Path, evidence: Path, errors: list[str]) -> str | None:
    selector = evidence / "release-candidate.txt"
    if selector.is_symlink() or not selector.is_file():
        errors.append("release blocked: missing regular release-candidate.txt")
        return None
    try:
        candidate = selector.read_text(encoding="ascii").strip()
        if not SHA.fullmatch(candidate):
            errors.append("release blocked: invalid release-candidate.txt commit")
            return None
        if not (root / ".git").exists():
            errors.append("release blocked: Git checkout required")
            return candidate

        def git(*args: str) -> bytes:
            return subprocess.run(["git", *args], cwd=root, capture_output=True,
                                  timeout=30, check=True).stdout.strip()

        if git("rev-parse", "--is-shallow-repository") != b"false":
            errors.append("release blocked: fetch full Git history")
        git("merge-base", "--is-ancestor", candidate, "HEAD")
        exclude = ":(exclude)" + evidence.relative_to(root).as_posix() + "/"
        if git("diff", "--name-only", candidate, "HEAD", "--", ".", exclude):
            errors.append("release blocked: product changed after candidate")
        if git("status", "--porcelain", "--untracked-files=normal"):
            errors.append("release blocked: commit the reviewed evidence in a clean checkout")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        errors.append(f"release blocked: cannot verify candidate commit and ancestry: {exc}")
        return None
    return candidate


def validate_tree(root: Path, *, require_approved: bool = False) -> list[str]:
    root = root.resolve()
    evidence = root / "docs/evidence/classic-security-ux"
    files = sorted(evidence.glob("M*/**/gate.yaml"))
    if not files:
        return ["missing gate.yaml evidence files"]
    errors = []
    documents: list[tuple[Path, dict]] = []
    for path in files:
        try:
            documents.append((path, document_from_text(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError) as exc:
            errors.append(f"{path}: {exc}")
    dependency_states: dict[str, str] = {}
    for _, document in documents:
        gate = str(document.get("puerta", ""))
        state = str(document.get("estado", ""))
        if gate and dependency_states.get(gate) != "APROBADO":
            dependency_states[gate] = state
    candidate = _release_candidate(root, evidence, errors) if require_approved else None
    selected: dict[str, str] = {}
    if candidate:
        for path, document in documents:
            if document.get("sha_evaluado") != candidate:
                continue
            gate = document.get("puerta", "")
            if gate in selected:
                errors.append(f"release blocked: duplicate candidate gate {gate}")
            selected[gate] = document.get("estado", "")
            if path != evidence / ("M" + gate[1:]) / candidate / "gate.yaml":
                errors.append(f"{path}: wrong milestone for candidate gate {gate}")
        for gate in sorted(REQUIRED_BY_GATE.keys() - selected.keys()):
            errors.append(f"release blocked: missing candidate gate {gate}")

    for path, document in documents:
        active = candidate is not None and document.get("sha_evaluado") == candidate
        found = validate_document(document, required_ids=REQUIRED_BY_GATE.get(str(document.get("puerta", ""))),
                                  dependency_states=selected if active else dependency_states)
        if document.get("puerta") not in REQUIRED_BY_GATE:
            found.append("unknown gate")
        if document.get("sha_evaluado") != path.parent.name:
            found.append("folder sha does not match sha_evaluado")
        if document.get("hito") != path.parent.parent.name:
            found.append("hito does not match milestone folder")
        sha = str(document.get("sha_evaluado", ""))
        if SHA.fullmatch(sha) and (root / ".git").exists():
            result = subprocess.run(["git", "cat-file", "-e", sha + "^{commit}"], cwd=root,
                                    capture_output=True, timeout=10)
            if result.returncode:
                found.append("evaluated commit is absent from this checkout; fetch its history")
        for case in document.get("casos", []):
            found.extend(_artifact_errors(root, path.parent, case,
                         strict=active or case.get("resultado") == "PASS",
                         evaluated_sha=sha if not active and SHA.fullmatch(sha)
                         and (root / ".git").exists() else None))
        if active and document.get("estado") != "APROBADO":
            found.append(f"release blocked: gate is {document.get('estado')}, not APROBADO")
        errors.extend(f"{path}: {error}" for error in found)
    return errors


def self_test() -> list[str]:
    base = {"hito": "M1", "puerta": "G1", "estado": "EN_REVISION",
            "sha_evaluado": "a" * 40, "casos": [{"id": "G1-01", "resultado": "PASS"}]}
    fixtures = [{}, {**base, "sha_evaluado": "bad"},
                *[{**base, "casos": [{"id": "G1-01", "resultado": result}]}
                  for result in ("FAIL", "UNKNOWN", "SKIP")]]
    failures = ["invalid fixture accepted" for fixture in fixtures if not validate_document(fixture)]
    if not validate_document(base, required_ids={"G1-01", "G1-04"}):
        failures.append("omitted required test accepted")
    if validate_document(base):
        failures.append("review record rejected")
    approved = {**base, "estado": "APROBADO", "autor": "agent session x",
                "revision": "aceptada", "revisor": "danny",
                "revision_fecha_utc": "2026-10-05T00:00:00Z"}
    if validate_document(approved):
        failures.append(f"valid acceptance rejected: {validate_document(approved)}")
    bad_acceptances = [
        {**base, "estado": "APROBADO"},
        {**approved, "revision": "ausente"},
        {**approved, "revisor": "agent session x"},
        {**approved, "revisor": ""},
        {**approved, "revision_fecha_utc": ""},
        {**approved, "casos": [{**base["casos"][0], "resultado": "FAIL"}]},
        {**approved, "dependencias_estado": {"G0": "APROBADO"}},
    ]
    for fixture in bad_acceptances:
        if not validate_document(fixture, dependency_states={"G0": "EN_REVISION"}):
            failures.append(f"invalid acceptance accepted: {fixture}")
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--self-test", action="store_true")
    mode.add_argument("--require-approved", action="store_true")
    args = parser.parse_args(argv)
    errors = self_test() if args.self_test else validate_tree(Path(args.root), require_approved=args.require_approved)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    if args.require_approved:
        print("release candidate evidence and independent approvals checked")
    else:
        print("gate validator self-test passed" if args.self_test else "historical gate evidence checked; no gate approved")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
