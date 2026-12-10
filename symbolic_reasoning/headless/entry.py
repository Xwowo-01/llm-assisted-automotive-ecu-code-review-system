"""Conservative C11 entry and reset recognition. Decisions only affect the driver."""
import ctypes

from clang.cindex import Cursor, CursorKind as K, LinkageKind, TypeKind as T, _CXString, conf

from .ast_helpers import bare, called, children, ref


# LLVM 18 exposes these libclang APIs before the Python binding has wrappers.
def _bind(name, argtypes, restype):
    fn = getattr(conf.lib, name)
    fn.argtypes, fn.restype = argtypes, restype
    return fn


_binary = _bind("clang_getCursorBinaryOperatorKind", [Cursor], ctypes.c_uint)
_unary = _bind("clang_getCursorUnaryOperatorKind", [Cursor], ctypes.c_uint)
_eval = _bind("clang_Cursor_Evaluate", [Cursor], ctypes.c_void_p)
_eval_kind = _bind("clang_EvalResult_getKind", [ctypes.c_void_p], ctypes.c_int)
_eval_int = _bind("clang_EvalResult_getAsLongLong", [ctypes.c_void_p], ctypes.c_longlong)
_dispose = _bind("clang_EvalResult_dispose", [ctypes.c_void_p], None)

_binary_name = _bind("clang_getBinaryOperatorKindSpelling", [ctypes.c_uint], _CXString)
_unary_name = _bind("clang_getUnaryOperatorKindSpelling", [ctypes.c_uint], _CXString)


def op_name(node):
    if node.kind in (K.BINARY_OPERATOR, K.COMPOUND_ASSIGNMENT_OPERATOR):
        spelling = _binary_name(_binary(node))
    else:
        spelling = _unary_name(_unary(node))
    return _CXString.from_result(spelling, None, None)


PURE_BINARY = {"*", "/", "%", "+", "-", "<<", ">>", "<", ">", "<=", ">=", "==",
               "!=", "&", "^", "|", "&&", "||"}


def integer_constant(n):
    handle = _eval(n)
    if not handle:
        return None
    try:
        return _eval_int(handle) if _eval_kind(handle) == 1 else None
    finally:
        _dispose(handle)


def pure_value(node, params):
    """Only scalar constants, scalar parameters and side-effect-free operators."""
    n = bare(node)
    k = n.kind
    if k in (K.INTEGER_LITERAL, K.FLOATING_LITERAL, K.CHARACTER_LITERAL):
        return True
    if k == K.DECL_REF_EXPR:
        return (not n.type.is_volatile_qualified() and
                (ref(n) in params or n.referenced.kind == K.ENUM_CONSTANT_DECL))
    if k == K.BINARY_OPERATOR and op_name(n) in PURE_BINARY:
        return all(pure_value(c, params) for c in children(n))
    if k == K.UNARY_OPERATOR and op_name(n) in {"+", "-", "~", "!"}:
        return pure_value(children(n)[0], params)
    if k in (K.CSTYLE_CAST_EXPR, K.CONDITIONAL_OPERATOR):
        parts = [c for c in children(n) if c.kind != K.TYPE_REF]
        return bool(parts) and all(pure_value(c, params) for c in parts)
    return False


def reset_evidence(function, objects, defs):
    writes, forms = set(), set()

    def target(n, indices):
        n = bare(n)
        if n.kind == K.DECL_REF_EXPR:
            return ref(n) if ref(n) in objects else None
        if n.kind == K.MEMBER_REF_EXPR:
            base = bare(children(n)[0])
            if base.type.get_canonical().kind == T.RECORD:
                forms.add("member_assignment")
                return target(base, indices)
        if n.kind == K.ARRAY_SUBSCRIPT_EXPR:
            array, index = children(n)
            array = bare(array)
            extent = array.type.get_canonical().get_array_size()
            bound = indices.get(ref(index))
            if bound is not None and 0 < bound <= extent:
                return target(array, indices)
        return None

    def visit_loop(n, params, indices, chain):
        # for (T i = 0; i < integer_constant; ++i) write array[i].
        parts = children(n)
        if len(parts) != 4 or parts[0].kind != K.DECL_STMT:
            return False
        decls = children(parts[0])
        if len(decls) != 1 or decls[0].kind != K.VAR_DECL:
            return False
        index = decls[0]
        init = [c for c in children(index) if c.kind != K.TYPE_REF]
        if len(init) != 1 or not pure_value(init[0], set()) or integer_constant(init[0]) != 0:
            return False
        key = index.get_usr()
        cond, increment, body = parts[1:]
        if cond.kind != K.BINARY_OPERATOR or op_name(cond) != "<":
            return False
        left, right = children(cond)
        if ref(left) != key or not pure_value(right, set()):
            return False
        limit = integer_constant(right)
        typ = index.type.get_canonical()
        unsigned = typ.kind in {T.UCHAR, T.USHORT, T.UINT, T.ULONG, T.ULONGLONG}
        if not unsigned and typ.kind not in {T.SCHAR, T.SHORT, T.INT, T.LONG, T.LONGLONG}:
            return False
        if limit is None or not 0 < limit < (1 << (8 * typ.get_size() - int(not unsigned))):
            return False
        if increment.kind != K.UNARY_OPERATOR or op_name(increment) != "++" or ref(children(increment)[0]) != key:
            return False
        forms.add("bounded_array_loop")
        return visit(body, params, {**indices, key:limit}, chain)

    def visit(n, params, indices, chain, guarded=False):
        parts = children(n)
        if n.kind == K.COMPOUND_STMT:
            return all(visit(c, params, indices, chain, guarded) for c in parts)
        if n.kind == K.IF_STMT:
            forms.add("parameter_or_constant_guard")
            return pure_value(parts[0], params) and all(visit(c, params, indices, chain, True) for c in parts[1:])
        if n.kind == K.RETURN_STMT:
            # A conditional early return in a reset helper is legitimate.
            return guarded and not parts
        if n.kind == K.FOR_STMT:
            return visit_loop(n, params, indices, chain)
        if n.kind == K.CALL_EXPR:
            callee = called(n)
            if callee not in defs or callee in chain or not all(pure_value(a, params) for a in n.get_arguments()):
                return False
            forms.add("local_reset_helper")
            return visit_function(defs[callee], chain)
        if n.kind == K.BINARY_OPERATOR and op_name(n) == "=":
            dest = target(parts[0], indices)
            if dest is not None and pure_value(parts[1], params):
                writes.add(dest)
                return True
        return False

    def visit_function(f, chain):
        if f.result_type.get_canonical().kind != T.VOID or f.type.is_function_variadic():
            return False
        params = list(f.get_arguments())
        if any(p.type.get_canonical().kind in (T.POINTER, T.RECORD) for p in params):
            return False
        body = next(n for n in children(f) if n.kind == K.COMPOUND_STMT)
        return visit(body, {p.get_usr() for p in params}, {}, chain | {f.spelling})

    if not visit_function(function, set()) or not writes:
        return set(), []
    return writes, sorted(forms | {"persistent_assignment"})


def closure(name, graph):
    todo, visited = [name], set()
    while todo:
        node = todo.pop()
        if node not in visited:
            visited.add(node)
            todo.extend(graph[node])
    return visited


def discover_entry(top, defs, graph, globals_, uses):
    all_roots = sorted(set(defs) - {c for edges in graph.values() for c in edges})
    refs = {n.referenced.get_usr() for node in top for n in node.walk_preorder()
            if n.kind == K.DECL_REF_EXPR and n.referenced and n.referenced.kind == K.FUNCTION_DECL}
    # If every possible target is private, retain the original single/static-root semantics.
    public_roots = [name for name in all_roots if defs[name].linkage != LinkageKind.INTERNAL]
    def attributed(name):
        # Attributes can be attached to a prototype and inherited by the definition.
        return any(c.kind.is_attribute() for node in top if node.kind == K.FUNCTION_DECL
                   and node.spelling == name for c in children(node))

    ignored = [name for name in all_roots if public_roots and defs[name].linkage == LinkageKind.INTERNAL
               and defs[name].get_usr() not in refs and not attributed(name)]
    roots = [name for name in all_roots if name not in ignored]
    entry = dict(kind="unresolved",roots=roots,ignored_private_roots=ignored,review_pairs=[])
    if "main" in defs:
        return dict(entry,kind="main",step="main",init=None)
    if len(defs) == 1:
        return dict(entry,kind="single",step=next(iter(defs)),init=None)
    objects = {v.get_usr():v.spelling for v in globals_}
    def reset_pair(init, step):
        writes, forms = reset_evidence(defs[init], objects, defs)
        shared = writes & set().union(*(uses[f] for f in closure(step,graph)))
        if shared:
            return dict(init=init,step=step,forms=forms,shared_objects=sorted(objects[k] for k in shared))

    reachable = set().union(*(closure(r,graph) for r in roots))
    dead_branch = set().union(*(closure(r,graph) for r in ignored)) - reachable
    # Descendants of an unused private root may still have external linkage/address uses.
    if dead_branch:
        for name in dead_branch - set(ignored):
            if defs[name].linkage != LinkageKind.INTERNAL or attributed(name):
                return entry
        dead_ids = {defs[name].get_usr() for name in dead_branch}
        for node in top:
            if node.kind == K.FUNCTION_DECL and node.spelling in dead_branch:
                continue
            if any(n.kind == K.DECL_REF_EXPR and n.referenced and n.referenced.get_usr() in dead_ids
                   for n in node.walk_preorder()):
                return entry
    if reachable | dead_branch != set(defs):
        return entry
    if len(roots) == 1:
        if len(all_roots) == 2 and ignored:
            public, private = roots[0], ignored[0]
            if reset_pair(public, private) or reset_pair(private, public):
                entry.update(roots=all_roots, ignored_private_roots=[], review_pairs=[
                    dict(init=None,step=public), dict(init=public,step=private), dict(init=private,step=public)])
                return entry
        return dict(entry,kind="call_graph_root",step=roots[0],init=None)
    if len(roots) != 2 or any(defs[r].get_usr() in refs or attributed(r) for r in roots):
        return entry
    candidates = [candidate for a,b in (roots, roots[::-1]) if (candidate := reset_pair(a,b))]
    if len(candidates) == 1:
        decision = candidates[0]
        return dict(entry,kind="reset_then_step",**decision)
    entry["review_pairs"] = [dict(init=a,step=b) for a,b in (roots,roots[::-1])]
    return entry
