"""Regression tests for function-level mutation filtering (stake hunt --function NAME)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest

from stake import mutator
from stake.cli import _build_parser
from stake.mutator import generate_mutants

REPO_ROOT = Path(__file__).resolve().parent.parent

MULTI = textwrap.dedent("""\
    def add(a, b):
        return a + b


    def subtract(a, b):
        return a - b


    def multiply(a, b):
        return a * b


    X = 1 + 2
""")

ASYNC_SRC = textwrap.dedent("""\
    async def fetch(url):
        if url:
            return url
        return None
""")

NESTED = textwrap.dedent("""\
    def outer(x):
        def inner(y):
            return x + y
        return inner(x + 1)
""")

DUPLICATE = textwrap.dedent("""\
    def process(x):
        return x + 1


    def process(x):
        return x - 1
""")

TWO_CLASSES = textwrap.dedent("""\
    class A:
        def run(self, x):
            return x + 1


    class B:
        def run(self, x):
            return x - 1
""")


def _write(tmp_path: Path, source: str, name: str = "module.py") -> Path:
    p = tmp_path / name
    p.write_text(source, encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# CLI parsing
# ---------------------------------------------------------------------------

class TestParsing:
    def test_function_option_parsed(self):
        args = _build_parser().parse_args(["hunt", "m.py", "--function", "outer_product"])
        assert args.function == "outer_product"

    def test_function_defaults_to_none(self):
        assert _build_parser().parse_args(["hunt", "m.py"]).function is None


# ---------------------------------------------------------------------------
# Generation restricted to one function
# ---------------------------------------------------------------------------

class TestFiltering:
    def test_only_selected_function_is_mutated(self, tmp_path):
        p = _write(tmp_path, MULTI)
        filtered = generate_mutants(p, function_name="add")
        assert filtered
        assert {r.function_name for r in filtered} == {"add"}

    def test_unrelated_and_module_level_excluded(self, tmp_path):
        p = _write(tmp_path, MULTI)
        filtered = generate_mutants(p, function_name="subtract")
        assert all(r.function_name == "subtract" for r in filtered)
        assert not any(r.function_name == "<module>" for r in filtered)
        assert not any(r.original == "1 + 2" for r in filtered)

    def test_omitting_function_is_unchanged(self, tmp_path):
        p = _write(tmp_path, MULTI)
        assert generate_mutants(p) == generate_mutants(p, function_name=None)
        names = {r.function_name for r in generate_mutants(p)}
        assert names == {"add", "subtract", "multiply", "<module>"}

    def test_records_identical_to_full_run_subset(self, tmp_path):
        """IDs, line numbers, AST paths and full-module sources match the full run."""
        p = _write(tmp_path, MULTI)
        full = {r.mutant_id: r for r in generate_mutants(p)}
        for name in ("add", "subtract", "multiply"):
            for r in generate_mutants(p, function_name=name):
                assert full[r.mutant_id] == r
                assert r.ast_path == full[r.mutant_id].ast_path

    def test_ids_match_full_run_for_function_after_others(self, tmp_path):
        p = _write(tmp_path, MULTI)
        mult = generate_mutants(p, function_name="multiply")
        full_ids = [r.mutant_id for r in generate_mutants(p) if r.function_name == "multiply"]
        assert [r.mutant_id for r in mult] == full_ids

    def test_mutated_source_is_complete_module(self, tmp_path):
        p = _write(tmp_path, MULTI)
        for r in generate_mutants(p, function_name="add"):
            compile(r.mutated_source, "<m>", "exec")
            assert "def subtract" in r.mutated_source and "X = 1 + 2" in r.mutated_source

    def test_original_line_numbers_preserved(self, tmp_path):
        p = _write(tmp_path, MULTI)
        (m,) = generate_mutants(p, function_name="multiply")
        assert m.line_number == 10


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------

class TestErrors:
    def test_missing_function(self, tmp_path):
        p = _write(tmp_path, MULTI)
        with pytest.raises(ValueError, match="not found"):
            generate_mutants(p, function_name="nonexistent")

    def test_function_without_mutations_returns_empty(self, tmp_path):
        p = _write(tmp_path, "def noop():\n    pass\n\n\ndef f(a):\n    return a + 1\n")
        assert generate_mutants(p, function_name="noop") == []
        assert generate_mutants(p, function_name="f")  # sibling still works

    def test_duplicate_top_level_is_ambiguous(self, tmp_path):
        p = _write(tmp_path, DUPLICATE)
        with pytest.raises(ValueError, match="ambiguous"):
            generate_mutants(p, function_name="process")

    def test_same_method_name_in_two_classes_is_ambiguous(self, tmp_path):
        p = _write(tmp_path, TWO_CLASSES)
        with pytest.raises(ValueError, match="ambiguous"):
            generate_mutants(p, function_name="run")


# ---------------------------------------------------------------------------
# Async and nested functions
# ---------------------------------------------------------------------------

class TestAsyncAndNested:
    def test_async_function(self, tmp_path):
        p = _write(tmp_path, ASYNC_SRC)
        filtered = generate_mutants(p, function_name="fetch")
        assert filtered and {r.function_name for r in filtered} == {"fetch"}

    def test_nested_inner_selected_alone(self, tmp_path):
        p = _write(tmp_path, NESTED)
        filtered = generate_mutants(p, function_name="inner")
        assert filtered and {r.function_name for r in filtered} == {"inner"}

    def test_outer_includes_nested_body(self, tmp_path):
        p = _write(tmp_path, NESTED)
        names = {r.function_name for r in generate_mutants(p, function_name="outer")}
        assert names == {"outer", "inner"}


# ---------------------------------------------------------------------------
# Unrelated mutants are never built (not generated-then-filtered)
# ---------------------------------------------------------------------------

class TestLargeModule:
    def test_unrelated_mutants_are_not_built(self, tmp_path):
        body = []
        for i in range(120):
            body.append(f"def func_{i}(x):\n    if x > {i}:\n        return x + {i}\n    return x - {i}\n")
        p = _write(tmp_path, "\n\n".join(body))

        full = generate_mutants(p)
        calls = {"n": 0}
        real = mutator.ASTWalker._build_source

        def counting(self, *a, **k):
            calls["n"] += 1
            return real(self, *a, **k)

        with patch.object(mutator.ASTWalker, "_build_source", counting):
            filtered = generate_mutants(p, function_name="func_60")

        assert len(full) > 100 * len(filtered) / 2
        assert {r.function_name for r in filtered} == {"func_60"}
        # Only the selected function's mutants were ever constructed and compiled.
        assert calls["n"] == len(filtered)
        assert calls["n"] < len(full) / 50


# ---------------------------------------------------------------------------
# Pipeline: only selected mutants reach the Runner/Generator; scores are scoped
# ---------------------------------------------------------------------------

PROJECT_SRC = textwrap.dedent("""\
    def add(a, b):
        return a + b


    def weak(x):
        return x > 5


    def other(x):
        return x * 2
""")

PROJECT_TESTS = textwrap.dedent("""\
    from calc import add, weak, other


    def test_add():
        assert add(2, 3) == 5


    def test_weak():
        assert weak(10) is True


    def test_other():
        assert other(4) == 8
""")


def _project(tmp_path: Path) -> Path:
    (tmp_path / "calc.py").write_text(PROJECT_SRC, encoding="utf-8")
    (tmp_path / "test_calc.py").write_text(PROJECT_TESTS, encoding="utf-8")
    return tmp_path / "calc.py"


def _hunt(target: Path, out: Path, *extra: str):
    env = dict(os.environ, STAKE_MOCK="1")
    return subprocess.run(
        [sys.executable, "-m", "stake.cli", "hunt", str(target), "--root", str(target.parent),
         "--tests", ".", "--output", str(out), "--timeout", "60", *extra],
        cwd=str(REPO_ROOT), env=env, capture_output=True, text=True, timeout=600,
    )


class TestPipeline:
    def test_generator_only_receives_selected_function(self, tmp_path):
        from stake.runner import run_mutants
        target = _project(tmp_path)
        mutants = generate_mutants(target, function_name="weak")
        seen: list[str] = []

        def spy(**kwargs):
            seen.append(kwargs["function_name"])
            return "def test_x():\n    pass\n"

        with patch("stake.runner.generate_test", side_effect=lambda *a, **k: spy(**k)):
            results = run_mutants(mutants, target, tmp_path, test_dir=".", timeout=60, mock=True)
        assert {r.record.function_name for r in results} == {"weak"}
        assert seen and set(seen) == {"weak"}

    def test_cli_end_to_end_scores_scoped_to_function(self, tmp_path):
        target = _project(tmp_path)
        out_add, out_weak, out_all = (tmp_path / n for n in ("add.json", "weak.json", "all.json"))

        r = _hunt(target, out_add, "--function", "add")
        assert r.returncode == 0, r.stdout + r.stderr
        add = json.loads(out_add.read_text())
        assert {m["function"] for m in add["mutants"]} == {"add"}
        assert add["score_before"] == 1.0 and add["score_after"] == 1.0

        r = _hunt(target, out_weak, "--function", "weak")
        assert r.returncode == 0, r.stdout + r.stderr
        weak = json.loads(out_weak.read_text())
        assert {m["function"] for m in weak["mutants"]} == {"weak"}
        assert weak["score_before"] == 0.0
        assert all(m["line"] == 6 for m in weak["mutants"])
        assert all(m["status"] == "possibly_equivalent" for m in weak["mutants"])

        r = _hunt(target, out_all)
        assert r.returncode == 0, r.stdout + r.stderr
        full = json.loads(out_all.read_text())
        assert {m["function"] for m in full["mutants"]} == {"add", "weak", "other"}
        assert len(full["mutants"]) > len(add["mutants"]) + len(weak["mutants"])
        full_ids = {m["id"] for m in full["mutants"]}
        assert {m["id"] for m in add["mutants"]} <= full_ids
        assert {m["id"] for m in weak["mutants"]} <= full_ids
        for rep in (add, weak, full):
            assert list(rep) == ["target", "score_before", "score_after", "mutants"]

    def test_cli_missing_function_exits_nonzero(self, tmp_path):
        target = _project(tmp_path)
        r = _hunt(target, tmp_path / "r.json", "--function", "nope")
        assert r.returncode == 1
        assert "not found" in r.stderr
        assert not (tmp_path / "r.json").exists()

    def test_cli_function_without_mutations_is_not_an_error(self, tmp_path):
        target = tmp_path / "calc.py"
        target.write_text("def noop():\n    pass\n\n\ndef f(a):\n    return a + 1\n", encoding="utf-8")
        (tmp_path / "test_calc.py").write_text(
            "from calc import f\n\n\ndef test_f():\n    assert f(1) == 2\n", encoding="utf-8")
        r = _hunt(target, tmp_path / "r.json", "--function", "noop")
        assert r.returncode == 0, r.stdout + r.stderr
        assert "no eligible mutations" in r.stderr
        assert json.loads((tmp_path / "r.json").read_text())["mutants"] == []

    def test_cli_ambiguous_function_exits_nonzero(self, tmp_path):
        target = tmp_path / "calc.py"
        target.write_text(DUPLICATE, encoding="utf-8")
        (tmp_path / "test_calc.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
        r = _hunt(target, tmp_path / "r.json", "--function", "process")
        assert r.returncode == 1 and "ambiguous" in r.stderr
