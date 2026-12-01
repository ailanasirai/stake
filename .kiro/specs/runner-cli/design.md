# Design Document

## Overview

Phase 02 of Stake adds the mutation runner, reporter, and CLI on top of the mutant generator built in Phase 01. Its job is straightforward: take the `MutantRecord` list from `generate_mutants`, run the project's existing pytest suite against each mutant in an isolated temporary copy of the project, classify each result, and write `report.json`. It also wires up the `stake hunt` CLI entry point.

The design is intentionally lightweight. It reuses the subprocess isolation pattern already proven in `stake/verifier.py` — stripped environment, `--junitxml` output, `subprocess.run` with `shell=False` — and adds nothing heavier than what the requirements demand.

**Scope boundary.** Phase 02 ends at `score_before`: how many mutants the existing test suite kills. The LLM generator (`stake/generator.py`) is not called. `Mutant_Result` is populated with all fields the generator needs so Phase 03 can call it without touching the runner.

---

## Architecture

### File layout after Phase 02

```
stake/
├── __init__.py          # unchanged
├── mutator.py           # unchanged (Phase 01)
├── verifier.py          # unchanged (Phase 01)
├── runner.py            # NEW — baseline + mutant execution loop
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
       │  pattern reuse (env dict, --junitxml, subprocess.run)
       │  ┌───────────────┐
       ├──│  verifier.py  │  (read-only reference — not called by runner)
       │  └───────────────┘
       │
       │  populates MutantResult with fields for Phase 03
       │  ┌───────────────┐
       ├──│ generator.py  │  (not called — data flow only)
       │  └───────────────┘
       │
       │ returns list[MutantResult]
       ▼
┌──────────────┐
│ reporter.py  │  write_report() → report.json
└──────────────┘
```

**Data flow summary:**

```
generate_mutants(target_path)
  → list[MutantRecord]
      → run_mutants(mutants, target_path, project_root, test_dir, timeout)
          → list[MutantResult]
              → write_report(results, target_path, project_root, output_path)
                  → report.json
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
) -> list[MutantResult]:
    """Execute the existing test suite against each mutant.

    Steps:
      1. Perform the Baseline_Run. Raise BaselineFailureError on failure.
      2. For each MutantRecord, copy the project to a temp dir, inject the
         mutant source, run pytest, classify the result, clean up.
      3. Return the full list of MutantResult objects.

    Never modifies any file in project_root.
    """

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
    status: str                     # "killed_by_existing" | "survived" |
                                    #  "timeout" | "error"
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
  "target": "stake/mutator.py",
  "score_before": 0.73,
  "mutants": [
    {
      "id": "comparison_flip:42:8:0",
      "function": "generate_mutants",
      "line": 42,
      "operator": "comparison_flip",
      "original": "x < y",
      "mutated": "x <= y",
      "status": "killed_by_existing",
      "new_test": null,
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
def run_mutants(mutants, target_path, project_root, test_dir, timeout):
    original_source = target_path.read_text(encoding="utf-8")
    module_name, ambiguous = _derive_module_name(target_path, project_root)
    if ambiguous:
        print(f"WARNING: ambiguous module name '{module_name}'; supply --module to override",
              file=sys.stderr)

    test_dir_path = project_root / test_dir
    existing_tests = _read_test_files(test_dir_path)

    # Baseline
    _baseline_run(project_root, target_path, original_source, test_dir, timeout)

    results = []
    for record in mutants:
        t0 = time.monotonic()
        status = _run_one_mutant(record, target_path, project_root, test_dir, timeout)
        duration = time.monotonic() - t0

        func_src = _extract_function_source(original_source, record.function_name)

        results.append(MutantResult(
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
        ))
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

### 8. Module Name Derivation Algorithm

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

### 9. Function Source Extraction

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

### 10. JUnit XML Parsing and Status Classification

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

Only `"killed_by_existing"` counts as a kill for `score_before`.

### 11. Reporter: `write_report`

```
def write_report(results, target_path, project_root, output_path):
    output_path = Path(output_path)
    total   = len(results)
    killed  = sum(1 for r in results if r.status == "killed_by_existing")
    score   = round(killed / total, 2) if total > 0 else 0.0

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
            "new_test":            None,
            "rejected_candidates": [],
        })

    report = {
        "target":       target_rel,
        "score_before": score,
        "mutants":      mutants_list,
    }
    payload = json.dumps(report, indent=2)

    # Atomic write: write to a sibling temp file, then rename
    tmp_path = output_path.with_suffix(".tmp")
    tmp_path.write_text(payload, encoding="utf-8")
    os.replace(tmp_path, output_path)
```

### 12. CLI: `main()`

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
        # For directory targets, process each file (or first file — per requirements,
        # the simplest approach is to run on each discovered file in turn)
        target_file = source_files[0]  # Phase 02: single-file run per invocation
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

    # --- Module override ---
    if args.module:
        # Inject override by passing it through run_mutants
        pass  # run_mutants accepts module_name param

    # --- Run mutants ---
    try:
        results = run_mutants(
            mutants, target_file, project_root,
            test_dir=args.tests, timeout=args.timeout,
            module_name=args.module,
        )
    except BaselineFailureError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    # --- Progress output (printed per-mutant inside run_mutants callback) ---
    # run_mutants calls an optional progress_callback(n, N, result)
    killed  = sum(1 for r in results if r.status == "killed_by_existing")
    survived = sum(1 for r in results if r.status == "survived")
    score   = round(killed / total_N * 100, 1) if total_N > 0 else 0.0

    # --- Write report ---
    output_path = Path(args.output)
    write_report(results, target_file, project_root, output_path)

    # --- Summary ---
    print(f"\nTotal mutants : {total_N}")
    print(f"Killed        : {killed}")
    print(f"Survived      : {survived}")
    print(f"Score before  : {score}%")
    print(f"Report written: {output_path}")

    sys.exit(0)
```

**Progress line format** (printed inside `run_mutants` or via callback):

```
[1/42] Testing mutant comparison_flip:12:4:0 ... killed
[2/42] Testing mutant arithmetic_swap:17:8:1 ... survived
[3/42] Testing mutant numeric_tweak:22:4:2 ... timeout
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

### Property 5: `score_before` is always in `[0.0, 1.0]`

*For any* list of `MutantResult` objects with `status` values drawn from `{"killed_by_existing", "survived", "timeout", "error"}`, the `score_before` value computed by the reporter is always in the closed interval `[0.0, 1.0]`. When the list is empty, `score_before` equals `0.0`.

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

Key test classes:

- `TestBaselineRun` — passes/fails, raises `BaselineFailureError`, does not count as a mutant
- `TestMutantIsolation` — original file unchanged after full run, all temp dirs cleaned up
- `TestStatusClassification` — per-status unit tests (killed, survived, timeout, error)
- `TestModuleNameDerivation` — standalone, package, src-layout, explicit override, warning path
- `TestSubprocessEnv` — exactly three keys, no secrets, PYTHONPATH is temp root
- `TestFunctionSourceExtraction` — normal function, `<module>` fallback, function not found
- `TestReporter` — score formula, field order, atomic write, round-trip JSON
- `TestCLI` — argparse options, progress output, summary format, exit codes
- `TestVerifierCompatibility` — regression: derived module name works with `verifier._run_pytest`

### Property-based tests (Hypothesis)

All property tests use `hypothesis.given` with `min_examples=100`.

**`TestReporterProperties`** in `tests/test_reporter.py`:

```python
from hypothesis import given, settings
from hypothesis.strategies import lists, sampled_from, builds, text, integers

mutant_result_strategy = builds(
    MutantResult,
    record=...,   # builds a minimal MutantRecord with generated fields
    status=sampled_from(["killed_by_existing", "survived", "timeout", "error"]),
    ...
)

# Feature: runner-cli, Property 5: score_before in [0.0, 1.0]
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
