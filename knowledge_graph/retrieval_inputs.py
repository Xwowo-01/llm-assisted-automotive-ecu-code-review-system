"""Read frozen input files and derive review questions with source locations."""

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

# Patterns express review concerns shared by many C controllers.
CONCERNS = (
    (r"\bhysteresis\b|chatter|debounc|滞回|去抖", "State transitions and hysteresis",
     "hysteresis state dependent thresholds recovery previous cycle", ("K3", "K4", "K5"),
     "Confirm the initial state, transition boundaries and sequences in both directions."),
    (r"\binvalid\b|\bstale\b|loss of|missing data|timeout|sensor fault|无效|失效|过期", "Input fault and fallback",
     "invalid sensor input validity fault detection fallback safe output", ("K3", "K5", "K6"),
     "Confirm the invalid-input encoding, required fallback and recovery."),
    (r"\bwithin\b.{0,24}\b(?:ms|milliseconds|seconds)\b|\bdeadline\b|时限|毫秒内", "Response deadline",
     "fault response deadline time budget scheduling clock elapsed", ("K3", "K5", "K7"),
     "Confirm the start event, scheduling assumptions and an observable response."),
    (r"\d.*(?:%|°|℃|deg|\bbound\b|\bto\b|\bor higher\b|\bor lower\b)|\bthreshold|阈值|限幅", "Numeric boundary",
     "boundary threshold comparison inclusive equality range limits", ("K1", "K4", "K7"),
     "Confirm encoding and units, then check below, exactly at, and above the boundary."),
)

TOOL_TOPICS = {
    "properties": "CBMC property counterexample assertion bounded verification applicability unwind",
    "coverage": "CBMC MC/DC coverage goals decisions independence short circuit accounting",
    "branches": "CBMC branch coverage goals outcomes model domain",
    "statements": "CBMC statement coverage executable source goals",
    "klee": "KLEE path counts termination solver timeout partial paths test witnesses",
}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def json_file(path):
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return value


def read_run(directory, source_sha, notes, *, plan_schemas=("c-review-plan/2",)):
    if directory is None:
        notes.append("No symbolic analysis directory was supplied.")
        return {}, {}, {}
    data = {}
    for name, schemas in (("analysis", ("c-review-summary/1",)), ("evidence", ("c-review-evidence/1",)),
                          ("plan", plan_schemas)):
        path = directory / f"{name}.json"
        try:
            item = json_file(path)
            if item.get("schema") not in schemas or item.get("source_sha256") != source_sha:
                raise ValueError("schema or source snapshot hash does not match")
            data[name] = item
        except (OSError, ValueError) as exc:
            notes.append(f"{name}.json unavailable for retrieval: {exc}")
    summary, evidence, plan = (data.get(name, {}) for name in ("analysis", "evidence", "plan"))
    if summary and evidence and summary.get("run_id") != evidence.get("run_id"):
        notes.append("analysis.json and evidence.json have different run identifiers.")
        evidence = {}
    if evidence.get("plan_sha256") and plan and sha((directory / "plan.json").read_bytes()) != evidence["plan_sha256"]:
        notes.append("plan.json does not match this run's evidence digest.")
        plan = {}
    return summary, evidence, plan


def source_structure(raw, notes):
    # Reuse the symbolic module's target and headers, without executing the code.
    try:
        from clang.cindex import CursorKind as K, Diagnostic, Index, TranslationUnitLoadError, TypeKind
        from symbolic_reasoning.headless.ast_helpers import assignment, called, ref
        from symbolic_reasoning.headless.entry import integer_constant, op_name
        from symbolic_reasoning.headless.model import HEADERS
        includes = re.findall(rb"(?m)^\s*#\s*(?:include|include_next|import)\b([^\r\n]*)", raw)
        allowed = {h.name.encode() for h in HEADERS.glob("*.h")}
        for include in includes:
            simple = re.match(rb'\s*(?:<([a-z0-9_]+\.h)>|"([a-z0-9_]+\.h)")', include)
            if not simple or (simple[1] or simple[2]) not in allowed:
                notes.append("Source includes an external header; all source text remains available for search.")
                return [], [], []
        virtual_path = HEADERS / "__retrieval_source__.c"
        try:
            tree = Index.create().parse(str(virtual_path), args=["-xc", "-std=c11", "-target",
                "x86_64-linux-gnu", "-nostdinc", "-I" + str(HEADERS)],
                unsaved_files=[(str(virtual_path), raw)])
        except TranslationUnitLoadError as exc:
            raise RuntimeError("Clang could not read the source snapshot") from exc
    except (ImportError, OSError, RuntimeError) as exc:
        notes.append(f"Source structure unavailable; all source text remains available for search: {exc}")
        return [], [], []
    if any(d.severity >= Diagnostic.Error for d in tree.diagnostics):
        notes.append("Clang reported parse errors; structural clues require confirmation.")
    file_nodes = [node for node in tree.cursor.get_children() if node.location.file
                  and Path(node.location.file.name).resolve() == virtual_path]
    persistent = {node.get_usr() for node in file_nodes if node.kind == K.VAR_DECL
                  and not node.type.is_const_qualified()}
    facts = []

    def add(node, description, terms, *domains):
        facts.append(dict(line=node.location.line, description=description, terms=terms, domains=domains))

    for node in file_nodes:
        if node.kind == K.VAR_DECL and node.get_usr() in persistent:
            add(node, f"File-scope object {node.spelling} has static storage duration.",
                "static storage duration file scope linkage initialization", "K1", "K3")

    functions, comparisons = [], []
    for fn in file_nodes:
        if fn.kind != K.FUNCTION_DECL or not fn.is_definition():
            continue
        functions.append(dict(name=fn.spelling, line=fn.location.line, type=fn.type.spelling,
                              line_start=fn.extent.start.line, line_end=fn.extent.end.line))
        thresholds = defaultdict(set)
        compound_conditions = []
        for cursor in fn.walk_preorder():
            if cursor.kind == K.CALL_EXPR and called(cursor) in {"__assert_fail", "__CPROVER_assert"}:
                add(cursor, "An assertion occurs in this function.",
                    "assertions assert NDEBUG runtime invariant", "K1")
            if cursor.kind == K.IF_STMT:
                condition = next(cursor.get_children(), None)
                if condition is not None:
                    refs = [part for part in condition.walk_preorder() if part.kind == K.DECL_REF_EXPR]
                    names = {part.spelling for part in refs}
                    if any(part.type.get_canonical().kind == TypeKind.BOOL for part in refs):
                        add(cursor, "A Boolean value participates in a branch condition.",
                            "boolean branch input validity guard fallback", "K3", "K5")
                    if any(part.kind == K.BINARY_OPERATOR and op_name(part) in {"&&","||"}
                           for part in condition.walk_preorder()):
                        compound_conditions.append((cursor, names))
            if cursor.kind != K.BINARY_OPERATOR:
                continue
            operator = op_name(cursor)
            operands = list(cursor.get_children())
            if assignment(cursor) and ref(operands[0]) in persistent:
                rhs = operands[1]
                if integer_constant(rhs) is not None:
                    add(cursor, "A constant is assigned to a file-scope state object.",
                        "initialization startup first observable output reset state", "K1", "K3")
                else:
                    add(cursor, "The computed value is written to a file-scope state object.",
                        "previous cycle state update order retained state persistence", "K3")
            if operator not in {"<", "<=", ">", ">=", "==", "!="}:
                continue
            names = sorted({n.spelling for n in cursor.walk_preorder() if n.kind == K.DECL_REF_EXPR})
            values = [integer_constant(n) for n in operands]
            comparisons.append({"line": cursor.location.line, "function": fn.spelling, "operator": operator,
                "integer_operands": values, "identifiers": names,
                "text": raw[cursor.extent.start.offset:cursor.extent.end.offset].decode("utf8", errors="replace")})
            if operator in {"<", "<=", ">", ">="}:
                constants = {value for value in values if value is not None}
                for name in names:
                    thresholds[name].update(constants)
                if names and constants:
                    rendered = ", ".join(str(value) for value in sorted(constants))
                    add(cursor, f"An ordered comparison uses operator {operator} and integer value {rendered}.",
                        "numeric boundaries boundary value threshold equality adjacent test", "K4", "K7")
        for condition, names in compound_conditions:
            if len(names) > 1 and any(len(thresholds[name]) > 1 for name in names):
                add(condition, "A compound decision links a variable with multiple thresholds to another value.",
                    "state dependent thresholds hysteresis transition previous state", "K3", "K4", "K5")
    return functions, comparisons, facts


def source_focuses(text, functions, facts):
    """Send the entire text, plus bounded local spans for separately ranked evidence."""
    lines = text.splitlines(keepends=True)
    if not lines:
        return []

    def focus(name, start, end, raw_query=False):
        found = [f for f in facts if start <= f["line"] <= end] if not raw_query else []
        return dict(kind="source", focus=name, query="".join(lines[start-1:end]),
                    source_span={"line_start":start, "line_end":end},
                    source_facts=found,
                    domains=sorted({d for f in found for d in f["domains"]}),
                    source_lines=sorted({f["line"] for f in found}),
                    expected=[], evidence=[], questions=[])

    result = [focus("Whole source", 1, len(lines), raw_query=True)]
    spans = []
    cursor = 1
    for fn in sorted(functions, key=lambda f: f.get("line_start", 0)):
        start, end = fn.get("line_start"), fn.get("line_end")
        if start is None or end is None or not (cursor <= start <= end <= len(lines)):
            continue
        spans.append(("File scope", cursor, start-1))
        spans.append((f"Function {fn['name']}", start, end))
        cursor = end+1
    spans.append(("File scope" if cursor > 1 else "Source segment", cursor, len(lines)))
    for name, start, end in spans:
        for lo in range(start, end+1, 80):
            hi = min(lo+79, end)
            local = focus(name, lo, hi)
            if local["query"].strip() and ((lo, hi) != (1, len(lines)) or local["source_facts"]):
                result.append(local)
    return result


def requirements(text):
    """Retain source paragraphs and individual list/table lines with original locations."""
    result, buf = [], []
    section = ""
    for number, raw in enumerate([*text.splitlines(), ""], 1):
        line = raw.strip()
        heading = re.match(r"^#{1,6}\s+(.+)$", line)
        item = re.match(r"^(?:[-*•]\s+|\d+[.)]\s+|\|)", line)
        if (not line or heading or item) and buf:
            result.append((section, buf[0][0], buf[-1][0], " ".join(t for _, t in buf)))
            buf.clear()
        if heading:
            section = heading[1]
        elif item and not re.fullmatch(r"[\s\-:|]+", line):
            result.append((section, number, number, line.removeprefix(item[0]) if not line.startswith("|") else line))
        elif line and not item:
            buf.append((number, line))
    return [dict(section=s, line_start=a, line_end=b, text=t) for s,a,b,t in result]


def rule_key(value):
    match = re.fullmatch(r"misra-c(20\d\d)-(?:(dir(?:ective)?|rule)[-:])?(\d+(?:\.\d+)+)", value, re.I)
    if match:
        edition, directive, number = match.groups()
        return f"MISRA-C:{edition}:{'Directive' if directive and directive.lower().startswith('dir') else 'Rule'}:{number}"
    if re.fullmatch(r"MISRA-C:20\d\d:(?:Rule|Directive):\d+(?:\.\d+)+", value, re.I):
        family, edition, kind, number = value.split(":")
        return f"{family.upper()}:{edition}:{kind.title()}:{number}"
    return None


def observation_focus(summary, evidence):
    groups = defaultdict(list)
    source_events = evidence.get("evidence", []) or summary.get("evidence_excerpt", [])
    for event in source_events:
        tool, kind = event.get("tool"), event.get("kind", "")
        outcome = str(event.get("outcome", "")).lower()
        if tool == "cppcheck" and event.get("source_line"):
            groups[("static", event.get("rule") or event.get("message", "diagnostic"))].append(event)
        elif tool == "cbmc" and kind in TOOL_TOPICS and outcome in {"failure","failed","unknown","unreferenced_static"}:
            if event.get("goal_origin") != "driver" and event.get("source_line"):
                label = event.get("property_class") or outcome if kind == "properties" else outcome
                groups[(kind, label)].append(event)
        elif tool == "klee" and kind in {"error","warning","environment_error","model_status"}:
            groups[("klee", event.get("error_type") or kind)].append(event)
    handled = {event.get("id") for events in groups.values() for event in events}
    for goal in summary.get("uncovered_source_goals", []):
        if goal.get("evidence_ref") not in handled:
            kind = "coverage" if goal["criterion"] == "mcdc" else goal["criterion"]
            groups[(kind, goal["outcome"])].append(dict(id=goal["evidence_ref"], tool="cbmc",
                 source_line=goal["line"], message=goal["goal"], outcome=goal["outcome"]))
    for tool, state in summary.get("tools", {}).items():
        if state != "completed":
            reason = evidence.get("tools", {}).get(tool, {}).get("reason", state)
            groups[("status", tool)].append(dict(tool=tool, outcome=state, message=reason))
    if evidence.get("tools", {}).get("klee", {}).get("samples") or summary.get("klee_statistics"):
        groups[("klee", "test witnesses")].append(dict(tool="klee", kind="run_summary",
             statistics=summary.get("klee_statistics"), translation=summary.get("path_translation")))
    for (kind, identifier), events in sorted(groups.items()):
        exact = rule_key(identifier) if kind == "static" else None
        terms = TOOL_TOPICS.get(kind, "")
        if kind == "status":
            terms = TOOL_TOPICS.get(identifier, f"{identifier} tool execution status evidence")
        if kind == "static" and exact is None:
            terms = "Cppcheck diagnostic " + identifier
        yield dict(kind=kind, focus=f"{kind}: {identifier}", query=f"{terms} {identifier}".strip(),
                   domains=["K8"] if kind != "static" else ["K1","K2","K8"],
                   required_rule=exact, evidence=events,
                   source_lines=sorted({e["source_line"] for e in events if e.get("source_line")}),
                   expected=[], questions=[])


def load_case(request, base):
    path = (base / request["source"]).resolve(strict=True)
    if path.suffix.lower() != ".c":
        raise ValueError("source must refer to a C file")
    raw = path.read_bytes()
    source_text = raw.decode("utf-8-sig")
    notes = []
    run = (base / request["run_dir"]).resolve() if request.get("run_dir") else None
    summary, evidence, plan = read_run(run, sha(raw), notes)
    functions, comparisons, source_facts = source_structure(raw, notes)
    if not functions:
        functions = plan.get("functions", [])
    source_lines = source_text.splitlines()
    expected, foci, module_asils = [], [], []
    description = (base / request["description"]).resolve() if request.get("description") else None
    if description:
        document = description.read_text(encoding="utf-8-sig")
        expected = requirements(document)
        for entry in expected:
            entry["path"] = str(description)
            grades = sorted(set(re.findall(r"\bASIL[\s-]+([ABCD])\b", entry["text"], re.I)))
            grade_heading = bool(re.search(r"safety level|^\s*asil\b", entry["section"], re.I))
            if grades and grade_heading:
                module_asils.extend(dict(grade=g.upper(), line=entry["line_start"]) for g in grades)
                continue
            # Prose is retained verbatim. An inline ASIL tag on a requirement has local scope.
            findings = [row for row in CONCERNS if re.search(row[0], entry["text"], re.I)]
            title = " / ".join(row[1] for row in findings) or "Documented behavior"
            domains = sorted({d for row in findings for d in row[3]}) or ["K3","K4","K5","K6"]
            is_heading = entry["line_start"] == 1 and len(entry["text"].split()) <= 8 and not re.search(
                r"shall|must|[.!?]$", entry["text"], re.I)
            foci.append(dict(kind="overview" if is_heading else "requirement",
                focus="Functional scope" if is_heading else title, query=" ".join(
                [entry["text"], *(r[2] for r in findings)]), domains=domains, expected=[entry],
                source_lines=[], evidence=[], questions=[r[3] for r in findings],
                asil=grades[0].upper() if len(grades)==1 and re.search(r"\bshall\b|\bmust\b",entry["text"],re.I) else None))
    else:
        notes.append("No function description was supplied; behavior requirements may be missing.")
    if module_asils:
        notes.append("Module-level ASIL evidence is retained without assigning it to individual requirements.")
    foci.extend(observation_focus(summary,evidence))
    foci.extend(source_focuses(source_text, functions, source_facts))
    scope = {k: summary.get(k) for k in ("status","entry","step_calls","tools","cbmc_tasks","klee_statistics",
             "path_translation","klee_input_precision","klee_stop_reasons") if k in summary}
    scope.update({key: plan[key] for key in ("budget","target","selection") if key in plan})
    if evidence and not summary:
        tool_data = evidence.get("tools", {})
        scope.update(status=evidence.get("status"),
                     tools={tool:data.get("status") for tool,data in tool_data.items()},
                     cbmc_tasks=tool_data.get("cbmc", {}).get("tasks"),
                     klee_statistics=tool_data.get("klee", {}).get("statistics"))
    samples = evidence.get("tools", {}).get("klee", {}).get("samples", [])
    test_refs = {}
    for event in evidence.get("evidence", []):
        if event.get("tool") == "klee" and event.get("kind") == "test" and event.get("artifact"):
            test_refs[Path(event["artifact"]).stem] = event
    return dict(case_id=request["case_id"], source=str(path), source_sha256=sha(raw),
                description=str(description) if description else None, run_dir=str(run) if run else None,
                run_id=summary.get("run_id") or evidence.get("run_id"), notes=notes,
                functions=functions, comparisons=comparisons, module_asil=module_asils,
                scope=scope, lines=source_lines, foci=foci, samples=samples, test_refs=test_refs)
