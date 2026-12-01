import pytest

from stake import generator
from stake.generator import GeneratorError, build_prompt, extract_code, generate_test
from stake.verifier import verify

ARGS = dict(
    module_name="calc",
    function_name="is_adult",
    function_source="def is_adult(age):\n    return age >= 18\n",
    existing_tests="def test_old():\n    assert is_adult(30)\n",
    original=">=",
    mutated=">",
    line_number=2,
)


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(generator, "CACHE_DIR", tmp_path / ".stake_cache")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("STAKE_MOCK", raising=False)


def test_prompt_contains_the_mutation_and_function():
    p = build_prompt(**ARGS)
    assert "is_adult" in p and "`>=` was changed to `>`" in p and "line 2" in p


def test_extract_code_from_fence():
    assert extract_code("hi\n```python\nx = 1\n```\nbye") == "x = 1\n"


def test_extract_code_without_fence():
    assert extract_code("x = 1") == "x = 1\n"


def test_mock_mode_makes_no_network_call(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network used in mock mode")
    monkeypatch.setattr(generator, "_call_gemini", boom)
    code = generate_test(**ARGS, mock=True)
    assert "def test_is_adult_mock" in code


def test_mock_test_is_rejected_by_verifier():
    code = generate_test(**ARGS, mock=True)
    orig = "def is_adult(age):\n    return age >= 18\n"
    mut = "def is_adult(age):\n    return age > 18\n"
    assert not verify(orig, mut, code, "calc", "is_adult").accepted


def test_missing_key_raises():
    with pytest.raises(GeneratorError):
        generate_test(**ARGS, mock=False)


def test_real_path_uses_cache(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    calls = []

    def fake(prompt, key, model):
        calls.append(1)
        return "```python\nfrom calc import is_adult\ndef test_b():\n    assert is_adult(18)\n```"

    monkeypatch.setattr(generator, "_call_gemini", fake)
    first = generate_test(**ARGS, mock=False)
    second = generate_test(**ARGS, mock=False)
    assert first == second and len(calls) == 1


def test_env_file_is_read(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("GEMINI_API_KEY=abc123\n")
    monkeypatch.setattr(generator, "_call_gemini", lambda p, k, m: "x = 1")
    generate_test(**ARGS, mock=False)
    import os
    assert os.environ["GEMINI_API_KEY"] == "abc123"
