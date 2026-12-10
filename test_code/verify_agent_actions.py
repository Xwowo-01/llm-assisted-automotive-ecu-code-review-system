"""Exercise every local agent action with real tools and a deterministic model response sequence."""
import argparse
import json
from pathlib import Path

from review_studio import engine
from review_studio.agent import review_case

SOURCE="""static int count;
int alarm_step(int hot)
{
    if (hot) {
        if (count < 2) ++count;
    } else {
        count = 0;
    }
    return count >= 2;
}
"""
REQUIREMENTS="Enable the alarm after two consecutive hot samples. A cold sample must reset the count.\n"


def run(base):
    base.mkdir(parents=True,exist_ok=True)
    src,doc=base/"ConsecutiveAlarm.c",base/"ConsecutiveAlarm.txt"
    src.write_text(SOURCE,encoding="ascii");doc.write_text(REQUIREMENTS,encoding="ascii")
    case=engine.new_case(src,doc,engine.DEFAULTS,base)
    def respond(messages,key,timeout):
        content=messages[-1]["content"]
        if "候选与默认选择" in content:
            inventory=json.loads(content.rsplit("候选与默认选择\n",1)[1])
            packet=dict(reason="保留计数器上电初值，探索温度标志并观测返回值。",selection=inventory["selection"],
                        observations=inventory["observations"])
        else:
            turn=int(content.split(" ")[1].split("/")[0])
            opts=[("read_detail",{"page":"test000001.1"}),("search_graph",{"query":"hysteresis"}),
                  ("rerun_klee",{"changes":{"step_calls":2}})]
            gap=dict(question="连续两次高温输入后能否出现报警？",expected_evidence="核对第二周期的返回值与计数。",
                     stop_when="在同一测试中观测到两个有序周期。")
            if turn<=3:
                action,params=opts[turn-1]
            else:
                supplemental=json.loads(next(m["content"].split("\n",1)[1] for m in reversed(messages)
                                        if m["role"]=="user" and m["content"].startswith("本地工具返回\n")))
                case_ref=supplemental["examples"][0]["ref"]
                action="finalize"
                params={"report":dict(summary="连续高温输入使用累积计数决定报警。",
                        actual_logic=[dict(behavior="程序在高温时累加计数，低温时清零。",source_lines=[4,5,7],
                                      basis="source",evidence_refs=[]),dict(behavior="补跑得到两个周期的模型观测。",source_lines=[9],
                                      basis="model_example",evidence_refs=[case_ref])],findings=[],
                        requirements=[dict(behavior="第2次连续高温时计数达到2。",reason="返回值检查计数阈值。",
                                           status="supported",description_lines=[1],source_lines=[5,9])],
                        limitations=["本报告用于协议验收。"],open_questions=[])}
            packet=dict(action=action,parameters=params,reason="验收独立证据动作并验证引用。",gap=gap,
                        assessment="已核对上一动作实际返回的材料。")
        return json.dumps(packet,ensure_ascii=False),"scripted-acceptance",{}
    dest=review_case(case,dict(action_limit=4),"synthetic",transport=respond,model_entries=engine.toolchain.defaults())
    supplemental=engine.read(dest/"action_03.json")
    assert supplemental["tools"]=={"cppcheck":"not_run","cbmc":"not_run","klee":"completed"},supplemental["tools"]
    assert supplemental["test_count"]>=3
    archive=dest/supplemental["archive"]
    assert not (archive/"cbmc_driver.c").exists() and not (archive/"cppcheck.out").exists()
    ev=engine.read(archive/"evidence.json")
    samples=ev["tools"]["klee"]["samples"]
    assert any(o.get("cycle")==2 and o.get("value")==1 for s in samples for o in s["model_outputs"] if o["role"]=="return")
    ptr=engine.read(case/"latest_review.json")
    baseline=engine.read(Path(ptr["archive"])/"evidence.json")
    assert baseline["tools"]["klee"]["status"]=="completed"
    assert not any(o.get("value")==1 for s in baseline["tools"]["klee"]["samples"] for o in s["model_outputs"] if o["role"]=="return")
    assert engine.read(dest/"references.json")
    print(dest,flush=True)
    return dest


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("output",type=Path)
    run(p.parse_args().output)
