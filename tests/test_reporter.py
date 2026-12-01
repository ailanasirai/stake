"""Tests for stake.reporter.write_report."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from stake.mutator import MutantRecord
from stake.reporter import write_report
from stake.runner import MutantResult


# ---------------------------------------------------------------------------
# Helpers (mirrors test_runner.py helpers)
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
    new_test: str | None = None,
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
        new_test=new_test,
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestWriteReport:
    def test_creates_file(self, tmp_path):
        out = tmp_path / "report.json"
        write_report([], Path("calc.py").resolve(), Path(".").resolve(), out)
        assert out.exists()

    def test_empty_results(self, tmp_path):
        """Zero mutants → score_before=0.0, score_after=0.0, empty list."""
        out = tmp_path / "report.json"
        target = tmp_path / "calc.py"
        target.touch()
        write_report([], target, tmp_path, out)
        report = json.loads(out.read_text())
        assert report["score_before"] == 0.0
        assert report["score_after"] == 0.0
        assert report["mutants"] == []

    def test_score_before_only_existing_kills(self, tmp_path):
        """score_before counts only killed_by_existing."""
        target = tmp_path / "calc.py"
        target.touch()
        results = [
            _fake_result("killed_by_existing", "m1"),
            _fake_result("survived", "m2"),
        ]
        # Adjust target_path/project_root to real paths
        for r in results:
            r.target_path = target
            r.project_root = tmp_path

        out = tmp_path / "report.json"
        write_report(results, target, tmp_path, out)
        report = json.loads(out.read_text())
        assert report["score_before"] == 0.5
        assert report["score_after"] == 0.5

    def test_score_after_includes_stake_kills(self, tmp_path):
        """score_after = (killed_by_existing + killed_by_stake) / total."""
        target = tmp_path / "calc.py"
        target.touch()
        results = [
            _fake_result("killed_by_existing", "m1"),
            _fake_result("killed_by_stake",    "m2"),
            _fake_result("survived",            "m3"),
            _fake_result("survived",            "m4"),
        ]
        for r in results:
            r.target_path = target
            r.project_root = tmp_path

        out = tmp_path / "report.json"
        write_report(results, target, tmp_path, out)
        report = json.loads(out.read_text())
        assert report["score_before"] == 0.25
        assert report["score_after"] == 0.5

    def test_mutant_entry_fields(self, tmp_path):
        """Each mutant entry has all required output contract fields."""
        target = tmp_path / "calc.py"
        target.touch()
        result = _fake_result("killed_by_existing", "comparison_flip:2:4:0")
        result.target_path = target
        result.project_root = tmp_path

        out = tmp_path / "report.json"
        write_report([result], target, tmp_path, out)
        report = json.loads(out.read_text())

        assert len(report["mutants"]) == 1
        m = report["mutants"][0]
        for key in ("id", "function", "line", "operator", "original", "mutated",
                    "status", "new_test", "rejected_candidates"):
            assert key in m, f"missing key: {key}"

    def test_new_test_included(self, tmp_path):
        """new_test field is preserved when a test was generated."""
        target = tmp_path / "calc.py"
        target.touch()
        test_code = "from calc import is_adult\ndef test_gen(): assert is_adult(18)\n"
        result = _fake_result("killed_by_stake", "m1", new_test=test_code)
        result.target_path = target
        result.project_root = tmp_path

        out = tmp_path / "report.json"
        write_report([result], target, tmp_path, out)
        report = json.loads(out.read_text())
        assert report["mutants"][0]["new_test"] == test_code

    def test_target_field_is_relative(self, tmp_path):
        """target field uses a path relative to project_root."""
        target = tmp_path / "calc.py"
        target.touch()
        out = tmp_path / "report.json"
        write_report([], target, tmp_path, out)
        report = json.loads(out.read_text())
        assert not Path(report["target"]).is_absolute()

    def test_atomic_write(self, tmp_path):
        """Report is written atomically (no .tmp file left behind)."""
        target = tmp_path / "calc.py"
        target.touch()
        out = tmp_path / "report.json"
        write_report([], target, tmp_path, out)
        assert out.exists()
        assert not (tmp_path / "report.tmp").exists()

    def test_valid_json(self, tmp_path):
        """Output is always valid JSON."""
        target = tmp_path / "calc.py"
        target.touch()
        results = [_fake_result("survived", f"m{i}") for i in range(5)]
        for r in results:
            r.target_path = target
            r.project_root = tmp_path

        out = tmp_path / "report.json"
        write_report(results, target, tmp_path, out)
        # Must not raise
        json.loads(out.read_text())

    def test_rejected_candidates_included(self, tmp_path):
        """rejected_candidates list is serialized."""
        target = tmp_path / "calc.py"
        target.touch()
        result = _fake_result("possibly_equivalent", "m1")
        result.target_path = target
        result.project_root = tmp_path
        result.rejected_candidates = [
            {"test": "def test_x(): pass", "reason": "does not assert"}
        ]

        out = tmp_path / "report.json"
        write_report([result], target, tmp_path, out)
        report = json.loads(out.read_text())
        assert report["mutants"][0]["rejected_candidates"] == result.rejected_candidates
