"""The tiered-suite classifier: what a change selects, and what forces full."""
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("classify_changes", ROOT / "scripts/ci/classify_changes.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["classify_changes"] = module
    spec.loader.exec_module(module)
    return module


cc = _load()

POLICY = """
schema = 1
[escalation]
full_fraction = 0.5
full_labels = ["ci:full"]
[selection]
import_depth = 1
name_match = true
[critical]
paths = ["pyproject.toml", "src/isycode/authority.py"]
[smoke]
tests = ["tests/test_smoke.py"]
[[area]]
name = "styles"
paths = ["src/isycode/*.tcss"]
modules = ["isycode.ui"]
[[area]]
name = "docs"
paths = ["docs/**"]
tests_mentioning = ['"docs"']
[[area]]
name = "inert"
paths = ["examples/**"]
smoke_only = true
"""

FILES = {
    "pyproject.toml": "",
    "src/isycode/__init__.py": "",
    "src/isycode/authority.py": "",
    "src/isycode/core.py": "VALUE = 1\n",
    "src/isycode/ui.py": "from . import core\n",
    "src/isycode/lonely.py": "",
    "src/isycode/wrapper.py": "from isycode.lonely import *\n",
    "src/isycode/ui.tcss": "",
    "src/isycode/sub/__init__.py": "",
    "src/isycode/sub/leaf.py": "from ..core import VALUE\n",
    "docs/guide.md": "",
    "examples/demo.py": "",
    "tests/conftest.py": "",
    "tests/helper_tree.py": "import isycode.core\n",
    "tests/test_smoke.py": "",
    "tests/test_core.py": "def test_x(): pass\n",
    "tests/test_ui.py": "from isycode.ui import core\n",
    "tests/test_patch.py": "def test_p(monkeypatch):\n    monkeypatch.setattr('isycode.core.VALUE', 2)\n",
    "tests/test_helper_user.py": "from helper_tree import *\n",
    "tests/test_docs.py": "ROOT / \"docs\" / 'guide.md'\n",
    "tests/test_wrapper.py": "import isycode.wrapper\n",
    "tests/test_leaf.py": "from isycode.sub import leaf\n",
}


@pytest.fixture
def repo(tmp_path):
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    policy = tmp_path / "policy.toml"
    policy.write_text(POLICY, encoding="utf-8")
    return cc.Repo(tmp_path), cc.Policy.load(policy)


def decide(repo, files, labels=()):
    r, policy = repo
    return cc.classify(files, policy, r, list(labels))


def test_critical_path_runs_everything(repo):
    d = decide(repo, ["src/isycode/authority.py"])
    assert d["tier"] == "full"
    assert d["critical"] == ["src/isycode/authority.py"]
    assert len(d["tests"]) == d["test_files_total"]


def test_a_path_no_rule_explains_runs_everything(repo):
    d = decide(repo, ["Makefile"])
    assert d["tier"] == "full"
    assert d["unknown"] == ["Makefile"]


def test_direct_importers_name_match_and_string_targets_are_selected(repo):
    d = decide(repo, ["src/isycode/core.py"])
    assert d["tier"] == "areas"
    # test_ui imports core's importer only: depth 1 leaves it out, the closure counts it.
    assert set(d["tests"]) == {"tests/test_core.py", "tests/test_patch.py", "tests/test_smoke.py"}
    # The whole closure adds test_ui, test_leaf and test_helper_user.
    assert d["transitive_test_files"] == 6


def test_relative_imports_resolve_to_modules(repo):
    r, _ = repo
    assert "isycode.core" in r.imports["src/isycode/sub/leaf.py"]
    assert "isycode.core" in r.imports["src/isycode/ui.py"]


def test_a_module_without_direct_tests_widens_instead_of_selecting_nothing(repo):
    d = decide(repo, ["src/isycode/lonely.py"])
    assert "tests/test_wrapper.py" in d["tests"]
    assert d["tier"] == "areas"


def test_test_helper_change_selects_its_users(repo):
    d = decide(repo, ["tests/helper_tree.py"])
    assert "tests/test_helper_user.py" in d["tests"]


def test_area_modules_and_mentions(repo):
    styles = decide(repo, ["src/isycode/ui.tcss"])
    assert "tests/test_ui.py" in styles["tests"] and styles["areas"] == ["styles"]
    docs = decide(repo, ["docs/guide.md"])
    assert "tests/test_docs.py" in docs["tests"]


def test_smoke_only_area_and_test_edits_stay_small(repo):
    assert decide(repo, ["examples/demo.py"])["tier"] == "smoke"
    d = decide(repo, ["tests/test_leaf.py"])
    assert d["tests"] == ["tests/test_leaf.py", "tests/test_smoke.py"]


def test_labels_only_escalate(repo):
    assert decide(repo, ["examples/demo.py"], ["ci:full"])["tier"] == "full"
    assert decide(repo, ["Makefile"], ["ci:smoke", "anything"])["tier"] == "full"


def test_a_wide_selection_becomes_full(repo):
    r, policy = repo
    policy.full_fraction = 0.1
    assert cc.classify(["src/isycode/core.py"], policy, r)["tier"] == "full"


def test_glob_semantics():
    assert cc.glob_match("docs/a/b.md", "docs/**")
    assert cc.glob_match("src/isycode/x.tcss", "src/isycode/*.tcss")
    assert not cc.glob_match("src/isycode/sub/x.tcss", "src/isycode/*.tcss")
    assert cc.glob_match("a/b/c.py", "**/c.py") and cc.glob_match("c.py", "**/c.py")


def test_check_policy_names_dangling_rules(repo, tmp_path):
    r, policy = repo
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    assert cc.check_policy(policy, r) == []
    policy.areas[0].modules.append("isycode.gone")
    policy.smoke.append("tests/test_missing.py")
    problems = cc.check_policy(policy, r)
    assert any("isycode.gone" in p for p in problems)
    assert any("test_missing" in p for p in problems)


def test_the_repository_policy_matches_the_tree():
    """A rename that leaves the policy pointing at nothing fails here."""
    if not (ROOT / ".git").exists():
        pytest.skip("needs a git checkout")
    policy = cc.Policy.load(ROOT / "scripts/ci/policy.toml")
    assert cc.check_policy(policy, cc.Repo(ROOT)) == []
