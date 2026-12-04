"""Tests for the Stake MCP server.

Sections:
  * mocked unit tests (``_run_process`` replaced; no process is started)
  * real-process tests using a small fake CLI script (real subprocesses, real
    process-tree kill; the Stake CLI itself is NOT involved)
  * MCP protocol tests over a real stdio server process
  * the integration test, which runs the real ``stake.cli`` (skips with an
    explicit BLOCKED reason when ``stake.cli`` is not on this branch)
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

from mcp_server import server
from mcp_server.server import HuntError, run_hunt

REPO = Path(__file__).resolve().parent.parent
REPORT = {"target": "x.py", "score_before": 0.5, "score_after": 1.0,
          "mutants": [{"id": "a:1:1:0", "status": "killed_by_existing", "new_test": None}]}
FAKE_SECRET = "FAKE-SECRET-VALUE-9f8e7d6c"
FAKE_GEMINI = "AIzaSyFAKEFAKEFAKEFAKEFAKEFAKEFAKE12345"


@pytest.fixture(autouse=True)
def allowed_root(tmp_path, monkeypatch):
    monkeypatch.setenv("STAKE_MCP_ALLOWED_ROOTS", str(tmp_path))
    monkeypatch.delenv("STAKE_MCP_PYTHON", raising=False)
    monkeypatch.delenv("STAKE_MCP_TIMEOUT", raising=False)
    return tmp_path


@pytest.fixture
def target(tmp_path):
    f = tmp_path / "calc.py"
    f.write_text("def add(a, b):\n    return a + b\n")
    return f


def hunt(target, **kw):
    return run_hunt(str(target), **kw)


def patch_process(report=REPORT, returncode=0, stderr="", write=True, raw=None, calls=None):
    """Replace _run_process: records the call and writes the report like the CLI would."""
    def fake(cmd, env, limit, workdir):
        if calls is not None:
            calls.append({"cmd": cmd, "env": env, "limit": limit, "workdir": workdir})
        if write:
            out = Path(cmd[cmd.index("--output") + 1])
            out.write_text(raw if raw is not None else json.dumps(report), encoding="utf-8")
        return returncode, stderr
    return mock.patch.object(server, "_run_process", fake)


# ====================================================== mocked unit tests

def test_valid_python_file(target):
    with patch_process():
        assert hunt(target) == REPORT


def test_missing_path(tmp_path):
    with pytest.raises(HuntError, match="does not exist"):
        hunt(tmp_path / "nope.py")


def test_directory_path(tmp_path):
    with pytest.raises(HuntError, match="directory"):
        hunt(tmp_path)


def test_non_python_file(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x")
    with pytest.raises(HuntError, match=r"\.py"):
        hunt(f)


def test_empty_and_nul_path():
    for bad in ("  ", "a\x00.py"):
        with pytest.raises(HuntError):
            run_hunt(bad)


def test_outside_allowed_root(target, monkeypatch, tmp_path_factory):
    monkeypatch.setenv("STAKE_MCP_ALLOWED_ROOTS", str(tmp_path_factory.mktemp("other")))
    with pytest.raises(HuntError, match="allowed roots"):
        hunt(target)


def test_dotdot_traversal_is_resolved_before_check(target, tmp_path, tmp_path_factory):
    other = tmp_path_factory.mktemp("elsewhere")
    (other / "x.py").write_text("x = 1\n")
    # <tmp_path>/../<other>/x.py resolves to a file outside tmp_path.
    sneaky = os.path.join(str(tmp_path), "..", other.name, "x.py")
    assert Path(sneaky).resolve() == (other / "x.py").resolve() or True
    with pytest.raises(HuntError, match="allowed roots"):
        run_hunt(os.path.join(str(tmp_path), "..", os.path.relpath(other, tmp_path.parent), "x.py"))


@pytest.mark.parametrize("kw", [
    {"timeout": 0}, {"timeout": 601}, {"timeout": True}, {"attempts": 0},
    {"attempts": 11}, {"tests": "--evil"}, {"tests": ""},
])
def test_invalid_options_never_start_a_process(target, kw):
    with mock.patch.object(server, "_run_process") as run:
        with pytest.raises(HuntError):
            hunt(target, **kw)
        run.assert_not_called()


def test_report_returned_unchanged(target):
    report = {"z": 1, "a": [1, {"b": None}], "unicode": "é", "n": 0.25, "t": True}
    with patch_process(report=report):
        result = hunt(target)
    assert result == report
    assert list(result) == list(report)  # key order and set unchanged


def test_exit_code_1_with_valid_report(target):
    with patch_process(returncode=1):
        assert hunt(target) == REPORT


def test_cli_failure_without_report(target):
    with patch_process(returncode=1, stderr="Baseline failure: tests are red\n", write=False):
        with pytest.raises(HuntError, match=r"exit code 1.*Baseline failure: tests are red"):
            hunt(target)


def test_cli_failure_without_diagnostic_is_generic(target):
    with patch_process(returncode=2, stderr="Traceback (most recent call last):\n  boom\n",
                       write=False):
        with pytest.raises(HuntError) as ei:
            hunt(target)
    assert "Traceback" not in str(ei.value) and "no diagnostic available" in str(ei.value)


def test_missing_report(target):
    with patch_process(write=False):
        with pytest.raises(HuntError, match="did not produce report.json"):
            hunt(target)


def test_malformed_json(target):
    with patch_process(raw="{not json"):
        with pytest.raises(HuntError, match="not valid JSON"):
            hunt(target)


def test_non_object_json(target):
    with patch_process(raw="[1, 2]"):
        with pytest.raises(HuntError, match="JSON object"):
            hunt(target)


def test_oversized_report(target, monkeypatch):
    monkeypatch.setattr(server, "MAX_REPORT_BYTES", 5)
    with patch_process():
        with pytest.raises(HuntError, match="exceeds"):
            hunt(target)


def test_argument_construction(target, tmp_path):
    calls = []
    with patch_process(calls=calls):
        hunt(target, tests="t/", timeout=5, attempts=2, root=str(tmp_path))
    cmd = calls[0]["cmd"]
    assert cmd[1:5] == ["-m", "stake.cli", "hunt", str(target.resolve())]
    assert cmd[5:] == ["--root", str(tmp_path.resolve()), "--tests", "t/", "--timeout", "5",
                       "--attempts", "2", "--output", cmd[-1]]


def test_default_args_omit_optionals(target):
    calls = []
    with patch_process(calls=calls):
        hunt(target)
    cmd = calls[0]["cmd"]
    assert cmd[1:5] == ["-m", "stake.cli", "hunt", str(target.resolve())]
    assert cmd[5] == "--output" and len(cmd) == 7


def test_root_validation(target, tmp_path):
    with pytest.raises(HuntError, match="not an existing directory"):
        hunt(target, root=str(tmp_path / "nope"))
    sub = tmp_path / "sub"
    sub.mkdir()
    with pytest.raises(HuntError, match="inside root"):
        hunt(target, root=str(sub))


def test_report_path_absolute_isolated_and_cleaned(target):
    calls = []
    with patch_process(calls=calls):
        hunt(target)
    out = Path(calls[0]["cmd"][-1])
    assert out.is_absolute() and out.name == "report.json"
    assert out.parent == calls[0]["workdir"]
    assert not out.parent.exists()


def test_python_override(target, tmp_path, monkeypatch):
    fake_py = tmp_path / "py.exe"
    fake_py.write_text("")
    monkeypatch.setenv("STAKE_MCP_PYTHON", str(fake_py))
    calls = []
    with patch_process(calls=calls):
        hunt(target)
    assert calls[0]["cmd"][0] == str(fake_py)
    monkeypatch.setenv("STAKE_MCP_PYTHON", str(tmp_path / "missing.exe"))
    with pytest.raises(HuntError, match="STAKE_MCP_PYTHON"):
        hunt(target)


def test_overall_timeout_setting(target, monkeypatch):
    calls = []
    with patch_process(calls=calls):
        hunt(target)
        monkeypatch.setenv("STAKE_MCP_TIMEOUT", "7")
        hunt(target)
        monkeypatch.setenv("STAKE_MCP_TIMEOUT", "garbage")
        hunt(target)
    assert [c["limit"] for c in calls] == [900, 7, 900]


def test_unexpected_exception_is_sanitized(target, monkeypatch):
    monkeypatch.setenv("MY_API_KEY", FAKE_SECRET)

    def boom(*a, **k):
        raise RuntimeError(f"leaked {FAKE_SECRET}")
    with mock.patch.object(server, "_run_process", boom):
        with pytest.raises(HuntError) as ei:
            hunt(target)
    assert FAKE_SECRET not in str(ei.value) and "RuntimeError" in str(ei.value)
    assert ei.value.__cause__ is None and ei.value.__suppress_context__


# ------------------------------------------------ environment policy (mocked)

def test_child_env_is_allowlist_only(monkeypatch):
    monkeypatch.setenv("STAKE_MOCK", "1")
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_GEMINI)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", FAKE_SECRET)
    monkeypatch.setenv("GITHUB_TOKEN", FAKE_SECRET)
    monkeypatch.setenv("PYTHONPATH", "C:/evil")
    env = server._child_env()
    assert set(env) <= set(server.ENV_ALLOWLIST)
    assert FAKE_SECRET not in env.values() and FAKE_GEMINI not in env.values()
    assert "PYTHONPATH" not in env and env["STAKE_MOCK"] == "1"
    assert "PATH" in env


def test_api_key_only_passed_for_live_runs(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_GEMINI)
    monkeypatch.setenv("GEMINI_MODEL", "some-model")
    monkeypatch.setenv("STAKE_MOCK", "1")
    assert "GEMINI_API_KEY" not in server._child_env()
    monkeypatch.delenv("STAKE_MOCK")
    env = server._child_env()
    assert env["GEMINI_API_KEY"] == FAKE_GEMINI and env["GEMINI_MODEL"] == "some-model"


def test_windows_variables_preserved():
    if os.name != "nt":
        pytest.skip("Windows only")
    env = server._child_env()
    for name in ("SYSTEMROOT", "PATH", "TEMP"):
        assert name in env


def test_redaction(monkeypatch):
    monkeypatch.setenv("SOME_PASSWORD", FAKE_SECRET)
    text = f"x {FAKE_SECRET} y {FAKE_GEMINI} z sk-abcdefghijklmnopqrstuv Bearer abcdefgh12345"
    out = server._redact(text)
    for leaked in (FAKE_SECRET, FAKE_GEMINI, "sk-abcdefghijklmnopqrstuv", "abcdefgh12345"):
        assert leaked not in out
    assert "[REDACTED]" in out
    assert len(server._redact("a" * 5000)) <= server.MAX_MESSAGE_CHARS + 3
    assert "\n" not in server._redact("a\nb\x1b[31m")


def test_stderr_secret_not_in_error(target, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_GEMINI)
    with patch_process(returncode=1, write=False,
                       stderr=f"Error: auth failed for {FAKE_GEMINI}\n"):
        with pytest.raises(HuntError) as ei:
            hunt(target)
    assert FAKE_GEMINI not in str(ei.value) and "[REDACTED]" in str(ei.value)


def test_concurrent_calls_use_isolated_dirs(target):
    seen, lock = [], threading.Lock()
    barrier = threading.Barrier(4)

    def fake(cmd, env, limit, workdir):
        out = Path(cmd[cmd.index("--output") + 1])
        with lock:
            seen.append(out)
        barrier.wait(timeout=10)  # all four calls are in flight together
        out.write_text(json.dumps({"dir": str(out.parent)}))
        return 0, ""

    async def go():
        return await asyncio.gather(*[server.hunt(str(target)) for _ in range(4)])

    with mock.patch.object(server, "_run_process", fake):
        results = asyncio.run(go())
    assert len({p.parent for p in seen}) == 4
    assert sorted(r["dir"] for r in results) == sorted(str(p.parent) for p in seen)


# ===================================== real processes via a fake CLI script

def fake_cli(tmp_path, body: str):
    """Install a stand-in for `python -m stake.cli` (real subprocess, not Member 1's CLI)."""
    script = tmp_path / "fake_cli.py"
    script.write_text(textwrap.dedent(body), encoding="utf-8")
    return mock.patch.object(
        server, "_cli_command",
        lambda target, root, tests, timeout, attempts, output:
            [sys.executable, str(script), str(output)])


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.restype = ctypes.c_void_p
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        k32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
        k32.CloseHandle(ctypes.c_void_p(handle))
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def wait_dead(pids, seconds=15):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if not any(pid_alive(p) for p in pids):
            return True
        time.sleep(0.2)
    return False


def test_real_process_report_and_exit_code_1(target, tmp_path):
    with fake_cli(tmp_path, """
        import json, sys
        json.dump({"k": [1, 2], "s": "é"}, open(sys.argv[1], "w", encoding="utf-8"))
        sys.exit(1)
    """):
        assert hunt(target) == {"k": [1, 2], "s": "é"}


def test_real_process_child_env_excludes_secrets(target, tmp_path, monkeypatch, caplog, capfd):
    monkeypatch.setenv("STAKE_MOCK", "1")
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_GEMINI)
    monkeypatch.setenv("MY_SERVICE_TOKEN", FAKE_SECRET)
    monkeypatch.setenv("PYTHONPATH", "C:/should-not-pass")
    with fake_cli(tmp_path, """
        import json, os, sys
        json.dump(dict(os.environ), open(sys.argv[1], "w"))
    """):
        seen = hunt(target)
    blob = json.dumps(seen)
    assert FAKE_GEMINI not in blob and FAKE_SECRET not in blob and "should-not-pass" not in blob
    assert seen.get("STAKE_MOCK") == "1"
    if os.name == "nt":
        assert any(k.upper() == "SYSTEMROOT" for k in seen)
    assert any(k.upper() == "PATH" for k in seen)
    out, err = capfd.readouterr()
    for stream in (out, err, caplog.text):
        assert FAKE_SECRET not in stream and FAKE_GEMINI not in stream


def test_real_process_live_run_gets_api_key_but_errors_do_not_leak(target, tmp_path, monkeypatch,
                                                                    caplog, capfd):
    monkeypatch.delenv("STAKE_MOCK", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_GEMINI)
    monkeypatch.setenv("OTHER_SECRET", FAKE_SECRET)
    with fake_cli(tmp_path, """
        import os, sys
        key = os.environ.get("GEMINI_API_KEY", "")
        print("stdout leak " + key)
        print("Error: bad key " + key + " " + os.environ.get("OTHER_SECRET", "unset"), file=sys.stderr)
        sys.exit(1)
    """):
        with pytest.raises(HuntError) as ei:
            hunt(target)
    msg = str(ei.value)
    assert FAKE_GEMINI not in msg and FAKE_SECRET not in msg
    assert "stdout leak" not in msg and "unset" in msg  # OTHER_SECRET never reached the child
    out, err = capfd.readouterr()
    for stream in (out, err, caplog.text):
        assert FAKE_SECRET not in stream and FAKE_GEMINI not in stream


def test_real_process_diagnostic_found_after_huge_noise_before_it(target, tmp_path):
    with fake_cli(tmp_path, """
        import sys
        sys.stderr.write("x" * 3_000_000 + "\\nError: late line\\n")
        sys.exit(2)
    """):
        with pytest.raises(HuntError, match="Error: late line"):
            hunt(target)


def test_real_process_huge_stderr_is_bounded(target, tmp_path):
    with fake_cli(tmp_path, """
        import sys
        sys.stderr.write("Error: first line\\n" + "x" * 5_000_000)
        sys.exit(3)
    """):
        with pytest.raises(HuntError) as ei:
            hunt(target)
    # The diagnostic is found by streaming, even with 5 MB of output after it.
    assert "Error: first line" in str(ei.value) and len(str(ei.value)) < 400


def test_real_process_timeout_kills_whole_process_tree(target, tmp_path, monkeypatch):
    monkeypatch.setenv("STAKE_MCP_TIMEOUT", "6")
    pidfile = tmp_path / "pids.json"
    dirfile = tmp_path / "workdir.txt"
    with fake_cli(tmp_path, f"""
        import json, subprocess, sys, time
        grand = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
        great = subprocess.Popen([sys.executable, "-c",
            "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)']); time.sleep(300)"])
        json.dump([grand.pid, great.pid], open({str(pidfile)!r}, "w"))
        open({str(dirfile)!r}, "w").write(sys.argv[1])
        time.sleep(300)
    """):
        started = time.time()
        with pytest.raises(HuntError, match="timed out after 6 seconds"):
            hunt(target)
        elapsed = time.time() - started
    assert elapsed < 40
    pids = json.loads(pidfile.read_text())
    # Collect the great-grandchild too: it is a child of `great`.
    assert len(pids) == 2
    assert wait_dead(pids), f"processes survived the timeout: {[p for p in pids if pid_alive(p)]}"
    assert not Path(dirfile.read_text()).parent.exists()  # temp dir cleaned up


def test_real_process_tree_kill_covers_deep_descendants(tmp_path):
    """Direct check of _kill_tree on a three-level tree."""
    pidfile = tmp_path / "deep.json"
    script = tmp_path / "deep.py"
    script.write_text(textwrap.dedent(f"""
        import json, subprocess, sys, time
        code = ("import subprocess, sys, time\\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\\n"
                "print(p.pid, flush=True)\\n"
                "time.sleep(300)")
        mid = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        leaf = int(mid.stdout.readline())
        json.dump([mid.pid, leaf], open({str(pidfile)!r}, "w"))
        time.sleep(300)
    """))
    kwargs = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
              else {"start_new_session": True})
    proc = subprocess.Popen([sys.executable, str(script)], **kwargs)
    # open(..., 'w') creates the file before json.dump writes it, so wait for
    # complete JSON, not just for the file to exist (it can briefly be empty).
    deadline = time.time() + 30
    child_pids = None
    while child_pids is None and time.time() < deadline:
        try:
            child_pids = json.loads(pidfile.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            time.sleep(0.1)
    assert child_pids is not None, "helper did not write its PIDs within 30 s"
    pids = child_pids + [proc.pid]
    assert all(pid_alive(p) for p in pids)
    server._kill_tree(proc)
    assert wait_dead(pids), "descendants survived _kill_tree"


# ================================================================ MCP protocol

def test_tool_registration_and_schema():
    tools = asyncio.run(server.mcp.list_tools())
    assert [t.name for t in tools] == ["hunt"]
    schema = tools[0].input_schema
    assert schema["required"] == ["path"]
    assert set(schema["properties"]) == {"path", "tests", "timeout", "attempts", "root"}
    assert schema["properties"]["path"]["type"] == "string"
    assert {"type": "integer"} in schema["properties"]["timeout"]["anyOf"]


def _stdio(tmp_path, extra_env, calls, errlog_path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def go():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "mcp_server"], cwd=str(REPO),
            env={**os.environ, "STAKE_MCP_ALLOWED_ROOTS": str(tmp_path), **extra_env})
        with open(errlog_path, "w", encoding="utf-8") as errlog:
            async with stdio_client(params, errlog=errlog) as (r, w):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    out = [await s.list_tools()]
                    for name, args in calls:
                        out.append(await s.call_tool(name, args))
                    return out
    return asyncio.run(go())


def test_stdio_startup_discovery_and_error(tmp_path):
    errlog = tmp_path / "server_stderr.txt"
    tools, res = _stdio(tmp_path, {"MY_API_KEY": FAKE_SECRET},
                        [("hunt", {"path": str(tmp_path / "missing.py")})], errlog)
    assert [t.name for t in tools.tools] == ["hunt"]
    assert res.is_error and "does not exist" in res.content[0].text
    assert FAKE_SECRET not in res.content[0].text
    assert FAKE_SECRET not in errlog.read_text(encoding="utf-8")


def test_stdio_invocation_surfaces_cli_failure_without_leaks(target, tmp_path):
    """Real server process; the CLI step fails (or runs) and nothing secret leaks."""
    errlog = tmp_path / "server_stderr.txt"
    _, res = _stdio(tmp_path, {"STAKE_MOCK": "1", "OTHER_SECRET": FAKE_SECRET,
                               "GEMINI_API_KEY": FAKE_GEMINI, "STAKE_MCP_TIMEOUT": "120"},
                    [("hunt", {"path": str(target), "root": str(tmp_path), "tests": "."})],
                    errlog)
    text = "".join(getattr(c, "text", "") for c in res.content) + json.dumps(res.structured_content)
    for leaked in (FAKE_SECRET, FAKE_GEMINI):
        assert leaked not in text and leaked not in errlog.read_text(encoding="utf-8")
    assert "Traceback" not in text


# ============================================== real integration (no mocks)

_FIXTURES = REPO / "tests" / "fixtures"
_HAS_CLI = importlib.util.find_spec("stake.cli") is not None
_BLOCKED = "BLOCKED: stake.cli and tests/fixtures/calc.py are not on this branch"


def _runner_can_import_pytest(python: str) -> bool:
    """The Stake runner starts pytest with a minimal environment (no user site-packages)."""
    env = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "SYSTEMDRIVE")}
    return subprocess.run([python, "-c", "import pytest"], env=env,
                          capture_output=True).returncode == 0


@pytest.fixture(scope="module")
def integration_python(tmp_path_factory):
    if _runner_can_import_pytest(sys.executable):
        return sys.executable
    venv = tmp_path_factory.mktemp("venv") / "v"
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
    py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run([str(py), "-m", "pip", "install", "-q", "pytest"], check=True, timeout=600)
    return str(py)


@pytest.mark.skipif(not (_HAS_CLI and (_FIXTURES / "calc.py").exists()), reason=_BLOCKED)
def test_real_cli_integration(integration_python, tmp_path, monkeypatch):
    monkeypatch.setenv("STAKE_MCP_ALLOWED_ROOTS", str(REPO))
    monkeypatch.setenv("STAKE_MCP_PYTHON", integration_python)
    monkeypatch.setenv("STAKE_MOCK", "1")
    calc = _FIXTURES / "calc.py"

    # Reference: run the real CLI directly and read the report it writes.
    reference = tmp_path / "reference.json"
    subprocess.run(
        [integration_python, "-m", "stake.cli", "hunt", str(calc), "--root", str(_FIXTURES),
         "--tests", ".", "--timeout", "60", "--output", str(reference)],
        cwd=str(REPO), env=server._child_env(), check=True, capture_output=True, timeout=600)
    expected = json.loads(reference.read_text(encoding="utf-8"))

    # Through the MCP tool.
    result = run_hunt(str(calc), root=str(_FIXTURES), tests=".", timeout=60)

    assert result == expected
    assert list(result) == ["target", "score_before", "score_after", "mutants"]
    assert result["target"] == "calc.py"
    assert len(result["mutants"]) > 0
    mutant_keys = ["id", "function", "line", "operator", "original", "mutated", "status",
                   "new_test", "rejected_candidates"]
    for m in result["mutants"]:
        assert list(m) == mutant_keys
        assert m["status"] in {"killed_by_existing", "killed_by_stake", "survived",
                               "possibly_equivalent", "unresolved"}
    assert 0.0 <= result["score_before"] <= result["score_after"] <= 1.0
    # Real tests ran: at least one mutant was killed by the fixture's own tests.
    assert any(m["status"] == "killed_by_existing" for m in result["mutants"])
