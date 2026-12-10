"""Select additional graph knowledge for a separately delivered symbolic report."""
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from knowledge_graph.retrieval_inputs import read_run, rule_key, sha


# Short, project-authored applications of the indicated graph procedures. The
# full procedure and its frozen source passages remain addressable in the audit.
STEPS = {
    "division": ("K1-DIV", "Before choosing a guard or a substitute output, obtain the interface contract for a zero divisor. For signed integer division, also test the minimum representable dividend with divisor minus one after the operand conversions."),
    "index": ("K1-ARRAY", "A proposed clamp maps an invalid index to real data. Check whether the caller requires rejection or an endpoint value, then test that choice alongside the last valid element using the actual object extent."),
    "assertion": ("K1-ASSERT", "If the predicate protects a required response, identify the expected output and retained state from the requirement. Exercise that response on the production configuration with assertions disabled."),
    "regression": ("K8-REGRESSION", "Derive an expected result from the requirement before editing. Run the triggering input and an adjacent unaffected case on both revisions with the same reachable initial state and calibration."),
    "replay": ("K8-REPLAY", "Map the recorded test objects to the original interface and reproduce the initialization and call sequence. Compare the observed output or state with an independently specified expectation."),
    "trace": ("K8-PROPERTY", "Trace the first state violating the predicate back to the controller's initialization and allowed inputs. Establish whether that sequence can occur at the original interface before choosing a code change."),
    "unwind": ("K8-PROPERTY", "Establish a reachable iteration bound from the loop and input domain, then rerun with unwinding assertions enabled. Reassess the dependent properties only after checking that bound."),
    "coverage": ("K8-GOALS", "Try to construct two reachable tests where changing the selected condition changes the decision. For a compound decision, account for other conditions and short-circuit evaluation. If a value is excluded by an invariant, document that invariant and its scope."),
    "assertion_coverage": ("K8-GOALS", "For the false outcome of this assertion, derive the proposed invariant from the allowed inputs and reachable states. Check whether harness restrictions exclude a legitimate counterexample. Document a justified infeasible outcome while preserving the protective predicate."),
    "reachability": ("K8-GOALS", "Trace the predecessor decision and the sequence of controller calls needed to reach the marked code. Check the harness input and initial-state restrictions before classifying the path as infeasible."),
    "initialization": ("K2-AUTOMATIC", "Follow each incoming path to the last write to the object, including conditional helper writes and early returns. Identify the required initial value before proposing an initializer."),
}

NATIVE_RULES = {"zerodiv": "division", "arrayIndexOutOfBounds": "index", "uninitvar": "initialization"}
CRITERIA = {"coverage", "branches", "statements"}
KLEE_ENVIRONMENT = {"exec", "external", "model", "solver", "user"}
SIMPLE_ASSERT = re.compile(r"\s*assert\s*\(\s*(\w+)\s*(?:<=|>=|==|!=|[<>])\s*(\w+)\s*\)\s*;\s*")


def normalized(text):
    return " ".join(text.casefold().split())


def size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def read_evidence(directory, raw, notes):
    source_hash = sha(raw)
    # Both plan formats carry snapshot provenance. No plan-specific model or
    # variable fields are needed to retrieve advice from an evidence v1 stream.
    summary, evidence, plan = read_run(directory, source_hash, notes, plan_schemas=("c-review-plan/1","c-review-plan/2"))
    run_id = evidence.get("run_id")
    if not isinstance(run_id, str) or not run_id or not isinstance(evidence.get("evidence"), list):
        notes.append("No matching structured evidence stream. Tool guidance and the original report link were withheld.")
        return {}, None, ""
    snapshot = directory/"source.c"
    if snapshot.is_file() and sha(snapshot.read_bytes()) != source_hash:
        notes.append("Archived source.c differs from the submitted snapshot. The run was excluded.")
        return {}, None, ""
    report = directory / "report.md"
    try:
        if ((directory/"analysis.json").exists() and not summary) or ((directory/"plan.json").exists() and not plan):
            raise ValueError("adjacent run metadata could not be validated")
        data = report.read_bytes()
        digest = sha(data)
        declared = evidence.get("artifacts_sha256", {}).get("report.md")
        if not data.strip() or (declared and declared != digest):
            raise ValueError("empty report or mismatched report digest")
        original = dict(path=str(report.resolve()), sha256=digest)
        return evidence, original, normalized(data.decode("utf-8-sig"))
    except (OSError, ValueError) as exc:
        notes.append(f"Original English report unavailable: {exc}")
        return evidence, None, ""


def source_row(row, line_count):
    line = row.get("source_line")
    return (type(line) is int and 0 < line <= line_count
            and row.get("file") in (None, "source.c")
            and row.get("goal_origin") in (None, "source"))


def scoped_method_ratings(g, key, row, bindings):
    # A line can contain several decisions. Link only an entire bound expression,
    # not a shared variable, a line number, or a grade elsewhere in the file.
    if row["tool"] != "cbmc" or not bindings:
        return []
    exprs = re.findall(r"'([^'\n]+)'", row.get("message", ""))
    if row["kind"] in {"statements", "properties"}:
        exprs.append(row.get("message", ""))
    def tokens(value):
        return tuple(re.findall(r"[A-Za-z_]\w*|0[xX][\da-fA-F]+\w*|\d+\w*|==|!=|<=|>=|&&|\|\||\S", value.strip().rstrip(";")))
    expressions = {tokens(expr) for expr in exprs}
    matching = {}
    for binding in bindings:
        if binding["status"] != "bound":
            continue
        link = binding["link"]
        if link["source_line"] != row["source_line"]:
            continue
        expression = tokens(link["source_text"])
        if len(expression) < 3 or expression not in expressions:
            continue
        matching[(link["line"], link["quote"])] = link
    if len(matching) != 1:
        return []
    link, = matching.values()
    grade = link.get("allocated_asil")
    if not grade:
        return []
    ratings = []
    for method in g.via(key, "USES_METHOD"):
        if method.get("criterion") and method["criterion"] != row["kind"]:
            continue
        for edge in g.via(method["end"], "RATED_FOR"):
            if edge["end"] == "ASIL-" + grade:
                ratings.append(dict(requirement_line=link["line"], source_line=row["source_line"], evidence_id=row["id"],
                                    grade=grade, method=g.nodes[method["end"]]["name"], rating=edge["rating"],
                                    standard=edge["standard"], locator=edge["locator"], origin=edge["rating_source"],
                                    source=edge["passage_id"]))
    return ratings


def coverage_step(row, source_line, sites):
    if row["kind"] != "coverage":
        return "reachability"
    match = SIMPLE_ASSERT.fullmatch(source_line) if ("K1-ASSERT",row["source_line"]) in sites else None
    goal = re.fullmatch(r"(?:decision/condition|condition|decision) '(.+)' false", row.get("message", ""))
    if match and goal and set(match.groups()) & set(re.findall(r"[A-Za-z_]\w*",goal[1])):
        return "assertion_coverage"
    return "coverage"


def suggestions(g, evidence, source_lines, hits, bindings, report_text):
    events = [r for r in evidence.get("evidence", []) if isinstance(r, dict)]
    ids = Counter(r["id"] for r in events if isinstance(r.get("id"), str) and r["id"])
    events = [r for r in events if isinstance(r.get("id"), str) and ids[r["id"]] == 1]
    exact = {g.nodes[rule]["name"]: key for key in g.nodes for rule in g.targets(key, "APPLIES_RULE")}
    sites = {(key,p["line"]) for key,records in hits.items() for rec in records
             if rec["channel"] == "source" and rec["status"] == "applicable" for p in rec["anchors"]}
    tests = {Path(r["artifact"]).stem for r in events if r.get("kind") == "test" and r.get("tool") == "klee"
             and isinstance(r.get("artifact"), str) and r["artifact"].endswith(".ktest")}
    replayed = {(r["test"],r.get("message")) for r in events if r.get("test")
                and r.get("kind") == "original_replay" and r.get("tool") == "klee"}
    groups = {}
    skipped = Counter()
    invalid = len(evidence["evidence"]) - len(events)
    if invalid:
        skipped["invalid_or_duplicate_event_id"] = invalid

    def propose(action, row, priority):
        if action in STEPS:
            key, advice = STEPS[action]
        else:
            key = action
            node = g.nodes[key]
            advice = node["text"] if node["kind"] == "ReviewCheck" else node["name"]
        group = groups.setdefault(action, dict(action=action, knowledge=key, guidance=advice,
                                  sources=g.targets(key, "SUPPORTED_BY"), priority=priority, refs=[], method_ratings=[]))
        group["priority"] = min(group["priority"], priority)
        group["refs"].append(dict(tool=row["tool"], line=row["source_line"], id=row["id"]))
        for rating in scoped_method_ratings(g, key, row, bindings):
            if rating not in group["method_ratings"]:
                group["method_ratings"].append(rating)

    for row in events:
        tool, kind = row.get("tool"), row.get("kind")
        if tool not in {"cbmc", "cppcheck", "klee"}:
            continue
        if tool == "klee" and (kind == "environment_error" or row.get("error_type") in KLEE_ENVIRONMENT):
            skipped["analysis_limitation"] += 1
            continue
        if not source_row(row, len(source_lines)):
            skipped["no_source_anchor_or_routine_artifact"] += 1
            continue
        line = row["source_line"]
        if tool == "cppcheck" and kind in {"misra", "diagnostic", "warning"}:
            rule = row.get("rule")
            key = exact.get(rule_key(rule)) if isinstance(rule, str) else None
            step = key or (NATIVE_RULES.get(rule) if isinstance(rule, str) else None)
            if step:
                propose(step, row, 2)
                for repair in g.targets(step, "CONSIDERS_REPAIR"):
                    propose(repair, row, 1)
                continue
        failure = tool == "cbmc" and kind == "properties" and str(row.get("outcome")).upper() == "FAILURE"
        if failure or (tool == "klee" and kind == "error"):
            category = row.get("property_class") if failure else row.get("error_type")
            step = {"division-by-zero":"division", "div":"division", "array bounds":"index",
                    "assertion":"assertion", "assert":"assertion", "unwind":"unwind", "unwinding assertion":"unwind"}.get(category)
            message = row.get("message", "")
            if category == "ptr" and "out of bound" in message.lower() and ("K1-ARRAY",line) in sites:
                step = "index"
            if category == "overflow" and "signed * in " in message and ("K1-PRODUCT",line) in sites:
                for repair in g.targets("K1-PRODUCT", "CONSIDERS_REPAIR"):
                    propose(repair, row, 0)
            if step:
                propose(step, row, 0)
            if step == "unwind":
                continue
            if failure and row.get("trace_locator") and not step:
                propose("trace", row, 1)
            replay_outcome = {"assert":"assertion_observed","div":"undefined_behavior_observed",
                              "ptr":"undefined_behavior_observed","overshift":"undefined_behavior_observed"}.get(category)
            observed = bool(replay_outcome and (row.get("test"),replay_outcome) in replayed)
            if not failure and row.get("test") in tests and not observed:
                propose("replay", row, 1)
            if step or observed or (failure and row.get("trace_locator")):
                propose("regression", row, 1)
            continue
        if tool == "cbmc" and kind in CRITERIA and str(row.get("outcome")).lower() == "failed":
            propose(coverage_step(row,source_lines[line-1],sites), row, 3)
            continue
        skipped["no_curated_follow_up"] += 1
    for group in groups.values():
        sentences = re.split(r"(?<=[.!?])\s+", group["guidance"])
        group["guidance"] = " ".join(s for s in sentences if normalized(s) not in report_text)
        group["status"] = "candidate" if group["guidance"] or group["method_ratings"] else "in_original_report"
    return sorted(groups.values(), key=lambda s:(s["priority"],s["action"])), dict(skipped)


def model_supplement(group, ctx):
    # One locator per tool per procedure. The audit retains the full list.
    refs, seen = [], set()
    rated = {r["evidence_id"] for r in group["method_ratings"]}
    card = next((c for c in ctx["checks"] if c["id"] == group["action"]),None)
    known_lines = {p["line"] for loc in card["locations"] for p in loc["anchors"]} if card else set()
    for ref in sorted(group["refs"], key=lambda ref:(ref["id"] not in rated, ref["line"] in known_lines)):
        if ref["tool"] not in seen:
            refs.append(ref)
            seen.add(ref["tool"])
    row = dict(knowledge=group["knowledge"], refs=refs)
    if card:
        row["see_check"] = group["knowledge"]
    elif group["guidance"]:
        row.update(guidance=group["guidance"], sources=group["sources"])
    present = {(link["line"],link.get("allocated_asil"),m["method"],m["source"])
               for c in ctx["checks"] for loc in c["locations"] for link in loc.get("related_requirements", [])
               for m in link.get("method_ratings", [])}
    reference_ids = {r["id"] for r in refs}
    ratings = [r for r in group["method_ratings"] if r["evidence_id"] in reference_ids and
               (r["requirement_line"],r["grade"],r["method"],r["source"]) not in present]
    if ratings:
        row["method_ratings"] = ratings
    elif (card and all(ref["line"] in known_lines for ref in group["refs"])) or not group["guidance"]:
        return None
    return row


def reserve(groups, budget, ctx, envelope):
    candidates = list(filter(None, (model_supplement(s, ctx) for s in groups if s["status"] == "candidate")))
    return min(budget // 3, max(0, budget - envelope), size({"tool_supplements": candidates})) if candidates else 0


def attach(groups, ctx, budget):
    for group in groups:
        if group["status"] != "candidate":
            continue
        row = model_supplement(group, ctx)
        if not row:
            group["status"] = "already_supplied"
            continue
        rows = ctx.setdefault("tool_supplements", [])
        rows.append(row)
        if size(ctx) > budget:
            rows.pop()
            group["status"] = "budget"
            if not rows:
                del ctx["tool_supplements"]
        else:
            group["status"] = "included"
