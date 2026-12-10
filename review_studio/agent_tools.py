"""Tools available to the bounded review agent. All artifacts belong to one review revision."""
import json
import re
from copy import deepcopy
from pathlib import Path

from knowledge_graph.v2.graph import build
from knowledge_graph.v2.recognize import Lexicon,words
from knowledge_graph.v2.retrieve import model_card
from review_prompt import numbered, physical_lines, block
from symbolic_reasoning.headless.harness import validate as validate_plan
from . import engine


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def source_material(src, doc):
    s,d=[physical_lines(p.read_text(encoding="utf-8-sig")) for p in (src,doc)]
    return "\n".join([block("Original C · "+src.name,numbered(s,"S")),
                      block("Original requirements · "+doc.name,numbered(d,"D"))]),(len(s),len(d))


def inventory(plan, *, first_round=False):
    fields=("id","type","role","scope","line","options","enum_values")
    inputs=[{k:v[k] for k in fields if k in v} for v in plan["variables"] if v["id"] in plan["selection"]]
    if first_round:
        for var in inputs:
            current=plan["selection"][var["id"]]
            if current["mode"]=="fixed" or "min" in current or "max" in current:
                var["options"]=[current["mode"]]
            else:
                var["options"]=[mode for mode in var["options"] if mode in ("symbolic","preserve")]
    return dict(entry=plan["entry"], limitations=plan["blockers"], budget=plan["budget"],
                inputs=inputs,
                selection=plan["selection"], observations=plan.get("observations",[]),
                output_candidates=[{k:v[k] for k in ("id","type","role","line")} for v in plan.get("observation_candidates",[])])


def selected(plan, selection, observations, *, partial=False):
    if not isinstance(selection,dict) or not selection.keys()<=plan["selection"].keys():
        raise ValueError("输入选择含未知 ID 或格式错误")
    if not partial and selection.keys()!=plan["selection"].keys():
        raise ValueError("selection 必须覆盖全部可选输入 ID")
    result=deepcopy(plan)
    if partial:
        result["selection"].update(selection)
    else:
        for var in inventory(plan,first_round=True)["inputs"]:
            key=var["id"]
            choice=selection[key]
            if not isinstance(choice,dict) or set(choice)!={"mode"} or choice["mode"] not in var["options"]:
                raise ValueError(f"首轮 {key} 只能返回 mode，可选 {var['options']}；固定值和输入范围由工作站配置。")
            if choice["mode"]!=result["selection"][key]["mode"]:
                result["selection"][key]=choice.copy()
    result["observations"]=observations
    validate_plan(result,allow_missing_init=True)
    return result


def apply_case_inputs(src, destination, plan, manual, budget):
    # Resolve a confirmed entry with the current run's budget and variable inventory.
    if manual.get("entry_choice"):
        plan=dict(plan,entry_choice=manual["entry_choice"])
        prepared,_=engine.execute(src,destination,pause=True,review=plan,**budget)
        plan=engine.read(prepared/"plan.json")
    choices={}
    reset=[]
    for var in plan["variables"]:
        key=var["id"]
        if key not in manual["selection"]:
            continue
        choice=manual["selection"][key]
        if key in plan["selection"] and choice["mode"] in var["options"]:
            choices[key]=choice
        else:
            reset.append(key)
    old_candidates={v["id"] for v in manual.get("observation_candidates",[])}
    saved=manual.get("observations",[])
    observations=[v["id"] for v in plan["observation_candidates"]
                  if v["id"] in saved or (v["id"] not in old_candidates and v["id"] in plan["observations"])]
    return selected(plan,choices,observations,partial=True),reset


LIMITS={"seconds":(1,1800),"max_tests":(1,1000),"step_calls":(1,1024),
        "klee_decimal_places":(0,9),"klee_solver_seconds":(1,120)}


def rerun_plan(src, destination, previous, budget, params):
    changes=params.get("changes",{})
    if set(params)-{"changes","selection","observations"} or not isinstance(changes,dict):
        raise ValueError("KLEE 调整字段不合法")
    for key,value in changes.items():
        if key=="symbolic_floats" and type(value) is bool:
            continue
        if key not in LIMITS or type(value) is not int or not LIMITS[key][0]<=value<=LIMITS[key][1]:
            raise ValueError("参数不在允许范围内："+key)
    new={**budget,**changes}
    if new["step_calls"]!=1 and previous["entry"]["kind"]=="main":
        raise ValueError("main 入口的周期数必须为 1")
    if "klee_decimal_places" in changes and not new["symbolic_floats"]:
        raise ValueError("浮点输入关闭时调整精度没有作用")
    prepared,_=engine.execute(src,destination/"preparation",pause=True,**new)
    plan=engine.read(prepared/"plan.json")
    if previous.get("entry_choice"):
        plan["entry_choice"]=previous["entry_choice"]
        prepared,_=engine.execute(src,destination/"preparation",pause=True,review=plan,**new)
        plan=engine.read(prepared/"plan.json")
    for var in plan["variables"]:
        key=var["id"]
        old=previous["selection"].get(key)
        if old and key in plan["selection"] and old["mode"] in var["options"]:
            plan["selection"][key]=old
    updated=selected(plan,params.get("selection",{}),params.get("observations",previous["observations"]),partial=True)
    if (updated["budget"]==previous["budget"] and updated["selection"]==previous["selection"]
            and set(updated["observations"])==set(previous["observations"])):
        raise ValueError("重跑需要更改有效参数、输入或观测选择")
    return new,updated


class EvidenceBook:
    def __init__(self):
        self.pages={}
        self.ranges={}
        self.evidence={}
        self.knowledge={}
        self.examples=set()

    def add_pages(self,name,value):
        body=value if isinstance(value,str) else json.dumps(value,ensure_ascii=False,indent=2)
        count=0
        for pos in range(0,len(body),6000):
            count+=1
            self.pages[f"{name}.{count}"]=body[pos:pos+6000]
        if count:self.ranges[name]=count

    def symbolic(self,archive,src,prefix=""):
        plan,ev,summary=engine.checked_archive(archive,src)
        symbolic_entry_states=[v["id"] for v in plan["variables"] if v["role"]=="persistent_state"
                               and plan["selection"].get(v["id"],{}).get("mode")=="symbolic"]
        tools=ev["tools"]
        klee=tools["klee"]
        representatives={}
        samples_brief=[]
        self.add_pages(prefix+"symbolic",(archive/"report.md").read_text(encoding="utf-8-sig"))
        for name,tool in tools.items():
            if tool["status"]=="not_run":continue
            records=[r for r in ev["evidence"] if r["tool"]==name]
            self.evidence.update({r["id"]:r for r in records})
            self.add_pages(prefix+name,dict(status={k:v for k,v in tool.items() if k!="samples"},records=records))
        samples=klee.get("samples",[])
        for s in samples:
            ref=ev["run_id"]+"/"+s["test"]
            brief=dict(ref=ref,
                       inputs=[{k:v.get(k) for k in ("variable_id","cycle","value")} for v in s.get("inputs",{}).values()],
                       outputs=[{k:v.get(k) for k in ("name","role","cycle","status","value")} for v in s.get("model_outputs",[])])
            self.examples.add(ref)
            self.evidence[ref]=dict(run=ev["run_id"],sample=s)
            self.add_pages(prefix+s["test"],s)
            principal=[o for o in s.get("model_outputs",[]) if o["role"] in ("return","output_storage")]
            observed=[(o["name"],o.get("cycle"),o.get("status"),o.get("value")) for o in (principal or s.get("model_outputs",[]))]
            signature=encode(observed)
            if signature not in representatives:
                representatives[signature]=(brief,observed)
            samples_brief.append(brief)
        distinct=[v[0] for v in representatives.values()]
        chosen=distinct[:3]
        chosen_ids={v["ref"] for v in chosen}
        for v in samples_brief:
            if len(chosen)>=3:break
            if v["ref"] not in chosen_ids:chosen.append(v)
        return dict(run=ev["run_id"],budget=plan["budget"],entry={k:plan["entry"].get(k) for k in ("kind","init","step")},
                    evidence_scope="CBMC goal outcomes belong exclusively to that CBMC run. KLEE values are observations at the specified cycle end, not an ordered trace of branch predicates or MC/DC.",
                    step_calls=summary.get("step_calls",plan["budget"]["step_calls"]),symbolic_entry_states=symbolic_entry_states,
                    selection=plan["selection"],observations=plan["observations"],
                    status=summary["status"],tools=summary["tools"],cbmc_tasks=summary.get("cbmc_tasks"),
                    uncovered_source_goals=summary.get("uncovered_source_goals",[])[:8],
                    uncovered_goals_total=len(summary.get("uncovered_source_goals",[])),
                    diagnostics=summary.get("evidence_excerpt",[]),omitted_findings=summary.get("omitted_findings"),
                    blockers=summary.get("blockers"),review_requests=summary.get("review_requests"),
                    klee_statistics=klee.get("statistics"),klee_reason=klee.get("reason"),
                    klee_stop_reasons=klee.get("stop_reasons"),test_count=len(samples),examples=chosen,
                    observed_outcome_count=len(distinct),outcome_index=[dict(ref=b["ref"],observed=o) for b,o in list(representatives.values())[:12]])

    @staticmethod
    def klee_run_scope(result):
        return dict(run=result["run"],cycles=result["step_calls"],status=result["tools"]["klee"],
                    tests=result["test_count"],symbolic_entry_states=result["symbolic_entry_states"])

    def detail(self,key):
        if isinstance(key,str):
            if key in self.pages:return self.pages[key]
            if key in self.evidence:return encode(self.evidence[key])
            if key in self.knowledge:return encode(self.knowledge[key])
        raise ValueError("请提供目录中的精确页号或已给出的证据、用例、知识 ID")

    def baseline(self,folder):
        ctx=engine.read(folder/"graph.json")
        nodes=engine.read(folder/"nodes.json")
        wit=engine.read(folder/"witnesses.json")
        self.evidence.update(wit)
        self.add_pages("witness",wit)
        self.add_pages("knowledge",ctx)
        checks=ctx.get("checks",[])
        supplements=ctx.get("tool_supplements",[])
        for r in [*checks,*supplements]:
            key=r.get("id") or r.get("knowledge")
            if key:self.knowledge[key]=r
            for s in r.get("sources",[]):
                if s in nodes:self.knowledge[s]=nodes[s]
        return dict(checks=[{k:c[k] for k in ("id","title","advice","sources") if k in c} for c in checks],
                    supplements=[{k:c[k] for k in ("knowledge","guidance","see_check","method_ratings","sources","refs") if k in c}
                                 for c in supplements],scope=engine.read(folder/"scope.json"),
                    rule_basis={s:nodes[s]["text"] for c in supplements for s in c.get("sources",[])
                                if s.startswith("K2-") and s in nodes and nodes[s].get("text")})

    def catalog(self):
        # A contiguous page group is addressable without repeating every page or test ID.
        groups={}
        tests={}
        for group,count in self.ranges.items():
            m=re.fullmatch(r"(.*)test(\d+)",group)
            if m:
                tests.setdefault(m[1],[]).append((group,count))
            else:groups[group]=count
        return dict(page_counts=groups,tests={k or "baseline":dict(first=v[0][0],last=v[-1][0],
                    count=len(v),pages_per_test={name:n for name,n in v if n>1}) for k,v in tests.items()},
                    format="组名.页码，从 1 开始。test000001.1 为某条 KLEE 用例。")


class GraphQuery:
    def __init__(self):
        self.g=build()
        self.lex=Lexicon(self.g)

    def search(self,query,asil=None):
        if not isinstance(query,str) or not 1<=len(query.strip())<=240:
            raise ValueError("图谱查询需要 1 至 240 个字符")
        q=query.strip().casefold()
        g=self.g
        grade_match=re.search(r"\basil[\s-]*([a-d])\b",q)
        if asil is not None and asil not in ("A","B","C","D"):
            raise ValueError("asil 应为已明确分配的 A、B、C 或 D")
        if grade_match and asil and grade_match[1].upper()!=asil:
            raise ValueError("query 与 asil 参数中的等级不一致")
        grade=asil or (grade_match[1].upper() if grade_match else None)
        exact={k for k,n in g.nodes.items() if k.casefold()==q or str(n["name"]).casefold()==q}
        number=re.fullmatch(r"(?:misra[- :c0-9]*[ :/-])?(?:rule\s*)?(\d+)\.(\d+)",q)
        if number:
            exact.update(k for k,n in g.nodes.items() if n["kind"]=="Rule" and n["name"].endswith(":"+number[1]+"."+number[2]))
        tokens=set(words(q).split())
        methods=set()
        for k,n in g.nodes.items():
            if n["kind"]!="Method":continue
            name=words(n["name"])
            specific=set(name.split())-{"analysis","test","tests","design","method","methods"}
            if (" "+name+" " in " "+words(q)+" " or (len(specific)>=2 and specific<=tokens)):
                methods.add(k)
        seeds=exact or methods or {term for p in self.lex.match(query) for term in g.targets(p,"IDENTIFIES")}
        direct={k:g.nodes[k] for k in sorted(seeds)[:8]}
        cards=[]
        ranked=[]
        for k,n in g.nodes.items():
            if n["kind"]!="ReviewCheck":continue
            edges=[e for e in g.edges.get(k,[]) if e["end"] in seeds]
            if edges or k in seeds:
                ranked.append((k in seeds,len(edges),k,edges))
        for _,__,key,edges in ([] if grade and methods else sorted(ranked,key=lambda r:(-r[0],-r[1],r[2]))[:4]):
            c=model_card(g,key,[],brief=True)
            c["matched_edges"]=edges
            cards.append(c)
        sources={s:g.nodes[s] for k in [*direct,*(c["id"] for c in cards)] for s in g.targets(k,"SUPPORTED_BY")}
        ratings=[e for k in direct for e in g.edges.get(k,[]) if e["type"]=="RATED_FOR"]
        if any(g.nodes[k]["kind"]=="AssuranceLevel" for k in direct):
            ratings.extend(e for edges in g.edges.values() for e in edges if e["type"]=="RATED_FOR" and e["end"] in direct)
        if grade:ratings=[e for e in ratings if e["end"]=="ASIL-"+grade]
        for edge in ratings:
            sources[edge["passage_id"]]=g.nodes[edge["passage_id"]]
        return dict(query=query,status="matched" if direct or cards else "no_match",matches=direct,
                    method_ratings=ratings,checks=cards,sources=sources)
