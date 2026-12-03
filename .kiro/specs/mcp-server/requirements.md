# Requirements Document

## Introduction

The MCP server lets Kiro call Stake. It exposes one tool, `hunt(path)`, over the stdio transport. The tool runs the existing Stake CLI on one Python file and returns the CLI's `report.json` unchanged. The server never produces a report of its own. The CLI, Runner, Reporter and Mutator belong to other members and are out of scope.

## Glossary

- **Server**: the `mcp_server` package (`python -m mcp_server`).
- **Tool**: the MCP tool `hunt`.
- **CLI**: `python -m stake.cli hunt <target>`.
- **Allowed_Root**: a directory listed in `STAKE_MCP_ALLOWED_ROOTS`, or the Server's working directory at startup when the variable is unset.
- **Report**: the JSON object the CLI writes to `--output`.

## Requirements

### Requirement 1: Tool contract

**User Story:** As a Kiro user, I want one tool that runs Stake on a file, so that Kiro can read the result.

1. THE Server SHALL register exactly one tool named `hunt`.
2. THE Tool SHALL require `path` (string) and accept optional `tests` (string), `timeout` (integer 1-600), `attempts` (integer 1-10) and `root` (string).
3. THE Tool SHALL return the parsed Report as a JSON object with no field added, removed, renamed or modified.
4. THE Server SHALL start with `python -m mcp_server` using the stdio transport and SHALL NOT write anything except MCP messages to stdout.

### Requirement 2: Input validation

1. IF `path` is empty, contains a NUL character, does not exist, is a directory, or does not end in `.py`, THEN THE Tool SHALL return an MCP tool error without starting the CLI.
2. THE Tool SHALL resolve `path` (and `root`) to absolute paths before checking them, and SHALL reject any path outside every Allowed_Root.
3. IF `root` is given, THEN it SHALL be an existing directory that contains `path`.
4. IF `tests` is empty or starts with `-`, or `timeout` / `attempts` is not an integer in range, THEN THE Tool SHALL return a tool error.

### Requirement 3: CLI invocation

1. THE Tool SHALL run the CLI with an argument list (never `shell=True`) using `STAKE_MCP_PYTHON` or the server's own interpreter.
2. THE Tool SHALL pass `--root`, `--tests`, `--timeout` and `--attempts` only when the caller supplied them.
3. THE Tool SHALL pass `--output` as an absolute path to `report.json` inside a private temporary directory created per call, and SHALL delete that directory when the call ends.
4. Concurrent calls SHALL NOT share a temporary directory.

### Requirement 4: Report handling

1. IF the CLI exits with code 1 and a valid Report exists, THEN THE Tool SHALL return the Report (the CLI uses exit code 1 for unresolved mutants).
2. IF the Report is missing, larger than 5 MiB, not valid UTF-8 JSON, or not a JSON object, THEN THE Tool SHALL return a tool error.
3. IF the CLI exits non-zero and wrote no Report, THEN THE Tool SHALL return a tool error with the exit code and at most one sanitized diagnostic line.
4. THE Tool SHALL NOT fabricate a Report.

### Requirement 5: Timeout and process cleanup

1. THE Tool SHALL limit the whole CLI run to `STAKE_MCP_TIMEOUT` seconds (default 900).
2. WHEN the limit is reached, THE Tool SHALL terminate the CLI and all its descendant processes on Windows and POSIX, and return a tool error.

### Requirement 6: Secrets

1. THE Tool SHALL start the CLI with an allowlisted environment only. `GEMINI_API_KEY` and `GEMINI_MODEL` are passed only when `STAKE_MOCK` is not `1`.
2. THE Server SHALL NOT return, log or serialize environment values, and SHALL NOT return raw stdout or stderr.
3. Error text SHALL be redacted of secret-named environment values and key-shaped strings, stripped of control characters, and limited to 300 characters.
4. Unexpected exceptions SHALL be reported by type name only.
5. THE documentation SHALL state that the CLI executes the target file and the project's tests, and that this is a trust boundary the Server cannot enforce against code that reads its own environment, files or network.