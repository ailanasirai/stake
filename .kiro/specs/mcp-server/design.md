# Design Document

## Overview

`mcp_server/server.py` uses the official `mcp` Python SDK 2.3.0 (`mcp.server.mcpserver.MCPServer`, the 2.x name of FastMCP). `hunt` is an async tool that runs the blocking `run_hunt` in a worker thread (`asyncio.to_thread`), so concurrent calls proceed in parallel. `python -m mcp_server` calls `mcp.run("stdio")`.

## Flow of `run_hunt`

1. `_validate_target`, `_validate_options`, `_validate_root`: resolve paths, check allowed roots. Failures raise `HuntError` (a `ToolError` subclass, so the SDK sends its message to the client).
2. Create `tempfile.TemporaryDirectory("stake-mcp-")`. The report path is `<tmp>/report.json`.
3. `_cli_command` builds `[python, -m, stake.cli, hunt, target, (--root) (--tests) (--timeout) (--attempts), --output, report]`. The working directory is the Stake repository root so `stake` is importable.
4. `_run_process` starts the CLI with `_child_env()`, stdout and stderr redirected to files in the temp directory (no pipes, so a surviving grandchild cannot block the server and memory use is bounded). It waits up to the overall timeout.
5. On timeout (or any exception while waiting) `_kill_tree` ends the whole tree.
6. `_read_report` checks existence, size (5 MiB), JSON validity and object type, and returns the parsed object as is.

## Process-tree termination

- Windows: the CLI starts with `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`. `_kill_tree` runs `%SYSTEMROOT%\System32\taskkill.exe /T /F /PID <pid>` (argument list, no shell), then `Popen.kill()` and `wait()`.
- POSIX: the CLI starts in a new session; `_kill_tree` sends SIGKILL to the process group.
- Limitation: `taskkill /T` follows parent links. A descendant whose parent already exited is not found. A Windows Job Object would close this gap and is not implemented.

## Environment policy

`_child_env()` copies only `ENV_ALLOWLIST` (PATH, PATHEXT, SYSTEMROOT, SYSTEMDRIVE, WINDIR, COMSPEC, TEMP, TMP, TMPDIR, HOME, USERPROFILE, HOMEDRIVE, HOMEPATH, APPDATA, LOCALAPPDATA, PROGRAMFILES, PROGRAMFILES(X86), PROGRAMDATA, LANG, LC_ALL, LC_CTYPE, TZ, PYTHONUTF8, PYTHONIOENCODING, STAKE_MOCK). `GEMINI_API_KEY` and `GEMINI_MODEL` are added only when `STAKE_MOCK != "1"`. `PYTHONPATH` and every other variable are dropped.

The Stake Runner builds its own minimal environment for the pytest processes it starts, so those never receive the API key. The key is visible to the CLI process itself, which runs the Generator.

## Error text

`_diagnostic` returns the first stderr line starting with `Error:`, `Baseline failure:` or `Baseline:`, else "no diagnostic available". `_redact` removes values of environment variables whose names contain KEY, SECRET, TOKEN, PASSWORD, PASSWD, CREDENTIAL or AUTH, key-shaped strings (`AIza...`, `sk-...`, `Bearer ...`), control characters, and truncates to 300 characters. `run_hunt` converts any non-`HuntError` exception to `internal error (<TypeName>)` with the cause suppressed.

## Configuration

| Variable | Meaning | Default |
|---|---|---|
| `STAKE_MCP_ALLOWED_ROOTS` | allowed directories, `os.pathsep` separated | server working directory |
| `STAKE_MCP_TIMEOUT` | overall CLI limit, seconds | 900 |
| `STAKE_MCP_PYTHON` | interpreter that runs the CLI | server's interpreter |

## Runner note

The Stake Runner starts pytest without `APPDATA`/`HOME`, so pytest must be installed in the interpreter's own site-packages, not only in a user site. Otherwise the CLI fails its baseline with "pytest produced no JUnit XML report". Point `STAKE_MCP_PYTHON` at a virtual environment that has pytest.

## Testing

`tests/test_mcp_server.py` has four groups: mocked unit tests (`_run_process` replaced), real-process tests with a fake CLI script (environment policy, secrets, timeout and process-tree kill with verified cleanup), MCP stdio tests against a real server process, and one integration test that runs the real `stake.cli` on `tests/fixtures/calc.py` with `STAKE_MOCK=1` and compares the tool result with the report the CLI writes directly. The integration test is skipped, with a BLOCKED reason, when `stake.cli` is not importable.