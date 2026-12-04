"""Checks for the vendored sample libraries in experiments/.

Each library is exercised in a subprocess started in its own directory, because the
upstream test folders cannot share one pytest session with Stake's `tests` package.
"""
import ast
import functools
import os
import subprocess
import sys
from pathlib import Path

import pytest

from stake.generator import generate_test
from stake.mutator import generate_mutants
from stake.verifier import verify

ROOT = Path(__file__).resolve().parent.parent
EXPERIMENTS = ROOT / "experiments"

# directory, module file (relative to the directory), license file, target function
LIBS = {
    "simpleeval": ("simpleeval.py", "LICENCE", "safe_power"),
    "more_itertools": ("more_itertools/recipes.py", "LICENSE", "matmul"),
    "boltons": ("boltons/strutils.py", "LICENSE", "asciify"),
}
UPSTREAM_TESTS = {
    "simpleeval": [],
    "more_itertools": ["tests/test_recipes.py", "-k", "MatMulTests"],
    "boltons": [],
}


def _run_in(lib: str, args: list[str], timeout: int = 300):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        [sys.executable, *args],
        cwd=EXPERIMENTS / lib, env=env, capture_output=True, text=True, timeout=timeout,
    )


# --- structure -------------------------------------------------------------

def test_readme_documents_every_library():
    readme = (EXPERIMENTS / "README.md").read_text(encoding="utf-8")
    for lib, (_, _, func) in LIBS.items():
        assert f"`{lib}/`" in readme and f"`{func}`" in readme
    for version in ("1.0.8", "11.2.1", "26.2.0"):
        assert version in readme


@pytest.mark.parametrize("lib", LIBS)
def test_library_files_exist(lib):
    module, license_file, _ = LIBS[lib]
    base = EXPERIMENTS / lib
    assert (base / module).is_file()
    assert (base / license_file).read_text(encoding="utf-8").strip()
    assert any((base / "tests").glob("test_*.py"))


@pytest.mark.parametrize("lib", LIBS)
def test_target_function_is_defined(lib):
    module, _, func = LIBS[lib]
    tree = ast.parse((EXPERIMENTS / lib / module).read_text(encoding="utf-8"))
    names = [n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]
    assert func in names


def test_no_cache_or_secret_files_were_vendored():
    bad = [p for p in EXPERIMENTS.rglob("*")
           if p.name == "__pycache__" or p.suffix in (".pyc", ".env", ".key", ".pem")
           or p.name.startswith(".env")]
    assert bad == []


# --- the libraries work from this checkout ---------------------------------

def test_target_functions_import_and_behave():
    checks = {
        "simpleeval": (
            "from simpleeval import safe_power, NumberTooHigh, MAX_POWER\n"
            "assert safe_power(2, 10) == 1024\n"
            "try:\n    safe_power(MAX_POWER + 1, 2)\nexcept NumberTooHigh:\n    pass\n"
            "else:\n    raise SystemExit('no error')\n"
        ),
        "more_itertools": (
            "from more_itertools import matmul\n"
            "assert list(matmul([(7, 5), (3, 5)], [(2, 5), (7, 9)])) == [(49, 80), (41, 60)]\n"
        ),
        "boltons": (
            "from boltons.strutils import asciify\n"
            "assert asciify('Beyonc\\u00e9') == b'Beyonce'\n"
            "assert asciify('a\\u4e2db', ignore=True) == b'ab'\n"
        ),
    }
    for lib, code in checks.items():
        result = _run_in(lib, ["-c", code])
        assert result.returncode == 0, (lib, result.stderr[-500:])


def test_target_functions_raise_on_bad_input():
    # error cases: bad input must raise, not return garbage
    code = (
        "from simpleeval import safe_power, NumberTooHigh, MAX_POWER\n"
        "try:\n    safe_power(2, MAX_POWER + 1)\nexcept NumberTooHigh:\n    pass\n"
        "else:\n    raise SystemExit('exponent not limited')\n"
    )
    assert _run_in("simpleeval", ["-c", code]).returncode == 0
    result = _run_in("boltons", ["-c", "from boltons.strutils import asciify\nasciify(123)\n"])
    assert result.returncode != 0 and "AttributeError" in result.stderr


@pytest.mark.parametrize("lib", LIBS)
def test_upstream_tests_pass(lib):
    result = _run_in(lib, ["-m", "pytest", "-q", "-p", "no:cacheprovider", *UPSTREAM_TESTS[lib]])
    assert result.returncode == 0, result.stdout[-800:]
    assert " passed" in result.stdout and "failed" not in result.stdout


# --- Stake integration ------------------------------------------------------

@functools.lru_cache(maxsize=None)
def _mutants_for(lib, func):
    # function_name restricts mutation to the target function. Mutating a whole module takes
    # tens of seconds (strutils.py) to minutes (more.py); the filtered run takes well under a second.
    module, _, _ = LIBS[lib]
    return generate_mutants(EXPERIMENTS / lib / module, function_name=func)


def test_mutator_finds_mutants_in_safe_power():
    ops = {m.operator for m in _mutants_for("simpleeval", "safe_power")}
    assert {"arithmetic_swap", "comparison_flip", "condition_negation"} <= ops


def test_mutator_finds_mutant_in_asciify():
    mutants = _mutants_for("boltons", "asciify")
    assert [m.operator for m in mutants] == ["condition_negation"]


def test_outer_product_has_no_mutants_for_stake_operators(tmp_path):
    # Why outer_product was replaced by matmul (see experiments/README.md). Checked on the
    # function's own source, because mutating all of more.py takes minutes.
    source = (EXPERIMENTS / "more_itertools/more_itertools/more.py").read_text(encoding="utf-8")
    func = next(n for n in ast.parse(source).body
                if isinstance(n, ast.FunctionDef) and n.name == "outer_product")
    snippet = tmp_path / "outer_snippet.py"
    snippet.write_text(ast.get_source_segment(source, func) + "\n", encoding="utf-8")
    assert generate_mutants(snippet) == []


def _verify_case(lib, func, operator, original_text, strong_test):
    module, _, _ = LIBS[lib]
    mod_path = EXPERIMENTS / lib / module
    original_source = mod_path.read_text(encoding="utf-8")
    mutant = next(m for m in _mutants_for(lib, func)
                  if m.operator == operator and m.original == original_text)
    module_name = mod_path.stem
    accepted = verify(original_source, mutant.mutated_source, strong_test, module_name, func)
    weak = generate_test(
        module_name, func, "", "", mutant.original, mutant.mutated, mutant.line_number, mock=True,
    )
    rejected = verify(original_source, mutant.mutated_source, weak, module_name, func)
    return accepted, rejected


def test_verifier_accepts_killing_test_and_rejects_mock_for_safe_power():
    strong = (
        "from simpleeval import safe_power\n\n"
        "def test_safe_power_is_a_power_not_a_product():\n"
        "    assert safe_power(2, 3) == 8\n"
    )
    accepted, rejected = _verify_case("simpleeval", "safe_power", "arithmetic_swap", "a ** b", strong)
    assert accepted.accepted, accepted.reason
    assert not rejected.accepted


def test_verifier_accepts_killing_test_and_rejects_mock_for_asciify():
    strong = (
        "from strutils import asciify\n\n"
        "def test_asciify_ignore_drops_unmappable_characters():\n"
        "    assert asciify('a\\u4e2db', ignore=True) == b'ab'\n"
    )
    original = "if ignore:\n    mode = 'ignore'"
    accepted, rejected = _verify_case("boltons", "asciify", "condition_negation", original, strong)
    assert accepted.accepted, accepted.reason
    assert not rejected.accepted


def test_verifier_rejects_test_that_passes_on_the_asciify_mutant():
    mod_path = EXPERIMENTS / "boltons/boltons/strutils.py"
    mutant = _mutants_for("boltons", "asciify")[0]
    passes_on_mutant = (
        "from strutils import asciify\n\n"
        "def test_plain_ascii():\n"
        "    assert asciify('abc') == b'abc'\n"
    )
    result = verify(mod_path.read_text(encoding="utf-8"), mutant.mutated_source,
                    passes_on_mutant, "strutils", "asciify")
    assert not result.accepted and "buggy" in result.reason


# --- matmul (replaced outer_product; approved by Aila) ----------------------

MATMUL_PATH = EXPERIMENTS / "more_itertools/more_itertools/recipes.py"


def _matmul_mutant(mutated_text):
    return next(m for m in _mutants_for("more_itertools", "matmul") if m.mutated == mutated_text)


def test_matmul_has_exactly_two_mutants_in_matmul_only():
    mutants = _mutants_for("more_itertools", "matmul")
    assert len(mutants) == 2
    assert {m.function_name for m in mutants} == {"matmul"}
    assert {m.operator for m in mutants} == {"numeric_tweak"}
    assert sorted(m.mutated for m in mutants) == ["-1", "1"]
    assert {m.original for m in mutants} == {"0"}
    source = MATMUL_PATH.read_text(encoding="utf-8")
    func = next(n for n in ast.parse(source).body
                if isinstance(n, ast.FunctionDef) and n.name == "matmul")
    assert all(func.lineno <= m.line_number <= func.end_lineno for m in mutants)
    for m in mutants:
        assert "len(m2[" + m.mutated + "])" in m.mutated_source  # the one planted change
        assert "len(m2[0])" not in m.mutated_source
        compile(m.mutated_source, "<mutant>", "exec")  # complete, valid module


def test_matmul_filter_does_not_mutate_neighbouring_functions():
    # consume() is in the same file and has mutants of its own. None may leak into the
    # matmul result, and matmul mutants must not appear in the consume result.
    matmul_ids = {m.mutant_id for m in _mutants_for("more_itertools", "matmul")}
    other = generate_mutants(MATMUL_PATH, function_name="consume")
    assert other and {m.function_name for m in other} == {"consume"}
    assert matmul_ids.isdisjoint({m.mutant_id for m in other})


_MATMUL_SQUARE = (
    "from recipes import matmul\n\n"
    "def test_matmul_square():\n"
    "    assert list(matmul([(7, 5), (3, 5)], [(2, 5), (7, 9)])) == [(49, 80), (41, 60)]\n"
)
_MATMUL_ONE_ROW = (
    "from recipes import matmul\n\n"
    "def test_matmul_single_row():\n"
    "    assert list(matmul([(2,)], [(3,)])) == [(6,)]\n"
)


def _verify_matmul(mutated_text, candidate):
    mutant = _matmul_mutant(mutated_text)
    return verify(MATMUL_PATH.read_text(encoding="utf-8"), mutant.mutated_source, candidate, "recipes", "matmul")


def test_matmul_indexerror_mutant_cannot_be_a_verified_kill():
    """Aila's instruction: the m2[1] mutant raises IndexError on a one-row matrix.

    That is a crash, not a failed assertion, so the Verifier must reject the candidate
    that exposes it. (For valid rectangular matrices both mutants are indistinguishable.)
    """
    with pytest.raises(IndexError):
        ns = {}
        exec(_matmul_mutant("1").mutated_source, ns)
        list(ns["matmul"]([(2,)], [(3,)]))
    result = _verify_matmul("1", _MATMUL_ONE_ROW)
    assert not result.accepted
    assert "clean assertion failure" in result.reason


def test_matmul_natural_candidates_do_not_kill_either_mutant():
    # On a valid matrix every row has the same length, so m2[1] and m2[-1] behave like m2[0].
    for mutated in ("1", "-1"):
        result = _verify_matmul(mutated, _MATMUL_SQUARE)
        assert not result.accepted and "buggy" in result.reason, (mutated, result.reason)


def test_matmul_mock_generator_candidate_is_rejected():
    mutant = _matmul_mutant("-1")
    weak = generate_test("recipes", "matmul", "", "", mutant.original, mutant.mutated,
                         mutant.line_number, mock=True)
    result = verify(MATMUL_PATH.read_text(encoding="utf-8"), mutant.mutated_source, weak, "recipes", "matmul")
    assert not result.accepted
