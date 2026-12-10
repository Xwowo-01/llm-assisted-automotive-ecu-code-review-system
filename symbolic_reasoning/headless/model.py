"""Structural entry discovery and shared, reviewable input model."""
import hashlib
from pathlib import Path

from .ast_helpers import assignment, bare, called, children, ref
from .entry import closure, discover_entry, integer_constant, op_name

from clang.cindex import CursorKind as K, Diagnostic, Index, StorageClass, TypeKind as T

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
INTS = {T.SHORT, T.USHORT, T.INT, T.UINT, T.LONG, T.ULONG, T.LONGLONG,
        T.ULONGLONG, T.SCHAR, T.UCHAR}
FLOATS = {T.FLOAT, T.DOUBLE}
SCALARS = INTS | FLOATS | {T.BOOL}
UNSIGNED = {T.USHORT, T.UINT, T.ULONG, T.ULONGLONG, T.UCHAR}
HEADERS = HERE / "headers"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def output_only(f, p, defs, seen=frozenset()):
    key = p.get_usr()
    if key in seen:
        return False
    refs = {x.location.offset for x in f.walk_preorder() if ref(x) == key and x.kind == K.DECL_REF_EXPR}
    safe = set()
    for n in f.walk_preorder():
        if assignment(n):
            lhs = bare(children(n)[0])
            if lhs.kind == K.UNARY_OPERATOR and next(iter(lhs.get_tokens())).spelling == "*":
                operand = bare(children(lhs)[0])
                if ref(operand) == key:
                    safe.add(operand.location.offset)
        if n.kind == K.CALL_EXPR and called(n) in defs:
            target = defs[called(n)]
            for arg, par in zip(n.get_arguments(), target.get_arguments()):
                if ref(arg) == key and output_only(target, par, defs, seen | {key}):
                    safe.add(bare(arg).location.offset)
    # A top-level unconditional store also permits subsequent scalar loads of *p.
    # A jump into the block could bypass that store, so reject that case.
    body = next(n for n in children(f) if n.kind == K.COMPOUND_STMT)
    if not any(n.kind == K.GOTO_STMT for n in f.walk_preorder()):
        written = False
        for stmt in children(body):
            if written:
                for expr in stmt.walk_preorder():
                    if expr.kind == K.UNARY_OPERATOR and next(iter(expr.get_tokens())).spelling == "*":
                        operand = bare(children(expr)[0])
                        if ref(operand) == key:
                            safe.add(operand.location.offset)
            if assignment(stmt):
                lhs = bare(children(stmt)[0])
                if lhs.kind == K.UNARY_OPERATOR and next(iter(lhs.get_tokens())).spelling == "*" and ref(children(lhs)[0]) == key:
                    written = True
    return bool(refs) and refs == safe


def definitely_written(f, param, defs, seen=frozenset()):
    """Check every reachable return/fallthrough using straight-line, if and direct calls."""
    key = param.get_usr()
    if key in seen:
        return False
    def visit(n, states):
        if not states:
            return set(), set()
        parts = children(n)
        if n.kind == K.RETURN_STMT:
            return set(), states
        if n.kind == K.COMPOUND_STMT:
            exits = set()
            for part in parts:
                states, returned = visit(part, states)
                exits.update(returned)
            return states, exits
        if n.kind == K.IF_STMT:
            yes, ret = visit(parts[1], states)
            no, other = visit(parts[2], states) if len(parts) == 3 else (states, set())
            return yes | no, ret | other
        if assignment(n):
            lhs = bare(parts[0])
            if lhs.kind == K.UNARY_OPERATOR and ref(children(lhs)[0]) == key:
                return {True}, set()
        if n.kind == K.CALL_EXPR and called(n) in defs:
            target = defs[called(n)]
            for arg, par in zip(n.get_arguments(), target.get_arguments()):
                if ref(arg) == key and definitely_written(target, par, defs, seen | {key}):
                    return {True}, set()
        return states, set()
    if any(n.kind in {K.GOTO_STMT, K.SWITCH_STMT, K.WHILE_STMT, K.DO_STMT, K.FOR_STMT}
           for n in f.walk_preorder()):
        return False
    body = next(n for n in children(f) if n.kind == K.COMPOUND_STMT)
    live, returns = visit(body, {False})
    return (live | returns) == {True}


def variable(n, f):
    typ = n.type.get_canonical()
    point = typ.kind == T.POINTER
    scalar = typ.get_pointee().get_canonical() if point else typ
    enum_decl = scalar.get_declaration() if scalar.kind == T.ENUM else None
    representation = enum_decl.enum_type if enum_decl else scalar
    scope = ("parameter" if n.kind == K.PARM_DECL else
             "block_static" if f and n.storage_class == StorageClass.STATIC else
             "local" if f else "file_static" if n.storage_class == StorageClass.STATIC else "global")
    return dict(id=f"{f or 'file'}/{n.spelling}@{n.location.line}:{n.location.column}",
                symbol=f"v_{n.spelling}_{n.location.line}_{n.location.column}", name=n.spelling, function=f, scope=scope, line=n.location.line, column=n.location.column,
                type=n.type.spelling, c_type=scalar.spelling, pointer=point,
                pointee_spelling=n.type.get_pointee().spelling if point else None, enum=scalar.kind == T.ENUM,
                enum_values=([{"name":e.spelling,"value":e.enum_value} for e in children(enum_decl)
                              if e.kind == K.ENUM_CONSTANT_DECL] if enum_decl else []),
                numeric=scalar.kind in SCALARS or bool(enum_decl), floating=scalar.kind in FLOATS,
                boolean=scalar.kind == T.BOOL, signed=representation.kind in INTS - UNSIGNED,
                bits=8 * scalar.get_size() if scalar.kind in SCALARS or enum_decl else None,
                const=scalar.is_const_qualified(), volatile=scalar.is_volatile_qualified(),
                role="internal", options=["preserve"], default="preserve")


def constant_feeds(function, global_ids):
    """Recognize local static integers used only as a direct source for global data."""
    candidates, reads, assignments, ignored = {}, {}, {}, set()
    for node in function.walk_preorder():
        if node.kind == K.VAR_DECL and node.storage_class == StorageClass.STATIC:
            typ = node.type.get_canonical()
            init = [c for c in children(node) if c.kind.is_expression()]
            if typ.kind in INTS and not typ.is_volatile_qualified() and len(init) == 1:
                value = integer_constant(init[0])
                bits, signed = 8 * typ.get_size(), typ.kind not in UNSIGNED
                if value is not None and -(1 << (bits-1)) * signed <= value < (1 << (bits-int(signed))):
                    candidates[node.get_usr()] = (node.spelling, value)
        elif node.kind == K.DECL_REF_EXPR:
            reads.setdefault(ref(node), set()).add(node.location.offset)
        elif node.kind == K.BINARY_OPERATOR and assignment(node):
            lhs, rhs = map(bare, children(node))
            if ref(lhs) in global_ids and rhs.kind == K.DECL_REF_EXPR:
                assignments.setdefault(ref(rhs), {})[rhs.location.offset] = (lhs.spelling, lhs.location.line)
        elif node.kind == K.CSTYLE_CAST_EXPR and node.type.get_canonical().kind == T.VOID:
            for child in children(node):
                if bare(child).kind == K.DECL_REF_EXPR:
                    ignored.add(bare(child).location.offset)
    result = []
    for key, (name, value) in candidates.items():
        writes = assignments.get(key, {})
        if writes and reads[key] - ignored == set(writes):
            result.extend(dict(function=function.spelling, source=name, value=value, target=target, line=line)
                          for target, line in writes.values())
    return result


def inspect(path, entry_choice=None, *, symbolic_floats=True):
    source = path.read_bytes()
    plan = dict(schema="c-review-plan/2", entry_choice=None, source_sha256=sha(path), target="x86_64-linux-gnu LP64 C11",
                entry={"kind": "unresolved"}, functions=[], variables=[], blockers=[], selection={},
                headers_sha256={h.name: sha(h) for h in sorted(HEADERS.glob("*.h"))})
    errors = plan["blockers"]
    if len(source.splitlines()) > 500:
        errors.append("Source exceeds the 500-line input profile.")
    tu = Index.create().parse(str(path.resolve()), args=["-xc", "-std=c11", "-target", "x86_64-linux-gnu",
        "-nostdinc", "-I" + str(HEADERS), "-Werror=implicit-function-declaration"])
    errors.extend(f"Clang L{d.location.line}: {d.spelling}" for d in tu.diagnostics if d.severity >= Diagnostic.Error)
    # A single-file model cannot silently depend on host project headers.
    for inc in tu.get_includes():
        if Path(inc.include.name).resolve().parent != HEADERS:
            errors.append("External project header is outside the single-file model.")
    if errors:
        return plan

    def own(n):
        return n.location.file and Path(n.location.file.name).resolve() == path.resolve()

    top = [n for n in children(tu.cursor) if own(n)]
    defs = {n.spelling: n for n in top if n.kind == K.FUNCTION_DECL and n.is_definition()}
    globals_ = [n for n in top if n.kind == K.VAR_DECL]
    graph, external, uses = {}, {}, {}
    for name, f in defs.items():
        names = [called(n) for n in f.walk_preorder() if n.kind == K.CALL_EXPR]
        graph[name] = sorted(set(x for x in names if x in defs))
        external[name] = {x or "<indirect>" for x in names if x not in defs}
        uses[name] = {ref(n) for n in f.walk_preorder() if n.kind == K.DECL_REF_EXPR}
        plan["functions"].append(dict(name=name, line=f.location.line, type=f.type.spelling,
                                      return_type=f.result_type.get_canonical().spelling, numeric_return=f.result_type.get_canonical().kind in SCALARS,
                                      calls=graph[name], external=sorted(external[name])))
    entry = plan["entry"] = discover_entry(top, defs, graph, globals_, uses)
    if entry_choice is not None:
        if entry_choice not in entry["review_pairs"]:
            raise ValueError("Entry choice must be one of this source's proposed init/step pairs.")
        entry.update(kind="reviewed_pair" if entry_choice["init"] else "reviewed_step", **entry_choice)
        plan["entry_choice"] = entry_choice.copy()
    kind, step, init = entry["kind"], entry.get("step"), entry.get("init")
    if step:
        if kind == "main":
            plan["entry"]["body_offset"] = next(n.extent.start.offset for n in children(defs[step]) if n.kind == K.COMPOUND_STMT)
        reached = closure(step, graph) | (closure(init, graph) if init else set())
        global_ids = {node.get_usr() for node in globals_}
        plan["constant_feeds"] = [item for name in sorted(reached) for item in constant_feeds(defs[name], global_ids)]
        if any(n.kind == K.ASM_STMT for f in reached for n in defs[f].walk_preorder()):
            errors.append("Inline assembly requires an external execution model.")
        unsupported = set.union(*(external[f] for f in reached)) - {"__assert_fail"}
        if unsupported:
            errors.append("Unmodelled external or indirect call: " + ", ".join(sorted(unsupported)))
        defined = {n.get_usr() for n in globals_ if n.storage_class != StorageClass.EXTERN or n.is_definition()}
        for v in globals_:
            if v.get_usr() not in defined and any(v.get_usr() in uses[f] for f in reached):
                errors.append("External object has no definition: " + v.spelling)
        if kind == "main" and list(defs[step].get_arguments()):
            errors.append("main arguments require an explicit environment model.")
        if any(defs[f].type.is_function_variadic() for f in reached):
            errors.append("Variadic functions require an explicit model.")
        if any(f in closure(c, graph) for f in reached for c in graph[f]):
            errors.append("Recursive call graph requires an explicit bound.")
    else:
        if not entry["review_pairs"]:
            errors.append("No unambiguous supported entry configuration.")
        unknown = set().union(*external.values()) - {"__assert_fail"}
        if unknown:
            errors.append("Unmodelled calls in candidate functions: " + ", ".join(sorted(unknown)))

    def record(n, fname=None):
        v = variable(n, fname)
        editable = v["numeric"] and not v["pointer"] and not v["volatile"]
        if fname in {step, init} and fname is not None and n.kind == K.PARM_DECL:
            if v["pointer"] and (v["numeric"] or v["enum"]) and not v["const"] and output_only(defs[fname], n, defs):
                v.update(role="output_storage", always_written=definitely_written(defs[fname], n, defs))
            elif editable:
                v.update(role="initialization_input" if fname == init else "entry_input",
                         options=["symbolic", "fixed"], default="symbolic")
            else:
                errors.append("Unsupported entry parameter: " + v["id"])
        elif not fname and editable and not v["const"] and n.storage_class != StorageClass.EXTERN:
            v.update(role="persistent_state", options=["preserve", "symbolic", "fixed"])
        if not symbolic_floats and v["floating"] and "symbolic" in v["options"]:
            v["options"].remove("symbolic")
            if v["default"] == "symbolic":
                v["default"] = "fixed"
        if v["options"] != ["preserve"]:
            choice = {"mode": v["default"]}
            if not symbolic_floats and v["floating"] and v["default"] == "fixed":
                choice["value"] = 0.0
            plan["selection"][v["id"]] = choice
        plan["variables"].append(v)

    global_decls = {}
    for n in globals_:
        if n.get_usr() not in global_decls or n.is_definition() or n.storage_class != StorageClass.EXTERN:
            global_decls[n.get_usr()] = n
    for n in global_decls.values():
        record(n)
    for name, f in defs.items():
        for n in f.walk_preorder():
            if n.kind in (K.PARM_DECL, K.VAR_DECL):
                record(n, name)
    candidates = plan["observation_candidates"] = []
    for f in plan["functions"]:
        if f["name"] in (init, step) and f["numeric_return"]:
            typ = defs[f["name"]].result_type.get_canonical()
            candidates.append(dict(id="return/"+f["name"], name=f["name"], function=f["name"], role="return",
                                   type=typ.spelling, bits=typ.get_size()*8, floating=typ.kind in FLOATS,
                                   boolean=typ.kind == T.BOOL, signed=typ.kind in INTS-UNSIGNED,
                                   line=f["line"], default=True))
    written = set()
    if step:
        for fn in reached:
            for n in defs[fn].walk_preorder():
                if (assignment(n) or n.kind == K.COMPOUND_ASSIGNMENT_OPERATOR or
                        n.kind == K.UNARY_OPERATOR and op_name(n) in {"++", "--"}):
                    written.add(ref(children(n)[0]))
    written_names = {n.spelling for usr,n in global_decls.items() if usr in written}
    for v in plan["variables"]:
        if v["role"] == "output_storage" and v.get("always_written"):
            default = True
        elif step and v["role"] == "persistent_state":
            default = v["name"] in written_names
        else:
            continue
        candidates.append(dict(id=v["id"], name=v["name"], function=v["function"], role=v["role"],
                               type=v["c_type"], bits=v["bits"], boolean=v["boolean"], signed=v["signed"],
                               floating=v["floating"], line=v["line"], default=bool(default)))
    plan["observations"] = [v["id"] for v in candidates if v["default"]]
    if any(n.spelling.startswith("srh_") for n in tu.cursor.walk_preorder() if own(n)) or b"srh_" in source:
        errors.append("Source uses the reserved generated prefix srh_.")
    return plan



