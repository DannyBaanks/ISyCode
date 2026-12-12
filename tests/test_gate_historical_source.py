import hashlib
import subprocess

from test_gate_validator import _validator, _write_gate


def git(root, *args):
    return subprocess.run(['git', *args], cwd=root, capture_output=True, text=True, check=True).stdout.strip()


def test_historical_source_is_verified_at_evaluated_commit_without_releasing_current_code(tmp_path):
    git(tmp_path, 'init', '-q')
    git(tmp_path, 'config', 'user.email', 'fixture@example.invalid')
    git(tmp_path, 'config', 'user.name', 'Synthetic fixture')
    (tmp_path / 'scripts').mkdir()
    source = tmp_path / 'scripts/fixture.py'
    source.write_bytes(b'original source\n')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    git(tmp_path, 'add', '--', 'scripts/fixture.py')
    git(tmp_path, 'commit', '-qm', 'fixture source', '--', 'scripts/fixture.py')
    sha = git(tmp_path, 'rev-parse', 'HEAD')
    gate = _write_gate(tmp_path, sha=sha)
    gate.write_text(gate.read_text() + f'      - scripts/fixture.py\n        sha256: {digest}\n')
    source.write_bytes(b'changed current source\n')
    validator = _validator()
    assert validator.validate_tree(tmp_path) == []
    (gate.parents[2] / "release-candidate.txt").write_text(sha + "\n")
    assert any('sha256 mismatch' in e for e in validator.validate_tree(tmp_path, require_approved=True))
    # Raw evidence is always checked on disk, never excused by historical source.
    (gate.parent / 'output.txt').write_text('tampered evidence\n')
    assert any('sha256 mismatch' in e for e in validator.validate_tree(tmp_path))


def test_release_selects_complete_reviewed_candidate_and_preserves_history(tmp_path):
    validator = _validator()
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "fixture@example.invalid")
    git(tmp_path, "config", "user.name", "Synthetic fixture")

    def commit():
        git(tmp_path, "add", ".")
        git(tmp_path, "commit", "-qm", "fixture")
        return git(tmp_path, "rev-parse", "HEAD")

    def release_errors():
        return validator.validate_tree(tmp_path, require_approved=True)

    source = tmp_path / "product.py"
    source.write_bytes(b"original = True\n")
    old = _write_gate(tmp_path, sha=commit())
    evidence = old.parents[2]
    source.write_bytes(b"original = False\n")
    sha = commit()
    assert any("release-candidate.txt" in error for error in release_errors())
    (evidence / "release-candidate.txt").write_text(sha + "\n")
    for gate, cases in validator.REQUIRED_BY_GATE.items():
        folder = evidence / ("M" + gate[1:]) / sha
        folder.mkdir(parents=True)
        artifact = folder / "results.txt"
        artifact.write_bytes(b"synthetic result\n")
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        body = (f"hito: {folder.parent.name}\npuerta: {gate}\nestado: APROBADO\n"
                f"sha_evaluado: {sha}\nautor: fixture\nrevisor: fixture reviewer\n"
                "revision: aceptada\nrevision_fecha_utc: 2026-01-01T00:00:00Z\ncasos:\n")
        for case in sorted(cases):
            body += (f"  - id: {case}\n    resultado: PASS\n    artefactos:\n"
                     f"      - results.txt\n        sha256: {digest}\n")
        (folder / "gate.yaml").write_text(body)
        if gate == "G9":
            commit()
            assert any("missing candidate gate G10" in error for error in release_errors())
    commit()
    assert release_errors() == []
    source.write_bytes(b"changed = True\n")
    assert any("clean checkout" in error for error in release_errors())
    commit()
    assert any("product changed" in error for error in release_errors())
    (old.parent / "output.txt").write_bytes(b"tampered\n")
    assert any("sha256 mismatch" in error for error in release_errors())
