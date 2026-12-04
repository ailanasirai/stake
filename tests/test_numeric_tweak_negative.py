"""Regression: numeric_tweak must emit negative results the way Python's parser does.

A tweak such as 0 -> -1 used to be stored as a bare negative ast.Constant. ast.unparse
does not parenthesize that, so `0 ** 2` became `-1 ** 2` (= -(1 ** 2) = -1) instead of
`(-1) ** 2` (= 1), and `0 .bit_length()` became `-1 .bit_length()`. The mutant was
valid Python but not the mutation that was reported.

Comparisons are made on AST structure, not on evaluated values, so a coincidence such
as 0 == False cannot hide a wrong tree.
"""
import ast
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from stake.mutator import OP_NUMERIC_TWEAK, generate_mutants


def _tweaks(source: str):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "m.py"
        path.write_text(source, encoding="utf-8")
        return [r for r in generate_mutants(path) if r.operator == OP_NUMERIC_TWEAK]


def _dump(source: str) -> str:
    return ast.dump(ast.parse(source))


@pytest.mark.parametrize(
    "expr, negative_text",
    [
        ("0 ** 2", "(-1) ** 2"),
        ("0.5 ** 2", "(-0.5) ** 2"),
        ("0 .bit_length()", "(-1).bit_length()"),
        ("0.5 .is_integer()", "(-0.5).is_integer()"),
        ("2 ** 0", "2 ** -1"),
        ("-0 ** 2", "-(-1) ** 2"),
    ],
)
def test_negative_tweak_keeps_intended_structure(expr, negative_text):
    mutants = [r for r in _tweaks(f"x = {expr}\n") if r.mutated.startswith("-")]
    assert mutants, "expected a tweak that produces a negative value"
    for r in mutants:
        assert _dump(r.mutated_source) == _dump(f"x = {negative_text}\n")


def test_reported_mutated_text_is_unchanged():
    values = {r.mutated for r in _tweaks("x = 0 ** 2\n")}
    assert "-1" in values and "1" in values


def test_ordinary_negative_literal_is_still_tweaked_inside_the_unary_op():
    values = {r.mutated for r in _tweaks("x = -3\n")}
    assert values == {"4", "2"}
    sources = {r.mutated_source.strip() for r in _tweaks("x = -3\n")}
    assert sources == {"x = -4", "x = -2"}


def test_positive_results_are_unaffected():
    mutants = _tweaks("x = 5 ** n\n")
    assert len(mutants) == 2
    assert {_dump(r.mutated_source) for r in mutants} == {_dump("x = 6 ** n\n"), _dump("x = 4 ** n\n")}


# Each template holds exactly one numeric literal; the other operands are names, so every
# numeric_tweak mutant of the source belongs to {lit}.
_TEMPLATES = [
    "x = {lit} ** n",
    "x = b ** {lit}",
    "x = {lit} .real",
    "x = -{lit} ** n",
    "x = seq[{lit}:]",
]
_LITERALS = [0, 1, 2, 5, 0.0, 0.5, 1.5, 2.25]


@settings(max_examples=60, deadline=None)
@given(st.sampled_from(_TEMPLATES), st.sampled_from(_LITERALS))
def test_every_tweak_matches_textual_substitution(template, literal):
    """Property: replacing the literal with the tweaked value in parentheses gives the same tree."""
    source = template.format(lit=repr(literal)) + "\n"
    for r in _tweaks(source):
        value = ast.literal_eval(r.mutated)
        expected = template.format(lit=f"({value!r})") + "\n"
        assert _dump(r.mutated_source) == _dump(expected), (source, r.mutated_source)
