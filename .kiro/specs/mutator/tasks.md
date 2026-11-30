# Implementation Plan: `mutator` module

## Overview

Implement the `mutator` module for Stake — a Python AST mutation engine that accepts a `.py` source file and returns a deterministic, deduplicated list of `MutantRecord` objects. The implementation follows the design exactly: a single flat `mutator.py` module, an explicit depth-first walker, four mutation operators, and a Hypothesis + pytest test suite. No third-party libraries are used at runtime.

## Tasks

- [ ] 1. Project scaffolding and file layout
  - Create `stake/mutator.py` as an empty module with a module-level docstring
  - Create `tests/test_mutator.py` as an empty test file
  - Create `pyproject.toml` with minimal metadata, `requires-python = ">=3.10"`, and an empty `[project.optional-dependencies] test` group (populated in task 15)
  - Confirm the directory structure matches the design: `stake/`, `tests/`, `pyproject.toml` at the workspace root
  - _[Req 1.7, 13.1]_

- [ ] 2. `MutantRecord` dataclass and `NodePath` type alias
  - [ ] 2.1 Define the `NodePath` type alias: `list[tuple[str, int | None]]`
  - [ ] 2.2 Define the four operator-name constants: `OP_COMPARISON_FLIP`, `OP_ARITHMETIC_SWAP`, `OP_NUMERIC_TWEAK`, `OP_CONDITION_NEGATION`
  - [ ] 2.3 Implement the `MutantRecord` dataclass with all 9 fields (`mutant_id`, `operator`, `function_name`, `line_number`, `col_offset`, `original`, `mutated`, `mutated_source`, `ast_path`) using `X | Y` union syntax throughout
  - [ ] 2.4 Verify the field types match the schema table in the design (str/int fields; `ast_path: NodePath` is internal, not in `report.json`)
  - _[Req 7.1, 7.2, 7.3, 7.4, 13.3]_

- [ ] 3. `parse_source` with encoding detection and compile validation
  - [ ] 3.1 Implement `parse_source(path: Path) -> tuple[str, ast.Module]` using `tokenize.detect_encoding` to honour PEP 263 encoding declarations before passing the source string to `ast.parse`
  - [ ] 3.2 Let `open()` propagate `FileNotFoundError` and `PermissionError` unchanged (no wrapping)
  - [ ] 3.3 Let `ast.parse` propagate `SyntaxError` unchanged, preserving `lineno` and message
  - [ ] 3.4 Add pre-mutation compile validation in `generate_mutants`: call `compile(source_text, str(source_path), "exec")` and re-raise any `SyntaxError` with an attribution message identifying the original file
  - _[Req 1.1, 1.2, 1.3, 1.4, 1.6, 1.8]_

- [ ] 4. `_is_test_file` helper and automatic detection
  - [ ] 4.1 Implement `_is_test_file(path: Path) -> bool` checking `path.name.lower()` for `test_` prefix or `_test.py` suffix
  - [ ] 4.2 Wire auto-inference into `generate_mutants`: when `is_test_file is None`, set it via `_is_test_file(Path(source_path))`
  - _[Req 6.6]_

- [ ] 5. AST path helpers
  - [ ] 5.1 Implement `_build_path(root: ast.AST, target: ast.AST) -> NodePath | None` using DFS with Python identity (`is`) to locate `target` in `root`; return `None` if not found
  - [ ] 5.2 Implement `_node_at_path(root: ast.AST, path: NodePath) -> ast.AST` navigating each `(field_name, index_or_None)` step in `path`
  - [ ] 5.3 Implement `_replace_node(tree: ast.AST, path: NodePath, replacement: ast.AST) -> None` reaching the parent via `path[:-1]` and assigning the replacement at `path[-1]`
  - [ ] 5.4 Implement `_all_paths(root: ast.AST) -> list[NodePath]` for use in mutation-isolation property tests (returns every reachable structural path in the tree)
  - _[Req 9.4]_

- [ ] 6. `ASTWalker` skeleton: traversal, scope stack, `_emit`, dedup, no-op filter
  - [ ] 6.1 Implement `ASTWalker.__init__` storing `source`, `is_test_file`, `original_tree`, `scope_stack: list[str]`, `seen: set[tuple]`, and `records: list[MutantRecord]`
  - [ ] 6.2 Implement `_walk(node)`: push/pop `scope_stack` for `FunctionDef`/`AsyncFunctionDef`, call `_apply_operators`, then recurse through `node._fields` in declaration order (explicit DFS, not `ast.walk`)
  - [ ] 6.3 Implement `_current_function` property returning `scope_stack[-1]` or `"<module>"`
  - [ ] 6.4 Implement `_emit(op_name, original_node, mutated_node)`: compute `orig_str`/`mutated_str` via `ast.unparse`, apply no-op filter (`orig_str == mutated_str`), call `_build_path`, form dedup key `(op_name, tuple(path), mutated_str)`, check `seen`, call `_build_source`, build and append `MutantRecord`
  - [ ] 6.5 Implement `_build_source(path, mutated_node, op_name, lineno) -> str | None`: deep-copy `original_tree`, locate node via `_node_at_path`, replace via `_replace_node`, call `ast.fix_missing_locations`, unparse, compile-verify catching only `SyntaxError`/`ValueError` (emit `logging.getLogger(__name__).debug(...)` on drop; propagate all other exceptions)
  - [ ] 6.6 Implement `_apply_operators(node)` calling operators in fixed order: comparison flip → arithmetic swap → numeric tweak → condition negation
  - _[Req 2.1, 2.2, 2.3, 7.5, 7.6, 8.1, 8.2, 8.3, 8.4, 9.2, 9.3, 9.4, 12.1, 12.2]_

- [ ] 7. Comparison flip operator
  - [ ] 7.1 Define `compare_map` with all 10 bidirectional pairs: `Lt↔LtE`, `Gt↔GtE`, `Eq↔NotEq`, `Is↔IsNot`, `In↔NotIn`
  - [ ] 7.2 Implement `_comparison_flip(node)`: return immediately if not `ast.Compare`; loop over `node.ops` by index; for each flippable op, deep-copy the Compare node, replace `ops[idx]`, call `_emit`
  - [ ] 7.3 Verify chained comparison: `a < b < c` produces 2 independent mutants, each replacing one operator and leaving the other unchanged
  - _[Req 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7, 3.8, 3.9, 3.10, 3.11]_

- [ ] 8. Arithmetic swap operator
  - [ ] 8.1 Define `arith_map` with pairs `Add↔Sub`, `Mult↔Div`, `FloorDiv↔Mod`, and the one-way mapping `Pow→Mult`
  - [ ] 8.2 Implement `_arithmetic_swap(node)`: return if not `ast.BinOp`; look up `type(node.op)` in `arith_map`; deep-copy, replace `op`, call `_emit`
  - [ ] 8.3 Confirm `**` → `*` is one-directional (no `*` → `**` entry in the map)
  - _[Req 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7]_

- [ ] 9. Numeric tweak operator
  - [ ] 9.1 Implement `_numeric_tweak(node)`: guard with `isinstance(v, bool)` before `isinstance(v, (int, float))` to exclude booleans; iterate `delta in (+1, -1)`
  - [ ] 9.2 Add non-finite guard: check `math.isinf(new_v) or math.isnan(new_v)` and skip that delta without calling `_emit`
  - [ ] 9.3 Use typed deltas: `1` for int, `1.0` for float
  - [ ] 9.4 Verify negative-literal handling: the walker visits the `Constant(N)` child of `UnaryOp(USub, Constant(N))` during normal traversal; no special `UnaryOp` handling is needed — mutating `N` to `N+1` naturally produces `-(N+1)` after unparse
  - [ ] 9.5 Confirm `str`, `bytes`, and `None` constants are skipped by the `isinstance(v, (int, float))` guard
  - _[Req 5.1, 5.2, 5.3, 5.4, 5.5, 12.3, 12.4, 12.5]_

- [ ] 10. Condition negation operator
  - [ ] 10.1 Implement `_condition_negation(node)`: dispatch on `ast.If`, `ast.While`, `ast.Assert`, `ast.IfExp`; return for all other node types
  - [ ] 10.2 Suppress `Assert` mutations when `self.is_test_file is True`
  - [ ] 10.3 Implement double-negation unwrap: if `test` is `UnaryOp(Not, inner)`, set `new_test = copy.deepcopy(test.operand)`; otherwise wrap with `ast.UnaryOp(op=ast.Not(), operand=copy.deepcopy(test))` and call `ast.fix_missing_locations`
  - [ ] 10.4 Deep-copy the entire statement node, assign `mutated.test = new_test`, call `_emit`
  - _[Req 6.1, 6.2, 6.3, 6.4, 6.5, 6.6]_

- [ ] 11. `generate_mutants` public API
  - [ ] 11.1 Implement the full signature: `generate_mutants(source_path: Path | str, is_test_file: bool | None = None) -> list[MutantRecord]`
  - [ ] 11.2 Call `parse_source`, then immediately run `compile(source_text, str(source_path), "exec")` and re-raise `SyntaxError` with attribution; infer `is_test_file` from filename when not provided
  - [ ] 11.3 Instantiate `ASTWalker(source_text, is_test_file)`, call `walker.walk(tree)`, return the resulting list
  - [ ] 11.4 Verify that `FileNotFoundError` and `PermissionError` from `parse_source` propagate unchanged to the caller
  - _[Req 1.1, 1.2, 1.3, 1.4, 1.5, 1.8, 2.3, 9.1]_

- [ ] 12. Checkpoint — wire up and sanity-check
  - Run the test suite with `pytest tests/ -x` and confirm it collects without import errors. Verify `generate_mutants` can be called on a trivial inline source written to a temp file. Ensure all tests pass; ask the user if questions arise.

- [ ] 13. Unit tests — operator test classes
  - [ ] 13.1 Write `ComparisonFlipTests`: one test per operator mapping (10 cases) plus `test_chained_comparison` — source `def f(a,b,c): return a < b < c` must yield exactly 2 `comparison_flip` mutants; first replaces the first `<` with `<=`; second replaces the second `<` with `<=`
    - _[Req 3.1–3.11, 11.10]_
  - [ ] 13.2 Write `ArithmeticSwapTests`: one test per mapping (7 cases including `**` → `*` only); verify `NestedExpressionTests.test_nested_binop_distinct_paths` — source `def f(a,b,c): return a + b + c` yields exactly 2 `arithmetic_swap` mutants with distinct `ast_path` values
    - _[Req 4.1–4.7, 11.7]_
  - [ ] 13.3 Write `NumericTweakTests`: `test_zero_int` (0 → 1 and -1), `test_negative_int` (-3 → -4 and -2), `test_large_float_overflow` (only -1.0 emitted when +1.0 would be inf), `test_zero_float` (0.0 → 1.0 and -1.0), bool exclusion, str/bytes/None exclusion
    - _[Req 5.1–5.5, 11.9]_
  - [ ] 13.4 Write `ConditionNegationTests`: `If`, `While`, `Assert`, `IfExp` happy paths; double-negation unwrap; assert suppressed when `is_test_file=True`; assert enabled when `is_test_file=False`
    - _[Req 6.1–6.6]_
  - [ ] 13.5 Write `MutantRecordSchemaTests`: field presence and types; `mutant_id` matches pattern `"{op}:{line}:{col}:{idx}"`; `operator` is one of four literals; `function_name` is `"<module>"` for top-level code and the function name for nested code; `ast_path` is a non-empty list
    - _[Req 7.1–7.6]_
  - [ ] 13.6 Write `ErrorHandlingTests`: `FileNotFoundError` on missing path; `PermissionError` on unreadable file; `SyntaxError` passthrough with original `lineno` preserved; attribution message present in `SyntaxError` raised for uncompilable original source
    - _[Req 1.2, 1.3, 1.4, 1.8]_
  - [ ] 13.7 Write `TestFileDetectionTests`: `_is_test_file` returns `True` for `test_foo.py` and `foo_test.py`, `False` for `foo.py`; `generate_mutants` on a `test_foo.py`-named temp file suppresses assert mutations; on `foo_test.py` likewise; on `foo.py` assert mutations are present
    - _[Req 6.6, 11.8]_

- [ ] 14. Hypothesis property-based tests
  - [ ] 14.1 Define the `valid_python_source` composite strategy in `test_mutator.py`: draw `int_val`, `float_val`, `cmp_op`, `arith_op`; assemble a small compilable function; use `assume(compilable(source))` as safety net
    - _[Req 11.2]_
  - [ ] 14.2 Write `test_determinism`: call `generate_mutants` twice on a temp file from the same source; assert equal length, field values, and order
    - Comment: `# Feature: mutator, Property 3: Determinism`
    - _[Req 9.1, 9.2, 9.3, 11.2]_
  - [ ] 14.3 Write `test_mutation_isolation`: for each `MutantRecord`, normalize both original and mutated ASTs via `ast.unparse → ast.parse`; navigate to `record.ast_path` in both; assert the node differs; collect all structural paths and assert no path outside `ast_path` (and its ancestors) differs
    - Comment: `# Feature: mutator, Property 4: One mutation per mutant`
    - _[Req 2.1, 2.2, 11.3]_
  - [ ] 14.4 Write `test_mutated_source_valid`: for every `MutantRecord`, assert `compile(record.mutated_source, "<mutant>", "exec")` succeeds
    - Comment: `# Feature: mutator, Property 5: Mutated source is valid Python`
    - _[Req 8.1, 8.2, 11.4]_
  - [ ] 14.5 Write `test_file_not_modified`: record file bytes before call; call `generate_mutants`; assert bytes unchanged
    - Comment: `# Feature: mutator, Property 1: Original file preservation`
    - _[Req 1.5, 8.3, 11.5]_

- [ ] 15. Regression tests: nested expressions, chained comparisons, numeric edge cases
  - [ ] 15.1 Write regression test for `a + b + c` — exactly 2 `arithmetic_swap` mutants with distinct `ast_path` values confirm structural-path deduplication works for nodes sharing `(type, lineno, col_offset)`
    - _[Req 9.4, 11.7]_
  - [ ] 15.2 Write regression test for `a < b < c` — exactly 2 `comparison_flip` mutants; each replaces one `<` with `<=` while leaving the other unchanged
    - _[Req 3.11, 11.10]_
  - [ ] 15.3 Write regression tests for numeric edge cases: `0`, `-3`, `0.0`, and a float near `sys.float_info.max`; assert exact mutated values and that dropped mutants (non-finite) do not appear
    - _[Req 5.1, 5.2, 5.5, 12.3, 12.5, 11.9]_

- [ ] 16. `pyproject.toml` finalisation
  - [ ] 16.1 Set `requires-python = ">=3.10"` in `[project]`
  - [ ] 16.2 Populate `[project.optional-dependencies] test` with `pytest` and `hypothesis`
  - [ ] 16.3 Add minimal project metadata: `name`, `version`, `description`
  - [ ] 16.4 Confirm no runtime dependency on third-party libraries is declared in `[project.dependencies]`
  - _[Req 1.7, 11.6, 13.1, 13.4]_

- [ ] 17. Final checkpoint — full test suite
  - Run `pytest tests/ -v` and confirm all tests pass with no errors or unexpected skips. Ensure all implementation tasks are complete and wired together. Ask the user if questions arise.

## Notes

- All tasks are mandatory; none are marked optional.
- Each task references specific requirement clauses for traceability.
- Checkpoints (tasks 12 and 17) validate incremental progress.
- Hypothesis composite strategy generates only syntactically safe Python — it never draws arbitrary Unicode strings.
- The `_build_source` path uses `_node_at_path` (structural path navigation), not any location-based node search.
- Compile verification in `_build_source` catches only `SyntaxError` and `ValueError`; all other exceptions propagate.
- Python 3.10+ style: use `X | Y` unions, not `Optional[X]` or `Union[X, Y]`.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1"] },
    { "id": 1, "tasks": ["2.1", "2.2"] },
    { "id": 2, "tasks": ["2.3"] },
    { "id": 3, "tasks": ["2.4", "3.1"] },
    { "id": 4, "tasks": ["3.2", "3.3", "3.4", "4.1"] },
    { "id": 5, "tasks": ["4.2", "5.1"] },
    { "id": 6, "tasks": ["5.2", "5.3", "5.4"] },
    { "id": 7, "tasks": ["6.1"] },
    { "id": 8, "tasks": ["6.2", "6.3"] },
    { "id": 9, "tasks": ["6.4", "6.5", "6.6"] },
    { "id": 10, "tasks": ["7.1", "8.1", "9.1", "10.1"] },
    { "id": 11, "tasks": ["7.2", "8.2", "9.2", "10.2"] },
    { "id": 12, "tasks": ["7.3", "8.3", "9.3", "10.3"] },
    { "id": 13, "tasks": ["9.4", "9.5", "10.4"] },
    { "id": 14, "tasks": ["11.1"] },
    { "id": 15, "tasks": ["11.2", "11.3", "11.4"] },
    { "id": 16, "tasks": ["12"] },
    { "id": 17, "tasks": ["13.1", "13.2", "13.3", "13.4", "13.5", "13.6", "13.7"] },
    { "id": 18, "tasks": ["14.1"] },
    { "id": 19, "tasks": ["14.2", "14.3", "14.4", "14.5"] },
    { "id": 20, "tasks": ["15.1", "15.2", "15.3"] },
    { "id": 21, "tasks": ["16.1", "16.2", "16.3", "16.4"] },
    { "id": 22, "tasks": ["17"] }
  ]
}
```
