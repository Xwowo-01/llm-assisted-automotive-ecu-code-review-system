"""Compile the edited English knowledge and its evidence into an independent graph."""
import argparse
import csv
import hashlib
import io
import json
import os
import re
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from knowledge_graph.batch_retrieve import save_json

HERE = Path(__file__).resolve().parent
BASE = HERE.parent / "export"
MATERIALS = HERE / "materials"
RELEASE = "2.0.0-preview.3"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fields(path):
    for line in path.read_text(encoding="utf8").splitlines():
        if line.strip() and not line.startswith("#"):
            yield [part.strip() for part in line.split("|")]


def cards(path):
    for block in path.read_text(encoding="utf8").strip().split("\n\n"):
        header, *body = block.splitlines()
        match = re.fullmatch(r"\[(K[1-8]-[A-Z0-9-]+)\] (.+)", header)
        if not match:
            raise ValueError(f"{path}: invalid card heading {header}")
        data = {}
        for line in body:
            name, sep, value = line.partition(": ")
            if not sep or name in data:
                raise ValueError(f"{path}: invalid or repeated field {line}")
            data[name] = value
        required = {"Topics", "When", "Links", "Basis", "Advice"}
        if required - data.keys() or data.keys() - (required | {"Repairs","Rules","Interprets","Exclude","Related"}):
            raise ValueError(f"{header}: invalid fields")
        yield *match.groups(), data


class Graph:
    def __init__(self):
        self.nodes = {}
        self.edges = defaultdict(list)
        self.identities = set()

    def node(self, key, kind, name, **props):
        if key in self.nodes:
            raise ValueError(f"Duplicate node {key}")
        self.nodes[key] = dict(key=key, kind=kind, name=name, **props)

    def link(self, start, rel, end, **props):
        identity = (start, rel, end, props.get("group", ""))
        if identity in self.identities:
            raise ValueError(f"Duplicate edge {identity}")
        self.identities.add(identity)
        self.edges[start].append(dict(start=start, type=rel, end=end, **props))

    def via(self, start, rel):
        return [edge for edge in self.edges.get(start, ()) if edge["type"] == rel]

    def targets(self, start, rel):
        return [edge["end"] for edge in self.via(start, rel)]


def vocabulary(g):
    for key, name, aliases, definition in fields(MATERIALS / "terms.txt"):
        g.node(key, "Term", name, definition=definition)
        g.node("lex/"+key, "RecognitionPattern", name, mode="lexical", aliases=aliases)
        g.link("lex/"+key, "IDENTIFIES", key, basis="project-edited vocabulary")
    for tag, key, *values in fields(MATERIALS / "entities.txt"):
        if tag == "P":
            term, description = values
            g.node(key, "RecognitionPattern", description, mode="detector")
            g.link(key, "IDENTIFIES", term, basis="project-edited recognition condition")
        elif tag in {"E","R"}:
            g.node(key, {"E":"EvidenceType","R":"RiskPattern"}[tag], values[0])
        elif tag == "G":
            name, source = values
            g.node(key, "Rule", name, baseline="MISRA C:2012 amended through AMD4")
            g.link(key, "SUPPORTED_BY", source)
        elif tag == "F":
            name, sources, risk, method = values
            g.node(key, "RepairPattern", name)
            g.link(key, "ADDRESSES", risk)
            g.link(key, "VERIFIED_BY", method)
            for source in sources.split():
                g.link(key, "SUPPORTED_BY", source)
        elif tag == "T":
            name, basis, output = values
            g.node(key, "Tool", name)
            g.link(key, "PRODUCES", output, passage_id=basis)
        elif tag == "L":
            relation, target, basis, condition = values
            g.link(key, relation, target, passage_id=basis, condition=condition)
        else:
            raise ValueError(f"Unknown vocabulary row {tag}")


def review_checks(g):
    for path in sorted(MATERIALS.glob("[0-9]*.txt")):
        for key, title, data in cards(path):
            if len(data["Advice"].split()) < 30:
                raise ValueError(f"Incomplete review advice: {key}")
            g.node(key, "ReviewCheck", title, text=data["Advice"], domain=key[:2],
                   basis="project-authored review procedure", path=path.name)
            risks, methods, evidence = (x.strip() for x in data["Links"].split("|"))
            for rel, value in (("ABOUT",data["Topics"]), ("CHECKS_FOR",risks), ("USES_METHOD",methods),
                               ("NEEDS_EVIDENCE",evidence), ("SUPPORTED_BY",data["Basis"]),
                               ("APPLIES_RULE",data.get("Rules","")), ("INTERPRETS",data.get("Interprets","")),
                               ("CONSIDERS_REPAIR",data.get("Repairs","")), ("SEEKS_REQUIREMENT",data.get("Related",""))):
                for end in value.split():
                    method,sep,criterion=end.partition("@")
                    if sep and (rel!="USES_METHOD" or criterion not in {"coverage","statements","branches"}):
                        raise ValueError(f"Invalid method qualifier on {key}: {end}")
                    g.link(key, rel, method, **({"criterion":criterion} if sep else {}))
            for group, expression in enumerate(data["When"].split("|"), 1):
                channel, *terms = expression.split()
                if channel not in {"source","document","run"} or not terms:
                    raise ValueError(f"Invalid applicability group on {key}")
                for term in terms:
                    g.link(key, "REQUIRES", term, group=str(group), channel=channel)
            for term in data.get("Exclude","").split():
                g.link(key, "EXCLUDES", term)


def provenance(g):
    manifest = json.loads((BASE/"manifest.json").read_text(encoding="utf8"))
    def frozen(name):
        data = (BASE/name).read_bytes()
        if digest(data) != manifest["sha256"][name]:
            raise ValueError(f"Frozen baseline changed: {name}")
        return list(csv.DictReader(io.StringIO(data.decode("utf8"))))
    old = {row["key"]:row for row in frozen("nodes.csv")}
    edges = frozen("relationships.csv")
    sources = {edge["passage_id"] for rows in g.edges.values() for edge in rows if edge.get("passage_id")}
    sources.update(edge["end"] for rows in g.edges.values() for edge in rows if edge["type"] == "SUPPORTED_BY")
    for row in old.values():
        if row["kind"] == "ReviewMethod" and row["record_id"] == "K7-0003" and row["passage_id"]:
            g.node(row["key"], "Method", row["name"])
            g.link(row["key"], "SUPPORTED_BY", row["passage_id"])
            sources.add(row["passage_id"])
        elif row["kind"] == "AssuranceLevel":
            g.node(row["key"], "AssuranceLevel", row["name"])
    for row in edges:
        if row["type"] == "RATED_FOR":
            props = {k:row[k] for k in ("passage_id","rating","locator","rating_source","standard","address")}
            g.link(row["start"], "RATED_FOR", row["end"], **props)
    records = set()
    for key in sorted(sources):
        r = old[key]
        if r["kind"] != "EvidencePassage":
            raise ValueError(f"Expected passage {key}")
        props = {k:r[k] for k in ("path","line_start","line_end","text","sha256","section")}
        g.node(key, "SourceUnit", r["name"], role="passage", **props)
        records.add(r["record_id"])
        g.link(key, "PART_OF", r["record_id"])
    for key in sorted(records):
        r = old[key]
        data = (HERE.parents[1]/"knowledge_materials"/r["path"]).read_bytes()
        if digest(data) != r["sha256"]:
            raise ValueError(f"Source record changed: {key}")
        g.node(key, "SourceUnit", r["name"], role="edited record", path=r["path"], sha256=r["sha256"])
    for r in edges:
        if r["type"] != "CITES" or r["start"] not in records:
            continue
        dest = old[r["end"]]
        if r["end"] not in g.nodes:
            g.node(r["end"], "SourceUnit", dest["name"], role="cited resource",
                   address=dest["address"] or dest["path"])
        g.link(r["start"], "CITES", r["end"], locator=r["source_lines"])


def validate(g):
    pairs = {
        "IDENTIFIES":("RecognitionPattern","Term"), "ABOUT":("ReviewCheck","Term"),
        "REQUIRES":("ReviewCheck","RecognitionPattern Term Rule"), "EXCLUDES":("ReviewCheck","RecognitionPattern Term"),
        "CHECKS_FOR":("ReviewCheck","RiskPattern"), "USES_METHOD":("ReviewCheck","Method"),
        "NEEDS_EVIDENCE":("ReviewCheck","EvidenceType"), "INTERPRETS":("ReviewCheck","EvidenceType"),
        "APPLIES_RULE":("ReviewCheck","Rule"), "CONSIDERS_REPAIR":("ReviewCheck","RepairPattern"),
        "SUPPORTED_BY":("ReviewCheck Method Rule RepairPattern","SourceUnit"), "PART_OF":("SourceUnit","SourceUnit"),
        "CITES":("SourceUnit","SourceUnit"), "RATED_FOR":("Method","AssuranceLevel"),
        "PRODUCES":("Tool","EvidenceType"), "ADDRESSES":("RepairPattern","RiskPattern"),
        "VERIFIED_BY":("RepairPattern","Method"), "DEPENDS_ON":("Term","Term"),
        "MAY_LEAD_TO":("RiskPattern","RiskPattern"), "REFINES":("ReviewCheck","ReviewCheck"),
        "SEEKS_REQUIREMENT":("ReviewCheck","RecognitionPattern")}
    for src, rows in g.edges.items():
        for e in rows:
            a,b = pairs[e["type"]]
            if g.nodes[src]["kind"] not in a.split() or g.nodes[e["end"]]["kind"] not in b.split():
                raise ValueError(f"Invalid endpoints: {e}")
            if e.get("passage_id") and g.nodes[e["passage_id"]].get("role") != "passage":
                raise ValueError(f"Invalid evidence pointer: {e}")
    for key,n in g.nodes.items():
        if n["kind"] == "ReviewCheck":
            for rel in ("ABOUT","REQUIRES","SUPPORTED_BY","CHECKS_FOR","USES_METHOD","NEEDS_EVIDENCE"):
                if not g.targets(key,rel):
                    raise ValueError(f"{key} lacks {rel}")
            for p in g.targets(key,"SUPPORTED_BY"):
                if not any(g.via(record,"CITES") for record in g.targets(p,"PART_OF")):
                    raise ValueError(f"No citation path: {p}")


def build():
    g = Graph()
    vocabulary(g)
    review_checks(g)
    if not any(n["kind"] == "ReviewCheck" for n in g.nodes.values()):
        raise ValueError(f"No review checks in {MATERIALS}")
    provenance(g)
    validate(g)
    return g


def export(g, out):
    out.mkdir(parents=True,exist_ok=True)
    rows = [dict(n, gid=RELEASE+"|"+key, release=RELEASE) for key,n in sorted(g.nodes.items())]
    edges = []
    for start, relations in sorted(g.edges.items()):
        for e in relations:
            identity = [start,e["type"],e["end"],e.get("group","")]
            edge_id = digest(json.dumps([RELEASE,*identity]).encode())
            edges.append(dict(e, edge_id=edge_id, start_gid=RELEASE+"|"+start,
                              end_gid=RELEASE+"|"+e["end"], release=RELEASE, layer="curated"))
    checksums = {}
    for filename, data in (("nodes.csv",rows),("relationships.csv",edges)):
        output = io.StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=sorted(set().union(*(item.keys() for item in data))), lineterminator="\n")
        writer.writeheader()
        writer.writerows(data)
        # Explicit binary LF output keeps digest independent of the host platform.
        payload = output.getvalue().encode("utf8")
        if not (out/filename).exists() or (out/filename).read_bytes() != payload:
            with tempfile.NamedTemporaryFile(dir=out, delete=False) as temp:
                temp.write(payload)
            try:
                os.replace(temp.name, out/filename)
            finally:
                Path(temp.name).unlink(missing_ok=True)
        checksums[filename] = digest(payload)
    manifest = dict(release=RELEASE,nodes=len(rows),relationships=len(edges),
                    node_types=Counter(r["kind"] for r in rows),relationship_types=Counter(e["type"] for e in edges),
                    layers={"curated":len(edges)},sha256=checksums)
    save_json(out/"manifest.json",manifest)
    release=json.loads((HERE.parents[1]/"knowledge_materials"/"RELEASE.json").read_text(encoding="utf8"))
    usage=defaultdict(set)
    for key,node in g.nodes.items():
        if node["kind"]=="ReviewCheck":
            for passage in g.targets(key,"SUPPORTED_BY"):
                usage[passage.partition("/")[0]].add(key)
    save_json(out/"source_coverage.json",dict(baseline=release["release"],records=[
        dict(id=r["id"],title=r["title"],directly_supports=sorted(usage[r["id"]])) for r in release["records"]]))
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=HERE/"export")
    args = parser.parse_args()
    print(json.dumps(export(build(),args.out),indent=2))

