"""AST mutation engine for Stake."""

import ast
import copy
import math
import logging
import os
import keyword
import tokenize
from pathlib import Path
from dataclasses import dataclass

# NodePath: sequence of (field_name, list_index_or_None) steps from Module root to a node
NodePath = list[tuple[str, int | None]]

OP_COMPARISON_FLIP    = "comparison_flip"
OP_ARITHMETIC_SWAP    = "arithmetic_swap"
OP_NUMERIC_TWEAK      = "numeric_tweak"
OP_CONDITION_NEGATION = "condition_negation"


@dataclass
class MutantRecord:
    """A single-fault mutant produced by the mutation engine.

    report.json field mapping:
        mutant_id      -> id
        function_name  -> function
        line_number    -> line
        operator       -> operator
        original       -> original
        mutated        -> mutated
    Internal fields (not in report.json): col_offset, ast_path, mutated_source
    """
    mutant_id:      str       # "{operator}:{line}:{col}:{index}"
    operator:       str       # one of the four OP_* constants
    function_name:  str       # innermost enclosing function or "<module>"
    line_number:    int       # 1-based line of the mutated AST node
    col_offset:     int       # 0-based column offset
    original:       str       # ast.unparse of original node
    mutated:        str       # ast.unparse of mutated node
    mutated_source: str       # complete valid Python source of this mutant
    ast_path:       NodePath  # structural path from Module root to mutated node (internal)


def parse_source(path: Path) -> tuple[str, ast.Module]:
    """Read *path* and return (source_text, ast_module).

    Honours PEP 263 encoding declarations via tokenize.detect_encoding.

    Raises:
        FileNotFoundError  — path does not exist (propagated from open())
        PermissionError    — file cannot be read (propagated from open())
        SyntaxError        — file contains a Python syntax error (from ast.parse)
    """
    with open(path, "rb") as raw:
        encoding = tokenize.detect_encoding(raw.readline)[0]
    with open(path, encoding=encoding) as fh:
        source = fh.read()
    tree = ast.parse(source, filename=str(path))
    return source, tree


def _is_test_file(path: Path) -> bool:
    """Return True if *path* follows the conventional Python test filename pattern."""
    name = os.path.normcase(path.name)
    return (name.startswith("test_") and name.endswith(".py")) or name.endswith("_test.py")


def _build_path(root: ast.AST, target: ast.AST) -> NodePath | None:
    """Return the structural path from *root* to *target* (by identity), or None.

    The path is a list of (field_name, index_or_None) steps. For a field that
    holds a single AST node the index is None; for a field that holds a list
    the index is the integer position of the child.
    """
    if root is target:
        return []

    for field_name in root._fields:
        value = getattr(root, field_name, None)
        if isinstance(value, ast.AST):
            result = _build_path(value, target)
            if result is not None:
                return [(field_name, None)] + result
        elif isinstance(value, list):
            for idx, item in enumerate(value):
                if isinstance(item, ast.AST):
                    result = _build_path(item, target)
                    if result is not None:
                        return [(field_name, idx)] + result
    return None


def _node_at_path(root: ast.AST, path: NodePath) -> ast.AST:
    """Navigate *root* by following each step in *path* and return the node found."""
    node = root
    for field_name, index in path:
        value = getattr(node, field_name)
        if index is None:
            node = value
        else:
            node = value[index]
    return node


def _replace_node(tree: ast.AST, path: NodePath, replacement: ast.AST) -> None:
    """Replace the node at *path* in *tree* with *replacement* (mutates *tree* in place)."""
    if not path:
        raise ValueError("Cannot replace the root node")
    parent = _node_at_path(tree, path[:-1])
    field_name, index = path[-1]
    if index is None:
        setattr(parent, field_name, replacement)
    else:
        getattr(parent, field_name)[index] = replacement


def _all_paths(root: ast.AST, _prefix: NodePath | None = None) -> list[NodePath]:
    """Return every structural NodePath reachable from *root* (including the empty root path)."""
    if _prefix is None:
        _prefix = []
    paths: list[NodePath] = [list(_prefix)]
    for field_name in root._fields:
        value = getattr(root, field_name, None)
        if isinstance(value, ast.AST):
            paths.extend(_all_paths(value, _prefix + [(field_name, None)]))
        elif isinstance(value, list):
            for idx, item in enumerate(value):
                if isinstance(item, ast.AST):
                    paths.extend(_all_paths(item, _prefix + [(field_name, idx)]))
    return paths


# ---------------------------------------------------------------------------
# Operator lookup tables
# ---------------------------------------------------------------------------

_COMPARE_MAP: dict[type, type] = {
    ast.Lt:    ast.LtE,
    ast.LtE:   ast.Lt,
    ast.Gt:    ast.GtE,
    ast.GtE:   ast.Gt,
    ast.Eq:    ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Is:    ast.IsNot,
    ast.IsNot: ast.Is,
    ast.In:    ast.NotIn,
    ast.NotIn: ast.In,
}

_ARITH_MAP: dict[type, type] = {
    ast.Add:      ast.Sub,
    ast.Sub:      ast.Add,
    ast.Mult:     ast.Div,
    ast.Div:      ast.Mult,
    ast.FloorDiv: ast.Mod,
    ast.Mod:      ast.FloorDiv,
    ast.Pow:      ast.Mult,   # one-directional: ** -> * only
}

_logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# ASTWalker
# ---------------------------------------------------------------------------

class ASTWalker:
    """Walks an AST depth-first left-to-right and collects MutantRecords."""

    def __init__(self, source: str, tree: ast.AST, is_test_file: bool,
                 function_node: ast.FunctionDef | ast.AsyncFunctionDef | None = None) -> None:
        self.source = source
        self.original_tree = tree
        self.is_test_file = is_test_file
        self.function_node = function_node
        self.function_stack: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
        self._skipped = 0  # unrelated candidates counted without compiling their sources
        self.scope_stack: list[str] = []
        self.seen: set[tuple] = set()
        self.records: list[MutantRecord] = []

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def walk(self) -> list[MutantRecord]:
        """Run the traversal and return the accumulated MutantRecords."""
        self._walk(self.original_tree)
        return self.records

    # ------------------------------------------------------------------
    # Traversal
    # ------------------------------------------------------------------

    def _walk(self, node: ast.AST) -> None:
        """Explicit depth-first left-to-right traversal via node._fields."""
        entered_scope = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        if entered_scope:
            self.scope_stack.append(node.name)
            self.function_stack.append(node)

        self._apply_operators(node)

        for field_name in node._fields:
            value = getattr(node, field_name, None)
            if isinstance(value, ast.AST):
                self._walk(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, ast.AST):
                        self._walk(item)

        if entered_scope:
            self.scope_stack.pop()
            self.function_stack.pop()

    @property
    def _current_function(self) -> str:
        return self.scope_stack[-1] if self.scope_stack else "<module>"

    def _apply_operators(self, node: ast.AST) -> None:
        self._comparison_flip(node)
        self._arithmetic_swap(node)
        self._numeric_tweak(node)
        self._condition_negation(node)

    # ------------------------------------------------------------------
    # Emit
    # ------------------------------------------------------------------

    def _emit(
        self,
        op_name: str,
        original_node: ast.AST,
        mutated_node: ast.AST,
    ) -> None:
        orig_str    = ast.unparse(original_node)
        mutated_str = ast.unparse(mutated_node)

        # No-op filter: drop if unparse output is identical
        if orig_str == mutated_str:
            return

        # Count unrelated candidates for legacy-compatible IDs in ordinary cases,
        # but never construct or compile their complete mutated module sources.
        if self.function_node is not None:
            owner = self.function_stack[-1] if self.function_stack else None
            if owner is not self.function_node:
                node_line = getattr(original_node, "lineno", 0)
                skip_key = (op_name, node_line, getattr(original_node, "col_offset", 0), mutated_str)
                if skip_key not in self.seen:
                    self.seen.add(skip_key)
                    self._skipped += 1
                return

        # Build the structural path to the original node in the original tree
        path = _build_path(self.original_tree, original_node)
        if path is None:
            # Should never happen; guard against bugs
            _logger.debug("Could not build path for %s node at line %s",
                          op_name, getattr(original_node, "lineno", "?"))
            return

        dedup_key = (
            op_name,
            getattr(original_node, "lineno", 0),
            getattr(original_node, "col_offset", 0),
            mutated_str,
        )
        if dedup_key in self.seen:
            return

        mutated_source = self._build_source(path, mutated_node, op_name,
                                            getattr(original_node, "lineno", 0))
        if mutated_source is None:
            return
        self.seen.add(dedup_key)

        index = len(self.records) + self._skipped
        lineno = getattr(original_node, "lineno", 0)
        col    = getattr(original_node, "col_offset", 0)

        record = MutantRecord(
            mutant_id      = f"{op_name}:{lineno}:{col}:{index}",
            operator       = op_name,
            function_name  = self._current_function,
            line_number    = lineno,
            col_offset     = col,
            original       = orig_str,
            mutated        = mutated_str,
            mutated_source = mutated_source,
            ast_path       = list(path),
        )
        self.records.append(record)

    def _build_source(
        self,
        path: NodePath,
        mutated_node: ast.AST,
        op_name: str,
        lineno: int,
    ) -> str | None:
        tree_copy = copy.deepcopy(self.original_tree)
        _replace_node(tree_copy, path, copy.deepcopy(mutated_node))
        ast.fix_missing_locations(tree_copy)
        source = ast.unparse(tree_copy)
        try:
            compile(source, "<mutant>", "exec")
        except (SyntaxError, ValueError) as exc:
            _logger.debug(
                "Dropped invalid mutant: op=%s line=%d path=%s reason=%s",
                op_name, lineno, path, exc,
            )
            return None
        # All other exceptions propagate — they indicate implementation bugs
        return source

    # ------------------------------------------------------------------
    # Operator: comparison flip
    # ------------------------------------------------------------------

    def _comparison_flip(self, node: ast.AST) -> None:
        if not isinstance(node, ast.Compare):
            return
        for idx, op in enumerate(node.ops):
            flip_cls = _COMPARE_MAP.get(type(op))
            if flip_cls is None:
                continue
            mutated = copy.deepcopy(node)
            mutated.ops[idx] = flip_cls()
            self._emit(OP_COMPARISON_FLIP, node, mutated)

    # ------------------------------------------------------------------
    # Operator: arithmetic swap
    # ------------------------------------------------------------------

    def _arithmetic_swap(self, node: ast.AST) -> None:
        if not isinstance(node, ast.BinOp):
            return
        swap_cls = _ARITH_MAP.get(type(node.op))
        if swap_cls is None:
            return
        mutated = copy.deepcopy(node)
        mutated.op = swap_cls()
        self._emit(OP_ARITHMETIC_SWAP, node, mutated)

    # ------------------------------------------------------------------
    # Operator: numeric tweak
    # ------------------------------------------------------------------

    def _numeric_tweak(self, node: ast.AST) -> None:
        if not isinstance(node, ast.Constant):
            return
        v = node.value
        # bool is a subclass of int — must check first
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return
        delta = 1 if isinstance(v, int) else 1.0
        for sign in (+1, -1):
            new_v = v + delta * sign
            # Non-finite guard
            if isinstance(new_v, float) and (math.isinf(new_v) or math.isnan(new_v)):
                continue
            mutated = copy.deepcopy(node)
            if new_v < 0:
                # Python's parser never produces a negative Constant: -1 is
                # UnaryOp(USub, Constant(1)). A bare Constant(-1) is unparsed without
                # parentheses, so `0 ** 2` would become `-1 ** 2` (= -(1 ** 2)) instead
                # of `(-1) ** 2`. Emit the structure the parser would produce.
                mutated.value = -new_v
                mutated = ast.UnaryOp(op=ast.USub(), operand=mutated)
            else:
                mutated.value = new_v
            self._emit(OP_NUMERIC_TWEAK, node, mutated)

    # ------------------------------------------------------------------
    # Operator: condition negation
    # ------------------------------------------------------------------

    def _condition_negation(self, node: ast.AST) -> None:
        if isinstance(node, (ast.If, ast.While, ast.IfExp)):
            test = node.test
        elif isinstance(node, ast.Assert):
            if self.is_test_file:
                return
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


def _find_function(
    tree: ast.AST, function_name: str, source_path: Path,
) -> ast.FunctionDef | ast.AsyncFunctionDef:
    """Resolve a unique lexical definition, allowing same-name descendant closures."""
    if not isinstance(function_name, str) or not function_name.isidentifier() or keyword.iskeyword(function_name):
        raise ValueError("Function name must be a non-empty Python identifier (not a keyword).")
    matches: list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, tuple[ast.AST, ...]]] = []

    def _walk(node: ast.AST, ancestors: tuple[ast.AST, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if child.name == function_name:
                    matches.append((child, ancestors))
            _walk(child, ancestors + (child,))

    _walk(tree, ())

    if not matches:
        raise ValueError(
            f"Function {function_name!r} not found in {source_path.name}. "
            "Check the spelling and ensure the function is defined in this module."
        )

    # A containing definition may shadow its same-name closure. Unrelated
    # definitions remain ambiguous even when their nesting depths differ.
    outermost = [node for node, _ in matches
                 if all(node is other or node in ancestors for other, ancestors in matches)]
    if len(outermost) != 1:
        raise ValueError(
            f"Function name {function_name!r} is ambiguous -- "
            f"found {len(matches)} unrelated definitions in "
            f"{source_path.name}. Use a unique function name or refactor."
        )

    return outermost[0]


def generate_mutants(
    source_path: Path | str,
    is_test_file: bool | None = None,
    function_name: str | None = None,
) -> list[MutantRecord]:
    """Parse *source_path* and return a deterministic list of single-fault MutantRecords.

    Parameters
    ----------
    source_path:
        Path to a Python .py file. The file is never modified.
    is_test_file:
        When None (default), inferred from the filename pattern (test_*.py / *_test.py).
        When explicitly provided, overrides automatic inference.
    function_name:
        When provided, only nodes owned by the named lexical function are mutated,
        including its decorators, defaults and annotations, excluding nested functions.
        Locations and AST paths match a full run. IDs use candidate positions;
        their suffix can differ if an earlier unrelated candidate fails validation.
        Raises ValueError when the function is missing or ambiguous.

    Raises
    ------
    ValueError         — function_name not found or ambiguous
    FileNotFoundError  — path does not exist
    PermissionError    — file is not readable
    SyntaxError        — file contains a Python syntax error or is not compilable
    """
    source_path = Path(source_path)
    source_text, tree = parse_source(source_path)

    # Pre-mutation compile validation — distinguish original source errors from mutant errors
    # The filename attributes the error to the input; preserve all parser details.
    compile(source_text, str(source_path), "exec")

    # Auto-infer is_test_file from filename when not explicitly provided
    if is_test_file is None:
        is_test_file = _is_test_file(source_path)

    function_node = None
    if function_name is not None:
        function_node = _find_function(tree, function_name, source_path)

    walker = ASTWalker(source_text, tree, is_test_file, function_node=function_node)
    return walker.walk()
