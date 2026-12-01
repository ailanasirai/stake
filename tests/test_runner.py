"""Tests for stake.runner — unit, integration, and helpers."""
from __future__ import annotations

import json
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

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
        f'</testsuite>'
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
                   "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP"}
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
        assert len(result.rejected_candidates) == 3

    def test_generator_error_adds_rejection(self):
        from stake.generator import GeneratorError
        result = _fake_result(status="survived")
        with patch("stake.runner.generate_test", side_effect=GeneratorError("api error")):
            _run_generation_loop(result, max_attempts=2, mock=True)
        assert result.status == "possibly_equivalent"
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

        with patch("stake.runner.generate_test", return_value="def test_x(): assert True\n"), \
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
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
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

        def fake_run(tmp_root, test_dir, timeout):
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

    def test_survived_triggers_generation(self, tmp_path):
        """A surviving mutant triggers the generation loop."""
        target = tmp_path / "calc.py"
        target.write_text("def add(a, b):\n    return a + b\n")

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

        def fake_run(tmp_root, test_dir, timeout):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return "survived", "baseline ok"
            return "survived", "all tests passed"

        with patch("stake.runner._run_pytest_on_copy", side_effect=fake_run), \
             patch("stake.runner._run_generation_loop") as mock_gen:
            run_mutants(
                records,
                target_path=target,
                project_root=tmp_path,
                test_dir="tests",
                timeout=10,
                mock=True,
            )

        mock_gen.assert_called_once()

    def test_all_statuses_valid(self, tmp_path):
        """All returned statuses are in VALID_STATUSES."""
        target = tmp_path / "calc.py"
        target.write_text("def add(a, b):\n    return a + b\n")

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

        def fake_run(tmp_root, test_dir, timeout):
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
