# Implementation Plan: MCP Server

Status is recorded only where verification evidence exists (see "Verification" below).

- [x] 1. Package and tool registration (`mcp_server/__init__.py`, `__main__.py`, `server.py`); tool `hunt` with schema
- [x] 2. Input validation: path, root, tests, timeout, attempts, allowed roots
- [x] 3. CLI invocation with argument list, per-call temp directory, absolute `--output`
- [x] 4. Report handling: exit code 1 with report, missing, malformed, non-object, oversized
- [x] 5. Allowlisted child environment; API key only for non-mock runs
- [x] 6. Sanitized errors: no raw stdout/stderr, redaction, type-name-only internal errors
- [x] 7. Overall timeout and process-tree kill (Windows `taskkill /T /F`, POSIX process group), cleanup verified by tests
- [x] 8. `pyproject.toml`: `mcp` optional dependency and `mcp_server` package discovery
- [x] 9. Documentation: `mcp_server/README.md` and this spec
- [x] 10. Mocked unit tests, fake-CLI process tests, stdio protocol tests
- [x] 11. Integration test against the real CLI. Originally skipped on `feature/backend-ai` because `stake/cli.py` and `tests/fixtures/` were not there yet. On `michael/backend-integration` (feature/backend-ai merged with main) the skip condition is false and `test_real_cli_integration` runs and passes in clean `.[test,mcp]` virtual environments on Python 3.10, 3.11, 3.12, 3.13, 3.14 and 3.15 (Windows). A separate real stdio MCP client session against the installed CLI also returned the CLI report unchanged.
- [ ] 12. Windows Job Object (optional hardening for descendants whose parent exited)

## Verification

See the completion report of the hardening pass for commands and counts. Item 11 is complete: the integration test runs and passes on the integration branch. Item 12 remains optional and open.