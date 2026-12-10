"""Validate a frozen batch against its own snapshots and tool records."""
import csv
import hashlib
import json
from pathlib import Path
import sys


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def verify(d):
    batch=load(d/"batch.json")
    total_files=total_refs=total_smt=0
    rows=[]
    for entry in batch["files"]:
        if "folder" not in entry:
            assert entry["status"]=="failed"
            continue
        run=d/entry["folder"]
        summary=load(run/"analysis.json")
        evidence=load(run/"evidence.json")
        assert summary["status"]==entry["status"]==evidence["status"]
        assert (run/"report.md").read_text(encoding="utf8").startswith("# C source review")
        assert evidence["source_sha256"]==digest(run/"source.c")
        for name,h in evidence["artifacts_sha256"].items():
            assert digest(run/name)==h,(run,name)
            total_files+=1
        recs={r["id"]:r for r in evidence["evidence"]}
        assert len(recs)==len(evidence["evidence"])
        with (run/"trace.csv").open(encoding="utf8",newline="") as f:
            relations=list(csv.DictReader(f))
        assert set(recs)=={r["evidence_id"] for r in relations}
        raw_json={}
        for r in relations:
            assert r["evidence_id"].startswith(run.name+"/")
            assert r["artifact_sha256"]==evidence["artifacts_sha256"][r["artifact"]]
            if r["locator"].startswith("/"):
                if r["artifact"] not in raw_json:
                    raw_json[r["artifact"]]=load(run/r["artifact"])
                node=raw_json[r["artifact"]]
                for token in r["locator"][1:].split("/"):
                    node=node[int(token)] if isinstance(node,list) else node[token]
            if r["source_line"]:
                assert 0<int(r["source_line"])<=len((run/"source.c").read_bytes().splitlines())
            if r["related_artifact"]:
                assert (run/r["related_artifact"]).is_file()
        total_refs+=len(relations)
        for q in summary["retrieval_queries"]:
            assert all(x in recs for x in q["evidence_refs"])
        samples=evidence["tools"]["klee"].get("samples",[])
        for s in samples:
            if s.get("constraint"):
                assert s["formula"]["format"]=="SMT-LIB2 assertions",s["formula"]
                total_smt+=1
        rows.append({"name":entry["input"],"status":entry["status"],"records":len(recs),
                     "klee":evidence["tools"]["klee"].get("statistics")})
    return {"status":"passed","files_checked":total_files,"trace_rows_checked":total_refs,
            "parsed_smt_files":total_smt,"cases":rows}


if __name__=="__main__":
    print(json.dumps(verify(Path(sys.argv[1])),indent=2))

