# Design Document — `mutator` module

## Overview

The `mutator` module is Phase 1 of **Stake**, a Python mutation testing tool built for Kiroween 2026. It accepts a Python source file path, walks the file's abstract syntax tree, and returns a deterministic list of `MutantRecord` objects — one per single-fault mutation. Downstream components (the pytest runner and JSON reporter) consume this list directly; nothing else is in scope here.

The Engine is a pure Python computation: it reads one file, produces a list of records, and writes nothing to disk. Its only dependencies are Python's standard library (`ast`, `copy`, `math`, `dataclasses`, `pathlib`, `typing`). `pytest` and `hypothesis` are dev/test dependencies only.

---

## Architecture

### File layout

```
stake/
├── mutator.py          # entire engine — single module
pyproject.toml          # project metadata; test deps in [project.optional-dependencies] test
tests/
└── test_mutator.py     # unit + Hypothesis property tests
```

A single flat module keeps import paths simple and the codebase easy to audit during the hackathon. If the engine grows beyond ~500 lines it can be split into a `stake/mutator/` package without changing the public API.

### Python Version

**Minimum Python version: 3.10**  
The Engine uses `ast.unparse` (3.9+), `X | Y` union type syntax (3.10+), and `dataclasses` (3.7+). The `pyproject.toml` declares `requires-python = ">=3.10"`. No `match` statements are used in the initial implementation (they are permitted but not required). `typing.Union` is not used; `X | Y` annotation style is used throughout.

### Component diagram

```
┌─────────────────────────────────────────────────────────────────┐
│                         mutator.py                              │
│                                                                 │
│  ┌──────────────┐     ┌──────────────────────────────────────┐  │
│  │SourceParser  │────▶│           ASTWalker                  │  │
│  │              │     │  scope_stack: list[str]              │  │
│  │ parse_source │     │  seen: set[tuple]  (dedup)           │  │
│  │  (path)→AST  │     │  records: list[MutantRecord]         │  │
│  └──────────────┘     │                                      │  │
│                        │  _walk(node)                         │  │
│  ┌──────────────┐     │    ├─ apply ComparisonFlipOperator   │  │
│  │MutantRecord  │◀────│    ├─ apply ArithmeticSwapOperator   │  │
│  │  (dataclass) │     │    ├─ apply NumericTweakOperator     │  │
│  └──────────────┘     │    └─ apply ConditionNegOperator     │  │
│                        └──────────────────────────────────────┘  │
│  ┌────────────────────────────────────┐                          │
│  │   generate_mutants(path, ...) → list[MutantRecord]           │
│  │   (public API — thin orchestrator)                           │
│  └────────────────────────────────────┘                          │
└─────────────────────────────────────────────────────────────────┘
```

Data flow:

```
source_path
     │
     ▼
SourceParser.parse_source()   →  (source_text, ast.Module)
                                      │
                                      ▼
                          compile(source_text, str(path), "exec")
                          [SyntaxError → re-raise with original-file attribution]
                                      │
                                      ▼
                              ASTWalker._walk()
                              (depth-first, left-to-right)
                                      │
                        ┌─────────────┼──────────────────┐
                        ▼             ▼                   ▼
              comparison_flip  arithmetic_swap      …etc…
              operator fn       operator fn
                        │             │
                        └──────┬──────┘
                               ▼
                    _emit_mutant() → MutantRecord
                    (deep-copy, structural path lookup,
                     unparse, compile-verify,
                     dedup, no-op filter)
                               │
                               ▼
                    list[MutantRecord]
```

---

## Components and Interfaces

### `SourceParser`

A thin wrapper (or free function) around `ast.parse`. Its only job is to read the file, honour encoding declarations, and surface the right exception types.

```python
def parse_source(path: Path) -> tuple[str, ast.Module]:
    """
    Read `path` and return (source_text, ast_module).

    Raises:
        FileNotFoundError  — path does not exist
        PermissionError    — file cannot be read
        SyntaxError        — file contains a Python syntax error
    """
```

It calls `open(path, encoding=detected_encoding)` to get the source string, then `ast.parse(source, filename=str(path))`. Encoding detection follows PEP 263: check the first two lines for a coding declaration, fall back to UTF-8 otherwise (using `tokenize.detect_encoding` from the standard library).

`compile()` is never called here — only `ast.parse`. The compile validation step occurs in `generate_mutants` after `parse_source` returns.

### `MutantRecord`

```python
# NodePath: list of (field_name, index_or_None) pairs from Module root to target
NodePath = list[tuple[str, int | None]]

@dataclass
class MutantRecord:
    mutant_id:     str       # "{operator}:{line_number}:{col_offset}:{index}"
    operator:      str       # one of four string literals (see below)
    function_name: str       # innermost enclosing function, or "<module>"
    line_number:   int       # 1-based line of the mutated node
    col_offset:    int       # 0-based column of the mutated node
    original:      str       # ast.unparse of the original node/expression
    mutated:       str       # ast.unparse of the mutated node/expression
    mutated_source: str      # complete valid Python source text of the mutant
    ast_path:      NodePath  # structural path; not in report.json
```

Mapping to `report.json` fields:

| `MutantRecord` field | `report.json` field | Notes                           |
|----------------------|---------------------|---------------------------------|
| `mutant_id`          | `id`                |                                 |
| `function_name`      | `function`          |                                 |
| `line_number`        | `line`              |                                 |
| `operator`           | `operator`          |                                 |
| `original`           | `original`          |                                 |
| `mutated`            | `mutated`           |                                 |
| `col_offset`         | _(internal only)_   | Used by runner; not in JSON     |
| `ast_path`           | _(internal only)_   | Structural path; not in JSON    |
| `mutated_source`     | _(internal only)_   | Injected by runner; not in JSON |

Valid `operator` literals: `"comparison_flip"`, `"arithmetic_swap"`, `"numeric_tweak"`, `"condition_negation"`.

### `NodePath` helpers

```python
# NodePath: list of (field_name, index_or_None) pairs from Module root to target
NodePath = list[tuple[str, int | None]]

def _build_path(root: ast.AST, target: ast.AST) -> NodePath | None:
    """
    DFS search for `target` node identity (not equality) in `root`.
    Returns the path as a list of (field_name, index_or_None) steps,
    or None if not found.
    """

def _node_at_path(root: ast.AST, path: NodePath) -> ast.AST:
    """
    Navigate `root` following `path` and return the node at that location.
    """
```

`_build_path` uses Python identity (`is`) to find the target, so it unambiguously locates the exact node even when multiple nodes share the same `(type, lineno, col_offset)` signature (e.g., the two `BinOp` nodes in `a + b + c`).

### `ASTWalker`

Stateful class that owns the traversal and accumulates `MutantRecord` objects.

```python
class ASTWalker:
    def __init__(self, source: str, is_test_file: bool = False): ...
    def walk(self, tree: ast.Module) -> list[MutantRecord]: ...
    def _walk(self, node: ast.AST) -> None: ...          # recursive
    def _apply_operators(self, node: ast.AST) -> None:   # dispatch
    def _emit(self, operator, node, mutated_node) -> None:
```

### Operator functions

Each operator is a free function (or small callable) that takes the original node and returns a list of `(mutated_node_copy, description)` pairs — or an empty list if the node is not eligible. The walker calls them in a fixed order.

```python
def comparison_flip_mutations(node: ast.AST) -> list[ast.AST]: ...
def arithmetic_swap_mutations(node: ast.AST) -> list[ast.AST]: ...
def numeric_tweak_mutations(node: ast.AST) -> list[ast.AST]: ...
def condition_negation_mutations(
    node: ast.AST, is_test_file: bool
) -> list[ast.AST]: ...
```

### `_is_test_file` helper

```python
def _is_test_file(path: Path) -> bool:
    name = path.name.lower()
    return name.startswith("test_") or name.endswith("_test.py")
```

### Public API

```python
def generate_mutants(
    source_path: Path | str,
    is_test_file: bool | None = None,
) -> list[MutantRecord]:
    """
    Parse `source_path` and return a deterministic list of single-fault
    MutantRecord objects.

    Parameters
    ----------
    source_path : Path or str
        Path to a Python `.py` file.  The file is never modified.
    is_test_file : bool or None
        When None (default), inferred automatically from the filename:
        True if basename matches test_*.py or *_test.py (case-insensitive).
        When explicitly provided, overrides the automatic inference.

    Returns
    -------
    list[MutantRecord]
        Ordered, deduplicated, compile-verified mutant records.

    Raises
    ------
    FileNotFoundError  — path does not exist
    PermissionError    — file is not readable
    SyntaxError        — file contains a Python syntax error (original or mutant)
    """
```

The orchestration logic after `parse_source` returns:

```python
# Validate original source is compilable before generating mutations
try:
    compile(source_text, str(source_path), "exec")
except SyntaxError as e:
    raise SyntaxError(
        f"Original source file '{source_path}' is not compilable: {e}"
    ) from e

# Infer is_test_file if not explicitly provided
if is_test_file is None:
    is_test_file = _is_test_file(Path(source_path))
```

---

## Data Models

The single data model is `MutantRecord` (defined above). No persistent storage, no database schema — the Engine is a pure in-memory computation that returns a Python list.

Operator name constants (avoid magic strings):

```python
OP_COMPARISON_FLIP    = "comparison_flip"
OP_ARITHMETIC_SWAP    = "arithmetic_swap"
OP_NUMERIC_TWEAK      = "numeric_tweak"
OP_CONDITION_NEGATION = "condition_negation"
```

Operator application order (fixed, matches Requirement 9.2):

```
1. comparison_flip
2. arithmetic_swap
3. numeric_tweak
4. condition_negation
```

---

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: Original file preservation

*For any* compilable Python source file, calling `generate_mutants()` on it must leave the file's byte content identical to what it was before the call.

**Validates: Requirements 1.5, 8.3**

---

### Property 2: SyntaxError line number preservation

*For any* string that causes `ast.parse` to raise a `SyntaxError`, calling `generate_mutants()` on a file containing that string must raise a `SyntaxError` whose `lineno` attribute equals the `lineno` of the error raised by `ast.parse` directly.

**Validates: Requirements 1.4**

---

### Property 3: Determinism

*For any* compilable Python source file, calling `generate_mutants()` twice with the same arguments must return lists that are identical in length, in every field value of every record, and in order.

**Validates: Requirements 9.1, 9.2, 9.3**

---

### Property 4: One mutation per mutant (mutation isolation)

*For any* compilable Python source and *for any* `MutantRecord` in the output, navigating to `record.ast_path` in the normalized re-parsed `mutated_source` AST must yield a node that differs from the node at the same path in the normalized original AST, while all other paths must be identical between the two ASTs.

**Validates: Requirements 2.1, 2.2**

---

### Property 5: Mutated source is valid Python

*For any* compilable Python source, `compile(record.mutated_source, "<mutant>", "exec")` must succeed for every `MutantRecord` in the output — no `SyntaxError` or other compile-time exception may be raised.

**Validates: Requirements 8.1, 8.2**

---

### Property 6: Second-order round-trip

*For any* compilable Python source and *for any* `MutantRecord` in the output, `compile(ast.unparse(ast.parse(record.mutated_source)), "<mutant2>", "exec")` must succeed.

**Validates: Requirements 10.2**

---

### Property 7: Parse–unparse round-trip on original source

*For any* compilable Python source string `s`, `ast.dump(ast.parse(ast.unparse(ast.parse(s))))` must equal `ast.dump(ast.parse(s))`.

**Validates: Requirements 10.1**

---

### Property 8: No no-op mutants

*For any* compilable Python source, no `MutantRecord` in the output may have `record.original == record.mutated`.

**Validates: Requirements 12.1**

---

### Property 9: No duplicate mutants

*For any* compilable Python source, all `(operator, ast_path_tuple, mutated)` tuples across the output list must be distinct — no two records share the same tuple.

**Validates: Requirements 12.2**

---

### Property 10: MutantRecord schema completeness

*For any* compilable Python source, every `MutantRecord` in the output must have all fields populated: `mutant_id` and `operator` and `function_name` and `original` and `mutated` and `mutated_source` are non-empty strings; `line_number` is a positive integer; `col_offset` is a non-negative integer; `operator` is one of the four valid literals; `ast_path` is a non-empty list.

**Validates: Requirements 7.1, 7.3, 7.4, 7.5, 7.6**

---

### Property 11: Numeric tweak produces ±1 variants

*For any* Python source containing an `int` or `float` literal that is not a `bool`, the `numeric_tweak` mutants for that literal must include exactly the values `original + 1` and `original − 1` (using `+1.0` / `−1.0` for floats), and no `numeric_tweak` record may have a `mutated` value that is infinite or NaN.

**Validates: Requirements 5.1, 5.2, 12.3**

---

### Property 12: Bool and non-numeric constants excluded from numeric tweak

*For any* Python source whose `Constant` nodes are exclusively `bool`, `str`, `bytes`, or `None` values, the output must contain zero `numeric_tweak` records.

**Validates: Requirements 5.3, 5.4**

---

### Property 13: Negative literal tweak targets the constant value

*For any* Python source containing a negative numeric literal `−N` (a `UnaryOp(USub, Constant(N))`), the `numeric_tweak` mutants for that literal must have values `−(N+1)` and `−(N−1)`, not `−N+1` and `−N−1`.

**Validates: Requirements 5.5, 12.4**

---

### Property 14: Condition negation wraps correctly and unwraps double-negation

*For any* Python source containing `If`, `While`, `Assert`, or `IfExp` nodes whose test is not already a `not(…)` expression, every `condition_negation` mutant for those nodes must have a test that is a `UnaryOp(Not, original_test)`. *For any* node whose test is already a `UnaryOp(Not, inner)`, the mutant's test must be `inner` (double-negation unwrapped).

**Validates: Requirements 6.1, 6.2, 6.3, 6.4, 6.5**

---

### Property 15: Assert negation suppressed in test files

*For any* Python source passed with `is_test_file=True`, no `condition_negation` record in the output may correspond to an `Assert` node.

**Validates: Requirements 6.6**

---

### Property 16: Comparison flip produces the complement operator

*For any* Python source containing a `Compare` node with an operator in the flip set (`<`, `<=`, `>`, `>=`, `==`, `!=`, `is`, `is not`, `in`, `not in`), the `comparison_flip` mutant for that operator position must replace it with exactly its complement, and for a chained comparison with N operators, there must be exactly N `comparison_flip` mutants for that expression.

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7, 3.8, 3.9, 3.10, 3.11**

---

### Property 17: Arithmetic swap produces the complement operator

*For any* Python source containing a `BinOp` node with an operator in the swap set (`+`, `-`, `*`, `/`, `//`, `%`, `**`), the `arithmetic_swap` mutant must replace it with exactly its paired complement.

**Validates: Requirements 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7**

---

## Error Handling

| Situation | Behaviour |
|-----------|-----------|
| `source_path` does not exist | `parse_source` lets `open()` raise `FileNotFoundError`; the message already contains the path. `generate_mutants` does not catch it. |
| `source_path` exists but is unreadable | `open()` raises `PermissionError`; propagated unchanged. |
| File contains a syntax error | `ast.parse` raises `SyntaxError` with `lineno` and message intact; propagated unchanged. `compile()` is not called during ingestion. |
| Original source fails `compile()` | `SyntaxError` raised with message attributing the error to the original file, before any mutation is attempted. |
| `mutated_source` fails `compile()` with `SyntaxError` or `ValueError` | Candidate mutant is dropped; a `DEBUG` log message is emitted with operator, line, and AST path. |
| `mutated_source` triggers any other exception during `compile()` | Exception propagates to the caller unchanged — it indicates an implementation bug. |
| Non-finite float mutation | The candidate mutant is silently dropped before `compile()` is called (checked with `math.isinf` / `math.isnan`). |
| No-op mutation (`original == mutated`) | Dropped after `ast.unparse` comparison; never emitted. |
| Duplicate tuple | Only the first occurrence is kept; subsequent duplicates are dropped. |

The public function `generate_mutants` surfaces only the three parsing/compile errors above. All other filtering is internal and transparent to the caller.

---

## Testing Strategy

### Dual approach

Unit tests cover specific operator mappings, edge cases, and error conditions with concrete examples. Hypothesis property tests verify universal invariants across a wide generated input space. The two layers are complementary: unit tests document intended behaviour; property tests find edge cases the developer did not anticipate.

### Property-based testing library

**[Hypothesis](https://hypothesis.readthedocs.io/)** — the standard Python property testing library. Minimum 100 examples per property (Hypothesis default setting is `max_examples=100`).

Each property test must reference its design property with a comment in this format:

```python
# Feature: mutator, Property N: <property text>
```

### Composite source strategy

Hypothesis cannot generate arbitrary valid Python — `st.text()` rarely produces compilable code. The strategy builds source strings from safe, controlled building blocks:

```python
@composite
def valid_python_source(draw):
    """
    Generates small but varied Python source strings that are
    guaranteed to be compilable. Combines:
      - integer and float literals (including negative via unary -)
      - comparison expressions (all 10 flippable operators)
      - binary arithmetic expressions (all 7 swappable operators)
      - simple if/while/assert/ternary statements
      - top-level and single-level function definitions
    Uses assume(compilable(source)) as a safety net.
    """
```

The strategy never generates arbitrary Unicode strings. It composes small, controlled expression templates with drawn integers/floats/identifiers.

### Unit test targets

Each operator gets its own unit test class:

- `ComparisonFlipTests` — one test per operator mapping (10 cases), plus chained comparison.
  - `test_chained_comparison`: source `def f(a,b,c): return a < b < c` → exactly 2 `comparison_flip` mutants; first mutant replaces the first `<` with `<=` and leaves the second `<` unchanged; second mutant replaces the second `<` with `<=` and leaves the first `<` unchanged.
- `ArithmeticSwapTests` — one test per operator mapping (7 cases).
- `NumericTweakTests` — int tweak, float tweak, bool exclusion, None/str/bytes exclusion, negative literal targeting.
  - `test_zero_int`: source `x = 0` → 2 mutants: `1` and `-1`; neither is a no-op.
  - `test_negative_int`: source `x = -3` (parsed as `UnaryOp(USub, Constant(3))`) → 2 mutants for the `Constant(3)` node: values `4` and `2`, yielding full expressions `-4` and `-2`.
  - `test_large_float_overflow`: source `x = sys.float_info.max` → only the `-1.0` mutant is emitted; the `+1.0` mutant is excluded because it produces `inf`.
  - `test_zero_float`: source `x = 0.0` → 2 mutants: `1.0` and `-1.0`.
- `ConditionNegationTests` — `If`, `While`, `Assert`, `IfExp`, double-negation unwrap, test-file suppression.
- `MutantRecordSchemaTests` — field presence, types, `mutant_id` format, `operator` literal values, `function_name` for top-level vs. nested, `ast_path` is a non-empty list.
- `ErrorHandlingTests` — `FileNotFoundError` with path, `PermissionError` with path, `SyntaxError` passthrough, unreadable file.
- `TestFileDetectionTests` — `_is_test_file("test_foo.py")` → `True`; `_is_test_file("foo_test.py")` → `True`; `_is_test_file("foo.py")` → `False`; `generate_mutants` on a file named `test_foo.py` suppresses assert mutations; `generate_mutants` on a file named `foo_test.py` likewise suppresses assert mutations; `generate_mutants` on `foo.py` enables assert mutations.
- `NestedExpressionTests`:
  - `test_nested_binop_distinct_paths`: source `def f(a,b,c): return a + b + c` → exactly 2 `arithmetic_swap` mutants; each targets a different `BinOp` node as confirmed by distinct `ast_path` values; both mutants produce valid source that differs from the original in exactly one `BinOp` operator.

### Property test targets

| Property | Hypothesis test | Requirement |
|----------|----------------|-------------|
| File preservation | `test_file_not_modified` | 1.5 |
| Determinism | `test_determinism` | 9.1 |
| One mutation per mutant | `test_mutation_isolation` | 2.1 |
| Mutated source compiles | `test_mutated_source_valid` | 8.2 |
| Second-order round-trip | `test_second_order_roundtrip` | 10.2 |
| Parse–unparse round-trip | `test_parse_unparse_roundtrip` | 10.1 |
| No no-op mutants | `test_no_noop_mutants` | 12.1 |
| No duplicate mutants | `test_no_duplicate_mutants` | 12.2 |

---

## Low-Level Design

### Traversal algorithm

The walker performs an explicit depth-first, left-to-right recursive traversal. It does **not** use `ast.walk` (whose traversal order is unspecified).

```python
def _walk(self, node: ast.AST) -> None:
    # 1. Apply all operators to this node (fixed order).
    self._apply_operators(node)

    # 2. Recurse into children in _fields declaration order.
    for field_name in node._fields:
        value = getattr(node, field_name, None)
        if isinstance(value, ast.AST):
            self._walk(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, ast.AST):
                    self._walk(item)
        # Scalars (str, int, None) are skipped.
```

Operators are applied in this fixed sequence during `_apply_operators`:

```python
def _apply_operators(self, node):
    for fn in [
        self._comparison_flip,
        self._arithmetic_swap,
        self._numeric_tweak,
        self._condition_negation,
    ]:
        fn(node)
```

#### Scope tracking (`function_name`)

The walker maintains a `scope_stack: list[str]` that is pushed/popped as `FunctionDef` and `AsyncFunctionDef` nodes are entered and exited.

```python
def _walk(self, node):
    entered_scope = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    if entered_scope:
        self.scope_stack.append(node.name)

    self._apply_operators(node)

    for field_name in node._fields:
        # ... recurse as above ...

    if entered_scope:
        self.scope_stack.pop()

@property
def _current_function(self) -> str:
    return self.scope_stack[-1] if self.scope_stack else "<module>"
```

For nested functions the innermost name is always at the top of the stack, satisfying Requirement 7.6.

---

### Operator implementations

#### Comparison Flip

Targeted node: `ast.Compare`.

```
compare_map = {
    ast.Lt:    ast.LtE,   ast.LtE:   ast.Lt,
    ast.Gt:    ast.GtE,   ast.GtE:   ast.Gt,
    ast.Eq:    ast.NotEq, ast.NotEq: ast.Eq,
    ast.Is:    ast.IsNot, ast.IsNot: ast.Is,
    ast.In:    ast.NotIn, ast.NotIn: ast.In,
}

def _comparison_flip(self, node):
    if not isinstance(node, ast.Compare):
        return
    for idx, op in enumerate(node.ops):
        flip = compare_map.get(type(op))
        if flip is None:
            continue
        mutated = copy.deepcopy(node)
        mutated.ops[idx] = flip()
        self._emit(OP_COMPARISON_FLIP, node, mutated)
```

Each operator in a chained comparison gets its own independent mutation (loop over `node.ops`). No-op detection: `ast.unparse(mutated) == ast.unparse(node)` — impossible here because every flip changes the operator, but the guard runs uniformly.

#### Arithmetic Swap

Targeted node: `ast.BinOp`.

```
arith_map = {
    ast.Add:  ast.Sub,   ast.Sub:   ast.Add,
    ast.Mult: ast.Div,   ast.Div:   ast.Mult,
    ast.FloorDiv: ast.Mod, ast.Mod: ast.FloorDiv,
    ast.Pow:  ast.Mult,
}

def _arithmetic_swap(self, node):
    if not isinstance(node, ast.BinOp):
        return
    swap = arith_map.get(type(node.op))
    if swap is None:
        return
    mutated = copy.deepcopy(node)
    mutated.op = swap()
    self._emit(OP_ARITHMETIC_SWAP, node, mutated)
```

Note `**` → `*` is intentionally one-directional (there is no inverse `*` → `**` in the spec).

#### Numeric Tweak

Targeted node: `ast.Constant` where `isinstance(value, (int, float))` and `not isinstance(value, bool)`.

```
def _numeric_tweak(self, node):
    if not isinstance(node, ast.Constant):
        return
    v = node.value
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return
    for delta in (+1, -1):
        new_v = v + (1 if isinstance(v, int) else 1.0) * (1 if delta > 0 else -1)
        if isinstance(new_v, float) and (math.isinf(new_v) or math.isnan(new_v)):
            continue
        mutated = copy.deepcopy(node)
        mutated.value = new_v
        self._emit(OP_NUMERIC_TWEAK, node, mutated)
```

**Bool exclusion**: `isinstance(v, bool)` checked before `isinstance(v, int)` because `bool` is a subclass of `int`.

**Negative literal (`USub`) handling**: The walker visits the `Constant` child of a `UnaryOp(USub, Constant(N))` during normal traversal. The `Constant` node holds the positive value `N`; the `USub` node is never visited by `_numeric_tweak`. Therefore mutating `N → N+1` naturally produces `-(N+1)` in the reconstructed source, which is the required behaviour.

**Non-finite guard**: checked with `math.isinf` / `math.isnan` before emitting.

#### Condition Negation

Targeted nodes: `ast.If`, `ast.While`, `ast.Assert`, `ast.IfExp`.

```
def _condition_negation(self, node):
    if isinstance(node, (ast.If, ast.While)):
        test = node.test
    elif isinstance(node, ast.Assert):
        if self.is_test_file:
            return          # suppressed in test files
        test = node.test
    elif isinstance(node, ast.IfExp):
        test = node.test
    else:
        return

    # Double-negation unwrap
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        new_test = copy.deepcopy(test.operand)
    else:
        new_test = ast.UnaryOp(op=ast.Not(), operand=copy.deepcopy(test))
        ast.fix_missing_locations(new_test)

    mutated = copy.deepcopy(node)
    mutated.test = new_test
    self._emit(OP_CONDITION_NEGATION, node, mutated)
```

---

### Deduplication and ordering

The walker keeps a `seen: set[tuple]` of `(operator, ast_path_tuple, mutated_unparse)` tuples, where `ast_path_tuple = tuple(ast_path)`. Before appending a record, `_emit` checks membership:

```python
def _emit(self, op_name, original_node, mutated_node):
    orig_str    = ast.unparse(original_node)
    mutated_str = ast.unparse(mutated_node)

    # No-op filter
    if orig_str == mutated_str:
        return

    # Build structural path for this node
    path = _build_path(self.original_tree, original_node)
    if path is None:
        return  # node not found in tree (should not happen)

    ast_path_tuple = tuple(path)
    key = (op_name, ast_path_tuple, mutated_str)

    # Dedup filter
    if key in self.seen:
        return
    self.seen.add(key)

    # Build mutated source
    mutated_source = self._build_source(path, mutated_node, op_name, original_node.lineno)
    if mutated_source is None:         # compile verification failed
        return

    index = len(self.records)
    record = MutantRecord(
        mutant_id     = f"{op_name}:{original_node.lineno}:{original_node.col_offset}:{index}",
        operator      = op_name,
        function_name = self._current_function,
        line_number   = original_node.lineno,
        col_offset    = original_node.col_offset,
        original      = orig_str,
        mutated       = mutated_str,
        mutated_source= mutated_source,
        ast_path      = list(path),
    )
    self.records.append(record)
```

Because `_walk` visits nodes in a fixed depth-first left-to-right order and operators are applied in a fixed sequence, the emission order is fully deterministic.

---

### Mutated source generation

```python
def _build_source(
    self,
    path: NodePath,
    mutated_node: ast.AST,
    op_name: str,
    lineno: int,
) -> str | None:
    # 1. Deep-copy the entire original tree (preserves sibling nodes).
    tree_copy = copy.deepcopy(self.original_tree)

    # 2. Locate the target node in the copy via its structural path.
    target = _node_at_path(tree_copy, path)

    # 3. Replace target with mutated_node (already a deep copy).
    _replace_node(tree_copy, path, mutated_node)

    # 4. Fix any missing locations introduced by synthetic nodes.
    ast.fix_missing_locations(tree_copy)

    # 5. Unparse the modified tree.
    source = ast.unparse(tree_copy)

    # 6. Compile-verify — drop on SyntaxError/ValueError, propagate others.
    try:
        compile(source, "<mutant>", "exec")
    except (SyntaxError, ValueError):
        import logging
        logging.getLogger(__name__).debug(
            "Dropped invalid mutant: op=%s line=%d path=%s",
            op_name, lineno, path
        )
        return None
    # All other exceptions propagate to the caller unchanged

    return source
```

`_node_at_path` navigates the deep-copied tree following the structural path steps. `_replace_node` uses the same path to reach the parent node and reassigns the appropriate field or list index. Because each mutation is applied to a fresh deep-copy of the original tree, mutants never interfere with each other.

**`mutant_id` formula**: `"{operator}:{line_number}:{col_offset}:{index}"` where `index` is the 0-based position in `self.records` at the moment of emission. The index is stable because the emission order is deterministic.

---

### Hypothesis test strategy sketch

```python
from hypothesis import given, settings
from hypothesis.strategies import composite, integers, floats, sampled_from, lists

COMPARE_OPS = ["<", "<=", ">", ">=", "==", "!=", "is", "is not", "in", "not in"]
ARITH_OPS   = ["+", "-", "*", "/", "//", "%", "**"]

@composite
def valid_python_source(draw):
    # Draw small integers and floats for literal generation
    int_val   = draw(integers(min_value=-1000, max_value=1000))
    float_val = draw(floats(min_value=-1000.0, max_value=1000.0,
                             allow_nan=False, allow_infinity=False))
    cmp_op    = draw(sampled_from(COMPARE_OPS))
    arith_op  = draw(sampled_from(ARITH_OPS))
    n_stmts   = draw(integers(min_value=1, max_value=5))

    # Assemble a small module-level function
    lines = [f"def f(x, y):"]
    lines.append(f"    a = {int_val} {arith_op} {float_val}")
    lines.append(f"    if x {cmp_op} y:")
    lines.append(f"        return a")
    lines.append(f"    return {int_val}")
    source = "\n".join(lines)

    # Safety net: skip if somehow not compilable
    try:
        compile(source, "<test>", "exec")
    except SyntaxError:
        assume(False)

    return source
```

**Mutation isolation verification** using the structural AST path approach:

```python
@given(valid_python_source())
@settings(max_examples=100)
def test_mutation_isolation(source):
    # Feature: mutator, Property 4: one mutation per mutant
    records = generate_mutants_from_string(source)
    # Normalize both ASTs to remove location differences
    orig_tree = ast.parse(ast.unparse(ast.parse(source)))
    for record in records:
        mutated_tree = ast.parse(ast.unparse(ast.parse(record.mutated_source)))
        # Navigate to exact mutation site in both trees
        orig_node    = _node_at_path(orig_tree, record.ast_path)
        mutated_node = _node_at_path(mutated_tree, record.ast_path)
        # The node at the path must differ
        assert ast.dump(orig_node) != ast.dump(mutated_node), (
            f"Mutant {record.mutant_id}: node at path is unchanged"
        )
        # All other paths must be identical
        all_orig_paths    = {p: ast.dump(_node_at_path(orig_tree, p))
                              for p in _all_paths(orig_tree)}
        all_mutated_paths = {p: ast.dump(_node_at_path(mutated_tree, p))
                              for p in _all_paths(mutated_tree)}
        differing = {p for p in all_orig_paths
                     if all_orig_paths.get(p) != all_mutated_paths.get(p)}
        # Only the target path (and its ancestors, whose dump includes children)
        # may differ — specifically only paths that are prefixes of or equal to
        # record.ast_path
        unexpected = {p for p in differing
                      if not _is_prefix_or_equal(p, record.ast_path)}
        assert not unexpected, (
            f"Operator {record.operator} changed unexpected paths: {unexpected}"
        )
```

**Note on negative numeric constants**: `UnaryOp(USub, Constant(N))` must be handled by normalizing both ASTs before path navigation — after `ast.unparse → ast.parse`, the `UnaryOp(USub, Constant(N))` representation is stable.

---

## Design Decisions

### Why a single flat `mutator.py` instead of a package?

A hackathon project with ~300–400 lines of logic does not benefit from a package hierarchy. A single file is easier to read, easier to import (`from stake.mutator import generate_mutants`), and faster to audit. If the codebase grows, splitting into `stake/mutator/__init__.py` + `operators.py` + `walker.py` is a one-step refactor with no API change.

### Why `ast.unparse` instead of `asttokens` or source-range replacement?

`ast.unparse` is in the standard library since Python 3.9. `asttokens` is a third-party dependency and would violate Requirement 1.7. Source-range text replacement is fragile (comment positions, encoding offsets). `ast.unparse` produces normalised, compilable source from the modified AST with no external dependency. The trade-off is that `mutated_source` may differ cosmetically from the original (e.g., parentheses added by `unparse`), but it is semantically equivalent and always parseable.

### Why drop (not error) on `SyntaxError`/`ValueError` during compile verification?

A failing mutant is a useless mutant — the runner cannot execute it. Raising an exception would abort the entire Engine run because of one malformed edge case. Silently dropping (with a `DEBUG` log) preserves the useful mutants and keeps the caller's interface simple. Any other exception type (e.g. `MemoryError`, `RecursionError`) propagates unchanged so that implementation bugs remain visible. The contract says the output is a list of valid, executable mutants; a dropped invalid one is simply not in the list.

### Why deep-copy the entire AST for each mutant?

The alternative is to mutate in place and restore after each emission. In-place mutation with rollback is error-prone (forgetting to restore a node corrupts all subsequent mutants). Deep-copying the full tree per mutant is O(n) memory per mutant but the trees are small for typical source files and the operation is fast. This guarantees isolation with no rollback logic.

### Why not use `ast.NodeTransformer`?

`ast.NodeTransformer` visits nodes using `visit_<ClassName>` methods and relies on `generic_visit` for recursive descent. Its traversal order is documented as "in the order of `_fields`" but its behaviour with the scope stack and multi-operator dispatch requires overriding `generic_visit`, which makes the code less obvious. An explicit recursive `_walk` function is shorter, easier to reason about, and gives complete control over traversal order and scope tracking.

### Why track scope with a stack instead of walking up `parent` pointers?

`ast` nodes do not carry parent references. Adding them (via a first pass) is possible but adds complexity. A push/pop scope stack during the single traversal is O(1) per node and requires no pre-pass. For the Engine's purposes (innermost enclosing function name), a stack is the right data structure.

### Why structural AST path instead of `(type, lineno, col_offset)`?

Nested expressions like `a + b + c` produce a left-nested `BinOp(BinOp(a, +, b), +, c)` where the outer `BinOp` and the inner `BinOp` share the same starting line and column. Using `(type, lineno, col_offset)` would match the first node found with that signature, non-deterministically picking the wrong one in some traversal orders. A structural path is unique by construction because it encodes the exact sequence of field accesses from the root.

### Why the Engine must not modify other team members' files

The `report.json` contract fields (`id`, `function`, `line`, `operator`, `original`, `mutated`) are fixed by the team agreement. The Engine's reporter integration is limited to the `MutantRecord` → `report.json` field mapping table. If a shared schema file (e.g., `.kiro/steering/report-contract.md`) is added to the repository, the Engine must be validated against it before any output format change. The Engine's write scope is strictly `stake/mutator.py`, `tests/test_mutator.py`, and `pyproject.toml`.
