# Implementation Plan: runner-cli (Phase 02)

## Overview

Build the complete mutation testing pipeline — mutation runner, generation loop, reporter, and CLI — on top of Phase 01's mutant generator. The implementation covers all five pipeline phases: baseline validation, existing-test classification, LLM test generation, verification, and report writing with both `score_before` and `score_after`.
The implementation progresses bottom-up: data models first, then helpers, then the
execution loop, then the generation loop, then the reporter, then the CLI, then tests.
The existing Phase 01 files (`stake/mutator.py`, `stake/verifier.py`, `stake/__init__.py`,
`tests/test_mutator.py`, `tests/test_verifier.py`) remain unchanged.

## Tasks

- [x] 1. Update `.gitignore` with cache and secrets entries
  - Append `.stake_cache/` to `.gitignore` if not already present
  - Confirm `.env` is already present (it is); do not duplicate it
  - _Requirements: [Req 15.1]_

- [x] 2. Define the `MutantResult` dataclass in `stake/runner.py`
  - Create `stake/runner.py` with the `MutantResult` dataclass containing all 12
    fields: `record`, `status`, `duration_seconds`, `original_source`,
    `mutant_source`, `module_name`, `target_path`, `project_root`,
    `function_source`, `existing_tests`, `new_test`, `rejected_candidates`
  - Add the `BaselineFailureError` exception class; diagnostics are available through `str(error)`
  - Use `from __future__ import annotations` and `@dataclass` from `dataclasses`
  - Import `MutantRecord` from `stake.mutator`
  - `new_test` defaults to `None`; `rejected_candidates` defaults to `field(default_factory=list)`
  - _Requirements: [Req 6.1], [Req 6.2], [Req 6.3], [Req 6.4], [Req 14.1], [Req 4.8], [Req 4.9]_

- [x] 3. Implement `_derive_module_name` in `stake/runner.py`
  - Accept `(target_path: Path, project_root: Path) -> tuple[str, bool]`
  - Resolve both paths; compute `rel = target_path.relative_to(project_root)`
  - Strip a leading `src` component for src-layout projects
  - Walk up the directory chain verifying each component has `__init__.py`;
    if any is missing return `(stem, True)` (ambiguous)
  - Return `(".".join(pkg_parts + [stem]), False)` for unambiguous packages
  - Return `(stem, False)` for standalone modules at the root
  - Return `(stem, True)` when the target is not under project_root
  - _Requirements: [Req 5.1], [Req 5.2], [Req 5.3], [Req 5.5]_

- [x] 4. Implement `_extract_function_source` in `stake/runner.py`
  - Accept `(original_source: str, function_name: str, ast_path: list | None = None) -> str`
  - Return `original_source` immediately when `function_name == "<module>"`
  - Parse with `ast.parse`; on `SyntaxError` return `original_source`
  - Use the mutation structural path to select the innermost matching function, including decorators; fall back to the whole source when a name alone is ambiguous
  - Slice the original source from the first decorator (or function definition) through `node.end_lineno`
  - Return `original_source` as the fallback when the function is not found
  - _Requirements: [Req 14.2]_

- [x] 5. Implement `_read_test_files` in `stake/runner.py`
  - Accept `(test_dir_path: Path) -> str`
  - Glob for `test_*.py` and `*_test.py` under `test_dir_path` recursively
  - Read each selected file with `tokenize.open`, honoring encoding declarations; prune excluded files and virtual environments, and sort by path for determinism
  - Join with `"\n\n"` and return the concatenated text
  - Return `""` when no matching files are found
  - _Requirements: [Req 14.3]_

- [x] 6. Implement `_make_env` in `stake/runner.py`
  - Accept `(temp_copy_root: str) -> dict[str, str]`
  - Include `PATH`, `PYTHONDONTWRITEBYTECODE`, `PYTHONPATH` (temporary src directory then temporary root), and `PYTEST_DISABLE_PLUGIN_AUTOLOAD`; allow Windows startup variables only when present
  - Do not forward host credentials, `PYTHONPATH`, or pytest options; the platform variables are required for Windows subprocess startup
  - _Requirements: [Req 3.1], [Req 3.2]_

- [x] 7. Implement `_parse_junit_xml` in `stake/runner.py`
  - Accept `(report_path: Path) -> tuple[str, str]`
  - Parse with `xml.etree.ElementTree`; locate `<testsuite>` whether it is the root or a child
  - Read integer attributes `tests`, `errors`, `failures` (default `0`)
  - Apply this classification table in order:
    - `tests == 0`, entirely skipped tests, or `errors > 0` → `("error", ...)`
    - `failures > 0` with only assertion failures → `("killed_by_existing", ...)`; runtime failures → `error`
    - else → `("survived", "all tests passed")`
  - Inspect every leaf suite, require executed tests and clean assertion failures, handle malformed XML, and reconcile classification with the subprocess exit code
  - _Requirements: [Req 4.1], [Req 4.2], [Req 4.3], [Req 4.4], [Req 4.5]_

- [x] 8. Implement `_run_pytest_on_copy` in `stake/runner.py`
  - Accept `(tmp_root: Path, test_dir: str, timeout: int, target_rel: Path | None = None) -> tuple[str, str]`
  - Invoke pytest with a fresh JUnit report, cleared host path/addopts overrides, and no cache provider. When the target is known, use a lightweight bootstrap with a session-end import guard to reject the original checkout
  - Call `subprocess.run(cmd, cwd=str(tmp_root), env=env, capture_output=True, text=True, timeout=timeout, shell=False)`
  - Catch `subprocess.TimeoutExpired` → return `("timeout", "subprocess timed out")`
  - If the JUnit XML file does not exist after the run → return `("error", "pytest produced no JUnit XML report")`
  - Reject interrupted/internal/usage/no-tests exit codes; otherwise delegate to `_parse_junit_xml` and require matching exit status. Reject imports of the target from outside the temporary copy
  - _Requirements: [Req 2.6], [Req 3.1], [Req 4.3]_

- [x] 9. Implement `_copy_project` helper in `stake/runner.py`
  - Accept `(project_root: Path, tmp_path: Path) -> None`
  - Use `shutil.copytree` with shared exclusions for credentials, `.env*`, private keys, caches, virtual environments (including custom names detected by `pyvenv.cfg`), build artifacts, and symlinks. Never copy into a destination under the original project
  - _Requirements: [Req 2.1], [Req 2.3], [Req 2.4]_

- [x] 10. Implement `_run_baseline` helper in `stake/runner.py`
  - Accept `(project_root, target_path, original_source, test_dir, timeout)`
  - Create a `tempfile.TemporaryDirectory`, copy the project via `_copy_project`
  - Keep the target's copied bytes unchanged, preserving its source encoding
  - Call `_run_pytest_on_copy`; if `status != "survived"` raise `BaselineFailureError`
  - Temp directory is cleaned up by the context manager on both success and exception
  - _Requirements: [Req 1.1], [Req 1.2], [Req 1.3], [Req 1.4], [Req 1.5]_

- [x] 11. Implement `_run_one_mutant` helper in `stake/runner.py`
  - Accept `(record: MutantRecord, target_path, project_root, test_dir, timeout) -> str`
  - Create a `tempfile.TemporaryDirectory`, copy the project via `_copy_project`
  - Overwrite only `tmp_path / rel` (never the original) with `record.mutated_source`
  - Call `_run_pytest_on_copy` and return the status string
  - Temp directory is cleaned up by the context manager regardless of outcome
  - _Requirements: [Req 2.1], [Req 2.2], [Req 2.3], [Req 2.5]_

- [x] 12. Implement the public `run_mutants()` API in `stake/runner.py`
  - Signature: `run_mutants(mutants, target_path, project_root, test_dir="tests/", timeout=30, module_name=None, max_attempts=3, mock=None) -> list[MutantResult]`
  - Read original source with `tokenize.open`; validate positive limits, target/test containment, dotted module names, and unique mutant IDs before executing anything
  - If `module_name` is `None`, call `_derive_module_name` and emit a stderr warning when the flag is `True`
  - Resolve `mock = os.environ.get("STAKE_MOCK") == "1"` when `mock is None`
  - Call `_read_test_files(project_root / test_dir)`
  - Call `_run_baseline`; let `BaselineFailureError` propagate
  - For each `MutantRecord` measure wall-clock time with `time.monotonic()`, call `_run_one_mutant`, call `_extract_function_source`, and build the `MutantResult`
  - If `status == "survived"`, call `_run_generation_loop(result, max_attempts, mock)`
  - Print one progress line per mutant to stdout: `[{n}/{N}] Testing mutant {record.mutant_id} ... {outcome_word}`
    where `outcome_word` is `killed` for `killed_by_existing`, `killed (by stake)` for `killed_by_stake`, `survived (possibly equivalent)` for `possibly_equivalent`, otherwise the status string
  - Return the full `list[MutantResult]` — `target_path` and `project_root` stored as `.resolve()` on each result
  - Never modify any file in the original `project_root`
  - _Requirements: [Req 1.1], [Req 2.2], [Req 5.4], [Req 5.5], [Req 6.1], [Req 6.2], [Req 6.3], [Req 6.4], [Req 8.3], [Req 16.5], [Req 16.7]_

- [x] 13. Implement `_run_generation_loop` in `stake/runner.py`
  - Import `generate_test` from `stake.generator` and `verify` from `stake.verifier`; also import `GeneratorError` from `stake.generator`
  - Accept `(result: MutantResult, max_attempts: int, mock: bool, timeout: int = 30) -> None` (mutates `result` in place)
  - Loop up to `max_attempts` times:
    - Call `generate_test(module_name, function_name, function_source, existing_tests, original, mutated, line_number, mock=mock)` using fields from `result.record` and `result`
    - Catch `GeneratorError`: append `{"test": "", "reason": str(exc)}` to `result.rejected_candidates` and `continue`
    - Call `verify(original_source, mutant_source, test_code, module_name, target_function)` using `result.record.function_name` as `target_function`
    - If `verify_result.accepted`: set `result.status = "killed_by_stake"`, set `result.new_test = test_code`, return immediately
    - Else: append `{"test": test_code, "reason": verify_result.reason}` to `result.rejected_candidates`; classify Verifier infrastructure rejection as `error`. Pass the configured timeout to `verify`
  - Stop on repeated identical cached candidates without verifying or recording them twice. After distinct rejected tests set `possibly_equivalent`; Generator-only failures leave the confirmed existing-test survivor as `survived` with the errors recorded
  - Only called for mutants with `status == "survived"`
  - _Requirements: [Req 4.8], [Req 4.9], [Req 4.10], [Req 4.11], [Req 16.1], [Req 16.2], [Req 16.3], [Req 16.4], [Req 16.5], [Req 16.6]_

- [x] 14. Checkpoint — verify runner module
  - Post-merge validation at `503f04bdb72a342002e69d456dbb820c8fe8d59c`: all 248 tests, including runner integration tests, pass individually on Windows with Python 3.10–3.14.
  - Ensure all tests pass, ask the user if questions arise.

- [x] 15. Implement `write_report()` in `stake/reporter.py`
  - Create `stake/reporter.py`
  - Signature: `write_report(results, target_path, project_root, output_path) -> None`
  - Compute `killed = sum(1 for r in results if r.status == "killed_by_existing")`
  - Compute `killed_by_stake = sum(1 for r in results if r.status == "killed_by_stake")`
  - Compute `score_before = round(killed / len(results), 2) if results else 0.0`
  - Compute `score_after = round((killed + killed_by_stake) / len(results), 2) if results else 0.0`
  - Use a relative POSIX target path; reject duplicate IDs and unknown statuses
  - Build the mutants list with fields in this exact order: `id`, `function`, `line`,
    `operator`, `original`, `mutated`, `status`, `new_test`, `rejected_candidates`
  - Set `new_test` from `r.new_test` (may be `None`) and `rejected_candidates` from `r.rejected_candidates` (may be `[]`)
  - Serialise with `json.dumps(report, indent=2)`
  - Write atomically through a unique `NamedTemporaryFile` in the destination directory and `os.replace`; clean up the temporary file on failure without touching unrelated `.tmp` files
  - _Requirements: [Req 7.1], [Req 7.2], [Req 7.3], [Req 7.4], [Req 7.5], [Req 7.6], [Req 7.7], [Req 7.8], [Req 7.9], [Req 7.10]_

- [x] 16. Implement `stake/cli.py` with `main()` and `_discover_targets()`
  - Create `stake/cli.py` using only `argparse` (no third-party CLI frameworks)
  - Define `main()` as the `stake hunt` entry point
  - Register `hunt` subparser with positional `target` and optional `--root`, `--tests`, `--timeout`, `--output`, `--module`, `--attempts`
  - Implement `_discover_targets(directory)` with the exclusion patterns:
    `EXCLUDE_DIRS = {".git", ".kiro", "__pycache__", ".pytest_cache", ".venv", "venv", "env", ".stake_cache"}`
    and `EXCLUDE_INFRA = {"mutator.py", "verifier.py", "__init__.py"}`; skip `test_*.py` / `*_test.py` names
  - In `main()`: validate target exists; resolve project root; call `generate_mutants`; call `run_mutants`
    (passing `module_name=args.module`, `max_attempts=args.attempts`, `mock` from env); call `write_report`; print summary and exit with the correct code
  - Summary includes both scores as percentages, counts genuine survivors separately from unresolved `error`/`timeout` outcomes, and exits nonzero for unresolved outcomes
  - Catch `BaselineFailureError` → print to stderr, exit 1
  - Catch `FileNotFoundError`, `PermissionError`, `SyntaxError` on target → print to stderr, exit 1
  - Reject directory targets explicitly for the single-file MVP. Exit 0 on successful evaluation even when genuine mutants survive; support both the installed console script and `python -m stake.cli`
  - Do not print environment variable values, API keys, or file contents at any verbosity level
  - _Requirements: [Req 8.1], [Req 8.2], [Req 8.3], [Req 8.4], [Req 8.5], [Req 8.6], [Req 8.7], [Req 8.8], [Req 8.9], [Req 3.3], [Req 10.1], [Req 10.2], [Req 10.3]_

- [x] 17. Register the CLI entry point in `pyproject.toml`
  - Add `[project.scripts]` section: `stake = "stake.cli:main"`
  - Confirm `[project.optional-dependencies] test` already lists `pytest` and `hypothesis`; add `hypothesis` if missing
  - Confirm `requires-python = ">=3.10"` is unchanged and declare pytest as a runtime dependency for subprocess execution
  - _Requirements: [Req 8.7], [Req 9.2], [Req 9.3], [Req 9.4]_

- [x] 18. Create test fixture files
  - Create `tests/fixtures/__init__.py` (empty, so the fixtures directory is a package)
  - Create `tests/fixtures/calc.py` with exactly:
    ```python
    def add(a, b):
        return a + b

    def is_adult(age):
        return age >= 18

    def clamp(value, lo, hi):
        if value < lo:
            return lo
        if value > hi:
            return hi
        return value
    ```
  - Create `tests/fixtures/test_calc.py` with `from calc import add, is_adult, clamp` and
    tests `test_add`, `test_is_adult_boundary` (checks age 18 and 17), `test_clamp`
    (checks middle, below-lo, above-hi)
  - _Requirements: [Req 11.13], [Req 11.14]_

- [x] 19. Write unit tests in `tests/test_runner.py`
  - [x] 19.1 `TestBaselineRun` — baseline passes → runner proceeds; baseline fails → `BaselineFailureError` raised, no mutant run
    - Patch `subprocess.run`; stub JUnit XML with fixture helper
    - _Requirements: [Req 11.1], [Req 11.2]_
  - [x] 19.2 `TestMutantStatusClassification` — one test for each status: `killed_by_existing`, `survived`, `timeout`, `error`
    - `killed`: XML has `failures > 0`; `survived`: all pass; `timeout`: `subprocess.TimeoutExpired`; `error`: no XML produced
    - _Requirements: [Req 11.3], [Req 11.4], [Req 11.5], [Req 11.6]_
  - [x] 19.3 `TestMutantIsolation` — original file content unchanged after full `run_mutants` call; all temp dirs removed on success and on exception
    - Use real filesystem with a small temp project (no subprocess patching needed)
    - _Requirements: [Req 11.7], [Req 11.8], [Req 11.9]_
  - [x] 19.4 Module-name derivation tests cover standalone files, packages, src-layout, package initializers, and ambiguous derivation; a focused API check verified that an explicit module override is retained and skips automatic derivation
    - _Requirements: [Req 11.10]_
  - [x] 19.5 `TestSubprocessEnv` — env contains only the execution allowlist, including required Windows startup variables and disabled automatic plugin loading; no key matching `KEY`, `SECRET`, `TOKEN`, or `PASSWORD`; `PYTHONPATH` uses the temporary src directory and root, never the original project
    - Inspect the dict returned by `_make_env`
    - _Requirements: [Req 11.11], [Req 11.12]_
  - [x] 19.6 `TestFunctionSourceExtraction` — normal function body extracted correctly; `function_name == "<module>"` returns full source; unknown function name returns full source
    - _Requirements: [Req 11.16], [Req 11.17]_
  - [x] 19.7 `TestExistingTests` — `existing_tests` field on `MutantResult` contains the text of the test file
    - _Requirements: [Req 11.18]_
  - [x] 19.8 `TestGeneratorIntegrationSurface` — all fields needed by `generate_test()` are present and non-empty on a `MutantResult`; calling `generate_test()` with `STAKE_MOCK=1` does not raise
    - Set `os.environ["STAKE_MOCK"] = "1"` for this test
    - _Requirements: [Req 11.19]_
  - [x] 19.9 `TestClassificationProperties` — property test: for any `(tests ≥ 1, failures, errors)` triple `_parse_junit_xml` returns exactly one of the four status strings and never maps non-kill outcomes to `killed_by_existing`
    - Use `hypothesis.given(integers(min_value=1, max_value=50), integers(0, 5), integers(0, 5))` with 100 examples
    - Write a fake XML file in a temp dir so `_parse_junit_xml` can be called directly
    - Annotate: `# Feature: runner-cli, Property 4`
    - _Requirements: [Req 12.1], [Req 4.5]_
  - [x] 19.10 `TestGenerationLoop` — verify accepted: `status == "killed_by_stake"` and `new_test` populated; mock mode passes `mock=True` to `generate_test()`
    - Patch `stake.runner.generate_test` and `stake.runner.verify`; set `STAKE_MOCK=1`
    - _Requirements: [Req 11.20], [Req 11.21]_
  - [x] 19.11 `TestGenerationLoopExhausted` — all `max_attempts` rejected: `status == "possibly_equivalent"`, `rejected_candidates` contains all attempted pairs
    - Patch `verify` to always return `accepted=False`
    - _Requirements: [Req 11.22]_
  - [x] 19.12 `TestGeneratorError` — `GeneratorError` counts as a failed attempt; recorded in `rejected_candidates` with empty `test` field; does not abort the run
    - Patch `generate_test` to raise `GeneratorError`; assert the exact recorded reasons and that the confirmed existing-test survivor remains `survived` when no candidate was produced
    - _Requirements: [Req 11.23]_
  - [x] 19.13 `TestMockMode` — `STAKE_MOCK=1` causes `generate_test` to be called with `mock=True`
    - _Requirements: [Req 11.20], [Req 16.5]_

- [x] 20. Write unit tests in `tests/test_reporter.py`
  - [x] 20.1 `TestReporterUnit` — field order matches contract; `new_test` is populated or `null`; `rejected_candidates` matches; atomic write (no `.tmp` file left behind)
    - _Requirements: [Req 7.2], [Req 7.4], [Req 7.7]_
  - [x] 20.2 `TestScoreBefore` — `score_before = 0.0` for empty list; `1.0` when all killed; `0.5` for half; value always in `[0.0, 1.0]`
    - _Requirements: [Req 7.5]_
  - [x] 20.3 `TestScoreAfter` — `score_after = 0.0` for empty list; `score_after >= score_before`; includes `killed_by_stake` count; value always in `[0.0, 1.0]`
    - _Requirements: [Req 7.5]_
  - [x] 20.4 `TestReporterProperties` — Hypothesis property test covering three invariants:
    - `test_report_properties` checks score ranges: `score_before` and `score_after` ∈ `[0.0, 1.0]` for any status list — annotate `# Feature: runner-cli, Property 5` — _Requirements: [Req 12.1]_
    - The same property checks valid JSON: `json.loads` succeeds for any result list — annotate `# Feature: runner-cli, Property 6` — _Requirements: [Req 12.3]_
    - The same property checks ID uniqueness: all `id` values in report are unique for any result list — annotate `# Feature: runner-cli, Property 7` — _Requirements: [Req 12.4]_
    - Use `hypothesis.given` with `max_examples=100`; build distinct-ID `MutantResult` stubs from generated status lists; include all six status values in the strategy
    - _Requirements: [Req 12.1], [Req 12.3], [Req 12.4]_
  - [x] 20.5 `TestEmptyList` — `score_before = 0.0`, `score_after = 0.0`, and `mutants = []` for an empty result list
    - _Requirements: [Req 12.2]_

- [x] 21. Write unit and integration tests in `tests/test_cli.py`
  - [x] 21.1 `TestCLIParsing` — argparse: missing target → non-zero exit; default values for `--timeout`, `--tests`, `--output`, `--attempts`
    - _Requirements: [Req 8.1], [Req 8.2]_
  - [x] 21.2 `TestCLIExitCodes` — nonexistent target file → exit 1; baseline failure → exit 1; successful run → exit 0
    - Patch `run_mutants` and `generate_mutants` as needed
    - _Requirements: [Req 8.5], [Req 8.6]_
  - [x] 21.3 `TestCLISummaryOutput` — stdout contains total, killed, survived, `score_before` percentage, `score_after` percentage, and report path after a successful run
    - _Requirements: [Req 8.4]_
  - [x] 21.4 `TestCLIProgressLines` — progress lines match `[{n}/{N}] Testing mutant {id} ... {outcome}`; `killed_by_stake` → `killed (by stake)`; `possibly_equivalent` → `survived (possibly equivalent)`
    - _Requirements: [Req 8.3]_
  - [x] 21.5 `TestDiscoverTargets` — `_discover_targets` excludes test files, `__pycache__`, `.git`, `.kiro`, venvs, egg-info, and infra files (`mutator.py`, `verifier.py`, `__init__.py`)
    - _Requirements: [Req 10.1], [Req 10.3]_
  - [x] 21.6 Integration test `test_cli_end_to_end` — invoke `main()` via `subprocess.run` on `tests/fixtures/calc.py` using `tests/fixtures/` as the test dir with `STAKE_MOCK=1`; assert `report.json` is valid JSON with correct `score_before`, `score_after`, and status values
    - _Requirements: [Req 11.14]_

- [x] 22. Write integration test `test_generate_run_report` in `tests/test_runner.py`
  - Call `generate_mutants("tests/fixtures/calc.py")` → `run_mutants(...)` with `mock=True` → `write_report(...)` without any subprocess mocking
  - Assert: report is valid JSON; `score_before ∈ [0.0, 1.0]`; `score_after ∈ [0.0, 1.0]`; every mutant has a status from the allowed set; original `calc.py` unchanged; all temp dirs cleaned up
  - _Requirements: [Req 11.13], [Req 11.24]_

- [x] 23. Write verifier compatibility regression tests in `tests/test_runner.py`
  - The implemented tests use the real Verifier and derived module names. Standalone and dotted-package compatibility pass on every tested version, including Python 3.10 and 3.14 on Windows. Aila's Windows environment and package-directory fixes in `840dacb` resolve the previous compatibility failures; all six added regression tests pass.
  - `TestRealVerifierIntegration` with two layout cases:
    - Standalone: derive module name for `calc.py` at a temp root → pass to `verifier._run_pytest` with `CALC_SOURCE` and a trivial test → assert status is `"passed"` (not `"no_tests"` or `"error"`)
    - Package: create `tmp/mypkg/__init__.py` + `tmp/mypkg/utils.py` → derive module name → same assertion
  - _Requirements: [Req 13.1], [Req 13.2]_

- [ ] 24. Write regression test in `tests/test_runner.py` asserting existing suites still pass
  - Explicit regression execution is successful: `pytest tests/test_mutator.py tests/test_verifier.py -q --tb=short` ran in a subprocess on Python 3.10 with exit code 0 and 116 passed. Both suites also pass within the full matrix on Python 3.10–3.14.
  - The proposed persistent subprocess wrapper test in `tests/test_runner.py` is still missing. Keep this implementation task unchecked: a successful explicit run verifies current behavior but does not add the requested regression test.
  - Run `pytest tests/test_mutator.py tests/test_verifier.py` via `subprocess.run` and assert exit code 0
  - _Requirements: [Req 11.15]_

- [x] 25. Final checkpoint — full suite green, CLI smoke test
  - The full 248-test suite passes on each tested Python version. Installed CLI execution outside the repository and the end-to-end mock pipeline pass; the generated report's JSON structure, field order, unique IDs, statuses, and exact scores were verified. The Latin-1 limitation and live Gemini validation remain separate outstanding items below.
  - Ensure all tests pass, ask the user if questions arise.

- [x] 26. Function-level mutation filtering (`--function`)
  - All acceptance criteria of Requirement 17 are satisfied and validated. The earlier Verifier false-positive blocker is resolved by merged PR #6 and verified below.
  - [x] 26.1 Add function filtering to the mutator in `stake/mutator.py`
    - Add `function_name` (default `None`) to `generate_mutants`, a structural `function_node` selection in `ASTWalker`, and `_find_function`
    - Only candidates owned by the exact selected function are built; unrelated candidates are counted, preserving ordinary-case full-run IDs with the documented compile-drop exception
    - _Requirements: [Req 17.2], [Req 17.3], [Req 17.4], [Req 17.5], [Req 17.6], [Req 17.7], [Req 17.8], [Req 17.9], [Req 17.10], [Req 17.11], [Req 17.12], [Req 17.13]_
  - [x] 26.2 Add the `--function NAME` argument to `stake hunt` in `stake/cli.py`
    - Pass the value to `generate_mutants`
    - Print a stderr note when the function has no eligible mutations
    - _Requirements: [Req 17.1], [Req 17.14], [Req 17.15], [Req 17.16], [Req 17.17], [Req 17.18]_
  - [x] 26.3 Maintain `tests/test_function_filter.py` with original and adversarial regressions
    - Cover parsing, restriction to one function, exclusion of unrelated and module-level mutants, missing function, no-mutation function, duplicate and same-method-in-two-classes ambiguity, async, nested, unchanged behaviour when omitted, and equality of records with a full run
    - Retain the 120-function construction spy and scoped pipeline tests; add 25 adversarial cases covering structural ownership, decorators/defaults/annotations, nested and async definitions, methods, duplicate names at different depths, invalid names, Unicode source slicing, and the ID-rank tradeoff. A 500-function test verifies that exactly three selected complete sources are constructed and compiled
    - _Requirements: [Req 17.1], [Req 17.3], [Req 17.5], [Req 17.6], [Req 17.7], [Req 17.10], [Req 17.11], [Req 17.12], [Req 17.13], [Req 17.14], [Req 17.15], [Req 17.16], [Req 17.18]_
  - [x] 26.4 Validate audited corrections across Python versions
    - After merging origin/main (including PR #6), the complete suite is 319 passed, 0 failed, 0 skipped on each of Python 3.10.22, 3.11.18, 3.12.16, 3.13.18, 3.14.3 and 3.15.2 on Windows (295 earlier cases + 5 Verifier assertion-only tests from PR #6 + 5 mutant-crash regression + 10 numeric-tweak regression + 4 runner-diagnostics regression). Previously recorded: 295 passed before these additions
    - No live Gemini calls; exact library releases are tested outside the repository
    - _Requirements: [Req 17.1]-[Req 17.18]_
  - [x] 26.5 Record Requirement 17 in `requirements.md` and the design section in `design.md`
    - _Requirements: [Req 17.1]-[Req 17.18]_
  - [x] 26.6 Add the Verifier false-positive regression `tests/test_verifier_mutant_crash.py`
    - 5 tests using the real Verifier; `stake/verifier.py` is unmodified. Original `def chosen(x): return x + 1`; the mutant raises `ValueError("assertion crash, not a failed assertion")`; the candidate is `assert chosen(1) == 2`
    - The candidate passes on the original; the mutant raises ValueError, not AssertionError; the real Verifier rejects with "mutant run was not a clean assertion failure (error: failed without an assertion)"; a genuine assertion-failing mutant is still accepted
    - The same reproduction against the pre-fix Verifier (commit 503f04b) returned `accepted=True`, so the test discriminates
    - _Requirements: [Req 17], Verifier contract_
  - [x] 26.7 Fix `numeric_tweak` negative results in `stake/mutator.py` and add `tests/test_numeric_tweak_negative.py`
    - 10 tests, including a Hypothesis property. A tweak such as 0 to -1 was stored as a bare negative Constant, so `0 ** 2` became `-1 ** 2` (-1) instead of `(-1) ** 2` (1); `0.5 ** 2`, `0 .bit_length()` and `0.5 .is_integer()` were also wrong
    - Negative results are now emitted as `UnaryOp(USub, Constant(magnitude))`. 6 of the 10 tests fail on the unfixed code and all pass with the fix
    - _Requirements: Mutator Req 5.6-5.8_
  - [x] 26.8 Make the two CLI subprocess tests in `tests/test_cli.py` independent of an editable install
    - Launch the CLI with the checkout on PYTHONPATH (`_cli_env`). Reproduced in a clean venv without `stake` installed: exactly those 2 tests failed with "No module named 'stake'" and 23 others passed; after the change all 25 pass there. The Runner's stripped child environment is unchanged
  - [x] 26.9 Add an actionable diagnostic in `stake/runner.py` when the isolated pytest subprocess cannot import pytest
    - Add `tests/test_runner_diagnostics.py` (4 tests). Previously the CLI said "pytest produced no JUnit XML report. Fix the existing test suite", which blamed the project's tests. Classification is unchanged (`error`, never a kill)
    - _Requirements: [Req 3.5], [Req 3.6], [Req 3.7]_
  - Integration limitations confirmed independently:
    - Resolved: the Verifier false-positive (a crashing mutant counted as a kill because the failure metadata contained the substring `assert`) was fixed upstream in merged PR #6. Verified with the real Verifier: the pre-fix Verifier returned accepted=True for the crashing mutant, the current one returns accepted=False with 'mutant run was not a clean assertion failure (error: failed without an assertion)', and a genuine assertion failure is still accepted. `stake/verifier.py` was not modified in this branch.
    - Mutation generation for the approved library targets, run outside the repository on Python 3.12 against the exact releases more-itertools 11.2.1, boltons 26.2.0 and simpleeval 1.0.8: `more_itertools/recipes.py::matmul` 2 mutants (numeric_tweak, line 1050); `more_itertools/more.py::outer_product` 0 mutants; `boltons/strutils.py::asciify` 1 (condition_negation, line 442); `simpleeval.py::safe_power` 4 (arithmetic_swap, comparison_flip, condition_negation, lines 454 and 456). Filtered records are identical to the full-file run. Filtering takes about 0.2-0.4 s per function; the full-file run takes 7.4 s (simpleeval, 142 mutants), 31 s (strutils, 419), 37 s (recipes, 537) and 449 s (more.py, 1512). `matmul` was assumed to be more-itertools' recipe of that name, standing in for `outer_product`; the request did not name the library.
    - Exact releases were inspected and tested outside the repository on Python 3.12: more-itertools 11.2.1 `outer_product` has no eligible sites (0 mutants), boltons 26.2.0 `asciify` has 1, and simpleeval 1.0.8 `safe_power` has 4. The extracted, unchanged upstream outer-product test class passes 1 test; shipped boltons string tests pass 27 and simpleeval basic tests pass 14. The entire more-itertools test file exceeded a 60-second baseline limit; the focused class succeeds.
    - `outer_product` cannot demonstrate mutation-score improvement under the four existing operators. more-itertools 11.2.1 also declares Python >=3.11. Its full module imports `.recipes`, which the standalone Verifier does not copy, so direct candidate verification fails to import even on a supported version. Selecting another eligible target or expanding operators/dependency support requires separate work.
    - Mock integration against the existing string suite leaves the asciify mutant possibly equivalent (0.0 before/after). Against simpleeval's basic suite, safe_power has 1 existing kill, 2 possible equivalents and 1 runtime error (0.25 before/after); the error is never counted as a kill. Controlled valid candidate tests were accepted by the real Verifier for asciify and a safe_power boundary after converting the unexpected exception into an assertion failure. These checks make no live Generator calls.
    - Installed CLI execution outside the repository with `--function is_adult` produces exactly 3 selected mutants, 1.0 before/after scores, unique IDs and the unchanged report contract. Unfiltered records were independently compared with main on an adversarial source corpus and remain identical.
    - The ID-suffix limitation remains explicit in Requirement 17: exact legacy accepted-index equality, zero unrelated compilation, and unchanged unfiltered IDs cannot all be guaranteed without a prior full-run cache. Structural sites, mutation contents and complete sources agree; repeated filtered IDs remain deterministic and unique.
    - The previously confirmed Latin-1 Verifier cookie limitation was reproduced again. Methods and nested functions can be selected lexically, but the Generator's simple `from module import function` prompt and the standalone Verifier do not provide a general execution strategy for them or dependency-heavy modules. Live Gemini validation remains outside this audit; no paid calls were made. Genuine activity records and protected modules were preserved.

## Notes

- All test-related sub-tasks (19.x, 20.x, 21.x) are mandatory; none are marked optional per the task ordering constraints.
- Every component task references the specific requirements clause(s) it satisfies.
- `stake/generator.py` is a required import in `stake/runner.py` (task 13). It exists from Phase 01.
- Never modify `stake/mutator.py`, `stake/verifier.py`, `stake/__init__.py`, or the Phase 01 test files. Phase 02 tests are maintained alongside their modules.
- The `.env` entry already exists in `.gitignore`; task 1 only adds `.stake_cache/`.
- The subprocess allowlist deliberately extends the original three-variable design with Windows startup variables and disabled plugin autoload. It still excludes credentials and host pytest/Python path overrides.
- All generation loop tests must use `STAKE_MOCK=1` or `mock=True` to avoid requiring a live Gemini API key.
- Known limitation of `--function` (Requirement 17): mutant IDs equal a full run unless a mutant before the selected function would have been dropped by compile validation in the full run.

### Validation and integration limitations

Post-merge validation of `503f04bdb72a342002e69d456dbb820c8fe8d59c` on Windows with `STAKE_MOCK=1`, using the existing per-version editable environments. Each Python version ran the complete suite independently:

| Python | Passed | Failed | Skipped |
| --- | ---: | ---: | ---: |
| 3.10.22 | 248 | 0 | 0 |
| 3.11.18 | 248 | 0 | 0 |
| 3.12.16 | 248 | 0 | 0 |
| 3.13.18 | 248 | 0 | 0 |
| 3.14.3 | 248 | 0 | 0 |

All 248 tests pass on each version with no failures, skips, or expected-failure markers concealing regressions. Previously failing Windows subprocess, standalone-module, dotted-package, and generated-boundary-test integration checks now pass. This confirms compatibility of the current suite across Python 3.10–3.14 on Windows. Other operating systems were not executed. The separately reproduced Latin-1 limitation is not covered by this green suite.

- The latest upstream hook, Graveyard page, and sample report were merged intact. The existing steering fields and committed Phase 02 report structure are preserved. `error` and `timeout` are explicit Phase 02 statuses, are never renamed to survivors or counted as kills, and remain in the total-mutant denominator required by the contract. The current Graveyard page displays these as unknown statuses; its owner must handle them before frontend acceptance.
- Clean editable installs were created for Python 3.10–3.14. An isolated source distribution and wheel build, a wheel installation without the test extra, and installed console execution outside the repository were verified. pytest is a runtime dependency because the runner invokes it in subprocesses.
- The post-merge installed CLI mock run succeeded outside the repository: 8 mutants, 6 existing-test kills, 2 possibly equivalent mutants, 0 unresolved outcomes, and scores of 0.75 before and after. The Generator mock deliberately produces weak tests. A controlled experiment on Python 3.14 used a deterministic Generator test double and the real Verifier: the generated `is_adult(18)` boundary test was accepted, the mutant became `killed_by_stake`, and the score improved from 0.0 to 1.0 (0% to 100%). Original project bytes were preserved. This controlled result does not constitute live Gemini validation.
- Live Gemini validation remains pending and is being handled by Aila. No live Gemini or paid API calls were made during the post-merge validation.
- A separate post-merge real-Verifier check reconfirmed the Latin-1 source-cookie limitation: `_write_module` writes decoded source as UTF-8 without adjusting a retained Latin-1 cookie. A codepoint probe confirmed `café` becomes `cafÃ©`, causing a valid generated test to fail on the original. The runner preserves original bytes and handles declared encodings correctly for existing-suite execution. Recommended follow-up: normalize the cookie to UTF-8 when writing decoded source and add a regression proving original success and mutant assertion failure; no application changes are included in this documentation reconciliation.
- The Generator currently resolves `.env` and `.stake_cache` relative to the process working directory and exposes no project-root or cache-bypass argument. For live generation, launch from the project root or supply the API key through the environment. Repeated identical cached candidates are verified and recorded once; distinct rejection reasons are preserved. No Generator code was changed.
- This remains a single-file MVP: directory targets, test globs/node selectors, and tests outside the project root are explicitly rejected. The Verifier still runs a standalone copy of the target rather than the complete dependency tree; generation for nested functions, methods, or dependency-heavy modules needs owner-level integration work. Automatic third-party pytest plugin loading and project `addopts`/`pythonpath` overrides are disabled for runner isolation; plugin-dependent suites may require explicit integration.
- Original project bytes and temporary-copy cleanup on success, exception, and timeout are covered by regression tests. The validation and this reconciliation did not modify application source, tests, frontend, or genuine Kiro activity records. Pre-existing untracked report files were left untouched and excluded from staging.

### PR #5 final validation (origin/main 94bbad7 merged)

- Confirmed defects, fixed in this branch: (a) `numeric_tweak` emitted negative constants without preserving precedence (task 26.7); (b) the Runner gave a misleading message when pytest was not importable in its isolated subprocess (task 26.9); (c) two CLI tests silently required an editable install (task 26.8).
- Environment configuration, not defects: with pytest installed only in the user site (`pip install --user`, verified on Python 3.13), the Runner's stripped child cannot import it (user site is not on its sys.path; the parent can) and 31 tests failed, including Verifier tests because the Verifier strips its environment the same way. With pytest installed in a virtual environment or the interpreter's own site-packages the suite passes. Host variables (APPDATA, PYTHONPATH, user-site paths) were deliberately NOT forwarded to make tests pass.
- Control runs: clean venv with pytest and hypothesis and no `stake` installed: 315 passed before the diagnostics tests were added. Installed `stake` console script run outside the repository from both an editable and a regular (non-editable) install: exit 0, report keys `target, score_before, score_after, mutants`, unique IDs; `--function weak` gives 3 mutants for only that function, the full file gives 7, scores 0.0 and 0.57.
- Bilal's reported 28 failures (25 subprocess, 2 CLI, 1 Mutator) could not be reproduced exactly: his tests are not available on main and nothing in his branch's visible tests matched the Mutator precedence description. The same classes of failure were reproduced independently and the genuine ones fixed; this record does not claim his specific failures are resolved.
- Still open and unchanged: Latin-1 source-cookie limitation in the Verifier (re-verified this session: a valid candidate against a Latin-1 original is rejected with "failed on the original code (assertion_failed: assertion failed)"), owned by the Verifier's maintainer; the rare ID-suffix difference in `--function`; the Graveyard handling of `error` and `timeout`; live Gemini validation (Aila).

### Backend integration validation (michael/backend-integration)

feature/backend-ai (Bilal, PR #3) was merged with main b73b5fc on a new branch; Bilal's branch was not modified. Only `pyproject.toml` conflicted and was merged by hand. `stake/verifier.py` and `tests/test_verifier.py` are byte-identical to main, per Aila.

- Complete suite with `STAKE_MOCK=1` in clean `pip install -e ".[test,mcp]"` virtual environments on Windows: 426 collected, 426 passed, 0 failed, 0 skipped on each of Python 3.10.22, 3.11.18, 3.12.16, 3.13.18, 3.14.3 and 3.15.2 (`mcp` 2.3.0, `pip check` clean). The MCP real-CLI integration test, previously skipped on Bilal's branch, now runs and passes.
- Bilal's reported Mutator failure was reproduced on his commit `acd29d6` (`test_mutation_isolation`, Hypothesis seed 2: `0 ** 0.5` mutated to `-1 ** 0.5`). It passes on the integrated tree, which contains the numeric_tweak precedence fix (task 26.7).
- One flaky test in `tests/test_mcp_server.py` (process-tree kill) failed once under full-suite load: it read the PID file after it was created but before it was written. Reproduced deterministically and fixed in the test only.
- Approved sample-library targets via `stake hunt --function` in mock mode: matmul 2 mutants (0.0 before and after), asciify 1 (0.0), safe_power 4 (0.25; 1 existing kill, 2 possibly equivalent, 1 runtime `error` that is never counted as a kill).

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1"] },
    { "id": 1, "tasks": ["2"] },
    { "id": 2, "tasks": ["3", "4", "5", "6", "7"] },
    { "id": 3, "tasks": ["8", "9"] },
    { "id": 4, "tasks": ["10", "11"] },
    { "id": 5, "tasks": ["12"] },
    { "id": 6, "tasks": ["13"] },
    { "id": 7, "tasks": ["14"] },
    { "id": 8, "tasks": ["15"] },
    { "id": 9, "tasks": ["16"] },
    { "id": 10, "tasks": ["17", "18"] },
    { "id": 11, "tasks": ["19.1", "19.2", "19.3", "19.4", "19.5", "19.6", "19.7", "19.8", "19.9", "19.10", "19.11", "19.12", "19.13"] },
    { "id": 12, "tasks": ["20.1", "20.2", "20.3", "20.4", "20.5"] },
    { "id": 13, "tasks": ["21.1", "21.2", "21.3", "21.4", "21.5"] },
    { "id": 14, "tasks": ["22", "23", "24", "21.6"] },
    { "id": 15, "tasks": ["25"] },
    { "id": 16, "tasks": ["26.1"] },
    { "id": 17, "tasks": ["26.2"] },
    { "id": 18, "tasks": ["26.3", "26.4", "26.5"] },
    { "id": 19, "tasks": ["26.6", "26.7", "26.8", "26.9"] }
  ]
}
```
