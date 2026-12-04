<div align="center">

# 🪦 Stake

**Plant bugs. Find the tests that miss them. Keep only the AI-written tests that are verified.**

![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)
![Python](https://img.shields.io/badge/Python-3.10%20to%203.14-blue.svg)
[![Kiroween 2026](https://img.shields.io/badge/Kiroween-2026-7c3aed.svg)](https://kiroween.devpost.com/)
[![Built with Kiro](https://img.shields.io/badge/Built%20with-Kiro-black.svg)](https://kiro.dev/)

[Quick start](#quick-start) · [How it works](#how-it-works) · [Results](#results) · [Graveyard](#the-graveyard) · [Kiro](#how-we-used-kiro) · [Limitations](#limitations)

</div>

---

## Table of contents

1. [Why Stake](#why-stake)
2. [How it works](#how-it-works)
3. [Quick start](#quick-start)
4. [Usage](#usage)
5. [The Graveyard](#the-graveyard)
6. [Results](#results)
7. [Project structure](#project-structure)
8. [How we used Kiro](#how-we-used-kiro)
9. [Security](#security)
10. [Limitations](#limitations)
11. [Team](#team)
12. [Acknowledgements](#acknowledgements)
13. [License](#license)

## Why Stake

A green test suite does not tell you whether it would catch a real bug. Mutation testing answers that by planting small bugs and checking whether any test fails, but it usually leaves the fix to you. LLMs can write the missing tests, but nobody checks that those tests do anything useful: they may assert nothing, fail on the original code, or pass on the buggy code too.

Stake closes the loop. It finds the bugs your tests miss, asks an LLM to write a test for each one, and **keeps a test only if it is verified** against both the original and the buggy code.

## How it works

```mermaid
flowchart LR
    A["Python file and your tests"] --> B["Mutator: plant small bugs"]
    B --> C["Runner: run your tests on each mutant"]
    C -->|"a test fails"| D["Killed by existing tests"]
    C -->|"all tests pass"| E["Survivor"]
    E --> F["Generator: Gemini writes a test"]
    F --> G{"Verifier: 4 rules"}
    G -->|"all rules pass"| H["Killed by Stake"]
    G -->|"rejected"| I["Rejected, reason saved"]
    D --> J["report.json"]
    H --> J
    I --> J
    J --> K["Graveyard page"]
    J --> L["Mutation score before and after"]
```

1. **Mutator** plants small bugs ("mutants") in one Python file. Four operators: comparison flip, arithmetic swap, numeric tweak, condition negation.
2. **Runner** runs your existing pytest suite against every mutant. Mutants no test catches are the *survivors*.
3. **Generator** asks Gemini to write one new test per survivor.
4. **Verifier** accepts a test only if it passes all four rules below.
5. **Reporter** writes `report.json` with the mutation score before and after.
6. **Graveyard** shows every mutant as a tombstone.

### The Verifier's four rules

```mermaid
flowchart TD
    T["Candidate test"] --> R4{"Calls the target function and has a real assert?"}
    R4 -->|"no"| X["Rejected"]
    R4 -->|"yes"| R1{"Passes on the original code?"}
    R1 -->|"no"| X
    R1 -->|"yes"| R2{"Fails on the mutant with an AssertionError?"}
    R2 -->|"no"| X
    R2 -->|"yes"| R3{"Passes 3 times in a row on the original?"}
    R3 -->|"no"| X
    R3 -->|"yes"| OK["Accepted"]
```

A crash, an import error, `assert True`, or a flaky test never counts as a kill.

## Quick start

```bash
git clone https://github.com/ailanasirai/stake.git
cd stake
python -m pip install -e ".[test]"
python -m pytest -q
```

Try the full pipeline in about a minute **without an API key**, using the built-in mock generator (it returns deliberately weak tests, so you will see rejections, not wins):

```powershell
# Windows PowerShell
$env:STAKE_MOCK = "1"
stake hunt tests/fixtures/calc.py --root tests/fixtures --tests . --timeout 30 --attempts 3 --output report.json
```

```bash
# macOS or Linux
STAKE_MOCK=1 stake hunt tests/fixtures/calc.py --root tests/fixtures --tests . --timeout 30 --attempts 3 --output report.json
```

For real test generation, create a `.env` file at the repo root. It is git-ignored, never commit it:

```
GEMINI_API_KEY=your_key_here
```

Optional: set `GEMINI_MODEL` to choose the Gemini model name.

## Usage

```bash
stake hunt <target.py> [--root ROOT] [--tests TESTS] [--timeout SECONDS] [--attempts N] [--module NAME] [--output report.json]
```

| Option | Meaning |
|---|---|
| `target` | Path to one target Python file |
| `--root` | Project root |
| `--tests` | Test directory (default: `tests/`) |
| `--timeout` | Per-mutant timeout in seconds |
| `--attempts` | Max generation attempts per survivor |
| `--module` | Explicit module name (for nested packages) |
| `--output` | Where to write the report |

`python -m stake.cli hunt ...` works too.

<details>
<summary><b>Report format (<code>report.json</code>)</b></summary>

```json
{
  "target": "calc.py",
  "score_before": 0.0,
  "score_after": 0.667,
  "mutants": [
    {
      "id": "comparison_flip:2:11:0",
      "function": "is_adult",
      "line": 2,
      "operator": "comparison_flip",
      "original": "age >= 18",
      "mutated": "age > 18",
      "status": "killed_by_stake",
      "new_test": "def test_boundary(): ...",
      "rejected_candidates": [{ "reason": "passed on the buggy version" }]
    }
  ]
}
```

Statuses: `killed_by_existing`, `killed_by_stake`, `survived`, `possibly_equivalent`, plus `error` and `timeout` for unresolved runs.

</details>

## The Graveyard

[`graveyard/index.html`](graveyard/index.html) is a single static page. Put it next to a `report.json` and open it to see every mutant as a tombstone, with the original code, the bug, the status, and the test Stake kept. A demo-data button loads [`report.sample.json`](graveyard/report.sample.json), which is made-up sample data and is labelled as such in the page.

> TODO add the live Graveyard link here once GitHub Pages is enabled.

## Results

Honest status: one small demo, plus real-library runs that are still in progress.

| Target | Mutants | Score before | Score after | Notes |
|---|---|---|---|---|
| Demo `is_adult(age)` (toy function, the only existing test checks age 30) | 3 | 0.0% | 66.7% | 2 killed by Stake, 1 survived and is listed as possibly equivalent |
| TODO real function 1 | TODO | TODO | TODO | TODO |
| TODO real function 2 | TODO | TODO | TODO | TODO |

Our sanity gate: on real functions from open-source libraries, the average mutation score should rise by at least 20 points. TODO state whether the gate was met. The libraries are used only as external test subjects and are not included in this repository.

The demo used live Gemini, not the mock generator. A larger model run first returned HTTP 503 for every request, and the smaller `flash-lite` model succeeded, so the demo result depends on the model and on the API being available.

## Project structure

| Path | Purpose |
|---|---|
| [`stake/mutator.py`](stake/mutator.py) | Plants mutants (four operators) |
| [`stake/runner.py`](stake/runner.py) | Runs the existing tests on the baseline and each mutant |
| [`stake/generator.py`](stake/generator.py) | Gemini test generator, with disk cache and a mock mode |
| [`stake/verifier.py`](stake/verifier.py) | The four-rule Verifier |
| [`stake/reporter.py`](stake/reporter.py) | Writes `report.json` and the scores |
| [`stake/cli.py`](stake/cli.py) | The `stake hunt` command |
| [`graveyard/`](graveyard/) | Static Graveyard page and sample data |
| [`tests/`](tests/) | Test suite (248 tests at the time of the last merge) |
| [`.kiro/`](.kiro/) | Specs, steering and hooks |

## How we used Kiro

- **Specs:** [`.kiro/specs/`](.kiro/specs/) holds specs for the mutator and for the runner and CLI. Spec documents for the AI test generator are in review.
- **Steering:** [`.kiro/steering/stake.md`](.kiro/steering/stake.md) holds the project rules.
- **Hook:** [`.kiro/hooks/secret-leak-check.json`](.kiro/hooks/secret-leak-check.json) scans saved Python files for hardcoded Google API keys.
- TODO add the MCP server here only if it is really built.

Parts of the code and documentation were written with AI assistance (Kiro and Claude). Every change was reviewed and tested by the team.

## Security

- The Verifier runs generated tests in a stripped environment. API keys never reach them, only `PATH` and the few system variables Python needs on Windows.
- Verifier module names are validated, so a generated name cannot write outside its temporary folder.
- `.env` and the `.stake_cache/` folder are git-ignored, and a Kiro hook warns about hardcoded keys.

## Limitations

- Only four mutation operators. A function without comparisons, arithmetic, numbers or conditions produces zero mutants (we found this with `outer_product` from more-itertools).
- Python only, and one target file per run.
- Equivalent mutants cannot be told apart from real misses. Stake labels some survivors "possibly equivalent", and at least one in our demo is a real miss.
- The Verifier runs the target as a standalone copy, so modules with heavy dependencies need extra work. Source files in Latin-1 encoding are not handled correctly yet.
- LLM calls cost quota and can fail. We saw HTTP 503 errors from Gemini. TODO update this line when retry with backoff is merged.
- Tested on Windows with Python 3.10 to 3.14, not on other operating systems.

## Team

| Name | Role | GitHub |
|---|---|---|
| Aila Nasir | Team lead: verifier, generator, steering, hooks | [@ailanasirai](https://github.com/ailanasirai) |
| Michael Akinwumi | Mutator, runner, CLI, reporter | [@9jaDevo](https://github.com/9jaDevo) |
| M. Bilal Hussain | Generator specs, retry handling | [@bilalwebs](https://github.com/bilalwebs) |

## Acknowledgements

Open-source libraries used as external test subjects (not included in this repo): [more-itertools](https://github.com/more-itertools/more-itertools), [boltons](https://github.com/mahmoud/boltons) and [simpleeval](https://github.com/danthedeckie/simpleeval). Built for [Kiroween 2026](https://kiroween.devpost.com/).

## License

[MIT](LICENSE)