"""Import the two verified CSVs into the project-local Neo4j 5.26 server atomically."""
import argparse
import base64
import csv
import hashlib
import io
import json
import re
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

from init_auth import AUTH

HERE = Path(__file__).resolve().parent
ENDPOINT = "http://127.0.0.1:7474/db/neo4j/tx"
SCHEMA = [
    "CREATE CONSTRAINT automil_gid IF NOT EXISTS FOR (n:AutoMILKG) REQUIRE n.gid IS UNIQUE",
    "CREATE INDEX automil_record_id IF NOT EXISTS FOR (n:KnowledgeRecord) ON (n.key)",
    "CREATE INDEX automil_source_key IF NOT EXISTS FOR (n:SourceResource) ON (n.source_key)",
    "CREATE INDEX automil_rule IF NOT EXISTS FOR (n:KnowledgeClaim) ON (n.rule_id)",
    "CREATE INDEX automil_name IF NOT EXISTS FOR (n:AutoMILKG) ON (n.name)",
    "CREATE FULLTEXT INDEX automil_passage IF NOT EXISTS FOR (n:EvidencePassage) ON EACH [n.name,n.text]",
]


class LocalNeo4j:
    def __init__(self):
        user, password = AUTH.read_text(encoding="ascii").strip().split("/", 1)
        basic = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.headers = {"Authorization": "Basic " + basic, "Content-Type": "application/json"}
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, suffix, statements=(), method="POST"):
        payload = {"statements": [{"statement": query, "parameters": parameters} for query, parameters in statements]}
        request = urllib.request.Request(ENDPOINT + suffix, json.dumps(payload).encode() if method == "POST" else None,
                                         self.headers, method=method)
        with self.http.open(request, timeout=120) as response:
            result = json.load(response)
        errors = result.get("errors", [])
        if errors:
            raise RuntimeError("; ".join(f"{e['code']}: {e['message']}" for e in errors))
        return result

    def query(self, query, **params):
        return rows(self.request("/commit", [(query, params)]))[0]


def rows(response):
    return [[entry["row"] for entry in result["data"]] for result in response["results"]]


def checked_csv(path, checksum):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != checksum:
        raise ValueError(f"CSV checksum mismatch: {path}")
    return list(csv.DictReader(io.StringIO(data.decode("utf-8"), newline="")))


def props(row):
    result = {k: v for k, v in row.items() if v != ""}
    for key in ("line_start", "line_end"):
        if key in result:
            result[key] = int(result[key])
    return result


def load_tables(folder):
    manifest = json.loads((folder/"manifest.json").read_text(encoding="utf8"))
    nodes = checked_csv(folder/"nodes.csv", manifest["sha256"]["nodes.csv"])
    edges = checked_csv(folder/"relationships.csv", manifest["sha256"]["relationships.csv"])
    ids = {r["gid"] for r in nodes}
    if len(ids) != len(nodes) or len({r["edge_id"] for r in edges}) != len(edges):
        raise ValueError("Duplicate CSV IDs")
    if any(r["start_gid"] not in ids or r["end_gid"] not in ids for r in edges):
        raise ValueError("Relationship with missing endpoint")
    for data, key, field, total in [(nodes,"kind","node_types","nodes"), (edges,"type","relationship_types","relationships")]:
        if Counter(r[key] for r in data) != manifest[field] or len(data) != manifest[total]:
            raise ValueError(f"Invalid {field}")
        if any(r["release"] != manifest["release"] or not re.fullmatch(r"[A-Za-z][A-Za-z_0-9]*",r[key]) for r in data):
            raise ValueError("Unexpected release or invalid Cypher label/type")
    return manifest, nodes, edges


def statements(nodes, edges):
    queries = []
    expected = []
    for data, field in [(nodes, "kind"), (edges, "type")]:
        groups = defaultdict(list)
        for row in data:
            groups[row[field]].append(props(row))
        for label, group in sorted(groups.items()):
            if field == "kind":
                query = (f"UNWIND $rows AS row MERGE (n:AutoMILKG {{gid: row.gid}}) "
                         f"SET n = row, n:{label} RETURN count(n)")
            else:
                query = ("UNWIND $rows AS row MATCH (a:AutoMILKG {gid:row.start_gid}), "
                         "(b:AutoMILKG {gid:row.end_gid}) "
                         f"MERGE (a)-[e:{label} {{edge_id:row.edge_id}}]->(b) SET e = row RETURN count(e)")
            queries.append((query, {"rows": group}))
            expected.append(len(group))
    return queries, expected


def ingest(db, manifest, nodes, edges):
    db.request("/commit", [(q,{}) for q in SCHEMA])
    db.query("CALL db.awaitIndexes(60)")
    release = manifest["release"]
    # Collect a write lock on one existing release record to serialize same-release reimports.
    first = nodes[0]["gid"]
    first_query = ("MERGE (n:AutoMILKG {gid:$gid}) SET n.import_lock=true RETURN n.gid", {"gid": first})
    opened = db.request("", [first_query])
    tx = "/" + str(int(opened["commit"].rstrip("/").split("/")[-2]))
    try:
        queries, expected = statements(nodes, edges)
        queries += [
            ("MATCH (n:AutoMILKG {release:$r}) RETURN n.kind,count(n)", {"r":release}),
            ("MATCH (:AutoMILKG {release:$r})-[e]->(:AutoMILKG {release:$r}) "
             "WHERE e.release=$r RETURN type(e),count(e)", {"r":release}),
            ("MATCH (:AutoMILKG {release:$r})-[e]->(:AutoMILKG {release:$r}) "
             "WHERE e.release=$r RETURN e.layer,count(e)", {"r":release}),
        ]
        results = rows(db.request(tx, queries))
        if any(v != [[n]] for v,n in zip(results,expected)):
            raise ValueError("Incomplete imports within transaction")
        for got, key in zip(results[-3:], ("node_types","relationship_types","layers")):
            if dict(got) != manifest[key]:
                raise ValueError(f"Live {key} differs from export. Check for a conflicting same-release import.")
        db.request(tx + "/commit")
    except Exception:
        try:
            db.request(tx, method="DELETE")
        except (OSError, RuntimeError):
            pass
        raise


def verify_live(db, manifest):
    release = manifest["release"]
    node_counts = dict(db.query("MATCH (n:AutoMILKG {release:$r}) RETURN n.kind,count(n)", r=release))
    edge_counts = dict(db.query("MATCH (:AutoMILKG {release:$r})-[e]->(:AutoMILKG {release:$r}) "
                                "WHERE e.release=$r RETURN type(e),count(e)", r=release))
    if node_counts != manifest["node_types"] or edge_counts != manifest["relationship_types"]:
        raise ValueError("Committed database counts differ from CSV")
    if release == "1.0.0":
        rating = db.query("MATCH (r:KnowledgeRecord {key:'K7-0115',release:$r})-[:SELECTS_METHOD]->(m)"
                          "-[x:RATED_FOR]->(a) WHERE a.asil IN ['B','D'] RETURN m.key,a.asil,x.rating "
                          "ORDER BY m.key,a.asil", r=release)
        expected = [["M07","B","++"],["M07","D","++"],["M08","B","+"],["M08","D","++"]]
        if rating != expected:
            raise ValueError(f"Unexpected ASIL route: {rating}")
        supports = db.query("MATCH (c:KnowledgeClaim {rule_id:'MISRA-C:2012:Rule:7.6',release:$r})"
                            "-[:SUPPORTED_BY]->(p)<-[:HAS_PASSAGE]-(k)-[:CITES]->(s) "
                            "RETURN k.key,p.line_start,c.category,s.address", r=release)
        if len(supports) != 1 or supports[0][0] != "K2-1055" or supports[0][2] is not None or "AMD4" not in supports[0][3]:
            raise ValueError("Rule 7.6 provenance or category changed")
    version = db.query("CALL dbms.components() YIELD versions RETURN versions[0]")[0][0]
    return dict(database="neo4j", version=version, release=release, nodes=sum(node_counts.values()),
                relationships=sum(edge_counts.values()), layers=manifest["layers"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=HERE/"export")
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    manifest, nodes, edges = load_tables(args.input)
    db = LocalNeo4j()
    for attempt in range(15):
        try:
            db.query("RETURN 1")
            break
        except urllib.error.HTTPError:
            raise
        except urllib.error.URLError:
            if attempt == 14:
                raise
            time.sleep(1)
    if not args.verify_only:
        ingest(db, manifest, nodes, edges)
    print(json.dumps(verify_live(db, manifest), indent=2))


if __name__ == "__main__":
    main()
