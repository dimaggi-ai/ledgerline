"""Zero-dependency AST, hygiene, schema, and workflow CI guardrails (DG001-DG011).

Usage:
    python3 -B -W error tools/ci_guardrails.py --root . --source-dirs <dirs>
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import pathlib
import re
import sys
from dataclasses import asdict, dataclass
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

ALL_RULES: Tuple[str, ...] = (
    "DG001",  # Strict JSON serialization (allow_nan=False)
    "DG002",  # Bool-safe integer isinstance() checks
    "DG003",  # Canonical YYYY-MM-DD guard alongside date.fromisoformat()
    "DG004",  # NaN-safe finite guards before threshold/P&L comparisons
    "DG005",  # No direct return/embedding of mutable UPPER_CASE global dicts/lists
    "DG006",  # Public hygiene (secrets/local paths + optional external denylist) & FA1/FA1b ban
    "DG007",  # Evidence-class discipline (no PRODUCTION_QUALIFIED self-grant)
    "DG008",  # Contract v1 fabric gate & ban on legacy requires_checkpoint_storage
    "DG009",  # No shadow economics fabricated in unmounted stage previews
    "DG010",  # Control-plane safety (AST check: no T3 verbs, CLI bypass flags, or SIGSTOP)
    "DG011",  # CI workflow hardening & strict JSON schema/evidence/BOM validation
)

_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
_COMPREHENSIONS = (ast.GeneratorExp, ast.ListComp, ast.SetComp, ast.DictComp)
_FORBIDDEN_BYPASS_TOKENS = (
    "--dangerously-skip-permissions",
    "--allow-dangerously-skip-permissions",
    "--dangerously-bypass-approvals-and-sandbox",
    "--permission-prompts",
    "bypassPermissions",
)
_FORBIDDEN_T3_CLI_VERBS = frozenset({
    "merge",
    "publish",
    "release",
    "deploy",
    "spend",
    "billing",
    "credentials",
    "auth-modify",
    "visibility",
    "create-repo",
    "accept",
    "approve-pr",
    "force-push",
})
_GENERIC_HYGIENE_RE = re.compile(
    r"(?:/Users/|/home/[A-Za-z0-9._-]+/|C:\\Users\\|"  # guardrail: ignore[DG006]: generic-path-pattern
    r"gh[opsu]_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9_-]{20,}|"
    r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----)"
)
_IGNORE_RE = re.compile(r"guardrail:\s*ignore\[([A-Z0-9,]+)\]\s*:\s*\S+")
_SKIPPED_WORKFLOWS = frozenset({"scorecard.yml"})
# These two module-level consumers do not validate the fabric qualification contract.
_DG008_CONSUMERS = {
    # Billing checks a supplied qualification flag when evaluating an offer.
    ("src/ledgerline/billing/planning.py", "qualify_offer"): ("offer", ("CapacityOffer", "WorkloadRequirement")),
    # Capacity Window compares island labels and site resources to rank placements.
    ("src/ledgerline/capacity_window/physical.py", "qualify"): ("islands", ("Job", "Sequence[Island]")),
}


@dataclass(frozen=True)
class Violation:
    rule: str
    path: str
    line: int
    message: str


def _is_test_path(rel_path: str) -> bool:
    parts = pathlib.PurePosixPath(rel_path).parts
    name = parts[-1] if parts else ""
    return name.startswith("test_") or "tests" in parts


def _ignored_rules(lines: Sequence[str], lineno: int) -> Set[str]:
    if 1 <= lineno <= len(lines):
        m = _IGNORE_RE.search(lines[lineno - 1])
        if m:
            return {r.strip() for r in m.group(1).split(",") if r.strip()}
    return set()


def _call_name(node: ast.Call) -> str:
    fn = node.func
    if isinstance(fn, ast.Name):
        return fn.id
    if isinstance(fn, ast.Attribute):
        if isinstance(fn.value, ast.Name):
            return f"{fn.value.id}.{fn.attr}"
        return fn.attr
    return ""


def _collect_docstring_node_ids(tree: ast.AST) -> Set[int]:
    ids: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None)
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                ids.add(id(body[0].value))
    return ids


def _build_parent_map(tree: ast.AST) -> Dict[int, ast.AST]:
    parents: Dict[int, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[id(child)] = parent
    return parents


def _inside_forbidden_constant_or_membership(node: ast.AST, parents: Dict[int, ast.AST]) -> bool:
    cur: Optional[ast.AST] = node
    while cur is not None:
        if isinstance(cur, ast.Assign):
            for tgt in cur.targets:
                if isinstance(tgt, ast.Name) and any(
                    k in tgt.id.upper() for k in ("FORBIDDEN", "BANNED", "DENY", "BLOCKED")
                ):
                    return True
        if isinstance(cur, ast.AnnAssign) and isinstance(cur.target, ast.Name):
            if any(k in cur.target.id.upper() for k in ("FORBIDDEN", "BANNED", "DENY", "BLOCKED")):
                return True
        if isinstance(cur, ast.Compare) and any(
            isinstance(op, (ast.In, ast.NotIn, ast.Eq, ast.NotEq)) for op in cur.ops
        ):
            return True
        cur = parents.get(id(cur))
    return False


def _load_external_denylist(denylist_file: Optional[str]) -> Tuple[str, ...]:
    path_str = denylist_file or os.environ.get("CI_GUARDRAILS_DENYLIST_FILE", "")
    if not path_str:
        return ()
    p = pathlib.Path(path_str)
    if not p.is_file():
        raise FileNotFoundError(f"Denylist file not found: {path_str}")
    terms: List[str] = []
    for raw in p.read_text(encoding="utf-8").splitlines():
        term = raw.strip()
        if term and not term.startswith("#"):
            terms.append(term.lower())
    return tuple(terms)


def _json_encoders(node: ast.AST, names: Dict[str, str]) -> Iterable[Tuple[ast.Call, str]]:
    """Follow explicit imports, keeping aliases and shadowing local to each scope."""
    if isinstance(node, _SCOPES):
        if not isinstance(node, ast.Lambda):
            names.pop(node.name, None)
        names = names.copy()
    if isinstance(node, ast.arg):
        names.pop(node.arg, None)
    if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
        names.pop(node.id, None)
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        prefix = "" if isinstance(node, ast.Import) else "." * node.level + str(node.module) + "."
        for alias in node.names:
            names[alias.asname or alias.name] = prefix + alias.name
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name):
            name = names.get(func.id)
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            name = f"{names.get(func.value.id)}.{func.attr}"
        else:
            name = None
        if name in ("json.dump", "json.dumps"):
            yield node, name
    children = list(ast.iter_child_nodes(node))
    # AST field order differs from evaluation order for bindings and comprehensions.
    if isinstance(node, _COMPREHENSIONS):
        names = names.copy()
        children.sort(key=lambda part: not isinstance(part, ast.comprehension))
    elif isinstance(node, ast.comprehension):
        children.sort(key=lambda part: part is not node.iter)
    elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
        children.sort(key=lambda part: part is not node.value)
    for child in children:
        yield from _json_encoders(child, names)


def check_dg001_strict_json(path: str, tree: ast.AST, lines: Sequence[str]) -> List[Violation]:
    """DG001: Every json.dumps/json.dump call must pass allow_nan=False."""
    out: List[Violation] = []
    for node, cname in _json_encoders(tree, {"json": "json"}):
        has_allow_nan_false = any(
            kw.arg == "allow_nan" and isinstance(kw.value, ast.Constant) and kw.value.value is False
            for kw in node.keywords
        )
        if not has_allow_nan_false and "DG001" not in _ignored_rules(lines, node.lineno):
            out.append(Violation("DG001", path, node.lineno, f"{cname}() missing allow_nan=False"))
    return out


def _bool_guards(test: ast.expr, reject: bool = True) -> Set[str]:
    """Expressions that cannot be bool if the rejecting condition is avoided."""
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or) == reject:
        return set().union(*(_bool_guards(part, reject) for part in test.values))
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return _bool_guards(test.operand, not reject)
    if isinstance(test, ast.Call) and isinstance(test.func, ast.Name):
        if reject and test.func.id == "isinstance" and len(test.args) == 2:
            types = test.args[1]
            choices = types.elts if isinstance(types, ast.Tuple) else [types]
            if any(isinstance(t, ast.Name) and t.id == "bool" for t in choices):
                return {ast.dump(test.args[0])}
        if not reject and test.func.id == "_is_finite_number" and len(test.args) == 1:
            return {ast.dump(test.args[0])}
    if (isinstance(test, ast.Compare) and len(test.ops) == 1
            and isinstance(test.ops[0], (ast.Is, ast.Eq) if reject else (ast.IsNot, ast.NotEq))
            and isinstance(test.comparators[0], ast.Name) and test.comparators[0].id == "bool"
            and isinstance(test.left, ast.Call) and _call_name(test.left) == "type" and len(test.left.args) == 1):
        return {ast.dump(test.left.args[0])}
    return set()


def _siblings(child: ast.AST, parent: ast.AST) -> Tuple[Iterable[ast.stmt], Optional[ast.stmt]]:
    """Earlier statements (nearest first) and the next one within the same block."""
    if isinstance(child, ast.stmt):
        for _, block in ast.iter_fields(parent):
            if isinstance(block, list) and child in block:
                i = block.index(child)
                return reversed(block[:i]), block[i + 1] if i + 1 < len(block) else None
    return (), None


def _rewrites(stmt: ast.stmt, value: ast.expr) -> bool:
    """An assignment to the checked input or its base invalidates an earlier guard."""
    for target in ast.walk(stmt):
        if isinstance(target, (ast.Name, ast.Attribute, ast.Subscript)) and isinstance(target.ctx, (ast.Store, ast.Del)):
            if any(type(part) is type(target) and ast.unparse(part) == ast.unparse(target) for part in ast.walk(value)):
                return True
    return False


def _bool_guarded(check: ast.Call, parents: Dict[int, ast.AST]) -> bool:
    """Match the tested expression in its condition or an earlier guard in the same scope."""
    value = check.args[0]
    needed = {ast.dump(value)}
    child: ast.AST = check
    while (parent := parents.get(id(child))) is not None:
        if isinstance(parent, ast.BoolOp):
            needed -= _bool_guards(parent, isinstance(parent.op, ast.Or))
        if isinstance(parent, _COMPREHENSIONS):
            # A check over a literal sequence requires a guard for every input.
            gen = parent.generators[0]
            if not (len(parent.generators) == 1 and isinstance(value, ast.Name)
                    and isinstance(gen.target, ast.Name) and gen.target.id == value.id
                    and isinstance(gen.iter, (ast.Tuple, ast.List))):
                return False
            needed = {ast.dump(item) for item in gen.iter.elts}
            value = gen.iter
        earlier, _ = _siblings(child, parent)
        for stmt in earlier:
            if _rewrites(stmt, value):
                return False
            if isinstance(stmt, ast.If) and isinstance(stmt.body[-1], (ast.Return, ast.Raise, ast.Break, ast.Continue)):
                needed -= _bool_guards(stmt.test)
                if not needed:
                    return True
        if isinstance(parent, (ast.If, ast.IfExp)) and child is not parent.test:
            alternate = child in parent.orelse if isinstance(parent, ast.If) else child is parent.orelse
            needed -= _bool_guards(parent.test, reject=alternate)
        if not needed:
            return True
        if isinstance(parent, _SCOPES):
            break
        child = parent
    return False


def check_dg002_bool_safe_numeric(path: str, tree: ast.AST, lines: Sequence[str]) -> List[Violation]:
    """DG002: isinstance(x, int) or isinstance(x, (int, float)) must guard against bool."""
    out: List[Violation] = []
    parents = _build_parent_map(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or _call_name(node) != "isinstance" or len(node.args) != 2:
            continue
        arg = node.args[1]
        types = arg.elts if isinstance(arg, ast.Tuple) else [arg]
        names = {t.id for t in types if isinstance(t, ast.Name)}
        if "int" not in names or "bool" in names or _bool_guarded(node, parents):
            continue
        if "DG002" not in _ignored_rules(lines, node.lineno):
            out.append(Violation("DG002", path, node.lineno,
                                 "isinstance(..., int) without explicit bool guard (bool is a subclass of int)"))
    return out


def _date_match(test: ast.expr, value: ast.expr, parents: Dict[int, ast.AST], positive: bool) -> bool:
    """Does this outcome of the condition require a full calendar-date match?"""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return _date_match(test.operand, value, parents, not positive)
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And) == positive:
        return any(_date_match(part, value, parents, positive) for part in test.values)
    if (isinstance(test, ast.Compare) and len(test.ops) == 1
            and isinstance(test.ops[0], ast.IsNot if positive else ast.Is)
            and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value is None):
        return _date_match(test.left, value, parents, True)
    if not positive or not isinstance(test, ast.Call) or not isinstance(test.func, ast.Attribute):
        return False
    if _call_name(test) == "re.fullmatch" and len(test.args) == 2:
        pattern, candidate = test.args
    elif test.func.attr == "fullmatch" and len(test.args) == 1:
        compiled = _simple_binding(test.func.value, parents)
        if not isinstance(compiled, ast.Call) or _call_name(compiled) != "re.compile" or not compiled.args:
            return False
        pattern, candidate = compiled.args[0], test.args[0]
    else:
        return False
    regex = _simple_binding(pattern, parents)
    return (ast.dump(candidate) == ast.dump(value) and isinstance(regex, ast.Constant)
            and isinstance(regex.value, str) and regex.value.removeprefix("^").removesuffix("$")
            in (r"\d{4}-\d{2}-\d{2}", "[0-9]{4}-[0-9]{2}-[0-9]{2}"))


def _rejects_date(stmt: ast.stmt) -> bool:
    return isinstance(stmt, (ast.Raise, ast.Break, ast.Continue)) or (
        isinstance(stmt, ast.Return) and (stmt.value is None or (
            isinstance(stmt.value, ast.Constant) and stmt.value.value in (None, False)
        ))
    )


def _date_round_trip(parsed: ast.expr, value: ast.expr, following: ast.stmt) -> bool:
    """Recognize an immediate rejection of a mismatched date or a returned equality check."""
    if isinstance(following, ast.If) and _rejects_date(following.body[-1]):
        test, operator = following.test, ast.NotEq
    elif isinstance(following, ast.Return):
        test, operator = following.value, ast.Eq
    else:
        return False
    if not isinstance(test, ast.Compare) or len(test.ops) != 1 or not isinstance(test.ops[0], operator):
        return False
    left, right = test.left, test.comparators[0]
    if ast.dump(left) == ast.dump(value):
        left, right = right, left
    return (isinstance(parsed, ast.Name) and isinstance(left, ast.Call) and not left.args and not left.keywords
            and _call_name(left) == f"{parsed.id}.isoformat" and ast.dump(right) == ast.dump(value))


def _date_guarded(call: ast.Call, parents: Dict[int, ast.AST]) -> bool:
    if len(call.args) != 1:
        return False
    value = call.args[0]
    child: ast.AST = call
    while (parent := parents.get(id(child))) is not None:
        earlier, following = _siblings(child, parent)
        if isinstance(child, (ast.Assign, ast.AnnAssign)) and child.value is call and following:
            target = child.targets[0] if isinstance(child, ast.Assign) else child.target
            if _date_round_trip(target, value, following):
                return True
        for stmt in earlier:
            if _rewrites(stmt, value):
                return False
            if isinstance(stmt, ast.If) and _rejects_date(stmt.body[-1]) and _date_match(stmt.test, value, parents, False):
                return True
        if isinstance(parent, (ast.If, ast.IfExp)) and child is not parent.test:
            positive = child in parent.body if isinstance(parent, ast.If) else child is parent.body
            if _date_match(parent.test, value, parents, positive):
                return True
        if isinstance(parent, _SCOPES + _COMPREHENSIONS):
            break
        child = parent
    return False


def check_dg003_canonical_iso_date(path: str, tree: ast.AST, lines: Sequence[str]) -> List[Violation]:
    """DG003: Require a canonical YYYY-MM-DD check for each date.fromisoformat() input."""
    parents = _build_parent_map(tree)
    out: List[Violation] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node).endswith("fromisoformat"):
            if (isinstance(node.func, ast.Attribute) and (
                    isinstance(node.func.value, ast.Name) and node.func.value.id == "datetime"
                    or isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "datetime")):
                continue
            if not _date_guarded(node, parents) and "DG003" not in _ignored_rules(lines, node.lineno):
                out.append(
                    Violation(
                        "DG003",
                        path,
                        node.lineno,
                        "date.fromisoformat() accepts ISO week dates (e.g. 2026-W23-1); add canonical YYYY-MM-DD check",
                    )
                )
    return out


def _simple_binding(expr: ast.expr, parents: Dict[int, ast.AST]) -> ast.expr:
    """Resolve the nearest unconditional assignment. A possible intervening write invalidates it."""
    if not isinstance(expr, ast.Name):
        return expr
    child: ast.AST = expr
    while (scope := parents.get(id(child))) is not None:
        if isinstance(child, ast.stmt):
            for _, block in ast.iter_fields(scope):
                if not isinstance(block, list) or child not in block:
                    continue
                # A global constant can be defined after the function that reads it.
                prior = block if isinstance(scope, ast.Module) else block[:block.index(child)]
                for stmt in reversed(prior):
                    if stmt is child:
                        continue
                    if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and stmt.value is not None:
                        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
                        if any(isinstance(t, ast.Name) and t.id == expr.id for t in targets):
                            return stmt.value
                    if any(isinstance(n, ast.Name) and n.id == expr.id and isinstance(n.ctx, (ast.Store, ast.Del))
                           for n in ast.walk(stmt)):
                        return expr
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and any(
            isinstance(arg, ast.arg) and arg.arg == expr.id for arg in ast.iter_child_nodes(scope.args)
        ):
            return expr
        if isinstance(scope, (ast.For, ast.AsyncFor)) and any(
            isinstance(n, ast.Name) and n.id == expr.id for n in ast.walk(scope.target)
        ):
            return expr
        child = scope
    return expr


def _exact_arithmetic(expr: ast.expr, parents: Dict[int, ast.AST]) -> bool:
    """Ledgerline's exact() refuses non-finite inputs and returns a Fraction."""
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, (ast.Add, ast.Sub, ast.Mult)):
        return _exact_arithmetic(expr.left, parents) and _exact_arithmetic(expr.right, parents)
    value = _simple_binding(expr, parents)
    return isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "exact"


def check_dg004_nan_safe_thresholds(path: str, tree: ast.AST, lines: Sequence[str]) -> List[Violation]:
    """DG004: Functions comparing abs(pnl/limit/fraction) > threshold must verify finiteness."""
    out: List[Violation] = []
    parents = _build_parent_map(tree)
    markers = ("pnl", "impact", "limit", "threshold", "fraction", "margin")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        calls = [n for n in ast.walk(node) if isinstance(n, ast.Call) and _call_name(n) == "abs" and n.args]
        if not calls:
            continue
        names = [
            n.id if isinstance(n, ast.Name) else n.attr if isinstance(n, ast.Attribute) else n.slice.value
            for n in ast.walk(node)
            if isinstance(n, (ast.Name, ast.Attribute))
            or (isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str))
        ]
        if not any(marker in name.lower() for marker in markers for name in names):
            continue
        # A constant rational tolerance is safe only with checked exact arithmetic.
        bound = node.comparators[0]
        if (
            len(node.ops) == 1 and node.left is calls[0]
            and isinstance(bound, ast.Call) and _call_name(bound) == "Fraction"
            and len(bound.args) == 2 and all(isinstance(x, ast.Constant) and type(x.value) is int for x in bound.args)
            and _exact_arithmetic(calls[0].args[0], parents)
        ):
            continue
        scope = parents.get(id(node))
        while scope is not None and not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = parents.get(id(scope))
        if scope is None:
            continue
        if _finite_guard(scope, node, calls[0].args[0], parents):
            continue
        if "DG004" not in _ignored_rules(lines, node.lineno):
            out.append(Violation("DG004", path, node.lineno,
                                 "Threshold comparison with abs() lacks math.isfinite guard (NaN silently fails open)"))
    return out


def _finite_guard(
    scope: ast.FunctionDef | ast.AsyncFunctionDef, comparison: ast.Compare,
    quantity: ast.expr, parents: Dict[int, ast.AST],
) -> bool:
    """Look for actual preceding checks in this function. Direct parameters need their own check."""
    parameters = {arg.arg for arg in ast.iter_child_nodes(scope.args) if isinstance(arg, ast.arg)}
    for call in ast.walk(scope):
        if not isinstance(call, ast.Call) or not call.args:
            continue
        if (call.lineno, call.col_offset) >= (comparison.lineno, comparison.col_offset):
            continue
        if _call_name(call) not in ("isfinite", "math.isfinite", "_is_finite", "_is_finite_number", "_require_finite"):
            continue
        if isinstance(quantity, ast.Name) and quantity.id in parameters:
            if not any(isinstance(arg, ast.Name) and arg.id == quantity.id for arg in call.args):
                continue
            if any(
                isinstance(n, ast.Name) and n.id == quantity.id and isinstance(n.ctx, ast.Store)
                and (call.lineno, call.col_offset) < (n.lineno, n.col_offset) < (comparison.lineno, comparison.col_offset)
                for n in ast.walk(scope)
            ):
                continue
        cur = parents.get(id(call))
        while isinstance(cur, (ast.UnaryOp, ast.BoolOp)):
            cur = parents.get(id(cur))
        if not isinstance(cur, (ast.If, ast.IfExp, ast.While, ast.Return, ast.Assert)) and _call_name(call) != "_require_finite":
            continue
        while cur is not None and not isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            cur = parents.get(id(cur))
        if cur is scope:
            return True
    return False


def _immutable_literal(value: ast.expr) -> bool:
    return isinstance(value, ast.Constant) or (
        isinstance(value, ast.Tuple) and all(_immutable_literal(v) for v in value.elts)
    )


def check_dg005_no_mutable_global_leak(path: str, tree: ast.AST, lines: Sequence[str]) -> List[Violation]:
    """DG005: Returning or embedding UPPER_CASE mutable global dict/list without deepcopy."""
    mutable_globals: Set[str] = set()
    flat_dicts: Dict[str, ast.Name] = {}
    for stmt in getattr(tree, "body", ()):
        if isinstance(stmt, ast.Assign) and isinstance(stmt.value, (ast.Dict, ast.List)):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name) and tgt.id.isupper() and len(tgt.id) >= 3:
                    mutable_globals.add(tgt.id)
                    if isinstance(stmt.value, ast.Dict) and all(_immutable_literal(v) for v in stmt.value.values):
                        flat_dicts[tgt.id] = tgt
    if not mutable_globals:
        return []
    # After a rebind, a write, or a method call the literal no longer proves
    # that the dictionary contains only immutable values.
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and flat_dicts.get(node.id) is not node:
            flat_dicts.pop(node.id, None)
        if isinstance(node, (ast.Subscript, ast.Attribute)) and isinstance(node.value, ast.Name):
            if isinstance(node, ast.Attribute) or isinstance(node.ctx, ast.Store):
                flat_dicts.pop(node.value.id, None)
    out: List[Violation] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Return) and isinstance(node.value, ast.Name) and node.value.id in mutable_globals:
                if "DG005" not in _ignored_rules(lines, node.lineno):
                    out.append(
                        Violation(
                            "DG005",
                            path,
                            node.lineno,
                            f"Direct return of mutable global {node.value.id!r}; use copy.deepcopy()",
                        )
                    )
            if isinstance(node, ast.Dict):
                for key, val in zip(node.keys, node.values):
                    if isinstance(val, ast.Name) and val.id in mutable_globals:
                        # ** copies the mapping. Mutable children can still escape.
                        if key is None and val.id in flat_dicts:
                            continue
                        if "DG005" not in _ignored_rules(lines, val.lineno):
                            out.append(
                                Violation(
                                    "DG005",
                                    path,
                                    val.lineno,
                                    f"Mutable global {val.id!r} embedded directly in dict; use copy.deepcopy()",
                                )
                            )
    return out


def check_dg006_public_hygiene_and_no_split_denylist(
    path: str,
    tree: ast.AST,
    lines: Sequence[str],
    *,
    enforce_public_hygiene: bool = True,
    external_denylist: Tuple[str, ...] = (),
) -> List[Violation]:
    """DG006: Ban split-string ''.join([...]) denylists (FA1), embedded hash denylists (FA1b), and secret/path leaks."""
    out: List[Violation] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "join"
            and isinstance(node.func.value, ast.Constant)
            and node.func.value.value == ""
            and len(node.args) == 1
            and isinstance(node.args[0], (ast.List, ast.Tuple))
            and len(node.args[0].elts) >= 2
            and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.args[0].elts)
        ):
            if "DG006" not in _ignored_rules(lines, node.lineno):
                out.append(
                    Violation("DG006", path, node.lineno, "Split-string ''.join([...]) literal reconstruction banned (FA1)")
                )
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and "DENYLIST" in tgt.id.upper() and "SHA256" in tgt.id.upper():
                    if "DG006" not in _ignored_rules(lines, node.lineno):
                        out.append(
                            Violation("DG006", path, node.lineno, "Embedded SHA-256 denylist table banned in public repos (FA1b)")
                        )
    if enforce_public_hygiene:
        for idx, line in enumerate(lines, start=1):
            if "DG006" in _ignored_rules(lines, idx):
                continue
            if _GENERIC_HYGIENE_RE.search(line):
                out.append(
                    Violation("DG006", path, idx, "Public hygiene policy match (local path or secret pattern; do not echo token)")
                )
                continue
            if external_denylist:
                low = line.lower()
                if any(term in low for term in external_denylist):
                    out.append(
                        Violation("DG006", path, idx, "External denylist policy match (count-only diagnostic; do not echo token)")
                    )
    return out


def check_dg007_evidence_discipline(path: str, tree: ast.AST, lines: Sequence[str]) -> List[Violation]:
    """DG007: Ban validator self-granting PRODUCTION_QUALIFIED."""
    out: List[Violation] = []
    doc_ids = _collect_docstring_node_ids(tree)
    parents = _build_parent_map(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
            if "PRODUCTION_QUALIFIED" in node.value and "DG007" not in _ignored_rules(lines, node.lineno):
                if _inside_forbidden_constant_or_membership(node, parents):
                    continue
                line = lines[node.lineno - 1] if 1 <= node.lineno <= len(lines) else ""
                low = line.lower()
                if not any(
                    tok in low
                    for tok in ("refuse", "reject", "forbid", "raise", "invalid", "not allowed", "assert", "cannot be granted")
                ):
                    out.append(
                        Violation("DG007", path, node.lineno, "PRODUCTION_QUALIFIED cannot be granted by an offline validator (LG2)")
                    )
    return out


def _gate_body(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> Iterable[ast.AST]:
    """Inspect the gate's own statements, excluding nested definitions and discarded expressions."""
    pending: List[ast.AST] = list(fn.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.Expr)):
            continue
        yield node
        pending.extend(ast.iter_child_nodes(node))


def _contract_provider(path: str, fn: ast.FunctionDef | ast.AsyncFunctionDef, parents: Dict[int, ast.AST]) -> bool:
    """Only the profile validator and profile emitter implement the contract without calling another gate."""
    if path != "src/ledgerline/fabric.py":
        return False
    owner = parents[id(fn)]
    if isinstance(owner, ast.Module) and fn.name == "validate_fabric_qualification_profile":
        return any(
            isinstance(stmt, ast.Return) and isinstance(stmt.value, ast.Call)
            and _call_name(stmt.value) == "_profile_errors" for stmt in fn.body
        )
    if (isinstance(owner, ast.ClassDef) and owner.name == "FabricClusterSpec"
            and isinstance(parents[id(owner)], ast.Module) and fn.name == "to_fabric_qualification_profile"):
        for stmt in fn.body:
            if isinstance(stmt, ast.Return) and stmt.value is not None:
                result = _simple_binding(stmt.value, parents)
                return isinstance(result, ast.Dict) and any(
                    isinstance(k, ast.Constant) and k.value == "schema"
                    and isinstance(v, ast.Name) and v.id == "FABRIC_QUALIFICATION_SCHEMA"
                    for k, v in zip(result.keys, result.values)
                )
    return False


def _offer_decisions(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> Iterable[ast.expr]:
    """Recognize a direct return or an outer if/elif that decides or records an offer outcome."""
    for stmt in fn.body:
        if isinstance(stmt, ast.Return):
            if stmt.value is not None:
                yield stmt.value
            break
        if isinstance(stmt, ast.Raise):
            break
        while isinstance(stmt, ast.If):
            if any(
                isinstance(step, (ast.Return, ast.Raise))
                or (isinstance(step, ast.Expr) and isinstance(step.value, ast.Call)
                    and isinstance(step.value.func, ast.Attribute) and step.value.func.attr == "append")
                for step in stmt.body
            ):
                yield stmt.test
            if len(stmt.orelse) != 1:
                break
            stmt = stmt.orelse[0]


def _contract_consumer(path: str, fn: ast.FunctionDef | ast.AsyncFunctionDef, body: Sequence[ast.AST]) -> bool:
    consumer = _DG008_CONSUMERS.get((path, fn.name))
    if consumer is None:
        return False
    role, expected = consumer
    args = [*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs]
    if fn.args.vararg or fn.args.kwarg or any(arg.annotation is None for arg in args):
        return False
    types = tuple(ast.unparse(arg.annotation) for arg in args)
    if types[:2] != expected:
        return False
    if any("fabric" in arg.arg.lower() or "fabric" in kind.lower() for arg, kind in zip(args, types)):
        return False
    for node in ast.walk(fn):
        if isinstance(node, ast.Constant) and node.value in ("fabric-qualification/v1", "fabric_qualified", "fabric"):
            return False
        if isinstance(node, ast.Attribute) and node.attr in ("fabric", "fabric_profile", "fabric_claim"):
            return False
    if role == "islands":
        calls = {_call_name(node) for node in body if isinstance(node, ast.Call)}
        return {"_island_checks", "_site_checks"} <= calls

    if role != "offer" or types != expected:
        return False
    for test in _offer_decisions(fn):
        if (
            isinstance(test, ast.Compare) and len(test.ops) == 1
            and isinstance(test.left, ast.Attribute) and test.left.attr == "fabric_qualified"
            and isinstance(test.left.value, ast.Name) and test.left.value.id == args[0].arg
            and isinstance(test.ops[0], (ast.Is, ast.IsNot))
            and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value is True
        ):
            return True
    return False


def check_dg008_contract_v1_and_no_legacy_keys(path: str, tree: ast.AST, lines: Sequence[str]) -> List[Violation]:
    """DG008: Ban legacy requires_checkpoint_storage key and ensure fabric gates call canonical Contract v1."""
    out: List[Violation] = []
    doc_ids = _collect_docstring_node_ids(tree)
    parents = _build_parent_map(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
            if "requires_checkpoint_storage" in node.value and "DG008" not in _ignored_rules(lines, node.lineno):
                if _inside_forbidden_constant_or_membership(node, parents):
                    continue
                line = lines[node.lineno - 1] if 1 <= node.lineno <= len(lines) else ""
                if "not in" not in line and "unknown_key" not in line and "banned under Contract v1" not in line:
                    out.append(
                        Violation(
                            "DG008",
                            path,
                            node.lineno,
                            "Legacy requires_checkpoint_storage key is banned under Contract v1 (5-F1/6-F4)",
                        )
                    )
    if path.startswith("src/"):
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if re.search(r"(?:^|_)(qualify|qualification|fabric_gates?)(?:_|$)", fn.name):
                if _contract_provider(path, fn, parents):
                    continue
                body = list(_gate_body(fn))
                if isinstance(parents[id(fn)], ast.Module) and _contract_consumer(path, fn, body):
                    continue
                calls = {_call_name(node).split(".")[-1] for node in body if isinstance(node, ast.Call)}
                if not calls.intersection({
                    "validate_fabric_qualification_v1", "check_workload_fabric_requirements",
                    "check_workload_requirements", "qualify_coherent_fabric",
                    "validate_fabric_qualification_profile", "validate_fabric_qualification_claim",
                    "validate_fabric_qualification_document",
                }):
                    if "DG008" not in _ignored_rules(lines, fn.lineno):
                        out.append(
                            Violation("DG008", path, fn.lineno, f"Fabric gate {fn.name}() must call canonical Contract v1 check")
                        )
    return out


def check_dg009_no_shadow_preview_economics(path: str, tree: ast.AST, lines: Sequence[str]) -> List[Violation]:
    """DG009: Stage adapters with unmounted stub mode must withhold economics rather than fabricate quotes (AS-M8-1)."""
    unmounted = "contract_stub_component_unmounted"
    docs = _collect_docstring_node_ids(tree)
    strings = {
        n.value for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs
    }
    if unmounted not in strings:
        return []
    # Keep the module-level check for adapters that clear metrics in a helper.
    has_withhold = bool(strings & {"economics_unavailable_reason", "preview_only", "contract_preview"}) or any(
        isinstance(n, ast.Call) and _call_name(n).split(".")[-1] == "_withhold_economics" for n in ast.walk(tree)
    )

    # Direct returns expose the values as written, even if the module also has
    # a withholding helper or a preview label. Leave staged mutations to runtime checks.
    parents = _build_parent_map(tree)
    out: List[Violation] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Return) or not isinstance(node.value, ast.Dict):
            continue
        fields = {
            key.value: node.value.values[i] for i, key in enumerate(node.value.keys)
            if isinstance(key, ast.Constant) and isinstance(key.value, str)
        }
        modes = (_simple_binding(fields[k], parents) for k in ("mode", "binding_mode") if k in fields)
        if not any(isinstance(m, ast.Constant) and m.value == unmounted for m in modes):
            continue
        for key, expr in fields.items():
            if key not in {
                "goodput", "goodput_ratio", "effective_goodput_ratio", "annualized_goodput_gain_pp",
                "useful_accelerator_hours", "useful_petabits_delivered", "saved_useful_accel_hours_per_fault",
                "fragmentation_waste_usd", "payback_months", "tokens_per_minute_at_slo",
            } and not (key.startswith(("cost_", "price_")) and key.endswith("_usd")):
                continue
            value = _simple_binding(expr, parents)
            if isinstance(value, ast.Constant) and value.value is None:
                has_withhold = True
            else:
                out.append(Violation("DG009", path, expr.lineno, f"Unmounted preview must withhold {key} (AS-M8-1)"))
    if not has_withhold and not out:
        return [
            Violation(
                "DG009",
                path,
                1,
                "Module defines contract_stub_component_unmounted without explicit preview/economics withholding (AS-M8-1)",
            )
        ]
    return out


def check_dg010_control_plane_safety(path: str, tree: ast.AST, lines: Sequence[str]) -> List[Violation]:
    """DG010: Pure-AST ban on SIGSTOP, permission-bypass CLI flags (B5), and T3 verbs in CLI subparsers (B8)."""
    out: List[Violation] = []
    doc_ids = _collect_docstring_node_ids(tree)
    parents = _build_parent_map(tree)
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and node.attr == "SIGSTOP") or (
            isinstance(node, ast.Name) and node.id == "SIGSTOP"
        ):
            if "DG010" not in _ignored_rules(lines, node.lineno):
                out.append(Violation("DG010", path, node.lineno, "SIGSTOP is banned for agent pause; use turn-interrupt SIGINT (N1)"))
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
            for tok in _FORBIDDEN_BYPASS_TOKENS:
                if tok in node.value and not _inside_forbidden_constant_or_membership(node, parents):
                    if "DG010" not in _ignored_rules(lines, node.lineno):
                        out.append(Violation("DG010", path, node.lineno, f"Forbidden permission-bypass CLI flag {tok!r} (B5)"))
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_parser"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and node.args[0].value in _FORBIDDEN_T3_CLI_VERBS
        ):
            if "DG010" not in _ignored_rules(lines, node.lineno):
                out.append(Violation("DG010", path, node.lineno, f"Forbidden T3 CLI verb {node.args[0].value!r} (B8)"))
    return out


def _unquote(text: str) -> str:
    text = text.strip()
    if text.startswith('"'):
        text = re.sub(r"\\\n[ \t]*", "", text)
    return text[1:-1] if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"" else text


# In a block, only the start of the scalar selects its quoting style. In a
# flow collection, read each plain token up to the next structural separator.
_WORKFLOW_QUOTE = re.compile(r'''(?:"(?:\\[\s\S]|[^"\\])*"|'(?:''|[^'])*')''')
_WORKFLOW_HEAD = re.compile(rf"[ \t]*(?:-[ \t]+)?(?:(?:[\w.-]+|{_WORKFLOW_QUOTE.pattern})[ \t]*:[ \t]+)?")
_WORKFLOW_END = re.compile(r"(?<!\S)#|\n|\Z")
_WORKFLOW_TOKENS = re.compile(
    _WORKFLOW_QUOTE.pattern + r"|(?<!\S)#.*|[][{},:\n]|\S[^][{},\n]*?(?=:\s|(?<!\S)#|[][{},\n]|\Z)"
)


def _workflow_part(text: str, start: int, *, flow: bool = False) -> Tuple[str, int]:
    """Read to the first unquoted comment or newline and count open collections."""
    if not flow:
        scalar = _WORKFLOW_HEAD.match(text, start).end()
        if text[scalar:scalar + 1] not in ("[", "{"):
            quoted = _WORKFLOW_QUOTE.match(text, scalar)
            end = _WORKFLOW_END.search(text, quoted.end() if quoted else scalar).start()
            return text[start:end].rstrip(), 0
    depth = 0
    end = len(text)
    for match in _WORKFLOW_TOKENS.finditer(text, start):
        token = match.group()
        if token.startswith("#") or token == "\n":
            end = match.start()
            break
        if token in ("[", "{"):
            depth += 1
        elif token in ("]", "}"):
            depth -= 1
    return text[start:end].rstrip(), depth


def _workflow_rows(text: str) -> Iterable[Tuple[int, str]]:
    """Keep a value with its key and source line, even across physical line breaks."""
    lines = text.split("\n")
    starts = [0] + [match.end() for match in re.finditer("\n", text)]
    i = 0
    while i < len(lines):
        lineno = i + 1
        line, depth = _workflow_part(text, starts[i])
        i += 1 + line.count("\n")
        if not line:
            continue
        row = re.sub(r"^\s*(?:-\s+)?", "", line)
        indent = len(line) - len(row)
        value = row if row.startswith(("[", "{")) else row.partition(":")[2].strip()
        if row.endswith(":") and not value:
            # A single indented scalar belongs to this key. Leave nested mappings
            # and block sequences for the normal indentation tracker.
            while i < len(lines) and (not lines[i].strip() or lines[i].lstrip().startswith("#")):
                i += 1
            if i < len(lines) and len(lines[i]) - len(lines[i].lstrip()) > indent:
                child, delta = _workflow_part(text, starts[i])
                child = child.lstrip()
                if child.startswith(("[", "{")) or (not re.search(r":(?:\s|$)", child) and not child.startswith("-")):
                    line += " " + child
                    value, depth = child, delta
                    i += 1 + child.count("\n")
        if value.startswith(("[", "{")):
            parts = [line]
            while depth > 0 and i < len(lines):
                part, delta = _workflow_part(text, starts[i], flow=True)
                parts.append(part)
                depth += delta
                i += 1 + part.count("\n")
            line = "\n".join(parts)
        elif value and value[0] not in "'\"":
            # Extra indentation continues the same scalar. Quotes and collection
            # delimiters at the start of a continuation are ordinary characters.
            start = i
            while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > indent):
                i += 1
            if value.startswith(("|", ">")):
                line += "\n" + "\n".join(lines[start:i])
            elif i > start:
                line += " " + " ".join(_WORKFLOW_END.split(part, 1)[0].strip() for part in lines[start:i])
        yield lineno, line


def _workflow_fields(path: Tuple[str, ...], text: str) -> Iterable[Tuple[Tuple[str, ...], str]]:
    """Read a workflow field or inline map/list, keeping commas in quotes and nested maps."""
    if text.startswith(("{", "[")):
        start, depth = 1, 0
        for match in _WORKFLOW_TOKENS.finditer(text):
            token = match.group()
            if token in ("[", "{"):
                depth += 1
            if (token == "," or token in ("]", "}")) and depth == 1:
                parent = path if text[0] == "{" else path + (f"[{start}]",)
                yield from _workflow_fields(parent, text[start:match.start()].strip())
                start = match.end()
            if token in ("]", "}"):
                depth -= 1
        return
    key, _, value = text.partition(":")
    path += (_unquote(key),)
    value = value.strip()
    if value.startswith(("|", ">")):
        yield path, value.partition("\n")[2].strip()
        return
    yield path, _unquote(value)
    if value.startswith(("{", "[")):
        yield from _workflow_fields(path, value)


def _workflow_violations(rel: str, text: str) -> Iterable[Violation]:
    """Track block indentation and sequence items so each checkout owns its inputs."""
    parents: List[Tuple[int, str]] = []
    checkouts: List[Tuple[Tuple[str, ...], int]] = []
    credentials: Dict[Tuple[str, ...], List[str]] = {}
    for lineno, line in _workflow_rows(text):
        indent = len(line) - len(line.lstrip())
        while parents and parents[-1][0] >= indent:
            parents.pop()
        row = line.lstrip()
        if row == "-" or row.startswith("- "):
            parents.append((indent, f"[{lineno}]"))
            row = row[1:].lstrip()
            indent = len(line) - len(row)
        parent = tuple(key for _, key in parents)
        for path, value in _workflow_fields(parent, row):
            key = path[-1]
            if key == "uses" and value.lower().startswith("actions/checkout@"):
                checkouts.append((path[:-1], lineno))
            if path[-2:] == ("with", "persist-credentials"):
                credentials.setdefault(path[:-2], []).append(value)
            if key == "pull_request_target" or (key == "on" and value == "pull_request_target"):
                yield Violation("DG011", rel, lineno, "pull_request_target is forbidden in CI workflows")
            if key == "continue-on-error" and value.lower() == "true":
                yield Violation("DG011", rel, lineno, "continue-on-error: true hides failing checks")
            if (key, value) in (("contents", "write"), ("permissions", "write-all")):
                yield Violation("DG011", rel, lineno, "CI workflow must use read-only permissions (contents: read)")
        key, sep, raw = row.partition(":")
        if sep and not raw:
            parents.append((indent, _unquote(key)))
    for step, lineno in checkouts:
        if credentials.get(step) != ["false"]:
            yield Violation("DG011", rel, lineno, "Checkout step must set with.persist-credentials: false")


def check_dg011_workflows_and_schemas(
    root: pathlib.Path,
    *,
    check_workflows: bool = True,
    typed_dirs: Sequence[str] = (),
) -> List[Violation]:
    """DG011: Verify GitHub Actions workflow hardening, strict JSON schemas/evidence, and optional typed-dir return annotations."""
    out: List[Violation] = []
    if check_workflows:
        wf_dir = root / ".github" / "workflows"
        if wf_dir.is_dir():
            for wf in sorted(wf_dir.iterdir()):
                if wf.suffix not in (".yml", ".yaml") or wf.name in _SKIPPED_WORKFLOWS:
                    continue
                rel = wf.relative_to(root).as_posix()
                out.extend(_workflow_violations(rel, wf.read_text(encoding="utf-8")))
    # Validate both repository-level artifacts and the packaged schemas.
    json_targets: List[pathlib.Path] = []
    ev = root / "evidence.json"
    if ev.is_file():
        json_targets.append(ev)
    for folder in ("schemas", "src/ledgerline/schemas", "bom"):
        d = root / folder
        if d.is_dir():
            json_targets.extend(sorted(d.rglob("*.json")))
    for jf in json_targets:
        rel = jf.relative_to(root).as_posix()
        try:
            parsed = json.loads(jf.read_text(encoding="utf-8"))
            json.dumps(parsed, allow_nan=False)
        except Exception as exc:
            out.append(Violation("DG011", rel, 1, f"Invalid strict JSON in {rel}: {exc}"))
    for rel_dir in typed_dirs:
        base = root / rel_dir
        if not base.is_dir():
            continue
        for py_file in sorted(base.rglob("*.py")):
            rel = py_file.relative_to(root).as_posix()
            if _is_test_path(rel):
                continue
            lines = py_file.read_text(encoding="utf-8").splitlines()
            try:
                tree = ast.parse("\n".join(lines), filename=rel)
            except SyntaxError:
                continue
            for stmt in tree.body:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and not stmt.name.startswith("_"):
                    if stmt.returns is None and "DG011" not in _ignored_rules(lines, stmt.lineno):
                        out.append(
                            Violation("DG011", rel, stmt.lineno, f"Public function {stmt.name}() missing return type annotation")
                        )
    return out


_FILE_CHECKERS: Dict[str, Callable[..., List[Violation]]] = {
    "DG001": check_dg001_strict_json,
    "DG002": check_dg002_bool_safe_numeric,
    "DG003": check_dg003_canonical_iso_date,
    "DG004": check_dg004_nan_safe_thresholds,
    "DG005": check_dg005_no_mutable_global_leak,
    "DG006": check_dg006_public_hygiene_and_no_split_denylist,
    "DG007": check_dg007_evidence_discipline,
    "DG008": check_dg008_contract_v1_and_no_legacy_keys,
    "DG009": check_dg009_no_shadow_preview_economics,
    "DG010": check_dg010_control_plane_safety,
}


def check_python_source(
    path: str,
    source: str,
    *,
    rules: Optional[Iterable[str]] = None,
    enforce_public_hygiene: bool = True,
    external_denylist: Tuple[str, ...] = (),
) -> List[Violation]:
    """Run selected AST/static guardrail rules on a single Python source string."""
    enabled = set(ALL_RULES if rules is None else rules)
    lines = source.splitlines()
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as exc:
        return [Violation("SYNTAX", path, exc.lineno or 1, str(exc))]

    violations: List[Violation] = []
    for rule_id in ALL_RULES:
        if rule_id not in enabled or rule_id not in _FILE_CHECKERS:
            continue
        if rule_id == "DG006":
            violations.extend(
                check_dg006_public_hygiene_and_no_split_denylist(
                    path,
                    tree,
                    lines,
                    enforce_public_hygiene=enforce_public_hygiene,
                    external_denylist=external_denylist,
                )
            )
        else:
            violations.extend(_FILE_CHECKERS[rule_id](path, tree, lines))
    return violations


def _load_evidence_locked_paths(root: pathlib.Path) -> Set[str]:
    """Return repo-relative paths whose SHA-256 is locked by evidence.json (must not be mutated)."""
    ev = root / "evidence.json"
    if not ev.is_file():
        return set()
    try:
        doc = json.loads(ev.read_text(encoding="utf-8"))
    except Exception:
        return set()
    if not isinstance(doc, dict):
        return set()
    return {
        str(item["path"])
        for item in doc.get("artifacts", [])
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    }


def check_repository(
    root: pathlib.Path,
    *,
    source_dirs: Sequence[str] = ("src",),
    typed_dirs: Sequence[str] = (),
    rules: Optional[Iterable[str]] = None,
    enforce_public_hygiene: bool = True,
    check_workflows: bool = True,
    external_denylist: Tuple[str, ...] = (),
) -> List[Violation]:
    """Run guardrails across production source trees (skipping test files and SHA-locked evidence artifacts)."""
    enabled = set(ALL_RULES if rules is None else rules)
    locked_paths = _load_evidence_locked_paths(root)
    violations: List[Violation] = []
    for rel_dir in source_dirs:
        base = root / rel_dir
        if not base.is_dir():
            continue
        for py_file in sorted(base.rglob("*.py")):
            rel = py_file.relative_to(root).as_posix()
            if rel.startswith("scorecard/") or _is_test_path(rel) or rel in locked_paths:
                continue
            src = py_file.read_text(encoding="utf-8")
            violations.extend(
                check_python_source(
                    rel,
                    src,
                    rules=enabled,
                    enforce_public_hygiene=enforce_public_hygiene,
                    external_denylist=external_denylist,
                )
            )
    if "DG011" in enabled:
        violations.extend(
            check_dg011_workflows_and_schemas(
                root,
                check_workflows=check_workflows,
                typed_dirs=typed_dirs,
            )
        )
    return violations


def _csv(value: str) -> List[str]:
    entries = [part.strip() for part in value.split(",")]
    if not all(entries):
        raise argparse.ArgumentTypeError("expected a comma-separated list without empty entries")
    return entries


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run DIMAGGI static AST & CI guardrails (DG001-DG011)")
    parser.add_argument("--root", default=".", help="Repository root path")
    parser.add_argument("--source-dirs", type=_csv, default="src,tools", help="Comma-separated source dirs to scan")
    parser.add_argument("--typed-dirs", type=_csv, default=(), help="Comma-separated dirs requiring public return annotations")
    parser.add_argument("--rules", type=_csv, default=ALL_RULES, help="Optional comma-separated rule subset")
    parser.add_argument("--private-repo", action="store_true", help="Disable public-repo hygiene scan for private repos")
    parser.add_argument("--denylist-file", default="", help="Optional external plain-text denylist file (never committed)")
    parser.add_argument("--json", action="store_true", help="Emit strict JSON output")
    args = parser.parse_args(argv)

    root = pathlib.Path(args.root).resolve()
    rules = args.rules
    unknown = set(rules).difference(ALL_RULES)
    if unknown:
        parser.error(f"--rules: unknown rule(s): {', '.join(sorted(unknown))}")
    if not root.is_dir():
        parser.error(f"--root: directory does not exist: {root}")
    for option, dirs in (("--source-dirs", args.source_dirs), ("--typed-dirs", args.typed_dirs)):
        for entry in dirs:
            path = pathlib.Path(entry)
            if (path.is_absolute() or ".." in path.parts or not (root / path).is_dir()
                    or not (root / path).resolve().is_relative_to(root)):
                parser.error(f"{option}: expected an existing repository-relative directory, got {entry!r}")
    denylist = _load_external_denylist(args.denylist_file or None)
    violations = check_repository(
        root,
        source_dirs=args.source_dirs,
        typed_dirs=args.typed_dirs,
        rules=rules,
        enforce_public_hygiene=not args.private_repo,
        external_denylist=denylist,
    )
    if args.json:
        print(
            json.dumps(
                {
                    "schema_version": "ci-guardrails/v1",
                    "rules_checked": rules,
                    "violation_count": len(violations),
                    "violations": [asdict(v) for v in violations],
                },
                indent=2,
                allow_nan=False,
            )
        )
    else:
        for v in violations:
            print(f"{v.path}:{v.line}: [{v.rule}] {v.message}")
        print(f"CI guardrails: {len(violations)} violation(s) across {len(rules)} rules.")
    return 0 if not violations else 1


if __name__ == "__main__":
    sys.exit(main())
