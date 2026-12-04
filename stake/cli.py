"""CLI entry point for Stake."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from stake.mutator  import generate_mutants
from stake.runner   import BaselineFailureError, run_mutants, validate_inputs
from stake.reporter import write_report

EXCLUDE_DIRS  = {".git", ".kiro", "__pycache__", ".pytest_cache",
                 ".venv", "venv", "env", ".stake_cache"}
EXCLUDE_INFRA = {"mutator.py", "verifier.py", "generator.py", "__init__.py"}


def _discover_targets(directory: Path) -> list[Path]:
    targets = []
    for root, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDE_DIRS and not d.endswith(".egg-info"))
        for fname in sorted(files):
            if not fname.endswith(".py"):
                continue
            if fname in EXCLUDE_INFRA:
                continue
            if fname.startswith("test_") or fname.endswith("_test.py"):
                continue
            targets.append(Path(root) / fname)
    return targets


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stake",
        description="Stake — mutation testing with verified LLM-written tests.",
    )
    sub  = parser.add_subparsers(dest="command")
    hunt = sub.add_parser("hunt", help="Run mutation testing on a target file.")
    hunt.add_argument("target",     help="Path to one target Python file.")
    hunt.add_argument("--root",     default=None,          help="Project root.")
    hunt.add_argument("--tests",    default="tests/",      help="Test directory (default: tests/).")
    hunt.add_argument("--timeout",  type=int, default=30,  help="Per-mutant timeout seconds.")
    hunt.add_argument("--output",   default="report.json", help="Output path.")
    hunt.add_argument("--module",   default=None,          help="Explicit module name.")
    hunt.add_argument("--attempts", type=int, default=3,   help="Max generation attempts.")
    hunt.add_argument("--function", default=None,
                      help="Only mutate this function (regular or async). Default: whole file.")
    return parser


def main() -> None:
    parser = _build_parser()
    args   = parser.parse_args()

    if args.command != "hunt":
        parser.print_help()
        sys.exit(1)

    target_path = Path(args.target).resolve()
    if not target_path.exists():
        print(f"Error: '{args.target}' does not exist.", file=sys.stderr)
        sys.exit(1)

    if target_path.is_dir():
        print("Error: directory targets are unsupported; provide one Python file.", file=sys.stderr)
        sys.exit(1)

    if args.root:
        project_root = Path(args.root).resolve()
    else:
        project_root = target_path.parent.resolve()
        candidate    = target_path.parent
        for _ in range(5):
            if any((candidate / m).exists() for m in
                   ("pyproject.toml", "setup.py", "setup.cfg")):
                project_root = candidate.resolve()
                break
            if candidate.parent == candidate:
                break
            candidate = candidate.parent

    output_path = Path(args.output)
    mock        = os.environ.get("STAKE_MOCK") == "1"

    try:
        target_path, project_root, test_dir = validate_inputs(
            target_path, project_root, args.tests, args.timeout, args.module, args.attempts,
        )
        # Writing a report over source or tests would violate project preservation.
        if output_path.resolve() == target_path or output_path.suffix.lower() in (".py", ".pyw"):
            raise ValueError("report output must not overwrite Python source")
        if output_path.resolve().is_file():
            test_path = project_root / test_dir
            if output_path.resolve() == test_path:
                raise ValueError("output must not overwrite a test file")
        mutants = generate_mutants(target_path, function_name=args.function)
        if args.function and not mutants:
            print(f"Note: function '{args.function}' exists but has no eligible mutations.",
                  file=sys.stderr)
        results = run_mutants(
            mutants,
            target_path  = target_path,
            project_root = project_root,
            test_dir     = test_dir,
            timeout      = args.timeout,
            module_name  = args.module,
            max_attempts = args.attempts,
            mock         = mock,
        )
        write_report(results, target_path, project_root, output_path)
    except BaselineFailureError as exc:
        print(f"Baseline failure: {exc}", file=sys.stderr)
        sys.exit(1)
    except (OSError, SyntaxError, ValueError) as exc:
        # Parser diagnostics may include source contents; print a concise reason.
        message = exc.msg if isinstance(exc, SyntaxError) else str(exc)
        print(f"Error: {message}", file=sys.stderr)
        sys.exit(1)

    total     = len(results)
    killed_ex = sum(1 for r in results if r.status == "killed_by_existing")
    killed_st = sum(1 for r in results if r.status == "killed_by_stake")
    killed    = killed_ex + killed_st
    survived  = sum(r.status in ("survived", "possibly_equivalent") for r in results)
    unresolved = total - killed - survived
    sb        = round(killed_ex / total * 100, 1) if total else 0.0
    sa        = round(killed    / total * 100, 1) if total else 0.0

    print()
    print("=" * 50)
    print(f"Mutants total    : {total}")
    print(f"Killed (existing): {killed_ex}")
    print(f"Killed (by Stake): {killed_st}")
    print(f"Survived         : {survived}")
    print(f"Unresolved       : {unresolved}")
    print(f"Score before     : {sb}%")
    print(f"Score after      : {sa}%")
    print(f"Report           : {output_path}")
    print("=" * 50)
    sys.exit(1 if unresolved else 0)


if __name__ == "__main__":
    main()
