# Stake MCP server

Exposes one MCP tool, `hunt`, over stdio. It runs `python -m stake.cli hunt <target>` and returns the generated `report.json` unchanged.

SDK: official `mcp` Python SDK 2.3.0 (`mcp.server.mcpserver.MCPServer`; the 2.x name for FastMCP).

## Install and run

```
pip install -e ".[mcp]"      # or: pip install "mcp>=2.3,<3"
python -m mcp_server         # stdio server; run from the repo root
```

Client config example:

```json
{"mcpServers": {"stake": {"command": "python", "args": ["-m", "mcp_server"],
  "cwd": "D:/stake", "env": {"STAKE_MCP_ALLOWED_ROOTS": "D:/projects"}}}}
```

## Tool: `hunt`

| Argument | Type | Description |
|---|---|---|
| `path` | string, required | One `.py` file inside an allowed root |
| `tests` | string, optional | Test dir relative to project root (CLI `--tests`, default `tests/`) |
| `timeout` | int 1-600, optional | Per-mutant timeout (CLI `--timeout`) |
| `attempts` | int 1-10, optional | Max generation attempts (CLI `--attempts`) |
| `root` | string, optional | Project root (CLI `--root`), must contain `path` |

Returns the parsed `report.json` object, with its schema untouched. The CLI exits 1 when mutants are unresolved. If a valid report exists, it is returned anyway.

Tool errors (`isError`): invalid input, path outside allowed roots, overall timeout, CLI failure with no report (message has the exit code and at most one sanitized diagnostic line, never raw output), missing report, malformed or non-object JSON, report over 5 MiB.

## Configuration

| Variable | Meaning | Default |
|---|---|---|
| `STAKE_MCP_ALLOWED_ROOTS` | Allowed directories, separated by `os.pathsep` | server working directory |
| `STAKE_MCP_TIMEOUT` | Overall CLI limit in seconds | 900 |
| `STAKE_MCP_PYTHON` | Interpreter that runs the CLI | server interpreter |

The Stake runner starts pytest without `APPDATA`/`HOME`. pytest must therefore be installed in the interpreter's own site-packages. If it is only in a user site, the CLI fails with `pytest produced no JUnit XML report`. Point `STAKE_MCP_PYTHON` at a virtual environment that has pytest.

## Security

The security boundary, stated plainly:

* `hunt` executes the target file and the project's tests. It is arbitrary code execution. Use it only on trusted code. Code that runs can read its own files, network and anything the CLI passes to it.
* Allowed roots restrict which files can be targeted. Paths are resolved (`..`, symlinks) before the check.
* The CLI gets an allowlisted environment (PATH, Windows system variables, temp and home variables, `STAKE_MOCK`). Other variables, including `PYTHONPATH` and all secrets, are dropped. `GEMINI_API_KEY` and `GEMINI_MODEL` are passed only when `STAKE_MOCK` is not `1`. The Stake runner gives the pytest processes it starts their own minimal environment without the key. A `.env` file in the Stake repo root is read by the Generator and is readable by anything that runs there.
* Raw stdout and stderr are never returned. Error text is one redacted line, at most 300 characters. Unexpected exceptions are reported by type name only. Nothing is logged by the server.
* No shell. The report goes to a per-call temporary directory (absolute path), deleted afterwards.
* On timeout the CLI and all descendants are killed (Windows: `taskkill /T /F`; POSIX: process group). A descendant whose parent already exited is not reachable this way; a Job Object would be needed.
* The server never prints to stdout; stdout carries only MCP messages.

## Known limitations

* The POSIX branches (new session at start, `os.killpg` on timeout) are implemented but have not been run; all tests so far ran on Windows.
* A process the CLI leaves running after it exits on its own is not cleaned up.
* A client that cancels a call does not stop the worker thread; the CLI runs until it finishes or hits `STAKE_MCP_TIMEOUT`.
* Verified installs: `pip install ".[mcp]"` (non-editable) into a clean venv. The editable form `pip install -e ".[mcp]"` is expected to work with the same `pyproject.toml` but has not been run.
* The real-CLI test (`test_real_cli_integration`) passes only against a tree that contains `stake/cli.py` and `tests/fixtures/`; it is skipped on `feature/backend-ai` until those are merged.
