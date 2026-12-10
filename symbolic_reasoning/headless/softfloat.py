"""Lower scalar Clang 13 FP instructions to calls to the scalar floating-point adapter.

The original/load/store ABI is retained. LLVM bitcasts preserve all operand bits.
Only the strictly recognized, non-fast-math scalar instructions are accepted.
"""
import re

FP = {"float": ("f32", "unsigned int", "0x80000000U"),
      "double": ("f64", "unsigned long", "0x8000000000000000UL")}
OPS = r"fadd|fsub|fmul|fdiv|fneg|fcmp|fpext|fptrunc|sitofp|uitofp|fptosi|fptoui"
TYPES = dict(float="float", double="double", i1="_Bool", i8="unsigned char", i16="unsigned short",
             i32="unsigned int", i64="unsigned long")
ARG = r"(?:%[-\w.$]+|0x[0-9A-Fa-f]+|[-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?|true|false)"
PRELUDE = """
typedef union { float f; unsigned int u; } srh_f32;
typedef union { double f; unsigned long u; } srh_f64;
extern void klee_report_error(const char *, int, const char *, const char *);
"""


def lower(text):
    declarations, wrappers, counts = {}, {}, {}
    result = []
    for line in text.splitlines():
        if not re.search(r"^\s*%[-\w.$]+ = (?:" + OPS + r")\b", line):
            # No silent native FP math, intrinsics, vector operations or constant expressions.
            code = line.split("!", 1)[0]
            if (re.search(r"\b(?:" + OPS + r"|frem)\s+(?:\(|(?:float|double|<)|\w+ )", code)
                    or re.search(r"@llvm\.(?:fm|fabs|sqrt|round|ceil|floor|pow|sin|cos|exp|log|minnum|maxnum|copysign|experimental\.constrained)", code)
                    or re.search(r"\b(?:x86_fp80|fp128|half|bfloat)\b", code)):
                raise ValueError("Unsupported floating instruction: " + line.strip()[:160])
            result.append(line)
            continue
        dest, expr = line.split(" = ", 1)
        expr, sep, meta = expr.partition(", !")
        m = re.fullmatch(r"(" + OPS + r")(?: ([a-z]+))? (float|double|i\d+) (" + ARG +
                         r")(?:(?:, (" + ARG + r"))|(?: to (float|double|i\d+)))?", expr)
        if not m:
            raise ValueError("Unsupported floating operand: " + expr)
        op, pred, src, a, b, to = m.groups()
        ret = to or ("i1" if op == "fcmp" else src)
        if src not in TYPES or ret not in TYPES or (op != "fcmp" and pred):
            raise ValueError("Unsupported floating type or flag: " + expr)
        name = "srh_fp_" + "_".join(filter(None, (op, pred, src, to)))
        args = [(src, a)] + ([(src, b)] if b else [])
        result.append(dest + " = call " + ret + " @" + name + "(" +
                      ", ".join(t + " " + val for t, val in args) + ")" + (sep + meta if sep else ""))
        declarations[name] = "declare " + ret + " @" + name + "(" + ", ".join(t for t, _ in args) + ")"
        counts[name] = counts.get(name, 0) + 1
        if name in wrappers or op not in ("fcmp", "fneg"):
            continue
        ft = src if src in FP else to
        prefix, uint, sign = FP[ft]
        raw = "srh_" + prefix
        params = TYPES[src] + " a" + (", " + TYPES[src] + " b" if b else "")
        body = []
        if src in FP:
            body += [f"{uint} x = ({raw}){{.f=a}}.u;"]
            if b:
                body += [f"{uint} y = ({raw}){{.f=b}}.u;"]
        if op == "fneg":
            body += [f"return ({raw}){{.u=x ^ {sign}}}.f;"]
        elif op == "fcmp":
            inf = "0x7f800000U" if ft == "float" else "0x7ff0000000000000UL"
            body += [f"_Bool nan = ((x & ~{sign}) > {inf}) | ((y & ~{sign}) > {inf});",
                     f"_Bool eq = (x == y) | (((x | y) & ~{sign}) == 0);",
                     f"{uint} kx = (x & {sign}) ? ~x : (x ^ {sign});",
                     f"{uint} ky = (y & {sign}) ? ~y : (y ^ {sign});"]
            comps = {"eq":"eq", "ne":"!eq", "lt":"(!eq & (kx < ky))", "gt":"(!eq & (kx > ky))",
                     "le":"(eq | (kx < ky))", "ge":"(eq | (kx > ky))"}
            if pred in {"uno", "ord", "true", "false"}:
                expression = {"uno":"nan", "ord":"!nan", "true":"1", "false":"0"}[pred]
            elif pred and pred[:1] in ("o", "u") and pred[1:] in comps:
                expression = ("!nan & " if pred[0] == "o" else "nan | ") + comps[pred[1:]]
            else:
                raise ValueError("Unknown fcmp predicate: " + str(pred))
            body += ["return " + expression + ";"]
        wrappers[name] = TYPES[ret] + " " + name + "(" + params + ") {\n  " + "\n  ".join(body) + "\n}"
    return "\n".join(result + list(declarations.values())) + "\n", PRELUDE + "\n".join(wrappers.values()), counts
