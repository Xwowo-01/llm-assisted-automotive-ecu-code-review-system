"""Deterministic passage search and typed traversal of the released graph snapshot."""

import csv
import hashlib
import io
import json
import math
import re
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

DEFAULT_EXPORT = Path(__file__).resolve().parent / "export"
STOP = set("a an and are as at be been both by can could does each for from had has have how if in is it its may must of on or shall should that the their them these they this through to use used was were what when where which who will with would only between also outcome evidence".split())
SOURCE_STOP = set("auto break case char const continue default define do else enum extern float for goto include inline int long register restrict return short signed sizeof static struct switch typedef union unsigned void volatile while h t".split())
ALIASES = {
    "coolant": ("temperature", "thermal"),
    "cooling": ("thermal", "temperature"),
    "duty": ("output",),
    "chatter": ("hysteresis",),
    "mcdc": ("decision", "coverage", "independence"),
    "overflow": ("representable",),
}
TOPIC_EDGES = {"HAS_SUBJECT", "MENTIONS_TERM", "MENTIONS_TOOL", "MENTIONS_RECORD",
    "INDEX_RELATED", "POINTS_TO", "INTERPRETS", "PRODUCES", "APPLIES_WHEN",
    "ADDRESSES", "CAN_LEAD_TO", "CAN_DETECT", "CAN_MITIGATE", "CAN_REPAIR",
    "CHECK_REPAIR_WITH", "USES"}
STRONG_EDGES = {"APPLIES_WHEN","ADDRESSES","CAN_LEAD_TO","CAN_DETECT","CAN_MITIGATE",
    "CAN_REPAIR","CHECK_REPAIR_WITH","USES","INTERPRETS"}
IMPORTANT_SECTIONS = {"Applicability", "Review criterion", "Review criteria", "Required evidence",
    "Evidence meaning", "Decision criterion", "Review condition"}
CBMC_MODE = {"properties": "property_check", "coverage": "coverage",
             "branches": "coverage", "statements": "coverage"}
EXPANSION_STOP = {"source","value","check","state","test","method","condition","input","output","code",
                  "function","compare","range","type","boundary","result","review","time","valid"}


def tokens(value):
    value = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", value)
    value = re.sub(r"([a-z\d])([A-Z])", r"\1 \2", value)
    terms = re.findall(r"[a-z][a-z0-9]*|[\u3400-\u9fff]", value.lower())
    normalized = []
    for term in terms:
        if term.endswith("ies") and len(term) > 4:
            term = term[:-3] + "y"
        elif term.endswith("s") and len(term) > 4 and not term.endswith(("ss","us","is")):
            term = term[:-1]
        if term not in STOP:
            normalized.append(term)
    return normalized


def linked_locations(focus, comparisons):
    """Correlate explicit numeric requirements to C literals; validate units separately."""
    matches = []
    for requirement in focus["expected"]:
        values = re.findall(r"(?<!\w)(-?\d+(?:\.\d+)?)\s*(°C|%|\bms\b)", requirement["text"], re.I)
        req_tokens = set(tokens(requirement["text"]))
        inclusive = bool(re.search(r"at least|or higher|or lower|at or above|at or below|at or beyond", requirement["text"], re.I))
        for c in comparisons:
            names = set(tokens(" ".join(c["identifiers"])))
            temperature = "temperature" in req_tokens and bool(names & {"temp","temperature","coolant"})
            if not temperature and not (names & req_tokens):
                continue
            scale = 1
            suffix = {int(match[1]) for name in c["identifiers"] if (match := re.search(r"_x(10|100|1000)$",name,re.I))}
            if len(suffix) == 1:
                scale = suffix.pop()
            for number, unit in values:
                candidate_scale = scale if unit.upper() == "°C" else 1
                if Decimal(number) * candidate_scale not in c["integer_operands"]:
                    continue
                match = dict(c, requirement_value=number, unit=unit, candidate_scale=candidate_scale,
                             encoding_basis="identifier_suffix_unconfirmed" if candidate_scale != 1 else "direct_numeric_match")
                if inclusive and c["operator"] in {"<", ">"}:
                    match["review_note"] = "A strict comparison has a distinct equality case. Trace the other branches at the encoded requirement boundary."
                matches.append(match)
    return matches


def boundary_witnesses(locations, samples, test_refs):
    result = []
    used = set()
    for point in locations:
        if not point.get("review_note"):
            continue
        boundary = Decimal(point["requirement_value"])*point["candidate_scale"]
        nearest = {}
        for sample in samples:
            for entry in sample.get("inputs", {}).values():
                variable = entry.get("source_variable_id", "").rsplit("/",1)[-1].split("@",1)[0]
                value = entry.get("value")
                if variable not in point["identifiers"] or type(value) is not int:
                    continue
                side = "equal" if value == boundary else "below" if value < boundary else "above"
                distance = abs(value-boundary)
                if side not in nearest or distance < nearest[side][0]:
                    nearest[side] = (distance, sample, entry)
        for side, (_,sample,entry) in sorted(nearest.items()):
            key = (point["line"], side, sample["test"], entry.get("cycle"))
            if key in used:
                continue
            used.add(key)
            result.append(dict(line=point["line"], position=side, test=sample["test"],
                value=entry["value"], cycle=entry.get("cycle"), inputs=sample["inputs"],
                constraint=sample.get("constraint"), translation_status=sample.get("translation_status"),
                evidence_ref=test_refs.get(sample["test"], {}).get("id"),
                boundary=point["integer_operands"], scope="Concrete test input; no observed return value is supplied."))
    return result


class Corpus:
    def __init__(self, directory=DEFAULT_EXPORT):
        self.manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        self.release = self.manifest["release"]
        tables = []
        for name in ("nodes.csv", "relationships.csv"):
            data = (directory / name).read_bytes()
            if hashlib.sha256(data).hexdigest() != self.manifest["sha256"][name]:
                raise ValueError(f"Graph snapshot checksum mismatch: {name}")
            tables.append(list(csv.DictReader(io.StringIO(data.decode("utf-8"), newline=""))))
        nodes, edges = tables
        self.nodes = {n["key"]: n for n in nodes if n["release"] == self.release}
        self.passages = defaultdict(list)
        self.adj = defaultdict(list)
        self.record_of = {}
        self.rules = {}
        self.certs = {}
        counts = Counter()
        self.lexical = {}
        for key,n in self.nodes.items():
            record = n["record_id"] or (key if n["kind"] == "KnowledgeRecord" else "")
            self.record_of[key] = record
            if n["kind"] == "KnowledgeRecord" and n["rule_id"]:
                self.rules[n["rule_id"]] = key
            if n["kind"] == "SourceResource" and n["source_key"]:
                self.certs[n["source_key"]] = key
            if n["kind"] == "EvidencePassage":
                self.passages[record].append(key)
                title = self.nodes[record]["name"]
                word_counts = Counter(tokens(n["text"]) + tokens(title) * 2)
                self.lexical[key] = word_counts
                counts.update(word_counts.keys())
        self.idf = {w: math.log1p((len(self.lexical)-n+0.5)/(n+0.5)) for w,n in counts.items()}
        self.length = {k: sum(c.values()) for k,c in self.lexical.items()}
        self.avg_len = sum(self.length.values()) / len(self.length)
        for edge in edges:
            if edge["release"] == self.release:
                start, end = edge["start"], edge["end"]
                if start not in self.nodes or end not in self.nodes:
                    raise ValueError("Graph snapshot has an unresolved relationship endpoint")
                self.adj[start].append((end, edge))
                self.adj[end].append((start, edge))

    def scores(self, focus):
        query = set(tokens(focus["query"]))
        source = focus["kind"] == "source"
        if source:
            query -= SOURCE_STOP
        features = [set(tokens(f["terms"])) for f in focus.get("source_facts", [])]
        hints = set().union(*features)
        synonyms = {word for token in query for word in ALIASES.get(token, ())} - query - hints
        weights = {w: 1.0 for w in query}
        weights.update({w: 0.72 for w in hints-query})
        weights.update({w: 0.48 for w in synonyms})
        result = {}
        for pid, counts in self.lexical.items():
            terms = counts.keys() & weights.keys()
            direct = terms & (query | hints)
            if not direct:
                continue
            size = 1.2*(0.25 + 0.75*self.length[pid]/self.avg_len)
            score = sum(self.idf[t] * weights[t] * 2.2*counts[t]/(counts[t]+size) for t in sorted(terms))
            record = self.nodes[self.record_of[pid]]
            if source:
                title = set(tokens(record["name"]))
                title_hits = title & weights.keys()
                score *= 1 + 0.30*min(len(title_hits), 3) if title_hits else 0.60
                anchored = max((len(title & feature) for feature in features), default=0)
                score *= 1 + 0.25*anchored
            if self.nodes[pid]["domain"] in focus["domains"]:
                score *= 1.22
            if record["record_type"] in {
                "Executed project benchmark", "Reproducible benchmark inputs", "Executed model evidence",
                "Project method-selection profile", "Project retrieval criteria"
            } and not query & {"benchmark","reproduction","artifact","asil","matrix"}:
                score *= 0.22
            result[pid] = (score, sorted(direct))
        return result

    def source_refs(self, record):
        return [dict(target=other, address=self.nodes[other]["address"] or None, citation=edge["source_lines"],
                     path=edge["path"], lines=edge["line_numbers"], source_key=self.nodes[other]["source_key"] or None)
                for other,edge in self.adj[record] if edge["type"] == "CITES" and edge["start"] == record]

    def passage(self, pid):
        n = self.nodes[pid]
        basis = "published_project_material"
        if n["record_id"].startswith("K8-") and re.search(
                r"local translator|display helper|SCALE=|project invokes CBMC|user-only denominator|fixed\.harness|\b1000\b",
                n["text"], re.I):
            basis = "contains_historical_project_implementation_details"
        return dict(passage_id=pid, section=n["section"], text=n["text"], path=n["path"],
                    line_start=int(n["line_start"]), line_end=int(n["line_end"]), basis=basis)

    def methods(self, records, active_pids, grade):
        candidates = defaultdict(set)
        for key in [*records, *active_pids]:
            for other, edge in self.adj[key]:
                if edge["type"] == "SELECTS_METHOD" and edge["start"] == key:
                    candidates[other].add(key)
        methods = []
        for method, via in sorted(candidates.items()):
            areas = self.adj[method]
            definition = next((key for key,e in areas if e["type"] == "DEFINED_IN"), None)
            ratings = [e for _,e in areas if e["type"] == "RATED_FOR" and e["asil"] == grade]
            methods.append(dict(method_id=method, name=self.nodes[method]["name"], selected_by=sorted(via),
                                definition=self.passage(definition) if definition else None,
                                rating=ratings[0]["rating"] if ratings else None,
                                asil=grade, rating_source=ratings[0]["rating_source"] if ratings else None,
                                locator=ratings[0]["locator"] if ratings else None,
                                address=ratings[0]["address"] if ratings else None,
                                status="rated" if ratings else "unrated"))
        return methods

    def retrieve(self, focus, rounds, width, context_limit):
        lexical = self.scores(focus)
        expected = focus.get("required_rule")
        if expected and expected not in self.rules:
            return dict(status="exact_id_missing", records=[], context=[], rounds=[], graph_links=[], methods=[])
        seen, frontier, trace, graph_links = {}, [], [], {}

        def add_choices(options, round_number):
            chosen = []
            ranked = [dict(record_id=rid, **option) for rid,option in
                      sorted(options.items(), key=lambda pair: (-pair[1]["score"], pair[0]))]
            for option in ranked[:width]:
                rid = option["record_id"]
                seen[rid] = option
                chosen.append(option)
            trace.append(dict(round=round_number, strategy="exact_and_lexical" if round_number == 1 else "typed_expansion",
                              candidates=len(options), ranked_candidates=ranked, returned=chosen))
            return [row["record_id"] for row in chosen]

        def proposal(options, rid, pid, score, route, matched=()):
            if not rid or rid in seen:
                return
            candidate = dict(score=round(score,5), passage_id=pid, matched_terms=list(matched), route=route)
            if rid not in options or options[rid]["score"] < candidate["score"]:
                options[rid] = candidate

        options = {}
        if expected:
            rid = self.rules[expected]
            pid = next(p for p in self.passages[rid] if self.nodes[p]["section"] == "Review criterion")
            proposal(options, rid, pid, 10000, [expected])
        else:
            mode = CBMC_MODE.get(focus["kind"])
            for match in re.finditer(r"\b(?:K[1-8]-\d{4}|[A-Z]+\d+-C)\b", focus["query"], re.I):
                key = match[0].upper()
                record_ids = [key] if key in self.passages else []
                if key in self.certs:
                    record_ids += [other for other,edge in self.adj[self.certs[key]] if edge["type"] == "CITES"]
                for rid in record_ids:
                    pid = self.passages[rid][0]
                    proposal(options, rid, pid, 1500, ["exact_identifier",key])
            for pid,(score,terms) in lexical.items():
                node = self.nodes[pid]
                if focus["kind"] == "requirement" and "Numeric boundary" in focus["focus"]:
                    title = self.nodes[self.record_of[pid]]["name"]
                    if node["domain"] in {"K4","K7"} and re.search(r"bound|saturation|hysteresis",title,re.I):
                        score *= 1.8
                if len(terms) < 2 and len(set(tokens(focus["query"]))) > 2:
                    continue
                proposal(options, self.record_of[pid], pid, score, ["full_text"], terms)
            for tool in ("CBMC","Cppcheck","KLEE"):
                if tool.lower() not in focus["query"].lower() or focus["kind"] in {"requirement","source"}:
                    continue
                wanted = {
                    "klee":{"test witnesses":".ktest","solver":None},
                    "coverage":{"failed":"FAILED","unknown":None},
                    "properties":{"failure":"violating model trace"},
                }.get(focus["kind"], {}).get(focus["focus"].partition(": ")[2])
                for eid, edge in self.adj[f"tool/{tool}"]:
                    if edge["type"] != "PRODUCES" or (mode and edge["mode"] != mode):
                        continue
                    name = self.nodes[eid]["name"]
                    if not wanted and not (mode == "property_check" and name == "violating model trace"):
                        continue
                    if wanted and wanted != name:
                        continue
                    pid = edge["passage_id"]
                    if pid and not (edge["record_id"].startswith("K8-02")):
                        proposal(options,self.record_of[pid],pid,1000,["PRODUCES",eid,"recorded_passage"])
        frontier = add_choices(options, 1)
        for round_number in range(2, rounds+1):
            options = {}
            for rid in frontier:
                seed = seen[rid]
                pids = [seed["passage_id"], *(p for p in self.passages[rid]
                                             if p != seed["passage_id"] and p in lexical)]
                origin = [rid, *pids, *(n for p in pids for n,e in self.adj[p] if e["type"] == "SUPPORTED_BY")]
                for key in origin:
                    for other, edge in self.adj[key]:
                        kind = edge["type"]
                        if kind not in TOPIC_EDGES:
                            continue
                        if kind in STRONG_EDGES:
                            graph_links[edge["edge_id"]] = {k:edge[k] for k in
                                ("type","start","end","condition","anchor","passage_id","record_id")}
                        paths = [(other, [key, kind, other])]
                        if not self.record_of[other]:
                            paths.extend((target,[key,kind,other,e["type"],target])
                                for target,e in self.adj[other] if e["type"] in TOPIC_EDGES and target != key)
                        for target, route in paths:
                            record = self.record_of[target]
                            pid = target if target in self.lexical else None
                            if not record or record in seen or not self.passages[record]:
                                continue
                            pid = pid or max(self.passages[record],key=lambda p:(lexical.get(p,(0,[]))[0],p))
                            score, terms = lexical.get(pid,(0,[]))
                            if kind not in STRONG_EDGES and (score < 1.2 or len(set(terms)-EXPANSION_STOP) < 2):
                                continue
                            proposal(options,record,pid,score*0.65+(5 if kind in STRONG_EDGES else 1),route,terms)
            frontier = add_choices(options, round_number)
            if not frontier:
                break
        records = []
        for rid, hit in seen.items():
            n = self.nodes[rid]
            records.append(dict(title=n["name"], domain=n["domain"], rule_id=n["rule_id"] or None,
                 category=n["category"] or None, category_source=n["category_source"] or None,
                 locator=n["locator"] or None, **hit, sources=self.source_refs(rid),
                 passages=[self.passage(p) for p in self.passages[rid]]))
        # Budget the LLM context per focus. The full audit artifact keeps every selected record and passage.
        context = records[:context_limit]
        boundary = focus["kind"] == "requirement" and "Numeric boundary" in focus["focus"]
        if context_limit > 1 and not expected and len(context) > 1:
            extension = next((r for r in records if boundary and r["domain"] == "K7"
                              and "boundar" in r["title"].lower()), None)
            if extension is None and rounds > 1:
                extension = next((r for r in records if len(r["route"]) >= 3 and r not in context
                                  and any(x in STRONG_EDGES for x in r["route"])), None)
            if extension and extension not in context:
                context = [*context[:-1], extension]
        compact = []
        for item in context:
            keys = {"record_id","title","rule_id","category","category_source","locator","route","sources","passage_id"}
            selected = [p for p in item["passages"]
                        if p["passage_id"] == item["passage_id"] or p["section"] in IMPORTANT_SECTIONS]
            compact.append({**{k:item[k] for k in keys}, "passages":selected})
        methods = self.methods([r["record_id"] for r in records], [r["passage_id"] for r in records],
                               focus.get("asil")) if focus["kind"] != "static" else []
        return dict(status="matched" if records else "no_match", records=records, context=compact, rounds=trace,
                    graph_links=list(graph_links.values()), methods=methods)
