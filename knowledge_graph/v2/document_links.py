"""Join a local project statement to a source observation. All matches are case-local."""
import re
from collections import defaultdict

from knowledge_graph.retrieval_inputs import requirements
from .recognize import words


EXCLUDED = re.compile(r"\b(out of scope|outside (?:the )?scope|not applicable|example only|for example|"
                      r"for illustration|typically|usually|hypothetical|not guaranteed|proposed|(?:handled|performed|verified|checked) (?:by (?:the )?)?(?:caller|upstream)|responsibility of (?:the )?(?:caller|upstream))\b"
                      r"|^(?:the )?(?:upstream\b|caller\b|examples?\s*(?::|$)|background\s*(?::|$))", re.I)
BEHAVIOR = re.compile(r"\b(shall|must|returns?|sets?|holds?|keeps?|remains?|clears?|resets?|retains?|"
                      r"rejects?|requires?|limits?|uses?|demands?|selects?|grants?|reports?|outputs?|"
                      r"replaces?|disables?|enables?|stores?|allows?|accepts?|initiali[sz]es?|clamps?|"
                      r"publish(?:es)?|drive[s]?|call[s]?|saturat(?:e|es|ing)|encode[s]?|assign[s]?)\b", re.I)
BOUND = re.compile(r"\b(at least|at most|at or (?:above|below)|not (?:less|greater) than|"
                   r"(?:less|greater) than or equal to|(?:less|greater) than|above|below|exceeds?|"
                   r"or higher|or lower|or above|or below|inclusive|exclusive|equal to|between)\b|[<>]=?",re.I)
NUMBER = r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?(?:\s*(?:°\s*[CF]|%|kPa|ms|rpm|mV|mA|Nm|Hz|[AVW])(?![a-zA-Z]))?"
INTERVAL = re.compile(r"\b([A-Za-z_]\w*)\s*:?\s*(?:\[\s*(-?\d+)\s*,\s*(-?\d+)\s*\]|"
                      r"(-?\d+)\s*(?:\.\.|to)\s*(-?\d+)(?:\s+inclusive)?)", re.I)
SIGNAL = re.compile(r"(?:\b(?:signal|output|input) is `?(\w+)`?\s*\([^)]+\)|"
                    r"\b`?(\w+)`?\s+(?:is (?:measured |encoded |expressed )?in|represents|denotes)\s+\S+)",re.I)
OBJECTS = set("coolant fan heat cool pump valve contactor soc current distance relspeed regen friction "
              "target validtarget torque speed soh gear pilot wiper park gateway interlock isolation pwm "
              "e2e dccharge handshake".split())
FAMILIES = {
    "boundary": ("K4-HYS","K4-CLIP","K5-AGE","K6-GATEWAY","K4-BOUND","K1-ASSERT"),
    "validity": ("K5-INVALID","K3-CAPTURE","K5-AGE","K6-GATEWAY"),
    "history": ("K4-HYS","K3-CAPTURE","K3-QUALIFY","K3-STATE","K3-START"),
    "encoding": ("K6-SCALE","K4-HYS","K4-CLIP","K4-QUOTIENT","K4-BOUND","K1-NARROW","K5-AGE",
                 "K6-GATEWAY","K4-SELECT","K3-CAPTURE","K1-SAME-RESULT"),
}


def statements(text):
    lines = text.splitlines()
    for item in requirements(text):
        start, end = item["line_start"], item["line_end"]
        block = "\n".join(lines[start-1:end])
        block = re.sub(r"^\s*(?:[-*•]\s+|\d+[.)]\s+)", "", block)
        if EXCLUDED.search(item["section"]):
            continue
        if re.search(r"\b(?:ranges?|envelope|input contract|sweep domains)\b",block,re.I) and not EXCLUDED.search(block):
            # Preserve individual rows/intervals and their physical line numbers.
            intervals = list(INTERVAL.finditer(block))
            for m in intervals:
                yield start+block.count("\n",0,m.start()), start+block.count("\n",0,m.end()), " ".join(m[0].split())
            for m in reversed(intervals):
                block = block[:m.start()]+re.sub(r"[^\n]", " ",m[0])+block[m.end():]
        # Keep a sentence's conditions and exceptions together, with physical lines.
        for m in re.finditer(r"\S[\s\S]*?(?:[.!?](?=\s+[A-Z\[])|\Z)", block):
            quote = " ".join(m[0].split())
            if re.search(r"[A-Za-z]",quote) and not EXCLUDED.search(quote):
                yield start+block.count("\n",0,m.start()), start+block.count("\n",0,m.end()), quote


def family(text):
    if BOUND.search(text):
        return "boundary"
    if re.search(r"\b(invalid|unavailable|disconnected|disconnect|loss of|not valid)\b",text,re.I):
        return "validity"
    if re.search(r"\b(hysteresis|previous|prior|hold|retain|retains|reset|startup|last value)\b",text,re.I):
        return "history"
    return ""


def question(kind, text, check):
    if kind == "boundary":
        # Interpret a single adjacent numeric comparator only. Preserve more complex clauses verbatim.
        ops = r"at least|at most|at or above|at or below|not less than|not greater than|greater than or equal to|less than or equal to|greater than|less than|above|below|>=|<=|>|<"
        found = list(re.finditer(rf"(?P<op>{ops})\s*(?P<value>{NUMBER})|(?P<post>{NUMBER})\s+or (?P<side>higher|lower|above|below)\b",text,re.I))
        prompt = "Check equality and both neighboring values against the quoted requirement."
        if (len(found)==1 and not re.search(r"\b(not|never)\b",text[:found[0].start()],re.I)
                and not re.search(r"\b(unless|except)\b",text,re.I)):
            m = found[0]
            inclusive = m["side"] or m["op"].lower() in {"at least","at most","at or above","at or below","not less than",
                                                          "not greater than","greater than or equal to","less than or equal to",">=","<="}
            prompt = f"At {m['value'] or m['post']}, equality is {'included in' if inclusive else 'outside'} the stated condition. Trace the selected output after confirming the signal encoding."
        if check == "K4-HYS":
            prompt += " Compare entry from another reachable state with retention of the active state."
        return prompt
    if kind == "validity":
        return "Trace the output when the input becomes invalid and compare it with the quoted action."
    if kind == "history":
        return "Trace the stored value before and after the stated event and compare the next output with the requirement."
    if kind == "encoding":
        return "Check that this operation uses the documented meaning, units and reference of the named signal."
    return "Trace the cited operation and compare its observable result with the quoted project behavior."


def names(text):
    return set(re.findall(r"\b[A-Za-z_]\w*\b",text))


def explicit(name, quote):
    return (name in names(quote) and ("_" in name or name != name.lower() or
            f"`{name}`" in quote or f"{name}(" in quote))


def object_match(quote, point, lex):
    code = point["text"]
    exact = {n for n in names(code) if explicit(n,quote)}
    aliases = {s[4:] for s in set(lex.match(quote)) & set(lex.match(code)) if s[4:] in OBJECTS}
    # An identifier spelled out as words is also a usable object, e.g. "shaft angle".
    desc = " "+words(quote)+" "
    phrases = {n for n in names(code) if "_" in n and " " in words(n) and " "+words(n)+" " in desc}
    tokens = {w for w in words(code).split() if len(w)>=3 and w.isalpha()} & set(desc.split())
    tokens -= set("return unsigned const static short long int double float else true false valid invalid "
                  "value input output flag max min raw limit temp rpm uint int32 set get assert sensor command state".split())
    plain = {n for n in names(code) if len(n)>=4 and n in tokens and n in names(quote)}
    return exact | plain | aliases | phrases | (tokens if len(tokens)>=2 else set())


def bind_documents(g, lex, docs, sources, hits):
    """Return bindings and audit decisions. A winning location must be unambiguous."""
    decisions = []
    doc_cards = defaultdict(set)
    for key, rows in hits.items():
        for row in rows:
            if row["channel"] == "document":
                doc_cards[row["scope"]].add(key)
    for doc in docs:
        quote, line, end = doc.statement
        kind = family(quote)
        entry = dict(line=line,line_end=end,quote=quote,status="unlinked")
        decisions.append(entry)
        interval = INTERVAL.fullmatch(quote)
        if interval:
            name=interval[1]
            lo, hi=int(interval[2] or interval[4]),int(interval[3] or interval[5])
            if lo>hi:
                continue
            locations = [(r,p) for r in hits.get("K1-DIV",[]) if r["channel"]=="source" and r["status"]=="applicable"
                         for p in r["anchors"] if sources[r["scope"]].parameter_divisors.get(
                         (p.get("start_byte"),p.get("end_byte")))==name]
            if len({r["scope"] for r,p in locations})==1:
                r,p=locations[0]
                if 0 in {lo,hi} and "[" not in quote and "inclusive" not in quote.lower():
                    statement = "Zero is a listed endpoint. Confirm whether it is admissible."
                else:
                    statement = f"The documented input interval {'includes' if lo<=0<=hi else 'excludes'} zero."
                q = statement+" Verify the caller contract and any intervening writes or conversions before applying this interval at the division."
                entry.update(status="bound",route="parameter_interval",check="K1-DIV",scope=r["scope"],link=dict(line=line,line_end=end,
                             quote=quote,source_line=p["line"],source_text=p["text"],question=q))
            continue
        definition = SIGNAL.search(quote)
        signal = (definition[1] or definition[2]) if definition else None
        if signal and explicit(signal,quote):
            kind = "encoding"
        else:
            signal = None
        if not signal and not BEHAVIOR.search(quote):
            continue
        routes = []
        cards = doc_cards[doc.name]
        objects = {s[4:] for s in doc.hits if s.startswith("lex/") and s[4:] in OBJECTS}
        objects |= set(words(quote).split()) & {"pump","valve","fan","wiper","contactor"}
        if re.search(r"\b(actual|measured|physical) (?:fan |pump |valve )?(?:speed|position|feedback)\b",quote,re.I):
            objects.add("feedback")
        subject = re.search(r"(?:^|,)\s*(?:\[ASIL [A-D]\]\s*)?(?:the |an? )?([\w -]+?)\s+(?:shall|must)\b",quote,re.I)
        def same_interface(scope):
            src=sources[scope]
            if signal:
                return True  # The same named operand must then occur in the operation itself.
            if not all("lex/"+obj in src.hits or any(obj in words(p["text"]).split() for p in src.outputs) for obj in objects):
                return False
            if subject:
                actor=subject[1].strip()
                if actor.lower() not in {"controller","module","unit","function","software","system","output","command"}:
                    witnesses=[p for points in src.hits.values() for p in points]+src.outputs
                    return explicit(scope,actor) or any(object_match(actor,p,lex) or
                            " "+words(actor)+" " in " "+words(p["text"])+" " for p in witnesses)
            return True
        for key in cards | set(FAMILIES.get(kind,())):
            if key=="K1-ASSERT" and re.search(r"\b(if|when|unless|while)\b|^at\b",quote,re.I):
                continue
            for r in hits.get(key,()):
                if r["channel"]!="source" or r["status"]!="applicable" or not same_interface(r["scope"]):
                    continue
                points = r["anchors"]
                if kind=="boundary" and key in FAMILIES["boundary"] and key!="K1-ASSERT":
                    # Bind the measured operand, not an unrelated output name on the same branch.
                    limits = sources[r["scope"]].hits.get("limit",[])
                    points = [p for p in limits if any("start_byte" in a and a["start_byte"]<=p["start_byte"]
                              and p["end_byte"]<=a["end_byte"] for a in r["anchors"])]
                if signal:
                    matches = [p for p in points if signal in names(p["text"]) and "start_byte" in p]
                else:
                    matches = [p for p in points if object_match(quote,p,lex) or
                               (key in FAMILIES.get(kind,()) and explicit(r["scope"],quote))]
                if matches:
                    routes.append((3 if key in cards or g.targets(key,"SEEKS_REQUIREMENT") and kind=="boundary"
                                   else 2,key,r["scope"],matches))
        # A document can supply a domain term for a graph gate if the gate's
        # structural detector is present at the very operand named in the sentence.
        for key in cards if not signal else ():
            groups = defaultdict(list)
            for edge in g.via(key,"REQUIRES"):
                if edge["channel"]=="source":
                    groups[edge["group"]].append(edge["end"])
            for scope,src in sources.items():
                if not same_interface(scope):
                    continue
                available = set(src.hits) | {s[4:] for s in src.hits if s.startswith("lex/")}
                if set(g.targets(key,"EXCLUDES")) & available:
                    continue
                for req in groups.values():
                    missing = set(req)-available
                    detectors = [s for s in req if g.nodes[s].get("mode")=="detector"]
                    if not missing or not detectors or not all("lex/"+s in doc.hits for s in missing):
                        continue
                    matches = [p for s in detectors for p in src.hits[s] if object_match(quote,p,lex)]
                    if matches:
                        routes.append((4,key,scope,matches))
        if routes:
            top = max(rank for rank,*_ in routes)
            best = {(key,scope):(key,scope,pts) for rank,key,scope,pts in routes if rank==top}
            if len(best)!=1:
                entry["status"]="ambiguous"
                continue
            key,scope,pts = next(iter(best.values()))
            route="document_supplied_term" if top==4 else "source_observation"
        else:
            # A named interface can be checked even if no graph card covers its behavior.
            if signal:
                continue
            targets = [(scope,[p for p in src.outputs if explicit(p["symbol"],quote)])
                       for scope,src in sources.items() if same_interface(scope)]
            targets = [(s,p) for s,p in targets if p]
            if len(targets)!=1:
                if targets:
                    entry["status"]="ambiguous"
                continue
            scope,pts = targets[0]
            key = None
            route="named_interface"
        link = dict(line=line,line_end=end,quote=quote,source_line=pts[0]["line"],source_text=pts[0]["text"],
                    question=question(kind,quote,key))
        related_lines=sorted({p["line"] for p in pts if p["line"]!=pts[0]["line"]})
        if related_lines:
            link["other_source_lines"]=related_lines
        if key is None:
            link["question"]="Locate which path, if any, implements the quoted behavior at this interface. "+link["question"]
        if doc.grade:
            link["allocated_asil"]=doc.grade
            link["method_ratings"]=[dict(method=g.nodes[e["end"]]["name"],rating=rating["rating"],source=rating["passage_id"])
                                    for e in g.via(key,"USES_METHOD") for rating in g.via(e["end"],"RATED_FOR")
                                    if rating["end"]=="ASIL-"+doc.grade]
        entry.update(status="bound" if key else "interface_question",route=route,check=key,scope=scope,link=link)
    return decisions
