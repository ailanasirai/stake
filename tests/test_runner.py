"""Tests for stake.runner — unit, integration, and helpers."""
from __future__ import annotations

import json
import ast
import os
import subprocess
import sys
import tempfile
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from hypothesis import given, settings, strategies as st

from stake.mutator import MutantRecord
from stake.runner import (
    VALID_STATUSES,
    BaselineFailureError,
    MutantResult,
    _derive_module_name,
    _extract_function_source,
    _make_env,
    _parse_junit_xml,
    _read_test_files,
    _run_generation_loop,
    run_mutants,
    _copy_project,
    _run_pytest_on_copy,
    validate_inputs,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _fake_record(
    mutant_id: str = "comparison_flip:2:4:0",
    function_name: str = "is_adult",
) -> MutantRecord:
    return MutantRecord(
        mutant_id=mutant_id,
        operator="comparison_flip",
        function_name=function_name,
        line_number=2,
        col_offset=4,
        original=">=",
        mutated=">",
        mutated_source="def is_adult(age):\n    return age > 18\n",
        ast_path=[],
    )


def _fake_result(
    status: str = "survived",
    mutant_id: str = "comparison_flip:2:4:0",
) -> MutantResult:
    rec = _fake_record(mutant_id)
    return MutantResult(
        record=rec,
        status=status,
        duration_seconds=0.1,
        original_source="def is_adult(age):\n    return age >= 18\n",
        mutant_source=rec.mutated_source,
        module_name="calc",
        target_path=Path("calc.py"),
        project_root=Path("."),
        function_source="def is_adult(age):\n    return age >= 18\n",
        existing_tests="def test_x(): pass\n",
    )


def _write_junit(tmp_path: Path, tests: int = 1, failures: int = 0, errors: int = 0) -> Path:
    xml = (
        f'<?xml version="1.0"?>'
        f'<testsuite tests="{tests}" failures="{failures}" errors="{errors}">'
        + ('<testcase><failure type="AssertionError" message="assert False" /></testcase>' * failures)
        + f'</testsuite>'
    )
    p = tmp_path / "_junit.xml"
    p.write_text(xml)
    return p


# ---------------------------------------------------------------------------
# _make_env
# ---------------------------------------------------------------------------

class TestMakeEnv:
    def test_contains_pythonpath(self):
        env = _make_env("/some/tmp/path")
        assert env["PYTHONPATH"] == "/some/tmp/path"

    def test_no_write_bytecode(self):
        env = _make_env("/tmp")
        assert env["PYTHONDONTWRITEBYTECODE"] == "1"

    def test_path_key_present(self):
        env = _make_env("/tmp")
        assert "PATH" in env

    def test_no_extraneous_keys(self):
        """Must not expose arbitrary env vars (API keys etc.)."""
        import os as _os
        env = _make_env("/tmp")
        allowed = {"PATH", "PYTHONDONTWRITEBYTECODE", "PYTHONPATH",
                   "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP",
                   "PYTEST_DISABLE_PLUGIN_AUTOLOAD"}
        for k in env:
            assert k in allowed, f"unexpected key in env: {k}"


# ---------------------------------------------------------------------------
# _parse_junit_xml
# ---------------------------------------------------------------------------

class TestParseJunitXml:
    def test_all_pass(self, tmp_path):
        p = _write_junit(tmp_path, tests=3, failures=0, errors=0)
        status, detail = _parse_junit_xml(p)
        assert status == "survived"

    def test_failures(self, tmp_path):
        p = _write_junit(tmp_path, tests=3, failures=1, errors=0)
        status, detail = _parse_junit_xml(p)
        assert status == "killed_by_existing"

    def test_errors(self, tmp_path):
        p = _write_junit(tmp_path, tests=3, failures=0, errors=1)
        status, detail = _parse_junit_xml(p)
        assert status == "error"

    def test_zero_tests(self, tmp_path):
        p = _write_junit(tmp_path, tests=0, failures=0, errors=0)
        status, detail = _parse_junit_xml(p)
        assert status == "error"

    def test_nested_testsuites(self, tmp_path):
        """JUnit XML with a testsuites root element."""
        xml = (
            '<?xml version="1.0"?>'
            '<testsuites>'
            '<testsuite tests="2" failures="0" errors="0"></testsuite>'
            '</testsuites>'
        )
        p = tmp_path / "_junit.xml"
        p.write_text(xml)
        status, _ = _parse_junit_xml(p)
        assert status == "survived"


# ---------------------------------------------------------------------------
# _derive_module_name
# ---------------------------------------------------------------------------

class TestDeriveModuleName:
    def test_simple_file_at_root(self, tmp_path):
        f = tmp_path / "calc.py"
        f.touch()
        name, ambiguous = _derive_module_name(f, tmp_path)
        assert name == "calc"
        assert ambiguous is False

    def test_package_with_init(self, tmp_path):
        pkg = tmp_path / "mypkg"
        pkg.mkdir()
        (pkg / "__init__.py").touch()
        f = pkg / "utils.py"
        f.touch()
        name, ambiguous = _derive_module_name(f, tmp_path)
        assert name == "mypkg.utils"
        assert ambiguous is False

    def test_package_without_init(self, tmp_path):
        pkg = tmp_path / "mypkg"
        pkg.mkdir()
        # No __init__.py — ambiguous
        f = pkg / "utils.py"
        f.touch()
        name, ambiguous = _derive_module_name(f, tmp_path)
        assert name == "utils"
        assert ambiguous is True

    def test_src_layout(self, tmp_path):
        src = tmp_path / "src" / "mypkg"
        src.mkdir(parents=True)
        (src / "__init__.py").touch()
        f = src / "core.py"
        f.touch()
        name, ambiguous = _derive_module_name(f, tmp_path)
        assert name == "mypkg.core"
        assert ambiguous is False

    def test_outside_root(self, tmp_path):
        """File outside project root → stem only, ambiguous."""
        outside = tmp_path.parent / "outside.py"
        outside.touch()
        name, ambiguous = _derive_module_name(outside, tmp_path)
        assert name == "outside"
        assert ambiguous is True


# ---------------------------------------------------------------------------
# _extract_function_source
# ---------------------------------------------------------------------------

class TestExtractFunctionSource:
    _SOURCE = textwrap.dedent("""\
        def add(a, b):
            return a + b


        def subtract(a, b):
            return a - b
    """)

    def test_extracts_named_function(self):
        src = _extract_function_source(self._SOURCE, "add")
        assert "def add" in src
        assert "def subtract" not in src

    def test_module_level_returns_all(self):
        src = _extract_function_source(self._SOURCE, "<module>")
        assert src == self._SOURCE

    def test_missing_function_returns_all(self):
        src = _extract_function_source(self._SOURCE, "nonexistent")
        assert src == self._SOURCE

    def test_syntax_error_returns_all(self):
        bad = "def f(:"
        src = _extract_function_source(bad, "f")
        assert src == bad


# ---------------------------------------------------------------------------
# _read_test_files
# ---------------------------------------------------------------------------

class TestReadTestFiles:
    def test_reads_test_files(self, tmp_path):
        (tmp_path / "test_foo.py").write_text("def test_a(): pass\n")
        (tmp_path / "test_bar.py").write_text("def test_b(): pass\n")
        result = _read_test_files(tmp_path)
        assert "test_a" in result
        assert "test_b" in result

    def test_ignores_non_test_files(self, tmp_path):
        (tmp_path / "helper.py").write_text("x = 1\n")
        (tmp_path / "test_foo.py").write_text("def test_a(): pass\n")
        result = _read_test_files(tmp_path)
        assert "x = 1" not in result
        assert "test_a" in result

    def test_missing_dir_returns_empty(self, tmp_path):
        result = _read_test_files(tmp_path / "nonexistent")
        assert result == ""

    def test_suffix_test_files(self, tmp_path):
        (tmp_path / "foo_test.py").write_text("def test_c(): pass\n")
        result = _read_test_files(tmp_path)
        assert "test_c" in result


# ---------------------------------------------------------------------------
# _run_generation_loop (mock generate_test + verify)
# ---------------------------------------------------------------------------

class TestRunGenerationLoop:
    def test_accepted_on_first_attempt(self):
        result = _fake_result(status="survived")
        with patch("stake.runner.generate_test", return_value="def test_x(): assert True\n"), \
             patch("stake.runner.verify") as mock_verify:
            mock_verify.return_value = MagicMock(accepted=True, reason="ok")
            _run_generation_loop(result, max_attempts=3, mock=True)
        assert result.status == "killed_by_stake"
        assert result.new_test is not None

    def test_all_rejected_gives_possibly_equivalent(self):
        result = _fake_result(status="survived")
        with patch("stake.runner.generate_test", return_value="def test_x(): assert True\n"), \
             patch("stake.runner.verify") as mock_verify:
            mock_verify.return_value = MagicMock(accepted=False, reason="does not assert")
            _run_generation_loop(result, max_attempts=3, mock=True)
        assert result.status == "possibly_equivalent"
        assert len(result.rejected_candidates) == 1
        assert mock_verify.call_count == 1

    def test_generator_error_adds_rejection(self):
        from stake.generator import GeneratorError
        result = _fake_result(status="survived")
        with patch("stake.runner.generate_test", side_effect=GeneratorError("api error")):
            _run_generation_loop(result, max_attempts=2, mock=True)
        assert result.status == "survived"
        assert len(result.rejected_candidates) == 2
        assert result.rejected_candidates[0]["reason"] == "api error"

    def test_accepted_on_second_attempt(self):
        result = _fake_result(status="survived")
        call_count = 0

        def mock_verify(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return MagicMock(accepted=False, reason="flaky")
            return MagicMock(accepted=True, reason="ok")

        with patch("stake.runner.generate_test", side_effect=["def test_x(): assert x", "def test_y(): assert y"]), \
             patch("stake.runner.verify", side_effect=mock_verify):
            _run_generation_loop(result, max_attempts=3, mock=True)

        assert result.status == "killed_by_stake"
        assert len(result.rejected_candidates) == 1


# ---------------------------------------------------------------------------
# run_mutants — baseline and mutant execution (patching _run_pytest_on_copy)
# ---------------------------------------------------------------------------

class TestRunMutants:
    def test_baseline_failure_raises(self, tmp_path):
        """BaselineFailureError propagates when baseline pytest fails."""
        # Create minimal project structure
        target = tmp_path / "calc.py"
        target.write_text("def add(a, b):\n    return a + b\n")
        (tmp_path / "tests").mkdir(exist_ok=True)
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir(exist_ok=True)
        (tests_dir / "__init__.py").touch()

        records = [_fake_record(function_name="add")]
        records[0] = MutantRecord(
            mutant_id="arithmetic_swap:2:11:0",
            operator="arithmetic_swap",
            function_name="add",
            line_number=2,
            col_offset=11,
            original="a + b",
            mutated="a - b",
            mutated_source="def add(a, b):\n    return a - b\n",
            ast_path=[],
        )

        with patch("stake.runner._run_pytest_on_copy", return_value=("error", "no tests")):
            with pytest.raises(BaselineFailureError):
                run_mutants(
                    records,
                    target_path=target,
                    project_root=tmp_path,
                    test_dir="tests",
                    timeout=10,
                    mock=True,
                )

    def test_killed_by_existing(self, tmp_path):
        """A mutant that fails existing tests → status killed_by_existing."""
        target = tmp_path / "calc.py"
        target.write_text("def add(a, b):\n    return a + b\n")
        (tmp_path / "tests").mkdir(exist_ok=True)

        records = [MutantRecord(
            mutant_id="arithmetic_swap:2:11:0",
            operator="arithmetic_swap",
            function_name="add",
            line_number=2,
            col_offset=11,
            original="a + b",
            mutated="a - b",
            mutated_source="def add(a, b):\n    return a - b\n",
            ast_path=[],
        )]

        call_count = 0

        def fake_run(tmp_root, test_dir, timeout, target_rel=None):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return "survived", "baseline ok"
            return "killed_by_existing", "1 test(s) failed"

        with patch("stake.runner._run_pytest_on_copy", side_effect=fake_run):
            results = run_mutants(
                records,
                target_path=target,
                project_root=tmp_path,
                test_dir="tests",
                timeout=10,
                mock=True,
            )

        assert len(results) == 1
        assert results[0].status == "killed_by_existing"

    def test_survived_triggers_generation(self, tmp_path, monkeypatch):
        """A surviving mutant triggers the generation loop."""
        target = tmp_path / "calc.py"
        target.write_text("def add(a, b):\n    return a + b\n")
        (tmp_path / "tests").mkdir(exist_ok=True)

        records = [MutantRecord(
            mutant_id="arithmetic_swap:2:11:0",
            operator="arithmetic_swap",
            function_name="add",
            line_number=2,
            col_offset=11,
            original="a + b",
            mutated="a - b",
            mutated_source="def add(a, b):\n    return a - b\n",
            ast_path=[],
        )]

        call_count = 0

        def fake_run(tmp_root, test_dir, timeout, target_rel=None):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return "survived", "baseline ok"
            return "survived", "all tests passed"

        monkeypatch.setenv("STAKE_MOCK", "1")
        with patch("stake.runner._run_pytest_on_copy", side_effect=fake_run), \
             patch("stake.runner._run_generation_loop") as mock_gen:
            results = run_mutants(
                records,
                target_path=target,
                project_root=tmp_path,
                test_dir="tests",
                timeout=10,
                mock=None,
            )

        mock_gen.assert_called_once_with(results[0], 3, True, 10)

    def test_all_statuses_valid(self, tmp_path):
        """All returned statuses are in VALID_STATUSES."""
        target = tmp_path / "calc.py"
        target.write_text("def add(a, b):\n    return a + b\n")
        (tmp_path / "tests").mkdir(exist_ok=True)

        records = [MutantRecord(
            mutant_id="arithmetic_swap:2:11:0",
            operator="arithmetic_swap",
            function_name="add",
            line_number=2,
            col_offset=11,
            original="a + b",
            mutated="a - b",
            mutated_source="def add(a, b):\n    return a - b\n",
            ast_path=[],
        )]

        call_count = 0

        def fake_run(tmp_root, test_dir, timeout, target_rel=None):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return "survived", "baseline ok"
            return "killed_by_existing", "1 test(s) failed"

        with patch("stake.runner._run_pytest_on_copy", side_effect=fake_run):
            results = run_mutants(
                records,
                target_path=target,
                project_root=tmp_path,
                test_dir="tests",
                timeout=10,
                mock=True,
            )

        for r in results:
            assert r.status in VALID_STATUSES


# ---------------------------------------------------------------------------
# Integration test: real run with fixtures, mock=True
# ---------------------------------------------------------------------------

class TestGenerateRunReport:
    def test_full_pipeline_mock(self):
        """Real generate_mutants + run_mutants with mock=True against fixtures/calc.py."""
        from stake.mutator import generate_mutants
        from stake.reporter import write_report
        import tempfile

        fixtures = Path(__file__).parent / "fixtures"
        target = fixtures / "calc.py"
        original_text = target.read_text(encoding="utf-8")

        mutants = generate_mutants(target)
        assert len(mutants) > 0, "expected at least one mutant from calc.py"

        results = run_mutants(
            mutants,
            target_path=target,
            project_root=fixtures,
            test_dir=".",
            timeout=60,
            mock=True,
        )

        # Write to a temp file
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as fh:
            out = Path(fh.name)

        write_report(results, target, fixtures, out)
        report = json.loads(out.read_text(encoding="utf-8"))
        out.unlink(missing_ok=True)

        # Original source is unmodified
        assert target.read_text(encoding="utf-8") == original_text

        # Report has expected top-level keys
        assert "target" in report
        assert "score_before" in report
        assert "score_after" in report
        assert "mutants" in report

        # All statuses are valid
        for m in report["mutants"]:
            assert m["status"] in VALID_STATUSES, f"unexpected status: {m['status']}"

        # Required fields present in every mutant entry
        required = {"id", "function", "line", "operator", "original", "mutated", "status"}
        for m in report["mutants"]:
            assert required <= set(m.keys())


def _project(root, source="def is_adult(age):\n    return age >= 18\n", test=None, layout=""):
    target = root / layout / "calc.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")
    tests = root / "tests"
    tests.mkdir(exist_ok=True)
    (tests / "test_calc.py").write_text(
        test or "from calc import is_adult\ndef test_adult(): assert is_adult(30)\n",
        encoding="utf-8",
    )
    return target


class TestExecutionCorrections:
    @pytest.mark.parametrize("body, status", [
        ("def test_x(): assert False", "killed_by_existing"),
        ("def test_x(): raise ValueError('assert not a real assertion')", "error"),
        ("raise ImportError('missing module')", "error"),
        ("import pytest\n@pytest.mark.skip\ndef test_x(): assert True", "error"),
        ("x = 1", "error"),
        ("def test_x(): assert True", "survived"),
    ])
    def test_real_pytest_classification(self, tmp_path, body, status):
        _project(tmp_path, test=body)
        assert _run_pytest_on_copy(tmp_path, "tests", 30)[0] == status

    @pytest.mark.parametrize("exit_code", [2, 3, 4, 5, 6, -1])
    def test_exit_code_overrides_xml(self, tmp_path, exit_code):
        def finish(*args, **kwargs):
            _write_junit(tmp_path, tests=1)
            return subprocess.CompletedProcess(args[0], exit_code)
        with patch("stake.runner.subprocess.run", side_effect=finish):
            assert _run_pytest_on_copy(tmp_path, ".", 30)[0] == "error"

    def test_exit_code_xml_disagreement(self, tmp_path):
        def finish(*args, **kwargs):
            _write_junit(tmp_path, failures=1)
            return subprocess.CompletedProcess(args[0], 0)
        with patch("stake.runner.subprocess.run", side_effect=finish):
            assert _run_pytest_on_copy(tmp_path, ".", 30)[0] == "error"

    def test_stale_report_not_reused(self, tmp_path):
        _write_junit(tmp_path)
        with patch("stake.runner.subprocess.run", return_value=subprocess.CompletedProcess([], 0)):
            assert _run_pytest_on_copy(tmp_path, ".", 30)[0] == "error"

    @pytest.mark.parametrize("xml", ["not xml", '<testsuite tests="invalid"/>', "<root/>"])
    def test_malformed_reports_are_errors(self, tmp_path, xml):
        path = tmp_path / "report.xml"
        path.write_text(xml)
        assert _parse_junit_xml(path)[0] == "error"

    def test_all_suites_are_checked(self, tmp_path):
        path = tmp_path / "report.xml"
        path.write_text('<testsuites><testsuite tests="1"/>'
                        '<testsuite tests="1" errors="1"/></testsuites>')
        assert _parse_junit_xml(path)[0] == "error"

    def test_timeout(self, tmp_path):
        _project(tmp_path, test="import time\ndef test_x(): time.sleep(5)")
        assert _run_pytest_on_copy(tmp_path, "tests", 1)[0] == "timeout"

    @given(st.integers(1, 50), st.integers(0, 5), st.integers(0, 5))
    @settings(max_examples=100, deadline=None)
    def test_classification_property(self, tests, failures, errors):
        # Feature: runner-cli, Property 4
        with tempfile.TemporaryDirectory() as directory:
            path = _write_junit(Path(directory), tests, failures, errors)
            status, _ = _parse_junit_xml(path)
        assert status == ("error" if errors else "killed_by_existing" if failures else "survived")

    def test_secret_files_and_custom_venv_excluded(self, tmp_path):
        source, destination = tmp_path / "project", tmp_path / "copy"
        source.mkdir()
        for name in (".env", ".env.prod", "credentials.json", "secrets.toml", "private.key"):
            (source / name).write_text("synthetic-secret")
        for name in (".aws", ".ssh", ".cache", ".venv-other", "node_modules"):
            (source / name).mkdir()
            (source / name / "file").write_text("synthetic-secret")
        (source / "custom-python").mkdir()
        (source / "custom-python" / "pyvenv.cfg").touch()
        (source / "code.py").write_text("x = 1")
        _copy_project(source, destination)
        assert [p.name for p in destination.iterdir()] == ["code.py"]

    def test_environment_does_not_leak_secrets(self, tmp_path, monkeypatch):
        for name in ("GEMINI_API_KEY", "AWS_SECRET_ACCESS_KEY", "PYTEST_ADDOPTS", "PYTHONPATH"):
            monkeypatch.setenv(name, "synthetic-host-value")
        (tmp_path / "src").mkdir()
        env = _make_env(str(tmp_path))
        assert env["PYTHONPATH"].split(os.pathsep) == [str(tmp_path / "src"), str(tmp_path)]
        assert not any(value == "synthetic-host-value" for value in env.values())

    @pytest.mark.parametrize("layout", ["", "src", "pkg", "src/pkg"])
    def test_copy_import_isolation(self, tmp_path, layout):
        from stake.mutator import generate_mutants
        module = "pkg.calc" if "pkg" in layout else "calc"
        source = "def add(a, b): return a + b\n"
        target = _project(tmp_path, source, f"from {module} import add\ndef test_add(): assert add(2, 3) == 5\n", layout)
        if "pkg" in layout:
            (target.parent / "__init__.py").touch()
        before = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
        copies = []

        def copy_and_track(root, destination):
            copies.append(destination)
            return _copy_project(root, destination)

        with patch("stake.runner._copy_project", side_effect=copy_and_track):
            result = run_mutants(generate_mutants(target), target, tmp_path, mock=True)
        assert [r.status for r in result] == ["killed_by_existing"]
        assert copies and all(not p.exists() for p in copies)
        after = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
        assert before == after

    def test_forced_original_import_aborts_baseline(self, tmp_path):
        from stake.mutator import generate_mutants
        root = tmp_path / "project"
        root.mkdir()
        target = _project(root)
        (root / "conftest.py").write_text(f"import sys\nsys.path.insert(0, {str(root)!r})\n")
        with pytest.raises(BaselineFailureError, match="code 3"):
            run_mutants(generate_mutants(target), target, root, mock=True)

    def test_source_encoding_and_test_file_selection(self, tmp_path):
        from stake.mutator import generate_mutants
        target = _project(tmp_path, "# coding: latin-1\nlabel = 'café'\ndef add(a, b): return a + b\n",
                          "# coding: latin-1\nfrom calc import add\n# café\ndef test_add(): assert add(2, 3) == 5\n")
        target.write_bytes(target.read_text(encoding="utf-8").encode("latin-1"))
        test = tmp_path / "tests" / "test_calc.py"
        test.write_bytes(test.read_text(encoding="utf-8").encode("latin-1"))
        result = run_mutants(generate_mutants(target), target, tmp_path, test_dir="tests/test_calc.py", mock=True)
        assert result[0].status == "killed_by_existing"
        assert "café" in result[0].existing_tests

    def test_function_source_uses_mutation_path(self):
        source = ("class A:\n    def same(self):\n        return 1\n"
                  "class B:\n    @decorator\n    def same(self):\n        return 2\n")
        from stake.mutator import ASTWalker
        records = ASTWalker(source, ast.parse(source), False).walk()
        text = _extract_function_source(source, "same", records[-1].ast_path)
        assert "@decorator" in text and "return 2" in text and "return 1" not in text
        assert _extract_function_source(source, "same") == source

    @pytest.mark.parametrize("timeout, attempts", [(0, 3), (-1, 3), (True, 3), (3, 0), (3, -1)])
    def test_positive_limits(self, tmp_path, timeout, attempts):
        target = _project(tmp_path)
        with pytest.raises(ValueError):
            run_mutants([], target, tmp_path, timeout=timeout, max_attempts=attempts, mock=True)

    @pytest.mark.parametrize("module", ["", "pkg..calc", "../calc", "class", "pkg.x-y"])
    def test_invalid_module_names(self, tmp_path, module):
        target = _project(tmp_path)
        with pytest.raises(ValueError, match="module"):
            run_mutants([], target, tmp_path, module_name=module, mock=True)

    @pytest.mark.parametrize("tests", ["../outside", "--help", "missing", "/outside"])
    def test_invalid_test_paths(self, tmp_path, tests):
        target = _project(tmp_path)
        with pytest.raises(ValueError):
            run_mutants([], target, tmp_path, test_dir=tests, mock=True)

    def test_target_containment_and_duplicate_ids(self, tmp_path):
        target = _project(tmp_path)
        with pytest.raises(ValueError, match="inside"):
            run_mutants([], target, tmp_path / "tests", mock=True)
        with pytest.raises(ValueError, match="unique"):
            run_mutants([_fake_record(), _fake_record()], target, tmp_path, mock=True)

    def test_cleanup_when_execution_raises(self, tmp_path):
        target = _project(tmp_path)
        directories = []
        real_temporary = tempfile.TemporaryDirectory

        def tracked(*args, **kwargs):
            temp = real_temporary(*args, **kwargs)
            directories.append(Path(temp.name))
            return temp

        with patch("stake.runner.tempfile.TemporaryDirectory", side_effect=tracked), \
             patch("stake.runner._run_pytest_on_copy", side_effect=RuntimeError("unexpected")):
            with pytest.raises(RuntimeError):
                run_mutants([], target, tmp_path, mock=True)
        with patch("stake.runner.tempfile.TemporaryDirectory", side_effect=tracked), \
             patch("stake.runner._run_pytest_on_copy", side_effect=[("survived", "ok"), ("timeout", "timed out")]):
            assert run_mutants([_fake_record()], target, tmp_path, mock=True)[0].status == "timeout"
        assert directories and all(not p.exists() for p in directories)

    def test_test_source_context_excludes_virtual_environments(self, tmp_path):
        _project(tmp_path)
        venv = tmp_path / "arbitrary-env"
        venv.mkdir()
        (venv / "pyvenv.cfg").touch()
        (venv / "test_secret.py").write_text("synthetic-sensitive-context")
        assert "synthetic-sensitive-context" not in _read_test_files(tmp_path)

    def test_module_name_for_package_init(self, tmp_path):
        package = tmp_path / "src" / "pkg"
        package.mkdir(parents=True)
        target = package / "__init__.py"
        target.touch()
        assert _derive_module_name(target, tmp_path) == ("pkg", False)

    def test_exhaustion_preserves_distinct_rejection_reasons(self):
        result = _fake_result()
        with patch("stake.runner.generate_test", side_effect=["first", "second", "third"]), \
             patch("stake.runner.verify", side_effect=[
                 MagicMock(accepted=False, reason="passed on the buggy version"),
                 MagicMock(accepted=False, reason="does not assert about the target function"),
                 MagicMock(accepted=False, reason="flaky: not stable across repeated runs"),
             ]):
            _run_generation_loop(result, 3, True)
        assert result.status == "possibly_equivalent"
        assert [c["test"] for c in result.rejected_candidates] == ["first", "second", "third"]
        assert len({c["reason"] for c in result.rejected_candidates}) == 3


class TestRealVerifierIntegration:
    def test_generated_boundary_test_improves_score(self, tmp_path):
        from stake.mutator import generate_mutants
        from stake.reporter import write_report
        target = _project(tmp_path)
        content = target.read_bytes()
        records = [r for r in generate_mutants(target) if r.operator == "comparison_flip"]
        candidate = "from calc import is_adult\ndef test_boundary(): assert is_adult(18) is True\n"
        with patch("stake.runner.generate_test", return_value=candidate) as generator:
            results = run_mutants(records, target, tmp_path, mock=True)
        assert results[0].status == "killed_by_stake", results[0].rejected_candidates
        assert results[0].new_test == candidate
        call = generator.call_args.kwargs
        assert call == dict(module_name="calc", function_name="is_adult",
                            function_source=target.read_text(), existing_tests=(tmp_path / "tests/test_calc.py").read_text(),
                            original="age >= 18", mutated="age > 18", line_number=2, mock=True)
        output = tmp_path / "improved.json"
        write_report(results, target, tmp_path, output)
        report = json.loads(output.read_text())
        assert report["score_before"] == 0.0
        assert report["score_after"] == 1.0
        assert target.read_bytes() == content

    @pytest.mark.parametrize("module", ["calc", "pkg.calc"])
    def test_verifier_module_compatibility(self, tmp_path, module):
        from stake.verifier import _run_pytest
        target = tmp_path / ("pkg/calc.py" if "." in module else "calc.py")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
        if "." in module:
            (target.parent / "__init__.py").touch()
        derived, ambiguous = _derive_module_name(target, tmp_path)
        assert derived == module and not ambiguous
        status, detail = _run_pytest(derived, "def f(x): return x\n",
                                    f"from {module} import f\ndef test_f(): assert f(1) == 1\n", 30)
        assert status == "passed", (status, detail)

    def test_generator_arguments_and_verifier_timeout(self):
        result = _fake_result()
        with patch("stake.runner.generate_test", return_value="candidate"), \
             patch("stake.runner.verify", return_value=MagicMock(accepted=False, reason="passed on the buggy version")) as verifier:
            _run_generation_loop(result, 3, True, timeout=7)
        verifier.assert_called_once_with(original_source=result.original_source,
                                        mutant_source=result.mutant_source, test_code="candidate",
                                        module_name="calc", target_function="is_adult", timeout=7)

    def test_verifier_infrastructure_rejection_is_error(self):
        result = _fake_result()
        with patch("stake.runner.generate_test", return_value="candidate"), \
             patch("stake.runner.verify", return_value=MagicMock(accepted=False, reason="failed on the original code (error: no report)")):
            _run_generation_loop(result, 3, True)
        assert result.status == "error"
        assert result.rejected_candidates == [{"test": "candidate", "reason": "failed on the original code (error: no report)"}]
