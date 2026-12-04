"""Mutation runner for Stake — Phase 02.

Security note: temp-directory isolation is NOT a security sandbox.
Only run Stake against trusted projects.
"""
from __future__ import annotations

import ast
import io
import keyword
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tokenize
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from stake.mutator import MutantRecord, _node_at_path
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
    "__pycache__", "*.py[cod]", ".git", ".kiro", ".venv", ".venv*",
    "venv", "venv*", "env", "ENV", ".pytest_cache", "*.egg-info", ".stake_cache",
    ".env", ".env.*", ".aws", ".ssh", ".gnupg", ".codex", ".agents",
    "credentials*", ".credentials*", "secrets*", ".secrets*", "*.pem", "*.key",
    ".pypirc", ".netrc", "_netrc", ".npmrc", ".cache", ".mypy_cache",
    ".ruff_cache", ".hypothesis", ".tox", ".nox", "node_modules",
    "build", "dist", ".idea", ".vscode", "*.p12", "*.pfx",
)


def _ignored_paths(directory: str, names: list[str]) -> set[str]:
    excluded = set(_IGNORE(directory, names))
    for name in names:
        path = Path(directory) / name
        if path.is_symlink() or (path.is_dir() and (path / "pyvenv.cfg").exists()):
            excluded.add(name)
    return excluded


def _copy_project(project_root: Path, tmp_path: Path) -> None:
    if tmp_path.resolve().is_relative_to(project_root.resolve()):
        raise ValueError("temporary project copy must be outside the original project")
    shutil.copytree(project_root, tmp_path, dirs_exist_ok=True, ignore=_ignored_paths)


def _make_env(temp_copy_root: str) -> dict[str, str]:
    env: dict[str, str] = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": os.pathsep.join(
            str(p) for p in (Path(temp_copy_root) / "src", Path(temp_copy_root)) if p.is_dir()
        ) or temp_copy_root,
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    }
    # Windows: asyncio (and therefore pytest) requires SYSTEMROOT / SYSTEMDRIVE.
    # Include them when present so the subprocess can initialise correctly.
    for win_key in ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP"):
        value = os.environ.get(win_key)
        if value is not None:
            env[win_key] = value
    return env


def _parse_junit_xml(report_path: Path) -> tuple[str, str]:
    try:
        root = ET.parse(report_path).getroot()
        suites = list(root.iter("testsuite"))
        if not suites:
            return "error", "no testsuite element in JUnit XML"
        # Only leaf suites contribute counts; parent suites may aggregate them.
        suites = [s for s in suites if s.find("testsuite") is None]
        counts = {name: sum(int(s.get(name, 0)) for s in suites)
                  for name in ("tests", "errors", "failures", "skipped")}
        if any(value < 0 for value in counts.values()):
            return "error", "invalid JUnit counts"
        failures = list(root.iter("failure"))
        if (counts["tests"] <= counts["skipped"] or counts["errors"] or
                list(root.iter("error"))):
            return "error", "empty, entirely skipped, or errored test suite"
        if counts["failures"]:
            if len(failures) != counts["failures"]:
                return "error", "inconsistent JUnit failure count"
            for failure in failures:
                kind = failure.get("type", "").rsplit(".", 1)[-1]
                message = failure.get("message", "")
                if kind != "AssertionError" and not re.match(r"^(AssertionError\b|assert\s)", message):
                    return "error", "test failed without an assertion"
            return "killed_by_existing", f"{len(failures)} assertion failure(s)"
        if failures:
            return "error", "inconsistent JUnit failure count"
        return "survived", "all executed tests passed"
    except (OSError, ET.ParseError, ValueError):
        return "error", "missing or malformed JUnit XML"


def _run_pytest_on_copy(
    tmp_root: Path, test_dir: str, timeout: int, target_rel: Path | None = None,
) -> tuple[str, str]:
    report = tmp_root / "_junit.xml"
    report.unlink(missing_ok=True)
    env    = _make_env(str(tmp_root))
    cmd    = [
        sys.executable, "-m", "pytest", test_dir,
        "-q", "-p", "no:cacheprovider",
        "-o", "addopts=", "-o", "pythonpath=",
        f"--junitxml={report}",
    ]
    if target_rel is not None:
        module, _ = _derive_module_name(tmp_root / target_rel, tmp_root)
        # A project conftest or editable install can force imports back into the
        # checkout. Check the loaded target at session end, independently of XML.
        bootstrap = (
            "import os, sys, pytest\n"
            "from pathlib import Path\n"
            "module, expected = sys.argv[1:3]\n"
            "class ImportGuard:\n"
            "    def pytest_sessionfinish(self, session, exitstatus):\n"
            "        loaded = sys.modules.get(module)\n"
            "        if loaded is not None:\n"
            "            actual = getattr(loaded, '__file__', '')\n"
            "            if not actual or Path(actual).resolve() != Path(expected).resolve():\n"
            "                session.exitstatus = 3\n"
            "sys.exit(pytest.main(sys.argv[3:], plugins=[ImportGuard()]))\n"
        )
        cmd = [sys.executable, "-c", bootstrap, module, str(tmp_root / target_rel)] + cmd[3:]
    try:
        completed = subprocess.run(
            cmd, cwd=str(tmp_root), env=env,
            capture_output=True, text=True,
            timeout=timeout, shell=False,
        )
    except subprocess.TimeoutExpired:
        return "timeout", "subprocess timed out"
    except OSError:
        return "error", "could not start pytest subprocess"
    if completed.returncode not in (0, 1):
        return "error", f"pytest exited with code {completed.returncode}"
    if not report.exists():
        if re.search(r"No module named '?pytest'?", completed.stderr or ""):
            # The child runs with a stripped environment, so user-site packages
            # (pip install --user) are not visible to it. Say so instead of
            # blaming the project's tests.
            return "error", (
                "pytest is not importable in the isolated test subprocess. Install pytest "
                "into the interpreter's own site-packages or a virtual environment "
                "(packages installed with 'pip install --user' are not visible to it)"
            )
        return "error", "pytest produced no JUnit XML report"
    status, detail = _parse_junit_xml(report)
    expected_code = 1 if status == "killed_by_existing" else 0
    if status != "error" and completed.returncode != expected_code:
        return "error", "pytest exit code disagrees with JUnit XML"
    return status, detail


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
        # Preserve the copied bytes and their declared source encoding.
        status, detail = _run_pytest_on_copy(tmp_path, test_dir, timeout, rel)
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
        status, _ = _run_pytest_on_copy(tmp_path, test_dir, timeout, rel)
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

    if parts[-1] == "__init__" and len(parts) > 1:
        parts.pop()
        stem = parts[-1]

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


def _extract_function_source(
    original_source: str, function_name: str, ast_path: list | None = None,
) -> str:
    if function_name == "<module>":
        return original_source
    try:
        tree = ast.parse(original_source)
    except SyntaxError:
        return original_source
    # AST line numbers count physical newlines, not Unicode separators inside
    # string literals or docstrings (which str.splitlines would also split).
    lines = io.StringIO(original_source).readlines()
    functions = [n for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == function_name]
    if ast_path:
        ancestors = [_node_at_path(tree, ast_path[:i]) for i in range(len(ast_path) + 1)]
        functions = [n for n in reversed(ancestors) if n in functions][:1]
    if len(functions) == 1:
        node = functions[0]
        start = min([node.lineno] + [d.lineno for d in node.decorator_list])
        return "".join(lines[start - 1:node.end_lineno])
    return original_source


def _read_test_files(test_dir_path: Path) -> str:
    if not test_dir_path.exists():
        return ""
    files = []
    if test_dir_path.is_file():
        files = [test_dir_path]
    else:
        for directory, dirs, names in os.walk(test_dir_path):
            ignored = _ignored_paths(directory, dirs + names)
            dirs[:] = sorted(d for d in dirs if d not in ignored)
            files.extend(Path(directory) / name for name in names
                         if name not in ignored and name.endswith(".py") and
                         (name.startswith("test_") or name.endswith("_test.py")))
    parts = []
    for f in sorted(set(files)):
        try:
            with tokenize.open(f) as stream:
                parts.append(stream.read())
        except (OSError, UnicodeError, SyntaxError) as exc:
            raise ValueError(f"Cannot read test source: {f}") from exc
    return "\n\n".join(parts)


def _run_generation_loop(
    result: MutantResult,
    max_attempts: int,
    mock: bool,
    timeout: int = 30,
) -> None:
    seen_candidates: set[str] = set()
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

        # The Generator caches by prompt and exposes no cache-bypass parameter.
        # Re-verifying the same response cannot create a new candidate.
        candidate_key = test_code.strip()
        if candidate_key in seen_candidates:
            break
        seen_candidates.add(candidate_key)

        vr = verify(
            original_source  = result.original_source,
            mutant_source    = result.mutant_source,
            test_code        = test_code,
            module_name      = result.module_name,
            target_function  = result.record.function_name,
            timeout          = timeout,
        )
        if vr.accepted:
            result.status   = "killed_by_stake"
            result.new_test = test_code
            return
        result.rejected_candidates.append({"test": test_code, "reason": vr.reason})
        if any(token in vr.reason for token in ("(error:", "(timeout:", "(no_tests:")):
            result.status = "error"
            return

    result.status = "possibly_equivalent" if seen_candidates else "survived"


def validate_inputs(
    target_path: Path | str, project_root: Path | str, test_dir: str,
    timeout: int, module_name: str | None, max_attempts: int,
) -> tuple[Path, Path, str]:
    """Validate public API inputs before copying or executing any project code."""
    target, root = Path(target_path).resolve(), Path(project_root).resolve()
    if type(timeout) is not int or timeout <= 0:
        raise ValueError("timeout must be a positive integer")
    if type(max_attempts) is not int or max_attempts <= 0:
        raise ValueError("attempts must be a positive integer")
    if not root.is_dir():
        raise ValueError("project root must be an existing directory")
    if not target.is_file() or target.suffix != ".py":
        raise ValueError("target must be one existing Python file; directory targets are unsupported")
    try:
        target.relative_to(root)
    except ValueError:
        raise ValueError("target must be inside the project root") from None
    test_path = Path(test_dir)
    if test_path.is_absolute() or not str(test_dir) or str(test_dir).startswith("-"):
        raise ValueError("tests must be a relative file or directory inside the project root")
    try:
        resolved_tests = (root / test_path).resolve()
        resolved_tests.relative_to(root)
    except ValueError:
        raise ValueError("tests must be inside the project root") from None
    if not resolved_tests.exists():
        raise ValueError("test path does not exist inside the project root")
    if module_name is not None and (not module_name or any(
        not p.isidentifier() or keyword.iskeyword(p) for p in module_name.split(".")
    )):
        raise ValueError("module must be a valid dotted Python import name")
    return target, root, resolved_tests.relative_to(root).as_posix()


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
    target_path, project_root, test_dir = validate_inputs(
        target_path, project_root, test_dir, timeout, module_name, max_attempts,
    )
    ids = [r.mutant_id for r in mutants]
    if len(ids) != len(set(ids)):
        raise ValueError("mutant identifiers must be unique")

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

    if not all(p.isidentifier() and not keyword.iskeyword(p) for p in module_name.split(".")):
        raise ValueError("target does not have a valid Python module name")
    with tokenize.open(target_path) as stream:
        original_source = stream.read()
    existing_tests  = _read_test_files(project_root / test_dir)

    _run_baseline(project_root, target_path, original_source, test_dir, timeout)

    results: list[MutantResult] = []
    total = len(mutants)

    for n, record in enumerate(mutants, 1):
        t0      = time.monotonic()
        status  = _run_one_mutant(record, target_path, project_root, test_dir, timeout)
        elapsed = time.monotonic() - t0

        func_src = _extract_function_source(original_source, record.function_name, record.ast_path)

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
            _run_generation_loop(result, max_attempts, mock, timeout)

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
