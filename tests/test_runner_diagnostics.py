"""The Runner must explain why a pytest subprocess produced no result.

The test subprocess runs with a stripped environment. User-site packages installed
with "pip install --user" are not on its sys.path, so pytest can be importable in the
parent and missing in the child. That used to surface as a generic "no JUnit XML
report" and blamed the project's test suite. These tests patch subprocess.run, so they
do not depend on how pytest is installed on the machine running them.
"""
import subprocess
from unittest.mock import patch

import pytest

from stake.runner import _run_pytest_on_copy


def _completed(stderr: str, returncode: int = 1):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout="", stderr=stderr)


@pytest.mark.parametrize(
    "stderr",
    [
        "Traceback (most recent call last):\nModuleNotFoundError: No module named 'pytest'\n",
        "C:\\Python\\python.exe: No module named pytest\n",
    ],
)
def test_missing_pytest_in_child_gets_actionable_error(tmp_path, stderr):
    with patch("stake.runner.subprocess.run", return_value=_completed(stderr)):
        status, detail = _run_pytest_on_copy(tmp_path, ".", 10)
    assert status == "error"
    assert "not importable" in detail
    assert "pip install --user" in detail
    assert "virtual environment" in detail


def test_other_missing_report_keeps_generic_message(tmp_path):
    with patch("stake.runner.subprocess.run", return_value=_completed("something else went wrong\n")):
        status, detail = _run_pytest_on_copy(tmp_path, ".", 10)
    assert status == "error"
    assert detail == "pytest produced no JUnit XML report"


def test_missing_pytest_is_never_a_kill(tmp_path):
    stderr = "ModuleNotFoundError: No module named 'pytest'\n"
    with patch("stake.runner.subprocess.run", return_value=_completed(stderr)):
        status, _ = _run_pytest_on_copy(tmp_path, ".", 10)
    assert status not in {"killed_by_existing", "killed_by_stake", "survived"}
