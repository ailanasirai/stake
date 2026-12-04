from stake.verifier import verify, _make_env

ORIG = "def is_adult(age):\n    return age >= 18\n"
MUT = "def is_adult(age):\n    return age > 18\n"


def run(test_code, mutant=MUT):
    return verify(ORIG, mutant, test_code, "calc", "is_adult")


def test_good_boundary_test_is_accepted():
    code = "from calc import is_adult\ndef test_b():\n    assert is_adult(18) is True\n"
    assert run(code).accepted


def test_test_that_passes_on_mutant_is_rejected():
    code = "from calc import is_adult\ndef test_b():\n    assert is_adult(30) is True\n"
    r = run(code)
    assert not r.accepted and "buggy" in r.reason


def test_test_failing_on_original_is_rejected():
    code = "from calc import is_adult\ndef test_b():\n    assert is_adult(18) is False\n"
    r = run(code)
    assert not r.accepted and "original" in r.reason


def test_assert_true_is_rejected():
    code = "from calc import is_adult\ndef test_b():\n    is_adult(18)\n    assert True\n"
    assert not run(code).accepted


def test_test_not_calling_target_is_rejected():
    code = "from calc import is_adult\ndef test_b():\n    assert 1 + 1 == 2\n"
    assert not run(code).accepted


def test_import_crash_on_mutant_is_not_a_kill():
    bad_mut = "def is_adult(age:\n    return age\n"
    code = "from calc import is_adult\ndef test_b():\n    assert is_adult(18) is True\n"
    r = run(code, mutant=bad_mut)
    assert not r.accepted


def test_flaky_test_is_rejected(tmp_path):
    flag = tmp_path / "flag"
    code = (
        "import os\nfrom calc import is_adult\n"
        f"def test_b():\n    p = r'{flag}'\n"
        "    first = not os.path.exists(p)\n"
        "    open(p, 'w').close()\n"
        "    assert is_adult(18) is first\n"
    )
    r = run(code)
    assert not r.accepted



def test_dotted_module_name_is_supported():
    code = "from pkg.calc import is_adult\ndef test_b():\n    assert is_adult(18) is True\n"
    r = verify(ORIG, MUT, code, "pkg.calc", "is_adult")
    assert r.accepted, r.reason


def test_deeply_nested_module_name_is_supported():
    code = "from a.b.c import is_adult\ndef test_b():\n    assert is_adult(18) is True\n"
    r = verify(ORIG, MUT, code, "a.b.c", "is_adult")
    assert r.accepted, r.reason


def test_module_name_cannot_escape_temp_dir():
    code = "def test_b():\n    assert is_adult(18) is True\n"
    for bad in ("../evil", "pkg/../../evil", "pkg..calc", "", "class"):
        r = verify(ORIG, MUT, code, bad, "is_adult")
        assert not r.accepted and "invalid module name" in r.reason


def test_windows_system_vars_are_passed_when_present(monkeypatch):
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    monkeypatch.setenv("TEMP", r"C:\Temp")
    env = _make_env("/tmp/x")
    assert env["SYSTEMROOT"] == r"C:\Windows"
    assert env["TEMP"] == r"C:\Temp"


def test_missing_system_vars_are_not_invented(monkeypatch):
    monkeypatch.delenv("SYSTEMROOT", raising=False)
    assert "SYSTEMROOT" not in _make_env("/tmp/x")


def test_secrets_never_reach_the_test_process(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-fake-secret-for-test")
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    env = _make_env("/tmp/x")
    assert "GEMINI_API_KEY" not in env
    assert "AIza-fake-secret-for-test" not in env.values()