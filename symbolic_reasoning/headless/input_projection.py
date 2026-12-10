"""Collect syntactic comparison constants for the legacy coverage inventory."""
import re
from ctypes import c_uint

from clang.cindex import Cursor, CursorKind as K, TypeKind, conf

from .ast_helpers import bare, children, ref


def candidate_bounds(functions, plan):
    """Use direct, type-preserving source parameter forwarding for candidate selection.

    Candidates alone are never evidence. The per-test SMT proof is authoritative.
    """
    by_location = {(v["line"], v["column"]): v for v in plan.get("variables", [])
                   if plan.get("selection", {}).get(v["id"], {}).get("mode") == "symbolic"}
    linked, calls, comparisons = {}, [], []
    opcode = conf.lib.clang_getCursorBinaryOperatorKind
    opcode.argtypes, opcode.restype = [Cursor], c_uint
    for fn in functions:
        for node in fn.walk_preorder():
            if node.kind == K.DECL_REF_EXPR and node.referenced:
                decl = node.referenced
                var = by_location.get((decl.location.line, decl.location.column))
                if var and var["name"] == decl.spelling:
                    linked.setdefault(decl.get_usr(), set()).add(var["id"])
            if node.kind == K.CALL_EXPR and node.referenced:
                callee = node.referenced.get_definition()
                for actual, formal in zip(node.get_arguments(), callee.get_arguments() if callee and callee.kind == K.FUNCTION_DECL else ()):
                    origin = ref(actual)
                    if origin and actual.type.get_canonical().kind == formal.type.get_canonical().kind:
                        calls.append((origin, formal.get_usr()))
            if node.kind == K.BINARY_OPERATOR:
                operands = children(node)
                if len(operands) == 2 and 11 <= opcode(node) <= 16:
                    comparisons.append(operands)
    for _ in range(len(calls)):
        changed = False
        for origin, target in calls:
            extra = linked.get(origin, set()) - linked.get(target, set())
            if extra:
                linked.setdefault(target, set()).update(extra)
                changed = True
        if not changed:
            break
    bounds = {}
    for left, right in comparisons:
        for var, number in ((left, right), (right, left)):
            ids = linked.get(ref(var), ())
            if not ids or var.type.get_canonical().kind not in (TypeKind.FLOAT, TypeKind.DOUBLE):
                continue
            n = bare(number)
            sign = 1
            if n.kind == K.UNARY_OPERATOR:
                first = next(iter(n.get_tokens()), None)
                if not first or first.spelling not in ("-", "+"):
                    continue
                sign = -1 if first.spelling == "-" else 1
                n = bare(children(n)[0])
            if n.kind not in (K.FLOATING_LITERAL, K.INTEGER_LITERAL):
                continue
            tok = next(iter(n.get_tokens()), None)
            if not tok or not re.fullmatch(r"(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?[fFlL]?", tok.spelling):
                continue
            value = float(tok.spelling.rstrip("fFlL")) * sign
            if abs(value) < float("inf"):
                for ident in ids:
                    bounds.setdefault(ident, set()).add(value)
    return {ident: sorted(values) for ident, values in bounds.items()}
