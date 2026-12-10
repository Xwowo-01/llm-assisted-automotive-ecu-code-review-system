"""Match an observed KLEE branch to the original C comparison at its debug location."""
from pathlib import Path
import re

from clang.cindex import CursorKind, Index, Diagnostic

from .ast_helpers import children
from .model import HEADERS


# IEEE unordered comparisons have different complements in the presence of NaN.
# Only accept the exact LLVM predicate Clang uses for the matching C operator.
PREDICATES = {"eq": "==", "oeq": "==", "ne": "!=", "une": "!="}
for prefix in ("s", "u", "o"):
    PREDICATES.update({prefix + key: value for key, value in
                       (("lt", "<"), ("le", "<="), ("gt", ">"), ("ge", ">="))})

MARKER = "; srh-branch-v1\t"


def observed_path(script, sites):
    """Keep only LLVM predicates with a verified matching C comparison."""
    path = []
    for record in script.splitlines():
        if not record.startswith("; srh-path-v1\t"):
            continue
        fields = record.split("\t")
        if len(fields) != 8:
            continue
        _, function, line, column, predicate, _, visit, taken = fields
        if not all(v.isdecimal() for v in (line, column, visit)) or taken not in ("0", "1"):
            continue
        condition = sites.get((function, int(line), int(column), PREDICATES.get(predicate)))
        if condition:
            path.append(dict(function=function, line=int(line), column=int(column),
                             condition=condition, taken=taken == "1", visit=int(visit)))
    return path


def comparison_sites(path):
    """Use the operator's exact token offset, including its enclosing function."""
    path = path.resolve()
    raw = path.read_bytes()
    unit = Index.create().parse(str(path), args=["-xc", "-std=c11", "-target", "x86_64-linux-gnu",
                                                 "-nostdinc", "-I" + str(HEADERS)])
    if any(d.severity >= Diagnostic.Error for d in unit.diagnostics):
        return {}
    sites = {}
    for fn in unit.cursor.get_children():
        if (fn.kind != CursorKind.FUNCTION_DECL or not fn.is_definition() or
                not fn.location.file or Path(fn.location.file.name).resolve() != path):
            continue
        for node in fn.walk_preorder():
            if node.kind != CursorKind.BINARY_OPERATOR:
                continue
            operands = children(node)
            if len(operands) != 2:
                continue
            lo, hi = operands[0].extent.end.offset, operands[1].extent.start.offset
            tokens = [t for t in node.get_tokens() if lo <= t.location.offset < hi
                      and t.spelling in PREDICATES.values()]
            if len(tokens) != 1:
                continue
            token = tokens[0]
            if not token.location.file or Path(token.location.file.name).resolve() != path:
                continue
            start, end = node.extent.start.offset, node.extent.end.offset
            expr = raw[start:end].decode("utf-8-sig", errors="replace").strip()
            # Do not put bit-manipulation expressions into the human report.
            if not expr or re.search(r"<<|>>|[~^]|(?<![&])&(?![&])|(?<![|])\|(?![|])", expr):
                continue
            key = (fn.spelling, token.location.line, token.location.column, token.spelling)
            sites[key] = expr if key not in sites else None
    return sites


def source_groups(script, sites):
    groups = []
    for record in script.splitlines():
        if not record.startswith(MARKER):
            continue
        fields = record[len(MARKER):].split("\t")
        if len(fields) != 9:
            continue
        total, indices, fn, line, col, pred, callers, visit, taken = fields
        if (not all(re.fullmatch(r"[1-9]\d*", n) for n in [total, line, col, visit, *indices.split(",")])
                or taken not in ("0", "1") or pred not in PREDICATES
                or callers and not re.fullmatch(r"\d+:\d+(?:/\d+:\d+)*", callers)):
            continue
        expr = sites.get((fn, int(line), int(col), PREDICATES[pred]))
        if not expr:
            continue
        # Negating the original test remains exact even for unordered FP operands.
        condition = expr if taken == "1" else f"!({expr})"
        frames = callers.split("/") if callers else []
        cn = f"第 {line} 行"
        en = f"L{line}"
        if frames:
            chain = " → ".join(frames)
            cn += f"，调用处 {chain}"
            en += f", called at {chain}"
        if visit != "1":
            cn += f"，第 {visit} 次"
            en += f", visit {visit}"
        groups.append(dict(total=int(total), indices=[int(x) for x in indices.split(",")],
                           text=(f"{condition}（{cn}）", f"{condition} ({en})")))
    return groups
