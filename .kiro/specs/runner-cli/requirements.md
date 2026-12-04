# Requirements Document

## Introduction

The `runner-cli` module is Phase 02 of **Stake**, an open-source Python mutation testing tool. It consumes the `MutantRecord` list produced by Phase 01's `generate_mutants`, executes the project's existing pytest suite against each mutant in a temporary isolated copy of the project, classifies each mutant as killed or survived, attempts to generate and verify tests for surviving mutants, and writes a `report.json` file. It also exposes a `stake hunt` command-line interface so developers can run mutation testing from a terminal.

This spec covers the complete mutation testing pipeline: baseline validation, existing-test classification (`score_before`), LLM-based test generation and verification for surviving mutants (`score_after`), and the final report. The pipeline is fully implemented in this phase.

This spec covers three new modules (`stake/runner.py`, `stake/cli.py`, `stake/reporter.py`) and additions to `pyproject.toml`. It does not modify `stake/mutator.py`, `stake/verifier.py`, `stake/__init__.py`, or any existing test file.

## Glossary

- **Runner**: The `stake/runner.py` module that executes the existing pytest suite against each mutant and runs the generation loop.
- **CLI**: The `stake/cli.py` module that exposes the `stake hunt` command using `argparse`.
- **Reporter**: The `stake/reporter.py` module that serialises mutation results to `report.json`.
- **Pipeline**: The complete mutation testing workflow: baseline → mutant execution → existing-test classification → LLM generation → verification → report.
- **Mutant_Record**: The `MutantRecord` dataclass produced by `generate_mutants` in Phase 01. Its fields are defined in `stake/mutator.py` and must not be altered by Phase 02.
- **Mutant_Result**: A data object produced by the Runner for each mutant, carrying the `MutantRecord`, derived metadata, and the execution outcome.
- **Original_Source**: The unmodified text of the target Python file as read from disk before any mutations are applied.
- **Mutant_Source**: The complete Python source text of one mutant, taken directly from `MutantRecord.mutated_source`.
- **Temp_Copy**: A temporary directory created by the Runner that holds an isolated copy of the project tree. The original project directory is never written to.
- **Baseline_Run**: An initial execution of the full test suite against the unmodified original source, performed before any mutant is tested.
- **Module_Name**: A dotted Python import name derived from the target file path and project root (e.g. `"calc"` or `"mypackage.utils"`), used to locate the module under test within a `Temp_Copy`.
- **Project_Root**: The directory the Runner treats as the root of the project tree. Used as the base for path derivation and directory copying.
- **Test_Dir**: The directory or glob pattern passed to pytest when running the test suite. Defaults to `tests/`.
- **Score_Before**: The fraction `killed_by_existing_count / total_mutant_count`, rounded to two decimal places. Represents how many mutants the existing tests already kill. Equals `0.0` when `total_mutant_count` is zero.
- **Score_After**: The fraction `(killed_by_existing + killed_by_stake) / total_mutant_count`, rounded to two decimal places. Represents how many mutants are killed by existing tests or generated+verified tests combined. Equals `0.0` when `total_mutant_count` is zero.
- **Status**: A string classifying the outcome of running all pipeline stages against one mutant. Values are `killed_by_existing`, `killed_by_stake`, `survived`, `timeout`, `error`, and `possibly_equivalent`.
- **Killed_By_Stake**: A mutant for which `generate_test()` produced a test that `verify()` accepted.
- **Possibly_Equivalent**: A mutant that survived existing tests and for which all generator attempts failed or were rejected by the verifier.
- **Rejected_Candidates**: The list of `{"test": str, "reason": str}` dicts for attempts that were rejected by `verify()`.
- **Max_Generation_Attempts**: The maximum number of `generate_test()` attempts per surviving mutant before it is marked `possibly_equivalent`. Default 3.
- **Report**: The `report.json` file written by the Reporter. Its field names and structure are fixed by the team contract and must not be changed.
- **Verifier**: The `verify()` function in `stake/verifier.py`. Phase 02 calls it for each generated candidate.
- **Src_Layout**: A project structure where importable packages live under a `src/` subdirectory rather than directly at the project root.
- **Generator**: The `generate_test()` function in `stake/generator.py`. Phase 02 calls it for each `survived` mutant.
- **Mock_Mode**: Generator mode activated by `STAKE_MOCK=1` or `mock=True`. Returns a deliberately weak test without making any API call. Used in all tests.
- **Cache_Dir**: The `.stake_cache/` directory at the project root where the Generator stores cached Gemini responses. Excluded from Git.
- **Function_Source**: The full source text of the function named in `MutantRecord.function_name`, extracted from `original_source` by the Runner and stored in `Mutant_Result`.
- **Existing_Tests**: The full text of the test module(s) used for the Baseline_Run, stored in `Mutant_Result` for use by the Generator.

---

## Requirements

### Requirement 1: Baseline Validation

**User Story:** As a developer, I want the Runner to verify that the existing test suite passes on the original code before mutant execution, so that mutation results are not polluted by pre-existing test failures.

#### Acceptance Criteria

1. WHEN `run_mutants` is called, THE Runner SHALL execute the existing test suite against the unmodified original source as the first step (the Baseline_Run) before testing any mutant.
2. WHEN the Baseline_Run passes (all tests pass, no collection errors), THE Runner SHALL proceed to mutant execution.
3. WHEN the Baseline_Run fails for any reason (at least one test fails, collection error, or infrastructure error), THE Runner SHALL halt immediately, SHALL NOT execute any mutant, and SHALL raise a `BaselineFailureError` with a message describing the failure.
4. THE Runner SHALL run the Baseline_Run in an isolated Temp_Copy using the same environment and timeout settings as mutant runs, so that baseline and mutant conditions are consistent.
5. THE Runner SHALL NOT count the Baseline_Run toward the mutant execution count or mutation score.

---

### Requirement 2: Mutant Execution Isolation

**User Story:** As a developer, I want each mutant to run in a temporary copy of the project so that the original source files are never modified and runs do not interfere with each other.

#### Acceptance Criteria

1. WHEN the Runner tests a mutant, THE Runner SHALL copy the entire project tree into a new Temp_Copy directory before injecting the Mutant_Source.
2. THE Runner SHALL write the Mutant_Source only to the target file within the Temp_Copy and SHALL NOT write to or modify any file in the original project directory.
3. THE Runner SHALL delete every Temp_Copy after its mutant run completes, whether the run succeeded, timed out, or raised an error.
4. WHEN creating a Temp_Copy, THE Runner SHALL exclude `.git`, `.kiro`, `__pycache__`, `*.pyc`, `.venv`, `venv`, `env`, and `.pytest_cache` from the copy to minimise disk usage and avoid stale cache interference.
5. WHEN setting `PYTHONPATH` for a mutant subprocess, THE Runner SHALL point it at the Temp_Copy root, not the original project directory, so that imports resolve against the mutated code.
6. THE Runner SHALL run mutant subprocesses with `subprocess.run` with `shell=False` and SHALL NOT use `shell=True` for any subprocess invocation.

---

### Requirement 3: Subprocess Environment Sanitisation

**User Story:** As a security-conscious developer, I want subprocess environments to contain only the minimum required variables, so that API keys, credentials, and other secrets never reach test subprocesses.

#### Acceptance Criteria

1. WHEN the Runner constructs the environment for a subprocess, THE Runner SHALL include exactly three variables: `PATH` (from the host environment), `PYTHONDONTWRITEBYTECODE` set to `"1"`, and `PYTHONPATH` set to the Temp_Copy root.
2. THE Runner SHALL NOT copy any other variable from the host environment into subprocess environments, including but not limited to `GEMINI_API_KEY`, `AWS_SECRET_ACCESS_KEY`, and any variable whose name contains `KEY`, `SECRET`, `TOKEN`, or `PASSWORD`.
3. THE CLI SHALL NOT print the value of any environment variable, API key, file contents, or credential to stdout or stderr at any verbosity level.
4. THE Runner module documentation SHALL state clearly that Temp_Copy isolation is not a security sandbox and that Stake must only be run against trusted projects.
5. THE Runner SHALL NOT forward `APPDATA`, `USERPROFILE`, `PYTHONUSERBASE`, `PYTHONPATH` from the host, or any other host variable outside its documented allowlist, to the pytest subprocess in order to make user-site packages visible.
6. WHEN the isolated pytest subprocess cannot import pytest and produces no JUnit report, THE Runner SHALL report status `error` with a message stating that pytest is not importable in the isolated test subprocess and advising installation into the interpreter's own site-packages or a virtual environment, noting that packages installed with `pip install --user` are not visible to it.
7. THE Runner SHALL keep the generic message "pytest produced no JUnit XML report" for any other cause of a missing report, and SHALL NOT classify a missing-pytest outcome as a kill or a survivor.

**Note:** With pytest installed only in the user site (verified on Python 3.13 on Windows), the Runner's stripped child cannot import it, while the parent can. The Verifier's identical environment stripping produces the same failures. Installing pytest and hypothesis into the interpreter or a virtual environment resolves it. Regression tests: `tests/test_runner_diagnostics.py`.

---

### Requirement 4: Mutant Classification

**User Story:** As a developer, I want each mutant to receive an unambiguous status classification, so that the report accurately reflects which mutants the existing tests catch, which are killed by generated tests, and which survive all attempts.

#### Acceptance Criteria

1. WHEN at least one test in the existing suite fails during a mutant run, THE Runner SHALL assign the status `killed_by_existing` to that mutant.
2. WHEN all existing tests pass during a mutant run, THE Runner SHALL assign the status `survived` to that mutant.
3. WHEN the mutant subprocess does not complete within the configured timeout, THE Runner SHALL assign the status `timeout` to that mutant.
4. WHEN the mutant subprocess encounters a collection error, import error, or infrastructure failure (e.g. pytest cannot collect tests or the module cannot be imported), THE Runner SHALL assign the status `error` to that mutant.
5. THE Runner SHALL NOT classify a `timeout` or `error` outcome as `killed_by_existing`.
6. THE Runner SHALL treat only `killed_by_existing` as a kill for the purposes of `Score_Before` calculation. `timeout` and `error` outcomes SHALL be excluded from the killed count.
7. THE Runner SHALL record the actual outcome status (`timeout` or `error`) in the `Mutant_Result` so the Reporter can include it in `report.json`.
8. WHEN `generate_test()` produces a candidate test that `verify()` accepts for a mutant that survived existing tests, THE Runner SHALL assign the status `killed_by_stake` to that mutant and SHALL record the accepted test code in the `Mutant_Result.new_test` field.
9. WHEN all `Max_Generation_Attempts` for a surviving mutant produce candidates that `verify()` rejects, THE Runner SHALL assign the status `possibly_equivalent` to that mutant. THE Runner SHALL record all rejected `(test_code, reason)` pairs in `Mutant_Result.rejected_candidates`.
10. THE Runner SHALL NOT attempt generation for mutants already classified as `killed_by_existing`, `timeout`, or `error`. Only `survived` mutants enter the generation loop.
11. THE Runner SHALL handle `GeneratorError` from `generate_test()` gracefully: a `GeneratorError` on one attempt SHALL be treated as a failed candidate (count toward `Max_Generation_Attempts`) and SHALL NOT abort the entire run.

---

### Requirement 5: Module Name Derivation

**User Story:** As a developer, I want the Runner to derive the correct Python module name for any project layout, so that the Verifier and test subprocesses can import the module under test correctly.

#### Acceptance Criteria

1. WHEN the target file is a standalone module at the project root (e.g. `{root}/calc.py`), THE Runner SHALL derive `Module_Name` as `"calc"` (the stem of the filename with no package prefix).
2. WHEN the target file is inside a package at the project root (e.g. `{root}/mypackage/utils.py` where `{root}/mypackage/__init__.py` exists), THE Runner SHALL derive `Module_Name` as `"mypackage.utils"`.
3. WHEN the project uses a `src`-layout (i.e. `{root}/src/` exists and the target file is under `{root}/src/mypkg/module.py`), THE Runner SHALL derive `Module_Name` as `"mypkg.module"`, stripping the `src` component from the dotted name.
4. WHEN `--module` is supplied on the CLI, THE Runner SHALL use the supplied value as `Module_Name` exactly and SHALL NOT attempt automatic derivation.
5. WHEN automatic derivation cannot unambiguously determine `Module_Name` (e.g. the target file is not under any `__init__.py`-delimited package), THE Runner SHALL use the file stem as the Module_Name and SHALL emit a warning to stderr describing the ambiguity and advising the user to supply `--module`.

---

### Requirement 6: Verifier Integration Surface

**User Story:** As the Generator integration within Phase 02, I want the Runner's output to include everything the Verifier needs, so that `verify()` can be called without re-reading files or changing the Runner API.

#### Acceptance Criteria

1. THE Runner SHALL expose a `Mutant_Result` data object for each mutant containing at minimum: the full `Mutant_Record` (all fields), `original_source` (the original source text of the target file), `mutant_source` (equal to `MutantRecord.mutated_source`), `module_name` (the derived or overridden Module_Name), `target_path` (the absolute path to the target file), `project_root` (the absolute path to the Project_Root), and `status` (the pipeline outcome string).
2. THE `Mutant_Result` fields `original_source`, `mutant_source`, `module_name`, `target_path`, and `project_root` SHALL be sufficient to call `verifier.verify(original_source, mutant_source, test_code, module_name, target_function)` without any additional file reads or path computations by the caller.
3. THE Runner's public function signature SHALL accept `MutantRecord` list and project configuration as inputs and SHALL return a list of `Mutant_Result` objects.
4. THE `Mutant_Result` fields SHALL also satisfy the input requirements of `generate_test()` as specified in Requirement 14, so that `generate_test()` and `verify()` can both be called from a single `Mutant_Result` without additional data gathering.

---

### Requirement 7: JSON Report Contract

**User Story:** As a consumer of Stake's output, I want `report.json` to conform to the agreed contract, so that downstream tools and CI scripts can parse it reliably.

#### Acceptance Criteria

1. THE Reporter SHALL write `report.json` with the following top-level structure:

   ```json
   {
     "target": "<relative path from project root to target file>",
     "score_before": <float, 2 decimal places>,
     "score_after": <float, 2 decimal places>,
     "mutants": [ ... ]
   }
   ```

2. THE Reporter SHALL write each entry in the `mutants` array with exactly the following fields in this order: `id`, `function`, `line`, `operator`, `original`, `mutated`, `status`, `new_test`, `rejected_candidates`. No additional fields shall be included.
3. THE Reporter SHALL map `Mutant_Result` fields to `report.json` mutant fields as follows: `MutantRecord.mutant_id` → `id`; `MutantRecord.function_name` → `function`; `MutantRecord.line_number` → `line`; `MutantRecord.operator` → `operator`; `MutantRecord.original` → `original`; `MutantRecord.mutated` → `mutated`; `Mutant_Result.status` → `status`.
4. THE Reporter SHALL set `new_test` to the accepted test code string when a generated test was accepted, or `null` when no accepted test exists. THE Reporter SHALL set `rejected_candidates` to a list of `{"test": str, "reason": str}` objects, or `[]` when empty.
5. THE Reporter SHALL compute `score_before` as `killed_by_existing_count / total_mutant_count` rounded to two decimal places, and `score_after` as `(killed_by_existing_count + killed_by_stake_count) / total_mutant_count` rounded to two decimal places. WHEN `total_mutant_count` is zero, THE Reporter SHALL set both scores to `0.0` and SHALL NOT perform division.
6. THE Reporter SHALL ensure all mutant `id` values within a single report are unique.
7. THE Reporter SHALL write `report.json` atomically: write to a temporary file in the same directory as the output path, then rename the temporary file to the final output path, so that a partial write never produces a corrupt report.
8. THE Reporter SHALL produce valid, parseable JSON. WHEN the output is re-parsed with `json.loads`, the result SHALL equal the data structure that was serialised.
9. THE Reporter SHALL use a fixed field order (not `sort_keys`) matching the contract order defined in criterion 2, so that the output is deterministic and human-readable.
10. THE Reporter SHALL record the actual outcome status in the `status` field for `timeout` and `error` mutants (i.e. the string `"timeout"` or `"error"`), not `"survived"`, so that consumers can distinguish infrastructure failures from genuine survivors.

---

### Requirement 8: CLI Interface

**User Story:** As a developer, I want to run mutation testing from the command line with a single `stake hunt` command, so that I can integrate Stake into CI pipelines and local workflows without writing Python.

#### Acceptance Criteria

1. THE CLI SHALL expose the subcommand `stake hunt <target>` where `<target>` is a required positional argument accepting a path to a Python source file or project directory.
2. THE CLI SHALL accept the following optional arguments:
   - `--root <path>`: project root directory; default is inferred from `<target>`.
   - `--tests <path>`: test directory or glob pattern for pytest; default is `tests/`.
   - `--timeout <seconds>`: per-mutant execution timeout as an integer; default is `30`.
   - `--output <path>`: output path for `report.json`; default is `report.json` in the current working directory.
   - `--module <name>`: explicit Module_Name override; default is automatic derivation.
   - `--attempts <n>`: maximum generation attempts per surviving mutant; default is `3`.
   - `--help`: standard argparse help text describing all arguments.
3. THE CLI SHALL print one progress line per mutant to stdout in the format: `[{n}/{N}] Testing mutant {mutant_id} ... {outcome}` where `outcome` is `killed` for `killed_by_existing`, `killed (by stake)` for `killed_by_stake`, `survived (possibly equivalent)` for `possibly_equivalent`, or the status string for `timeout` and `error`.
4. WHEN all mutants have been tested, THE CLI SHALL print a summary to stdout containing: total mutant count, killed count, survived count, mutation score (`score_before` and `score_after` as percentages), and the path of the written report file.
5. THE CLI SHALL exit with code `0` when execution completes successfully, even if some mutants survive.
6. THE CLI SHALL exit with code `1` when the Baseline_Run fails or a fatal error prevents execution (e.g. the target file does not exist, unreadable, or is not a valid Python file).
7. THE CLI SHALL be registered as an entry point in `pyproject.toml` as `stake = "stake.cli:main"`.
8. THE CLI SHALL use Python's standard library `argparse` module and SHALL NOT use any third-party CLI framework.
9. WHEN `STAKE_MOCK=1` is set in the environment, THE CLI SHALL pass `mock=True` to all `generate_test()` calls, enabling API-free testing.

---

### Requirement 9: Runtime Dependencies

**User Story:** As a packaging maintainer, I want Phase 02 to use only the Python standard library at runtime, so that Stake can be installed without pulling in heavyweight transitive dependencies.

#### Acceptance Criteria

1. THE Runner, Reporter, and CLI SHALL use only Python standard library modules at runtime: `subprocess`, `tempfile`, `shutil`, `json`, `argparse`, `pathlib`, `os`, `sys`, `ast`, `logging`, and `dataclasses`.
2. THE project SHALL declare `pytest` and `hypothesis` as development and testing dependencies only, in `[project.optional-dependencies] test` in `pyproject.toml`, and SHALL NOT list them as runtime dependencies.
3. THE project SHALL declare the CLI entry point `stake = "stake.cli:main"` in `[project.scripts]` in `pyproject.toml`.
4. THE project SHALL maintain `requires-python = ">=3.10"` in `pyproject.toml`.

---

### Requirement 10: Mutation Target Discovery Exclusions

**User Story:** As a developer, I want mutation target discovery to skip test files, caches, virtual environments, and tool directories, so that Stake only mutates production code and does not corrupt its own configuration.

#### Acceptance Criteria

1. WHEN the CLI `<target>` is a directory, THE CLI SHALL discover Python source files within it by recursively walking the directory and SHALL exclude files whose paths contain any of the following components: `test_*.py` or `*_test.py` filenames, `.venv`, `venv`, `env`, `__pycache__`, `.git`, `.kiro`, `.pytest_cache`, and `*.egg-info`.
2. THE CLI SHALL treat a file-path `<target>` as a direct mutation target regardless of its filename, to allow advanced users to explicitly mutate a file that would otherwise be excluded by the discovery rules.
3. THE Runner SHALL NOT mutate `stake/mutator.py`, `stake/verifier.py`, or `stake/__init__.py` during any automated discovery run, as these are part of the tool infrastructure.

---

### Requirement 11: Unit and Integration Tests

**User Story:** As a contributor, I want comprehensive automated tests for Phase 02, so that the runner, reporter, and CLI behave correctly and regressions are caught immediately.

#### Acceptance Criteria

1. THE test suite SHALL include a unit test verifying that the Baseline_Run passes correctly and the Runner proceeds to mutant execution when the existing tests all pass.
2. THE test suite SHALL include a unit test verifying that WHEN the Baseline_Run fails, THE Runner halts and raises `BaselineFailureError` without executing any mutant.
3. THE test suite SHALL include a unit test verifying that a mutant whose mutation causes at least one test to fail receives the status `killed_by_existing`.
4. THE test suite SHALL include a unit test verifying that a mutant whose mutation causes no test to fail receives the status `survived`.
5. THE test suite SHALL include a unit test verifying that WHEN a mutant subprocess exceeds the configured timeout, the mutant receives the status `timeout` and is not counted as `killed_by_existing`.
6. THE test suite SHALL include a unit test verifying that WHEN a mutant subprocess encounters a collection or import error, the mutant receives the status `error` and is not counted as `killed_by_existing`.
7. THE test suite SHALL include a unit test verifying that all Temp_Copy directories are removed after a mutant run completes successfully.
8. THE test suite SHALL include a unit test verifying that all Temp_Copy directories are removed after a mutant run that raises an exception or times out.
9. THE test suite SHALL include a unit test verifying that the original target source file has identical content before and after a full `run_mutants` call.
10. THE test suite SHALL include unit tests for Module_Name derivation covering: a standalone `calc.py` at the project root, a nested `src/pkg/utils.py` with `src`-layout, and an explicit `--module` override.
11. THE test suite SHALL include a unit test verifying that subprocess environments contain exactly `PATH`, `PYTHONDONTWRITEBYTECODE`, and `PYTHONPATH` and do not contain any variable whose name matches `GEMINI_API_KEY` or any name containing `KEY`, `SECRET`, `TOKEN`, or `PASSWORD`.
12. THE test suite SHALL include a unit test verifying that `PYTHONPATH` in the subprocess environment points at the Temp_Copy root, not the original project directory.
13. THE test suite SHALL include an integration test that calls `generate_mutants` on a small fixture file, passes the result to `run_mutants`, and writes the report, then asserts that the report is valid JSON conforming to the contract.
14. THE test suite SHALL include an integration test that invokes the `stake hunt` CLI on a fixture project and asserts that the resulting `report.json` is valid and contains correct `score_before` and `status` values.
15. THE test suite SHALL include a regression test that runs the existing `tests/test_mutator.py` and `tests/test_verifier.py` suites and asserts they still pass after the Phase 02 modules are added.
16. THE test suite SHALL include a unit test verifying that `Mutant_Result.function_source` contains the correct function body for a mutant whose `function_name` matches a real function in the target module.
17. THE test suite SHALL include a unit test verifying that WHEN `function_name` is `"<module>"`, `function_source` equals `original_source`.
18. THE test suite SHALL include a unit test verifying that `Mutant_Result.existing_tests` contains the text of the test file used in the run.
19. THE test suite SHALL include a unit test verifying that the fields populated on `Mutant_Result` are sufficient to call `generate_test()` in mock mode without raising any exception.
20. THE test suite SHALL include a unit test verifying that `generate_test()` is called with `mock=True` when `STAKE_MOCK=1` is set, and that the result is passed to `verify()`.
21. THE test suite SHALL include a unit test verifying that WHEN `verify()` accepts a candidate, the mutant status becomes `killed_by_stake` and `new_test` is populated.
22. THE test suite SHALL include a unit test verifying that WHEN all `Max_Generation_Attempts` are exhausted, the mutant status becomes `possibly_equivalent` and `rejected_candidates` contains all attempted pairs.
23. THE test suite SHALL include a unit test verifying that `GeneratorError` is handled gracefully and counts as a failed attempt.
24. THE test suite SHALL include an integration test running the full pipeline in mock mode on the `calc.py` fixture, asserting that `report.json` contains both `score_before` and `score_after`.

---

### Requirement 12: Property-Based Tests

**User Story:** As a contributor, I want property-based tests for the Reporter's scoring and serialisation logic, so that edge cases in arbitrary input are covered systematically.

#### Acceptance Criteria

1. THE test suite SHALL include a Hypothesis property-based test asserting that for any list of `Mutant_Result` objects with arbitrary `status` values drawn from `{"killed_by_existing", "killed_by_stake", "survived", "timeout", "error", "possibly_equivalent"}`, the `score_before` and `score_after` values in the resulting report are always in the closed interval `[0.0, 1.0]`.
2. THE test suite SHALL include a Hypothesis property-based test asserting that WHEN an empty list of `Mutant_Result` objects is provided, the report contains `score_before = 0.0`, `score_after = 0.0`, and `mutants = []`.
3. THE test suite SHALL include a Hypothesis property-based test asserting that for any list of `Mutant_Result` objects, `json.loads(report_json_string)` succeeds without raising an exception (valid JSON property).
4. THE test suite SHALL include a Hypothesis property-based test asserting that for any list of `Mutant_Result` objects, the `id` values in the report's `mutants` array are unique.

---

### Requirement 13: Verifier Compatibility Regression

**User Story:** As a contributor, I want a regression test confirming that the Module_Name the Runner derives matches the expectation of the Verifier's internal `_run_pytest`, so that integration does not introduce silent import mismatches.

#### Acceptance Criteria

1. THE test suite SHALL include a regression test that constructs a minimal fixture module, derives its Module_Name using the Runner's derivation logic, and passes it to `verifier._run_pytest` with a trivial test, asserting that the test is collected and executed without a `no_tests` or `error` status.
2. THE test suite SHALL verify this compatibility for at least two layout cases: a standalone module at the project root and a module nested in a package.

---

### Requirement 14: Generator Integration Surface

**User Story:** As the generation loop within Phase 02, I want the Runner's `MutantResult` to carry all the data `generate_test()` needs, so that the Generator can be called without additional file reads.

#### Acceptance Criteria

1. THE `Mutant_Result` data object SHALL carry the following additional fields beyond those already specified in Requirement 6, so that `generate_test()` can be called directly from a `Mutant_Result`:
   - `function_source: str` — the full source text of the function named in `MutantRecord.function_name`, extracted from `original_source`
   - `existing_tests: str` — the full text of the test module that was used for the Baseline_Run

2. THE Runner SHALL extract `function_source` by parsing `original_source` with `ast` and locating the `FunctionDef` or `AsyncFunctionDef` node whose name matches `MutantRecord.function_name`. WHEN the function is not found (e.g. `function_name` is `"<module>"`), `function_source` SHALL be set to `original_source`.

3. THE Runner SHALL read `existing_tests` from the test file(s) used in the run. WHEN multiple test files are used, `existing_tests` SHALL be the concatenated text of all test files separated by a blank line.

4. THE `Mutant_Result` fields `module_name`, `function_source`, `existing_tests`, `original` (from `MutantRecord.original`), `mutated` (from `MutantRecord.mutated`), and `line_number` (from `MutantRecord.line_number`) SHALL map directly to the positional arguments of `generate_test()` with no transformation.

5. THE Runner SHALL call `generate_test()` for each `survived` mutant as part of the generation loop defined in Requirement 16.

---

### Requirement 15: Cache and Environment Configuration

**User Story:** As a developer, I want the `.stake_cache` directory and `.env` file excluded from Git and documented, so that API responses are cached locally but never committed.

#### Acceptance Criteria

1. THE project's `.gitignore` SHALL include `.stake_cache/` and `.env` entries to prevent cached API responses and API keys from being committed to the repository.

2. THE `GEMINI_API_KEY` SHALL be read from the host environment or a `.env` file at the project root. It SHALL NOT be hard-coded or committed to the repository.

3. THE `GEMINI_MODEL` environment variable, WHEN set, SHALL override the default Gemini model (`gemini-2.5-flash`). WHEN not set, the default SHALL be used.

4. THE `STAKE_MOCK=1` environment variable (or `mock=True` parameter) SHALL enable Mock_Mode in `generate_test()`, which returns a deliberately weak test that the Verifier will reject. This mode SHALL be used in all tests that call Generator-related code so that tests run without a live API key.

5. THE Runner's test suite SHALL NOT require `GEMINI_API_KEY` to be set. All tests that touch Generator-related data paths SHALL operate in Mock_Mode or use test doubles.

---

### Requirement 16: Generator and Verifier Invocation

**User Story:** As a developer, I want Stake to automatically generate and verify tests for surviving mutants, so that the mutation score improves without manual effort.

#### Acceptance Criteria

1. FOR EACH mutant with status `survived` after the existing-test run, THE Runner SHALL call `generate_test(module_name, function_name, function_source, existing_tests, original, mutated, line_number)` using fields from `MutantRecord` and `MutantResult`.
2. THE Runner SHALL pass the return value of `generate_test()` to `verify(original_source, mutant_source, test_code, module_name, target_function)` using `MutantRecord.function_name` as `target_function`.
3. WHEN `verify()` returns `accepted=True`, THE Runner SHALL stop attempting generation for that mutant and assign status `killed_by_stake`.
4. WHEN `verify()` returns `accepted=False`, THE Runner SHALL record `(test_code, result.reason)` in `rejected_candidates` and try again up to `Max_Generation_Attempts` total.
5. WHEN `mock=True` or `STAKE_MOCK=1`, THE Runner SHALL pass `mock=True` to `generate_test()`. All automated tests MUST use mock mode.
6. THE Runner SHALL NOT call `generate_test()` or `verify()` when the target module's existing tests do not form a valid baseline (i.e., after a `BaselineFailureError`).
7. THE `Max_Generation_Attempts` per mutant SHALL default to 3 and SHALL be configurable via the `--attempts` CLI option or `max_attempts` parameter to `run_mutants`.

---

### Requirement 17: Function-Level Mutation Filtering

**User Story:** As a developer, I want to restrict mutation testing to one named function, so that I can iterate on a single function without running mutants for the rest of the module.

#### Acceptance Criteria

1. THE CLI SHALL accept an optional argument `--function <name>` on `stake hunt`, with a default of `None`.
2. THE `generate_mutants` function SHALL accept an optional third parameter `function_name`, with a default of `None`, in addition to the existing parameters `source_path` and `is_test_file`.
3. WHEN `function_name` is `None`, THE `generate_mutants` function SHALL return the same mutants as before the parameter was introduced.
4. WHEN `function_name` is supplied, THE Mutator SHALL locate the function by AST analysis, matching both regular and async function definitions at any nesting depth.
5. WHEN `function_name` is supplied, THE Mutator SHALL return only mutants whose innermost enclosing `FunctionDef` or `AsyncFunctionDef` is the selected AST node. Nested function bodies and their definition metadata SHALL be excluded from a parent selection. Decorators, defaults and annotations owned by the selected definition SHALL be included, even when they appear before its `def` line. This is lexical AST ownership, not a claim about when Python evaluates those expressions.
6. WHEN `function_name` is supplied, THE Mutator SHALL skip target-path search, whole-module copying, complete mutated-source construction and compile validation for candidates owned by other functions or the module. Local operator-node rendering used to count candidates is permitted.
7. WHEN `function_name` is supplied, THE Mutator SHALL count unrelated candidates without building them, preserving deterministic IDs and ordinary-case equality with full-run IDs, subject to the explicit validation-rank limitation below. Unfiltered ID behavior SHALL remain backward compatible.
8. WHEN `function_name` is supplied, THE Mutator SHALL produce line numbers, columns, operators, and `ast_path` values identical to those produced by a full run for the same mutants.
9. WHEN `function_name` is supplied, THE Mutator SHALL set `mutated_source` to the complete mutated module source.
10. IF no function definition matches `function_name`, THEN THE Mutator SHALL raise a `ValueError` whose message states that the function was not found.
11. IF unrelated function definitions match `function_name`, even at different nesting depths, THEN THE Mutator SHALL raise a `ValueError` whose message states that the name is ambiguous. A matching definition is unique only if it is the sole match or lexically contains every other same-name match.
12. WHEN all other same-name matches are descendants of one matching function, THE Mutator SHALL resolve to that containing definition and exclude the descendants' mutations. Empty, non-identifier and keyword function names SHALL raise an actionable `ValueError`.
13. WHEN the selected function exists and has no eligible mutations, THE `generate_mutants` function SHALL return an empty list and SHALL NOT raise an error.
14. IF the Mutator raises a `ValueError` for a missing or ambiguous function, THEN THE CLI SHALL print a message describing the problem to stderr, SHALL NOT write a report, and SHALL exit with code `1`.
15. WHEN the selected function has no eligible mutations, THE CLI SHALL print a note to stderr, SHALL write a report whose `mutants` list is empty, and SHALL exit with code `0`.
16. WHEN `--function` is supplied, THE Reporter SHALL compute `score_before` and `score_after` from the selected function's mutants only.
17. WHEN `--function` is supplied, THE Reporter SHALL write `report.json` with the same structure and field order defined in Requirement 7.
18. WHEN `--function` is supplied, THE CLI SHALL pass only the selected function's mutants to the Runner, so that mutants of unrelated functions are never executed and never reach the Generator.

**ID compatibility tradeoff:** An earlier unrelated candidate may be counted by filtered generation but dropped by compilation in a full run. Its existence can shift filtered ID index suffixes. Repeated filtered runs remain deterministic; operator, location, structural path, mutation text and complete source agree with the corresponding full-run mutant. Exact legacy full-run suffix equality would require validating unrelated candidates (violating criterion 6), a prior full-run cache, or a breaking change from accepted-output indices to site-based IDs. This change preserves legacy unfiltered IDs and does not claim universal suffix equality.
