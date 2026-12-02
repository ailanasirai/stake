# AI Test Generator — Implementation Tasks

**Status after reconciliation:** the Generator is implemented on
`origin/main` (`stake/generator.py`) with offline tests
(`tests/test_generator.py`). This task list now separates **completed
existing work** (verified present on `origin/main`; passing status not
re-verified here) from **pending work** (approved additions and remaining
integration steps). Nothing pending is marked complete.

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
| A10 | Offline test suite (8 tests) | `tests/test_generator.py` |

These are recorded as done **by presence on `origin/main` with tests**;
re-running the suite to confirm green is part of the fresh-clone test
(C2), not of this reconciliation.

---

## B. Pending implementation work (approved, not started)

### B1 — HTTP 429 rate-limit retry  **[APPROVED, PENDING]**

**Depends on:** R-1 (retry count and backoff duration — documented
technical decision required from Aila / Tech Expert before coding).

**Deliverables:**
- Detect 429 in `_call_gemini` before the generic `HTTPError` handler.
- Retry per the decided bounds; raise `GeneratorError` after the final
  failed attempt.
- The cache write still happens only after a successful, extracted
  response.
- Tests (offline, mocked `_call_gemini`):
  - 429 then success → result returned, retry observed.
  - 429 then 429 → `GeneratorError`.
  - non-429 HTTPError → immediate `GeneratorError`, no retry.
  - one test asserting the wait duration (mocked `time.sleep`).

**Done when:** `pytest tests/test_generator.py` includes and passes the
retry tests, with the decided values recorded in design.md §Rate-limit
retry.

### B2 — Test-function validation  **[APPROVED, PENDING]**

**Depends on:** R-3 (textual `def test_` check vs `ast.parse` — record the
choice when implementing; the requirement is only presence of a `def
test_` function).

**Deliverables:**
- After `extract_code`, before the cache write: verify at least one
  function definition whose name starts with `test_`.
- On failure: raise `GeneratorError`; cache nothing.
- Tests (offline):
  - Fence-less prose response → `GeneratorError`, no cache file written.
  - Response with a valid `def test_` → returned and cached.
  - Cache-hit path unchanged.

**Done when:** the validation tests pass; no response without a test
function is ever cached or returned.

### B3 — Smoke run on the three approved target functions  **[PENDING]**

Run the real (non-mock) path, with a valid `GEMINI_API_KEY`, on the three
approved weakly-tested targets: `safe_power` (simpleeval 1.0.8),
`outer_product` (more-itertools 11.2.1), `asciify` (boltons 26.2.0) —
all three explicitly approved by Aila in the team discussion; no further
approval is required for this selection.
Inputs assembled by hand per the Runner contract (FR-8.3):
`existing_tests` = the audited relevant test files, `function_source`
from the original module, `module_name` per library.

**Done when:** three candidates returned and cached; a re-run is a cache
hit; mock-mode rejection demonstrated once. Requires B1/B2 first so a
429 or a bad response cannot silently pass.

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

1. R-1 decision (Aila / Tech Expert) — blocking for B1.
2. B2 (no blocking decision beyond R-3's implementation choice).
3. B1 once R-1 is recorded.
4. B3 after B1 + B2.
5. C1 in parallel (Member 1); C2 after C1; C3 last.
