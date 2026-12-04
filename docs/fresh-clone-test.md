# Fresh-clone test procedure (Member 2)

**Status: INCOMPLETE.** Criteria 1-3 of section 2 pass on the integrated branch (section 5). Criterion 4 needs a Gemini API key and has not been run, so the test stays incomplete.

Everything runs in a scratch directory. Your working copy is only read by `git clone`.

## 0. What a clone contains

A clone has committed files only. On `feature/backend-ai` @ `cf989b0` that excludes:

| Missing from a clone | Why | Effect |
|---|---|---|
| `mcp_server/`, `tests/test_mcp_server.py`, `.kiro/specs/mcp-server/` | uncommitted | MCP cannot be tested from a clone. |
| `experiments/`, `tests/test_sample_libraries.py` | uncommitted | Sample libraries cannot be tested. |
| `docs/` | uncommitted | Not part of the test. |
| `stake/cli.py`, `runner.py`, `reporter.py`, `tests/fixtures/` | only on `origin/main` | No CLI, no real-CLI test. Needs main merged. |
| Verifier Windows fix (`840dacb`) | only on `origin/main` | Two committed Verifier tests fail on Windows (section 3). |

## 1. Procedure (committed files, Windows PowerShell)

```powershell
$c = "$env:TEMP\fresh_clone"
git clone --branch feature/backend-ai D:\stake $c
cd $c
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[test,mcp]"
.\.venv\Scripts\python -m pytest -q -p no:cacheprovider
```

Use the venv's Python. Without a venv, pytest must be importable by a process that has no `APPDATA` (section 3, cause B).

Expected today: all pass except `tests/test_verifier.py::test_good_boundary_test_is_accepted` and `::test_test_that_passes_on_mutant_is_rejected` (cause A). On 2026-12-03 with a system Python the clone gave 152 passed, 2 failed. With a venv Python that has pytest, `tests/test_verifier.py` gave 5 passed, 2 failed.

## 2. Pass criteria

Do not report the fresh-clone test as passed unless all of these hold on the integrated branch:

1. `git status --short` in the clone is empty, and `git log -1` is the commit under test.
2. `python -m pytest -q` prints 0 failed, and `tests/test_mcp_server.py::test_real_cli_integration` is passed, not skipped.
3. Mock run: `$env:STAKE_MOCK="1"; python -m stake.cli hunt tests/fixtures/calc.py --root tests/fixtures --tests . --output $env:TEMP\r.json` exits 0, and `python -c "import json,sys; json.load(open(sys.argv[1]))" $env:TEMP\r.json` succeeds.
4. Real-path cache hit: needs `GEMINI_API_KEY` (task C2, credential-dependent).

## 3. The two environment causes (reproduce from the clone directory)

**Cause A, missing `SYSTEMROOT` (breaks the committed Verifier on Windows).** The committed Verifier starts pytest with only `PATH`, `PYTHONDONTWRITEBYTECODE` and `PYTHONPATH`. Windows then cannot initialise Winsock, so importing `asyncio` fails and pytest writes no report:

```powershell
$env:PYTHONDONTWRITEBYTECODE=1
.\.venv\Scripts\python -c "import subprocess,sys,os; r=subprocess.run([sys.executable,'-c','import asyncio'],env={'PATH':os.environ['PATH']},capture_output=True,text=True); print(r.returncode, r.stderr.strip().splitlines()[-1])"
# -> 1 OSError: [WinError 10106] ...
```

Adding `SYSTEMROOT` to that environment removes the error. `origin/main` already does this (`840dacb`).

**Cause B, user-site pytest (breaks any minimal-environment child).** If pytest exists only under `%APPDATA%\Python\...\site-packages`, a child without `APPDATA` or `PYTHONUSERBASE` cannot import it:

```powershell
python -c "import subprocess,sys,os; r=subprocess.run([sys.executable,'-c','import pytest'],env={'PATH':os.environ['PATH'],'SYSTEMROOT':os.environ['SYSTEMROOT']},capture_output=True,text=True); print(r.returncode, r.stderr.strip().splitlines()[-1])"
# -> 1 ModuleNotFoundError: No module named 'pytest'   (run with the system Python, not the venv)
```

Adding `APPDATA` fixes it, and so does a venv that contains pytest. `origin/main` does not handle this case. The Stake runner and Verifier both strip `APPDATA`, which is why the procedure uses a venv.

## 4. After integration

When `origin/main` is merged and the Member 2 files are committed, repeat section 1 on the new branch, then check every criterion in section 2.

## 5. Result on the integrated branch

`michael/backend-integration` @ `1fd3d18` (feature/backend-ai merged with main), fresh clone, Python 3.12.16 venv, Windows, installed with `pip install -e ".[test,mcp]"` (`pip check` clean, `mcp` 2.3.0):

1. Clone `git status --short` empty and `git log -1` is the commit under test: **passed**.
2. `$env:STAKE_MOCK="1"; python -m pytest -q`: 426 passed, 0 failed, 0 skipped; `test_real_cli_integration` passed, not skipped: **passed**.
3. Mock CLI run exits 0 and writes valid JSON (8 mutants, scores 0.75 and 0.75): **passed**. The installed `stake` command with `--function is_adult` also exits 0 with 3 mutants, and a real stdio MCP session started from the clone returns the CLI report.
4. Real-path cache hit: **not run** (needs `GEMINI_API_KEY`; live validation is owned by Aila).

With only `pytest hypothesis` installed (the section 1 command before this correction), collection stops at `tests/test_mcp_server.py` with `ModuleNotFoundError: No module named 'mcp'`. Install the `mcp` extra.
