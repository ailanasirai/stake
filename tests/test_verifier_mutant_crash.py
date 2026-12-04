"""Regression: a crashing mutant must not count as a verified kill.

Reproduction found during PR #5 review. The mutant itself raises
ValueError("assertion crash, not a failed assertion"). The old Verifier looked for the
substring "assert" in the failure metadata, so the word in the message made it report
accepted=True. Only a real assertion failure may count as a kill.

These tests use the real Verifier and do not modify it.
"""
import pytest

from stake.verifier import _run_pytest, verify

ORIGINAL = "def chosen(x):\n    return x + 1\n"
CRASHING_MUTANT = (
    "def chosen(x):\n"
    '    raise ValueError("assertion crash, not a failed assertion")\n'
)
WRONG_VALUE_MUTANT = "def chosen(x):\n    return x + 2\n"
CANDIDATE = (
    "from calc import chosen\n\n"
    "def test_chosen():\n"
    "    assert chosen(1) == 2\n"
)


def _verify(mutant):
    return verify(ORIGINAL, mutant, CANDIDATE, "calc", "chosen")


def test_candidate_passes_on_the_original():
    status, _ = _run_pytest("calc", ORIGINAL, CANDIDATE, 60)
    assert status == "passed"


def test_mutant_raises_valueerror_not_assertionerror():
    namespace = {}
    exec(CRASHING_MUTANT, namespace)
    with pytest.raises(ValueError, match="assertion crash") as excinfo:
        namespace["chosen"](1)
    assert not isinstance(excinfo.value, AssertionError)


def test_crashing_mutant_run_is_not_an_assertion_failure():
    status, detail = _run_pytest("calc", CRASHING_MUTANT, CANDIDATE, 60)
    assert status == "error"
    assert status != "assertion_failed"
    assert "without an assertion" in detail


def test_verifier_rejects_candidate_that_only_crashes_the_mutant():
    result = _verify(CRASHING_MUTANT)
    assert not result.accepted
    assert "clean assertion failure" in result.reason
    assert "error" in result.reason


def test_genuine_assertion_failure_is_still_accepted():
    result = _verify(WRONG_VALUE_MUTANT)
    assert result.accepted
    assert result.reason == "ok"
