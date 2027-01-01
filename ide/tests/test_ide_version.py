"""The installed desktop, UI and release metadata must agree."""
from pathlib import Path
import tomllib

import isycode_ide
import ui


def test_desktop_version_matches_package():
    project = Path(__file__).resolve().parents[1] / "pyproject.toml"
    assert ui.__version__ == isycode_ide.__version__ == tomllib.loads(project.read_text())["project"]["version"]
