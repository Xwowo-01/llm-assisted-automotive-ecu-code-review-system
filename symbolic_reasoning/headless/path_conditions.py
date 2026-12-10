"""Render only recognized whole conjuncts of an archived KLEE path predicate."""
from functools import lru_cache
import operator
import re
from decimal import Decimal

import z3
from .float_conditions import float_clause
from .harness import grid_value, MIN_INDEX, MAX_INDEX


SCALAR_BOUND = r"\b([A-Za-z_]\w*(?:@\d+)?) (==|!=|<=|>=|<|>) (-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(?![\w.])"
ORDER = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}


def format_conditions(conditions, sample, variables):
    places = {variables[obj["variable_id"]]["name"]: obj["decimal_places"]
              for obj in sample.get("inputs", {}).values()
              if obj.get("variable_id") in variables and obj.get("decimal_places") is not None}
    def number(match):
        name, op, literal = match.groups()
        if name in places:
            rounded = f"{Decimal(literal):.{places[name]}f}"
            if Decimal(rounded) == Decimal(literal):
                return f"{name} {op} {rounded}"
        return match[0]
    return [(re.sub(SCALAR_BOUND, number, cn), re.sub(SCALAR_BOUND, number, en)) for cn, en in conditions]


def compact_conditions(conditions):
    """Drop duplicate conjuncts and weaker scalar bounds on the same source input."""
    unique = list(dict.fromkeys(tuple(pair) for pair in conditions))
    bounds = {}
    for index, (cn, en) in enumerate(unique):
        m = re.fullmatch(r"([A-Za-z_]\w*(?:@\d+)?|\([\w@. +*/()\-]+\)) (==|!=|<=|>=|<|>) (-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", en)
        if m and cn == en:
            name, op, value = m.groups()
            bounds.setdefault(name, []).append((index, op, Decimal(value)))
    remove = set()
    for group in bounds.values():
        equal = next((value for _, op, value in group if op == "=="), None)
        if equal is not None:
            # Remove only comparisons entailed by the equality. Contradictory
            # conjuncts must remain visible, even on an infeasible path.
            holds = {"<": Decimal.__lt__, "<=": Decimal.__le__, ">": Decimal.__gt__,
                     ">=": Decimal.__ge__, "!=": Decimal.__ne__}
            remove.update(i for i, op, value in group if op in holds and holds[op](equal, value))
        for ops in ((">", ">="), ("<", "<=")):
            side = [item for item in group if item[1] in ops]
            if side:
                strongest = max(side, key=lambda item: (item[2] if ops[0] == ">" else -item[2], item[1] == ops[0]))
                remove.update(i for i, _, _ in side if i != strongest[0])
                bound, strict = strongest[2], strongest[1] == ops[0]
                remove.update(i for i, op, val in group if op == "!=" and
                              ((val < bound if ops[0] == ">" else val > bound) or val == bound and strict))
    return [pair for i, pair in enumerate(unique) if i not in remove]


def direct_conjuncts(script, sample, variables, aliases=None, source_groups=()):
    ctx = z3.Context()
    pending = list(reversed(list(z3.parse_smt2_string(script, ctx=ctx))))
    terms = {}
    position = 0
    bindings = {}
    grids = {}
    for symbol, obj in sample.get("inputs", {}).items():
        v = variables.get(obj.get("variable_id"))
        if not v:
            continue
        grid = "grid_index" in obj
        name = v["name"]
        if v.get("floating") and not grid:
            continue   # Floating bit-pattern comparisons need IEEE semantics.
        bindings[symbol] = (32 if grid else v["bits"], grid or v["signed"], v["boolean"],
                            f"格点序号({name})" if grid else name,
                            f"grid_index({name})" if grid else name)
        if grid:
            grids[symbol] = (obj, v)

    @lru_cache(maxsize=512)
    def word(node):
        # Match every byte of exactly one input in little-endian order.
        todo, reads = [node], []
        while todo:
            x = todo.pop()
            if x.decl().kind() == z3.Z3_OP_CONCAT:
                todo.extend(reversed(x.children()))
            elif (z3.is_select(x) and z3.is_bv(x) and x.size() == 8
                  and z3.is_bv_value(x.arg(1))):
                if not z3.is_const(x.arg(0)):
                    return None
                reads.append((str(x.arg(0).decl().name()), x.arg(1).as_long()))
            else:
                return None
            if len(reads) > 8 or len(todo) > 8:
                return None
        if not reads:
            return None
        symbol = reads[0][0]
        var = bindings.get(symbol)
        if var and reads == [(symbol, i) for i in reversed(range(var[0] // 8))]:
            return var
        return None

    ops = {"=": "==", "distinct": "!=", "bvugt": ">", "bvuge": ">=", "bvult": "<",
           "bvule": "<=", "bvsgt": ">", "bvsge": ">=", "bvslt": "<", "bvsle": "<="}
    reverse = {">": "<", ">=": "<=", "<": ">", "<=": ">=", "==": "==", "!=": "!="}
    negate = {">": "<=", ">=": "<", "<": ">=", "<=": ">", "==": "!=", "!=": "=="}

    @lru_cache(maxsize=512)
    def integer_input(node):
        """Return the source domain only through extensions that preserve every value."""
        extensions = []
        while node.decl().kind() in (z3.Z3_OP_SIGN_EXT, z3.Z3_OP_ZERO_EXT):
            kind = node.decl().kind()
            node = node.arg(0)
            extensions.append((kind, node.size()))
        var = word(node)
        if not var:
            return None
        bits, signed, boolean = var[:3]
        low = -(1 << (bits - 1)) if signed else 0
        high = 1 if boolean else (1 << (bits - int(signed))) - 1
        for kind, width in reversed(extensions):
            if kind == z3.Z3_OP_ZERO_EXT and low < 0:
                return None
            if kind == z3.Z3_OP_SIGN_EXT and high >= (1 << (width - 1)):
                return None
        return var, low, high

    def comparison(n, inverted):
        kind = n.decl().name()
        if kind not in ops or n.num_args() != 2:
            return None
        left, right = n.children()
        op = ops[kind]
        if z3.is_bv_value(left):
            left, right, op = right, left, reverse[op]
        if not z3.is_bv_value(right):
            return None
        domain = integer_input(left)
        if domain is None:
            return None
        var, low, high = domain
        signed = kind.startswith("bvs") if kind.startswith("bv") else low < 0
        if (signed and high >= (1 << (left.size() - 1))) or (not signed and low < 0):
            return None
        value = right.as_signed_long() if signed else right.as_long()
        op = negate[op] if inverted else op
        # An ordered comparison is monotone on the source domain. Equal
        # results at its two type limits hold for every representable input.
        if op in ORDER:
            first, last = ORDER[op](low, value), ORDER[op](high, value)
            if first == last:
                return first
        elif not low <= value <= high:
            return op == "!="
        if var[3] != var[4]:
            symbol = next(k for k in grids if bindings[k] is var)
            obj, v = grids[symbol]
            # Project an integer-index constraint onto the rounded source value.
            # Keep an index comparison as bits when the boundary cuts a tie.
            at = lambda i: grid_value(i, obj["decimal_places"], v["bits"])
            bound = at(value)
            left_tie = value > MIN_INDEX and at(value-1) == bound
            right_tie = value < MAX_INDEX and at(value+1) == bound
            if ((op in ("==", "!=") and (left_tie or right_tie))
                    or (op in ("<", ">=") and left_tie) or (op in (">", "<=") and right_tie)):
                return None
            literal = f"{bound:.{obj['decimal_places']}f}"
            text = f"{v['name']} {op} {literal}"
            return text, text
        return tuple(f"{name} {op} {value}" for name in var[3:])

    def boolean_clause(n):
        # Only evaluate a small predicate of ONE declared _Bool byte. The
        # driver restricts its source value to 0 or 1. No witness is used.
        todo, seen, byte = [n], set(), None
        while todo:
            term = todo.pop()
            ident = term.get_id()
            if ident in seen:
                continue
            seen.add(ident)
            if len(seen) > 32:
                return None
            if z3.is_select(term):
                var = word(term)
                if not var or not var[2] or (byte is not None and not byte.eq(term)):
                    return None
                byte = term
            else:
                todo.extend(term.children())
        if byte is not None:
            truth = [z3.simplify(z3.substitute(n, (byte, z3.BitVecVal(i, 8, ctx)))) for i in (0, 1)]
            if all(z3.is_true(x) or z3.is_false(x) for x in truth) and not truth[0].eq(truth[1]):
                literal = "true" if z3.is_true(truth[1]) else "false"
                name = word(byte)[3]
                return (f"{name} == {literal}", f"{name} is {literal}")
            if all(z3.is_true(x) for x in truth):
                return True
            if all(z3.is_false(x) for x in truth):
                return False
        return None

    def scalar_expression(n, signed, depth=0):
        if depth > 8 or not z3.is_bv(n):
            return None
        var = word(n)
        if var and var[3] == var[4]:
            return var[3] if signed is None or var[1] == signed or var[2] else None
        if z3.is_bv_value(n):
            return str(n.as_signed_long() if signed else n.as_long())
        kind = n.decl().kind()
        if kind in (z3.Z3_OP_SIGN_EXT, z3.Z3_OP_ZERO_EXT):
            extends_signed = kind == z3.Z3_OP_SIGN_EXT
            # A zero-extended unsigned value also fits in a wider signed type.
            if word(n.arg(0)) and (not extends_signed or signed is not False):
                return scalar_expression(n.arg(0), extends_signed, depth+1)
        op = {"bvmul": "*", "bvadd": "+", "bvsub": "-"}.get(n.decl().name())
        if not op or n.num_args() != 2:
            return None
        # A compound equality compares bit patterns. Keep its width and
        # constants explicit when signed operands could change their reading.
        if signed is None and any(item[1] for item in bindings.values()):
            return None
        a, b = (scalar_expression(term, signed, depth+1) for term in n.children())
        if a is not None and b is not None:
            return f"({a} {op} {b})"

    def arithmetic_clause(n, negated):
        kind = n.decl().name()
        if kind not in ops or n.num_args() != 2 or not z3.is_bv(n.arg(0)):
            return None
        left, right = n.children()
        if (word(left) and z3.is_bv_value(right)) or (word(right) and z3.is_bv_value(left)):
            return None  # The typed scalar or boolean handler owns these comparisons.
        signed = kind[2] == "s" if kind.startswith("bv") else None
        if signed is None and word(left) and word(right) and word(left)[1] != word(right)[1]:
            return None  # Equal bits can denote different signed and unsigned numbers.
        a, b = (scalar_expression(t, signed) for t in n.children())
        if a is None or b is None or not re.search(r"[A-Za-z_]", a + b):
            return None
        op = negate[ops[kind]] if negated else ops[kind]
        expression = f"{a} {op} {b}"
        if "(" in expression:
            # The operations wrap at this width in SMT. Avoid a rewrite across
            # nested extensions: intermediate arithmetic may have another width.
            bits = n.arg(0).size()
            return f"{expression}（按 {bits} 位运算）", f"{expression} ({bits}-bit arithmetic)"
        return expression, expression

    def parity_clause(n, inverted):
        if not z3.is_eq(n):
            return None
        term, expected = n.children()
        if z3.is_bv_value(term):
            term, expected = expected, term
        if not z3.is_bv_value(expected) or expected.as_long() not in (0, 1):
            return None
        if term.decl().name() == "bvand":
            value, mask = term.children()
            if z3.is_bv_value(value):
                value, mask = mask, value
            if not z3.is_bv_value(mask) or mask.as_long() != 1:
                return None
        elif term.decl().kind() == z3.Z3_OP_EXTRACT and term.params() == [0, 0]:
            value = term.arg(0)
        else:
            return None
        var = word(value)
        if var and var[3] == var[4] and not var[2]:
            odd = bool(expected.as_long()) != inverted
            return (var[3] + (" 为奇数" if odd else " 为偶数"),
                    var[3] + (" is odd" if odd else " is even"))

    @lru_cache(maxsize=512)
    def flags(n):
        """Decode a sum of 0/1 predicates only when each conversion is lossless."""
        if not z3.is_bv(n):
            return None
        kind = n.decl().kind()
        if z3.is_bv_value(n) and n.as_long() in (0, 1):
            return (z3.BoolVal(bool(n.as_long()), ctx),)
        if z3.is_select(n):
            var = word(n)
            return (n != 0,) if var and var[2] else None
        if kind in (z3.Z3_OP_BOR, z3.Z3_OP_BAND, z3.Z3_OP_BXOR):
            values = [flags(arg) for arg in n.children()]
            if all(v and len(v) == 1 for v in values):
                items = [v[0] for v in values]
                if kind == z3.Z3_OP_BXOR:
                    if len(items) == 2:
                        return (z3.Xor(*items),)
                else:
                    return ((z3.Or if kind == z3.Z3_OP_BOR else z3.And)(*items),)
            return None
        if kind == z3.Z3_OP_ITE:
            test, yes, no = n.children()
            if z3.is_bv_value(yes) and z3.is_bv_value(no):
                if (yes.as_long(), no.as_long()) == (1, 0):
                    return (test,)
                if (yes.as_long(), no.as_long()) == (0, 1):
                    return (z3.Not(test),)
        if kind == z3.Z3_OP_ZERO_EXT:
            return flags(n.arg(0))
        if kind == z3.Z3_OP_EXTRACT and n.params()[1] == 0:
            parts = flags(n.arg(0))
            return parts if parts and len(parts).bit_length() <= n.size() else None
        if kind == z3.Z3_OP_BADD:
            counts = [flags(arg) for arg in n.children()]
            if all(counts) and sum(map(len, counts)).bit_length() <= n.size():
                parts = tuple(p for group in counts for p in group)
                # Repeated operands form a weighted sum, not a count of
                # distinct flags. Avoid expanding shared arithmetic DAGs.
                if len({p.get_id() for p in parts}) == len(parts):
                    return parts
        return None

    def flag_comparison(n, inverted):
        kind = n.decl().name()
        if kind not in ops or n.num_args() != 2 or not z3.is_bv(n.arg(0)):
            return None
        a, b = n.children()
        op = ops[kind]
        if z3.is_bv_value(a):
            a, b, op = b, a, reverse[op]
        parts = flags(a)
        if not parts or (kind.startswith("bvs") and len(parts) >= 1 << (a.size()-1)):
            return None
        op = negate[op] if inverted else op
        if z3.is_bv_value(b):
            limit = b.as_signed_long() if kind.startswith("bvs") else b.as_long()
            compare = ORDER.get(op) or {"==": operator.eq, "!=": operator.ne}[op]
            if len(parts) == 1:
                off, on = compare(0, limit), compare(1, limit)
                return off if off == on else relation(parts[0], not on)
            other = (str(limit), str(limit))
        else:
            right = flags(b)
            if not right or len(right) != 1 or len(parts) != 1 or op not in ("==", "!="):
                return None
            other = flag_label(right[0])
        labels = [flag_label(part) for part in parts]
        if other is None or None in labels:
            return None
        if len(labels) == 1:
            left = labels[0]
        else:
            left = ("为 true 的个数(" + ", ".join(v[0] for v in labels) + ")",
                    "count_true(" + ", ".join(v[1] for v in labels) + ")")
        return tuple(f"{l} {op} {r}" for l, r in zip(left, other))

    def flag_label(test):
        item = relation(test)
        if item is None:
            return None
        if isinstance(item, bool):
            return (str(item).lower(),) * 2
        if item[1].endswith(" is true"):
            return (item[1][:-8],) * 2
        if item[1].endswith(" is false"):
            return ("!" + item[1][:-9],) * 2
        return tuple("(" + text + ")" for text in item)

    @lru_cache(maxsize=512)
    def relation(n, inverted=False):
        while True:
            if z3.is_not(n):
                n, inverted = n.arg(0), not inverted
                continue
            distinct = n.decl().kind() == z3.Z3_OP_DISTINCT
            if (z3.is_eq(n) or distinct) and n.num_args() == 2:
                a, b = n.children()
                if z3.is_true(b) or z3.is_false(b):
                    a, b = b, a
                if z3.is_true(a) or z3.is_false(a):
                    inverted ^= z3.is_false(a) ^ distinct
                    n = b
                    continue
            break
        if z3.is_true(n) or z3.is_false(n):
            return z3.is_true(n) != inverted

        predicate = z3.Not(n) if inverted else n
        floating = float_clause(predicate, aliases)
        if floating is not None:
            return floating
        boolean = boolean_clause(predicate)
        if boolean is not None:
            return boolean
        if (z3.is_eq(n) or n.decl().kind() in (z3.Z3_OP_DISTINCT, z3.Z3_OP_XOR)) and n.num_args() == 2 and z3.is_bool(n.arg(0)):
            left, right = (flag_label(child) for child in n.children())
            if left is not None and right is not None:
                op = "==" if z3.is_eq(n) != inverted else "!="
                return tuple(f"({a} {op} {b})" for a, b in zip(left, right))
        if z3.is_and(n) or z3.is_or(n):
            # De Morgan's laws carry the sign to each operand. Keep unknown
            # operands unless a known constant determines the entire result.
            conjunction = z3.is_and(n) != inverted
            parts = []
            for child in n.children():
                part = relation(child, inverted)
                if isinstance(part, bool):
                    if part != conjunction:
                        return part
                else:
                    parts.append(part)
            if None in parts:
                return None
            parts = list(dict.fromkeys(parts))
            if not parts:
                return conjunction
            if len(parts) == 1:
                return parts[0]
            join = " && " if conjunction else " || "
            return tuple("(" + join.join(p[i] for p in parts) + ")" for i in (0, 1))
        bound = comparison(n, inverted)
        if bound is not None:
            return bound
        flag = flag_comparison(n, inverted)
        if flag is not None:
            return flag
        return parity_clause(n, inverted) or arithmetic_clause(n, inverted)

    while pending:
        n = pending.pop()
        if z3.is_and(n):
            pending.extend(reversed(n.children()))
            continue
        position += 1
        if z3.is_true(n):
            continue
        result = relation(n)
        if result is True:
            result = ("", "")
        elif result is False:
            result = ("条件恒为 false", "Condition is always false")
        terms[position] = result

    # An observed comparison represents the whole group of clauses that its fork
    # added. Prefer their direct translation whenever all of them are readable.
    consumed = set()
    for group in source_groups:
        indices = group["indices"]
        if (group["total"] != position or not indices or consumed.intersection(indices)
                or not all(i in terms for i in indices) or all(terms[i] is not None for i in indices)):
            continue
        consumed.update(indices)
        unresolved = [i for i in indices if terms[i] is None]
        terms[unresolved[0]] = group["text"]
        for i in unresolved[1:]:
            terms[i] = ("", "")
    return ([v for v in terms.values() if v and v[0]],
            [i for i, v in terms.items() if v is None], position)
