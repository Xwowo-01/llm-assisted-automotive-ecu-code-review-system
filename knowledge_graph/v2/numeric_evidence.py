"""Small sufficient conditions for withholding irrelevant numeric review procedures."""
import re

from clang.cindex import CursorKind as K, StorageClass, TypeKind as T
from symbolic_reasoning.headless.ast_helpers import bare, children, ref
from symbolic_reasoning.headless.entry import integer_constant, op_name
from symbolic_reasoning.headless.model import UNSIGNED
from .source_patterns import INTEGRAL


def type_range(ctype):
    t = ctype.get_canonical()
    if t.kind == T.BOOL:
        return (0, 1)
    bits = t.get_size() * 8  # The controlled x86_64-linux-gnu profile has 8-bit bytes.
    if t.kind not in INTEGRAL or not 0 < bits <= 64:
        return None
    if t.kind in UNSIGNED | {T.CHAR_U}:
        return (0, (1 << bits) - 1)
    return (-(1 << (bits - 1)), (1 << (bits - 1)) - 1)


def integer_range(expr, origins=None, visiting=frozenset()):
    """Preserve a smaller source interval only through value-preserving conversions."""
    limits = type_range(expr.type)
    if limits is None:
        return None
    value = integer_constant(expr)
    if value is not None and limits[0] <= value <= limits[1]:
        return (value, value)
    if len(visiting) > 12:
        return limits
    inner = None
    if expr.kind in {K.UNEXPOSED_EXPR, K.PAREN_EXPR, K.CSTYLE_CAST_EXPR}:
        args = [c for c in children(expr) if c.kind != K.TYPE_REF]
        if len(args) == 1:
            inner = integer_range(args[0], origins, visiting)
    elif origins is not None:
        key = ref(expr)
        if key in origins.initial and key not in visiting:
            inner = integer_range(origins.initial[key], origins, visiting | {key})
        elif expr.kind == K.CALL_EXPR and expr.referenced:
            key = expr.referenced.get_usr()
            if key in origins.returns and key not in visiting:
                intervals = [integer_range(v,origins,visiting|{key}) for v in origins.returns[key]]
                if intervals and all(intervals):
                    inner = min(v[0] for v in intervals), max(v[1] for v in intervals)
        elif expr.kind == K.ARRAY_SUBSCRIPT_EXPR:
            arr = bare(children(expr)[0]).referenced
            if arr and arr.kind == K.VAR_DECL:
                inner = origins.table_bounds.get(arr.get_usr())
        elif expr.kind == K.BINARY_OPERATOR and op_name(expr) == "/":
            a,b = children(expr)
            d = integer_constant(b)
            if d is not None and d > 0:
                base = integer_range(a, origins, visiting)
                if base:
                    inner = tuple(v//d if v>=0 else -((-v)//d) for v in base)
    if inner and limits[0] <= inner[0] and inner[1] <= limits[1]:
        return inner
    return limits


def product_fits(lhs, rhs, dest, origins):
    a, b, limit = integer_range(lhs,origins), integer_range(rhs,origins), type_range(dest)
    if a and b and limit:
        extremes = [x*y for x in a for y in b]
        return limit[0] <= min(extremes) and max(extremes) <= limit[1]
    return False


def resolved_shift(lhs, rhs, op):
    """Restrict to an explicitly unsigned standard operand and a small constant count."""
    original = bare(lhs)
    if original.kind not in {K.DECL_REF_EXPR, K.CSTYLE_CAST_EXPR} or original.type.get_canonical().kind not in {T.UINT, T.ULONG, T.ULONGLONG}:
        return False
    count = integer_constant(rhs)
    if count is None or not 0 <= count < 16:
        return False
    if op in {">>", ">>="}:
        return True
    bounds = integer_range(lhs)
    return bool(bounds and bounds[0] >= 0 and bounds[1] << count <= type_range(lhs.type)[1])


class NumericOrigins:
    """Bound defined values through immutable data and visible internal return expressions."""
    def __init__(self, roots):
        self.initial = {}
        self.returns = {}
        self.table_bounds = {}
        changed = set()
        for fn in roots:
            if fn.kind == K.FUNCTION_DECL and fn.storage_class == StorageClass.STATIC and fn.is_definition():
                self.returns[fn.get_usr()] = [children(n)[0] for n in fn.walk_preorder()
                                              if n.kind==K.RETURN_STMT and children(n)]
        for n in (node for root in roots for node in root.walk_preorder()):
            if (n.kind == K.VAR_DECL and n.type.kind == T.CONSTANTARRAY and n.type.element_type.is_const_qualified()
                    and not n.type.element_type.is_volatile_qualified()):
                init = next((p for p in children(n) if p.kind == K.INIT_LIST_EXPR), None)
                if init is not None:
                    values = [integer_constant(p) for p in children(init)]
                    extent = type_range(n.type.element_type)
                    if values and extent and all(v is not None and extent[0]<=v<=extent[1] for v in values):
                        self.table_bounds[n.get_usr()] = (min(0,*values), max(0,*values))
            if n.kind == K.VAR_DECL and n.storage_class not in {StorageClass.STATIC, StorageClass.EXTERN}:
                exprs = [c for c in children(n) if c.kind.is_expression()]
                if len(exprs) == 1 and n.semantic_parent.kind == K.FUNCTION_DECL and not n.type.is_volatile_qualified():
                    self.initial[n.get_usr()] = exprs[0]
            if n.kind in {K.COMPOUND_ASSIGNMENT_OPERATOR, K.BINARY_OPERATOR, K.UNARY_OPERATOR}:
                if op_name(n) in {"=", "&", "++", "--"} or n.kind == K.COMPOUND_ASSIGNMENT_OPERATOR:
                    if n.kind != K.BINARY_OPERATOR or op_name(n) == "=":
                        changed.add(ref(children(n)[0]))
        for key in changed:
            self.initial.pop(key, None)

    def magnitude(self, expr, visiting=frozenset()):
        limit = type_range(expr.type)
        if limit:
            return max(abs(limit[0]), abs(limit[1]))
        n = bare(expr)
        if n.kind == K.FLOATING_LITERAL:
            spelling = next(iter(n.get_tokens()), None)
            if spelling and re.fullmatch(r"(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?[fFlL]?", spelling.spelling):
                val = float(spelling.spelling.rstrip("fFlL"))
                return max(1.0, val*2) if val < 1e36 else None
        if ref(n) in self.initial and ref(n) not in visiting:
            return self.magnitude(self.initial[ref(n)], visiting | {ref(n)})
        if n.kind != expr.kind or n.extent != expr.extent:
            return self.magnitude(n, visiting)
        parts = [c for c in children(n) if c.kind.is_expression()]
        if n.kind == K.CSTYLE_CAST_EXPR or (n.kind == K.UNARY_OPERATOR and op_name(n) in {"+", "-"}):
            return self.magnitude(parts[0], visiting) if len(parts) == 1 else None
        if n.kind == K.BINARY_OPERATOR and op_name(n) in {"+", "-", "*"}:
            a, b = (self.magnitude(c, visiting) for c in parts)
            if a is not None and b is not None:
                bound = 2 * (a*b if op_name(n) == "*" else a+b)
                return bound if bound < 1e36 else None
        return None
