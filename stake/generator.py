"""Generator: asks Gemini to write a test that kills one surviving mutant.

Input : one surviving mutant, the target function's source, the existing tests.
Output: candidate test code (text). The verifier decides whether to keep it.

Safety rules:
- The API key is read from the GEMINI_API_KEY environment variable or a local
  .env file. It is never written to the repo.
- Mock mode (STAKE_MOCK=1 or mock=True) never touches the network.
- Answers are cached on disk, so a re-run costs no API calls.
"""

import hashlib
import json
import os
import ast
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

CACHE_DIR = Path(".stake_cache")
DEFAULT_MODEL = "gemini-2.5-flash"  # override with GEMINI_MODEL if your key uses another
API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
TIMEOUT = 60
RETRY_DELAYS = (1, 2, 4)  # seconds before retry 1, 2, 3 (HTTP 429 and 5xx only)


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


class GeneratorError(Exception):
    """Raised when no candidate test can be produced."""


def load_dotenv(path: str = ".env") -> None:
    """Tiny .env reader so we need no extra dependency. Never overrides real env vars."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def build_prompt(
    module_name: str,
    function_name: str,
    function_source: str,
    existing_tests: str,
    original: str,
    mutated: str,
    line_number: int,
) -> str:
    return f"""You write pytest tests. Return ONLY one Python code block.

Module under test: `{module_name}` (import with `from {module_name} import {function_name}`).

Function source:
```python
{function_source}
```

Existing tests (they all still pass even when the bug below is planted):
```python
{existing_tests}
```

A bug was planted at line {line_number}: `{original}` was changed to `{mutated}`.
Write ONE new test function that PASSES on the original code and FAILS on the buggy code.

Rules:
- Call `{function_name}` directly and use a plain `assert` on its return value or raised error.
- Prefer boundary inputs (equal values, off-by-one, zero, negative).
- No randomness, no sleeping, no network, no file writes, no printing.
- Do not use `assert True`. Do not test anything except `{function_name}`.
"""


def extract_code(response_text: str) -> str:
    """Pull the python code out of a markdown fence, or return the text as is."""
    match = re.search(r"```(?:python)?\s*\n(.*?)```", response_text, re.DOTALL)
    code = match.group(1) if match else response_text
    return code.strip() + "\n"


def validate_test_code(code: str) -> None:
    """Raise GeneratorError unless the code is valid Python defining a `test_*` function."""
    msg = "Generated code has no test function (def test_...)"
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        raise GeneratorError(f"Generated code is not valid Python: {e.msg}") from None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            return
    raise GeneratorError(msg)

def _cache_path(key_text: str) -> Path:
    digest = hashlib.sha256(key_text.encode("utf-8")).hexdigest()
    return CACHE_DIR / f"{digest}.json"


def _read_valid_cache(cache_file: Path) -> str | None:
    """Return the cached code, or None if the entry is missing or invalid.

    Invalid means: unreadable or malformed JSON, no "code" key, a non-string
    "code" value, or code that fails validate_test_code.
    """
    if not cache_file.exists():
        return None
    try:
        code = json.loads(cache_file.read_text(encoding="utf-8"))["code"]
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(code, str):
        return None
    try:
        validate_test_code(code)
    except GeneratorError:
        return None
    return code


def _call_gemini(prompt: str, api_key: str, model: str) -> str:
    body = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
    req = urllib.request.Request(
        API_URL.format(model=model),
        data=body,
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        method="POST",
    )
    attempt = 0
    while True:
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            retryable = e.code == 429 or 500 <= e.code <= 599
            if retryable and attempt < len(RETRY_DELAYS):
                _sleep(RETRY_DELAYS[attempt])
                attempt += 1
                continue
            raise GeneratorError(f"Gemini API error {e.code}") from None
        except (urllib.error.URLError, TimeoutError) as e:
            raise GeneratorError(f"Could not reach Gemini: {e}") from None
    try:
        return data["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError):
        raise GeneratorError("Gemini returned no usable text") from None


def _mock_response(module_name: str, function_name: str) -> str:
    # Deliberately weak: it never calls the function, so the verifier rejects it.
    return (
        "```python\n"
        f"from {module_name} import {function_name}\n\n"
        f"def test_{function_name}_mock():\n"
        f"    assert {function_name} is not None\n"
        "```"
    )


def generate_test(
    module_name: str,
    function_name: str,
    function_source: str,
    existing_tests: str,
    original: str,
    mutated: str,
    line_number: int,
    mock: bool | None = None,
) -> str:
    """Return candidate test code for one surviving mutant."""
    if mock is None:
        mock = os.environ.get("STAKE_MOCK") == "1"

    prompt = build_prompt(
        module_name, function_name, function_source,
        existing_tests, original, mutated, line_number,
    )

    if mock:
        return extract_code(_mock_response(module_name, function_name))

    load_dotenv()
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise GeneratorError("GEMINI_API_KEY is not set (put it in .env, never in the repo)")
    model = os.environ.get("GEMINI_MODEL", DEFAULT_MODEL)

    cache_file = _cache_path(model + "\n" + prompt)
    cached = _read_valid_cache(cache_file)
    if cached is not None:
        return cached
    # No entry, or an invalid one: generate fresh code; a valid result overwrites it.

    code = extract_code(_call_gemini(prompt, api_key, model))
    validate_test_code(code)
    CACHE_DIR.mkdir(exist_ok=True)
    cache_file.write_text(json.dumps({"code": code}), encoding="utf-8")
    return code
