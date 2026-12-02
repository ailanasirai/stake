# AI Test Generator — Design

## Overview

`stake/generator.py` is a single Python module, already implemented on
`origin/main`, with tests in `tests/test_generator.py`. Its entry point is
`generate_test(...)` with the flat eight-argument interface (see
requirements.md FR-1). This document describes the **actual**
implementation architecture, plus the two **approved but pending** additions
(HTTP-429 retry; `def test_` validation).

```
Runner
  │  module_name, function_name, function_source,
  │  existing_tests, original, mutated, line_number [, mock]
  ▼
generate_test(...)
  │
  ├─ 1. build_prompt(...) → str            (embeds all inputs)
  │
  ├─ 2. mock?  ── yes → extract_code(_mock_response(...)) → return
  │             (no network, no cache, no API key needed)
  │
  ├─ 3. load_dotenv(); read GEMINI_API_KEY
  │       └─ missing → GeneratorError (before any network call)
  ├─    read GEMINI_MODEL (default "gemini-2.5-flash")
  │
  ├─ 4. cache_path = .stake_cache/<sha256(model + "\n" + prompt)>.json
  │       └─ hit  → return cached {"code"} byte for byte
  │
  ├─ 5. _call_gemini(prompt, api_key, model) → raw response text
  │       [PENDING: on HTTP 429, bounded retry — see §Rate-limit retry]
  │
  ├─ 6. extract_code(raw) → code            (markdown fence stripping)
  │       [PENDING: validate ≥1 `def test_` — see §Test-function validation]
  │
  ├─ 7. mkdir .stake_cache; write {"code": code}
  │
  └─ 8. return code
```

Extraction (step 6) runs before the cache write (step 7), so a cache hit
returns exactly what the original call returned.

## Module layout

```
stake/
  generator.py          # entire module (implemented)
tests/
  test_generator.py     # 8 offline tests (implemented)
.stake_cache/           # created at runtime; gitignored; not committed
```

## Public surface (implemented)

- `generate_test(module_name, function_name, function_source,
  existing_tests, original, mutated, line_number, mock=None) -> str`
- `build_prompt(module_name, function_name, function_source,
  existing_tests, original, mutated, line_number) -> str`
- `extract_code(response_text) -> str`
- `load_dotenv(path=".env")`
- `GeneratorError(Exception)`

Internal: `_call_gemini(prompt, api_key, model)`, `_mock_response(
module_name, function_name)`, `_cache_path(key_text)`, module constants
`CACHE_DIR`, `DEFAULT_MODEL`, `API_URL`, `TIMEOUT`.

## Constants (implemented)

| Constant | Value |
|---|---|
| `CACHE_DIR` | `Path(".stake_cache")` |
| `DEFAULT_MODEL` | `"gemini-2.5-flash"` |
| `API_URL` | `"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"` |
| `TIMEOUT` | `60` (seconds) |

## Prompt (implemented, verbatim from generator.py)

```
You write pytest tests. Return ONLY one Python code block.
Module under test: `{module_name}` (import with `from {module_name} import {function_name}`).
Function source:
```python
{function_source}
```
Existing tests (they all still pass even when the bug below is planted):
```python
{existing_tests}
```
A bug was planted at line {line_number}: `{original}` was changed to `{mutated}`.
Write ONE new test function that PASSES on the original code and FAILS on the buggy code.
Rules:
- Call `{function_name}` directly and use a plain `assert` on its return value or raised error.
- Prefer boundary inputs (equal values, off-by-one, zero, negative).
- No randomness, no sleeping, no network, no file writes, no printing.
- Do not use `assert True`. Do not test anything except `{function_name}`.
```

The prompt rules are deliberately aligned with the Verifier's Rule 4
(`_asserts_about_target` in `stake/verifier.py`): the test must call the
target function by name and contain a real (non-constant) assertion. The
`function_source` given to the prompt is the **original** function source;
the mutation is described as a delta.

## Gemini REST call (implemented)

`_call_gemini` posts
`{"contents": [{"parts": [{"text": prompt}]}]}` to `API_URL` with the
`x-goog-api-key` header, 60-second timeout. Error mapping:

| Condition | Result |
|---|---|
| `HTTPError` | `GeneratorError("Gemini API error {code}")` |
| `URLError` / `TimeoutError` | `GeneratorError("Could not reach Gemini: {e}")` |
| Response missing `candidates[0].content.parts[0].text` | `GeneratorError("Gemini returned no usable text")` |
| `GEMINI_API_KEY` unset (real path) | `GeneratorError("GEMINI_API_KEY is not set (put it in .env, never in the repo)")` — raised **before** any network call |

## Rate-limit retry — APPROVED, PENDING

**Required change (not yet implemented):** HTTP 429 responses currently
fall into the generic `HTTPError` branch and raise immediately. The
addition must detect 429 specifically (before the generic error handler)
and retry the request after a bounded wait.

**Deliberately unspecified:** the retry count and the backoff duration.
These values are **not invented here**; they require a documented technical
decision (recorded as R-1 in requirements.md). Once decided, record the
values in this section, e.g. "retry N times, waiting W seconds between
attempts; after the final attempt raise
`GeneratorError`". The retry loop wraps only `_call_gemini`; the cache
write still happens only after a successful, extracted response.

## Test-function validation — APPROVED, PENDING

**Required change (not yet implemented):** `extract_code` currently strips
an optional markdown fence and returns the text; it does not check that a
test function exists. The addition: after extraction (and before the cache
write), verify the code contains at least one function definition whose
name starts with `test_` (a `def test_` definition). If none is present,
raise `GeneratorError` and cache nothing — a response with no test
function is not worth a cache entry.

**Open detail (small):** whether validation is a textual `def test_` check
or a full `ast.parse` syntax validation is an implementation choice to be
recorded when built; the requirement (FR-2.3) is only the presence of a
`def test_` function. A failure must never reach the cache.

## Cache (implemented)

- **Location:** `.stake_cache/` relative to the current working directory;
  created on first successful generation; gitignored (`.gitignore` ends with
  a `# Stake` section listing `.stake_cache/`).
- **Key:** `sha256(model + "\n" + prompt)` — the prompt embeds all eight
  inputs, so the key covers everything that determines the answer plus the
  model. No separate prompt-version tag is needed: template changes alter
  the prompt text and therefore the key.
- **Entry:** `{"code": "<extracted candidate text>"}` — code only; the raw
  response is not stored, the prompt is not stored, no metadata fields.
- **Hit:** read the entry's `"code"` and return it verbatim; no network
  call. Because extraction precedes the write, a hit is byte-for-byte
  identical to the original return.
- **Mock path:** bypasses the cache entirely.

## Mock mode (implemented)

`mock` is `True`/`False` or `None` (env `STAKE_MOCK == "1"`). The mock
response is **deliberately weak**:

```python
from {module_name} import {function_name}

def test_{function_name}_mock():
    assert {function_name} is not None
```

It references the function object but never calls it and asserts nothing
about behaviour, so the Verifier's Rule 4 rejects it
(`test_mock_test_is_rejected_by_verifier` in `tests/test_generator.py`
exercises this real rejection path through `stake.verifier.verify`). Mock
mode makes no network call and reads no API key. It must stay a *failing*
candidate; it exists to exercise Verifier rejection.

## Environment / .env (implemented)

`load_dotenv` reads `.env` if present, skipping comments and keyless
lines, using `os.environ.setdefault` — an already-exported variable wins.
No third-party dotenv package. `.env` is gitignored and never written.

## Runner integration (confirmed by the Tech Expert)

The Runner (Member 1, separate spec being aligned) is the sole caller
within the hunt pipeline of `generate_test` and `verify`:

1. Reads existing test files that import the target module; concatenates
   their contents into `existing_tests`.
2. Derives `module_name` from the target Python file; passes it to both
   Generator and Verifier.
3. Extracts `function_source` from the original module.
4. Passes mutation details from `MutantRecord` through the flat Generator
   arguments: `function_name`, `line_number`, `original`, `mutated`.
5. Calls the Verifier with:
   - `original_source` — complete original module source;
   - `mutant_source` — `MutantRecord.mutated_source`;
   - the generated test code;
   - `module_name`;
   - the target function information
   (`verify(original_source, mutant_source, test_code, module_name,
   target_function, timeout=20)`).

`MutantRecord` (from `stake/mutator.py`) supplies: `mutant_id`, `operator`,
`function_name`, `line_number`, `col_offset`, `original`, `mutated`,
`mutated_source`, `ast_path`. The Generator itself never touches
`MutantRecord`; only the Runner maps record fields to flat arguments.

## Existing test coverage (implemented; present in tests/test_generator.py)

| Test | Verifies |
|---|---|
| `test_prompt_contains_the_mutation_and_function` | prompt embeds function name, mutation delta, line number |
| `test_extract_code_from_fence` / `test_extract_code_without_fence` | fence extraction both ways |
| `test_mock_mode_makes_no_network_call` | mock path never calls `_call_gemini` |
| `test_mock_test_is_rejected_by_verifier` | mock candidate rejected by the real Verifier |
| `test_missing_key_raises` | missing `GEMINI_API_KEY` → `GeneratorError`, no network |
| `test_real_path_uses_cache` | second identical call: one API call, byte-identical result |
| `test_env_file_is_read` | `.env` supplies the key |

(These tests exist on `origin/main`; their passing status is not re-verified
by this document.)

## Boundaries with other modules

| Module | Relationship |
|---|---|
| `stake/mutator.py` | Produces `MutantRecord`s; the Runner (not the Generator) maps them to the flat arguments. |
| `stake/runner.py` (pending, Member 1) | Sole caller within the hunt pipeline of `generate_test` and `verify`; assembles `existing_tests`, `module_name`, `function_source`; writes `report.json`. The MCP server (see below) will call `generate_test` separately, outside the hunt pipeline. |
| `stake/verifier.py` | Consumes the returned code as `test_code` with full-module `original_source`/`mutant_source`. No import dependency between generator and verifier at module level. |
| `mcp_server/` (Member 2, later) | Will call `generate_test` via the same flat interface. |

## Unresolved technical decisions

| ID | Topic | Status |
|---|---|---|
| R-1 | 429 retry count and backoff duration (required by FR-3.5) | Needs a documented decision before implementation |
| R-2 | Error-message tone (brief's playful style vs current plain messages) | Open, styling only |
| R-3 | Validation depth for FR-2.3 (textual `def test_` check vs `ast.parse`) | To be recorded when implemented |
