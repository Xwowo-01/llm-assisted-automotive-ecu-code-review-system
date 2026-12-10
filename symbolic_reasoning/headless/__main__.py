"""Command-line interface. All persistent paths in evidence are run-relative."""
import argparse
from collections import Counter
import csv
import hashlib
from datetime import datetime, timezone
from importlib.metadata import version
import json
from pathlib import Path
import shutil
import sys
import time
from uuid import uuid4

from . import backends
from .translation_batch import translate_samples
from .reports import diagnostic_message, report_variables, write_reports
from .harness import DEFAULT_DECIMAL_PLACES, DEFAULT_KLEE_SOLVER_SECONDS, MAX_DECIMAL_PLACES, MAX_STEP_CALLS, generate, precision_scope, validate
from .klee_backend import klee
from functools import partial
from .model import HERE, HEADERS, ROOT, inspect, sha
from .storage import configure_storage


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=True, indent=2, allow_nan=False) + "\n", encoding="utf8")


def new_dir(base, name):
    folder = base.resolve() / (name + "_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:8])
    folder.mkdir(parents=True)
    return folder


def model_fingerprint(plan):
    fixed = {k:v for k,v in plan.items() if k not in {"selection","entry_choice","observations"}}
    return hashlib.sha256(json.dumps(fixed,sort_keys=True).encode()).hexdigest()


def review_requests(plan):
    if plan["blockers"]:
        return []
    if plan["entry"]["kind"] == "unresolved" and plan["entry"].get("review_pairs"):
        return [{"field":"entry_choice", "options":plan["entry"]["review_pairs"],
                 "reason":"Confirm the initialization and step roles using the interface contract."}]
    return [{"field":"selection","variable_id":v["id"],"type":v["type"],
             "reason":"Provide a fixed initialization value."}
            for v in plan["variables"] if v["role"]=="initialization_input"
            and plan["selection"].get(v["id"]) == {"mode":"fixed"}]


def execute(src, base, pause=False, review=None, seconds=45, unwind=8, max_tests=48,
            klee_decimal_places=DEFAULT_DECIMAL_PLACES, symbolic_floats=True, klee_solver_seconds=DEFAULT_KLEE_SOLVER_SECONDS,
            progress=None, step_calls=1, tool_entries=None, klee_only=False):
    configure_storage()
    start = time.monotonic()
    if review is not None:
        step_calls = review["budget"].get("step_calls", 1)
        klee_decimal_places = review["budget"].get("klee_decimal_places")
        klee_solver_seconds = review["budget"].get("klee_solver_seconds", min(seconds, DEFAULT_KLEE_SOLVER_SECONDS))
        symbolic_floats = review["budget"].get("symbolic_floats", True)
    if type(klee_solver_seconds) is not int or klee_solver_seconds < 1:
        raise ValueError("KLEE solver timeout must be a positive integer in seconds.")
    if type(step_calls) is not int or not 1 <= step_calls <= MAX_STEP_CALLS:
        raise ValueError(f"Step calls must be between 1 and {MAX_STEP_CALLS}.")
    if not symbolic_floats:
        klee_decimal_places = None
    if klee_decimal_places is not None and (type(klee_decimal_places) is not int or not 0 <= klee_decimal_places <= MAX_DECIMAL_PLACES):
        raise ValueError("KLEE decimal places must be an integer from 0 to 9.")
    if src.suffix.lower() != ".c" or not src.is_file():
        raise ValueError("Expected an existing C source file: " + str(src))
    folder = new_dir(base, src.stem)
    if progress:
        progress("folder", str(folder))
    source = folder / "source.c"
    shutil.copyfile(src, source)
    shutil.copytree(HEADERS, folder / "headers")
    metadata = dict(original_path=str(src.resolve()), budget={"seconds_per_task":seconds,"unwind":unwind,"max_tests":max_tests},
                implementation={p.name:sha(p) for p in [*sorted(HERE.glob("*.py")), HERE/"float_patterns.json", HERE/"fp_observer.inc"]},
                parser_version=version("libclang"),preprocessor_package=version("ziglang"),smt_parser=version("z3-solver"),
                floating_adapter="IEEE-754 integer expressions, nearest-even")
    metadata["budget"]["klee_decimal_places"] = klee_decimal_places
    metadata["budget"]["klee_solver_seconds"] = klee_solver_seconds
    metadata["budget"]["symbolic_floats"] = symbolic_floats
    metadata["budget"]["step_calls"] = step_calls
    previous_choice = None
    if review is not None and review["entry"]["kind"] in {"reviewed_pair","reviewed_step"}:
        previous_choice = {key:review["entry"][key] for key in ("init","step")}
    plan = inspect(source, previous_choice, symbolic_floats=symbolic_floats)
    plan.update(metadata)
    if review is not None:
        if model_fingerprint(review) != model_fingerprint(plan):
            raise ValueError("Review is stale or immutable model fields changed. Prepare again.")
        if review["selection"].keys() != plan["selection"].keys():
            raise ValueError("Selection keys must match the prepared variable inventory.")
        if review.get("entry_choice") != previous_choice:
            if plan["blockers"] or previous_choice or not plan["entry"].get("review_pairs"):
                raise ValueError("This model does not allow an entry override.")
            plan = inspect(source, review["entry_choice"], symbolic_floats=symbolic_floats)
            plan.update(metadata)
        elif "observations" in review:
            plan["observations"] = review["observations"]
        plan["selection"].update(review["selection"])
    requests = review_requests(plan)
    # Validate supplied values even when another required Init argument is missing.
    validate(plan, allow_missing_init=True)
    save(folder/"plan.json", plan)
    backends.check_stop(folder)
    if pause or requests:
        save(folder/"checkpoint.json",{"model_sha256":model_fingerprint(plan),"source_sha256":sha(source)})
        editable = "plan.json" if pause else "review_plan.json"
        if not pause:
            save(folder/editable, plan)
        save(folder/"review.json",{"source_sha256":plan["source_sha256"],"requests":requests,"plan":editable})
    if pause:
        return folder, "awaiting_review"
    records = []
    def add(tool, kind, message, artifact, locator, **extra):
        records.append(dict(id=folder.name + "/E%05d" % (len(records)+1), tool=tool, kind=kind, message=message,
                            artifact=artifact, locator=locator, **extra))
    timings = {"preparation":round(time.monotonic()-start,3)}
    phases = {}
    def task(key, func):
        backends.check_stop(folder)
        if progress:
            progress(key)
        before = time.monotonic()
        try:
            phases[key] = func()
        except backends.AnalysisStopped:
            raise
        except Exception as ex:
            phases[key] = {"status":"failed", "reason":f"{type(ex).__name__}: {ex}"}
        timings[key] = round(time.monotonic()-before,3)
        if progress:
            phase=phases[key]
            details={k:phase[k] for k in ("reason","version","statistics","tasks","stop_reasons") if k in phase}
            details["record_counts"]=dict(Counter(r["kind"] for r in records if r["tool"]==key))
            details["seconds"]=timings[key]
            if key=="klee":details["test_count"]=len(phase.get("samples",[]))
            progress("tool_finished",key,phase["status"],details)
    check_c, bounded_check, explore = backends.cppcheck, backends.cbmc, klee
    if tool_entries:
        check_c = partial(check_c, executable=tool_entries["cppcheck"])
        bounded_check = partial(bounded_check, executable=tool_entries["cbmc"])
        explore = partial(explore, distro=tool_entries["distro"])
    if klee_only:
        phases.update({key:{"status":"not_run","reason":"KLEE-only supplemental run."} for key in ("cppcheck","cbmc")})
    else:
        task("cppcheck", lambda:check_c(folder, seconds, add))
    blockers = list(plan["blockers"])
    if blockers or requests:
        for name in (("klee",) if klee_only else ("cbmc", "klee")):
            phases[name] = ({"status":"unsupported","reason":" ".join(blockers)} if blockers else
                            {"status":"awaiting_review","reason":"Resolve the requests in review.json and resume review_plan.json."})
            if progress:
                progress("tool_finished",name,phases[name]["status"],
                         {"reason":phases[name]["reason"],"record_counts":{},"test_count":0})
    else:
        def run_cbmc():
            generate(folder, plan, "cbmc")
            return bounded_check(folder, seconds, unwind, add, plan)
        def run_klee():
            generate(folder, plan, "klee")
            return explore(folder, plan, seconds, max_tests, add)
        if not klee_only:
            task("cbmc", run_cbmc)
        task("klee", run_klee)
    samples = phases["klee"].get("samples", [])
    fp_scope = precision_scope(plan)
    phases["klee"]["input_precision"] = fp_scope
    states = [x["status"] for x in phases.values() if x["status"]!="not_run"]
    status = ("unsupported" if blockers else "awaiting_review" if requests else "completed" if set(states)=={"completed"}
              else "partial" if any(s in ("completed","partial") for s in states) else "failed")
    artifacts = {p.relative_to(folder).as_posix():sha(p) for p in sorted(folder.rglob("*"))
                 if p.is_file() and p.name != "review_plan.json"}
    for i,f in enumerate(plan["functions"]):
        add("clang","function",f["name"],"plan.json",f"/functions/{i}",file="source.c",source_line=f["line"])
    for tool, phase in phases.items():
        if phase["status"] == "awaiting_review":
            add(tool,"model_status",phase["reason"],"review.json","/requests")
        if phase["status"] in {"unsupported", "unavailable"} and not phase.get("runs"):
            locator = "/selection" if tool == "klee" and not blockers and fp_scope["reduced_inputs"] else "/blockers"
            add(tool,"model_status",phase.get("reason",phase["status"]),"plan.json",locator)
        for run in phase.get("runs", []):
            add(tool,"execution",run["execution"],run["stderr"],"whole file",
                stdout=run["stdout"], exit_code=run["exit_code"])
    evidence = {"schema":"c-review-evidence/1","run_id":folder.name,"source":plan["original_path"],
                "source_sha256":plan["source_sha256"],"plan":"plan.json","plan_sha256":artifacts["plan.json"],
                "status":status,"timestamps":{"finished_utc":datetime.now(timezone.utc).isoformat()},
                "timing_seconds":timings,"tools":phases,"evidence":records,"artifacts_sha256":artifacts}
    variables = report_variables(plan)
    before_translation = time.monotonic()
    if progress:
        progress("translation")
    translate_samples(folder, samples, variables, progress)
    timings["path_translation"] = round(time.monotonic()-before_translation, 3)
    if progress:
        progress("report")
    backends.check_stop(folder)
    if status == "completed" and any(s.get("translation_status") in {"unavailable", "partial"} for s in samples):
        status = evidence["status"] = "partial"
    with (folder/"trace.csv").open("w",encoding="utf8",newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["evidence_id","tool","kind","artifact","locator","artifact_sha256","source_sha256","source_line","related_artifact"])
        for r in records:
            writer.writerow([r["id"],r["tool"],r["kind"],r["artifact"],r["locator"],artifacts[r["artifact"]],
                             plan["source_sha256"],r.get("source_line"),r.get("constraint") or r.get("stdout")])
    findings = [r for r in records if r["kind"] in ("error","environment_error","warning") or
                (r["kind"] in ("diagnostic","misra") and (r.get("source_line") or not r.get("file"))) or
                (r["kind"]=="properties" and r.get("outcome")=="FAILURE")]
    findings.sort(key=lambda r:(0 if r["kind"]=="error" or r.get("outcome")=="FAILURE" else
                                1 if r.get("severity")=="error" else 2, r["id"]))
    selected = findings[:18]
    source_lines = source.read_text(encoding="utf-8-sig",errors="replace").splitlines()
    retrieval,seen = [],set()
    for r in [*findings, *(r for r in records if r["kind"]=="function")]:
        term = r.get("rule") or r.get("error_type") or (r["message"] if r["kind"]=="function" else None)
        if not term or term in seen:
            continue
        seen.add(term)
        line = r.get("source_line")
        retrieval.append(dict(query_id=f"{folder.name}/Q{len(retrieval)+1:03}",term=term,
            kind="code_symbol" if r["kind"]=="function" else "rule_id" if r["kind"]=="misra" else "tool_finding",
            evidence_refs=[r["id"]],source_line=line,
            source_excerpt=source_lines[line-1].strip()[:180] if line and 0<line<=len(source_lines) else None))
        if len(retrieval)==12:
            break
    summary = {"schema":"c-review-summary/1","run_id":folder.name,"status":status,
               "entry":plan["entry"],"source_sha256":plan["source_sha256"],"blockers":blockers,"review_requests":requests,
               "non_source_diagnostics":sum(r["kind"] in ("diagnostic","misra") and bool(r.get("file"))
                                             and not r.get("source_line") for r in records),
               "input_model":plan["selection"],"symbolic_floats":symbolic_floats,"tools":{k:v["status"] for k,v in phases.items()},
               "cbmc_tasks":phases["cbmc"].get("tasks"),"klee_statistics":phases["klee"].get("statistics"),
               "klee_input_precision":fp_scope,
               "step_calls":1 if plan["entry"].get("kind") == "main" else step_calls,
               "constant_feeds":plan.get("constant_feeds", []),
               "path_translation":dict(Counter(s["translation_status"] for s in samples)),
               "klee_stop_reasons":phases["klee"].get("stop_reasons",[])[:4],
               "evidence_excerpt":[{k:r[k] for k in ("id","tool","message","rule","source_line") if k in r}
                                    for r in selected],"omitted_findings":len(findings)-len(selected),
               "additional_finding_pages":[[r["id"] for r in findings[i:i+18]] for i in range(18,len(findings),18)],
               "retrieval_queries":retrieval,
               "evidence_file":"evidence.json"}
    summary["uncovered_source_goals"] = [
        {"line":r["source_line"], "criterion":"mcdc" if r["kind"] == "coverage" else r["kind"],
         "goal":r["message"], "outcome":r["outcome"], "evidence_ref":r["id"]}
        for r in records if r["tool"] == "cbmc" and r["kind"] in {"coverage", "branches", "statements"}
        and r.get("goal_origin") == "source" and r.get("outcome") in {"failed", "unreferenced_static"}]
    for finding in summary["evidence_excerpt"]:
        if finding["tool"] == "cppcheck" and finding.get("rule", "").startswith("misra-"):
            if not diagnostic_message(dict(finding, kind="misra")):
                finding.pop("message", None)
    write_reports(folder, summary, evidence, plan)
    for name in ("report.md","report_zh.md"):
        evidence["artifacts_sha256"][name] = sha(folder/name)
    backends.check_stop(folder)
    timings["elapsed"] = round(time.monotonic()-start, 3)
    evidence["timestamps"]["finished_utc"] = datetime.now(timezone.utc).isoformat()
    save(folder/"evidence.json", evidence)
    save(folder/"analysis.json", summary)
    return folder,status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["run","prepare","resume","batch"])
    parser.add_argument("input",type=Path)
    parser.add_argument("--out",type=Path,default=ROOT/"results/headless")
    parser.add_argument("--progress", action="store_true", help="Emit stage progress on stderr.")
    parser.add_argument("--seconds",type=int,default=45)
    parser.add_argument("--unwind",type=int,default=8)
    parser.add_argument("--max-tests",type=int,default=48)
    parser.add_argument("--step-calls", type=int, default=1,
                        help="Calls to the selected step after initialization, with fresh inputs per call (default: 1). A source main runs once.")
    parser.add_argument("--klee-solver-seconds", type=int, default=DEFAULT_KLEE_SOLVER_SECONDS,
                        help="Timeout for a single KLEE solver query in seconds (default: 5).")
    parser.add_argument("--no-symbolic-floats", action="store_true",
                        help="Use concrete floating inputs for CBMC and KLEE. Floating Init and step parameters default to 0.0.")
    precision = parser.add_mutually_exclusive_group()
    precision.add_argument("--klee-decimal-places", type=int, default=DEFAULT_DECIMAL_PLACES,
                           help="Decimal places on the finite KLEE input grid (0-9; default: 1).")
    precision.add_argument("--klee-native-precision", dest="klee_decimal_places", action="store_const", const=None,
                           help="Use the original floating input precision.")
    args = parser.parse_args()
    if min(args.seconds,args.unwind,args.max_tests,args.klee_solver_seconds)<1:
        parser.error("Budgets must be positive.")
    base = args.out.resolve()
    if args.klee_decimal_places is not None and not 0 <= args.klee_decimal_places <= MAX_DECIMAL_PLACES:
        parser.error("--klee-decimal-places must be between 0 and 9.")
    opts = dict(seconds=args.seconds,unwind=args.unwind,max_tests=args.max_tests,
                klee_decimal_places=args.klee_decimal_places, symbolic_floats=not args.no_symbolic_floats,
                klee_solver_seconds=args.klee_solver_seconds, step_calls=args.step_calls)
    if args.action=="batch":
        manifest = json.loads(args.input.read_text(encoding="utf-8-sig"))
        if not isinstance(manifest,list):
            parser.error("Batch manifest must be a JSON array of source paths.")
        dest = new_dir(base,"batch")
        rows=[]
        for item in manifest:
            try:
                src=args.input.resolve().parent/item
                folder,status=execute(src,dest,**opts)
                rows.append(dict(input=item,folder=folder.name,status=status))
            except Exception as ex:
                rows.append(dict(input=item,status="failed",reason=str(ex)))
        totals=dict(Counter(row["status"] for row in rows))
        save(dest/"batch.json",dict(count=len(rows),totals=totals,files=rows))
        print(json.dumps({"folder":str(dest),"totals":totals}))
        return 0 if all(r["status"]=="completed" for r in rows) else 2
    review=None
    src=args.input
    pause = args.action == "prepare"
    if args.action=="resume":
        review=json.loads(src.read_text(encoding="utf-8-sig"))
        checkpoint=json.loads(src.with_name("checkpoint.json").read_text(encoding="utf8"))
        if review.get("schema") != "c-review-plan/2":
            raise ValueError("This checkpoint predates entry review. Prepare a fresh plan from the original source.")
        if checkpoint["model_sha256"] != model_fingerprint(review) or checkpoint["source_sha256"] != sha(src.with_name("source.c")):
            raise ValueError("Prepared snapshot or immutable plan fields changed. Prepare again.")
        # If the user explicitly requested input review, expose the newly
        # discovered parameters after resolving an ambiguous entry.
        review_info = src.with_name("review.json")
        if review["entry"]["kind"] == "unresolved" and review.get("entry_choice") and review_info.is_file():
            pause = json.loads(review_info.read_text(encoding="utf8")).get("plan") == "plan.json"
        src=Path(review["original_path"])
        opts=dict(seconds=review["budget"]["seconds_per_task"],unwind=review["budget"]["unwind"],
                  max_tests=review["budget"]["max_tests"],
                  klee_decimal_places=review["budget"].get("klee_decimal_places"))
    if args.progress:
        def progress(stage, *details):
            print("SRH_PROGRESS " + json.dumps([stage, *details]), file=sys.stderr, flush=True)
        opts["progress"] = progress
    try:
        folder,status=execute(src,base,pause,review,**opts)
    except backends.AnalysisStopped as stopped:
        folder, status = stopped.folder, "stopped"
        save(folder/"stopped.json", {"status": status, "finished_utc": datetime.now(timezone.utc).isoformat()})
    print(json.dumps(dict(folder=str(folder),status=status)))
    return 0 if status=="completed" or pause and status=="awaiting_review" else 2


if __name__=="__main__":
    try:
        sys.exit(main())
    except (OSError,KeyError,ValueError) as error:
        print(json.dumps({"status":"invalid_input","reason":str(error)}),file=sys.stderr)
        sys.exit(1)
