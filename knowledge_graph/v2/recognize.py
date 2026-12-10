"""Recognize terms and conservative C structures, with locations in supplied inputs."""
import re
from collections import defaultdict
from pathlib import Path


SOURCE_FILESYSTEM = Path(__file__).with_name("source_filesystem.json").resolve()


def words(text):
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    text = re.sub(r"([A-Z])([A-Z][a-z])", r"\1 \2", text)
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


class Lexicon:
    def __init__(self, graph):
        self.entries = defaultdict(list)
        for key, n in graph.nodes.items():
            if n.get("mode") == "lexical":
                aliases = [n["name"], *n["aliases"].split(",")]
                for alias in sorted({words(a) for a in aliases} - {""}):
                    self.entries[alias.split()[0]].append((alias.split(),key))

    def match(self, text):
        tokens = words(text).split()
        result = set()
        for i, token in enumerate(tokens):
            for alias,key in self.entries.get(token,()):
                if tokens[i:i+len(alias)] == alias:
                    result.add(key)
        return sorted(result)


class Focus:
    def __init__(self, channel, name):
        self.channel, self.name = channel,name
        self.hits = defaultdict(list)
        self.withheld = []
        self.joint_terms = []
        self.grade = None
        self.outputs = []
        self.parameter_divisors = {}

    def add(self, key, line, text, **extra):
        point = dict(line=line, text=text, **extra)
        if point not in self.hits[key]:
            self.hits[key].append(point)


def lexical_fallback(text, lex):
    """Keep each identifier independent when the active translation unit is unknown."""
    def blank(m):
        return re.sub(r"[^\r\n]", " ", m[0])
    clean=re.sub(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',blank,text)
    groups={}
    depth=0
    continuation=False
    for line,raw in enumerate(clean.splitlines(),1):
        directive=re.match(r"^\s*(?:#|%:)\s*(\w+)",raw)
        if directive or continuation:
            if directive and not continuation:
                kind=directive[1]
                if kind in {"if","ifdef","ifndef"}:
                    depth+=1
                elif kind=="endif":
                    depth=max(0,depth-1)
            continuation=raw.rstrip().endswith("\\")
            continue
        if depth:
            continue
        for name in re.findall(r"\b[A-Za-z_]\w*\b",raw):
            terms=tuple(lex.match(name))
            if terms:
                f=groups.setdefault(terms,Focus("source-lexical","unverified names · "+", ".join(terms)))
                for term in terms:
                    f.add(term,line,name)
    return list(groups.values())


def source_foci(raw, lex, notes, *, document_supplied=False):
    try:
        from clang.cindex import CursorKind as K, TypeKind as T, Index, Diagnostic, StorageClass, TranslationUnitLoadError
        from symbolic_reasoning.headless.ast_helpers import children, ref, bare, called
        from symbolic_reasoning.headless.entry import op_name, integer_constant
        from symbolic_reasoning.headless.model import HEADERS, INTS
        from .source_patterns import decision_patterns
        from .numeric_evidence import NumericOrigins, integer_range, product_fits, resolved_shift
    except (ImportError, RuntimeError, OSError) as exc:
        notes.append(f"Source AST unavailable: {exc}")
        return []
    virtual = HEADERS / "__graph_v2_input__.c"
    # Clang evaluates the real preprocessor branches. Its input filesystem
    # exposes only this snapshot and the controlled headers, including to __has_include.
    try:
        inputs = [(str(virtual), raw), *((str(h), h.read_bytes()) for h in sorted(HEADERS.glob("*.h")))]
        tu = Index.create().parse(str(virtual), args=["-xc","-std=c11","-target","x86_64-linux-gnu",
              "-nostdinc","-I"+str(HEADERS),"-ivfsoverlay",str(SOURCE_FILESYSTEM)], unsaved_files=inputs)
    except (RuntimeError, TranslationUnitLoadError, OSError) as exc:
        notes.append(f"Source AST unavailable: {exc}")
        return []
    errors = [str(d) for d in tu.diagnostics if d.severity >= Diagnostic.Error]
    if errors:
        notes.append("Source AST rejected: "+errors[0])
        return []
    roots = [n for n in children(tu.cursor) if n.location.file and Path(n.location.file.name)==virtual]
    functions = [n for n in roots if n.kind==K.FUNCTION_DECL and n.is_definition()]
    stores = {n.get_usr() for n in roots if n.kind==K.VAR_DECL and not n.type.is_const_qualified()}
    by_id = {f.get_usr():f for f in functions}
    prior = defaultdict(set)
    bindings=defaultdict(list)
    for f in functions:
        for n in f.walk_preorder():
            if n.kind == K.VAR_DECL and n.storage_class == StorageClass.STATIC:
                stores.add(n.get_usr())
    for f in functions:
        for n in f.walk_preorder():
            if n.kind != K.BINARY_OPERATOR or op_name(n) != "=":
                continue
            lhs,rhs = children(n)
            target,call = ref(lhs),bare(rhs)
            if target not in stores or call.kind != K.CALL_EXPR or not call.referenced:
                continue
            callee = by_id.get(call.referenced.get_usr())
            if callee:
                for param,arg in zip(callee.get_arguments(),call.get_arguments()):
                    if ref(arg)==target:
                        prior[callee.get_usr()].add(param.get_usr())
                        bindings[param.get_usr()].append((n,f.spelling))

    def excerpt(n):
        return raw[n.extent.start.offset:n.extent.end.offset].decode("utf-8","replace").strip()

    def refs(n):
        return {ref(c) for c in n.walk_preorder() if c.kind==K.DECL_REF_EXPR}

    def action(n):
        block = children(n) if n.kind == K.COMPOUND_STMT else [n]
        if len(block)!=1:
            return None
        stmt = block[0]
        if stmt.kind == K.RETURN_STMT and children(stmt):
            return ("return",integer_constant(children(stmt)[0]))
        if stmt.kind == K.BINARY_OPERATOR and op_name(stmt)=="=":
            lhs,rhs = children(stmt)
            if ref(lhs):
                return (ref(lhs),integer_constant(rhs))
        return None

    results = []
    origins = NumericOrigins(roots)
    for f in functions:
        focus = Focus("source",f.spelling)
        fed_parameters = prior[f.get_usr()]
        returned = {ref(children(n)[0]) for n in f.walk_preorder() if n.kind==K.RETURN_STMT and children(n)}
        written = defaultdict(list)
        equal_pairs = []
        indirect_writes = set()
        rows = []
        command_writes = {}
        simple_stores = not any(n.kind in {K.IF_STMT,K.SWITCH_STMT,K.FOR_STMT,K.WHILE_STMT,
                                           K.DO_STMT,K.GOTO_STMT,K.CONDITIONAL_OPERATOR} for n in f.walk_preorder())
        def add(key,node,detail=""):
            focus.add(key,node.location.line,excerpt(node),start_byte=node.extent.start.offset,
                      end_byte=node.extent.end.offset,**({"detail":detail} if detail else {}))
        def lexical(name,node):
            for key in lex.match(name):
                focus.add(key,node.location.line,name)
        def withhold(key,node,reason):
            focus.withheld.append(dict(procedure=key,line=node.location.line,text=excerpt(node),reason=reason))
        decision_patterns(f, stores, fed_parameters, add, lex, words, excerpt)
        def demand_refs(expr):
            return {key for node in expr.walk_preorder() if node.kind in {K.DECL_REF_EXPR,K.MEMBER_REF_EXPR}
                    for key in lex.match(node.spelling)} & {"lex/heat","lex/cool"}
        lexical(f.spelling,f)
        params = {p.get_usr() for p in f.get_arguments()}
        for n in f.walk_preorder():
            if document_supplied:
                output = None
                if n.kind == K.RETURN_STMT and children(n):
                    output = f.spelling
                elif n.kind == K.BINARY_OPERATOR and op_name(n) == "=":
                    dest = bare(children(n)[0])
                    if ref(dest) in stores:
                        output = dest.spelling
                    elif dest.kind == K.UNARY_OPERATOR and op_name(dest) == "*" and ref(children(dest)[0]) in params:
                        output = bare(children(dest)[0]).spelling
                if output:
                    focus.outputs.append(dict(symbol=output,line=n.location.line,text=excerpt(n)))
            if n.kind==K.COMPOUND_ASSIGNMENT_OPERATOR or (n.kind==K.UNARY_OPERATOR and op_name(n) in {"++","--","&"}):
                indirect_writes.add(ref(children(n)[0]))
            if n.kind in {K.DECL_REF_EXPR,K.MEMBER_REF_EXPR}:
                lexical(n.spelling,n)
            if n.kind in {K.DECL_REF_EXPR,K.MEMBER_REF_EXPR,K.ARRAY_SUBSCRIPT_EXPR,K.UNARY_OPERATOR} and n.type.is_volatile_qualified():
                add("volatile-ref",n)
            if n.kind in {K.INTEGER_LITERAL,K.FLOATING_LITERAL,K.DECL_REF_EXPR}:
                spelling = excerpt(n)
                if re.fullmatch(r"[A-Za-z_]\w*",spelling):
                    lexical(spelling,n)
            if n.kind == K.CALL_EXPR:
                name = called(n)
                if name == "__assert_fail" and re.match(r"\s*assert\s*\(",excerpt(n)):
                    add("runtime-assert",n)
                if name in {"strtol","strtoul","strtoll","strtoull"}:
                    add("parse-number",n)
            if n.kind == K.SWITCH_STMT:
                add("selection",children(n)[0])
            if n.kind == K.ARRAY_SUBSCRIPT_EXPR and integer_constant(children(n)[1]) is None:
                add("subscript",n)
                array, index = (bare(x) for x in children(n))
                if array.type.get_canonical().kind == T.CONSTANTARRAY and index.kind == K.BINARY_OPERATOR and op_name(index) == "%":
                    lhs,rhs = children(index)
                    modulus = integer_constant(rhs)
                    interval = integer_range(lhs)
                    extent = array.type.get_canonical().element_count
                    if interval and interval[0] >= 0 and modulus is not None and 0 < modulus < extent:
                        add("partial-modulo",n,f"Nonnegative remainder is below {modulus}. The array has {extent} elements.")
            if n.kind in {K.BINARY_OPERATOR, K.COMPOUND_ASSIGNMENT_OPERATOR}:
                op = op_name(n)
                lhs,rhs = children(n)
                if op in {"==","!="} and ref(lhs) and ref(rhs):
                    equal_pairs.append((lhs,rhs,n))
                if op=="=" and ref(lhs):
                    written[ref(lhs)].append(n)
                if op=="=":
                    for key in lex.match(bare(lhs).spelling):
                        if key in {"lex/pump","lex/valve"}:
                            command_writes[key]=lhs
                if op == "=" and ref(lhs) in stores:
                    if ref(lhs) in refs(rhs):
                        add("feedback-write",n)
                    literal = bare(rhs)
                    if literal.kind == K.UNARY_OPERATOR and op_name(literal) in {"+", "-"}:
                        literal = bare(children(literal)[0])
                    if simple_stores and (integer_constant(rhs) is not None or
                                          literal.kind in {K.INTEGER_LITERAL, K.FLOATING_LITERAL}):
                        add("constant-store",n)
                if op in {"<","<=",">",">="} and any(x.type.get_canonical().kind in {T.FLOAT,T.DOUBLE,T.LONGDOUBLE} for x in (lhs,rhs)):
                    if all(origins.magnitude(arg) is not None for arg in (lhs,rhs)):
                        withhold("K1-FINITE",n,"Both operands have finite origins in the controlled analysis profile.")
                    else:
                        add("fp-compare",n)
                if op in {"+","-","*","/","<",">","<=",">=","==","!=","&&","||"}:
                    terms = {t for arg in (lhs,rhs) for c in arg.walk_preorder()
                             if c.kind in {K.DECL_REF_EXPR,K.MEMBER_REF_EXPR} for t in lex.match(c.spelling)}
                    if len(terms) > 1:
                        focus.joint_terms.append((terms,dict(line=n.location.line,text=excerpt(n))))
                    if op=="/" and ("lex/soh" in lex.match(f.spelling) or "lex/soh" in terms):
                        identifiers = [f.spelling, *(c.spelling for c in n.walk_preorder() if c.kind==K.DECL_REF_EXPR)]
                        if any("capacity" in words(name).split() for name in identifiers) and integer_constant(rhs) is None:
                            add("capacity-ratio",n)
                if op in {"*","/","%","*=","/=","%="} and all(
                        operand.type.get_canonical().kind in INTS | {T.ENUM,T.BOOL,T.CHAR_S,T.CHAR_U}
                        for operand in (lhs,rhs)) and integer_constant(n) is None:
                    divisor = integer_constant(rhs)
                    if op == "*" and product_fits(lhs,rhs,n.type,origins):
                        withhold("K1-PRODUCT",n,"All operand products fit the expression type on the controlled analysis target.")
                    elif op in {"*", "*="}:
                        add("imul",n)
                    elif divisor is None or divisor in {0, -1}:
                        add("idiv",n)
                        if document_supplied and ref(rhs) in params:
                            focus.parameter_divisors[(n.extent.start.offset,n.extent.end.offset)]=bare(rhs).spelling
                    elif op in {"/", "/="} and abs(divisor)>1:
                        add("fixed-divisor",n,f"The divisor is {divisor}. Check the quotient resolution and any subsequent rescaling.")
                    elif op in {"%", "%="} and abs(divisor)>1 and integer_range(lhs) and integer_range(lhs)[0] < 0:
                        add("signed-remainder",n)
                    else:
                        withhold("K1-DIV",n,"No divisor-domain or signed-remainder question is evident at this operation.")
                if op in {"<<",">>","<<=",">>="}:
                    if resolved_shift(lhs,rhs,op):
                        withhold("K1-SHIFT / K2-SHIFT",n,"Small constant count and a known unsigned operand width. Shifted values fit the analysis type.")
                    else:
                        add("bit-shift",n)
                if op == "-" and any("lex/tick" in lex.match(x.spelling) for x in n.walk_preorder() if x.kind==K.DECL_REF_EXPR):
                    add("elapsed",n)
                if op in {"&&","||"} and any(x.kind in {K.CALL_EXPR,K.COMPOUND_ASSIGNMENT_OPERATOR}
                        or (x.kind in {K.UNARY_OPERATOR,K.BINARY_OPERATOR} and op_name(x) in {"++","--","="})
                        for x in rhs.walk_preorder()):
                    add("rhs-effect",rhs)
            if n.kind != K.IF_STMT:
                continue
            cond,yes,*_ = children(n)
            demand=demand_refs(cond)
            if len(demand)==2:
                add("joint-demand",cond)
            elif demand and _ and _[0].kind==K.IF_STMT:
                second,body,*_rest=children(_[0])
                first_action,second_action=action(yes),action(body)
                if (len(demand | demand_refs(second))==2 and first_action and second_action
                        and first_action[0]==second_action[0]):
                    add("joint-demand",cond)
                    add("joint-demand",second)
            if any("lex/valid" in lex.match(x.spelling) for x in cond.walk_preorder()
                   if x.kind in {K.DECL_REF_EXPR,K.MEMBER_REF_EXPR}):
                add("valid-branch",cond)
                statement=children(yes)[0] if yes.kind==K.COMPOUND_STMT and len(children(yes))==1 else yes
                if action(yes):
                    add("valid-branch",statement,"This action is selected when the displayed condition is true.")
            for c in cond.walk_preorder():
                if c.kind != K.BINARY_OPERATOR or op_name(c) not in {">","<",">=","<="}:
                    continue
                a,b = children(c)
                x,value = (a,integer_constant(b)) if ref(a) else (b,integer_constant(a))
                if not ref(x) or value is None:
                    continue
                if re.search(r"(?i)(?:_x(?:10|100|1000)|_q(?:7|15|31))\b",excerpt(c)):
                    add("scaled-limit",c,f"Compared raw integer boundary: {value}.")
                direction=op_name(c)
                if not ref(a):
                    direction={"<":">",">":"<","<=":">=",">=":"<="}[direction]
                rows.append((ref(x),value,refs(cond)-{ref(x)},action(yes),c,cond,direction,yes))
        for lhs,rhs,comparison in equal_pairs:
            for old,sample in ((lhs,rhs),(rhs,lhs)):
                if ref(old) in stores and any(ref(children(w)[1])==ref(sample) for w in written[ref(old)]):
                    add("repeated-value",comparison)
        if len(command_writes)==2:
            for lhs in command_writes.values():
                add("paired-commands",lhs)
        for sig,val,other,act,c,cond,direction,yes in rows:
            if not act or act[1] is None or act[0] not in (returned | stores | {"return"}):
                continue
            guard=bare(cond)
            guarded=(guard.kind==K.BINARY_OPERATOR and op_name(guard)=="&&"
                     and other & (fed_parameters | ({act[0]} & stores))
                     and not any(v.kind==K.BINARY_OPERATOR and op_name(v)=="||" for v in cond.walk_preorder()))
            for sig2,val2,other2,act2,d,_,orient2,yes2 in rows:
                if sig2!=sig or val2==val or not act2 or act2[1] is None:
                    continue
                if guarded and act2==act:
                    add("band",d,f"Boundary {val2}; branch selects {act[1]}.")
                    add("band",cond,f"Boundary {val} and a retained operand; branch selects {act[1]}.")
                    for par in other & fed_parameters:
                        for call,caller in bindings[par]:
                            add("history-binding",call,f"Caller {caller} feeds the stored output back to this parameter.")
                # Direct thermostat idiom: the only writes to a returned static
                # object are two opposite transitions; the gap preserves its value.
                if (act[0] in (stores & returned)-indirect_writes and act[0]==act2[0] and act[1]!=act2[1]
                        and direction.startswith(">") and orient2.startswith("<") and val>val2
                        and other <= {act[0]} and other2 <= {act[0]}
                        and len(written[act[0]])==2 and
                        all(any(w.extent.start.offset>=y.extent.start.offset and w.extent.end.offset<=y.extent.end.offset
                                for y in (yes,yes2)) for w in written[act[0]])):
                    add("band",c,f"Upper transition stores {act[1]}; unchanged state is returned inside the band.")
                    add("band",d,f"Lower transition stores {act2[1]}.")
                    add("history-binding",yes,"The switched object has static storage and supplies the return value.")
        results.append(focus)
    return results

