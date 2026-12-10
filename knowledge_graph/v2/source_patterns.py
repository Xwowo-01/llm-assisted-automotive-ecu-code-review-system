"""Local decision and state witnesses for the controlled C translation unit."""
from collections import defaultdict
from clang.cindex import CursorKind as K, TypeKind as T

from symbolic_reasoning.headless.ast_helpers import bare, children, ref
from symbolic_reasoning.headless.entry import integer_constant, op_name
from symbolic_reasoning.headless.model import FLOATS, INTS


INTEGRAL = INTS | {T.CHAR_S, T.CHAR_U}
NUMERIC = INTEGRAL | FLOATS | {T.LONGDOUBLE, T.ENUM}
ORDER = {"<", "<=", ">", ">="}


def declared_values(expr):
    return {ref(n) for n in expr.walk_preorder() if n.kind == K.DECL_REF_EXPR}


def comparisons(expr, *, conjuncts_only=False):
    """Walk a predicate's Boolean spine, keeping arithmetic inside its operands."""
    n = bare(expr)
    if not conjuncts_only and n.kind == K.UNARY_OPERATOR and op_name(n) == "!":
        yield from comparisons(children(n)[0])
    if n.kind != K.BINARY_OPERATOR:
        return
    op = op_name(n)
    if op == "&&" or (op == "||" and not conjuncts_only):
        for arg in children(n):
            yield from comparisons(arg, conjuncts_only=conjuncts_only)
    elif op in ORDER and all(arg.type.get_canonical().kind in NUMERIC for arg in children(n)):
        if declared_values(n) and integer_constant(n) is None:
            yield n


def atom(expr):
    """Comparable branch values: same declaration or same typed integer constant."""
    n = bare(expr)
    if n.type.is_volatile_qualified():
        return None
    if ref(n) and n.type.get_canonical().kind in NUMERIC | {T.BOOL}:
        return ("decl", ref(n))
    value = integer_constant(n)
    if value is not None and all(c.kind in {K.INTEGER_LITERAL, K.CHARACTER_LITERAL, K.PAREN_EXPR,
                                            K.UNEXPOSED_EXPR, K.UNARY_OPERATOR, K.BINARY_OPERATOR}
                                 for c in n.walk_preorder()):
        return ("integer", n.type.get_canonical().spelling, value)
    return None


def return_value(stmt):
    parts = children(stmt)
    if stmt.kind == K.COMPOUND_STMT and len(parts) == 1:
        return return_value(parts[0])
    if stmt.kind == K.RETURN_STMT and parts:
        return parts[0]
    return None


def endpoint_atom(expr):
    """Match a selected endpoint separately from any conversion of the other arm."""
    n = bare(expr)
    if n.kind == K.CSTYLE_CAST_EXPR and n.type.get_canonical().kind in INTEGRAL:
        args = [c for c in children(n) if c.kind.is_expression()]
        if len(args) == 1 and args[0].type.get_canonical().kind in INTEGRAL and ref(args[0]):
            return atom(args[0])
    a = atom(n)
    return ("integer", a[-1]) if a and a[0] == "integer" else a


def variable_increment(expr, previous):
    n = bare(expr)
    if n.kind != K.BINARY_OPERATOR or op_name(n) not in {"+", "-"}:
        return False
    a, b = children(n)
    for old, increment in ((a, b), (b, a)) if op_name(n) == "+" else ((a, b),):
        if ref(old) in previous and declared_values(increment) - previous and integer_constant(increment) is None:
            return True
    return False


def decision_patterns(fn, stores, fed_parameters, add, lex, words, excerpt):
    params = {p.get_usr() for p in fn.get_arguments()}
    guarded_steps = {}
    cleared = {}
    transitions = defaultdict(dict)
    function_terms = set(lex.match(fn.spelling))

    def signal_terms(n):
        return {term for name in n.walk_preorder() if name.kind in {K.DECL_REF_EXPR, K.MEMBER_REF_EXPR}
                for term in lex.match(name.spelling)}

    def accumulation(n, target):
        if "lex/integral" in function_terms or "lex/integral" in signal_terms(target):
            add("sample-accumulation", n)

    def decision(cond, yes=None, no=None):
        branches = (atom(yes), atom(no)) if yes is not None and no is not None else (None, None)
        outcomes = f"True selects {excerpt(yes)}. False selects {excerpt(no)}." if all(branches) else ""
        if branches[0] is not None and branches[0] == branches[1]:
            add("equal-results", cond, outcomes)
        for test in comparisons(cond):
            a, b = children(test)
            add("limit", test)
            for term, pattern in (("lex/isolation","isolation-limit"),("lex/pilot","pilot-limit")):
                if term in signal_terms(test):
                    add(pattern,test)
            names = [{w for n in arg.walk_preorder() if n.kind in {K.DECL_REF_EXPR, K.MEMBER_REF_EXPR}
                      for w in words(n.spelling).split()} for arg in (a, b)]
            for age, bound in (names, names[::-1]):
                if age & {"age", "elapsed"} and (bound & {"timeout", "deadline", "expiry"}
                        or (bound & {"age", "duration"} and bound & {"max", "limit", "maximum"})):
                    add("age-decision", test)
                    if age & {"sample", "signal", "frame", "message", "packet", "data"}:
                        add("sample-age-decision", test)
                    break
            if yes is not None and no is not None:
                operands = {endpoint_atom(a), endpoint_atom(b)}
                if (None not in operands and len(operands)==2 and any(v[0]=="integer" for v in operands)
                        and operands == {endpoint_atom(yes),endpoint_atom(no)}):
                    add("clip-selection", test, f"True selects {excerpt(yes)}. False selects {excerpt(no)}. Check result conversions.")
                    continue
            operands = {atom(a), atom(b)}
            if None in operands or len(operands) != 2 or set(branches) != operands:
                continue
            feature = "clip-selection" if any(v[0] == "integer" for v in operands) else "operand-selection"
            add(feature, test, f"Decision: {excerpt(cond)}. {outcomes}")

    def visit(n, guards=(), following=None):
        if n.kind in {K.CXX_UNARY_EXPR, K.GENERIC_SELECTION_EXPR}:
            # sizeof/alignof and unselected generic associations are not control decisions.
            return
        parts = children(n)
        if n.kind == K.COMPOUND_STMT:
            for i, stmt in enumerate(parts):
                visit(stmt, guards, parts[i+1] if i+1 < len(parts) else None)
            return
        if n.kind == K.IF_STMT:
            cond, yes, *other = parts
            if "lex/interlock" in signal_terms(cond):
                add("interlock-gate",cond)
            alternate = other[0] if other else following
            decision(cond, return_value(yes), return_value(alternate) if alternate is not None else None)
            stmt = children(yes)[0] if yes.kind==K.COMPOUND_STMT and len(children(yes))==1 else yes
            if not other and stmt.kind == K.BINARY_OPERATOR and op_name(stmt) == "=":
                target, bound = children(stmt)
                if ref(target) and integer_constant(bound) is not None:
                    for test in comparisons(cond,conjuncts_only=True):
                        a,b = children(test)
                        if {endpoint_atom(target),endpoint_atom(bound)} == {endpoint_atom(a),endpoint_atom(b)}:
                            add("clip-selection",test,f"The true branch applies the endpoint: {excerpt(stmt)}.")
            visit(cond, guards)
            visit(yes, (*guards, (cond, "true")))
            if other:
                visit(other[0], (*guards, (cond, "false")))
            return
        if n.kind == K.SWITCH_STMT:
            if "lex/gear" in signal_terms(parts[0]):
                add("gear-selector",parts[0])
            visit(parts[0], guards)
            visit(parts[1], (*guards, (parts[0], "switch")))
            return
        if n.kind == K.CONDITIONAL_OPERATOR and len(parts) == 3 and n.type.kind != T.VOID:
            decision(*parts)
        if n.kind == K.RETURN_STMT and parts:
            decision(parts[0])
            if fed_parameters and variable_increment(parts[0], fed_parameters):
                accumulation(parts[0], parts[0])
        if n.kind == K.VAR_DECL and parts:
            decision(parts[-1])
        if n.kind == K.CSTYLE_CAST_EXPR:
            values = [p for p in parts if p.kind != K.TYPE_REF]
            if values:
                original = bare(values[-1])
                dest, src = n.type.get_canonical(), original.type.get_canonical()
                if (dest.kind in INTEGRAL and src.kind in INTEGRAL and
                        0 < dest.get_size() < src.get_size() and integer_constant(original) is None):
                    add("narrow-cast", n, f"Explicit conversion from {src.spelling} to {dest.spelling} in the analysis target.")
        if n.kind in {K.UNARY_OPERATOR, K.BINARY_OPERATOR, K.COMPOUND_ASSIGNMENT_OPERATOR} and parts:
            target = ref(parts[0])
            op = op_name(n)
            if op == "=":
                decision(parts[-1])
            if target in stores and parts[0].type.get_canonical().kind in NUMERIC | {T.BOOL}:
                rhs = parts[-1]
                if op == "=" and guards:
                    if ref(rhs) in params:
                        guard, arm = guards[-1]
                        add("conditional-sample", guard, f"Capture occurs in the {arm} branch.")
                        add("conditional-sample", n, "This branch copies the incoming value into static storage.")
                    if integer_constant(rhs) == 0:
                        cleared[target] = n
                    for guard, arm in guards:
                        if target in declared_values(guard) and integer_constant(rhs) is not None:
                            transitions[target][integer_constant(rhs)] = (guard, n)
                            break
                if (parts[0].type.get_canonical().kind in INTEGRAL and op in {"++", "+="}
                        and (op == "++" or integer_constant(rhs) == 1)):
                    for guard, arm in guards:
                        if arm != "true":
                            continue
                        for test in comparisons(guard, conjuncts_only=True):
                            a, b = children(test)
                            less = op_name(test) in {"<", "<="}
                            subject, bound = (a, b) if less else (b, a)
                            if ref(subject) == target and integer_constant(bound) is not None:
                                guarded_steps[target] = (test, n)
                if op in {"+=", "-="} and declared_values(rhs) - {target} and integer_constant(rhs) is None:
                    accumulation(n, parts[0])
                if op == "=" and variable_increment(rhs, {target}):
                    accumulation(n, parts[0])
        for part in parts:
            visit(part, guards)

    visit(fn)
    for writes in transitions.values():
        if len(writes) >= 2 and ("lex/precharge" in function_terms or any(
                "lex/precharge" in signal_terms(n) for pair in writes.values() for n in pair)):
            for guard, assignment in writes.values():
                add("state-transition", guard)
                add("state-transition", assignment)
    for key in sorted(guarded_steps.keys() & cleared.keys()):
        for n in (*guarded_steps[key], cleared[key]):
            add("bounded-count", n, "A guarded unit increment and conditional clear refer to the same retained counter.")
