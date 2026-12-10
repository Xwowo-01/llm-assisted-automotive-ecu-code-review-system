"""Headless retrieval over the curated graph. Cases use the v0.2 path-only manifest."""
import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict, deque
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from knowledge_graph.batch_retrieve import save, save_json
from knowledge_graph.retrieval_inputs import sha
from . import evidence_links
from .graph import HERE, RELEASE, build
from .recognize import Focus, Lexicon, lexical_fallback, source_foci
from .document_links import BOUND, bind_documents, statements

GRADE = re.compile(r"\bASIL[\s-]+([ABCD])\b", re.I)
ALLOCATION = re.compile(r"(?:\[\s*ASIL[\s-]+[ABCD]\s*\]|\ballocated\s+(?:to\s+)?ASIL[\s-]+[ABCD]\b)", re.I)


def document_foci(text, lex):
    result = []
    for i,(start,end,sentence) in enumerate(statements(text),1):
        f = Focus("document",f"document L{start}-{end} ({i})")
        f.statement = sentence,start,end
        for key in lex.match(sentence):
            f.add(key,start,sentence)
        if re.search(r"\d",sentence) and BOUND.search(sentence):
            f.add("document-limit",start,sentence)
        if {"lex/heat","lex/cool"} <= f.hits.keys() and re.search(
                r"\b(simultaneous\w*|arbitrat\w*|priority|precedence|competing|shared|at the same time)\b",sentence,re.I):
            f.add("joint-demand",start,sentence)
        grades = set(x.upper() for x in GRADE.findall(sentence))
        if len(grades)==1 and ALLOCATION.search(sentence) and re.search(r"\b(shall|must)\b",sentence,re.I):
            if not re.search(r"\b(not allocated|unallocated|assum\w*|hypothetical|candidate|proposed|example|if allocated)\b",sentence,re.I):
                f.grade = grades.pop()
                f.add("assigned-grade",start,sentence)
        result.append(f)
    return result


def expand(g, focus):
    hits = dict(focus.hits)
    proofs = defaultdict(list)
    for key,points in focus.hits.items():
        for term in g.targets(key,"IDENTIFIES"):
            hits[term] = [*hits.get(term,[]),*points]
            proofs[term].append([key,"IDENTIFIES",term])
    return hits,proofs


def candidates(g, foci, lex):
    result, audit = {}, []
    expanded = [(f,*expand(g,f)) for f in foci]
    for focus,hits,proofs in expanded:
        if focus.channel=="document" and not hits:
            continue
        matched = {}
        for key,node in g.nodes.items():
            if node["kind"] != "ReviewCheck":
                continue
            groups = defaultdict(list)
            for edge in g.via(key,"REQUIRES"):
                if edge["channel"]==("source" if focus.channel=="source-lexical" else focus.channel):
                    groups[edge["group"]].append(edge["end"])
            if not groups:
                continue
            winning = [req for req in groups.values() if all(x in hits for x in req)]
            blocked = set(g.targets(key,"EXCLUDES")) & hits.keys()
            record = dict(check=key,scope=focus.name,channel=focus.channel,
                          groups=[dict(requires=req,missing=[x for x in req if x not in hits]) for req in groups.values()])
            if blocked or not winning:
                record["status"] = "excluded" if blocked else "conditions_unconfirmed"
                audit.append(record)
                continue
            needed = sorted({x for req in winning for x in req},
                            key=lambda x:(g.nodes[x]["kind"]=="Term",x))
            points = []
            for x in needed:
                for point in hits[x]:
                    if (point not in points and not (g.nodes[x]["kind"]=="Term" and any(
                            p["line"]==point["line"] and point["text"] in p["text"] for p in points))):
                        points.append(point)
            status = "applicable"
            if focus.channel == "source-lexical":
                status = "lexical_candidate"
            elif focus.channel == "source" and all(g.nodes[x]["kind"] == "Term" and
                    all(g.nodes[p[0]].get("mode") == "lexical" for p in proofs[x]) for x in needed):
                # A domain name alone establishes a topic. For term-only gates also
                # require the requested operands to take part in one expression.
                joint = [point for terms,point in focus.joint_terms for req in winning
                         if len(req)>1 and {"lex/"+term for term in req} <= terms]
                if joint:
                    points = [*joint,*points]
                else:
                    status = "lexical_candidate"
            record.update(status=status,matched=needed,anchors=points,
                          recognition=[p for x in needed for p in proofs[x]],
                          grade=focus.grade,document_links=[],dependencies=[])
            for topic in g.targets(key,"ABOUT"):
                for dep in g.via(topic,"DEPENDS_ON"):
                    for path in proofs[dep["end"]]:
                        detector=path[0]
                        if g.nodes[detector].get("mode")=="detector":
                            record["dependencies"].append(dict(term=dep["end"],basis=dep["passage_id"],
                                  route=[topic,"DEPENDS_ON",dep["end"]],anchors=focus.hits[detector]))
            matched[key]=record
            audit.append(record)
        # Suppress generic numeric advice only at comparisons covered by a specific procedure.
        for key,r in matched.items():
            if r["status"] != "applicable":
                continue
            broader = list(g.targets(key, "REFINES"))
            seen = {key}
            while broader:
                generic = broader.pop()
                if generic in seen:
                    continue
                seen.add(generic)
                broader.extend(g.targets(generic, "REFINES"))
                if generic not in matched or focus.channel!="source":
                    continue
                other = matched[generic]
                def covers(specific, point):
                    if "start_byte" in point and "start_byte" in specific:
                        return specific["start_byte"] <= point["start_byte"] and point["end_byte"] <= specific["end_byte"]
                    return specific == point
                uncovered = [p for p in other["anchors"] if not any(covers(s, p) for s in r["anchors"])]
                if uncovered:
                    other["anchors"] = uncovered
                else:
                    other.update(status="covered_by_specific_check",specific=key)
        for key,r in matched.items():
            if r["status"] not in {"applicable","lexical_candidate"}:
                continue
            result.setdefault(key,[]).append(r)
    return result,audit


def model_card(g, key, records, *, brief=False):
    n = g.nodes[key]
    observed={p.get("kind") for r in records for p in r["anchors"]}
    methods=[e["end"] for e in g.via(key,"USES_METHOD") if not e.get("criterion") or e["criterion"] in observed]
    locs = []
    channels = set()
    for r in records:
        if brief and r["channel"] in channels:
            continue
        channels.add(r["channel"])
        # Full anchors and complete paths are available in the audit.
        examples = [{k:v for k,v in p.items() if k not in {"start_byte","end_byte"}}
                    for p in r["anchors"][:2 if brief else 4]]
        loc = dict(channel=r["channel"],scope=r["scope"],anchors=examples)
        if r["dependencies"]:
            loc["dependencies"]=[dict(term=d["term"],basis=d["basis"],anchor=d["anchors"][0]) for d in r["dependencies"]]
        if r["status"]=="lexical_candidate":
            loc["qualification"]="Identifier-only lead. The available source does not establish the behavior required for this procedure."
        if r["document_links"]:
            loc["related_requirements"] = list(r["document_links"])
        if r["grade"]:
            loc["method_ratings"] = [dict(method=g.nodes[m]["name"],grade=r["grade"],rating=e["rating"],
                      source=e["passage_id"]) for m in g.targets(key,"USES_METHOD")
                      for e in g.via(m,"RATED_FOR") if e["end"]=="ASIL-"+r["grade"]]
        locs.append(loc)
    return dict(id=key,title=n["name"],advice=n["text"],locations=locs,
                methods=[g.nodes[x]["name"] for x in methods],
                possible_risks=[g.nodes[x]["name"] for x in g.targets(key,"CHECKS_FOR")],
                needs=[g.nodes[x]["name"] for x in g.targets(key,"NEEDS_EVIDENCE")],
                sources=g.targets(key,"SUPPORTED_BY"),rules=[g.nodes[x]["name"] for x in g.targets(key,"APPLIES_RULE")])


def compact(value):
    return json.dumps(value,ensure_ascii=False,separators=(",",":"))


def assemble(g, all_hits, budget):
    lanes = defaultdict(deque)
    def ranking(key):
        r = all_hits[key]
        # Prefer anchors in an AST/actual observation over a lone lexical match.
        strong = max(sum(g.nodes[x]["kind"] in {"RecognitionPattern","Rule"} for x in s["matched"]) for s in r)
        specificity = max(len(s["matched"]) for s in r)
        return -strong,-specificity,-bool(g.via(key,"REFINES")),key
    for key in sorted(all_hits,key=ranking):
        domain = key.split("-")[0]
        lane = {"K1":"C semantics","K2":"coding rules","K7":"assurance","K8":"verification"}.get(domain,"control")
        lanes[lane].append(key)
    ctx = dict(release=RELEASE,usage="Review procedures and anchored observations. Confirm each project expectation before issuing a finding.",checks=[])
    if len(compact(ctx).encode()) > budget:
        raise ValueError("Context byte budget too small for the envelope")
    omitted = []
    while any(lanes.values()):
        for lane in ("control","C semantics","coding rules","assurance","verification"):
            if not lanes[lane]:
                continue
            key = lanes[lane].popleft()
            ctx["checks"].append(model_card(g,key,all_hits[key],brief=True))
            if len(compact(ctx).encode("utf8")) > budget:
                ctx["checks"].pop()
                omitted.append(key)
    for i,small in enumerate(ctx["checks"]):
        ctx["checks"][i]=model_card(g,small["id"],all_hits[small["id"]])
        if len(compact(ctx).encode("utf8")) > budget:
            ctx["checks"][i]=small
    return ctx,omitted


def add_document_context(g, ctx, hits, bindings, budget):
    """Fill remaining space after source/tool selection; retain every binding in the audit."""
    from copy import deepcopy
    seen=set()
    for binding in bindings:
        if "link" not in binding:
            continue
        key, scope, link = binding["check"],binding["scope"],binding["link"]
        identity=(key,scope,link["quote"],link.get("allocated_asil"))
        if identity in seen:
            binding["status"]="duplicate"
            continue
        seen.add(identity)
        trial = deepcopy(ctx)
        if key is None:
            trial.setdefault("project_questions",[]).append(dict(scope=scope,**link))
        else:
            rows = hits.setdefault(key,[])
            rec = next((r for r in rows if r["status"]=="applicable" and r["scope"]==scope and r["channel"]=="source"),None)
            if rec is None:
                rec=dict(status="applicable",scope=scope,channel="source",grade=None,dependencies=[],matched=[],
                         anchors=[dict(line=link["source_line"],text=link["source_text"])],document_links=[])
                rows.append(rec)
            rec["document_links"].append(link)
            card = next((c for c in trial["checks"] if c["id"]==key),None)
            loc = next((l for l in card["locations"] if l["channel"]=="source" and l["scope"]==scope),None) if card else None
            if loc is None:
                addition = model_card(g,key,[dict(rec,document_links=[link])],brief=True)
                if card is None:
                    trial["checks"].append(addition)
                else:
                    card["locations"].extend(addition["locations"])
            else:
                loc.setdefault("related_requirements",[]).append(link)
        binding["in_context"] = len(compact(trial).encode("utf8"))<=budget
        if binding["in_context"]:
            ctx=trial
    return ctx


def review(g,lex,source,description=None,run=None,budget=12000,*,source_encoding="utf-8-sig"):
    if source.suffix.lower()!=".c":
        raise ValueError("Expected one .c source")
    raw = source.read_bytes()
    source_text = raw.decode(source_encoding)
    notes = []
    foci = source_foci(source_text.encode("utf-8"),lex,notes,document_supplied=description is not None)
    source_status = "ast" if foci else "lexical_fallback" if notes else "no_function_definition"
    if not foci and notes:
        foci.extend(lexical_fallback(source_text,lex))
    doc = description.read_bytes() if description else None
    docs = document_foci(doc.decode("utf-8-sig"),lex) if doc is not None else []
    foci.extend(docs)
    hits,decisions = candidates(g,foci,lex)
    bindings = bind_documents(g,lex,docs,{f.name:f for f in foci if f.channel=="source"},hits)
    for d in decisions:
        if d["channel"]=="document" and d["status"]=="applicable":
            d["status"]="document_candidate"
    hits = {k:[r for r in rows if r["channel"]!="document"] for k,rows in hits.items()}
    hits = {k:rows for k,rows in hits.items() if rows}
    confirmed = {k:[r for r in rows if r["status"]=="applicable"] for k,rows in hits.items()}
    evidence, original, report_text = evidence_links.read_evidence(run,raw,notes) if run else ({},None,"")
    supplements, skipped = evidence_links.suggestions(g,evidence,source_text.splitlines(),hits,bindings,report_text) if evidence else ([],{})
    eligible = {k:rows for k,rows in confirmed.items() if rows}
    ctx,omitted = assemble(g,eligible,budget)
    envelope = len(compact(dict(ctx,checks=[])).encode())
    reserve = evidence_links.reserve(supplements,budget,ctx,envelope)
    if len(compact(ctx).encode()) > budget-reserve:
        ctx,omitted = assemble(g,eligible,budget-reserve)
    ctx = add_document_context(g,ctx,hits,bindings,budget-reserve)
    evidence_links.attach(supplements,ctx,budget)
    included={c["id"] for c in ctx["checks"]}
    omitted=list(dict.fromkeys(k for k in [*omitted,*(b["check"] for b in bindings if b.get("check"))] if k not in included))
    paths = {}
    for key in sorted(set(hits) | {s["knowledge"] for s in supplements}):
        outgoing = list(g.edges[key])
        ends = {e["end"] for e in outgoing}
        for end in sorted(ends):
            outgoing.extend(e for e in g.edges.get(end,[]) if e["type"] in
                            {"PART_OF","RATED_FOR","DEPENDS_ON","VERIFIED_BY","MAY_LEAD_TO","SUPPORTED_BY"})
        for record in sorted({e["end"] for e in outgoing if e["type"]=="PART_OF"}):
            outgoing.extend(g.via(record,"CITES"))
        for tool in ("cppcheck","cbmc","klee"):
            outgoing.extend(e for e in g.via(tool,"PRODUCES") if e["end"] in g.targets(key,"INTERPRETS"))
        paths[key]=outgoing
    audit = dict(release=RELEASE,source=str(source),source_sha256=sha(raw),source_status=source_status,
                 source_encoding=source_encoding,description=str(description) if description else None,
                 description_sha256=sha(doc) if doc is not None else None,run_id=evidence.get("run_id"),notes=notes,
                 signals=[dict(channel=f.channel,scope=f.name,hits=f.hits) for f in foci],
                 withheld_numeric=[dict(scope=f.name,**row) for f in foci for row in f.withheld],
                 decisions=decisions,knowledge_paths=paths,
                 document_review=bindings,
                 applicable=sorted(k for k,r in hits.items() if any(x["status"]=="applicable" for x in r)),
                 lexical_candidates=sorted(k for k,r in hits.items() if all(x["status"]=="lexical_candidate" for x in r)),
                 omitted_by_budget=omitted,
                 full_cards={k:model_card(g,k,rows) for k,rows in hits.items()},
                 context_bytes=len(compact(ctx).encode("utf8")),context_byte_budget=budget)
    if run:
        audit["tool_review"]=dict(original_report=original, suggestions=supplements, skipped=skipped,
                                  archive=str(run.resolve()), evidence_stream="evidence.json" if evidence else None)
    return ctx,audit


def report(ctx,audit):
    lines = ["# Curated graph retrieval", "", f"Source: {audit['source']}", "",
             f"Source processing: {audit['source_status']}","",
             f"{len(audit['applicable'])} applicable procedures; {len(audit['lexical_candidates'])} identifier-only leads; {len(ctx['checks'])} in the model context; "
             f"{audit['context_bytes']} UTF-8 bytes.", "", *audit["notes"]]
    if audit["description"]:
        sent=sum(b.get("in_context",False) for b in audit["document_review"])
        lines.extend([f"Project description: {audit['description']}",f"Project statements in context: {sent}.",""])
    for card in ctx["checks"]:
        lines.extend(["",f"## {card['id']} — {card['title']}","",card["advice"],""])
        for loc in card["locations"]:
            lines.append(f"- {loc['channel']} · {loc['scope']}")
            if loc.get("qualification"):
                lines.append("  - "+loc["qualification"])
            for point in loc["anchors"]:
                lines.append(f"  - L{point['line'] or '—'} · {point.get('text') or point.get('event_id')} {point.get('detail','')}")
            for dep in loc.get("dependencies",[]):
                point=dep["anchor"]
                lines.append(f"  - Dependency · {dep['term']} · L{point['line']} · {point['text']}. {point.get('detail','')} ({dep['basis']})")
            for link in loc.get("related_requirements",[]):
                lines.append(f"  - Project L{link['line']}–{link['line_end']} · {link['quote']}")
                lines.append(f"  - Compare at source L{link['source_line']} · {link['source_text']}. {link['question']}")
                for rating in link.get("method_ratings",[]):
                    lines.append(f"  - Allocated ASIL {link['allocated_asil']} · {rating['method']} {rating['rating']} ({rating['source']})")
            for entry in loc.get("method_ratings",[]):
                lines.append(f"  - {entry['method']} · ASIL {entry['grade']} · {entry['rating']} · {entry['source']}")
        lines.extend(["","Review methods: "+", ".join(card["methods"]),
                      "", "Evidence to obtain: "+", ".join(card["needs"]),"","Basis: "+", ".join(card["sources"])])
    for link in ctx.get("project_questions",[]):
        lines.extend(["","## Project requirement to locate","",f"Project L{link['line']}–{link['line_end']} · {link['quote']}",
                      f"Source · {link['scope']} L{link['source_line']} · {link['source_text']}",link["question"]])
    if "tool_review" in audit:
        lines.extend(["","## Additional knowledge for the symbolic report",""])
        original=audit["tool_review"]["original_report"]
        lines.append("Separate original report: "+original["path"] if original else "Original English report unavailable.")
        if not ctx.get("tool_supplements"):
            lines.append("No additional tool guidance selected within this context.")
        for row in ctx.get("tool_supplements",[]):
            lines.extend(["",row.get("guidance") or (f"See the procedure in {row['see_check']} above."
                          if "see_check" in row else "Method selection for the allocated requirement."),
                          "Evidence: "+", ".join(f"{r['tool']} L{r['line']} ({r['id']})" for r in row["refs"])])
            if row.get("sources"):
                lines.append("Basis: "+", ".join(row["sources"]))
            for r in row.get("method_ratings",[]):
                lines.append(f"- Project L{r['requirement_line']}, source L{r['source_line']}: ASIL {r['grade']}, "
                             f"{r['method']} {r['rating']} ({r['standard']}, {r['locator']}, {r['origin']}, {r['source']}).")
    if audit["omitted_by_budget"]:
        lines.extend(["","Procedures retained only in the audit: "+", ".join(audit["omitted_by_budget"])])
    return "\n".join(lines)+"\n"


def case_inputs(path, *, paired_txt=False):
    """Yield stable IDs for directory input; preserve JSONL line numbers and errors."""
    if not path.is_dir():
        if paired_txt:
            raise ValueError("--paired-txt applies to a directory; JSONL cases accept an explicit description path")
        for line,raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(),1):
            if raw.strip():
                yield line,raw
        return

    def fail(exc):
        raise exc

    paths=[]
    for root,dirs,files in os.walk(path,onerror=fail):
        for filename in files:
            if Path(filename).suffix.lower()==".c":
                paths.append((Path(root)/filename).relative_to(path).as_posix())
    for line,rel in enumerate(sorted(paths),1):
        stem=re.sub(r"[^A-Za-z0-9_-]+","_",Path(rel).stem).strip("_")[:55] or "source"
        key=f"{stem}_{sha(rel.encode('utf8'))[:16]}"
        case=dict(case_id=key,source=rel)
        if paired_txt:
            description=Path(rel).with_suffix(".txt")
            if (path/description).is_file():
                case["description"]=description.as_posix()
        yield line,compact(case)


def profile(g):
    ordered_edges=[e for start in sorted(g.edges) for e in g.edges[start]]
    graph_bytes=json.dumps([g.nodes,ordered_edges],sort_keys=True,separators=(",",":")).encode("utf8")
    headless=HERE.parents[1]/"symbolic_reasoning"/"headless"
    files=[Path(__file__),HERE/"recognize.py",HERE/"source_patterns.py",HERE/"numeric_evidence.py",HERE/"document_links.py",HERE/"evidence_links.py",HERE/"graph.py",HERE/"source_filesystem.json",
           HERE.parent/"retrieval_inputs.py",headless/"entry.py",headless/"ast_helpers.py",
           headless/"model.py",*sorted((headless/"headers").glob("*.h"))]
    signatures={p.relative_to(HERE.parents[1]).as_posix():sha(p.read_bytes()) for p in files}
    try:
        clang_version=version("libclang")
    except PackageNotFoundError:
        clang_version=None
    return dict(graph_sha256=sha(graph_bytes),retriever_sha256=sha(compact(signatures).encode()),
                python=sys.version.split()[0],libclang_package=clang_version)


def batch(manifest,out,budget,*,source_encoding="utf-8-sig",paired_txt=False):
    manifest=manifest.resolve(strict=True)
    base=manifest if manifest.is_dir() else manifest.parent
    inputs=list(case_inputs(manifest,paired_txt=paired_txt))
    if not inputs:
        raise ValueError("No C files in the directory or no cases in the manifest")
    g=build()
    lex=Lexicon(g)
    out.mkdir(parents=True,exist_ok=True)
    cases=[]
    seen=set()
    case_hashes=defaultdict(list)
    for line,txt in inputs:
        identity=dict(line=line)
        try:
            row=json.loads(txt)
            if not isinstance(row,dict) or set(row)-{"case_id","source","description","run_dir"}:
                raise ValueError("Expected path-only case object")
            key=row["case_id"]
            identity.update(case_id=key,source=row.get("source"))
            if row.get("description") is not None:
                identity["description"]=row["description"]
            if not isinstance(key,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}",key) or key.lower() in seen:
                raise ValueError("Invalid or repeated case ID")
            seen.add(key.lower())
            def path(field):
                value=row.get(field)
                if value is not None and (not isinstance(value,str) or not value):
                    raise ValueError(f"Invalid {field} path")
                return (base/value).resolve() if value else None
            if not row.get("source"):
                raise ValueError("Missing source path")
            ctx,audit=review(g,lex,path("source"),path("description"),path("run_dir"),budget,
                             source_encoding=source_encoding)
            dest=out/f"{line:03d}_{key}"
            tool_review=audit.get("tool_review")
            delivery={}
            if tool_review:
                if dest.resolve()==path("run_dir"):
                    raise ValueError("Retrieval output would overwrite the symbolic report")
                original=tool_review["original_report"]
                files=[dict(role="source",path=audit["source"],sha256=audit["source_sha256"])]
                if audit["description"]:
                    files.append(dict(role="description",path=audit["description"],sha256=audit["description_sha256"]))
                if original:
                    files.append(dict(role="symbolic_report",**original))
                files.append(dict(role="graph_context",path=str((dest/"review_context.json").resolve()),
                                  sha256=sha(compact(ctx).encode("utf8"))))
                delivery=dict(llm_inputs=files,original_report_available=bool(original),
                              tool_supplements=len(ctx.get("tool_supplements",[])),
                              tool_budget_omissions=sum(s["status"]=="budget" for s in tool_review["suggestions"]))
            dest.mkdir(exist_ok=True)
            save_json(dest/"audit.json",audit)
            save(dest/"report.md",report(ctx,audit))
            save(dest/"review_context.json",compact(ctx))
            outcome=("matched" if audit["applicable"] or (tool_review and any(
                     s["status"] in {"included","budget"} for s in tool_review["suggestions"])) else
                     "project_question" if any(b["status"]=="interface_question" for b in audit["document_review"]) else
                     "lexical_leads_only" if audit["lexical_candidates"] else "no_match")
            case_hashes[audit["source_sha256"]].append(key)
            cases.append(dict(**identity,source_status=audit["source_status"],retrieval_status=outcome,
                              source_sha256=audit["source_sha256"],omitted_by_budget=len(audit["omitted_by_budget"]),
                              applicable=len(audit["applicable"]),lexical_candidates=len(audit["lexical_candidates"]),in_context=len(ctx["checks"]),
                              document_links=sum(b.get("in_context",False) for b in audit["document_review"]),
                              document_budget_omissions=sum(b.get("in_context") is False for b in audit["document_review"]),
                              notes=audit["notes"],folder=dest.name,**delivery))
        except Exception as exc:
            # An input or analysis failure belongs to this case. Keep interrupts
            # and batch-wide setup/output failures visible to the caller.
            cases.append(dict(**identity,retrieval_status="error",error_type=type(exc).__name__,error=str(exc)))
    summary=dict(total=len(cases),retrieval_status=Counter(r["retrieval_status"] for r in cases),
                 source_status=Counter(r["source_status"] for r in cases if "source_status" in r),
                 budget_limited_cases=sum(bool(r.get("omitted_by_budget")) for r in cases),
                 document_budget_limited_cases=sum(bool(r.get("document_budget_omissions")) for r in cases),
                 distinct_successful_sources=len(case_hashes),
                 identical_sources={h:ids for h,ids in case_hashes.items() if len(ids)>1})
    save_json(out/"batch.json",dict(release=RELEASE,profile=profile(g),input=str(manifest),
              input_mode="paired_directory" if paired_txt else "source_directory" if manifest.is_dir() else "manifest",
              context_byte_budget=budget,source_encoding=source_encoding,summary=summary,cases=cases))
    return cases


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest",type=Path,help="Directory of .c files (recursive) or path-only JSONL manifest")
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--context-bytes",type=int,default=12000)
    parser.add_argument("--paired-txt",action="store_true",help="For a source directory, include each adjacent same-stem .txt if present")
    parser.add_argument("--source-encoding",choices=("utf-8-sig","gb18030"),default="utf-8-sig",
                        help="Strict source decoding; gb18030 also reads GBK. Documents remain UTF-8.")
    args=parser.parse_args()
    try:
        results=batch(args.manifest,args.out,args.context_bytes,source_encoding=args.source_encoding,paired_txt=args.paired_txt)
    except (OSError,ValueError) as exc:
        parser.exit(1,f"Batch input or setup error: {exc}\n")
    print(json.dumps(results,indent=2))
    raise SystemExit(int(any("error" in r for r in results)))

