# Design Document

## Overview

Phase 02 of Stake implements the complete mutation testing pipeline on top of the mutant generator built in Phase 01. Its job is: take the `MutantRecord` list from `generate_mutants`, run the project's existing pytest suite against each mutant in an isolated temporary copy of the project, classify each result, attempt to generate and verify tests for surviving mutants, and write `report.json` with both `score_before` and `score_after`. It also wires up the `stake hunt` CLI entry point.

The design is intentionally lightweight. It reuses the subprocess isolation pattern already proven in `stake/verifier.py` — stripped environment, `--junitxml` output, `subprocess.run` with `shell=False` — and adds nothing heavier than what the requirements demand.

**Scope.** Phase 02 implements the full pipeline through five phases:
- **Phase A**: Baseline validation.
- **Phase B**: Existing-test execution — classifies each mutant as `killed_by_existing`, `survived`, `timeout`, or `error`.
- **Phase C**: Generation loop — for each `survived` mutant, calls `generate_test()` then `verify()`, classifying as `killed_by_stake` or `possibly_equivalent`.

---

## Architecture

### File layout after Phase 02

```
stake/
├── __init__.py          # unchanged
├── mutator.py           # unchanged (Phase 01)
├── verifier.py          # unchanged (Phase 01)
├── generator.py         # unchanged (Phase 01)
├── runner.py            # NEW — baseline + mutant execution loop + generation loop
├── reporter.py          # NEW — report.json serialisation
├── cli.py               # NEW — stake hunt entry point
tests/
├── __init__.py          # unchanged
├── test_mutator.py      # unchanged (Phase 01)
├── test_verifier.py     # unchanged (Phase 01)
├── test_runner.py       # NEW
├── test_reporter.py     # NEW
├── test_cli.py          # NEW
├── fixtures/
│   ├── calc.py          # NEW — tiny fixture module for tests
│   └── test_calc.py     # NEW — tiny fixture test for calc.py
pyproject.toml           # updated — add [project.scripts] entry point
.gitignore               # updated — add .stake_cache/ and .env entries
```

### Component diagram

```
┌─────────────┐
│   cli.py    │  stake hunt <target> [options]
│   main()    │
└──────┬──────┘
       │ calls
       ▼
┌──────────────┐    reads MutantRecord list    ┌───────────────┐
│  runner.py   │◄──────────────────────────────│  mutator.py   │
│ run_mutants()│                               │generate_mutants│
└──────┬───────┘                               └───────────────┘
       │
       │  Phase A: baseline validation (env dict, --junitxml, subprocess.run)
       │  ┌───────────────┐
       ├──│  verifier.py  │  (pattern reuse — not called directly in Phase A/B)
       │  └───────────────┘
       │
       │  Phase B: existing-test execution
       │
       │  Phase C: generation loop
       │  ┌───────────────┐
       ├──│ generator.py  │  generate_test() called for survived mutants
       │  └───────────────┘
       │  ┌───────────────┐
       ├──│  verifier.py  │  verify() called for each generated candidate
       │  └───────────────┘
       │
       │ returns list[MutantResult]
       ▼
┌──────────────┐
│ reporter.py  │  write_report() → report.json  (score_before + score_after)
└──────────────┘
```

**Data flow summary:**

```
generate_mutants(target_path)
  → list[MutantRecord]
      → run_mutants(...)
          Phase A: baseline validation
          Phase B: existing-test execution → killed_by_existing / survived / timeout / error
          Phase C: generation loop → killed_by_stake / possibly_equivalent
          → list[MutantResult]
              → write_report(...)
                  → report.json  (score_before + score_after)
```

---

## Components and Interfaces

### `stake/runner.py`

```python
class BaselineFailureError(Exception):
    """Raised when the existing test suite fails on the original source.

    Attributes
    ----------
    message : str
        Human-readable description of the failure (e.g. '3 tests failed').
    """

def run_mutants(
    mutants: list[MutantRecord],
    target_path: Path,
    project_root: Path,
    test_dir: str = "tests/",
    timeout: int = 30,
    module_name: str | None = None,
    max_attempts: int = 3,
    mock: bool | None = None,
) -> list[MutantResult]:
    """Execute the full pipeline against each mutant.

    Steps:
      Phase A: Perform the Baseline_Run. Raise BaselineFailureError on failure.
      Phase B: For each MutantRecord, copy the project to a temp dir, inject the
               mutant source, run pytest, classify the result, clean up.
      Phase C: For each survived mutant, run the generation loop.
      Return the full list of MutantResult objects.

    Never modifies any file in project_root.
    """

def _run_generation_loop(
    result: MutantResult,
    max_attempts: int,
    mock: bool,
) -> None:
    """Run generate_test() / verify() loop for one survived mutant (mutates result in place)."""

def _derive_module_name(target_path: Path, project_root: Path) -> tuple[str, bool]:
    """Return (module_name, is_ambiguous).

    See Module Name Derivation below.
    """

def _extract_function_source(original_source: str, function_name: str) -> str:
    """Return the source text of function_name in original_source.

    Falls back to original_source when function_name is '<module>' or not found.
    """

def _read_test_files(test_dir_path: Path) -> str:
    """Read and concatenate all test_*.py / *_test.py files under test_dir_path."""

def _make_env(temp_copy_root: str) -> dict[str, str]:
    """Return the stripped subprocess environment dict."""

def _run_pytest_on_copy(
    temp_root: Path,
    test_dir: str,
    timeout: int,
) -> tuple[str, str]:
    """Run pytest in temp_root; return (status, detail).

    status ∈ {"passed", "killed_by_existing", "timeout", "error"}
    """

def _parse_junit_xml(report_path: Path) -> tuple[str, str]:
    """Parse a JUnit XML report and return (status, detail).

    Mirrors verifier.py's XML parsing logic exactly.
    """
```

### `stake/reporter.py`

```python
def write_report(
    results: list[MutantResult],
    target_path: Path,
    project_root: Path,
    output_path: Path,
) -> None:
    """Serialise results to report.json at output_path.

    Writes atomically: temp file in the same directory, then os.replace().
    Includes both score_before and score_after.
    """
```

### `stake/cli.py`

```python
def main() -> None:
    """Entry point for `stake hunt`. Registered in pyproject.toml."""
```

---

## Data Models

### `MutantResult` dataclass (`stake/runner.py`)

```python
@dataclass
class MutantResult:
    # ── Phase 01 record (embedded, not duplicated) ──────────────────────────
    record: MutantRecord            # full MutantRecord from generate_mutants()

    # ── Execution outcome ────────────────────────────────────────────────────
    status: str                     # "killed_by_existing" | "killed_by_stake" |
                                    #  "survived" | "timeout" | "error" |
                                    #  "possibly_equivalent"
    duration_seconds: float         # wall-clock seconds for this mutant's run

    # ── Integration surface (Verifier + Generator) ───────────────────────────
    original_source: str            # original source text of target file (pre-mutation)
    mutant_source: str              # == record.mutated_source
    module_name: str                # derived or overridden dotted module name
    target_path: Path               # absolute path to the target file
    project_root: Path              # absolute path to the project root

    # ── Generator feed fields ────────────────────────────────────────────────
    function_source: str            # source text of record.function_name in original
    existing_tests: str             # concatenated text of test files used in baseline

    # ── Generation results ───────────────────────────────────────────────────
    new_test: str | None = None                    # accepted generated test code, or None
    rejected_candidates: list[dict] = field(default_factory=list)  # [{test, reason}, ...]
```

**Field→API mappings:**

| `MutantResult` field | `verify()` parameter | `generate_test()` parameter |
|---|---|---|
| `original_source` | `original_source` | — |
| `mutant_source` | `mutant_source` | — |
| `module_name` | `module_name` | `module_name` (arg 1) |
| `record.function_name` | `target_function` | — |
| `function_source` | — | `function_source` (arg 2) |
| `existing_tests` | — | `existing_tests` (arg 3) |
| `record.original` | — | `original` (arg 4) |
| `record.mutated` | — | `mutated` (arg 5) |
| `record.line_number` | — | `line_number` (arg 6) |

### `report.json` structure

```json
{
  "target": "calc.py",
  "score_before": 0.62,
  "score_after": 0.81,
  "mutants": [
    {
      "id": "comparison_flip:12:4:0",
      "function": "is_adult",
      "line": 12,
      "operator": "comparison_flip",
      "original": ">=",
      "mutated": ">",
      "status": "killed_by_stake",
      "new_test": "from calc import is_adult\n\ndef test_is_adult_boundary():\n    assert is_adult(18) is True\n",
      "rejected_candidates": []
    }
  ]
}
```

---

## Low-Level Design

### 6. Baseline Run

```
def _baseline_run(project_root, target_path, original_source, test_dir, timeout):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)

        # 1. Copy project tree (minus excluded dirs) into tmp_path
        shutil.copytree(
            project_root, tmp_path,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(
                ".git", ".kiro", "__pycache__", "*.pyc",
                ".venv", "venv", "env", ".pytest_cache",
            ),
        )

        # 2. Overwrite the target file with the original source
        #    (copytree already copied it, but we confirm it is unmodified)
        rel = target_path.relative_to(project_root)
        (tmp_path / rel).write_text(original_source, encoding="utf-8")

        # 3. Run pytest
        status, detail = _run_pytest_on_copy(tmp_path, test_dir, timeout)

        # 4. Temp dir cleaned up by context manager
        if status != "passed":
            raise BaselineFailureError(
                f"Baseline run failed ({status}): {detail}"
            )
```

### 7. Mutant Execution Loop

```
def run_mutants(mutants, target_path, project_root, test_dir, timeout,
                module_name=None, max_attempts=3, mock=None):
    original_source = target_path.read_text(encoding="utf-8")

    if module_name is None:
        module_name, ambiguous = _derive_module_name(target_path, project_root)
        if ambiguous:
            print(f"WARNING: ambiguous module name '{module_name}'; supply --module to override",
                  file=sys.stderr)
    else:
        ambiguous = False

    if mock is None:
        mock = os.environ.get("STAKE_MOCK") == "1"

    test_dir_path = project_root / test_dir
    existing_tests = _read_test_files(test_dir_path)

    # Phase A: Baseline
    _baseline_run(project_root, target_path, original_source, test_dir, timeout)

    results = []
    N = len(mutants)
    for n, record in enumerate(mutants, start=1):
        t0 = time.monotonic()
        status = _run_one_mutant(record, target_path, project_root, test_dir, timeout)
        duration = time.monotonic() - t0

        func_src = _extract_function_source(original_source, record.function_name)

        result = MutantResult(
            record=record,
            status=status,
            duration_seconds=round(duration, 3),
            original_source=original_source,
            mutant_source=record.mutated_source,
            module_name=module_name,
            target_path=target_path.resolve(),
            project_root=project_root.resolve(),
            function_source=func_src,
            existing_tests=existing_tests,
        )

        # Phase C: Generation loop for survived mutants
        if status == "survived":
            _run_generation_loop(result, max_attempts, mock)

        # Progress output
        if result.status == "killed_by_existing":
            outcome_word = "killed"
        elif result.status == "killed_by_stake":
            outcome_word = "killed (by stake)"
        elif result.status == "possibly_equivalent":
            outcome_word = "survived (possibly equivalent)"
        else:
            outcome_word = result.status
        print(f"[{n}/{N}] Testing mutant {record.mutant_id} ... {outcome_word}")

        results.append(result)
    return results

def _run_one_mutant(record, target_path, project_root, test_dir, timeout):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)

        # 1. Copy project tree
        shutil.copytree(
            project_root, tmp_path,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(
                ".git", ".kiro", "__pycache__", "*.pyc",
                ".venv", "venv", "env", ".pytest_cache",
            ),
        )

        # 2. Inject mutant source — only in the temp copy
        rel = target_path.relative_to(project_root)
        (tmp_path / rel).write_text(record.mutated_source, encoding="utf-8")

        # 3. Run pytest, parse result
        status, _ = _run_pytest_on_copy(tmp_path, test_dir, timeout)

        # 4. Temp dir deleted by context manager exit
        return status
```

### 8. Generation Loop

```python
def _run_generation_loop(result: MutantResult, max_attempts: int, mock: bool) -> None:
    """Run generate_test() / verify() for one survived mutant. Mutates result in place."""
    for attempt in range(max_attempts):
        try:
            test_code = generate_test(
                module_name=result.module_name,
                function_name=result.record.function_name,
                function_source=result.function_source,
                existing_tests=result.existing_tests,
                original=result.record.original,
                mutated=result.record.mutated,
                line_number=result.record.line_number,
                mock=mock,
            )
        except GeneratorError as exc:
            result.rejected_candidates.append({"test": "", "reason": str(exc)})
            continue

        verify_result = verify(
            original_source=result.original_source,
            mutant_source=result.mutant_source,
            test_code=test_code,
            module_name=result.module_name,
            target_function=result.record.function_name,
        )
        if verify_result.accepted:
            result.status = "killed_by_stake"
            result.new_test = test_code
            return
        else:
            result.rejected_candidates.append({"test": test_code, "reason": verify_result.reason})

    result.status = "possibly_equivalent"
```

### 9. Module Name Derivation Algorithm

```
def _derive_module_name(target_path: Path, project_root: Path) -> (str, bool):
    target = target_path.resolve()
    root   = project_root.resolve()
    stem   = target.stem                   # e.g. "utils"

    # src-layout check: strip leading "src" component
    try:
        rel = target.relative_to(root)     # e.g. src/mypkg/utils.py
    except ValueError:
        return stem, True                  # target not under root — ambiguous

    parts = list(rel.parts[:-1])           # directory components only
    if parts and parts[0] == "src":
        parts = parts[1:]                  # strip "src"

    # Walk up from target looking for __init__.py to determine package depth
    if parts:
        # Verify every directory component in the chain has __init__.py
        pkg_parts = []
        check = root
        if rel.parts[0] == "src":
            check = check / "src"
        for part in parts:
            check = check / part
            if (check / "__init__.py").exists():
                pkg_parts.append(part)
            else:
                # Package chain broken — treat as standalone
                return stem, True

        if pkg_parts:
            return ".".join(pkg_parts + [stem]), False

    # Standalone module at root (or directly under src/)
    return stem, False
```

**Override path:** when `--module NAME` is supplied via CLI, `run_mutants` is called with `module_name` passed directly and derivation is skipped entirely.

### 10. Function Source Extraction

```
def _extract_function_source(original_source: str, function_name: str) -> str:
    if function_name == "<module>":
        return original_source

    try:
        tree = ast.parse(original_source)
    except SyntaxError:
        return original_source

    source_lines = original_source.splitlines(keepends=True)

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == function_name:
                # ast gives us lineno (1-based) and end_lineno
                start = node.lineno - 1
                end   = node.end_lineno      # end_lineno is 1-based inclusive
                return "".join(source_lines[start:end])

    # Function not found — fall back to full source
    return original_source
```

### 11. JUnit XML Parsing and Status Classification

This mirrors `verifier.py`'s `_run_pytest` XML parsing exactly.

```
def _parse_junit_xml(report_path: Path) -> (str, str):
    root  = ET.parse(report_path).getroot()
    suite = root if root.tag == "testsuite" else root.find("testsuite")

    tests    = int(suite.get("tests", 0))
    errors   = int(suite.get("errors", 0))
    failures = int(suite.get("failures", 0))

    if tests == 0 or errors > 0:
        return "error", f"tests={tests} errors={errors}"
    if failures > 0:
        return "killed_by_existing", f"{failures} test(s) failed"
    return "survived", "all tests passed"

def _run_pytest_on_copy(tmp_root: Path, test_dir: str, timeout: int) -> (str, str):
    report = tmp_root / "junit.xml"
    env    = _make_env(str(tmp_root))
    cmd    = [
        sys.executable, "-m", "pytest", test_dir,
        "-q", "-p", "no:cacheprovider",
        f"--junitxml={report}",
    ]
    try:
        subprocess.run(
            cmd, cwd=str(tmp_root), env=env,
            capture_output=True, text=True,
            timeout=timeout, shell=False,
        )
    except subprocess.TimeoutExpired:
        return "timeout", "subprocess timed out"

    if not report.exists():
        return "error", "pytest produced no JUnit XML report"

    return _parse_junit_xml(report)
```

**Status mapping table:**

| Condition | `status` |
|---|---|
| `TimeoutExpired` raised | `"timeout"` |
| No JUnit XML produced | `"error"` |
| `errors > 0` in XML | `"error"` |
| `tests == 0` in XML | `"error"` |
| `failures > 0`, `errors == 0` | `"killed_by_existing"` |
| `failures == 0`, `errors == 0`, `tests > 0` | `"survived"` |

After Phase B, `survived` mutants enter the Phase C generation loop. Only `killed_by_existing` counts for `score_before`; `killed_by_existing` plus `killed_by_stake` count for `score_after`.

### 12. Reporter: `write_report`

```
def write_report(results, target_path, project_root, output_path):
    output_path = Path(output_path)
    total   = len(results)
    killed  = sum(1 for r in results if r.status == "killed_by_existing")
    killed_by_stake = sum(1 for r in results if r.status == "killed_by_stake")
    score_before = round(killed / total, 2) if total > 0 else 0.0
    score_after  = round((killed + killed_by_stake) / total, 2) if total > 0 else 0.0

    target_rel = str(target_path.resolve().relative_to(project_root.resolve()))

    mutants_list = []
    for r in results:
        mutants_list.append({
            "id":                  r.record.mutant_id,
            "function":            r.record.function_name,
            "line":                r.record.line_number,
            "operator":            r.record.operator,
            "original":            r.record.original,
            "mutated":             r.record.mutated,
            "status":              r.status,
            "new_test":            r.new_test,
            "rejected_candidates": r.rejected_candidates,
        })

    report = {
        "target":       target_rel,
        "score_before": score_before,
        "score_after":  score_after,
        "mutants":      mutants_list,
    }
    payload = json.dumps(report, indent=2)

    # Atomic write: write to a sibling temp file, then rename
    tmp_path = output_path.with_suffix(".tmp")
    tmp_path.write_text(payload, encoding="utf-8")
    os.replace(tmp_path, output_path)
```

### 13. CLI: `main()`

```
def main():
    parser = argparse.ArgumentParser(
        prog="stake",
        description="Stake mutation testing tool",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    hunt = sub.add_parser("hunt", help="Run mutation testing on a target file")

    hunt.add_argument("target",
        help="Path to a Python source file or project directory")
    hunt.add_argument("--root",
        help="Project root directory (default: inferred from target)")
    hunt.add_argument("--tests", default="tests/",
        help="Test directory or glob pattern for pytest (default: tests/)")
    hunt.add_argument("--timeout", type=int, default=30,
        help="Per-mutant timeout in seconds (default: 30)")
    hunt.add_argument("--output", default="report.json",
        help="Output path for report.json (default: report.json)")
    hunt.add_argument("--module",
        help="Explicit module name override (skips auto-derivation)")
    hunt.add_argument("--attempts", type=int, default=3,
        help="Maximum generation attempts per surviving mutant (default: 3)")

    args = parser.parse_args()

    target = Path(args.target).resolve()

    # --- File validation ---
    if not target.exists():
        print(f"Error: target {target} does not exist", file=sys.stderr)
        sys.exit(1)
    if target.is_dir():
        source_files = _discover_targets(target)
        if not source_files:
            print(f"Error: no Python source files found under {target}", file=sys.stderr)
            sys.exit(1)
        target_file = source_files[0]  # single-file run per invocation
    else:
        target_file = target

    project_root = Path(args.root).resolve() if args.root else target_file.parent.resolve()

    # --- Generate mutants ---
    try:
        mutants = generate_mutants(target_file)
    except (FileNotFoundError, PermissionError, SyntaxError) as exc:
        print(f"Error: could not parse {target_file}: {exc}", file=sys.stderr)
        sys.exit(1)

    total_N = len(mutants)
    if total_N == 0:
        print("No mutants generated.")
        sys.exit(0)

    mock = os.environ.get("STAKE_MOCK") == "1"

    # --- Run mutants (all three phases) ---
    try:
        results = run_mutants(
            mutants, target_file, project_root,
            test_dir=args.tests, timeout=args.timeout,
            module_name=args.module,
            max_attempts=args.attempts,
            mock=mock,
        )
    except BaselineFailureError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    killed  = sum(1 for r in results if r.status == "killed_by_existing")
    killed_by_stake = sum(1 for r in results if r.status == "killed_by_stake")
    survived = sum(1 for r in results if r.status in ("survived", "possibly_equivalent"))
    score_before = round(killed / total_N * 100, 1) if total_N > 0 else 0.0
    score_after  = round((killed + killed_by_stake) / total_N * 100, 1) if total_N > 0 else 0.0

    # --- Write report ---
    output_path = Path(args.output)
    write_report(results, target_file, project_root, output_path)

    # --- Summary ---
    print(f"\nTotal mutants : {total_N}")
    print(f"Killed        : {killed + killed_by_stake}")
    print(f"Survived      : {survived}")
    print(f"Score before  : {score_before}%")
    print(f"Score after   : {score_after}%")
    print(f"Report written: {output_path}")

    sys.exit(0)
```

**Progress line format** (printed inside `run_mutants`):

```
[1/42] Testing mutant comparison_flip:12:4:0 ... killed
[2/42] Testing mutant arithmetic_swap:17:8:1 ... killed (by stake)
[3/42] Testing mutant numeric_tweak:22:4:2 ... survived (possibly equivalent)
[4/42] Testing mutant condition_negation:30:4:3 ... timeout
```

**Exit codes:**

| Situation | Exit code |
|---|---|
| Successful completion (some mutants may survive) | `0` |
| Baseline failure, missing/unreadable/invalid target | `1` |

**Discovery exclusions** (`_discover_targets`):

```python
EXCLUDE_PATTERNS = {
    ".git", ".kiro", "__pycache__", ".pytest_cache",
    ".venv", "venv", "env",
}
EXCLUDE_INFRA = {"mutator.py", "verifier.py", "__init__.py"}

def _discover_targets(directory: Path) -> list[Path]:
    results = []
    for p in sorted(directory.rglob("*.py")):
        parts = set(p.parts)
        if any(ex in parts for ex in EXCLUDE_PATTERNS):
            continue
        if any(str(p).endswith(sf) for sf in
               ("*.egg-info",) + tuple(EXCLUDE_PATTERNS)):
            continue
        name = p.name
        if name.startswith("test_") or name.endswith("_test.py"):
            continue
        if name in EXCLUDE_INFRA:
            continue
        results.append(p)
    return results
```

### Subprocess environment construction

```python
def _make_env(temp_copy_root: str) -> dict[str, str]:
    return {
        "PATH":                    os.environ.get("PATH", ""),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH":              temp_copy_root,
    }
```

This is identical in structure to `verifier.py`'s `env` dict. Only three keys; no host secrets ever reach test subprocesses.

---

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: Original source is never modified

*For any* list of `MutantRecord` objects and any target file, after `run_mutants` completes (regardless of individual mutant outcomes), the content of the original target file on disk is byte-for-byte identical to what it was before `run_mutants` was called.

**Validates: Requirements 2.2, 2.3**

---

### Property 2: Subprocess environment contains exactly three keys

*For any* mutant run, the environment dictionary passed to every `subprocess.run` call contains exactly the keys `PATH`, `PYTHONDONTWRITEBYTECODE`, and `PYTHONPATH` — no more, no fewer.

**Validates: Requirements 3.1, 3.2**

---

### Property 3: PYTHONPATH points at the temp copy, not the original project

*For any* mutant run, the `PYTHONPATH` value in the subprocess environment is the path to the temporary copy directory and is never equal to the original `project_root`.

**Validates: Requirements 2.5**

---

### Property 4: Status classification is exhaustive and exclusive

*For any* combination of `tests`, `failures`, and `errors` counts from a JUnit XML report, the `_parse_junit_xml` function returns exactly one of `"killed_by_existing"`, `"survived"`, `"timeout"`, or `"error"`, and never maps a timeout or error to `"killed_by_existing"`.

**Validates: Requirements 4.1, 4.2, 4.3, 4.4, 4.5**

---

### Property 5: `score_before` and `score_after` are always in `[0.0, 1.0]`

*For any* list of `MutantResult` objects with `status` values drawn from `{"killed_by_existing", "killed_by_stake", "survived", "timeout", "error", "possibly_equivalent"}`, the `score_before` and `score_after` values computed by the reporter are always in the closed interval `[0.0, 1.0]`. When the list is empty, both scores equal `0.0`.

**Validates: Requirements 7.5, 12.1, 12.2**

---

### Property 6: Report serialisation is a valid JSON round-trip

*For any* list of `MutantResult` objects, the string produced by `write_report` can be re-parsed with `json.loads` without raising an exception, and the parsed result equals the data structure that was serialised.

**Validates: Requirements 7.8, 12.3**

---

### Property 7: All mutant IDs in a single report are unique

*For any* list of `MutantResult` objects, the `id` values in the resulting report's `mutants` array are unique across all entries.

**Validates: Requirements 7.6, 12.4**

---

### Property 8: Function source extraction round-trip

*For any* valid Python source text that contains at least one `FunctionDef` or `AsyncFunctionDef`, calling `_extract_function_source` with that function's name and re-parsing the result produces an AST node with the same name and the same body as the original.

**Validates: Requirements 14.2**

---

## Error Handling

| Error | Location | Handling |
|---|---|---|
| `FileNotFoundError` / `PermissionError` on target | CLI `main()` | Print message to stderr, exit 1 |
| `SyntaxError` on target | CLI `main()` | Print message to stderr, exit 1 |
| Baseline failure | `run_mutants` | Raise `BaselineFailureError`; CLI catches it, exits 1 |
| Mutant subprocess timeout | `_run_pytest_on_copy` | Catch `subprocess.TimeoutExpired`; return `"timeout"` |
| No JUnit XML produced | `_run_pytest_on_copy` | Return `"error"` |
| Malformed JUnit XML | `_parse_junit_xml` | Let `ET.ParseError` propagate; caller records `"error"` |
| Module name ambiguity | `_derive_module_name` | Return ambiguous flag; caller emits stderr warning |
| `SyntaxError` in `_extract_function_source` | `_extract_function_source` | Fall back to full `original_source` |
| `GeneratorError` from `generate_test()` | `_run_generation_loop` | Append `{"test": "", "reason": str(exc)}` to `rejected_candidates`; count as a failed attempt; continue |
| Atomic write failure | `write_report` | Let `OSError` propagate to CLI |

---

## Testing Strategy

### Fixture design

`tests/fixtures/calc.py` — a small module with boundary comparisons so mutants are deterministic:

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

`tests/fixtures/test_calc.py` — a minimal test suite that kills the obvious mutants:

```python
from calc import add, is_adult, clamp

def test_add():
    assert add(1, 2) == 3

def test_is_adult_boundary():
    assert is_adult(18) is True
    assert is_adult(17) is False

def test_clamp():
    assert clamp(5, 0, 10) == 5
    assert clamp(-1, 0, 10) == 0
    assert clamp(11, 0, 10) == 10
```

### Unit test approach

All subprocess calls in `runner.py` are patched with `unittest.mock.patch("subprocess.run")`. Mock returns a `CompletedProcess` stub and writes a fixture JUnit XML to the path the code expects. This lets tests run fast without spawning real subprocesses.

Generation loop tests use `unittest.mock.patch` on `stake.runner.generate_test` and `stake.runner.verify`. All such tests set `mock=True` or `STAKE_MOCK=1` so no Gemini API key is required.

Key test classes:

- `TestBaselineRun` — passes/fails, raises `BaselineFailureError`, does not count as a mutant
- `TestMutantIsolation` — original file unchanged after full run, all temp dirs cleaned up
- `TestStatusClassification` — per-status unit tests (killed, survived, timeout, error)
- `TestModuleNameDerivation` — standalone, package, src-layout, explicit override, warning path
- `TestSubprocessEnv` — exactly three keys, no secrets, PYTHONPATH is temp root
- `TestFunctionSourceExtraction` — normal function, `<module>` fallback, function not found
- `TestGenerationLoop` — verify accepted, all rejected → `possibly_equivalent`, `GeneratorError` handling, mock mode
- `TestReporter` — score formula (before and after), field order, atomic write, round-trip JSON
- `TestCLI` — argparse options (including `--attempts`), progress output, summary format, exit codes
- `TestVerifierCompatibility` — regression: derived module name works with `verifier._run_pytest`

### Property-based tests (Hypothesis)

All property tests use `hypothesis.given` with `min_examples=100`.

**`TestReporterProperties`** in `tests/test_reporter.py`:

```python
from hypothesis import given, settings
from hypothesis.strategies import lists, sampled_from, builds, text, integers

STATUS_VALUES = ["killed_by_existing", "killed_by_stake", "survived",
                 "timeout", "error", "possibly_equivalent"]

mutant_result_strategy = builds(
    MutantResult,
    record=...,   # builds a minimal MutantRecord with generated fields
    status=sampled_from(STATUS_VALUES),
    ...
)

# Feature: runner-cli, Property 5: score_before and score_after in [0.0, 1.0]
@given(lists(mutant_result_strategy))
def test_score_before_in_range(results): ...

# Feature: runner-cli, Property 6: valid JSON round-trip
@given(lists(mutant_result_strategy))
def test_report_is_valid_json(results): ...

# Feature: runner-cli, Property 7: unique IDs
@given(lists(mutant_result_strategy))
def test_report_ids_are_unique(results): ...
```

**`TestClassificationProperties`** in `tests/test_runner.py`:

```python
# Feature: runner-cli, Property 4: classification is exhaustive and exclusive
@given(tests=integers(min_value=1, max_value=100),
       failures=integers(min_value=0, max_value=10),
       errors=integers(min_value=0, max_value=10))
def test_classification_exhaustive(tests, failures, errors): ...
```

### Verifier compatibility regression

```python
def test_module_name_compatible_with_verifier():
    """Derived module name must be accepted by verifier._run_pytest."""
    # Standalone layout
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "calc.py"
        p.write_text(CALC_SOURCE, encoding="utf-8")
        name, _ = _derive_module_name(p, Path(tmp))
        assert name == "calc"
        status, _ = _run_pytest(name, CALC_SOURCE, TRIVIAL_TEST, timeout=10)
        assert status == "passed"
```

---

## Design Decisions

**Why JUnit XML for subprocess result parsing?**
`verifier.py` already uses `--junitxml` and `xml.etree.ElementTree` to parse pytest output. Using the same approach in `runner.py` keeps the two modules consistent, avoids parsing free-form stdout (fragile), and means the same XML parsing helper can be used in both. Only stdlib is required.

**Why `shutil.copytree` with `ignore_patterns`?**
It is the simplest stdlib way to copy a directory tree while excluding specific subdirectory names. `dirs_exist_ok=True` lets the temp dir be pre-created by `tempfile.TemporaryDirectory` before the copy, keeping cleanup deterministic via the context manager. The ignore list mirrors the exclusions in the verifier and in common Python packaging practice.

**Why atomic JSON write (write-then-rename)?**
A partial write leaves a corrupt file that downstream tools cannot parse. `os.replace` is atomic on POSIX and Windows (same drive), so the output path either holds the full payload or the previous file — never a truncated intermediate. Using a `.tmp` sibling file keeps the rename on the same filesystem, guaranteeing atomicity.

**Why `argparse` over `click` or `typer`?**
The runtime-only-stdlib constraint (Requirement 9.1) rules out every third-party CLI framework. `argparse` is in the standard library, is well-understood, and the CLI surface is small enough that its verbosity is not a problem.

**Why `subprocess.run` with `shell=False`?**
`shell=True` would interpret the command string through the OS shell, introducing quoting and injection risks. `shell=False` takes a list of arguments, is safer, and is consistent with how `verifier.py` runs subprocesses (Requirement 2.6).

**Why mock mode for all generation-related tests?**
`generate_test()` requires a live Gemini API key in real mode. Mock mode (`STAKE_MOCK=1`) returns a deliberately weak test without any network call, allowing the entire generation loop to be exercised in CI without credentials. The verifier still runs fully — it will reject the mock test — which is the correct observable behaviour for `possibly_equivalent` outcomes in tests.

**Security disclaimer.**
Temp-copy isolation prevents Stake from accidentally modifying your source files. It is **not** a security sandbox. Mutation testing executes the project's test suite — if that test suite performs network calls, database writes, or other side effects, those effects will occur during each mutant run. Only run Stake against projects you trust.

---

## `pyproject.toml` additions

```toml
[project.scripts]
stake = "stake.cli:main"

[project.optional-dependencies]
test = ["pytest", "hypothesis"]
```

## `.gitignore` additions

```
.stake_cache/
.env
```

---

## Function-Level Mutation Filtering

Covers Requirement 17. `--function NAME` selects one lexical function definition, including regular and async functions, methods, and nested definitions. The selected mutants still carry complete module source and original structural paths.

### Interfaces and resolution

```python
def generate_mutants(source_path, is_test_file=None, function_name=None) -> list[MutantRecord]: ...

class ASTWalker:
    def __init__(self, source, tree, is_test_file, function_node=None): ...

def _find_function(tree, function_name, source_path) -> ast.FunctionDef | ast.AsyncFunctionDef: ...
```

`_find_function` validates a non-empty Python identifier and records matching definitions with their AST ancestors. A sole match is selected. A matching definition containing all other same-name matches is selected as the outer definition; unrelated matches are ambiguous regardless of their depths. Missing and ambiguous names raise `ValueError`. Qualified names are not introduced.

### Structural ownership

`ASTWalker` tracks the actual function-definition nodes alongside its existing function-name stack. A candidate belongs to the innermost definition on that stack. Filtering in `_emit` checks identity with the selected node instead of source line numbers. This includes that definition's decorators, defaults and annotations and excludes nested definitions, even when names repeat. Their metadata is attributed lexically, consistently with unfiltered generation; defaults and decorators may execute in an enclosing runtime scope.

Line ranges are insufficient: they omit decorators preceding `def`, include nested functions, and cannot distinguish duplicate lexical definitions. Structural ownership preserves the exact full-run AST paths and function-source extraction for each selected record. Runner function-source slicing uses physical newline boundaries, avoiding incorrect slices when earlier strings contain Unicode line separators.

### Construction cost and IDs

Unrelated candidates are counted after no-op filtering but never reach structural path search or `_build_source`. Their complete mutated modules are never copied, unparsed or compiled. Existing local operator-node transformations and rendering remain necessary for candidate counting and deduplication; this is not a zero-cost traversal of unrelated code.

The ID suffix is `len(records) + skipped_candidates`, preserving ordinary-case full-run equality. An earlier unrelated candidate that would fail full-run compile validation is still counted in filtered mode. Consequently suffixes may differ, although all other fields match by `(operator, ast_path, mutated)`, and filtered IDs remain deterministic and unique. Universal legacy accepted-index equality cannot be guaranteed without compiling unrelated candidates, caching a prior full run, or breaking unfiltered ID compatibility. No such breaking change is made.

### CLI and tests

The CLI passes only selected mutants to the existing Runner and Reporter. Missing, invalid and ambiguous names exit 1 without writing a report. A valid baseline with an existing but mutation-free function produces an empty report, an explanatory stderr note, and exit 0. Scores and report structure are unchanged and use selected mutants only.

Tests compare complete records against full-run structural subsets, including decorated, async, nested, closure and method cases. They cover duplicates at different depths, invalid names, empty parent selections, Unicode source extraction, and the documented ID-rank exception. A 500-function synthetic module spies on complete-source construction and compilation and checks that only the selected function's three mutants are built. Unfiltered behavior is also checked against main during the audit.
