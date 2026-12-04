# AI Test Generator — Implementation Tasks

**Status:** the Generator is implemented in `stake/generator.py` with
offline tests in `tests/test_generator.py`. Section A records the existing
work present on `origin/main`. Section B records the approved additions:
B1 and B2 are implemented and verified offline on `feature/backend-ai`
(not yet merged); B3 is pending. Section C records integration work owned
by others or scheduled later. Nothing pending is marked complete.

---

## A. Completed existing work (present on origin/main)

| # | Item | Evidence |
|---|---|---|
| A1 | Module scaffold: `generate_test`, `GeneratorError`, constants, stdlib `.env` loader | `stake/generator.py` on `origin/main` |
| A2 | Flat 8-argument interface (FR-1) | `generate_test` signature; `ARGS` in `tests/test_generator.py` |
| A3 | Prompt builder embedding all inputs, aligned with Verifier Rule 4 | `build_prompt`; `test_prompt_contains_the_mutation_and_function` |
| A4 | Markdown-fence extraction | `extract_code`; two extract tests |
| A5 | Gemini REST call (urllib, `gemini-2.5-flash` default, `GEMINI_MODEL` override, 60 s timeout, error mapping) | `_call_gemini` |
| A6 | On-disk cache: `.stake_cache/`, SHA-256 of `model + prompt`, code-only entries, hit = byte-identical, mock bypass | cache block; `test_real_path_uses_cache` |
| A7 | Mock mode (env/param), no network, deliberately weak candidate rejected by the real Verifier | `_mock_response`; two mock tests |
| A8 | Missing-key guard before any network call | `test_missing_key_raises` |
| A9 | `.env` reading with `setdefault` precedence | `load_dotenv`; `test_env_file_is_read` |
| A10 | Offline test suite (8 tests on `origin/main`) | `tests/test_generator.py` |

These are recorded as done **by presence on `origin/main` with tests**.
Re-running the suite from a clean clone is part of the fresh-clone test
(C2).

---

## B. Approved implementation work

### B1 — HTTP retry (429 and 5xx)  **[IMPLEMENTED, offline-verified]**

Decision R-1 is recorded in design.md §Rate-limit retry.

**Implemented behaviour:**
- `_call_gemini` retries only on HTTP 429 and HTTP 500–599.
- At most 3 retries after the initial request (4 requests in total).
- Waits before retries 1, 2 and 3 are 1 s, 2 s and 4 s
  (`RETRY_DELAYS = (1, 2, 4)`), through the module-level `_sleep`, which
  tests replace so they never wait.
- Other HTTP errors (for example 400, 401, 403, 404), `URLError` and
  `TimeoutError` are not retried and raise `GeneratorError` immediately
  with the existing messages. `HTTPError` is handled before `URLError`.
- When the last retry fails, `GeneratorError("Gemini API error {code}")`
  is raised.
- The cache write still happens only after a successful, extracted and
  validated response.

**Tests (offline; `urlopen` and `_sleep` mocked, in `tests/test_generator.py`):**
- 429 then success, and 5xx (500, 503, 599) then success → result
  returned after one retry.
- Retries exhausted → `GeneratorError`, 4 requests, sleeps exactly
  `[1, 2, 4]`.
- 400, 401, 403, 404 and the range edges 428, 499, 600 → no retry.
- `URLError` and `TimeoutError` → no retry.
- First-attempt success → no sleep.

**Done:** the retry tests pass in `tests/test_generator.py` (last recorded
run: 36 passed), and the decided values are recorded in design.md
§Rate-limit retry.

### B2 — Test-function validation  **[IMPLEMENTED, offline-verified]**

Decision R-3 is recorded in design.md §Test-function validation.

**Implemented behaviour:**
- `validate_test_code` uses `ast.parse`; there is no textual fallback.
- Code that is not valid Python raises `GeneratorError`.
- Valid code without a `def` or `async def` function whose name starts
  with `test_` raises `GeneratorError`. A `def test_` inside a comment or
  string does not count.
- Validation runs after `extract_code` and before the cache write, so a
  rejected response is never cached.
- Cache hits are validated too: an invalid cached entry is ignored, the
  code is regenerated, validated and written over the old entry. Valid
  entries are returned unchanged. Mock mode is unchanged.

**Tests (offline, in `tests/test_generator.py`):**
- Valid `def test_example():` and `async def test_...` → accepted.
- No test function, or an unrelated function only → `GeneratorError`.
- Invalid syntax containing `def test_example(` → `GeneratorError`.
- `def test_` in a comment or a string → `GeneratorError`.
- Response without a test function → `GeneratorError`, no cache file
  written; fenced response with a test function → returned.
- Invalid cached entry → regenerated and overwritten; if regeneration is
  also invalid → `GeneratorError`.

**Done:** the validation tests pass (last recorded run: 36 passed); no
response without a test function is cached or returned.

### B3 — Smoke run on three target functions  **[PENDING]**

Run the real (non-mock) path, with a valid `GEMINI_API_KEY`, on three
weakly tested target functions from the sample libraries in
`experiments/`. Inputs are assembled by hand per the Runner contract
(FR-8.3): `existing_tests` = the relevant upstream test files,
`function_source` from the original module, `module_name` per library.

**Target selection (confirmed):**
- `safe_power` (simpleeval 1.0.8) and `asciify` (boltons 26.2.0), from the
  original selection.
- The original more-itertools target, `outer_product` (11.2.1), produces
  0 mutants with Stake's four operators and cannot change a mutation
  score. Aila approved `matmul` (more-itertools 11.2.1, `recipes.py`) as
  its replacement; it yields 2 mutants. The `m2[1]` mutant raises
  `IndexError` on a one-row matrix, which is a crash, so it cannot be a
  verified kill (per Aila). See `experiments/README.md`.

**Blocked by:** an available API key (live validation is owned by Aila).
No real Gemini request has been made for B3.

**Done when:** three candidates returned and cached; a re-run is a cache
hit; mock-mode rejection demonstrated once.

---

## C. Pending integration work (other owners)

### C1 — Runner (Member 1, separate spec being aligned)

Confirmed responsibilities (FR-8.3 / design.md §Runner integration):
assemble `existing_tests`, derive and pass `module_name`, extract
`function_source`, map `MutantRecord` fields to the flat arguments, call
`verify` with full `original_source` and `MutantRecord.mutated_source`,
write `report.json`. The Generator's flat interface is fixed; the Runner
conforms to it, not the reverse.

### C2 — Fresh-clone test (Member 2, later)

Install from a clean clone, run the offline suite (no key), run the mock
path end-to-end including Verifier rejection, and one real-path cache-hit
demonstration.

### C3 — MCP server (Member 2, separate spec, after this one)

Calls `generate_test` via the same flat interface.

---

## Removed from this task list (by confirmed decision)

- Prompt-size guard task (200-line threshold) — requirement removed
  everywhere.
- Tasks for the dictionary-based interface, AST source-extraction seam,
  SDK-based API call, dual-format cache entries, and the
  `experiments/gemini_cache/` location — all superseded by the
  implemented design recorded in A1–A10.

---

## Order of execution

1. B1 and B2 — implemented and verified offline (R-1 and R-3 recorded).
2. B3 — after the more-itertools target is confirmed and an API key is
   available.
3. C1 — in parallel (Member 1, independent of B3).
4. C2 — after C1 (Member 2).
5. C3 — last (Member 2).
