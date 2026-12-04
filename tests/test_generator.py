import io
import json
import urllib.error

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
    monkeypatch.setattr(generator, "_call_gemini", lambda p, k, m: "def test_x():\n    assert True")
    generate_test(**ARGS, mock=False)
    import os
    assert os.environ["GEMINI_API_KEY"] == "abc123"

# --- HTTP retry ---

def _ok_response(text="ok"):
    body = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
    return io.BytesIO(json.dumps(body).encode("utf-8"))


def _http_error(code):
    return urllib.error.HTTPError("http://x", code, "err", {}, io.BytesIO(b""))


@pytest.fixture
def net(monkeypatch):
    """Fake urlopen driven by a list of outcomes; records sleeps and call count."""
    state = {"outcomes": [], "calls": 0, "sleeps": []}

    def fake_urlopen(req, timeout=None):
        state["calls"] += 1
        outcome = state["outcomes"].pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(generator.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(generator, "_sleep", state["sleeps"].append)
    return state


@pytest.mark.parametrize("code", [429, 500, 503, 599])
def test_retryable_http_error_then_success(net, code):
    net["outcomes"] = [_http_error(code), _ok_response("hello")]
    assert generator._call_gemini("p", "k", "m") == "hello"
    assert net["calls"] == 2 and net["sleeps"] == [1]


def test_retries_exhausted_sleeps_1_2_4(net):
    net["outcomes"] = [_http_error(503) for _ in range(4)]
    with pytest.raises(GeneratorError, match="503"):
        generator._call_gemini("p", "k", "m")
    assert net["calls"] == 4
    assert net["sleeps"] == [1, 2, 4]


@pytest.mark.parametrize("code", [400, 401, 403, 404])
def test_non_retryable_http_error_not_retried(net, code):
    net["outcomes"] = [_http_error(code), _ok_response()]
    with pytest.raises(GeneratorError, match=str(code)):
        generator._call_gemini("p", "k", "m")
    assert net["calls"] == 1 and net["sleeps"] == []


@pytest.mark.parametrize("exc", [urllib.error.URLError("down"), TimeoutError("slow")])
def test_network_errors_not_retried(net, exc):
    net["outcomes"] = [exc, _ok_response()]
    with pytest.raises(GeneratorError, match="Could not reach Gemini"):
        generator._call_gemini("p", "k", "m")
    assert net["calls"] == 1 and net["sleeps"] == []


def test_first_success_does_not_retry(net):
    net["outcomes"] = [_ok_response("fine")]
    assert generator._call_gemini("p", "k", "m") == "fine"
    assert net["calls"] == 1 and net["sleeps"] == []


# --- generated test validation ---

def test_validate_accepts_valid_test_example():
    generator.validate_test_code("def test_example():\n    assert 1\n")


def test_validate_accepts_test_among_other_functions():
    generator.validate_test_code("def helper():\n    pass\n\ndef test_x():\n    assert 1\n")


def test_validate_rejects_no_test_function():
    with pytest.raises(GeneratorError, match="no test function"):
        generator.validate_test_code("x = 1\n")


def test_validate_rejects_unrelated_function_only():
    with pytest.raises(GeneratorError, match="no test function"):
        generator.validate_test_code("def helper():\n    return 1\n")


def test_validate_rejects_invalid_syntax_containing_def_test():
    with pytest.raises(GeneratorError, match="not valid Python"):
        generator.validate_test_code("def test_example(\n    assert 1\n")


def test_validate_ignores_def_test_in_comment():
    with pytest.raises(GeneratorError, match="no test function"):
        generator.validate_test_code("# def test_example(): pass\nx = 1\n")


def test_validate_ignores_def_test_in_string():
    with pytest.raises(GeneratorError, match="no test function"):
        generator.validate_test_code("x = 'def test_example(): pass'\n")

def test_generate_rejects_response_without_test_function(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    monkeypatch.setattr(generator, "_call_gemini", lambda p, k, m: "```python\nx = 1\n```")
    with pytest.raises(GeneratorError):
        generate_test(**ARGS, mock=False)
    assert not (generator.CACHE_DIR).exists()


def test_generate_accepts_fenced_response_with_test_function(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    monkeypatch.setattr(
        generator, "_call_gemini",
        lambda p, k, m: "text\n```python\ndef test_q():\n    assert 1\n```",
    )
    assert generate_test(**ARGS, mock=False) == "def test_q():\n    assert 1\n"

def test_invalid_cached_code_is_not_returned_and_is_regenerated(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    calls = []

    def fake(prompt, key, model):
        calls.append(1)
        return "```python\ndef test_fresh():\n    assert 1\n```"

    monkeypatch.setattr(generator, "_call_gemini", fake)
    generate_test(**ARGS, mock=False)  # populate cache
    cache_file = next(generator.CACHE_DIR.glob("*.json"))
    cache_file.write_text(json.dumps({"code": "x = 1\n"}), encoding="utf-8")
    result = generate_test(**ARGS, mock=False)
    assert result == "def test_fresh():\n    assert 1\n"
    assert len(calls) == 2
    assert json.loads(cache_file.read_text(encoding="utf-8"))["code"] == result


def test_invalid_cached_code_with_failing_regeneration_raises(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    monkeypatch.setattr(generator, "_call_gemini", lambda p, k, m: "def test_a():\n    assert 1")
    generate_test(**ARGS, mock=False)
    cache_file = next(generator.CACHE_DIR.glob("*.json"))
    cache_file.write_text(json.dumps({"code": "def test_(\n"}), encoding="utf-8")
    monkeypatch.setattr(generator, "_call_gemini", lambda p, k, m: "y = 2")
    with pytest.raises(GeneratorError):
        generate_test(**ARGS, mock=False)


@pytest.mark.parametrize("content", [
    "{not json",                    # malformed JSON
    json.dumps({"other": "x"}),     # missing "code" key
    json.dumps({"code": 123}),      # non-string code
    json.dumps(["code"]),           # valid JSON, wrong shape
])
def test_corrupt_cache_entry_is_regenerated(monkeypatch, content):
    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    calls = []

    def fake(prompt, key, model):
        calls.append(1)
        return "def test_fresh():\n    assert 1"

    monkeypatch.setattr(generator, "_call_gemini", fake)
    generate_test(**ARGS, mock=False)  # populate cache
    cache_file = next(generator.CACHE_DIR.glob("*.json"))
    cache_file.write_text(content, encoding="utf-8")
    result = generate_test(**ARGS, mock=False)
    assert result == "def test_fresh():\n    assert 1\n"
    assert len(calls) == 2
    assert json.loads(cache_file.read_text(encoding="utf-8")) == {"code": result}


@pytest.mark.parametrize("content", [
    "{not json",
    json.dumps({"other": "x"}),
    json.dumps({"code": 123}),
])
def test_corrupt_cache_entry_with_failing_regeneration_raises(monkeypatch, content):
    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    monkeypatch.setattr(generator, "_call_gemini", lambda p, k, m: "def test_a():\n    assert 1")
    generate_test(**ARGS, mock=False)
    cache_file = next(generator.CACHE_DIR.glob("*.json"))
    cache_file.write_text(content, encoding="utf-8")
    monkeypatch.setattr(generator, "_call_gemini", lambda p, k, m: "y = 2")
    with pytest.raises(GeneratorError, match="no test function"):
        generate_test(**ARGS, mock=False)
    assert cache_file.read_text(encoding="utf-8") == content  # bad answer not cached


def test_corrupt_cache_entry_with_api_error_raises_generator_error(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake")
    monkeypatch.setattr(generator, "_call_gemini", lambda p, k, m: "def test_a():\n    assert 1")
    generate_test(**ARGS, mock=False)
    cache_file = next(generator.CACHE_DIR.glob("*.json"))
    cache_file.write_text("{not json", encoding="utf-8")

    def api_down(prompt, key, model):
        raise GeneratorError("Gemini API error 503")

    monkeypatch.setattr(generator, "_call_gemini", api_down)
    with pytest.raises(GeneratorError, match="503"):
        generate_test(**ARGS, mock=False)


def test_async_test_function_is_accepted():
    generator.validate_test_code("async def test_a():\n    assert 1\n")


def test_retry_makes_at_most_four_requests_and_uses_mocked_sleep(net):
    net["outcomes"] = [_http_error(429) for _ in range(10)]
    with pytest.raises(GeneratorError, match="429"):
        generator._call_gemini("p", "k", "m")
    assert net["calls"] == 4 and len(net["sleeps"]) == 3


@pytest.mark.parametrize("code", [428, 499, 600])
def test_status_codes_just_outside_retry_range_not_retried(net, code):
    net["outcomes"] = [_http_error(code), _ok_response()]
    with pytest.raises(GeneratorError, match=str(code)):
        generator._call_gemini("p", "k", "m")
    assert net["calls"] == 1 and net["sleeps"] == []
