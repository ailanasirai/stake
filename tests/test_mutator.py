"""Unit, regression, and property tests for the AST mutation engine."""

import ast
import copy
import math
import os
import pathlib
import re
import sys
import tempfile

import pytest
from hypothesis import given, settings, assume
from hypothesis.strategies import composite, integers, floats, sampled_from

from stake.mutator import (
    ASTWalker,
    MutantRecord,
    NodePath,
    OP_ARITHMETIC_SWAP,
    OP_COMPARISON_FLIP,
    OP_CONDITION_NEGATION,
    OP_NUMERIC_TWEAK,
    _is_test_file,
    generate_mutants,
    parse_source,
)


def _assert_single_operator_change(operator, original, changed):
    """Verify the local change independently of the recorded source rendering."""
    restored = copy.deepcopy(changed)
    if operator == OP_NUMERIC_TWEAK:
        value = ast.literal_eval(changed)
        assert type(value) is type(original.value)
        assert value in (original.value + 1, original.value - 1)
        assert value != original.value
        if isinstance(value, float):
            assert math.isfinite(value)
        return
    assert type(original) is type(changed)
    if operator == OP_COMPARISON_FLIP:
        pairs = {"Lt": "LtE", "LtE": "Lt", "Gt": "GtE", "GtE": "Gt",
                 "Eq": "NotEq", "NotEq": "Eq", "Is": "IsNot", "IsNot": "Is",
                 "In": "NotIn", "NotIn": "In"}
        differences = [i for i, (a, b) in enumerate(zip(original.ops, changed.ops))
                       if type(a) is not type(b)]
        assert len(changed.ops) == len(original.ops)
        assert len(differences) == 1
        i = differences[0]
        assert type(changed.ops[i]).__name__ == pairs[type(original.ops[i]).__name__]
        restored.ops = copy.deepcopy(original.ops)
    elif operator == OP_ARITHMETIC_SWAP:
        pairs = {"Add": "Sub", "Sub": "Add", "Mult": "Div", "Div": "Mult",
                 "FloorDiv": "Mod", "Mod": "FloorDiv", "Pow": "Mult"}
        assert type(changed.op).__name__ == pairs[type(original.op).__name__]
        restored.op = copy.deepcopy(original.op)
    else:
        assert operator == OP_CONDITION_NEGATION
        if isinstance(original.test, ast.UnaryOp) and isinstance(original.test.op, ast.Not):
            expected = original.test.operand
        else:
            expected = ast.UnaryOp(op=ast.Not(), operand=original.test)
        assert ast.dump(changed.test) == ast.dump(expected)
        restored.test = copy.deepcopy(original.test)
    assert ast.dump(restored) == ast.dump(original)

# ---------------------------------------------------------------------------
# Module-level helper
# ---------------------------------------------------------------------------

def _mutants_from_source(source: str, filename: str = "module.py") -> list:
    """Write *source* to a temp file named *filename* and call generate_mutants."""
    import tempfile as _tmp
    d = pathlib.Path(_tmp.mkdtemp())
    p = d / filename
    p.write_text(source, encoding="utf-8")
    try:
        return generate_mutants(p)
    finally:
        p.unlink(missing_ok=True)
        d.rmdir()


# ===========================================================================
# Task 13.1 — TestComparisonFlip
# ===========================================================================

class TestComparisonFlip:
    """One test per operator mapping (10 cases) + chained comparison."""

    def _flip_mutants(self, source: str) -> list[MutantRecord]:
        return [r for r in _mutants_from_source(source) if r.operator == OP_COMPARISON_FLIP]

    # --- 10 individual operator tests ---

    def test_lt_becomes_lte(self):
        records = self._flip_mutants("def f(a, b): return a < b")
        assert len(records) == 1
        assert records[0].original == "a < b"
        assert records[0].mutated == "a <= b"

    def test_lte_becomes_lt(self):
        records = self._flip_mutants("def f(a, b): return a <= b")
        assert len(records) == 1
        assert records[0].original == "a <= b"
        assert records[0].mutated == "a < b"

    def test_gt_becomes_gte(self):
        records = self._flip_mutants("def f(a, b): return a > b")
        assert len(records) == 1
        assert records[0].original == "a > b"
        assert records[0].mutated == "a >= b"

    def test_gte_becomes_gt(self):
        records = self._flip_mutants("def f(a, b): return a >= b")
        assert len(records) == 1
        assert records[0].original == "a >= b"
        assert records[0].mutated == "a > b"

    def test_eq_becomes_neq(self):
        records = self._flip_mutants("def f(a, b): return a == b")
        assert len(records) == 1
        assert records[0].original == "a == b"
        assert records[0].mutated == "a != b"

    def test_neq_becomes_eq(self):
        records = self._flip_mutants("def f(a, b): return a != b")
        assert len(records) == 1
        assert records[0].original == "a != b"
        assert records[0].mutated == "a == b"

    def test_is_becomes_is_not(self):
        records = self._flip_mutants("def f(a, b): return a is b")
        assert len(records) == 1
        assert records[0].original == "a is b"
        assert records[0].mutated == "a is not b"

    def test_is_not_becomes_is(self):
        records = self._flip_mutants("def f(a, b): return a is not b")
        assert len(records) == 1
        assert records[0].original == "a is not b"
        assert records[0].mutated == "a is b"

    def test_in_becomes_not_in(self):
        records = self._flip_mutants("def f(a, b): return a in b")
        assert len(records) == 1
        assert records[0].original == "a in b"
        assert records[0].mutated == "a not in b"

    def test_not_in_becomes_in(self):
        records = self._flip_mutants("def f(a, b): return a not in b")
        assert len(records) == 1
        assert records[0].original == "a not in b"
        assert records[0].mutated == "a in b"

    # --- Chained comparison ---

    def test_chained_comparison(self):
        """a < b < c must yield exactly 2 comparison_flip mutants."""
        records = self._flip_mutants("def f(a, b, c): return a < b < c")
        assert len(records) == 2, f"expected 2, got {len(records)}: {records}"

        # Both mutants operate on the same Compare node (a < b < c), but each
        # replaces a different op index; their mutated representations differ.
        mutated_texts = {r.mutated for r in records}

        # First mutant: first '<' → '<=' (second '<' unchanged)
        assert "a <= b < c" in mutated_texts
        # Second mutant: second '<' → '<=' (first '<' unchanged)
        assert "a < b <= c" in mutated_texts

        # Both originals are the full compare expression
        for r in records:
            assert r.original == "a < b < c"


# ===========================================================================
# Task 13.2 — TestArithmeticSwap
# ===========================================================================

class TestArithmeticSwap:
    """One test per mapping (7 cases) + nested binop distinct paths."""

    def _arith_mutants(self, source: str) -> list[MutantRecord]:
        return [r for r in _mutants_from_source(source) if r.operator == OP_ARITHMETIC_SWAP]

    def test_add_becomes_sub(self):
        records = self._arith_mutants("def f(a, b): return a + b")
        assert len(records) == 1
        assert records[0].original == "a + b"
        assert records[0].mutated == "a - b"

    def test_sub_becomes_add(self):
        records = self._arith_mutants("def f(a, b): return a - b")
        assert len(records) == 1
        assert records[0].original == "a - b"
        assert records[0].mutated == "a + b"

    def test_mul_becomes_div(self):
        records = self._arith_mutants("def f(a, b): return a * b")
        assert len(records) == 1
        assert records[0].original == "a * b"
        assert records[0].mutated == "a / b"

    def test_div_becomes_mul(self):
        records = self._arith_mutants("def f(a, b): return a / b")
        assert len(records) == 1
        assert records[0].original == "a / b"
        assert records[0].mutated == "a * b"

    def test_floordiv_becomes_mod(self):
        records = self._arith_mutants("def f(a, b): return a // b")
        assert len(records) == 1
        assert records[0].original == "a // b"
        assert records[0].mutated == "a % b"

    def test_mod_becomes_floordiv(self):
        records = self._arith_mutants("def f(a, b): return a % b")
        assert len(records) == 1
        assert records[0].original == "a % b"
        assert records[0].mutated == "a // b"

    def test_pow_becomes_mul_one_directional(self):
        """** → * is one-directional; * does NOT produce **."""
        pow_records = self._arith_mutants("def f(a, b): return a ** b")
        assert len(pow_records) == 1
        assert pow_records[0].original == "a ** b"
        assert pow_records[0].mutated == "a * b"

        # Confirm * does not produce **
        mul_records = self._arith_mutants("def f(a, b): return a * b")
        for r in mul_records:
            assert r.mutated != "a ** b"

    def test_nested_binop_distinct_paths(self):
        """a + b + c must yield exactly 2 arithmetic_swap mutants with distinct paths."""
        records = self._arith_mutants("def f(a, b, c): return a + b + c")
        assert len(records) == 2, f"expected 2, got {len(records)}"

        for r in records:
            assert r.operator == OP_ARITHMETIC_SWAP

        # Paths must be distinct
        def normalise_path(path: NodePath) -> tuple:
            return tuple(tuple(step) for step in path)

        path_a = normalise_path(records[0].ast_path)
        path_b = normalise_path(records[1].ast_path)
        assert path_a != path_b, "ast_path values must be distinct for nested binops"


# ===========================================================================
# Task 13.3 — TestNumericTweak
# ===========================================================================

class TestNumericTweak:
    """Numeric tweak operator — various constant types."""

    def _tweak_mutants(self, source: str, filename: str = "module.py") -> list[MutantRecord]:
        return [r for r in _mutants_from_source(source, filename) if r.operator == OP_NUMERIC_TWEAK]

    def test_zero_int(self):
        """0 → 1 and -1."""
        records = self._tweak_mutants("x = 0")
        mutated_vals = {r.mutated for r in records}
        assert "1" in mutated_vals
        assert "-1" in mutated_vals
        # Neither should be a no-op
        for r in records:
            assert r.original != r.mutated

    def test_negative_int(self):
        """-3: walker visits Constant(3), producing 4 and 2; source shows -4 and -2."""
        records = self._tweak_mutants("x = -3")
        mutated_vals = {r.mutated for r in records}
        # The Constant value tweaked: 3+1=4 and 3-1=2
        assert "4" in mutated_vals
        assert "2" in mutated_vals
        # mutated_source must contain the negated form
        mutated_sources = {r.mutated_source for r in records}
        assert any("-4" in s for s in mutated_sources)
        assert any("-2" in s for s in mutated_sources)

    def test_large_float(self):
        """Both unit deltas round to the original maximum finite float."""
        src = f"x = {sys.float_info.max}"
        records = self._tweak_mutants(src)
        assert records == []

    def test_zero_float(self):
        """0.0 → 1.0 and -1.0."""
        records = self._tweak_mutants("x = 0.0")
        mutated_vals = {r.mutated for r in records}
        assert "1.0" in mutated_vals
        assert "-1.0" in mutated_vals

    def test_bool_excluded(self):
        """True is a bool (subclass of int) — must produce 0 numeric_tweak mutants."""
        records = self._tweak_mutants("x = True")
        assert records == []

    def test_non_numeric_excluded(self):
        """str, None, bytes constants must produce 0 numeric_tweak mutants."""
        source = 'x = "hello"\ny = None\nz = b"bytes"'
        records = self._tweak_mutants(source)
        assert records == []


# ===========================================================================
# Task 13.4 — TestConditionNegation
# ===========================================================================

class TestConditionNegation:
    """Condition negation operator — various statement types."""

    def _neg_mutants(self, source: str, filename: str = "module.py") -> list[MutantRecord]:
        return [r for r in _mutants_from_source(source, filename) if r.operator == OP_CONDITION_NEGATION]

    def test_if_statement(self):
        source = "def f(x):\n    if x > 0:\n        return 1\n    return 0"
        records = self._neg_mutants(source)
        assert len(records) >= 1
        # The if-node mutant must contain 'not'
        if_mutants = [r for r in records if "not" in r.mutated]
        assert if_mutants, "expected at least one condition_negation mutant containing 'not'"

    def test_while_statement(self):
        source = "def f(n):\n    while n > 0:\n        n -= 1"
        records = self._neg_mutants(source)
        # At least one mutant for the while condition
        assert len(records) >= 1
        assert any("not" in r.mutated for r in records)

    def test_assert_statement_not_test_file(self):
        """Assert in a non-test file → 1 condition_negation mutant."""
        source = "def f(x): assert x > 0"
        records = [
            r for r in _mutants_from_source(source, "module.py")
            if r.operator == OP_CONDITION_NEGATION
        ]
        # generate_mutants with explicit is_test_file=False
        import pathlib as _pl
        import tempfile as _tmp
        d = _pl.Path(_tmp.mkdtemp())
        p = d / "module.py"
        p.write_text(source, encoding="utf-8")
        try:
            all_records = generate_mutants(p, is_test_file=False)
        finally:
            p.unlink(missing_ok=True)
            d.rmdir()
        neg_records = [r for r in all_records if r.operator == OP_CONDITION_NEGATION]
        assert len(neg_records) >= 1

    def test_assert_suppressed_in_test_file(self):
        """Assert in a test file (is_test_file=True) → 0 condition_negation mutants for assert."""
        source = "def f(x): assert x > 0"
        import pathlib as _pl
        import tempfile as _tmp
        d = _pl.Path(_tmp.mkdtemp())
        p = d / "module.py"
        p.write_text(source, encoding="utf-8")
        try:
            all_records = generate_mutants(p, is_test_file=True)
        finally:
            p.unlink(missing_ok=True)
            d.rmdir()
        neg_records = [r for r in all_records if r.operator == OP_CONDITION_NEGATION]
        assert neg_records == [], (
            f"expected no condition_negation mutants when is_test_file=True, got: {neg_records}"
        )

    def test_ternary(self):
        """Ternary (IfExp) test must be negated."""
        source = "def f(x): return 1 if x > 0 else 0"
        records = self._neg_mutants(source)
        assert len(records) >= 1
        assert any("not" in r.mutated for r in records)

    def test_double_negation_unwrap(self):
        """not x in an if-test → unwrapped to just x (not 'not (not x)')."""
        source = "def f(x):\n    if not x:\n        return 1"
        records = self._neg_mutants(source)
        assert len(records) == 1
        assert ast.dump(ast.parse(records[0].mutated).body[0].test) == ast.dump(ast.Name(id="x", ctx=ast.Load()))
        # The mutant should unwrap: condition becomes bare `x`, not `not (not x)`
        unwrapped = [r for r in records if r.mutated == "x" or "not (not" not in r.mutated]
        assert unwrapped, f"expected unwrapped mutant, got: {[r.mutated for r in records]}"
        # Specifically: none of the condition_negation mutants should contain double negation
        for r in records:
            assert "not (not" not in r.mutated, f"double negation not unwrapped: {r.mutated}"


# ===========================================================================
# Task 13.5 — TestMutantRecordSchema
# ===========================================================================

class TestMutantRecordSchema:
    """MutantRecord field presence, format, and content rules."""

    _NESTED_SOURCE = (
        "def outer(x):\n"
        "    def inner(y):\n"
        "        return x + y\n"
        "    return inner(x + 1)\n"
    )

    def _get_records(self, source: str = None) -> list[MutantRecord]:
        src = source if source is not None else self._NESTED_SOURCE
        return _mutants_from_source(src)

    def test_all_fields_present(self):
        records = self._get_records()
        assert records, "expected at least one mutant record"
        for r in records:
            for name in ("mutant_id", "operator", "function_name", "original", "mutated", "mutated_source"):
                assert type(getattr(r, name)) is str
            assert type(r.line_number) is int
            assert type(r.col_offset) is int
            assert isinstance(r.ast_path, list)
            assert r.mutant_id, "mutant_id must be non-empty"
            assert r.operator, "operator must be non-empty"
            assert r.function_name, "function_name must be non-empty"
            assert r.line_number > 0, f"line_number must be > 0, got {r.line_number}"
            assert r.col_offset >= 0, f"col_offset must be >= 0, got {r.col_offset}"
            assert r.original, "original must be non-empty"
            assert r.mutated, "mutated must be non-empty"
            assert r.mutated_source, "mutated_source must be non-empty"
            assert r.ast_path, "ast_path must be a non-empty list"

    def test_mutant_id_format(self):
        """mutant_id must match r'^[a-z_]+:\\d+:\\d+:\\d+$'."""
        records = self._get_records()
        pattern = re.compile(r"^[a-z_]+:\d+:\d+:\d+$")
        for r in records:
            assert pattern.match(r.mutant_id), (
                f"mutant_id '{r.mutant_id}' does not match expected format"
            )

    def test_operator_literals(self):
        """Every record.operator must be one of the four OP_* constants."""
        valid_ops = {OP_COMPARISON_FLIP, OP_ARITHMETIC_SWAP, OP_NUMERIC_TWEAK, OP_CONDITION_NEGATION}
        records = self._get_records()
        for r in records:
            assert r.operator in valid_ops, f"unknown operator: {r.operator}"

    def test_function_name_top_level(self):
        """Top-level code → function_name == '<module>'."""
        records = _mutants_from_source("x = 1 + 2")
        assert records, "expected at least one mutant from x = 1 + 2"
        for r in records:
            assert r.function_name == "<module>", (
                f"expected '<module>', got '{r.function_name}'"
            )

    def test_function_name_nested(self):
        """Mutations inside 'inner' must report function_name == 'inner'."""
        records = self._get_records()
        # x + y is inside inner; x + 1 is inside outer but after inner's scope
        inner_records = [r for r in records if r.function_name == "inner"]
        assert inner_records, (
            "expected at least one record with function_name == 'inner' "
            f"(all function names: {[r.function_name for r in records]})"
        )


# ===========================================================================
# Task 13.6 — TestErrorHandling
# ===========================================================================

class TestErrorHandling:
    """Error propagation behaviour of generate_mutants."""

    def test_missing_file(self):
        """generate_mutants on a nonexistent path raises FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            generate_mutants(pathlib.Path("/nonexistent/path/file.py"))

    def test_syntax_error_in_file(self):
        """SyntaxError from ast.parse must propagate with lineno preserved (not None)."""
        bad_source = "def f(:\n    pass\n"
        d = pathlib.Path(tempfile.mkdtemp())
        p = d / "bad.py"
        p.write_text(bad_source, encoding="utf-8")
        try:
            with pytest.raises(SyntaxError) as excinfo:
                generate_mutants(p)
            assert excinfo.value.lineno is not None, (
                "SyntaxError.lineno must be preserved (not None)"
            )
            assert isinstance(excinfo.value.lineno, int), (
                f"SyntaxError.lineno must be int, got {type(excinfo.value.lineno)}"
            )
        finally:
            p.unlink(missing_ok=True)
            d.rmdir()

    def test_uncompilable_attribution(self, tmp_path):
        """AST parsing accepts a return outside a function; compilation rejects it."""
        p = tmp_path / "invalid_scope.py"
        source = "x = 1\nreturn x\n"
        p.write_text(source, encoding="utf-8")
        ast.parse(source)
        with pytest.raises(SyntaxError) as expected:
            compile(source, str(p), "exec")
        with pytest.raises(SyntaxError) as actual:
            generate_mutants(p)
        assert actual.value.args == expected.value.args
        assert actual.value.filename == str(p)
        assert actual.value.lineno == 2

    def test_permission_error(self, tmp_path, monkeypatch):
        """A denied read propagates unchanged, independent of OS and user privileges."""
        p = tmp_path / "noperm.py"
        error = PermissionError(13, "Permission denied", str(p))

        def denied(*args, **kwargs):
            raise error

        monkeypatch.setattr("builtins.open", denied)
        with pytest.raises(PermissionError) as actual:
            generate_mutants(p)
        assert actual.value is error
        assert actual.value.filename == str(p)


# ===========================================================================
# Task 13.7 — TestTestFileDetection
# ===========================================================================

class TestTestFileDetection:
    """_is_test_file helper and auto-detection wired into generate_mutants."""

    # --- _is_test_file unit tests ---

    def test_is_test_file_prefix(self):
        assert _is_test_file(pathlib.Path("test_foo.py")) is True

    def test_is_test_file_suffix(self):
        assert _is_test_file(pathlib.Path("foo_test.py")) is True

    def test_is_test_file_regular(self):
        assert _is_test_file(pathlib.Path("foo.py")) is False

    # --- generate_mutants auto-detection ---

    _ASSERT_SOURCE = "def f(x): assert x > 0\n"

    def _neg_records(self, filename: str) -> list[MutantRecord]:
        d = pathlib.Path(tempfile.mkdtemp())
        p = d / filename
        p.write_text(self._ASSERT_SOURCE, encoding="utf-8")
        try:
            all_records = generate_mutants(p)
        finally:
            p.unlink(missing_ok=True)
            d.rmdir()
        return [r for r in all_records if r.operator == OP_CONDITION_NEGATION]

    def test_assert_suppressed_in_test_py(self):
        """test_foo.py → assert mutations suppressed."""
        records = self._neg_records("test_foo.py")
        assert records == [], (
            f"expected no condition_negation mutants for test_foo.py, got: {records}"
        )

    def test_assert_suppressed_in_test_suffix(self):
        """foo_test.py → assert mutations suppressed."""
        records = self._neg_records("foo_test.py")
        assert records == [], (
            f"expected no condition_negation mutants for foo_test.py, got: {records}"
        )

    def test_assert_enabled_in_regular(self):
        """foo.py → assert mutations present."""
        records = self._neg_records("foo.py")
        assert len(records) >= 1, (
            "expected at least one condition_negation mutant for foo.py"
        )


# ===========================================================================
# Hypothesis composite strategy (Task 14.1)
# ===========================================================================

_COMPARE_OPS = ["<", "<=", ">", ">=", "==", "!=", "is", "is not", "in", "not in"]
_ARITH_OPS = ["+", "-", "*", "/", "//", "%", "**"]

@composite
def valid_python_source(draw):
    """Generate small, bounded, compilable Python source strings.

    Never uses arbitrary Unicode strings — builds source from controlled templates.
    """
    int_val   = draw(integers(min_value=-100, max_value=100))
    float_val = draw(floats(min_value=-100.0, max_value=100.0,
                             allow_nan=False, allow_infinity=False))
    cmp_op    = draw(sampled_from(_COMPARE_OPS))
    arith_op  = draw(sampled_from(_ARITH_OPS))

    # Build a small function with comparisons, arithmetic, and numeric literals
    lines = [
        f"def f(x, y):",
        f"    a = {int_val} {arith_op} {abs(float_val) + 0.5}",  # +0.5 avoids 0.0 edge in /
        f"    if x {cmp_op} y:",
        f"        return a",
        f"    return {int_val}",
        "async def outer(flag):",
        "    def inner():",
        "        assert not flag",
        "        while flag:",
        "            return 0 if flag else -1",
        "    return inner",
    ]
    source = "\n".join(lines)

    # Safety net: skip if somehow not compilable (should not happen with these templates)
    try:
        compile(source, "<hypothesis>", "exec")
    except SyntaxError:
        assume(False)

    return source


def _generate_from_string(source: str) -> list:
    """Write *source* to a temp file and return all MutantRecords."""
    d = pathlib.Path(tempfile.mkdtemp())
    p = d / "hyp_module.py"
    p.write_text(source, encoding="utf-8")
    try:
        return generate_mutants(p)
    finally:
        p.unlink(missing_ok=True)
        try:
            d.rmdir()
        except OSError:
            pass


# ===========================================================================
# Task 14.2 — Determinism property
# ===========================================================================

class TestHypothesisDeterminism:
    # Feature: mutator, Property 3: Determinism

    @given(valid_python_source())
    @settings(max_examples=50, deadline=None)
    def test_determinism(self, source):
        """Calling generate_mutants twice on the same source gives identical results."""
        d = pathlib.Path(tempfile.mkdtemp())
        p = d / "hyp_module.py"
        p.write_text(source, encoding="utf-8")
        try:
            result1 = generate_mutants(p)
            result2 = generate_mutants(p)
        finally:
            p.unlink(missing_ok=True)
            try:
                d.rmdir()
            except OSError:
                pass

        assert len(result1) == len(result2), "run 1 and run 2 produced different counts"
        assert result1 == result2
        for i, (r1, r2) in enumerate(zip(result1, result2)):
            assert r1.mutant_id      == r2.mutant_id,      f"record {i}: mutant_id differs"
            assert r1.operator       == r2.operator,       f"record {i}: operator differs"
            assert r1.function_name  == r2.function_name,  f"record {i}: function_name differs"
            assert r1.line_number    == r2.line_number,     f"record {i}: line_number differs"
            assert r1.original       == r2.original,       f"record {i}: original differs"
            assert r1.mutated        == r2.mutated,        f"record {i}: mutated differs"
            assert r1.mutated_source == r2.mutated_source, f"record {i}: mutated_source differs"


# ===========================================================================
# Task 14.3 — Mutation isolation property
# ===========================================================================

from stake.mutator import _node_at_path

class TestHypothesisMutationIsolation:
    # Feature: mutator, Property 4: One mutation per mutant

    @given(valid_python_source())
    @settings(max_examples=50, deadline=None)
    def test_mutation_isolation(self, source):
        """For each MutantRecord, only the node at ast_path differs between original and mutated ASTs.

        Uses ast.unparse -> ast.parse normalization to eliminate location noise.
        Ancestor paths (whose dump includes the changed child) are also permitted to differ.
        """
        records = _generate_from_string(source)

        assert records
        original_tree = ast.parse(source)
        for record in records:
            original_node = _node_at_path(original_tree, record.ast_path)
            assert ast.unparse(original_node) == record.original
            if isinstance(original_node, ast.expr):
                changed = ast.parse(record.mutated, mode="eval").body
            else:
                changed = ast.parse(record.mutated).body[0]
            _assert_single_operator_change(record.operator, original_node, changed)

            # Reconstruct the expected tree by changing only the recorded site.
            # Normalize the whole tree: a negative Constant becomes a UnaryOp
            # on round-trip and must never cause a path check to be skipped.
            expected_tree = copy.deepcopy(original_tree)
            from stake.mutator import _replace_node
            _replace_node(expected_tree, record.ast_path, changed)
            expected = ast.parse(ast.unparse(ast.fix_missing_locations(expected_tree)))
            actual = ast.parse(ast.unparse(ast.parse(record.mutated_source)))
            assert ast.dump(actual) == ast.dump(expected), record.mutant_id


# ===========================================================================
# Task 14.4 — Mutated source compiles property
# ===========================================================================

class TestHypothesisMutatedSourceValid:
    # Feature: mutator, Property 5: Mutated source is valid Python

    @given(valid_python_source())
    @settings(max_examples=50, deadline=None)
    def test_mutated_source_valid(self, source):
        """Every mutated_source must compile without error."""
        records = _generate_from_string(source)
        for record in records:
            try:
                compile(record.mutated_source, "<mutant>", "exec")
            except (SyntaxError, ValueError) as e:
                pytest.fail(
                    f"Mutant {record.mutant_id} produced invalid Python: {e}\n"
                    f"Source:\n{record.mutated_source}"
                )


# ===========================================================================
# Task 14.5 — File preservation property
# ===========================================================================

class TestHypothesisFilePreservation:
    # Feature: mutator, Property 1: Original file preservation

    @given(valid_python_source())
    @settings(max_examples=50, deadline=None)
    def test_file_not_modified(self, source):
        """The source file must be byte-identical before and after generate_mutants."""
        d = pathlib.Path(tempfile.mkdtemp())
        p = d / "hyp_module.py"
        encoded = source.encode("utf-8")
        p.write_bytes(encoded)
        before = p.read_bytes()
        try:
            generate_mutants(p)
        finally:
            after = p.read_bytes()
            p.unlink(missing_ok=True)
            try:
                d.rmdir()
            except OSError:
                pass
        assert before == after, "generate_mutants modified the source file on disk"


# ===========================================================================
# Tasks 15.1–15.3 — Regression tests
# ===========================================================================

class TestRegressions:
    """Regression tests for edge cases discovered during spec review."""

    # --- Task 15.1: Nested BinOp a+b+c ---

    def test_nested_binop_distinct_ast_paths(self):
        """a + b + c produces 2 arithmetic_swap mutants with distinct ast_paths.

        The outer BinOp(BinOp(a,+,b),+,c) and inner BinOp(a,+,b) can share
        the same (lineno, col_offset). Structural paths must be distinct.
        [Req 9.4, 11.7]
        """
        records = [
            r for r in _mutants_from_source("def f(a, b, c): return a + b + c")
            if r.operator == OP_ARITHMETIC_SWAP
        ]
        assert len(records) == 2, (
            f"Expected exactly 2 arithmetic_swap mutants for a+b+c, got {len(records)}"
        )

        def to_tuple(path):
            return tuple(tuple(step) for step in path)

        path0 = to_tuple(records[0].ast_path)
        path1 = to_tuple(records[1].ast_path)
        assert path0 != path1, (
            f"ast_path values must be distinct for nested BinOps:\n"
            f"  record 0: {records[0].ast_path}\n"
            f"  record 1: {records[1].ast_path}"
        )

        # Each mutated_source must be a valid distinct mutation
        mutated_sources = {r.mutated_source for r in records}
        assert len(mutated_sources) == 2, "both mutants must produce different source"

    # --- Task 15.2: Chained comparison a<b<c ---

    def test_chained_comparison_distinct_positions(self):
        """a < b < c produces exactly 2 comparison_flip mutants.

        First replaces the first '<' with '<=', second replaces the second '<'.
        [Req 3.11, 11.10]
        """
        records = [
            r for r in _mutants_from_source("def f(a, b, c): return a < b < c")
            if r.operator == OP_COMPARISON_FLIP
        ]
        assert len(records) == 2, (
            f"Expected exactly 2 comparison_flip mutants for a<b<c, got {len(records)}"
        )

        mutated_texts = {r.mutated for r in records}
        assert "a <= b < c" in mutated_texts, (
            f"First '<' should flip to '<='; got mutated texts: {mutated_texts}"
        )
        assert "a < b <= c" in mutated_texts, (
            f"Second '<' should flip to '<='; got mutated texts: {mutated_texts}"
        )

        # Both originals must be the full compare expression
        for r in records:
            assert r.original == "a < b < c", (
                f"original should be 'a < b < c', got '{r.original}'"
            )

        # Each mutant source must compile
        for r in records:
            compile(r.mutated_source, "<test>", "exec")

    # --- Task 15.3: Numeric edge cases ---

    def test_numeric_zero_int(self):
        """Integer 0 must produce mutants 1 and -1, neither is a no-op. [Req 5.1, 11.9]"""
        records = [
            r for r in _mutants_from_source("x = 0")
            if r.operator == OP_NUMERIC_TWEAK
        ]
        assert len(records) == 2, f"Expected 2 numeric_tweak mutants for 0, got {len(records)}"
        mutated_vals = {r.mutated for r in records}
        assert "1" in mutated_vals, f"Expected '1' in mutated values, got {mutated_vals}"
        assert "-1" in mutated_vals, f"Expected '-1' in mutated values, got {mutated_vals}"
        for r in records:
            assert r.original != r.mutated, "No-op mutant must not be emitted"

    def test_numeric_negative_int(self):
        """Negative literal -3: Constant(3) is tweaked; source shows -4 and -2. [Req 5.5, 12.4, 11.9]"""
        records = [
            r for r in _mutants_from_source("x = -3")
            if r.operator == OP_NUMERIC_TWEAK
        ]
        assert len(records) == 2, f"Expected 2 numeric_tweak mutants for -3, got {len(records)}"

        # The Constant node holds 3; tweaked to 4 and 2
        mutated_const_vals = {r.mutated for r in records}
        assert "4" in mutated_const_vals, f"Expected '4', got {mutated_const_vals}"
        assert "2" in mutated_const_vals, f"Expected '2', got {mutated_const_vals}"

        # The generated full source must contain -4 and -2
        all_sources = " ".join(r.mutated_source for r in records)
        assert "-4" in all_sources, "mutated_source should contain -4"
        assert "-2" in all_sources, "mutated_source should contain -2"

    def test_numeric_zero_float(self):
        """0.0 must produce 1.0 and -1.0. [Req 5.2, 11.9]"""
        records = [
            r for r in _mutants_from_source("x = 0.0")
            if r.operator == OP_NUMERIC_TWEAK
        ]
        assert len(records) == 2, f"Expected 2 numeric_tweak mutants for 0.0, got {len(records)}"
        mutated_vals = {r.mutated for r in records}
        assert "1.0" in mutated_vals, f"Expected '1.0', got {mutated_vals}"
        assert "-1.0" in mutated_vals, f"Expected '-1.0', got {mutated_vals}"

    def test_numeric_large_float_no_noop_no_inf(self):
        """Float near sys.float_info.max: no non-finite mutants, no no-op mutants. [Req 12.3, 12.5, 11.9]"""
        large = sys.float_info.max
        src = f"x = {large!r}"
        records = [
            r for r in _mutants_from_source(src)
            if r.operator == OP_NUMERIC_TWEAK
        ]
        assert records == [], "Both unit deltas round to the original maximum float"


class TestIngestionAndFiltering:
    @pytest.mark.parametrize("encoding", ["latin-1", "utf-8-sig"])
    def test_source_encoding_and_preservation(self, tmp_path, encoding):
        p = tmp_path / "encoded.py"
        cookie = "# coding: latin-1\n" if encoding == "latin-1" else ""
        source = cookie + "label = 'café'\nx = 0\n"
        content = source.encode(encoding)
        p.write_bytes(content)
        text, tree = parse_source(p)
        assert text == source
        assert isinstance(tree, ast.Module)
        assert len(generate_mutants(p)) == 2
        assert p.read_bytes() == content

    def test_ingestion_does_not_compile(self, tmp_path, monkeypatch):
        p = tmp_path / "module.py"
        p.write_text("return 1\n", encoding="utf-8")

        def forbidden(*args, **kwargs):
            pytest.fail("Ingestion must not perform compile validation")

        monkeypatch.setattr("stake.mutator.compile", forbidden, raising=False)
        assert isinstance(parse_source(p)[1], ast.Module)

    def test_missing_path_details(self, tmp_path):
        p = tmp_path / "missing.py"
        with pytest.raises(FileNotFoundError) as error:
            generate_mutants(str(p))
        assert error.value.filename == str(p)

    def test_parser_error_details(self, tmp_path):
        p = tmp_path / "broken.py"
        source = "x = 1\ndef f(:\n    pass\n"
        p.write_text(source, encoding="utf-8")
        with pytest.raises(SyntaxError) as expected:
            ast.parse(source, filename=str(p))
        with pytest.raises(SyntaxError) as actual:
            generate_mutants(p)
        assert actual.value.args == expected.value.args

    @pytest.mark.parametrize("filename", ["test_module.txt", "test_module", "module.py", "contest.py"])
    def test_non_test_filenames(self, filename):
        assert not _is_test_file(pathlib.Path(filename))

    def test_filename_case_follows_platform(self):
        assert _is_test_file(pathlib.Path("TEST_FOO.PY")) == (os.path.normcase("A") == "a")

    @pytest.mark.parametrize("override, count", [(True, 0), (False, 1)])
    def test_filename_inference_override(self, tmp_path, override, count):
        p = tmp_path / "test_module.py"
        p.write_text("assert flag\n", encoding="utf-8")
        records = generate_mutants(str(p), is_test_file=override)
        assert len(records) == count

    @pytest.mark.parametrize("source", ["", "# comment\n", "pass\n", "x = False\ny = 2j\nz = ...\n"])
    def test_no_eligible_sites(self, source):
        assert _mutants_from_source(source) == []

    @pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
    def test_nonfinite_candidates_are_never_emitted(self, value):
        tree = ast.parse("x = 0")
        tree.body[0].value.value = value
        walker = ASTWalker("x = 0", tree, False)
        assert walker.walk() == []

    @pytest.mark.parametrize("error_type", [SyntaxError, ValueError])
    def test_invalid_candidate_logged_and_dropped(self, monkeypatch, caplog, error_type):
        real_compile = compile

        def reject(source, filename, mode, **kwargs):
            if filename == "<mutant>" and source == "x = 1":
                raise error_type("invalid candidate")
            return real_compile(source, filename, mode, **kwargs)

        monkeypatch.setattr("stake.mutator.compile", reject, raising=False)
        with caplog.at_level("DEBUG", logger="stake.mutator"):
            records = _mutants_from_source("x = 0")
        assert [r.mutated for r in records] == ["-1"]
        assert records[0].mutant_id == "numeric_tweak:1:4:0"
        assert "op=numeric_tweak line=1 path=" in caplog.text

    @pytest.mark.parametrize("error_type", [MemoryError, RecursionError, TypeError])
    def test_unexpected_compile_errors_propagate(self, monkeypatch, error_type):
        real_compile = compile
        error = error_type("unexpected failure")

        def reject(source, filename, mode, **kwargs):
            if filename == "<mutant>":
                raise error
            return real_compile(source, filename, mode, **kwargs)

        monkeypatch.setattr("stake.mutator.compile", reject, raising=False)
        with pytest.raises(error_type) as actual:
            _mutants_from_source("x = 0")
        assert actual.value is error

    def test_duplicate_record_key_uses_reported_coordinates(self):
        tree = ast.parse("x = 1\ny = 3")
        first = tree.body[0].value
        second = tree.body[1].value
        second.lineno, second.col_offset = first.lineno, first.col_offset
        walker = ASTWalker("x = 1\ny = 3", tree, False)
        records = walker.walk()
        assert [r.mutated for r in records] == ["2", "0", "4"]

    def test_source_tree_is_unchanged(self):
        source = "if x < 1:\n    x = x + 2\n"
        tree = ast.parse(source)
        before = ast.dump(tree, include_attributes=True)
        assert ASTWalker(source, tree, False).walk()
        assert ast.dump(tree, include_attributes=True) == before

    def test_invalid_candidate_does_not_reserve_duplicate_key(self, caplog):
        source = "match x:\n    case -0:\n        pass\ny = 0\n"
        tree = ast.parse(source)
        pattern_constant = tree.body[0].cases[0].pattern.value.operand
        assignment_constant = tree.body[1].value
        assignment_constant.lineno = pattern_constant.lineno
        assignment_constant.col_offset = pattern_constant.col_offset
        with caplog.at_level("DEBUG", logger="stake.mutator"):
            records = ASTWalker(source, tree, False).walk()
        assert [r.mutated for r in records] == ["1", "-1"]
        assert "Dropped invalid mutant" in caplog.text
        assert records[1].mutated_source.endswith("y = -1")

    @pytest.mark.parametrize("operator", ["@", "<<", ">>", "|", "&", "^"])
    def test_unsupported_binary_operators_unchanged(self, operator):
        assert _mutants_from_source(f"x = a {operator} b") == []


class TestRoundTripAndOrdering:
    @given(valid_python_source())
    @settings(max_examples=50, deadline=None)
    def test_roundtrips_and_record_filters(self, source):
        original = ast.parse(source)
        assert ast.dump(ast.parse(ast.unparse(original))) == ast.dump(original)
        records = _generate_from_string(source)
        assert records
        keys = [(r.operator, r.line_number, r.col_offset, r.mutated) for r in records]
        assert len(keys) == len(set(keys))
        for index, record in enumerate(records):
            assert record.original != record.mutated
            assert record.mutant_id == f"{record.operator}:{record.line_number}:{record.col_offset}:{index}"
            compile(ast.unparse(ast.parse(record.mutated_source)), "<roundtrip>", "exec")

    def test_depth_first_order_and_context(self):
        source = ("x = 0\nasync def outer():\n    def inner():\n"
                  "        return a + b\n    if flag:\n        return c < d\n"
                  "class C:\n    def method(self):\n        return e * f\n"
                  "z = 2\n")
        records = _mutants_from_source(source)
        assert [(r.operator, r.function_name, r.line_number, r.col_offset) for r in records] == [
            (OP_NUMERIC_TWEAK, "<module>", 1, 4),
            (OP_NUMERIC_TWEAK, "<module>", 1, 4),
            (OP_ARITHMETIC_SWAP, "inner", 4, 15),
            (OP_CONDITION_NEGATION, "outer", 5, 4),
            (OP_COMPARISON_FLIP, "outer", 6, 15),
            (OP_ARITHMETIC_SWAP, "method", 9, 15),
            (OP_NUMERIC_TWEAK, "<module>", 10, 4),
            (OP_NUMERIC_TWEAK, "<module>", 10, 4),
        ]

    @pytest.mark.parametrize("source", [
        "if flag:\n    pass", "while flag:\n    break", "assert flag",
        "x = a if flag else b", "if not flag:\n    pass",
        "while not flag:\n    break", "assert not flag", "x = a if not flag else b",
    ])
    def test_condition_changes_only_the_test(self, source):
        records = [r for r in _mutants_from_source(source) if r.operator == OP_CONDITION_NEGATION]
        assert len(records) == 1
        record = records[0]
        original = ast.parse(source)
        changed = ast.parse(record.mutated_source)
        _assert_single_operator_change(record.operator,
                                      _node_at_path(original, record.ast_path),
                                      _node_at_path(changed, record.ast_path))

    def test_arithmetic_mutants_have_distinct_behavior(self):
        records = _mutants_from_source("def f(a, b, c): return a + b + c")
        values = []
        for record in records:
            namespace = {}
            exec(record.mutated_source, namespace)
            values.append(namespace["f"](10, 3, 2))
        assert values == [11, 9]

    def test_rounded_float_can_have_one_meaningful_variant(self):
        records = _mutants_from_source("x = 9007199254740992.0")
        assert [r.mutated for r in records] == ["9007199254740991.0"]

    @pytest.mark.parametrize("source, values", [("x = -0", [-1, 1]), ("x = -0.0", [-1.0, 1.0])])
    def test_negative_zero_roundtrip(self, source, values):
        records = _mutants_from_source(source)
        actual = []
        for record in records:
            namespace = {}
            exec(record.mutated_source, namespace)
            actual.append(namespace["x"])
        assert actual == values
