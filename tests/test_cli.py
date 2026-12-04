"""Tests for stake.cli — _discover_targets and CLI exit codes."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from stake.cli import _discover_targets, _build_parser, main


# ---------------------------------------------------------------------------
# _discover_targets
# ---------------------------------------------------------------------------

class TestDiscoverTargets:
    def test_finds_py_files(self, tmp_path):
        (tmp_path / "foo.py").touch()
        (tmp_path / "bar.py").touch()
        targets = _discover_targets(tmp_path)
        names = {t.name for t in targets}
        assert "foo.py" in names
        assert "bar.py" in names

    def test_excludes_test_files(self, tmp_path):
        (tmp_path / "test_foo.py").touch()
        (tmp_path / "foo_test.py").touch()
        (tmp_path / "real.py").touch()
        targets = _discover_targets(tmp_path)
        names = {t.name for t in targets}
        assert "test_foo.py" not in names
        assert "foo_test.py" not in names
        assert "real.py" in names

    def test_excludes_infra_files(self, tmp_path):
        for name in ("mutator.py", "verifier.py", "generator.py", "__init__.py"):
            (tmp_path / name).touch()
        (tmp_path / "real.py").touch()
        targets = _discover_targets(tmp_path)
        names = {t.name for t in targets}
        for infra in ("mutator.py", "verifier.py", "generator.py", "__init__.py"):
            assert infra not in names
        assert "real.py" in names

    def test_excludes_excluded_dirs(self, tmp_path):
        for d in (".git", "__pycache__", ".venv", ".stake_cache"):
            exclude_dir = tmp_path / d
            exclude_dir.mkdir()
            (exclude_dir / "code.py").touch()
        (tmp_path / "real.py").touch()
        targets = _discover_targets(tmp_path)
        names = {t.name for t in targets}
        assert "real.py" in names
        # No files from excluded directories
        for t in targets:
            for excl in (".git", "__pycache__", ".venv", ".stake_cache"):
                assert excl not in str(t)

    def test_empty_directory(self, tmp_path):
        targets = _discover_targets(tmp_path)
        assert targets == []

    def test_non_python_files_excluded(self, tmp_path):
        (tmp_path / "readme.txt").touch()
        (tmp_path / "data.json").touch()
        (tmp_path / "real.py").touch()
        targets = _discover_targets(tmp_path)
        names = {t.name for t in targets}
        assert "readme.txt" not in names
        assert "data.json" not in names
        assert "real.py" in names

    def test_recursive_discovery(self, tmp_path):
        subdir = tmp_path / "sub"
        subdir.mkdir()
        (subdir / "module.py").touch()
        targets = _discover_targets(tmp_path)
        names = {t.name for t in targets}
        assert "module.py" in names


# ---------------------------------------------------------------------------
# _build_parser
# ---------------------------------------------------------------------------

class TestBuildParser:
    def test_hunt_command_exists(self):
        parser = _build_parser()
        with pytest.raises(SystemExit) as missing:
            parser.parse_args(["hunt"])
        assert missing.value.code == 2
        args = parser.parse_args(["hunt", "some_file.py"])
        assert args.command == "hunt"
        assert args.target == "some_file.py"

    def test_hunt_defaults(self):
        parser = _build_parser()
        args = parser.parse_args(["hunt", "some_file.py"])
        assert args.tests == "tests/"
        assert args.timeout == 30
        assert args.output == "report.json"
        assert args.module is None
        assert args.attempts == 3

    def test_hunt_custom_args(self):
        parser = _build_parser()
        args = parser.parse_args([
            "hunt", "src/module.py",
            "--root", "/project",
            "--tests", "test/",
            "--timeout", "60",
            "--output", "out.json",
            "--module", "mymodule",
            "--attempts", "5",
        ])
        assert args.root == "/project"
        assert args.tests == "test/"
        assert args.timeout == 60
        assert args.output == "out.json"
        assert args.module == "mymodule"
        assert args.attempts == 5


# ---------------------------------------------------------------------------
# CLI exit codes (patching dependencies)
# ---------------------------------------------------------------------------

class TestCliExitCodes:
    def test_no_command_exits_1(self, capsys):
        with pytest.raises(SystemExit) as exc_info:
            with patch("sys.argv", ["stake"]):
                main()
        assert exc_info.value.code == 1

    def test_nonexistent_target_exits_1(self, tmp_path):
        with pytest.raises(SystemExit) as exc_info:
            with patch("sys.argv", ["stake", "hunt", str(tmp_path / "nonexistent.py")]):
                main()
        assert exc_info.value.code == 1

    def test_syntax_error_in_target_exits_1(self, tmp_path):
        bad = tmp_path / "bad.py"
        bad.write_text("def f(:\n    pass\n")
        with pytest.raises(SystemExit) as exc_info:
            with patch("sys.argv", ["stake", "hunt", str(bad)]):
                main()
        assert exc_info.value.code == 1

    def test_no_mutants_exits_0(self, tmp_path):
        empty = tmp_path / "empty.py"
        empty.write_text("# no mutatable code\n")
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_empty.py").write_text("def test_ok(): assert True\n")
        out = tmp_path / "report.json"
        with pytest.raises(SystemExit) as exc_info:
            with patch("sys.argv", ["stake", "hunt", str(empty),
                                    "--root", str(tmp_path),
                                    "--output", str(out)]):
                main()
        assert exc_info.value.code == 0

    def test_baseline_failure_exits_1(self, tmp_path):
        target = tmp_path / "calc.py"
        target.write_text("def add(a, b): return a + b\n")
        (tmp_path / "tests").mkdir()
        fake_mutant = MagicMock()

        from stake.runner import BaselineFailureError
        with pytest.raises(SystemExit) as exc_info:
            with patch("sys.argv", ["stake", "hunt", str(target),
                                    "--root", str(tmp_path)]), \
                 patch("stake.cli.generate_mutants", return_value=[fake_mutant]), \
                 patch("stake.cli.run_mutants",
                       side_effect=BaselineFailureError("tests failing")):
                main()
        assert exc_info.value.code == 1

    def test_successful_run_exits_0(self, tmp_path):
        target = tmp_path / "calc.py"
        target.write_text("def add(a, b): return a + b\n")
        (tmp_path / "tests").mkdir()
        out = tmp_path / "report.json"

        # Build a minimal fake MutantResult
        from stake.mutator import MutantRecord
        from stake.runner import MutantResult
        rec = MutantRecord(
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
        fake_result = MutantResult(
            record=rec, status="killed_by_existing", duration_seconds=0.1,
            original_source="def add(a, b): return a + b\n",
            mutant_source="def add(a, b):\n    return a - b\n",
            module_name="calc", target_path=target, project_root=tmp_path,
            function_source="def add(a, b): return a + b\n",
            existing_tests="",
        )

        with pytest.raises(SystemExit) as exc_info:
            with patch("sys.argv", ["stake", "hunt", str(target),
                                    "--root", str(tmp_path),
                                    "--output", str(out)]), \
                 patch("stake.cli.generate_mutants", return_value=[rec]), \
                 patch("stake.cli.run_mutants", return_value=[fake_result]):
                main()
        assert exc_info.value.code == 0
        assert out.exists()


# ---------------------------------------------------------------------------
# End-to-end subprocess test with STAKE_MOCK=1
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parent.parent


def _cli_env() -> dict:
    """Environment for launching the stake CLI as a subprocess (python -m stake.cli).

    The checkout under test goes on PYTHONPATH, so these tests neither require an
    editable install nor run a stale installed copy. This is only the launcher's
    environment; the Runner still builds its own stripped environment for pytest.
    """
    env = os.environ.copy()
    env["STAKE_MOCK"] = "1"
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(REPO_ROOT) + (os.pathsep + existing if existing else "")
    return env


class TestCliEndToEnd:
    def test_subprocess_smoke(self, tmp_path):
        """Full CLI run via subprocess with STAKE_MOCK=1 against fixtures/calc.py."""
        fixtures = Path(__file__).parent / "fixtures"
        out = tmp_path / "report.json"

        env = _cli_env()

        result = subprocess.run(
            [
                sys.executable, "-m", "stake.cli",
                "hunt", str(fixtures / "calc.py"),
                "--root", str(fixtures),
                "--tests", ".",
                "--output", str(out),
                "--timeout", "60",
            ],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(fixtures),
            timeout=120,
        )

        assert result.returncode == 0, (
            f"Unexpected exit code {result.returncode}\n"
            f"stdout: {result.stdout}\n"
            f"stderr: {result.stderr}"
        )
        assert "[1/8] Testing mutant" in result.stdout
        assert " ... killed" in result.stdout
        assert " ... survived (possibly equivalent)" in result.stdout
        for summary in ("Mutants total    : 8", "Killed (existing): 6", "Survived         : 2",
                        "Score before     : 75.0%", "Score after      : 75.0%", str(out)):
            assert summary in result.stdout

    def test_subprocess_produces_report(self, tmp_path):
        """When run succeeds, report.json is valid JSON with the expected shape."""
        fixtures = Path(__file__).parent / "fixtures"
        out = tmp_path / "report.json"

        env = _cli_env()

        result = subprocess.run(
            [
                sys.executable, "-m", "stake.cli",
                "hunt", str(fixtures / "calc.py"),
                "--root", str(fixtures),
                "--tests", ".",
                "--output", str(out),
                "--timeout", "60",
            ],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(fixtures),
            timeout=120,
        )

        assert result.returncode == 0, result.stdout + result.stderr
        assert out.is_file()
        report = json.loads(out.read_text())
        assert report["target"] == "calc.py"
        assert report["score_before"] == 0.75
        assert report["score_after"] == 0.75
        assert len(report["mutants"]) == 8
        assert {m["status"] for m in report["mutants"]} == {"killed_by_existing", "possibly_equivalent"}


class TestCliCorrections:
    def test_directory_target_rejected(self, tmp_path, capsys):
        (tmp_path / "calc.py").write_text("x = 1")
        with patch("sys.argv", ["stake", "hunt", str(tmp_path)]), pytest.raises(SystemExit) as result:
            main()
        assert result.value.code == 1
        assert "directory targets are unsupported" in capsys.readouterr().err

    @pytest.mark.parametrize("option, value", [("--timeout", "0"), ("--attempts", "-1"), ("--module", "pkg..calc"), ("--tests", "../outside")])
    def test_invalid_options_do_not_execute(self, tmp_path, option, value):
        target = tmp_path / "calc.py"
        target.write_text("x = 1")
        (tmp_path / "tests").mkdir()
        with patch("sys.argv", ["stake", "hunt", str(target), option, value]), \
             patch("stake.cli.generate_mutants") as generate, pytest.raises(SystemExit) as result:
            main()
        assert result.value.code == 1
        generate.assert_not_called()

    def test_runtime_failure_has_nonzero_exit_and_unresolved_summary(self, tmp_path, capsys):
        target = tmp_path / "calc.py"
        target.write_text("x = 1")
        (tmp_path / "tests").mkdir()
        from tests.test_reporter import _fake_result
        result = _fake_result("error")
        out = tmp_path / "report.json"
        with patch("sys.argv", ["stake", "hunt", str(target), "--output", str(out)]), \
             patch("stake.cli.run_mutants", return_value=[result]), pytest.raises(SystemExit) as status:
            main()
        assert status.value.code == 1
        stdout = capsys.readouterr().out
        assert "Survived         : 0" in stdout
        assert "Unresolved       : 1" in stdout
        assert json.loads(out.read_text())["mutants"][0]["status"] == "error"

    def test_source_cannot_be_used_as_output(self, tmp_path):
        target = tmp_path / "calc.py"
        target.write_text("x = 1")
        (tmp_path / "tests").mkdir()
        with patch("sys.argv", ["stake", "hunt", str(target), "--output", str(target)]), pytest.raises(SystemExit) as status:
            main()
        assert status.value.code == 1
        assert target.read_text() == "x = 1"
