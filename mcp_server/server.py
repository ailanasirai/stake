"""MCP server exposing one tool, ``hunt(path)``, that wraps the Stake CLI.

Run with ``python -m mcp_server`` (stdio transport). Only MCP protocol
messages may reach stdout, so this module never prints. See
``mcp_server/README.md`` and ``.kiro/specs/mcp-server/`` for the contract and
the security model.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OVERALL_TIMEOUT = 900
MAX_REPORT_BYTES = 5 * 1024 * 1024
MAX_MESSAGE_CHARS = 300
MAX_MUTANT_TIMEOUT = 600
MAX_ATTEMPTS = 10
IS_WINDOWS = os.name == "nt"

# Environment variables passed to the CLI. Everything else is dropped.
ENV_ALLOWLIST = (
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
    "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
    "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "PROGRAMDATA", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "PYTHONUTF8",
    "PYTHONIOENCODING", "STAKE_MOCK",
)
# Passed only when STAKE_MOCK is not "1" (a real, non-mock generation run).
ENV_LIVE_ONLY = ("GEMINI_API_KEY", "GEMINI_MODEL")

_SECRET_NAME = re.compile(r"KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIAL|AUTH", re.I)
_SECRET_SHAPES = re.compile(
    r"AIza[0-9A-Za-z_\-]{20,}|sk-[0-9A-Za-z_\-]{16,}|Bearer\s+[0-9A-Za-z._\-]{8,}"
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# One-line diagnostics printed by stake.cli that are safe to relay.
_DIAGNOSTIC = re.compile(r"^(Error|Baseline failure|Baseline):")

mcp = MCPServer("stake")


class HuntError(ToolError):
    """Any failure; the message is shown to the MCP client, so keep it sanitized."""


# ---------------------------------------------------------------- validation

def _allowed_roots() -> list[Path]:
    raw = os.environ.get("STAKE_MCP_ALLOWED_ROOTS")
    if raw:
        return [Path(p).resolve() for p in raw.split(os.pathsep) if p.strip()]
    return [Path.cwd().resolve()]


def _overall_timeout() -> float:
    try:
        value = float(os.environ.get("STAKE_MCP_TIMEOUT", DEFAULT_OVERALL_TIMEOUT))
    except ValueError:
        return DEFAULT_OVERALL_TIMEOUT
    return value if value > 0 else DEFAULT_OVERALL_TIMEOUT


def _validate_target(path: str) -> Path:
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise HuntError("path must be a non-empty string")
    try:
        target = Path(path).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        raise HuntError("invalid path") from None
    if not target.exists():
        raise HuntError(f"path does not exist: {target}")
    if target.is_dir():
        raise HuntError(f"path is a directory; provide one Python file: {target}")
    if not target.is_file() or target.suffix != ".py":
        raise HuntError(f"path must be a .py file: {target}")
    if not any(target.is_relative_to(root) for root in _allowed_roots()):
        raise HuntError("path is outside the allowed roots (set STAKE_MCP_ALLOWED_ROOTS)")
    return target


def _validate_options(tests: str | None, timeout: int | None, attempts: int | None) -> None:
    if tests is not None and (
        not isinstance(tests, str) or not tests.strip()
        or tests.startswith("-") or "\x00" in tests
    ):
        raise HuntError("tests must be a non-empty path that does not start with '-'")
    for name, value, high in (("timeout", timeout, MAX_MUTANT_TIMEOUT),
                              ("attempts", attempts, MAX_ATTEMPTS)):
        if value is None:
            continue
        if type(value) is not int or not 1 <= value <= high:
            raise HuntError(f"{name} must be an integer between 1 and {high}")


def _validate_root(root: str | None, target: Path) -> Path | None:
    if root is None:
        return None
    if not isinstance(root, str) or not root.strip() or "\x00" in root:
        raise HuntError("root must be a non-empty string")
    try:
        resolved = Path(root).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        raise HuntError("invalid root") from None
    if not resolved.is_dir():
        raise HuntError(f"root is not an existing directory: {resolved}")
    if not target.is_relative_to(resolved):
        raise HuntError("path must be inside root")
    if not any(resolved.is_relative_to(r) for r in _allowed_roots()):
        raise HuntError("root is outside the allowed roots (set STAKE_MCP_ALLOWED_ROOTS)")
    return resolved


# ------------------------------------------------------------------ secrets

def _redact(text: str) -> str:
    """Remove secret values and key-shaped strings, control chars, and excess length."""
    for name, value in os.environ.items():
        if value and len(value) >= 4 and _SECRET_NAME.search(name):
            text = text.replace(value, "[REDACTED]")
    text = _SECRET_SHAPES.sub("[REDACTED]", text)
    text = _CONTROL.sub(" ", text).strip()
    if len(text) > MAX_MESSAGE_CHARS:
        text = text[:MAX_MESSAGE_CHARS] + "..."
    return text


def _diagnostic(stderr_text: str) -> str:
    """Return one sanitized CLI diagnostic line, or a generic note. Never raw output."""
    for line in stderr_text.splitlines():
        line = line.strip()
        if _DIAGNOSTIC.match(line):
            return _redact(line)
    return "no diagnostic available"


def _child_env() -> dict[str, str]:
    """Build the CLI environment from an allowlist; the parent env is never copied."""
    src = os.environ
    names = list(ENV_ALLOWLIST)
    if src.get("STAKE_MOCK") != "1":
        names += ENV_LIVE_ONLY
    # os.environ is case-insensitive on Windows, so direct lookup is enough.
    return {name: src[name] for name in names if name in src}


# ---------------------------------------------------------------- processes

def _python() -> str:
    override = os.environ.get("STAKE_MCP_PYTHON")
    if override:
        if not Path(override).is_file():
            raise HuntError("STAKE_MCP_PYTHON does not point to an existing file")
        return override
    return sys.executable


def _cli_command(target: Path, root: Path | None, tests: str | None,
                 timeout: int | None, attempts: int | None, output: Path) -> list[str]:
    cmd = [_python(), "-m", "stake.cli", "hunt", str(target)]
    if root is not None:
        cmd += ["--root", str(root)]
    if tests is not None:
        cmd += ["--tests", tests]
    if timeout is not None:
        cmd += ["--timeout", str(timeout)]
    if attempts is not None:
        cmd += ["--attempts", str(attempts)]
    return cmd + ["--output", str(output)]


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill ``proc`` and every descendant. Never uses a shell."""
    if IS_WINDOWS:
        taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"
        try:
            subprocess.run(
                [str(taskkill), "/T", "/F", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=30, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()  # fallback for the parent itself
    except OSError:
        pass
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        pass


def _first_diagnostic_line(err_path: Path) -> str:
    """Stream stderr and return the first CLI diagnostic line (bounded memory)."""
    with open(err_path, "rb") as f:
        for raw in f:
            line = raw[:1000].decode("utf-8", errors="replace").strip()
            if _DIAGNOSTIC.match(line):
                return line
    return ""


def _run_process(cmd: list[str], env: dict[str, str], limit: float,
                 workdir: Path) -> tuple[int, str]:
    """Run ``cmd`` and return (exit code, first diagnostic line of stderr). Kills the whole tree on timeout.

    Output goes to files, not pipes, so a surviving grandchild can never block us
    on an open pipe and the amount of output held in memory is bounded.
    """
    out_path, err_path = workdir / "stdout.txt", workdir / "stderr.txt"
    kwargs: dict[str, Any] = {}
    if IS_WINDOWS:
        kwargs["creationflags"] = (subprocess.CREATE_NEW_PROCESS_GROUP
                                   | subprocess.CREATE_NO_WINDOW)
    else:
        kwargs["start_new_session"] = True
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(REPO_ROOT), env=env, stdin=subprocess.DEVNULL,
                stdout=out, stderr=err, shell=False, **kwargs,
            )
        except OSError:
            raise HuntError("could not start stake CLI") from None
        try:
            returncode = proc.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            raise HuntError(f"stake CLI timed out after {limit:g} seconds") from None
        except BaseException:
            _kill_tree(proc)
            raise
    return returncode, _first_diagnostic_line(err_path)


# ------------------------------------------------------------------- report

def _read_report(report_path: Path) -> dict[str, Any]:
    if not report_path.is_file():
        raise HuntError("CLI did not produce report.json")
    if report_path.stat().st_size > MAX_REPORT_BYTES:
        raise HuntError(f"report.json exceeds {MAX_REPORT_BYTES} bytes")
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        raise HuntError("report.json is not valid JSON") from None
    if not isinstance(report, dict):
        raise HuntError("report.json must contain a JSON object")
    return report


def run_hunt(
    path: str,
    tests: str | None = None,
    timeout: int | None = None,
    attempts: int | None = None,
    root: str | None = None,
) -> dict[str, Any]:
    """Blocking implementation of the ``hunt`` tool."""
    try:
        return _run_hunt(path, tests, timeout, attempts, root)
    except HuntError:
        raise
    except Exception as exc:
        # Never format the original exception: it could embed paths or secrets.
        raise HuntError(f"internal error ({type(exc).__name__})") from None


def _run_hunt(path, tests, timeout, attempts, root) -> dict[str, Any]:
    target = _validate_target(path)
    _validate_options(tests, timeout, attempts)
    root_path = _validate_root(root, target)

    with tempfile.TemporaryDirectory(prefix="stake-mcp-", ignore_cleanup_errors=True) as tmp:
        workdir = Path(tmp).resolve()
        report_path = workdir / "report.json"
        cmd = _cli_command(target, root_path, tests, timeout, attempts, report_path)
        returncode, stderr_tail = _run_process(cmd, _child_env(), _overall_timeout(), workdir)

        if not report_path.exists():
            if returncode != 0:
                raise HuntError(
                    f"stake CLI failed with exit code {returncode}: {_diagnostic(stderr_tail)}"
                )
            raise HuntError("CLI did not produce report.json")
        # Exit code 1 with a valid report means unresolved mutants; still a result.
        return _read_report(report_path)


@mcp.tool()
async def hunt(
    path: str,
    tests: str | None = None,
    timeout: int | None = None,
    attempts: int | None = None,
    root: str | None = None,
) -> dict[str, Any]:
    """Run Stake mutation testing on one Python file and return report.json.

    Executes the target and the project's tests, so only use trusted code.

    Args:
        path: Path to one Python file inside an allowed root.
        tests: Test directory relative to the project root (CLI default: tests/).
        timeout: Per-mutant timeout in seconds, 1-600 (CLI default: 30).
        attempts: Max test-generation attempts, 1-10 (CLI default: 3).
        root: Project root containing the file (CLI default: auto-detected).
    """
    return await asyncio.to_thread(run_hunt, path, tests, timeout, attempts, root)


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
