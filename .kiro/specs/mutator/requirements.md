# Requirements Document

## Introduction

The `mutator` module is Phase 1 of **Stake**, an open-source Python mutation testing tool. It implements a Python AST mutation engine that accepts a Python source file, walks the abstract syntax tree, and generates a deterministic list of single-fault mutants — one mutation per mutant. Each mutant record carries the information the downstream pytest runner needs to inject and evaluate the mutant, and together all records form the `report.json` contract that other Stake modules build against.

This spec covers the mutation engine only. The pytest runner, CLI, JSON reporter, and Graveyard frontend are separate phases and out of scope here.

## Glossary

- **Engine**: The `mutator` module that parses Python source, walks the AST, and produces mutant records.
- **Source_File**: A Python `.py` file supplied as input to the Engine. The Engine treats it as read-only; the original content on disk is never altered.
- **AST**: The abstract syntax tree produced by Python's built-in `ast` module.
- **Mutant**: A single-fault variant of the source program, produced by applying exactly one mutation operator to exactly one AST node.
- **Mutation_Operator**: A named transformation rule applied to a specific category of AST node (comparison flip, arithmetic swap, numeric tweak, condition negation).
- **Mutant_Record**: A structured data object describing one Mutant. It is the unit of output consumed by the pytest runner and written into `report.json`.
- **Mutant_ID**: A stable, unique string identifier for a Mutant_Record within a single Engine run, derived deterministically from the source content and mutation site.
- **Function_Context**: The name of the innermost enclosing function or method definition at the mutation site. Equals `"<module>"` for top-level code.
- **Original**: A string representation of the AST node before mutation.
- **Mutated**: A string representation of the AST node after mutation.
- **Mutated_Source**: The complete Python source text produced by applying one Mutant to the Source_File. Must be syntactically valid Python.
- **Deterministic_Output**: Given identical Source_File content, the Engine always produces the same ordered list of Mutant_Records.
- **Comparison_Flip_Operator**: The mutation rule that swaps one comparison operator for its counterpart.
- **Arithmetic_Swap_Operator**: The mutation rule that swaps one binary arithmetic operator for its counterpart.
- **Numeric_Tweak_Operator**: The mutation rule that increments or decrements an integer or float literal by 1.
- **Condition_Negation_Operator**: The mutation rule that wraps a boolean sub-expression in `not (...)`.
- **Runner**: The pytest runner module (a separate Stake component) that iterates over Mutant_Records and executes each Mutated_Source against the test suite.
- **Report**: The `report.json` file written by the reporter module (a separate Stake component) using Mutant_Records produced by the Engine. The shared contract fields (`id`, `function`, `line`, `operator`, `original`, `mutated`) are fixed and must not be changed by this or any other module.

---

## Requirements

### Requirement 1: Source File Ingestion

**User Story:** As a Runner, I want the Engine to accept a Python source file path and return its AST, so that subsequent mutation steps have a well-formed tree to operate on.

#### Acceptance Criteria

1. WHEN a valid Python source file path is provided, THE Engine SHALL parse the file using Python's built-in `ast.parse` for syntactic analysis and SHALL NOT invoke `compile()` during the ingestion step.
2. WHEN the provided path does not exist, THE Engine SHALL raise a `FileNotFoundError` with a message that includes the provided path.
3. WHEN the provided file exists but cannot be read due to insufficient permissions, THE Engine SHALL raise a `PermissionError` with a message that includes the provided path.
4. WHEN the provided file contains a Python syntax error, THE Engine SHALL raise a `SyntaxError` that preserves the original error message and line number from the `ast` parser.
5. THE Engine SHALL treat the Source_File as read-only and SHALL NOT write to, truncate, or modify the file at any point during parsing or mutation.
6. THE Engine SHALL support standard Python source encoding declarations (PEP 263, e.g. `# -*- coding: utf-8 -*-`) by reading the file with the declared encoding before passing the source string to `ast.parse`.
7. THE Engine SHALL use only the Python standard library for all parsing and mutation operations and SHALL NOT import any third-party AST library. `pytest` and `hypothesis` are permitted as development and testing dependencies and SHALL be declared in the project's test-dependency group (e.g. `[project.optional-dependencies] test` in `pyproject.toml`).
8. BEFORE generating any mutations, THE Engine SHALL verify that the original source is compilable by calling `compile(source_text, str(path), "exec")`. IF this call raises `SyntaxError`, THEN THE Engine SHALL raise it immediately with the original error preserved, clearly attributing the error to the original source file and not to a generated mutant.

---

### Requirement 2: Mutant Generation — One Mutation Per Mutant

**User Story:** As a Runner, I want each Mutant to contain exactly one change relative to the original source, so that a test failure can be attributed unambiguously to a single mutation site.

#### Acceptance Criteria

1. WHEN the Engine generates a Mutant, THE Engine SHALL apply exactly one Mutation_Operator to exactly one AST node, leaving all other nodes unchanged.
2. THE Engine SHALL NOT bundle two or more mutations into a single Mutant.
3. WHEN the Engine walks the AST, THE Engine SHALL generate one Mutant per applicable operator–node pair, visiting every eligible node in the tree.

---

### Requirement 3: Comparison Flip Operator

**User Story:** As a tester, I want comparison operators to be systematically swapped, so that off-by-one relational logic errors are exposed.

#### Acceptance Criteria

1. WHEN the Engine encounters a `Compare` node whose operator is `<`, THE Comparison_Flip_Operator SHALL produce one Mutant replacing `<` with `<=`.
2. WHEN the Engine encounters a `Compare` node whose operator is `<=`, THE Comparison_Flip_Operator SHALL produce one Mutant replacing `<=` with `<`.
3. WHEN the Engine encounters a `Compare` node whose operator is `>`, THE Comparison_Flip_Operator SHALL produce one Mutant replacing `>` with `>=`.
4. WHEN the Engine encounters a `Compare` node whose operator is `>=`, THE Comparison_Flip_Operator SHALL produce one Mutant replacing `>=` with `>`.
5. WHEN the Engine encounters a `Compare` node whose operator is `==`, THE Comparison_Flip_Operator SHALL produce one Mutant replacing `==` with `!=`.
6. WHEN the Engine encounters a `Compare` node whose operator is `!=`, THE Comparison_Flip_Operator SHALL produce one Mutant replacing `!=` with `==`.
7. WHEN the Engine encounters a `Compare` node whose operator is `is`, THE Comparison_Flip_Operator SHALL produce one Mutant replacing `is` with `is not`.
8. WHEN the Engine encounters a `Compare` node whose operator is `is not`, THE Comparison_Flip_Operator SHALL produce one Mutant replacing `is not` with `is`.
9. WHEN the Engine encounters a `Compare` node whose operator is `in`, THE Comparison_Flip_Operator SHALL produce one Mutant replacing `in` with `not in`.
10. WHEN the Engine encounters a `Compare` node whose operator is `not in`, THE Comparison_Flip_Operator SHALL produce one Mutant replacing `not in` with `in`.
11. WHEN a `Compare` node contains multiple comparators (chained comparisons), THE Comparison_Flip_Operator SHALL generate one separate Mutant for each individual operator in the chain.

---

### Requirement 4: Arithmetic Swap Operator

**User Story:** As a tester, I want arithmetic operators to be swapped pairwise, so that sign errors and precedence mistakes are exposed.

#### Acceptance Criteria

1. WHEN the Engine encounters a `BinOp` node whose operator is `+`, THE Arithmetic_Swap_Operator SHALL produce one Mutant replacing `+` with `-`.
2. WHEN the Engine encounters a `BinOp` node whose operator is `-`, THE Arithmetic_Swap_Operator SHALL produce one Mutant replacing `-` with `+`.
3. WHEN the Engine encounters a `BinOp` node whose operator is `*`, THE Arithmetic_Swap_Operator SHALL produce one Mutant replacing `*` with `/`.
4. WHEN the Engine encounters a `BinOp` node whose operator is `/`, THE Arithmetic_Swap_Operator SHALL produce one Mutant replacing `/` with `*`.
5. WHEN the Engine encounters a `BinOp` node whose operator is `//`, THE Arithmetic_Swap_Operator SHALL produce one Mutant replacing `//` with `%`.
6. WHEN the Engine encounters a `BinOp` node whose operator is `%`, THE Arithmetic_Swap_Operator SHALL produce one Mutant replacing `%` with `//`.
7. WHEN the Engine encounters a `BinOp` node whose operator is `**`, THE Arithmetic_Swap_Operator SHALL produce one Mutant replacing `**` with `*`.

---

### Requirement 5: Numeric Constant Tweak Operator

**User Story:** As a tester, I want integer and float literals to be nudged by one unit in both directions, so that boundary condition errors are exposed.

#### Acceptance Criteria

1. WHEN the Engine encounters a `Constant` node whose value is an `int`, THE Numeric_Tweak_Operator SHALL produce two Mutants: one replacing the value with `value + 1` and one replacing the value with `value - 1`.
2. WHEN the Engine encounters a `Constant` node whose value is a `float`, THE Numeric_Tweak_Operator SHALL produce two Mutants: one replacing the value with `value + 1.0` and one replacing the value with `value - 1.0`.
3. THE Numeric_Tweak_Operator SHALL NOT mutate `bool` literals (`True`, `False`), because `bool` is a subtype of `int` in Python.
4. THE Numeric_Tweak_Operator SHALL NOT mutate string, bytes, or `None` constants.
5. WHEN a numeric constant appears as the operand of a unary `-` (i.e., a negative literal), THE Numeric_Tweak_Operator SHALL mutate the constant value itself, not the enclosing unary expression.
6. WHEN the Numeric_Tweak_Operator produces a negative value from a non-negative constant (for example `0` becomes `-1`, or `0.5` becomes `-0.5`), THE Numeric_Tweak_Operator SHALL emit the value as a unary minus applied to the positive magnitude (`UnaryOp(USub, Constant(magnitude))`), the structure Python's parser produces for a negative literal, and SHALL NOT emit a negative `Constant` node.
7. THE Mutated_Source of such a mutant SHALL preserve the intended precedence. For example, a mutant of `0 ** 2` SHALL unparse as `(-1) ** 2` and SHALL NOT unparse as `-1 ** 2`; a mutant of `0 .bit_length()` SHALL unparse as `(-1).bit_length()`.
8. THE `mutated` text of such a mutant SHALL remain the unparsed constant (for example `-1`).

**Note:** `ast.unparse` does not parenthesize a negative `Constant`, so a bare `Constant(-1)` as the left operand of `**` or the base of an attribute access changes meaning. Reproduced on `0 ** 2`, `0.5 ** 2`, `0 .bit_length()` and `0.5 .is_integer()`. Regression tests: `tests/test_numeric_tweak_negative.py`.

---

### Requirement 6: Condition Negation Operator

**User Story:** As a tester, I want boolean conditions to be negated, so that inverted logic errors in control flow are exposed.

#### Acceptance Criteria

1. WHEN the Engine encounters an `If` statement, THE Condition_Negation_Operator SHALL produce one Mutant wrapping the test expression in `not (...)`.
2. WHEN the Engine encounters a `While` statement, THE Condition_Negation_Operator SHALL produce one Mutant wrapping the test expression in `not (...)`.
3. WHEN the Engine encounters an `Assert` statement, THE Condition_Negation_Operator SHALL produce one Mutant wrapping the test expression in `not (...)`.
4. WHEN the Engine encounters an `IfExp` (ternary expression), THE Condition_Negation_Operator SHALL produce one Mutant wrapping the test expression in `not (...)`.
5. WHEN a condition is already a `UnaryOp` with operator `Not`, THE Condition_Negation_Operator SHALL unwrap the existing negation rather than double-negate, producing the inner expression as the Mutant.
6. THE Engine SHALL automatically recognise conventional Python test filenames. A file is considered a test file if its basename matches `test_*.py` or `*_test.py` (case-insensitive on case-insensitive filesystems). THE Engine SHALL determine `is_test_file` automatically from the `source_path` filename when `is_test_file` is not explicitly provided, so that the future Runner need not pass this flag manually. WHEN `is_test_file` is `True` (whether automatically inferred or explicitly set), THE Condition_Negation_Operator SHALL NOT mutate `Assert` statements.

---

### Requirement 7: Mutant Record Schema

**User Story:** As a Runner and as a Report writer, I want each Mutant to carry a consistent, documented set of fields, so that I can inject and report mutations without coupling to Engine internals.

#### Acceptance Criteria

1. THE Engine SHALL produce each Mutant_Record as a Python dataclass or named dict with the following fields:

   | Field           | Type   | Description |
   |-----------------|--------|-------------|
   | `mutant_id`     | `str`  | Deterministic unique identifier for this mutant within the run (e.g. `"{operator}:{line}:{col_offset}:{index}"`) |
   | `operator`      | `str`  | Mutation operator name: one of `"comparison_flip"`, `"arithmetic_swap"`, `"numeric_tweak"`, `"condition_negation"` |
   | `function_name` | `str`  | Name of the enclosing function or method; `"<module>"` for top-level code |
   | `line_number`   | `int`  | 1-based line number of the mutated AST node |
   | `col_offset`    | `int`  | 0-based column offset of the mutated AST node |
   | `original`      | `str`  | `ast.unparse` representation of the original node or expression |
   | `mutated`       | `str`  | `ast.unparse` representation of the mutated node or expression |
   | `mutated_source`| `str`  | Complete Python source text of the Mutant as a valid Python string |

2. THE Engine SHALL conform to the shared `report.json` contract. The contract field names are fixed and SHALL NOT be changed by the Engine or any other module. The mapping between internal Mutant_Record fields and `report.json` fields is:

   | Internal field   | report.json field |
   |------------------|-------------------|
   | `mutant_id`      | `id`              |
   | `function_name`  | `function`        |
   | `line_number`    | `line`            |
   | `operator`       | `operator`        |
   | `original`       | `original`        |
   | `mutated`        | `mutated`         |

   Internal fields `col_offset` and `mutated_source` are used by the Engine and Runner but do not appear in `report.json`.

3. THE Engine SHALL set `mutant_id` using the pattern `"{operator}:{line_number}:{col_offset}:{index}"` where `index` is the 0-based position of the mutant in the ordered output list.
4. THE Engine SHALL set `operator` to exactly one of the four string literals: `"comparison_flip"`, `"arithmetic_swap"`, `"numeric_tweak"`, `"condition_negation"`.
5. THE Engine SHALL set `function_name` to `"<module>"` for any mutation site that is not enclosed within a `FunctionDef` or `AsyncFunctionDef` node.
6. THE Engine SHALL set `function_name` to the name of the innermost enclosing `FunctionDef` or `AsyncFunctionDef` when the mutation site is inside a nested function.
7. THE Engine SHALL check for the existence of a shared `report.json` schema or steering file in the repository (e.g. `.kiro/steering/report-contract.md` or similar) before finalising its output format. IF such a file exists, THEN the Engine's field mapping SHALL conform to it. THE Engine SHALL NOT modify any file outside `stake/mutator.py`, `tests/test_mutator.py`, and `pyproject.toml`. THE Engine SHALL NOT alter any other team member's module, schema, or configuration file.

---

### Requirement 8: Mutated Source Validity

**User Story:** As a Runner, I want every Mutated_Source string to be valid Python, so that the Runner can compile and execute it without an unexpected `SyntaxError`.

#### Acceptance Criteria

1. WHEN the Engine produces a Mutant, THE Engine SHALL generate the Mutated_Source using `ast.unparse` on the modified AST tree.
2. THE Engine SHALL verify each Mutated_Source by calling `compile(mutated_source, "<mutant>", "exec")`. IF compilation raises `SyntaxError` or `ValueError`, THEN THE Engine SHALL exclude the candidate mutant from the output and SHALL emit a debug-level log message identifying the dropped mutant (operator, line, path). Any other exception type (e.g. `MemoryError`, `RecursionError`, unexpected `TypeError`) SHALL propagate to the caller unchanged so that implementation errors remain visible. Excluded invalid candidates SHALL NOT appear in the output list.
3. THE Engine SHALL NOT modify the Source_File on disk when generating Mutated_Source strings.
4. THE Engine SHALL produce the Mutated_Source by deep-copying the parsed AST before applying mutations, so that successive mutant generations do not interfere with each other.

---

### Requirement 9: Deterministic Output

**User Story:** As a CI pipeline, I want the Engine to produce the same ordered mutant list every time it runs against the same source file, so that mutant IDs are stable across runs and results are reproducible.

#### Acceptance Criteria

1. WHEN the Engine is called twice with the same Source_File content, THE Engine SHALL return a Mutant_Record list that is identical in length, field values, and order on both calls.
2. THE Engine SHALL implement its own explicit depth-first, left-to-right recursive traversal of the AST, visiting child nodes in the order they appear in `node._fields`. The Engine SHALL NOT rely on `ast.walk` for traversal order. The Engine SHALL apply operators in the fixed sequence: `comparison_flip`, `arithmetic_swap`, `numeric_tweak`, `condition_negation`.
3. THE Engine SHALL NOT use any randomised or hash-order-dependent data structure to determine traversal order or operator application order.
4. THE Engine SHALL identify each mutation target by a deterministic structural AST path — a sequence of `(field_name, list_index_or_None)` pairs that traces the path from the root `Module` node to the target node through `node._fields` and list positions. This path SHALL be used for locating the node in a deep-copied tree and SHALL replace any identification method based solely on `(type, lineno, col_offset)`. WHEN two nodes have identical `(type, lineno, col_offset)` values (e.g., nested `BinOp` nodes in `a + b + c`), their structural paths SHALL be distinct.

---

### Requirement 10: Parser Round-Trip Integrity

**User Story:** As a tester, I want the Engine's AST parse-unparse cycle to preserve program semantics, so that unparsed mutants behave as intended and round-trip testing is reliable.

#### Acceptance Criteria

1. WHEN the Engine parses a Source_File and immediately unparses the unmodified AST, THE Engine SHALL produce a string that, when re-parsed, yields an AST equivalent to the original (round-trip property: `ast.dump(ast.parse(ast.unparse(ast.parse(source)))) == ast.dump(ast.parse(source))`).
2. FOR ALL Mutant_Records produced by the Engine, re-parsing the `mutated_source` field and unparsing it again SHALL produce a string that compiles without error (second-order round-trip).

---

### Requirement 11: Unit and Property-Based Test Coverage

**User Story:** As a contributor, I want comprehensive automated tests for the Engine, so that regressions are caught immediately and the Engine is trustworthy for the hackathon demo.

#### Acceptance Criteria

1. THE test suite SHALL include unit tests for each of the four Mutation_Operators, covering at least: the happy path for each operator mapping, chained comparison nodes, `bool` exclusion for `numeric_tweak`, double-negation unwrap for `condition_negation`, and top-level vs. nested function context for `function_name`.
2. THE test suite SHALL include a Hypothesis property-based test asserting that for all bounded, valid, compilable Python source strings generated by a Hypothesis composite strategy (producing syntactically correct Python using `hypothesis.strategies` primitives such as small functions, integer and float literals, comparison expressions, and arithmetic expressions — the strategy SHALL NOT generate arbitrary Unicode strings), calling the Engine twice produces identical Mutant_Record lists (determinism property).
3. THE test suite SHALL include a Hypothesis property-based test asserting the mutation-isolation invariant: for each `MutantRecord`, re-parse `mutated_source` and re-parse the original source; then, using the structural AST path recorded for the mutant, navigate to the exact node in both ASTs and assert that (a) the node at that path in the mutated AST differs from the node at that path in the original AST in a way consistent with the stated operator, and (b) all nodes at all other structural paths are identical between the two ASTs. The test SHALL handle negative numeric constants (`UnaryOp(USub, Constant(N))`) and AST round-trip normalization correctly — specifically, it SHALL normalize both ASTs via `ast.unparse` → `ast.parse` before comparison to eliminate whitespace and location differences.
4. THE test suite SHALL include a Hypothesis property-based test asserting that for all bounded, valid, compilable Python source strings generated by the same composite strategy, every `mutated_source` in the output compiles without a `SyntaxError` (valid Python syntax property).
5. THE test suite SHALL include a Hypothesis property-based test asserting that for all Source_File paths passed to the Engine, the file at that path has identical content before and after the Engine call (original file preservation property).
6. THE test suite SHALL declare `pytest` and `hypothesis` as development and testing dependencies in the project's test-dependency group (e.g. `[project.optional-dependencies] test` in `pyproject.toml`). The runtime Engine SHALL use only the Python standard library.
7. THE test suite SHALL include regression tests that verify correct mutation of nested expressions containing nodes with identical `lineno` and `col_offset` values, such as `a + b + c` (two `BinOp` nodes where the outer starts at the same position as the left operand sub-expression).
8. THE test suite SHALL include unit tests that verify automatic test-file detection: (a) a file named `test_foo.py` must have `is_test_file` inferred as `True` and assert mutations suppressed; (b) a file named `foo_test.py` must likewise suppress assert mutations; (c) a file named `foo.py` must have assert mutations enabled.
9. THE test suite SHALL include explicit regression unit tests for the Numeric_Tweak_Operator covering: integer zero (`0`) must produce `1` and `-1`, neither of which is a no-op; negative integers (e.g. `-3` via `UnaryOp(USub, Constant(3))`) must produce `-(3+1) = -4` and `-(3-1) = -2`; very large floats near `sys.float_info.max` where the `+1.0` variant must be excluded if it produces `inf` and the `-1.0` variant must be included; float `0.0` must produce `1.0` and `-1.0`.
10. THE test suite SHALL include a unit test for a chained comparison `a < b < c`: it must produce exactly 2 `comparison_flip` mutants (one per operator), and the mutants must replace `<` with `<=` at the correct chain position, leaving the other operator unchanged.

---

### Requirement 12: Mutation Output Filtering

**User Story:** As a Runner, I want the Engine to exclude no-op, duplicate, and non-finite mutations from its output, so that every Mutant_Record in the list represents a meaningful, unique, and valid change.

#### Acceptance Criteria

1. THE Engine SHALL exclude any mutation where `ast.unparse(mutated_node) == ast.unparse(original_node)` (no-op mutation exclusion). A mutation is a no-op when the unparse representation of the mutated node is identical to that of the original node after AST round-trip normalization.
2. THE Engine SHALL exclude duplicate Mutant_Records: if the same `(operator, line_number, col_offset, mutated)` tuple would appear more than once in the output, only the first occurrence SHALL be included.
3. WHEN applying the Numeric_Tweak_Operator to a `float` constant, THE Engine SHALL exclude any mutation that would produce a non-finite value (i.e. `math.isinf(result)` or `math.isnan(result)` is `True`).
4. WHEN a numeric literal appears as the operand of a `UnaryOp` node with operator `USub` (a negative literal such as `-3`), THE Numeric_Tweak_Operator SHALL mutate the numeric `Constant` node's value directly, so that `-3` produces `-(3+1)` = `-4` and `-(3-1)` = `-2`, rather than mutating the enclosing `UnaryOp` node.
5. WHEN the Numeric_Tweak_Operator generates a mutated value that is numerically equal to the original value (e.g. due to floating-point precision loss for very large floats), THE Engine SHALL exclude that mutation as a no-op via the `ast.unparse` equality check defined in criterion 1.

---

### Requirement 13: Python Version Compatibility

**User Story:** As a contributor, I want the project to declare its minimum supported Python version, so that all language features used are available and type annotations are compatible.

#### Acceptance Criteria

1. THE project SHALL declare `requires-python = ">=3.10"` in `pyproject.toml`, unless the shared repository's `pyproject.toml` specifies a different version, in which case that version takes precedence.
2. THE Engine SHALL use only language features and standard library APIs available in Python 3.10 and later. In particular: `ast.unparse` (available since 3.9), `match` statements (available since 3.10), `X | Y` union type annotation syntax (available since 3.10), and `dataclasses` (available since 3.7) are all permitted.
3. THE type annotations in `mutator.py` SHALL use `X | Y` union syntax rather than `typing.Union[X, Y]`, consistent with Python 3.10+ style.
4. THE test suite SHALL be runnable under Python 3.10 and later without modification.
