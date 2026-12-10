"""Compile supported scalar IEEE operations into straight-line LLVM integer expressions."""
import z3



class Bitcode:
    def __init__(self):
        self.lines = []
        self.memo = {}

    def instruction(self, text):
        name = f"%v{len(self.lines)}"
        self.lines.append(f"  {name} = {text}")
        return name

    def resize(self, value, size, target):
        if size == target:
            return value
        op = "zext" if size < target else "trunc"
        return self.instruction(f"{op} i{size} {value} to i{target}")

    def select(self, cond, size, yes, no):
        return self.instruction(f"select i1 {cond}, i{size} {yes}, i{size} {no}")

    def expression(self, node):
        key = node.get_id()
        if key not in self.memo:
            self.memo[key] = self.emit(node)
        return self.memo[key]

    def emit(self, node):
        op = str(node.decl().name())
        if z3.is_bv_value(node):
            return str(node.as_long())
        if z3.is_true(node) or z3.is_false(node):
            return str(node).lower()
        if node.decl().kind() == z3.Z3_OP_UNINTERPRETED:
            if op in ("x", "y") and not node.num_args():
                return "%" + op
            # SMT leaves the NaN payload, and invalid float-to-int results,
            # unspecified. Instantiate only those two underspecified functions.
            if op.startswith("k!") and node.num_args() == 1 and node.size() in (32, 64):
                return str(0x7fc00000 if node.size() == 32 else 0x7ff8000000000000)
            if op.startswith("k!") and node.num_args() == 2:
                return "0"
            raise ValueError(f"Unexpected free floating circuit input {op}")
        parts = node.children()
        args = [self.expression(child) for child in parts]
        width = 1 if z3.is_bool(parts[0]) else parts[0].size()
        size = 1 if z3.is_bool(node) else node.size()
        a = args[0]
        if op == "if":
            return self.select(a, size, args[1], args[2])
        if op == "concat":
            for child, b in zip(parts[1:], args[1:]):
                new = width + child.size()
                a = self.resize(a, width, new)
                a = self.instruction(f"shl i{new} {a}, {child.size()}")
                b = self.resize(b, child.size(), new)
                a = self.instruction(f"or i{new} {a}, {b}")
                width = new
            return a
        if op == "extract":
            _, lo = node.params()
            if lo:
                a = self.instruction(f"lshr i{width} {a}, {lo}")
            return self.resize(a, width, size)
        if op in ("zero_extend", "sign_extend"):
            ext = "zext" if op == "zero_extend" else "sext"
            return self.instruction(f"{ext} i{width} {a} to i{size}")
        if op in ("bvredand","bvredor"):
            pred, val = ("eq", -1) if op == "bvredand" else ("ne", 0)
            return self.instruction(f"icmp {pred} i{width} {a}, {val}")
        if op in ("not", "bvnot"):
            return self.instruction(f"xor i{width} {a}, -1")
        if op == "bvneg":
            return self.instruction(f"sub i{width} 0, {a}")
        compares = {"=":"eq", "distinct":"ne", "bvule":"ule", "bvsle":"sle", "bvult":"ult",
                    "bvslt":"slt", "bvuge":"uge", "bvsge":"sge", "bvugt":"ugt", "bvsgt":"sgt"}
        if op in compares:
            return self.instruction(f"icmp {compares[op]} i{width} {a}, {args[1]}")
        if op in ("bvshl", "bvlshr", "bvashr"):
            shift = {"bvshl":"shl", "bvlshr":"lshr", "bvashr":"ashr"}[op]
            # SMT shifts saturate; LLVM shifts by >= width would be poison.
            b = args[1]
            if z3.is_bv_value(parts[1]) and parts[1].as_long() < width:
                return self.instruction(f"{shift} i{width} {a}, {b}")
            # KLEE instruments *every* variable shift with a runtime check.
            # Constant distances + selects also eliminate those solver queries.
            result = a
            distance = 1
            while distance < width:
                mask = self.instruction(f"and i{width} {b}, {distance}")
                on = self.instruction(f"icmp ne i{width} {mask}, 0")
                shifted = self.instruction(f"{shift} i{width} {result}, {distance}")
                result = self.select(on, width, shifted, result)
                distance *= 2
            large = self.instruction(f"icmp uge i{width} {b}, {distance}")
            fill = self.instruction(f"ashr i{width} {a}, {width-1}") if shift == "ashr" else "0"
            return self.select(large, width, fill, result)
        if op in ("bvudiv_i","bvudiv", "bvurem_i","bvurem"):
            div = op.startswith("bvudiv")
            zero = self.instruction(f"icmp eq i{width} {args[1]}, 0")
            divisor = self.select(zero, width, "1", args[1])
            if width <= 128 and z3.is_bv_value(parts[1]) and parts[1].as_long() != 0:
                res = self.instruction(f"{'udiv' if div else 'urem'} i{width} {a}, {divisor}")
            else:
                # KLEE would instrument symbolic divisors and truncate wide
                # divisors to 64 bits in its guard. Use constant shifts instead.
                wide = width + 1
                d = self.resize(divisor, width, wide)
                rem, quotient = "0", "0"
                for i in reversed(range(width)):
                    shifted = self.instruction(f"lshr i{width} {a}, {i}")
                    bit = self.resize(self.resize(shifted, width, 1), 1, wide)
                    prefix = self.instruction(f"shl i{wide} {rem}, 1")
                    prefix = self.instruction(f"or i{wide} {prefix}, {bit}")
                    take = self.instruction(f"icmp uge i{wide} {prefix}, {d}")
                    diff = self.instruction(f"sub i{wide} {prefix}, {d}")
                    rem = self.select(take, wide, diff, prefix)
                    if div:
                        quotient = self.instruction(f"shl i{width} {quotient}, 1")
                        low = self.resize(take, 1, width)
                        quotient = self.instruction(f"or i{width} {quotient}, {low}")
                res = quotient if div else self.resize(rem, wide, width)
            return self.select(zero, width, "-1" if div else a, res)
        binary = {"and":"and", "or":"or", "xor":"xor", "bvadd":"add","bvsub":"sub","bvmul":"mul",
                  "bvor":"or","bvand":"and","bvxor":"xor"}
        if op not in binary:
            raise ValueError(f"Unsupported floating circuit operator {op}")
        for b in args[1:]:
            a = self.instruction(f"{binary[op]} i{width} {a}, {b}")
        return a


def build_circuits(wrappers, operations):
    """Replace arithmetic and conversion wrappers. Simple compare/negate wrappers stay in C."""
    c_functions, functions = [wrappers], []
    types = {"float": z3.Float32(), "double": z3.Float64()}
    for name in operations:
        fields = name.removeprefix("srh_fp_").split("_")
        op = fields[0]
        if op in ("fcmp", "fneg"):
            continue
        src = fields[1]
        dst = fields[-1]
        def width(typ):
            return {"double":64,"float":32}.get(typ) or int(typ[1:])
        size = width(src)
        x, y = z3.BitVecs("x y", size)
        a = z3.fpBVToFP(x, types[src]) if src in types else x
        b = z3.fpBVToFP(y, types[src]) if src in types else y
        rm = z3.RNE()
        arithmetic = {"fadd":z3.fpAdd, "fsub":z3.fpSub, "fmul":z3.fpMul, "fdiv":z3.fpDiv}
        invalid = None
        if op == "fsub":
            value = z3.fpAdd(rm, a, z3.fpNeg(b))
        elif op in arithmetic:
            value = arithmetic[op](rm, a, b)
        elif op in ("fptrunc", "fpext"):
            value = z3.fpToFP(rm, a, types[dst])
        elif op in ("sitofp", "uitofp"):
            value = (z3.fpSignedToFP if op == "sitofp" else z3.fpUnsignedToFP)(rm, x, types[dst])
        elif op in ("fptosi","fptoui"):
            signed = op == "fptosi"
            result_sort = z3.BitVecSort(width(dst))
            value = (z3.fpToSBV if signed else z3.fpToUBV)(z3.RTZ(), a, result_sort)
            # The truncated integer must be representable (e.g. -0.5 -> unsigned 0).
            rounded = z3.fpRoundToIntegral(z3.RTZ(), a)
            limit = 1 << (width(dst) - int(signed))
            invalid = z3.Or(z3.fpIsNaN(a), z3.fpLT(rounded,z3.FPVal(-limit if signed else 0,types[src])),
                            z3.fpGEQ(rounded,z3.FPVal(limit,types[src])))
        else:
            raise ValueError("Unknown floating operation " + name)
        value = z3.fpToIEEEBV(value) if dst in types else value
        code = Bitcode()
        args = [x,y] if op in arithmetic else [x]
        params = []
        for arg in args:
            raw = str(arg)
            params.append(f"{src} %{raw}_arg" if src in types else f"{src} %{raw}")
            if src in types:
                code.lines.append(f"  %{raw} = bitcast {src} %{raw}_arg to i{size}")
        # Keep the result expression and optional validity predicate alive together
        # while sharing Z3 AST IDs across their emitted instructions.
        def bitblast(expr):
            target = z3.Const("guide_result", expr.sort())
            goal = z3.Then("fpa2bv", "simplify")(target == expr)[0]
            for eq in goal:
                if z3.is_eq(eq):
                    for side in (0,1):
                        if eq.arg(side).eq(target):
                            return eq.arg(1-side)
            raise ValueError("Floating circuit lost its output binding")
        expr = bitblast(value)
        bits = code.expression(expr)
        if invalid is not None:
            flag = bitblast(invalid)
            cond = code.expression(flag)
            code.lines.append(f"  call void @srh_fp_invalid(i1 {cond})")
        if dst in types:
            bits = code.instruction(f"bitcast i{width(dst)} {bits} to {dst}")
        functions += [f"define {dst} @{name}({', '.join(params)}) {{", *code.lines, f"  ret {dst} {bits}", "}"]
    ir = "\n".join(functions)
    if "@srh_fp_invalid(" in ir:
        ir += "\ndeclare void @srh_fp_invalid(i1)\n"
        c_functions.append('void srh_fp_invalid(_Bool invalid) { if (invalid) klee_report_error("source_cast", 0, "Floating conversion outside integer domain", "fpcast.err"); }')
    return "\n".join(c_functions) + "\n", ir + "\n"
