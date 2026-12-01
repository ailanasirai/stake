"""Mutation runner for Stake — Phase 02.

Security note: temp-directory isolation is NOT a security sandbox.
Only run Stake against trusted projects.
"""
from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from stake.mutator import MutantRecord
from stake.generator import GeneratorError, generate_test
from stake.verifier import verify


class BaselineFailureError(Exception):
    """Raised when the existing test suite fails on the original source."""


@dataclass
class MutantResult:
    """All data for one mutant across the full pipeline."""
    record:              MutantRecord
    status:              str
    duration_seconds:    float
    original_source:     str
    mutant_source:       str
    module_name:         str
    target_path:         Path
    project_root:        Path
    function_source:     str
    existing_tests:      str
    new_test:            str | None = None
    rejected_candidates: list[dict] = field(default_factory=list)


VALID_STATUSES = frozenset({
    "killed_by_existing", "survived", "timeout", "error",
    "killed_by_stake", "possibly_equivalent",
})

_IGNORE = shutil.ignore_patterns(
    "__pycache__", "*.pyc", ".git", ".kiro", ".venv",
    "venv", "env", ".pytest_cache", "*.egg-info", ".stake_cache",
)


def _copy_project(project_root: Path, tmp_path: Path) -> None:
    shutil.copytree(project_root, tmp_path, dirs_exist_ok=True, ignore=_IGNORE)


def _make_env(temp_copy_root: str) -> dict[str, str]:
    env: dict[str, str] = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": temp_copy_root,
    }
    # Windows: asyncio (and therefore pytest) requires SYSTEMROOT / SYSTEMDRIVE.
    # Include them when present so the subprocess can initialise correctly.
    for win_key in ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP"):
        value = os.environ.get(win_key)
        if value is not None:
            env[win_key] = value
    return env


def _parse_junit_xml(report_path: Path) -> tuple[str, str]:
    root = ET.parse(report_path).getroot()
    suite = root if root.tag == "testsuite" else root.find("testsuite")
    if suite is None:
        return "error", "no testsuite element in JUnit XML"
    tests    = int(suite.get("tests",    0))
    errors   = int(suite.get("errors",   0))
    failures = int(suite.get("failures", 0))
    if tests == 0 or errors > 0:
        return "error", f"tests={tests} errors={errors}"
    if failures > 0:
        return "killed_by_existing", f"{failures} test(s) failed"
    return "survived", "all tests passed"


def _run_pytest_on_copy(tmp_root: Path, test_dir: str, timeout: int) -> tuple[str, str]:
    report = tmp_root / "_junit.xml"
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


def _run_baseline(
    project_root: Path,
    target_path: Path,
    original_source: str,
    test_dir: str,
    timeout: int,
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        _copy_project(project_root, tmp_path)
        rel = target_path.resolve().relative_to(project_root.resolve())
        (tmp_path / rel).write_text(original_source, encoding="utf-8")
        status, detail = _run_pytest_on_copy(tmp_path, test_dir, timeout)
    if status in ("timeout", "error"):
        raise BaselineFailureError(
            f"Baseline run failed ({status}): {detail}. "
            "Fix the existing test suite before running mutation testing."
        )
    if status == "killed_by_existing":
        raise BaselineFailureError(
            f"Baseline: {detail}. The existing test suite already has failures."
        )


def _run_one_mutant(
    record: MutantRecord,
    target_path: Path,
    project_root: Path,
    test_dir: str,
    timeout: int,
) -> str:
    rel = target_path.resolve().relative_to(project_root.resolve())
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        _copy_project(project_root, tmp_path)
        (tmp_path / rel).write_text(record.mutated_source, encoding="utf-8")
        status, _ = _run_pytest_on_copy(tmp_path, test_dir, timeout)
    return status


def _derive_module_name(target_path: Path, project_root: Path) -> tuple[str, bool]:
    try:
        rel = target_path.resolve().relative_to(project_root.resolve())
    except ValueError:
        return target_path.stem, True

    parts = list(rel.with_suffix("").parts)
    stem  = parts[-1]

    # Strip leading 'src' for src-layout
    raw_parts = list(rel.parts)
    if raw_parts[0] == "src" and len(parts) > 1:
        parts = parts[1:]

    if len(parts) == 1:
        return stem, False

    pkg_parts = parts[:-1]
    base = project_root.resolve()
    if raw_parts[0] == "src":
        base = base / "src"

    for i in range(len(pkg_parts)):
        pkg_dir = base / Path(*pkg_parts[: i + 1])
        if not (pkg_dir / "__init__.py").exists():
            return stem, True

    return ".".join(parts), False


def _extract_function_source(original_source: str, function_name: str) -> str:
    if function_name == "<module>":
        return original_source
    try:
        tree = ast.parse(original_source)
    except SyntaxError:
        return original_source
    lines = original_source.splitlines(keepends=True)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == function_name:
                return "".join(lines[node.lineno - 1 : node.end_lineno])
    return original_source


def _read_test_files(test_dir_path: Path) -> str:
    if not test_dir_path.exists():
        return ""
    files = sorted(
        list(test_dir_path.rglob("test_*.py")) +
        list(test_dir_path.rglob("*_test.py"))
    )
    parts = []
    for f in sorted(set(files)):
        try:
            parts.append(f.read_text(encoding="utf-8"))
        except OSError:
            pass
    return "\n\n".join(parts)


def _run_generation_loop(
    result: MutantResult,
    max_attempts: int,
    mock: bool,
) -> None:
    for _ in range(max_attempts):
        try:
            test_code = generate_test(
                module_name    = result.module_name,
                function_name  = result.record.function_name,
                function_source= result.function_source,
                existing_tests = result.existing_tests,
                original       = result.record.original,
                mutated        = result.record.mutated,
                line_number    = result.record.line_number,
                mock           = mock,
            )
        except GeneratorError as exc:
            result.rejected_candidates.append({"test": "", "reason": str(exc)})
            continue

        vr = verify(
            original_source  = result.original_source,
            mutant_source    = result.mutant_source,
            test_code        = test_code,
            module_name      = result.module_name,
            target_function  = result.record.function_name,
        )
        if vr.accepted:
            result.status   = "killed_by_stake"
            result.new_test = test_code
            return
        result.rejected_candidates.append({"test": test_code, "reason": vr.reason})

    result.status = "possibly_equivalent"


def run_mutants(
    mutants:      list[MutantRecord],
    target_path:  Path | str,
    project_root: Path | str,
    test_dir:     str  = "tests/",
    timeout:      int  = 30,
    module_name:  str | None = None,
    max_attempts: int  = 3,
    mock:         bool | None = None,
) -> list[MutantResult]:
    target_path  = Path(target_path).resolve()
    project_root = Path(project_root).resolve()

    if mock is None:
        mock = os.environ.get("STAKE_MOCK") == "1"

    if module_name is None:
        module_name, ambiguous = _derive_module_name(target_path, project_root)
        if ambiguous:
            print(
                f"Warning: could not determine module name for "
                f"{target_path.name}; using '{module_name}'. "
                "Pass --module to override.",
                file=sys.stderr,
            )

    original_source = target_path.read_text(encoding="utf-8")
    existing_tests  = _read_test_files(project_root / test_dir)

    _run_baseline(project_root, target_path, original_source, test_dir, timeout)

    results: list[MutantResult] = []
    total = len(mutants)

    for n, record in enumerate(mutants, 1):
        t0      = time.monotonic()
        status  = _run_one_mutant(record, target_path, project_root, test_dir, timeout)
        elapsed = time.monotonic() - t0

        func_src = _extract_function_source(original_source, record.function_name)

        result = MutantResult(
            record           = record,
            status           = status,
            duration_seconds = elapsed,
            original_source  = original_source,
            mutant_source    = record.mutated_source,
            module_name      = module_name,
            target_path      = target_path,
            project_root     = project_root,
            function_source  = func_src,
            existing_tests   = existing_tests,
        )

        if status == "survived":
            _run_generation_loop(result, max_attempts, mock)

        outcome_word = {
            "killed_by_existing":  "killed",
            "killed_by_stake":     "killed (by stake)",
            "possibly_equivalent": "survived (possibly equivalent)",
            "timeout":             "timeout",
            "error":               "error",
        }.get(result.status, result.status)
        print(f"[{n}/{total}] Testing mutant {record.mutant_id} ... {outcome_word}")

        results.append(result)

    return results
