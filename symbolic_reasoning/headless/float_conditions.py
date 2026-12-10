"""Decode ordered IEEE comparisons for recognized, finite numeric expressions."""
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import math
import struct

import z3
from .formula_dag import Formula


@lru_cache(maxsize=1)
def circuit_signatures():
    path = Path(__file__).with_name("float_patterns.json")
    return {((row["bits"], row["places"]), bytes.fromhex(row[key])): row
            for row in json.loads(path.read_text(encoding="utf8"))
            for key in ("sha256", "canonical_sha256") if key in row}


def recognize_circuits(script, sample, variables):
    grids = {s: (variables[o["variable_id"]]["bits"], o["decimal_places"])
             for s, o in sample.get("inputs", {}).items()
             if "grid_index" in o and o.get("variable_id") in variables and "decimal_places" in o}
    if not grids or "(ite " not in script:
        return script, {}
    graph = Formula(script, grids, circuit_signatures())
    if not graph.aliases:
        return script, {}
    script, aliases = graph.abbreviated()
    return script, {a: pattern["expression"].format(x=variables[sample["inputs"][v]["variable_id"]]["name"])
                    for a, (v, pattern) in aliases.items()}


@dataclass(frozen=True)
class Comparison:
    source: str
    value: float
    outcomes: int    # less, equal and greater correspond to 1, 2 and 4

    def text(self):
        literal = str(int(self.value)) if self.value.is_integer() else repr(self.value)
        op = {1:"<", 2:"==", 3:"<=", 4:">", 5:"!=", 6:">="}[self.outcomes]
        result = f"{self.source} {op} {literal}"
        return result, result


def combine(parts, conjunction):
    result = conjunction
    for part in parts:
        if isinstance(part, bool):
            if part != conjunction:
                return part
        elif result is conjunction:
            result = part
        elif isinstance(part, Comparison) and isinstance(result, Comparison) and (
                part.source, part.value) == (result.source, result.value):
            mask = result.outcomes & part.outcomes if conjunction else result.outcomes | part.outcomes
            if mask in (0, 7):
                result = mask == 7
                if result != conjunction:
                    return result
            else:
                result = Comparison(part.source, part.value, mask)
        else:
            result = None
    return result


def literal(n):
    return n.as_long() if z3.is_bv_value(n) else None


def constants_last(node):
    a, b = node.children()
    return (b, a) if z3.is_bv_value(a) else (a, b)


def ieee(n, width):
    return struct.unpack(">f" if width == 32 else ">d", n.to_bytes(width // 8, "big"))[0]


def float_clause(node, aliases):
    if not aliases:
        return None

    def source(n):
        return aliases.get(str(n.decl().name())) if z3.is_const(n) else None

    def abs_arg(n):
        if n.decl().name() == "bvand":
            a, c = constants_last(n)
            if literal(c) == (1 << (n.size()-1)) - 1:
                return a

    def key_arg(n):
        if n.decl().name() != "bvxor":
            return None
        for control, x in (n.children(), reversed(n.children())):
            if source(x) is None or control.decl().kind() != z3.Z3_OP_ITE:
                continue
            cond, yes, no = control.children()
            sign = 1 << (n.size()-1)
            if (literal(yes) == sign and literal(no) == 2*sign-1 and cond.decl().name() == "bvslt"
                    and literal(cond.arg(0)) == 2*sign-1 and x.eq(cond.arg(1))):
                return x

    def decode(n, depth=0):
        if depth > 18:
            return None
        op = n.decl().name()
        if z3.is_true(n) or z3.is_false(n):
            return z3.is_true(n)
        if op in ("or", "and"):
            return combine((decode(c, depth+1) for c in n.children()), op == "and")
        if z3.is_not(n) or (z3.is_eq(n) and z3.is_bool(n.arg(0))):
            if z3.is_not(n):
                part, negate = n.arg(0), True
            else:
                tag, part = n.children()
                if not (z3.is_true(tag) or z3.is_false(tag)):
                    part, tag = tag, part
                if not (z3.is_true(tag) or z3.is_false(tag)):
                    return None
                negate = z3.is_false(tag)
            result = decode(part, depth+1)
            if not negate or result is None:
                return result
            return not result if isinstance(result, bool) else Comparison(result.source, result.value, 7 ^ result.outcomes)
        if op not in ("=", "bvult", "bvugt"):
            return None
        term, c = constants_last(n)
        val = literal(c)
        if val is None:
            return None
        width = term.size()
        if width == 1 and op == "bvugt" and val == 0 and term.eq(n.arg(0)):
            while term.decl().kind() == z3.Z3_OP_EXTRACT and term.params() == [0, 0]:
                extended = term.arg(0)
                if extended.decl().kind() != z3.Z3_OP_ZERO_EXT or extended.arg(0).size() != 1:
                    return None
                term = extended.arg(0)
            if term.decl().kind() == z3.Z3_OP_ITE and literal(term.arg(1)) == 1 and literal(term.arg(2)) == 0:
                return decode(term.arg(0), depth+1)
        if width not in (32, 64):
            return None
        sign = 1 << (width-1)
        inf = 0x7f800000 if width == 32 else 0x7ff0000000000000
        mag = abs_arg(term)
        if mag is not None:
            if source(mag) and op == "bvult" and term.eq(n.arg(0)) and val == inf+1:
                return True  # All registered expressions are finite on the full grid domain.
            if op == "=" and val == 0:
                if source(mag):
                    return Comparison(source(mag), 0.0, 2)
                if mag.decl().name() == "bvor":
                    x, mask = constants_last(mag)
                    if source(x) and literal(mask) is not None:
                        return False if literal(mask) & (sign-1) else Comparison(source(x), 0.0, 2)
        if op == "=" and source(term):
            # Registered expressions cannot produce negative zero.
            if val == sign or not math.isfinite(ieee(val, width)):
                return False
            return Comparison(source(term), ieee(val, width), 2)
        x = key_arg(term)
        if x is not None and op != "=":
            bits = val ^ sign if val & sign else (2*sign-1) ^ val
            value = ieee(bits, width)
            if not math.isfinite(value) or bits == sign:
                return None
            smaller = (op == "bvult") == term.eq(n.arg(0))
            return Comparison(source(x), value, 1 if smaller else 4)

    out = decode(node)
    if isinstance(out, Comparison):
        return out.text()
    if isinstance(out, bool):
        return out
