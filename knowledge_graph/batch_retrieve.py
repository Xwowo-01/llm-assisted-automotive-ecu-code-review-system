"""Run independent, multi-round knowledge retrieval for a UTF-8 JSONL case manifest."""

import argparse
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

from .retrieval import Corpus, DEFAULT_EXPORT, boundary_witnesses, linked_locations
from .retrieval_inputs import load_case

SCHEMA = "automil-kg-review-context/1"
USAGE = (
    "Treat project requirements, current run observations and published review criteria as distinct evidence. "
    "Verify conditions against the supplied C and its input model. Cite evidence IDs and passage IDs. "
    "A coverage or exploration outcome is scoped to the recorded model and is not a functional requirement verdict."
)


def save(path, data):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
        temp.write(data)
    try:
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def save_json(path, value):
    save(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def build_review(case, corpus, args):
    metadata = ("case_id","source","source_sha256","description","run_dir","run_id","notes","scope","module_asil")
    ctx = {key:case[key] for key in metadata}
    ctx.update(schema=SCHEMA, release=corpus.release, reviewer_guidance=USAGE, review_items=[])
    audit = {"schema":"automil-kg-retrieval/1", "release":corpus.release, "case_id":case["case_id"],
             "snapshot_sha256":corpus.manifest["sha256"], "configured_rounds":args.rounds,
             "results_per_round":args.per_round, "functions":case["functions"],
             "source_comparisons":case["comparisons"], "results":[]}
    lines = case["lines"]
    for index, focus in enumerate(case["foci"], 1):
        start = time.perf_counter()
        hit = corpus.retrieve(focus, args.rounds, args.per_round, args.context_records)
        locations = linked_locations(focus, case["comparisons"])
        witnesses = boundary_witnesses(locations, case["samples"], case["test_refs"])
        src_lines = sorted(set(focus["source_lines"]) | {x["line"] for x in locations})
        status = hit["status"]
        if status == "matched" and focus["questions"]:
            status = "conditional"
        selected = hit.pop("context")
        context_methods = []
        selected_keys = {r["record_id"] for r in selected} | {p["passage_id"] for r in selected for p in r["passages"]}
        for method in hit["methods"]:
            if set(method["selected_by"]) & selected_keys:
                context_methods.append(method)
        item = dict(check_id=f"Q{index:03d}", review_focus=focus["focus"], status=status,
                    expected_behavior=focus["expected"], source_locations=[
                        {"line":n, "text":lines[n-1].strip()} for n in src_lines if 0<n<=len(lines)],
                    boundary_candidates=locations, boundary_test_inputs=witnesses, observed_evidence=focus["evidence"],
                    knowledge=selected, evidence_to_check=focus["questions"], verification_options=context_methods)
        if "source_span" in focus:
            item["source_span"] = focus["source_span"]
            item["source_facts"] = focus["source_facts"]
        ctx["review_items"].append(item)
        audit["results"].append(dict(check_id=item["check_id"], query=focus["query"],
                                source_span=focus.get("source_span"), source_facts=focus.get("source_facts", []),
                                requested_rule=focus.get("required_rule"), elapsed_seconds=round(time.perf_counter()-start,6),
                                **hit))
    return ctx,audit


def model_context(context):
    """Use stable IDs to share repeated passages and metadata between review items."""
    knowledge_index = {}
    passage_index = {}
    items = []
    for item in context["review_items"]:
        refs = []
        for row in item["knowledge"]:
            record_id = row["record_id"]
            knowledge_index[record_id] = {key:value for key,value in row.items()
                                          if key not in {"passages","passage_id","route","record_id"}}
            for passage in row["passages"]:
                passage_index[passage["passage_id"]] = passage
            refs.append(dict(record_id=record_id, passage_ids=[p["passage_id"] for p in row["passages"]],
                             matched_passage_id=row["passage_id"], route=row["route"]))
        items.append({**{key:value for key,value in item.items() if key != "knowledge"}, "knowledge_refs":refs})
    return {**context, "review_items":items, "knowledge_index":knowledge_index, "passage_index":passage_index}


def report(ctx, audit):
    scope = ctx["scope"]
    lines = [f"# Knowledge graph review context — {ctx['case_id']}", "",
             f"- Source: {ctx['source']}", f"- Description: {ctx['description']}",
             f"- Knowledge release: {ctx['release']}", f"- Analysis run: {ctx['run_id']}",
             f"- Analysis status: {scope.get('status','unavailable')}. Step calls: {scope.get('step_calls','unknown')}.",
             f"- Tools: {scope.get('tools',{})}", f"- KLEE exploration: {scope.get('klee_statistics')}",
             f"- Path translation: {scope.get('path_translation')}", "",
             f"- Review items: {len(ctx['review_items'])}. Returned records across items: "
             f"{sum(len(item['records']) for item in audit['results'])}.",
             "This report records review leads and their support. Review context and full retrieval results are available as JSON.", ""]
    lines.extend("- " + note for note in ctx["notes"])
    if scope.get("cbmc_tasks"):
        lines.extend(["", "## CBMC source results", ""])
        for task, data in scope["cbmc_tasks"].items():
            lines.append(f"- {task}: {data.get('status')}, {data.get('counts_by_location',{}).get('source',{})}")
    for item, detail in zip(ctx["review_items"],audit["results"]):
        lines += ["", f"## {item['check_id']} — {item['review_focus']}", "",
                  f"Status: {item['status']}", ""]
        if item.get("source_span"):
            span = item["source_span"]
            lines += [f"Source query, lines {span['line_start']}–{span['line_end']}. "
                      "The complete source text for this span is in retrieval_results.json.", ""]
            for fact in item["source_facts"]:
                lines.append(f"- Parsed source clue at line {fact['line']}: {fact['description']}")
        else:
            lines += [f"Search terms: {detail['query']}", ""]
        for req in item["expected_behavior"]:
            lines.append(f"- Project text, lines {req['line_start']}–{req['line_end']}: {req['text']}")
        for point in item["boundary_candidates"]:
            lines.append(f"- Candidate comparison at line {point['line']}: {point['text']}. "
                         f"Evaluated integer operands {point['integer_operands']}. "
                         f"Encoding basis: {point['encoding_basis']}. {point.get('review_note','')}")
        for point in item["source_locations"]:
            lines.append(f"- Source line {point['line']}: {point['text']}")
        for witness in item["boundary_test_inputs"]:
            lines.append(f"- KLEE input {witness['test']}, cycle {witness['cycle']}, "
                         f"{witness['position']} the boundary: {witness['value']}. "
                         f"Evidence: {witness['evidence_ref'] or witness['constraint']}. {witness['scope']}")
        if item["boundary_test_inputs"] and all(w["position"] != "equal" for w in item["boundary_test_inputs"]):
            lines.append("- The supplied test inputs contain no concrete equality witness for this comparison.")
        for event in item["observed_evidence"]:
            subtitle = event.get("rule") or event.get("outcome") or event.get("kind","observation")
            lines.append(f"- {event.get('tool')} {subtitle}, source line {event.get('source_line')}, "
                         f"reference {event.get('id') or 'analysis summary'}: {event.get('message') or event.get('statistics') or ''}")
        for question in item["evidence_to_check"]:
            lines.append(f"- Evidence to check: {question}")
        lines += ["", "### Retrieved records by round", ""]
        for round_result in detail["rounds"]:
            hits = ", ".join(row["record_id"] for row in round_result["returned"]) or "none"
            lines.append(f"- Round {round_result['round']} ({round_result['strategy']}), "
                         f"{round_result['candidates']} candidates: {hits}")
        for knowledge in item["knowledge"]:
            lines += ["", f"### {knowledge['record_id']} — {knowledge['title']}", ""]
            for passage in knowledge["passages"]:
                lines += [f"**{passage['passage_id']}**, lines {passage['line_start']}–{passage['line_end']}",
                          "", *["> " + line for line in passage["text"].splitlines()], ""]
                if passage["basis"] == "contains_historical_project_implementation_details":
                    lines += ["This passage includes historical project implementation details.", ""]
            lines += [f"- Cited source: {ref['citation']}" for ref in knowledge["sources"]]
        if item["verification_options"]:
            lines += ["", "### Verification options", ""]
            for option in item["verification_options"]:
                rating = "unrated" if option["rating"] is None else f"{option['asil']} {option['rating']}, {option['locator']}"
                lines.append(f"- {option['method_id']} {option['name']} ({rating})")
    return "\n".join(lines) + "\n"


def batch(args):
    corpus = Corpus(args.graph.resolve())
    args.out.mkdir(parents=True, exist_ok=True)
    manifest = args.manifest.resolve(strict=True)
    results = []
    claimed_ids = set()
    for number,row in enumerate(manifest.read_text(encoding="utf-8-sig").splitlines(),1):
        if not row.strip():
            continue
        try:
            request = json.loads(row)
            if not isinstance(request,dict) or set(request)-{"case_id","source","description","run_dir"}:
                raise ValueError("A case may contain case_id, source, description and run_dir only.")
            case_id = request.get("case_id")
            if not isinstance(case_id,str) or not re.fullmatch("[A-Za-z0-9_-]{1,80}",case_id):
                raise ValueError("case_id must use ASCII letters, digits, underscores or hyphens.")
            if case_id.casefold() in claimed_ids:
                raise ValueError(f"Duplicate case_id: {case_id}")
            claimed_ids.add(case_id.casefold())
            if any(v is not None and not isinstance(v,str) for v in request.values()) or not request.get("source"):
                raise ValueError("Each supplied input path must be a string and source is required.")
            context,audit = build_review(load_case(request,manifest.parent),corpus,args)
            folder = args.out / f"{number:03d}_{case_id}"
            folder.mkdir(exist_ok=True)
            save_json(folder/"review_context.json",model_context(context))
            save_json(folder/"retrieval_results.json",audit)
            save(folder/"report.md",report(context,audit))
            results.append(dict(line=number,case_id=case_id,status="completed",folder=str(folder.resolve()),
                 review_items=len(context["review_items"]),records_returned=sum(len(r["records"]) for r in audit["results"])))
        except (OSError, KeyError, ValueError, TypeError) as exc:
            results.append(dict(line=number,status="error",message=str(exc)))
    summary = dict(schema="automil-kg-batch/1", release=corpus.release, cases=results)
    save_json(args.out/"batch.json",summary)
    print(json.dumps(summary,ensure_ascii=False))
    return int(any(r["status"]=="error" for r in results))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest",type=Path,help="UTF-8 JSONL with input file paths")
    parser.add_argument("--out",type=Path,default=Path("results/kg_retrieval"))
    parser.add_argument("--graph",type=Path,default=DEFAULT_EXPORT)
    parser.add_argument("--rounds",type=int,choices=range(1,6),default=3)
    parser.add_argument("--per-round",type=int,choices=range(1,21),default=5)
    parser.add_argument("--context-records",type=int,choices=range(1,11),default=3)
    args = parser.parse_args()
    try:
        return batch(args)
    except (OSError,ValueError,KeyError) as exc:
        print(str(exc),file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
