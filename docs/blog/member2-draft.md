# Making an AI test generator fail safely, and giving Kiro a way to call Stake

*Draft for review. Not published. Status labels: **Implemented and tested** (automated tests ran and passed), **Implemented, partly verified** (works, but one part has not run in the intended setting), **Pending** (not done).*

Stake plants small bugs in Python code, checks whether the existing tests notice, and keeps only AI-written tests that a verifier accepts. My part was the glue around the AI call and the way Kiro reaches the tool: a safer test generator, a Model Context Protocol (MCP) server, and real libraries to try it on.

## 1. Retrying rate limits — implemented and tested

Stake asks Gemini for one candidate test per surviving mutant, so it sends many requests in a row. Rate limits (HTTP 429) and transient server errors (5xx) are expected.

`_call_gemini` retries exactly those cases, 429 and 500–599, waiting 1, 2 and 4 seconds. That means at most four requests per call. Anything else fails at once: 400, 401, 403 and 404 mean a bad request or key, which retrying cannot fix, and network errors are not retried either. The tests replace both the HTTP call and the sleep function, so they run in milliseconds and check the status ranges, the delays and the request count.

Limit: no real Gemini request has been made. The retry logic has only been checked against simulated responses.

## 2. Validating generated tests with the AST — implemented and tested

Models sometimes answer with prose, a code fragment, or code that only mentions `def test_` in a comment. `validate_test_code` parses the answer with Python's `ast` module and requires a real function whose name starts with `test` (async functions count). Text inside comments or strings does not count, invalid syntax is rejected, and there is no text-search fallback.

The same check runs on cached answers. A cache entry that is corrupt or fails validation is ignored and regenerated instead of returned. The Generator test file has 44 passing tests, most of them covering retry, validation and cache handling. Verification was offline only.

## 3. The MCP tool `hunt(path)` — implemented; real-CLI result only on an export of `main`

Kiro can call one tool, `hunt`. It runs `python -m stake.cli hunt <file>` and returns the CLI's `report.json` unchanged. Choices that shaped it:

- **No new report format.** The server parses the CLI's report and returns it. It never adds fields and never invents a report when the CLI fails.
- **Isolation.** Each call writes its report into its own temporary directory, which is deleted afterwards, so concurrent calls cannot collide.
- **Input checks.** Only an existing `.py` file inside an allowed root is accepted. Paths are resolved first, so `..` tricks fail.
- **Secrets.** The CLI receives an allowlisted environment instead of a copy of the parent's. The API key is passed only for non-mock runs. Errors contain one redacted diagnostic line, never raw stdout or stderr.
- **Timeouts.** The whole run has a time limit. On timeout the CLI and all its child processes are killed (`taskkill /T /F` on Windows), and a test confirms that every process in a three-level tree is gone.
- **Exit code 1.** The CLI exits with 1 when some mutants stay unresolved but still writes a valid report. The tool returns that report.

Evidence: 45 tests pass on the feature branch and one is skipped. Against an export of `origin/main`, which contains the CLI, 46 pass. That run executes the real CLI on `tests/fixtures/calc.py` with `STAKE_MOCK=1` and compares the tool's result with the report the CLI writes directly.

What this does not show:

- On the feature branch the real-CLI test is skipped, because the CLI is not on that branch yet.
- `hunt` runs the target file and the project's tests. It is code execution, so use it only on trusted code. Allowed roots and the environment allowlist reduce the exposure. They cannot stop code that reads its own files or network.
- The Windows process-tree kill is tested. The POSIX equivalent (killing a process group) is written but has not been run, because development was on Windows.
- On the development machine pytest lives only in the user site-packages, which Stake's runner does not see, so the real run used a virtual environment with pytest.

## 4. Sample libraries — implemented and tested, Stake runs pending

Three small open-source libraries (simpleeval, boltons, more-itertools) are vendored unmodified, with their licences and upstream tests, under `experiments/`. A 19-test file checks that the files exist, the target functions import and behave, the upstream tests pass, and Stake's mutator and verifier work on the targets: `safe_power` gives four mutants and `asciify` one.

One target is a known problem. `outer_product` contains none of the code patterns Stake's four mutation operators change, so it yields zero mutants and cannot show a score change. A replacement needs the team lead's decision, so it is unchanged here.

## 5. Not done yet

- A real (non-mock) Gemini request has not been performed, and the three-function smoke run depends on one. It needs an API key.
- The mutation-score improvement on real libraries has not been measured. The project README sets a gate of +20 points, and no result exists against it.
- The real-CLI MCP test passing on the feature branch, which needs the CLI merged into it.
- The fresh-clone test is not complete. A clone of the feature branch still has two failing Verifier tests and lacks the CLI (see `docs/fresh-clone-test.md`).

## Conclusion

The generator now survives rate limits and rejects malformed answers before they reach the verifier, and Kiro has a single tool to run Stake and read its report. The offline pieces are tested. The pieces that need the real CLI on the branch, a Gemini key, or a non-Windows machine are still open, and they are listed above rather than assumed to work.
