"""The release channel must never promote a PR or RC as stable."""
import hashlib
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "release_bundle", Path(__file__).parents[1] / "scripts/release_bundle.py"
)
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "ROOT", tmp_path)
    (tmp_path / "ide").mkdir()
    (tmp_path / "ide/pyproject.toml").write_text('[project]\nversion="1.0.0"')
    (tmp_path / "pyproject.toml").write_text('[project]\nversion="1.0.0rc2"')
    return tmp_path


def test_preview_requires_matching_rc(project):
    assert release.versions("refs/pull/42/merge") == ("1.0.0rc2", "1.0.0")
    assert release.versions("refs/tags/preview-v1.0.0rc2") == ("1.0.0rc2", "1.0.0")
    for tag in ("v1.0.0rc2", "preview-v1.0.0rc1", "v1.0.0", "ide-v1.0.0"):
        with pytest.raises(ValueError):
            release.versions("refs/tags/" + tag)
    (project / "pyproject.toml").write_text('[project]\nversion="1.0.0"')
    assert release.versions("refs/tags/v1.0.0") == ("1.0.0", "1.0.0")
    with pytest.raises(ValueError):
        release.versions("refs/tags/preview-v1.0.0")


def test_manifest_requires_complete_nonempty_bundle(tmp_path):
    files = sorted(release.expected("1.0.0rc2"))
    assert len(files) == 9
    for name in files[:-1]:
        (tmp_path / name).write_bytes(b"data")
    with pytest.raises(ValueError, match="Missing"):
        release.manifest(tmp_path, "1.0.0rc2")
    (tmp_path / files[-1]).touch()
    with pytest.raises(ValueError, match="Invalid package"):
        release.manifest(tmp_path, "1.0.0rc2")
    (tmp_path / files[-1]).write_bytes(b"data")
    assert release.manifest(tmp_path, "1.0.0rc2").splitlines() == [
        f"{hashlib.sha256(b'data').hexdigest()}  {name}" for name in files
    ]
    (tmp_path / "extra").touch()
    with pytest.raises(ValueError, match="unexpected"):
        release.manifest(tmp_path, "1.0.0rc2")
