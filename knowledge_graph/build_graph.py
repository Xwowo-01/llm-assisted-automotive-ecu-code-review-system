"""Build reproducible Neo4j LOAD CSV tables from a published K1–K8 release."""
import argparse
import csv
import hashlib
import json
import os
import re
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from graph_terms import ANCHORED, DIAGNOSTICS, EVIDENCE, SUBJECTS, TERMS

HERE = Path(__file__).resolve().parent
MATERIALS = HERE.parent / "knowledge_materials"
EXPORT = HERE / "export"
CORE = {
    "HAS_PASSAGE": 804, "CITES": 720, "INDEX_RELATED": 350,
    "RATED_FOR": 52, "SELECTS_METHOD": 53, "POINTS_TO": 29,
}
LEVELS = ("A", "B", "C", "D")
META = {"Guideline", "Reference locator", "Method selection"}
TABLES = {
    "Selected methods": ("ID", "Method", *LEVELS, "Part 6 locator", "Rating source", "Project evidence"),
    "Domain routes": ("Domain", "Retrieval condition", "Methods", "Knowledge records", "Evidence"),
}
CLAIM_HEADINGS = {
    "Review criteria", "Review criterion", "Review condition", "Engineering basis",
    "Applicability", "Required evidence", "Evidence meaning", "Decision criterion",
    "Checker scope", "Allocation", "Method ratings", "Selection", "Diagnostic families",
    "Evidence",
}
RECORD_ID = re.compile(r"\bK[1-8]-\d{4}\b")
METHOD_ID = re.compile(r"\bM\d\d\b")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def require(value, message):
    if not value:
        raise ValueError(message)


def rooted(root, relative):
    result = (root / relative).resolve()
    require(result.is_relative_to(root.resolve()), f"Path outside corpus: {relative}")
    return result


class Graph:
    def __init__(self, release):
        self.release = release
        self.nodes = {}
        self.edges = {}

    def node(self, key, kind, **props):
        data = dict(key=key, kind=kind, **props)
        old = self.nodes.setdefault(key, data)
        require(old == data, f"Conflicting node {key}")

    def edge(self, src, kind, dst, **props):
        key = (src, kind, dst)
        data = dict(start=src, type=kind, end=dst, **props)
        old = self.edges.setdefault(key, data)
        require(old == data, f"Conflicting edge {key}")

    def check(self):
        for src, kind, dst in self.edges:
            require(src in self.nodes and dst in self.nodes, f"Dangling edge {(src,kind,dst)}")
        counts = Counter(key[1] for key in self.edges)
        if self.release == "1.0.0":
            require({k: counts[k] for k in CORE} == CORE, f"Core count drift: {counts}")
            kinds = Counter(row["kind"] for row in self.nodes.values())
            for kind, size in dict(KnowledgeRecord=415, SourceResource=591, EvidencePassage=804,
                                   AssuranceLevel=4, Tool=5).items():
                require(kinds[kind] == size, f"Unexpected {kind} count")
            require(sum(bool(METHOD_ID.fullmatch(key)) for key in self.nodes) == 13, "Missing matrix method")
            require(sum(bool(n.get("rule_id")) and n["kind"] == "KnowledgeClaim" for n in self.nodes.values()) == 221,
                    "Unexpected numbered MISRA claim count")
            require(sum("source_key" in n for n in self.nodes.values()) == 252, "Unexpected CERT identifier count")


def read_record(root, r):
    p = rooted(root, r["path"])
    raw = p.read_bytes()
    require(digest(raw) == r["sha256"], f"Checksum mismatch: {r['id']}")
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    body, separator, sources = text.partition("\nSources\n")
    require(separator and sources.strip().splitlines() == r["sources"], f"Source list mismatch: {r['id']}")
    blocks = []
    for match in re.finditer(r"(?:^|(?<=\n\n))([^\n].*?)(?=\n\n|\Z)", body.rstrip("\n"), re.S):
        blocks.append((body.count("\n", 0, match.start(1)) + 1, match.group(1)))
    header = dict(line.split(": ", 1) for line in blocks[0][1].splitlines())
    require((header["Material ID"], header["Title"], header["Record type"]) ==
            (r["id"], r["title"], r["type"]), f"Header mismatch: {p}")
    return blocks[1:], body.count("\n") + 3


def source_key(line):
    url = re.search(r"https?://\S+", line)
    return url.group() if url else line.split(" | ")[0]


def read_sources(graph, r, start_line, record_ids, internal):
    rid = r["id"]
    by_target = defaultdict(list)
    for line_no, line in enumerate(r["sources"], start_line):
        by_target[source_key(line)].append((line_no, line))
    for ref, entries in by_target.items():
        notes = "\n".join(line for _, line in entries)
        if ref in record_ids:
            target = ref
            internal.add(tuple(sorted((rid, ref))))
        else:
            target = "source/" + digest(ref.encode())
            cert = re.match(r"^([A-Z]+\d+-C) \| ", notes)
            props = {"source_key": cert[1]} if cert else {}
            graph.node(target, "SourceResource", name=cert[1] if cert else ref,
                       address=ref, resource_kind="url" if ref.startswith("http") else "project_file", **props)
        graph.edge(rid, "CITES", target, record_id=rid, source_lines=notes,
                   line_numbers=",".join(str(n) for n, _ in entries), path=r["path"])


def table_links(graph, rid, pid, heading, text, source_lines):
    cells = text.split(" | ")
    names = TABLES[heading]
    require(len(cells) == len(names), f"Bad table row {pid}")
    data = dict(zip(names, cells))
    if heading == "Domain routes":
        for method in data["Methods"].split():
            require(METHOD_ID.fullmatch(method), f"Bad method {method}")
            graph.edge(pid, "SELECTS_METHOD", method, passage_id=pid, record_id=rid)
        for target in data["Knowledge records"].split():
            require(RECORD_ID.fullmatch(target), f"Bad route target {target}")
            graph.edge(pid, "POINTS_TO", target, passage_id=pid, record_id=rid)
        return
    method = data["ID"]
    require(METHOD_ID.fullmatch(method), f"Bad method row {pid}")
    graph.node(method, "ReviewMethod", name=data["Method"], record_id=rid, passage_id=pid)
    graph.edge(method, "DEFINED_IN", pid, passage_id=pid)
    rating_source = data["Rating source"]
    marker = {"Ansys handbook": "Ansys SCADE handbook", "ISO Part 6 preview": "Part 6, clauses"}[rating_source]
    matching = [s for s in source_lines if marker in s]
    require(len(matching) == 1, f"Ambiguous rating source {pid}")
    for level in LEVELS:
        rating = data[level]
        require(rating in {"++", "+", "o"}, f"Unknown rating {rating}")
        graph.edge(method, "RATED_FOR", "ASIL-" + level, method_id=method, asil=level,
                   rating=rating, locator=data["Part 6 locator"], rating_source=rating_source,
                   address=source_key(matching[0]), standard="ISO 26262-6:2018", passage_id=pid, record_id=rid)


def term_nodes(graph, rid, pid, text, term_patterns):
    for key, kind, name, regex in term_patterns:
        hits = sorted(set(m.group() for m in regex.finditer(text)))
        if hits:
            graph.node(key, kind, name=name)
            graph.edge(pid, "MENTIONS_TERM", key, passage_id=pid, record_id=rid, matched_terms=" | ".join(hits))


def add_evidence(graph, rid, pid, heading, text, claim):
    for tool, code, mode, record, section, trigger in EVIDENCE:
        if (rid, heading) != (record, section) or trigger not in text:
            continue
        eid = f"evidence/{tool}/{mode}/{code}"
        graph.node(eid, "EvidenceType", name=code, tool=tool, mode=mode)
        graph.edge("tool/" + tool, "PRODUCES", eid, record_id=rid, passage_id=pid, mode=mode, anchor=trigger)
        if claim:
            graph.edge(claim, "INTERPRETS", eid, passage_id=pid, record_id=rid, anchor=trigger)
    if (rid, heading) == ("K1-0160", "Diagnostic families"):
        for tool, code in DIAGNOSTICS:
            require(code in text, f"Missing diagnostic {code}")
            eid = f"evidence/{tool}/compiler/{code}"
            graph.node(eid, "EvidenceType", name=code, tool=tool, mode="compiler")
            graph.edge("tool/" + tool, "PRODUCES", eid, passage_id=pid, record_id=rid, anchor=code)
            graph.edge(claim, "INTERPRETS", eid, passage_id=pid, record_id=rid, anchor=code)


def anchored_links(graph, rid, pid, piece, claim):
    for record, anchor, kind, source, target, condition in ANCHORED:
        if rid != record or anchor not in piece:
            continue
        keys = []
        for endpoint in (source, target):
            if endpoint is None:
                require(claim, f"Missing anchor claim at {pid}")
                keys.append(claim)
            else:
                label, name = endpoint
                key = f"term/{label}/{name}"
                graph.node(key, label, name=name)
                keys.append(key)
        graph.edge(keys[0], kind, keys[1], passage_id=pid, record_id=rid,
                   anchor=anchor, condition=condition, basis="curated_text_anchor")


def build_record(graph, root, r, ids, internal, term_patterns):
    rid = r["id"]
    blocks, source_start = read_record(root, r)
    read_sources(graph, r, source_start, ids, internal)
    meta = {}
    for line_no, block in blocks:
        heading, _, value = block.partition("\n")
        if heading in META or heading.startswith("Category ("):
            meta[heading] = value
            if heading == "Method selection":
                for method in METHOD_ID.findall(value):
                    graph.edge(rid, "SELECTS_METHOD", method, record_id=rid, path=r["path"], line_start=line_no+1)
    record_props = {"rule_id": meta["Guideline"]} if "Guideline" in meta else {}
    for h, v in meta.items():
        if h.startswith("Category ("):
            record_props.update(category=v, category_source=h[10:-1])
    graph.node(rid, "KnowledgeRecord", name=r["title"], domain=rid[:2], record_type=r["type"],
               path=r["path"], sha256=r["sha256"], locator=meta.get("Reference locator", ""), **record_props)
    number = 0
    parent_heading = ""
    for line_no, block in blocks:
        first, sep, rest = block.partition("\n")
        if first in meta:
            continue
        if sep:
            parent_heading = first
        heading = parent_heading
        is_table = first in TABLES
        pieces = [(line_no, block)]
        if is_table:
            header, *rows = rest.splitlines()
            require(tuple(header.split(" | ")) == TABLES[first], f"Table schema drift: {rid}")
            pieces = list(enumerate(rows, line_no + 2))
        for begin, piece in pieces:
            number += 1
            pid = f"{rid}/p{number:03d}"
            passage_kind = "table_row" if is_table else "review_text"
            if rid == "K8-0201":
                passage_kind = "benchmark_input"
            elif rid in ("K8-0200", "K8-0202"):
                passage_kind = "benchmark_record" if rid == "K8-0200" else "model_run_record"
            elif rid.startswith("K1-2") and heading not in CLAIM_HEADINGS:
                passage_kind = "illustration"
            graph.node(pid, "EvidencePassage", name=f"{rid} / {heading}", section=heading,
                       record_id=rid, domain=rid[:2], path=r["path"], passage_kind=passage_kind,
                       line_start=begin, line_end=begin+piece.count("\n"), text=piece,
                       sha256=digest(piece.encode()), table_header=header if is_table else "")
            graph.edge(rid, "HAS_PASSAGE", pid, passage_id=pid)
            if heading == "Engineering basis" and rid[:2] in SUBJECTS:
                label, names = SUBJECTS[rid[:2]][int(rid[3:])-100]
                for name in names.split("|"):
                    key = f"term/{label}/{name}"
                    graph.node(key, label, name=name)
                    graph.edge(rid, "HAS_SUBJECT", key, passage_id=pid, record_id=rid, basis="record_title_and_engineering_basis")
            if is_table:
                table_links(graph, rid, pid, heading, piece, r["sources"])
                continue
            claim = None
            if heading in CLAIM_HEADINGS and not rid.startswith("K8-02"):
                rule = meta.get("Guideline") if heading == "Review criterion" else None
                claim = "claim/" + (rule or pid)
                claim_text = rest if sep else piece
                graph.node(claim, "KnowledgeClaim", name=rule or f"{r['title']} / {heading}",
                           claim_kind="project_guideline_review" if rule else r["type"],
                           section=heading, record_id=rid, passage_id=pid, text=claim_text, **(record_props if rule else {}))
                graph.edge(claim, "SUPPORTED_BY", pid, record_id=rid, passage_id=pid)
            term_nodes(graph, rid, pid, piece, term_patterns)
            for tool in ("Cppcheck", "KLEE", "CBMC", "GCC", "Clang"):
                if re.search(r"\b"+tool+r"(?:\.exe)?\b", piece, re.I):
                    graph.edge(pid, "MENTIONS_TOOL", "tool/"+tool, record_id=rid, passage_id=pid)
            for target in set(RECORD_ID.findall(piece)):
                if target in ids and target != rid:
                    graph.edge(pid, "MENTIONS_RECORD", target, record_id=rid, passage_id=pid)
            add_evidence(graph, rid, pid, heading, piece, claim)
            anchored_links(graph, rid, pid, piece, claim)


def extract(materials):
    manifest = json.loads((materials / "RELEASE.json").read_text(encoding="utf-8"))
    records = manifest["records"]
    ids = {r["id"] for r in records}
    require(len(ids) == len(records) == manifest["record_count"], "Duplicate or missing record")
    require(Counter(r["id"][:2] for r in records) == manifest["domain_counts"], "Domain count drift")
    graph = Graph(manifest["release"])
    for level in LEVELS:
        graph.node("ASIL-"+level, "AssuranceLevel", name="ASIL "+level, asil=level)
    for tool in ("Cppcheck", "KLEE", "CBMC", "GCC", "Clang"):
        version = manifest["baselines"]["verification"].get(tool.lower(), "")
        graph.node("tool/"+tool, "Tool", name=tool, tool_version=version)
    patterns = []
    for kind, name, aliases in TERMS:
        regex = re.compile(r"(?<!\w)(?:"+"|".join(re.escape(a) for a in [name, *aliases])+r")(?!\w)", re.I)
        patterns.append((f"term/{kind}/{name}", kind, name, regex))
    related = defaultdict(set)
    internal = set()
    for r in records:
        build_record(graph, materials, r, ids, internal, patterns)
        for target in r["related"]:
            require(target in ids and target != r["id"], f"Bad related target {target}")
            related[tuple(sorted((r["id"], target)))].add(r["id"])
    for (a, b), origins in related.items():
        if (a, b) not in internal:
            graph.edge(a, "INDEX_RELATED", b, origin_records=",".join(sorted(origins)), basis="RELEASE.json/records/related")
    graph.check()
    installed = {(e["record_id"], e["anchor"]) for e in graph.edges.values() if e.get("basis") == "curated_text_anchor"}
    require(installed == {(r, a) for r, a, *_ in ANCHORED}, "Curated anchor text changed")
    require(len([1 for _, k, _ in graph.edges if k == "PRODUCES"]) == len(EVIDENCE) + len(DIAGNOSTICS),
            "Tool output anchors changed")
    return graph


def write_csv(path, rows, leading):
    fields = leading + sorted(set().union(*(r.keys() for r in rows))-set(leading))
    with path.open("w", encoding="utf-8", newline="") as out:
        writer = csv.DictWriter(out, fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def browser_import(nodes, edges):
    """Plain Cypher for Neo4j Browser / cypher-shell with the two mounted CSVs."""
    statements = ["CREATE CONSTRAINT automil_gid IF NOT EXISTS FOR (n:AutoMILKG) REQUIRE n.gid IS UNIQUE"]
    for filename, rows, field in [("nodes.csv", nodes, "kind"), ("relationships.csv", edges, "type")]:
        for label in sorted({r[field] for r in rows}):
            require(re.fullmatch(r"[A-Za-z][A-Za-z_0-9]*", label), "Invalid Cypher identifier")
            head = (f"LOAD CSV WITH HEADERS FROM 'file:///{filename}' AS row\n"
                    f"WITH row WHERE row.{field} = '{label}'\n")
            if field == "kind":
                body = (f"MERGE (n:AutoMILKG {{gid:row.gid}}) SET n = row, n:{label}, "
                        "n.line_start=toInteger(row.line_start), n.line_end=toInteger(row.line_end)")
            else:
                body = ("MATCH (a:AutoMILKG {gid:row.start_gid}), (b:AutoMILKG {gid:row.end_gid})\n"
                        f"MERGE (a)-[e:{label} {{edge_id:row.edge_id}}]->(b) SET e = row, "
                        "e.line_start=toInteger(row.line_start)")
            statements.append(head + body)
    return ";\n\n".join(statements) + ";\n"


def export(graph, destination):
    destination.mkdir(parents=True, exist_ok=True)
    nodes = [dict(gid=f"{graph.release}|{key}", release=graph.release, **graph.nodes[key])
             for key in sorted(graph.nodes)]
    edges = []
    for key in sorted(graph.edges):
        src, kind, dst = key
        edges.append(dict(edge_id=digest(json_text([graph.release, *key]).encode()),
                          start_gid=f"{graph.release}|{src}", end_gid=f"{graph.release}|{dst}",
                          release=graph.release, layer="core" if kind in CORE else "additional", **graph.edges[key]))
    report = dict(release=graph.release, nodes=len(nodes), relationships=len(edges),
                  node_types=dict(sorted(Counter(n["kind"] for n in nodes).items())),
                  relationship_types=dict(sorted(Counter(e["type"] for e in edges).items())),
                  layers=dict(Counter(e["layer"] for e in edges)))
    with tempfile.TemporaryDirectory(prefix=".tmp-", dir=destination) as temp:
        temp = Path(temp)
        write_csv(temp/"nodes.csv", nodes, ["gid","key","kind","name","release"])
        write_csv(temp/"relationships.csv", edges, ["edge_id","start_gid","type","end_gid","layer","release"])
        (temp/"load_csv.cypher").write_text(browser_import(nodes, edges), encoding="utf8")
        report["sha256"] = {f.name: digest(f.read_bytes()) for f in sorted(temp.glob("*.csv"))}
        (temp/"manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf8")
        for filename in ("nodes.csv", "relationships.csv", "load_csv.cypher", "manifest.json"):
            os.replace(temp/filename, destination/filename)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--materials", type=Path, default=MATERIALS)
    parser.add_argument("--output", type=Path, default=EXPORT)
    args = parser.parse_args()
    print(json.dumps(export(extract(args.materials.resolve()), args.output.resolve()), indent=2))
