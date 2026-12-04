# Sample libraries

Three small open-source Python libraries, used as real targets for Stake. Each one
ships with its own upstream test suite, and each has one function that its tests
barely exercise. These copies are for experiments only. They are not part of the
`stake` package and are never edited.

Disclosure (hackathon rule: every library we use is disclosed): the code below was
written by its upstream authors, not by us. It was downloaded unmodified from the
PyPI source distributions and keeps its original license file.

| Directory | Library | Version | License | Target function | Upstream tests kept |
|---|---|---|---|---|---|
| `simpleeval/` | [simpleeval](https://pypi.org/project/simpleeval/) | 1.0.8 | MIT (`LICENCE`) | `safe_power` in `simpleeval.py` | all of `tests/` |
| `more_itertools/` | [more-itertools](https://pypi.org/project/more-itertools/) | 11.2.1 | MIT (`LICENSE`) | `matmul` in `more_itertools/recipes.py` | `tests/test_recipes.py`, `tests/test_more.py` |
| `boltons/` | [boltons](https://pypi.org/project/boltons/) | 26.2.0 | BSD (`LICENSE`) | `asciify` in `boltons/strutils.py` | `tests/test_strutils.py` |

The three targets were approved by Aila (see
`.kiro/specs/ai-test-generator/tasks.md`, item B3). Aila later approved
replacing the original more-itertools target, `outer_product`, with `matmul`
(see "Known limits" below).

## What was trimmed

Only what the target and its tests need was copied:

- `more_itertools/`: the three `.py` files of the package, `tests/test_more.py` and
  `tests/test_recipes.py` (added with the `matmul` replacement; it holds `MatMulTests`).
  Type stubs (`.pyi`), `py.typed` and docs were left out. The upstream (empty)
  `tests/__init__.py` was also left out, as in Bilal's original copy; the tests run without it.
  `matmul` needs no extra source: it uses `batched` and `transpose` from `recipes.py`
  and `math.sumprod` (`dotproduct` before Python 3.12), all already vendored.
- `boltons/`: `__init__.py` and `strutils.py` (it imports only the standard
  library) and `tests/test_strutils.py`. The other boltons modules were left out.
- `simpleeval/`: the module and its whole test folder.

## Running each library's own tests

Each library must be run on its own, from its own directory, because the three
test folders would otherwise collide with Stake's `tests` package. A bare
`pytest` at the repo root runs only Stake's tests (`testpaths` in `pyproject.toml`).

```
cd experiments/simpleeval      && python -m pytest -q -p no:cacheprovider
cd experiments/boltons         && python -m pytest -q -p no:cacheprovider
cd experiments/more_itertools  && python -m pytest -q -p no:cacheprovider
```

Results on Python 3.14.7 / pytest 9.2.0 (Windows): simpleeval 160 passed,
boltons (`test_strutils.py`) 27 passed, more_itertools (`test_more.py`) 620 passed.
more_itertools `tests/test_recipes.py` (Python 3.12.16, Windows): 145 passed,
including the 2 `MatMulTests`.
more-itertools 11.2.1 needs Python 3.11 or newer.

`tests/test_sample_libraries.py` in the Stake test suite checks this layout, runs
the relevant upstream tests, and runs the Stake mutator and verifier on the targets.

## Known limits (measured, not guessed)

- `outer_product` contains none of the nodes Stake's four operators change
  (comparison, arithmetic, numeric literal, boolean condition), so the mutator
  produces **0 mutants** for it and it cannot show a before/after score. Aila
  approved replacing it with `matmul` (`more_itertools/recipes.py`).
- `matmul` yields exactly **2 mutants**, both `numeric_tweak` on the `0` in
  `n = len(m2[0])`: `m2[1]` and `m2[-1]`. For a valid matrix every row of `m2` has
  the same length, so neither mutant changes the result, and ordinary candidate
  tests pass on both.
- Per Aila's instruction, the `m2[1]` mutant **cannot qualify as a verified kill**.
  On a one-row matrix it raises `IndexError`, which is a crash, not a clean
  assertion failure, so the Verifier rejects any candidate that only exposes it.
  `tests/test_sample_libraries.py` checks this against the real Verifier.
- `generate_mutants` on the whole of `more_itertools/more.py` (about 5,000 lines,
  1,512 mutants) took about 8 minutes on the development machine.
- `safe_power` yields 4 mutants and `asciify` yields 1. Use `stake hunt ... --function NAME`
  (or `generate_mutants(..., function_name=NAME)`) to mutate only the target: it takes
  well under a second, against minutes for the whole of `more.py`.
