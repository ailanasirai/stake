from stake.verifier import verify

ORIG = "def is_adult(age):\n    return age >= 18\n"
MUT = "def is_adult(age):\n    return age > 18\n"


def _v(test, mutant=MUT):
    return verify(ORIG, mutant, test, "calc", "is_adult")


def test_real_assert_is_a_kill():
    t = "from calc import is_adult\n\ndef test_x():\n    assert is_adult(18)\n"
    assert _v(t).accepted


def test_valueerror_containing_assertion_is_not_a_kill():
    t = (
        "from calc import is_adult\n\n"
        "def test_x():\n"
        "    assert is_adult(30)\n"
        "    if not is_adult(18):\n"
        "        raise ValueError('assertion failed on boundary')\n"
    )
    r = _v(t)
    assert not r.accepted
    assert "clean assertion failure" in r.reason


def test_valueerror_message_starting_with_assert_is_not_a_kill():
    t = (
        "from calc import is_adult\n\n"
        "def test_x():\n"
        "    assert is_adult(30)\n"
        "    if not is_adult(18):\n"
        "        raise ValueError('assert 18 is adult')\n"
    )
    assert not _v(t).accepted


def test_raised_assertionerror_is_a_kill():
    t = (
        "from calc import is_adult\n\n"
        "def test_x():\n"
        "    assert is_adult(30)\n"
        "    if not is_adult(18):\n"
        "        raise AssertionError('boundary')\n"
    )
    assert _v(t).accepted


def test_pytest_raises_did_not_raise_is_a_kill():
    orig = "def f(x):\n    if x < 0:\n        raise ValueError('neg')\n    return x\n"
    mut = "def f(x):\n    if x < -1:\n        raise ValueError('neg')\n    return x\n"
    t = (
        "import pytest\nfrom m import f\n\n"
        "def test_x():\n    with pytest.raises(ValueError):\n        f(-1)\n"
    )
    assert verify(orig, mut, t, "m", "f").accepted
