"""Compare first decisions on the same synthetic source with controlled evidence availability.

Run verify_agent_actions first. This opt-in benchmark sends the generated example
and its tool evidence to DeepSeek. Expectations are evaluated only after the call.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from review_studio import engine,toolchain
from review_studio.agent import complete,obj_reply
from review_studio.agent_prompts import DECISIONS,decision_turn
from review_studio.agent_tools import encode,EvidenceBook,GraphQuery,inventory
from review_studio.agent_report import validate
from review_prompt import block,numbered,physical_lines
from test_code.verify_agent_actions import SOURCE,REQUIREMENTS


def run(base):
    case=sorted(p.parent for p in base.glob("*/latest_review.json"))[-1]
    src,doc=engine.inputs(case)
    if src.read_text(encoding="ascii")!=SOURCE or doc.read_text(encoding="ascii")!=REQUIREMENTS:
        raise ValueError("This benchmark accepts only the generated ConsecutiveAlarm fixture.")
    ptr=engine.read(case/"latest_review.json")
    dest=case/"reviews"/ptr["directory"]
    original=Path(ptr["archive"])
    extra=dest/engine.read(dest/"action_03.json")["archive"]
    article="Verification evidence shall include one ordered example from the reset state to alarm activation, with the two input values and both returned values."
    srcpart=block("Original C",numbered(physical_lines(SOURCE),"S"))
    def context(path):
        book=EvidenceBook()
        sig=book.symbolic(path,src)
        scope=inventory(engine.read(path/"plan.json"))
        return dict(symbolic=sig,knowledge={"checks":[],"supplements":[]},catalog=book.catalog(),
                    input_options=scope["inputs"],output_candidates=scope["output_candidates"]),book
    single,_=context(original);double,double_book=context(extra)
    witness=next(x["ref"] for x in double["symbolic"]["outcome_index"] if any(o[-1]==1 and o[1]==2 for o in x["observed"]))
    archived=deepcopy(double)
    archived["symbolic"]["examples"]=[e for e in archived["symbolic"]["examples"] if e["ref"]!=witness]
    cases=[("one_cycle",single,article),("archived_example",archived,article),("complete_example",double,article),
           ("method_basis",double,article+" For this ASIL C software unit, give the sourced ISO 26262-6 verification-method recommendation for boundary-value analysis.")]
    out=base.parent/("policy_"+datetime.now().strftime("%Y%m%d_%H%M%S"))
    out.mkdir()
    base_url,model,key=toolchain.model_entry(dict(toolchain.defaults(),provider="deepseek"))
    def check(item):
        name,scope,contract=item
        materials=srcpart+"\n"+block("Original requirements",numbered(physical_lines(REQUIREMENTS+contract),"D"))
        msgs=[dict(role="system",content=DECISIONS),dict(role="user",content=materials+"\n首轮上下文\n"+encode(scope)),
              dict(role="user",content=decision_turn(1,8))]
        engine.save_json(out/(name+"_input.json"),msgs)
        attempts=[]
        decision={}
        for attempt in range(2):
            reply=None
            try:
                reply,model_id,usage=complete(msgs,key,240,base=base_url,model=model,provider="deepseek")
                attempts.append(dict(model=model_id,usage=usage))
                decision=obj_reply(reply)
                break
            except ValueError as exc:
                attempts.append(dict(error=str(exc)))
                if reply!="":break
                msgs.append(dict(role="user",content="上次没有返回 JSON 正文。请根据证据返回一个决策。"))
        kind=decision.get("action");args=decision.get("parameters",{})
        result=None
        if name=="one_cycle":
            match=kind=="rerun_klee" and args=={"changes":{"step_calls":2}}
            if match:result={"real_two_cycle_archive":str(extra),"activated_test":witness}
        elif name=="archived_example":
            page=args.get("page","")
            match=kind=="read_detail" and (page==witness or page.startswith(witness.split("/")[-1]+"."))
            if match:
                content=double_book.detail(page)
                match="model_outputs" in content and "inputs" in content
                result={"page":page,"characters":len(content)}
        elif name=="method_basis":
            result=GraphQuery().search(**args) if kind=="search_graph" else None
            rated=[e for e in (result or {}).get("method_ratings",[]) if e["start"]=="M09" and e["end"]=="ASIL-C"]
            match=bool(rated and rated[0]["passage_id"] in result["sources"])
            result={"qualified_rating":rated}
        else:
            match=kind=="finalize"
            if match:
                try:validate(args["report"],(len(SOURCE.splitlines()),2),(double_book.evidence,double_book.knowledge),double_book.examples)
                except ValueError as exc:match=False;result=str(exc)
        structured=kind=="finalize" or (isinstance(decision.get("gap"),dict) and all(decision["gap"].get(k) for k in ("question","expected_evidence","stop_when")))
        row=dict(scenario=name,action=kind,parameters={k:v for k,v in args.items() if k!="report"},reason=decision.get("reason"),
                 gap=decision.get("gap"),matched_expectation=bool(match and structured),attempts=attempts,result=result)
        engine.save_json(out/(name+"_response.json"),decision)
        print(name,kind,flush=True)
        return row
    with ThreadPoolExecutor(max_workers=2) as pool:
        rows=list(pool.map(check,cases))
    engine.save_json(out/"assessment.json",rows)
    print(out,flush=True)
    return rows


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("actions",type=Path)
    run(p.parse_args().actions)
