"""Verifier: decides whether an LLM-written test is trustworthy.

A candidate test is accepted only if ALL four rules hold:
  1. It passes on the original code.
  2. It fails on the mutant, with an assertion failure (not a crash or import error).
  3. It is stable: passes on the original 3 times in a row.
  4. It genuinely asserts something about the target function.
"""

import ast
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

STABILITY_RUNS = 3
DEFAULT_TIMEOUT = 20


@dataclass
class VerifyResult:
    accepted: bool
    reason: str  # "ok" when accepted, otherwise why it was rejected


def _asserts_about_target(test_code: str, target_function: str) -> bool:
    """Rule 4: the test must call the target function and contain a real assertion."""
    try:
        tree = ast.parse(test_code)
    except SyntaxError:
        return False

    calls_target = False
    has_real_assert = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)
            if name == target_function:
                calls_target = True
        if isinstance(node, ast.Assert):
            # reject constant asserts such as `assert True` or `assert 1`
            if not isinstance(node.test, ast.Constant):
                has_real_assert = True
        if isinstance(node, ast.With):
            for item in node.items:
                ctx = item.context_expr
                if isinstance(ctx, ast.Call) and getattr(ctx.func, "attr", "") == "raises":
                    has_real_assert = True
    return calls_target and has_real_assert


def _run_pytest(module_name: str, module_source: str, test_code: str, timeout: int):
    """Run the candidate test against one version of the module in a clean temp dir.

    Returns (status, detail) where status is one of:
    "passed", "assertion_failed", "error", "timeout", "no_tests".
    """
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        (tmp_path / f"{module_name}.py").write_text(module_source, encoding="utf-8")
        (tmp_path / "test_candidate.py").write_text(test_code, encoding="utf-8")
        report = tmp_path / "report.xml"

        # Stripped environment: no API keys or other secrets reach the test.
        env = {
            "PATH": os.environ.get("PATH", ""),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": tmp,
        }
        cmd = [
            sys.executable, "-m", "pytest", "test_candidate.py",
            "-q", "-p", "no:cacheprovider", f"--junitxml={report}",
        ]
        try:
            subprocess.run(
                cmd, cwd=tmp, env=env, capture_output=True, text=True, timeout=timeout
            )
        except subprocess.TimeoutExpired:
            return "timeout", "test run timed out"

        if not report.exists():
            return "error", "pytest produced no report"

        root = ET.parse(report).getroot()
        suite = root if root.tag == "testsuite" else root.find("testsuite")
        tests = int(suite.get("tests", 0))
        errors = int(suite.get("errors", 0))
        failures = int(suite.get("failures", 0))

        if tests == 0:
            return "no_tests", "no tests collected"
        if errors:
            return "error", "collection or runtime error"
        if failures:
            for case in suite.iter("testcase"):
                for f in case.findall("failure"):
                    blob = (f.get("type", "") + f.get("message", "")).lower()
                    if "assert" not in blob:
                        return "error", "failed without an assertion"
            return "assertion_failed", "assertion failed"
        return "passed", "ok"


def verify(
    original_source: str,
    mutant_source: str,
    test_code: str,
    module_name: str,
    target_function: str,
    timeout: int = DEFAULT_TIMEOUT,
) -> VerifyResult:
    """Apply the four rules. Cheap checks run first."""
    # Rule 4 first: static, free, and filters junk before any subprocess runs.
    if not _asserts_about_target(test_code, target_function):
        return VerifyResult(False, "does not assert about the target function")

    # Rule 1: passes on the original.
    status, detail = _run_pytest(module_name, original_source, test_code, timeout)
    if status != "passed":
        return VerifyResult(False, f"failed on the original code ({status}: {detail})")

    # Rule 2: fails on the mutant, by assertion.
    status, detail = _run_pytest(module_name, mutant_source, test_code, timeout)
    if status == "passed":
        return VerifyResult(False, "passed on the buggy version")
    if status != "assertion_failed":
        return VerifyResult(False, f"mutant run was not a clean assertion failure ({status}: {detail})")

    # Rule 3: stable on the original (first run already counted).
    for _ in range(STABILITY_RUNS - 1):
        status, _ = _run_pytest(module_name, original_source, test_code, timeout)
        if status != "passed":
            return VerifyResult(False, "flaky: not stable across repeated runs")

    return VerifyResult(True, "ok")
