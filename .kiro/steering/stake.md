# Stake project rules

## What Stake is
Stake plants small bugs (mutants) in Python code, runs the existing pytest suite, and asks an LLM to write tests for the mutants that survive. A generated test is kept only if it passes on the original code, fails on the mutant with an assertion error, is stable over 3 runs, and actually asserts about the target function.

## Code rules
- Python 3.10+, pytest and hypothesis for tests.
- Never write API keys in the repo. Read GEMINI_API_KEY from .env only.
- Every generator call must support a mock mode so tests run without the API.
- Never modify the user's source files. Always work on a temp copy.
- The output contract is report.json (id, function, line, operator, original, mutated, status).

## Test-writing rules for generated tests
- Test one behavior per test, with a clear name.
- Assert on return values or raised errors, not on printed output.
- Cover boundaries (>= vs >, off-by-one) because most surviving mutants live there.
- Reject any test that passes on the mutant.
