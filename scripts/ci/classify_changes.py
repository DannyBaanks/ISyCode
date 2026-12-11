#!/usr/bin/env python3
"""Choose how much of the suite a change needs: smoke, areas or full.

Shadow mode (Phase 1): the decision is reported, never enforced. The required
checks still run the whole suite on every pull request.

How a decision is made, in order:

1. A path listed under ``[critical]`` in the policy forces ``full``.
2. A changed ``src/isycode/**.py`` module selects every test file that imports
   it directly or through other modules (static import graph, including lazy
   imports and ``"isycode.x"`` strings such as monkeypatch targets).
3. A changed test file selects itself; a changed test helper selects the
   tests that import it.
4. Other paths must match an ``[[area]]`` of the policy, which names the
   modules they stand for, test globs, or tokens a test must mention.
5. Any path no rule explains is unknown, and unknown means ``full``.
6. When the selection covers more than ``full_fraction`` of the test files,
   ``full`` is cheaper to reason about than a partial run.
7. Labels only escalate (``ci:full``); nothing lowers a tier.

The smoke list always runs. Usage::

    python scripts/ci/classify_changes.py --base origin/main          # JSON decision
    python scripts/ci/classify_changes.py --base origin/main --print-tests
    python scripts/ci/classify_changes.py --check-policy              # policy vs disk
    python scripts/ci/classify_changes.py --inventory                 # Phase 0 report
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

SCHEMA = 1
TIERS = ("smoke", "areas", "full")
PACKAGE = "isycode"
SRC_ROOT = Path("src") / PACKAGE
TESTS_ROOT = Path("tests")
DEFAULT_POLICY = Path(__file__).with_name("policy.toml")
_STRING_MODULE = re.compile(r"\bisycode(?:\.[A-Za-z_][A-Za-z0-9_]*)+")


def glob_match(path: str, pattern: str) -> bool:
    """Shell-style match where ``**`` spans directories and ``*`` does not."""
    regex = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            regex += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            regex += ".*"
            i += 2
        elif pattern[i] == "*":
            regex += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            regex += "[^/]"
            i += 1
        else:
            regex += re.escape(pattern[i])
            i += 1
    return re.fullmatch(regex, path) is not None


def any_match(path: str, patterns: list[str]) -> bool:
    return any(glob_match(path, p) for p in patterns)


@dataclass
class Area:
    name: str
    paths: list[str]
    modules: list[str] = field(default_factory=list)
    tests: list[str] = field(default_factory=list)
    tests_mentioning: list[str] = field(default_factory=list)
    smoke_only: bool = False
    reason: str = ""


@dataclass
class Policy:
    critical: list[str]
    smoke: list[str]
    areas: list[Area]
    full_fraction: float
    full_labels: list[str]
    import_depth: int | None = 1
    name_match: bool = True

    @classmethod
    def load(cls, path: Path) -> "Policy":
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        if data.get("schema") != SCHEMA:
            raise SystemExit(f"{path}: schema must be {SCHEMA}")
        esc = data.get("escalation", {})
        areas = [Area(name=a["name"], paths=a["paths"], modules=a.get("modules", []),
                      tests=a.get("tests", []), tests_mentioning=a.get("tests_mentioning", []),
                      smoke_only=bool(a.get("smoke_only", False)), reason=a.get("reason", ""))
                 for a in data.get("area", [])]
        sel = data.get("selection", {})
        depth = sel.get("import_depth", 1)
        return cls(critical=data["critical"]["paths"], smoke=data["smoke"]["tests"], areas=areas,
                   full_fraction=float(esc.get("full_fraction", 0.5)),
                   full_labels=list(esc.get("full_labels", ["ci:full"])),
                   import_depth=None if depth in (0, "all") else int(depth),
                   name_match=bool(sel.get("name_match", True)))


class Repo:
    """Static view of the source tree: modules, test files and import edges."""

    def __init__(self, root: Path):
        self.root = root
        self.modules: dict[str, str] = {}      # dotted module -> repo-relative path
        self.helpers: dict[str, str] = {}      # tests helper module -> path
        self.test_files: list[str] = []
        self.imports: dict[str, set[str]] = {}  # node -> imported modules
        self._text: dict[str, str] = {}
        self._scan()

    def _scan(self) -> None:
        for path in sorted((self.root / SRC_ROOT).rglob("*.py")):
            rel = path.relative_to(self.root).as_posix()
            if "__pycache__" in rel:
                continue
            parts = list(path.relative_to(self.root / "src").with_suffix("").parts)
            if parts[-1] == "__init__":
                parts = parts[:-1]
            self.modules[".".join(parts)] = rel
        for path in sorted((self.root / TESTS_ROOT).glob("*.py")):
            rel = path.relative_to(self.root).as_posix()
            if path.name.startswith("test_"):
                self.test_files.append(rel)
            elif path.name != "conftest.py":
                self.helpers[path.stem] = rel
        for module, rel in self.modules.items():
            self.imports[rel] = self._imports_of(rel, module)
        for rel in [*self.test_files, *self.helpers.values()]:
            self.imports[rel] = self._imports_of(rel, None)

    def text(self, rel: str) -> str:
        if rel not in self._text:
            self._text[rel] = (self.root / rel).read_text(encoding="utf-8", errors="replace")
        return self._text[rel]

    def _resolve(self, dotted: str) -> set[str]:
        """Known modules a dotted import name touches (itself and its packages)."""
        found = set()
        parts = dotted.split(".")
        for i in range(1, len(parts) + 1):
            name = ".".join(parts[:i])
            if name in self.modules:
                found.add(name)
        return found

    def _imports_of(self, rel: str, module: str | None) -> set[str]:
        source = self.text(rel)
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return set()  # an unparsable file is selected through its own change
        package = module if module and rel.endswith("__init__.py") else (module.rpartition(".")[0] if module else "")
        out: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    out |= self._resolve(alias.name)
                    if alias.name in self.helpers:
                        out.add(f"helper:{alias.name}")
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    anchor = package.split(".") if package else []
                    if node.level > 1:
                        anchor = anchor[: len(anchor) - (node.level - 1)]
                    base = ".".join([*anchor, base] if base else anchor)
                if base:
                    out |= self._resolve(base)
                    for alias in node.names:
                        out |= self._resolve(f"{base}.{alias.name}")
                head = base.split(".")[-1] if base else ""
                if base.startswith("tests.") or (not node.level and base in self.helpers):
                    out.add(f"helper:{head}")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                for match in _STRING_MODULE.findall(node.value):
                    out |= self._resolve(match)
        if module:
            out.discard(module)
        return out

    def dependents(self, modules: set[str], depth: int | None = None) -> set[str]:
        """Nodes (module paths and test files) that reach any of ``modules``.

        ``depth`` 1 keeps direct importers only; ``None`` follows the whole
        reverse closure.
        """
        reverse: dict[str, set[str]] = {}
        node_name = {rel: mod for mod, rel in self.modules.items()}
        node_name.update({rel: f"helper:{name}" for name, rel in self.helpers.items()})
        for node, deps in self.imports.items():
            for dep in deps:
                reverse.setdefault(dep, set()).add(node)
        seen: set[str] = set()
        frontier = list(modules)
        level = 0
        while frontier and (depth is None or level < depth):
            level += 1
            following = []
            for name in frontier:
                for node in reverse.get(name, ()):
                    if node in seen:
                        continue
                    seen.add(node)
                    if node in node_name:
                        following.append(node_name[node])
            frontier = following
        return seen

    def tests_for(self, modules: set[str], depth: int | None, name_match: bool) -> set[str]:
        """Test files for ``modules``; a module no test reaches at ``depth``
        widens one level at a time instead of selecting nothing."""
        hits: set[str] = set()
        level = depth
        while True:
            hits = {n for n in self.dependents(modules, level) if n in self.test_files}
            if hits or level is None:
                break
            widened = {n for n in self.dependents(modules, level + 1)}
            if widened == set(self.dependents(modules, level)):
                break  # the closure stopped growing
            level += 1
        if name_match:
            for module in modules:
                stem = module.rsplit(".", 1)[-1].lstrip("_")
                if stem and stem != PACKAGE:
                    hits |= {t for t in self.test_files
                             if Path(t).stem == f"test_{stem}" or Path(t).stem.startswith(f"test_{stem}_")}
        return hits


@dataclass
class Decision:
    tier: str = "smoke"
    reasons: list[str] = field(default_factory=list)
    critical: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    areas: list[str] = field(default_factory=list)
    selected: set[str] = field(default_factory=set)
    transitive: set[str] = field(default_factory=set)

    def escalate(self, tier: str, reason: str) -> None:
        if TIERS.index(tier) > TIERS.index(self.tier):
            self.tier = tier
        self.reasons.append(reason)


def classify(changed: list[str], policy: Policy, repo: Repo, labels: list[str] = ()) -> dict:
    d = Decision()
    module_by_path = {rel: mod for mod, rel in repo.modules.items()}
    helper_by_path = {rel: name for name, rel in repo.helpers.items()}
    changed = sorted(set(changed))
    for path in changed:
        if any_match(path, policy.critical):
            d.critical.append(path)
            continue
        if path in module_by_path or path in helper_by_path:
            name = module_by_path.get(path) or f"helper:{helper_by_path[path]}"
            hits = repo.tests_for({name}, policy.import_depth, policy.name_match)
            d.selected |= hits
            d.transitive |= repo.tests_for({name}, None, policy.name_match)
            d.reasons.append(f"{path}: {len(hits)} test files selected")
            continue
        if path in repo.test_files:
            d.selected.add(path)
            continue
        if path.startswith(f"{SRC_ROOT.as_posix()}/") and path.endswith(".py"):
            # A new module nothing imports yet still has a home.
            d.reasons.append(f"{path}: new module, no importer yet")
            continue
        matched = [a for a in policy.areas if any_match(path, a.paths)]
        if not matched:
            if path.startswith(f"{TESTS_ROOT.as_posix()}/test_") and path.endswith(".py"):
                continue  # a deleted test file needs nothing
            d.unknown.append(path)
            continue
        for area in matched:
            if area.name not in d.areas:
                d.areas.append(area.name)
            mods = {m for m in area.modules if m in repo.modules}
            if mods:
                d.selected |= repo.tests_for(mods, policy.import_depth, policy.name_match)
                d.transitive |= repo.tests_for(mods, None, policy.name_match)
            d.selected |= {t for t in repo.test_files if any_match(t, area.tests)}
            if area.tests_mentioning:
                d.selected |= {t for t in repo.test_files
                               if any(tok in repo.text(t) for tok in area.tests_mentioning)}
    if d.critical:
        d.escalate("full", f"critical paths changed: {', '.join(d.critical)}")
    if d.unknown:
        d.escalate("full", f"no rule explains: {', '.join(d.unknown)}")
    full_labels = sorted(set(labels) & set(policy.full_labels))
    if full_labels:
        d.escalate("full", f"label {', '.join(full_labels)}")
    smoke = {t for t in repo.test_files if any_match(t, policy.smoke)}
    total = max(1, len(repo.test_files))
    fraction = len(d.selected) / total
    if d.tier != "full" and d.selected - smoke:
        if fraction > policy.full_fraction:
            d.escalate("full", f"selection covers {fraction:.0%} of test files (> {policy.full_fraction:.0%})")
        else:
            d.escalate("areas", f"{len(d.selected)} test files selected")
    if d.tier == "smoke":
        d.reasons.append("no test beyond smoke needed")
    tests = sorted(repo.test_files) if d.tier == "full" else sorted(d.selected | smoke)
    return {
        "schema": SCHEMA,
        "mode": "shadow",
        "tier": d.tier,
        "changed": changed,
        "critical": d.critical,
        "unknown": d.unknown,
        "areas": d.areas,
        "labels": sorted(labels),
        "selected_fraction": round(fraction, 4),
        "import_depth": policy.import_depth,
        # Shadow evidence: what the whole reverse import closure would select.
        "transitive_test_files": len(sorted(repo.test_files) if d.tier == "full" else d.transitive | d.selected | smoke),
        "test_files_total": len(repo.test_files),
        "tests": tests,
        "reasons": d.reasons,
    }


def changed_files(root: Path, base: str, head: str = "HEAD") -> list[str]:
    out = subprocess.run(["git", "diff", "--name-only", f"{base}...{head}"], cwd=root,
                         check=True, capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if line.strip()]


def check_policy(policy: Policy, repo: Repo) -> list[str]:
    """Rules that point at nothing on disk drift silently; name them."""
    tracked = subprocess.run(["git", "ls-files"], cwd=repo.root, check=True,
                             capture_output=True, text=True).stdout.splitlines()
    problems = []
    for pattern in policy.critical:
        if not any(glob_match(p, pattern) for p in tracked):
            problems.append(f"critical path matches no tracked file: {pattern}")
    for pattern in policy.smoke:
        if not any(glob_match(t, pattern) for t in repo.test_files):
            problems.append(f"smoke entry matches no test file: {pattern}")
    for area in policy.areas:
        for pattern in area.paths:
            if not any(glob_match(p, pattern) for p in tracked):
                problems.append(f"area {area.name}: path matches no tracked file: {pattern}")
        for module in area.modules:
            if module not in repo.modules:
                problems.append(f"area {area.name}: unknown module {module}")
        for pattern in area.tests:
            if not any(glob_match(t, pattern) for t in repo.test_files):
                problems.append(f"area {area.name}: test glob matches nothing: {pattern}")
        if not (area.modules or area.tests or area.tests_mentioning or area.smoke_only):
            problems.append(f"area {area.name}: selects no tests (add modules, tests, tests_mentioning or smoke_only)")
    return problems


def inventory(policy: Policy, repo: Repo) -> dict:
    """Phase 0: what the graph sees, and where a partial run would be blind."""
    per_module, closure = {}, {}
    for module in sorted(repo.modules):
        per_module[module] = len(repo.tests_for({module}, policy.import_depth, policy.name_match))
        closure[module] = len(repo.tests_for({module}, None, policy.name_match))
    total = len(repo.test_files)
    untested = sorted(m for m, n in per_module.items() if n == 0)
    wide = sorted(m for m, n in per_module.items() if n / max(1, total) > policy.full_fraction)
    wide_closure = sorted(m for m, n in closure.items() if n / max(1, total) > policy.full_fraction)
    return {
        "schema": SCHEMA,
        "test_files": total,
        "modules": len(repo.modules),
        "import_depth": policy.import_depth,
        "modules_without_selected_test": untested,
        "modules_selecting_over_full_fraction": wide,
        "modules_over_full_fraction_with_whole_closure": len(wide_closure),
        "test_files_per_module": per_module,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    ap.add_argument("--policy", type=Path, default=DEFAULT_POLICY)
    ap.add_argument("--base", help="git base ref; changed files are base...HEAD")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--files", nargs="*", help="changed paths instead of a git diff")
    ap.add_argument("--label", action="append", default=[], help="pull request label (repeatable)")
    ap.add_argument("--print-tests", action="store_true", help="print test paths, one per line")
    ap.add_argument("--check-policy", action="store_true")
    ap.add_argument("--inventory", action="store_true")
    ap.add_argument("--summary", type=Path, help="append a Markdown summary here (GITHUB_STEP_SUMMARY)")
    args = ap.parse_args(argv)

    root = args.root.resolve()
    policy = Policy.load(args.policy)
    repo = Repo(root)
    if args.check_policy:
        problems = check_policy(policy, repo)
        for p in problems:
            print(p)
        print(f"policy check: {len(problems)} problem(s)")
        return 1 if problems else 0
    if args.inventory:
        print(json.dumps(inventory(policy, repo), indent=2))
        return 0
    if args.files is not None:
        changed = args.files
    elif args.base:
        changed = changed_files(root, args.base, args.head)
    else:
        ap.error("give --base or --files")
    decision = classify(changed, policy, repo, args.label)
    if args.print_tests:
        print("\n".join(decision["tests"]))
    else:
        print(json.dumps(decision, indent=2))
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as fh:
            fh.write(f"### Tiered suite (shadow): `{decision['tier']}`\n\n")
            fh.write(f"- changed files: {len(decision['changed'])}\n")
            fh.write(f"- test files that would run: {len(decision['tests'])} of {decision['test_files_total']}\n")
            for reason in decision["reasons"][:30]:
                fh.write(f"- {reason}\n")
            fh.write("\nShadow mode: the required checks still run the full suite.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
