# Tiered test suite: inventory (Phase 0) and shadow classifier (Phase 1)

Goal: a small change should not wait for the whole suite on four operating
systems. The plan has three tiers:

| Tier | Runs | Target time |
|---|---|---|
| T1 smoke | the `[smoke]` list in `scripts/ci/policy.toml` | 1-3 min |
| T2 areas | smoke + the test files the change selects | 5-10 min |
| T3 full | everything, as `ci.yml` does today | ~25-35 min per OS |

Lint and gate evidence (G0) always run. **Nothing is enforced yet.** The
required checks still run the full suite on every pull request. The shadow
job only reports what it would have run.

## Phase 0 inventory (measured 2026-12-11, main at 5a1b813)

**Required checks** (branch protection on `main`): `Lint (undefined names)`,
`Gate evidence`, `Tests (Linux)`, `Tests (Linux, Textual 8)`, `Tests (macOS)`,
`Tests (Windows)`. Every `Tests (*)` job runs `pytest -m "not integration"`
over the whole suite. `Package (*)` waits for all of them.
`platform-parity.yml` (native contracts, 3 OS) and `ide-ci.yml` (only for
`ide/**`, informative) are separate and not required.

**Wall time of a green main run** (run 48720816688):

| Job | Minutes |
|---|---|
| Lint | 0.2 |
| Gate evidence | 0.1 |
| Tests (Linux, Textual 8) | 21.3 |
| Tests (macOS) | 24.5 |
| Tests (Linux) | 24.7 |
| Tests (Windows) | 34.9 |
| Package (after tests) | 1.6-2.8 |

End to end: about 38 minutes, bounded by Windows.

**Suite size:** 356 test files, 280 modules under `src/isycode`. A local
full run (Linux, Python 3.12) took 28 min 56 s for 3,334 passed and 183
skipped tests. Per-file times: see "Smoke list" below.

**Known noisy tests on main:** the last failed main runs failed in
timing-sensitive TUI tests (`test_gus_session.py::test_gus_window_and_settings_fit_80x24`,
`test_visual_tui.py::test_startup_splash_remains_in_chat_and_scrolls_away`).
Locally, `test_provider_key_dialog.py` (3 tests) fails on a machine with a
real provider key, on main as well; it passes in CI.

### What the import graph can and cannot do

The classifier reads the static import graph of `src/` and `tests/`
(including imports inside functions and `"isycode.x"` strings such as
monkeypatch targets).

- **Whole reverse closure:** for 231 of 280 modules it selects more than half
  of the test files. `isycode.tui` imports nearly every module, and most TUI
  tests import `isycode.tui`, so almost any change reaches them. That makes
  the closure useless for T2.
- **Direct importers (depth 1)** plus `test_<module>*.py`: median 3 test
  files per module, 90th percentile 16. One module (`isycode.__main__`) has
  no test at any depth; the package `isycode` itself selects everything, and
  its `__init__.py` is a critical path anyway.
- A module no test imports directly widens one level at a time until some
  test reaches it, instead of selecting nothing.

Depth 1 can miss a break that only shows through `isycode.tui`. That is the
question the shadow phase answers: every shadow decision reports both the
depth-1 selection and the closure size, and comparing them with the full
run's failures gives the miss rate.

## Phase 1: classifier (shadow)

- `scripts/ci/classify_changes.py`, policy in `scripts/ci/policy.toml`.
- Decision order: `[critical]` path → full; src module → its tests; test
  file → itself; test helper → tests that import it; other paths must match
  an `[[area]]`; **any path no rule explains → full**; a selection above
  `full_fraction` (50 %) → full; the label `ci:full` escalates; nothing
  lowers a tier.
- `--check-policy` fails when a policy entry points at nothing on disk;
  `tests/test_ci_classify_changes.py` runs it against this tree, so a rename
  that orphans a rule fails the suite.
- `.github/workflows/ci-tier-shadow.yml`: not required, `continue-on-error`.
  It writes the decision to the job summary, uploads `tier-decision.json` and
  `tier-tests.txt`, and times the selected tests on Linux.

### Local use

```bash
python3 scripts/ci/classify_changes.py --base origin/main             # decision as JSON
python3 -m pytest -q $(python3 scripts/ci/classify_changes.py --base origin/main --print-tests)
python3 scripts/ci/classify_changes.py --inventory                    # per-module counts
```

## Before any tier becomes binding (Phase 2+)

1. Collect shadow decisions from real pull requests and compare each one
   with the failures of the full run on the same commit. A failure in a test
   the decision left out is a miss.
2. If depth 1 misses, the next step is a measured map (per-test coverage of
   function bodies, not imports) instead of a wider static depth.
3. Only then make T1/T2 required on pull requests and keep T3 on `main`,
   on a merge queue or nightly, with the same required-check names.
