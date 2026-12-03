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
- [ ] 11. Integration test against the real CLI on `feature/backend-ai`. The test is written and passes against an export of `origin/main`. It is skipped on this branch because `stake/cli.py` and `tests/fixtures/` are not here yet (Member 1, PR #2). Mark complete after the CLI is merged and the test runs here.
- [ ] 12. Windows Job Object (optional hardening for descendants whose parent exited)

## Verification

See the completion report of the hardening pass for commands and counts. Item 11 stays open until the integration test passes on this branch.