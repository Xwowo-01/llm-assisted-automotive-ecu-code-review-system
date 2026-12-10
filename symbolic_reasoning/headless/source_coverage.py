"""Source coverage goals for CBMC and readers for historical coverage evidence."""
from collections import defaultdict
from ctypes import c_uint
from pathlib import Path
import re

from clang.cindex import Cursor, CursorKind as K, Diagnostic, Index, StorageClass, TypeKind, conf

from .ast_helpers import bare, children
from .model import HEADERS
from .input_projection import candidate_bounds


def is_logical_binary(node):
    # CXBinaryOperator_LAnd and CXBinaryOperator_LOr in the pinned libclang 18.
    operator = conf.lib.clang_getCursorBinaryOperatorKind
    operator.argtypes = [Cursor]
    operator.restype = c_uint
    return operator(node) in (20, 21)


def initialized(var):
    # Token ranges can be empty when a declaration starts with a macro such
    # as stdbool's bool. Ask the same libclang AST used for the inventory.
    initializer = conf.lib.clang_Cursor_getVarDeclInitializer
    initializer.argtypes = [Cursor]
    initializer.restype = Cursor
    return not conf.lib.clang_Cursor_isNull(initializer(var))


class Probes:
    def __init__(self, source):
        self.source = source
        self.statements = []
        self.decisions = []
        self.switches = []
        self.edits = defaultdict(list)
        self.limitations = set()
        self.function = ""

    def text(self, n):
        return self.source[n.extent.start.offset:n.extent.end.offset].decode("utf-8", "replace")

    def site(self, n):
        return dict(line=n.extent.start.line, column=n.extent.start.column,
                    function=self.function, text=self.text(n).strip())

    def issue(self, n, reason):
        self.limitations.add(f"L{n.extent.start.line}: {reason}")

    def insert(self, at, text, closing=False):
        self.edits[at].append((closing, text))

    def wrap(self, n, before, after):
        a, b = n.extent.start.offset, n.extent.end.offset
        if a >= b:
            raise ValueError(f"Cannot map source expression at line {n.location.line}.")
        self.insert(a, before)
        self.insert(b, after, True)

    def logical(self, n):
        n = bare(n)
        parts = children(n)
        if n.kind == K.BINARY_OPERATOR and len(parts) == 2 and is_logical_binary(n):
            a, b = parts
            between = self.source[a.extent.end.offset:b.extent.start.offset]
            op = re.sub(rb"/\*.*?\*/|//[^\n]*", b"", between, flags=re.S).strip()
            if op in (b"&&", b"||"):
                return parts
            self.issue(n, "compound condition inside a macro cannot be split at source locations")
        return []

    def decision(self, n, branch):
        idx = len(self.decisions)
        site = self.site(n)
        site.update(branch=branch, conditions=[])
        self.decisions.append(site)
        self.wrap(n, f"(srh_cov_begin({idx}),srh_cov_end({idx},!!(", ")))")

        def atom(expr):
            operands = self.logical(expr)
            if operands:
                for operand in operands:
                    atom(operand)
                return
            inner = bare(expr)
            if inner.kind == K.UNARY_OPERATOR and self.text(inner).lstrip().startswith("!"):
                operand = children(inner)[0]
                if self.logical(operand):
                    atom(operand)
                    return
            i = len(site["conditions"])
            site["conditions"].append(self.site(expr))
            if i >= 63:
                raise ValueError(f"Decision exceeds 63 conditions at line {site['line']}.")
            self.wrap(expr, f"srh_cov_atom({idx},{i},!!(", "))")
            # A conditional operator or boolean subexpression used as a value
            # inside this atom has its own decision, with a different counter.
            self.expression(inner, skip_logical=True)
        atom(n)

    def expression(self, n, skip_logical=False):
        if n.kind in (K.CXX_UNARY_EXPR, K.GENERIC_SELECTION_EXPR):
            if n.kind == K.GENERIC_SELECTION_EXPR:
                self.issue(n, "generic selection omitted from decision inventory")
            return
        parts = children(n)
        if n.kind == K.CONDITIONAL_OPERATOR and len(parts) == 3:
            if parts[0].extent.start.offset == parts[0].extent.end.offset or (
                    parts[0].extent.start.offset == n.extent.start.offset and parts[0].extent.end.offset == n.extent.end.offset):
                self.issue(n, "conditional operator inside a macro omitted from branch inventory")
                return
            self.decision(parts[0], True)
            for arm in parts[1:]:
                self.expression(arm)
        elif not skip_logical and self.logical(n):
            self.decision(n, False)
        else:
            for part in parts:
                if part.kind.is_expression():
                    self.expression(part)

    def statement(self, n, single=False):
        parts = children(n)
        kind = n.kind
        if kind == K.COMPOUND_STMT:
            for part in parts:
                self.statement(part)
            return
        if kind in (K.LABEL_STMT, K.CASE_STMT, K.DEFAULT_STMT):
            self.statement(parts[-1], True)
            return
        if kind == K.NULL_STMT:
            return
        if kind == K.DECL_STMT:
            runtime = [v for v in parts if v.kind == K.VAR_DECL and v.storage_class != StorageClass.STATIC and
                       (initialized(v) or v.type.kind == TypeKind.VARIABLEARRAY)]
            if not runtime:
                return
        item = self.site(n)
        a, b = n.extent.start.offset, n.extent.end.offset
        if not item["text"]:
            raise ValueError(f"Cannot map statement at line {n.location.line}.")
        probe = self.statement_probe(len(self.statements), item)
        self.statements.append(item)
        if single:
            # Preserve dangling else and the extent of unbraced loop bodies.
            if self.source[b-1:b] not in (b";", b"}") or kind == K.DO_STMT:
                semi = re.match(rb"(?:\s|/\*.*?\*/|//[^\n]*\n)*;", self.source[b:], re.S)
                if not semi:
                    raise ValueError(f"Cannot safely delimit statement at line {item['line']}.")
                b += semi.end()
            self.insert(a, "{ " + probe)
            self.insert(b, " }", True)
        else:
            self.insert(a, probe)
        if kind in (K.IF_STMT, K.WHILE_STMT, K.DO_STMT, K.FOR_STMT, K.SWITCH_STMT):
            item["text"] = self.text(n).split("{", 1)[0].splitlines()[0].strip()
            if kind == K.DO_STMT:
                self.statement(parts[0], True)
                self.decision(parts[1], True)
            elif kind == K.FOR_STMT:
                separators = []
                level = 0
                for token in n.get_tokens():
                    if token.spelling == "(":
                        level += 1
                    elif token.spelling == ")":
                        level -= 1
                        if not level:
                            break
                    elif token.spelling == ";" and level == 1:
                        separators.append(token.location.offset)
                if len(separators) != 2:
                    raise ValueError(f"Cannot map for header at line {item['line']}.")
                for part in parts[:-1]:
                    if separators[0] < part.extent.start.offset < separators[1]:
                        self.decision(part, True)
                    else:
                        self.expression(part)
                self.statement(parts[-1], True)
            elif kind == K.SWITCH_STMT:
                self.switch(n, parts)
            else:
                self.decision(parts[0], True)
                for arm in parts[1:]:
                    self.statement(arm, True)
        elif kind == K.DECL_STMT:
            for var in runtime:
                self.expression(var)
        elif kind.is_expression() or kind in (K.RETURN_STMT, K.BREAK_STMT, K.CONTINUE_STMT, K.GOTO_STMT):
            self.expression(n)
        else:
            self.issue(n, f"unsupported {kind.name} statement")

    def statement_probe(self, index, item):
        return f"srh_cov_stmt({index}); "

    def switch(self, n, parts):
        # Compare the promoted controlling value with the actual case constants.
        # Fall-through into a later case must not count as dispatch to that case.
        cond, body = parts
        cases = []
        fallback = dict(self.site(cond), text="no matching case")
        def labels(node):
            nonlocal fallback
            if node.kind == K.SWITCH_STMT:
                return
            if node.kind == K.CASE_STMT:
                members = children(node)
                if len(members) != 2:
                    raise ValueError(f"Cannot map extended case label at line {node.location.line}.")
                value = members[0]
                cases.append(self.site(value))
            if node.kind == K.DEFAULT_STMT:
                fallback = dict(self.site(node), text="default")
            for child in children(node):
                labels(child)
        labels(body)
        item = self.site(cond)
        item.update(cases=cases, fallback=fallback)
        idx = len(self.switches)
        self.switches.append(item)
        prefix = "(__extension__ ({ __auto_type srh_cov_key = +("
        arms = "".join(f"case {c['text']}: srh_cov_switch({idx},{i}); break; " for i,c in enumerate(cases))
        suffix = f"); switch (srh_cov_key) {{ {arms} default: srh_cov_switch({idx},{len(cases)}); }} srh_cov_key; }}))"
        self.wrap(cond, prefix, suffix)
        self.expression(cond)
        self.statement(body, True)

    def generate(self, path, hook=None, plan=None):
        tu = Index.create().parse(str(path.resolve()), args=["-xc", "-std=c11", "-target", "x86_64-linux-gnu",
                                  "-nostdinc", "-I" + str(HEADERS)])
        if any(d.severity >= Diagnostic.Error for d in tu.diagnostics):
            raise ValueError("Clang could not parse the source for coverage.")
        functions = []
        for fn in children(tu.cursor):
            if fn.kind == K.FUNCTION_DECL and fn.is_definition() and Path(fn.location.file.name) == path.resolve():
                functions.append(fn)
                self.function = fn.spelling
                body = next(child for child in children(fn) if child.kind == K.COMPOUND_STMT)
                self.statement(body)
        self.input_bounds = candidate_bounds(functions, plan) if plan else {}
        if hook is not None:
            self.edits[hook+1].insert(0, (False, "srh_set_state();"))
        source = self.source
        for pos, entries in sorted(self.edits.items(), reverse=True):
            fragment = "".join(t for close,t in reversed(entries) if close) + "".join(t for close,t in entries if not close)
            source = source[:pos] + fragment.encode() + source[pos:]
        return source


class CbmcStatementGoals(Probes):
    """Insert one CBMC cover goal per executable statement in a separate driver."""
    marker_file = "srh_statement_goals.c"

    def statement_probe(self, index, item):
        return (f'\n#line {index + 1} "{self.marker_file}"\n__CPROVER_cover(1);\n'
                f'#line {item["line"]} "source.c"\n')

    def decision(self, n, branch):
        pass  # CBMC instruments branches and MC/DC in the unmodified driver.

    def expression(self, n, skip_logical=False):
        pass

    def switch(self, n, parts):
        self.statement(parts[1], True)

    def prepare(self, folder, plan):
        driver = (folder / "cbmc_driver.c").read_text(encoding="utf8")
        target = next((p for p in ("cbmc_with_hook.c","with_hook.c") if f'#include "{p}"' in driver), "source.c")
        source = self.generate(folder / "source.c", plan["entry"]["body_offset"] if target != "source.c" else None)
        if self.limitations:
            raise ValueError("; ".join(sorted(self.limitations)))
        (folder / "cbmc_statements_source.c").write_bytes(
            b'#line 1 "source.c"\n' + source.removeprefix(b"\xef\xbb\xbf"))
        (folder / "cbmc_statements_driver.c").write_text(
            driver.replace(f'#include "{target}"', '#include "cbmc_statements_source.c"'), encoding="utf8")


def summarize(probes, runs):
    statements, switches = {}, {}
    vectors = defaultdict(lambda: defaultdict(list))
    for run in runs:
        if not run["ok"]:
            continue
        for event in run["events"]:
            kind, *fields = event.split()
            if kind == "D":
                idx, seen, truth, outcome = map(int, fields)
                tests = vectors[idx][seen, truth, outcome]
                if len(tests) < 2:
                    tests.append(run["test"])
            elif kind == "S":
                statements.setdefault(int(fields[0]), run["test"])
            elif kind == "W":
                switches.setdefault(int(fields[0]), run["test"])
    stmts = [dict(site, test=statements.get(i)) for i, site in enumerate(probes.statements)]
    branches, conditions = [], []
    for idx, site in enumerate(probes.decisions):
        metadata = {k:site[k] for k in ("line","column","text","function")}
        observations = vectors[idx]
        def outcome_test(value):
            return next((tests[0] for (_,_,result), tests in observations.items() if result == value), None)
        if site["branch"]:
            for value in (False, True):
                branches.append(dict(metadata, outcome=str(value).lower(), test=outcome_test(value)))
        for atom, cond in enumerate(site["conditions"]):
            mask = 1 << atom
            pair = None
            # Short-circuited operands have no observed value. A pair may agree
            # on those don't-cares; every other jointly evaluated operand must agree.
            for (seen, bits, result), tests in observations.items():
                if result or not seen & mask:
                    continue
                for (seen2, bits2, result2), others in observations.items():
                    if not result2 or not seen2 & mask or (seen & seen2 & (bits ^ bits2)) != mask:
                        continue
                    pair = next(([a,b] for a in tests for b in others if a != b), None)
                    if pair:
                        break
                if pair:
                    break
            values = {bool(bits & mask) for seen, bits, _ in observations if seen & mask}
            conditions.append(dict(cond, decision=site["text"], observed=sorted(values), pair=pair))
    offset = 0
    for switch in probes.switches:
        for label in [*switch["cases"], switch["fallback"]]:
            branches.append(dict(line=label["line"], column=label["column"], function=switch["function"],
                                 text=switch["text"], outcome=label["text"], test=switches.get(offset)))
            offset += 1
    return {"statements":stmts, "branches":branches, "mcdc":conditions}


def replay_conditions(probes, events):
    """One entry per source occurrence. Short-circuited operands have no outcome."""
    observed = defaultdict(set)
    cases = [label for switch in probes.switches for label in [*switch["cases"], switch["fallback"]]]
    for event in events:
        kind, *fields = event.split()
        if kind == "D":
            idx, seen, bits, _ = map(int, fields)
            for i, atom in enumerate(probes.decisions[idx]["conditions"]):
                if seen & (1 << i):
                    observed[atom["line"], atom["column"], atom["text"], "condition"].add(bool(bits & (1 << i)))
        elif kind == "W":
            label = cases[int(fields[0])]
            observed[label["line"], label["column"], label["text"], "switch"].add(True)
    return [dict(line=line, column=column, text=text, kind=kind, outcomes=sorted(values))
            for (line, column, text, kind), values in sorted(observed.items())]


def measure(folder, plan, samples, seconds):
    """Compatibility result for callers of the retired native replay backend."""
    return dict(status="unavailable", total_tests=len(samples), executed_tests=0,
                source_sha256=plan.get("source_sha256"),
                reason="Native replay is disabled. Use KLEE model observations.")
