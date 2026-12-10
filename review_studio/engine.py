"""Snapshot inputs, verify symbolic evidence and publish local graph results."""
from datetime import datetime
from pathlib import Path
from time import monotonic
from uuid import uuid4
import json
import os

from knowledge_graph.batch_retrieve import save, save_json
from knowledge_graph.retrieval_inputs import sha
from knowledge_graph.v2.graph import build
from knowledge_graph.v2.recognize import Lexicon
from knowledge_graph.v2.retrieve import review, report
from review_prompt import load_inputs, analysis_scope, physical_lines, evidence_index
from symbolic_reasoning.headless.__main__ import execute
from .agent_report import TOOL_STATUS
from . import toolchain

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "results/review_studio"
SAMPLE = ROOT / "test_code/kg_examples/BatteryCoolingControl.c"
SPEC = SAMPLE.with_name("BatteryCoolingControl_Description.txt")
DEFAULTS = dict(seconds=60, unwind=8, step_calls=1, max_tests=64, graph_bytes=12000,
                action_limit=8, timeout=240, symbolic_floats=True, klee_decimal_places=1, klee_solver_seconds=15)
SYMBOLIC_KEYS=("seconds","unwind","step_calls","max_tests","symbolic_floats","klee_decimal_places","klee_solver_seconds")


def analysis_settings(fallback=None):
    config={**DEFAULTS,**(fallback or {})}
    try:
        saved=read(CASES/"settings.json")
        if isinstance(saved,dict):
            if saved.get("workflow_version")!=2:
                if saved.get("max_tests")==60:saved.pop("max_tests")
                if saved.get("timeout")==120:saved.pop("timeout")
            config.update({k:saved[k] for k in DEFAULTS if k in saved})
    except (OSError,ValueError):
        pass
    return config


def read(path):
    return json.loads(path.read_bytes())


def checked_archive(folder, source, *, source_digest=None):
    plan, evidence, summary = [read(folder / name) for name in ("plan.json","evidence.json","analysis.json")]
    digest = source_digest if source_digest is not None else sha(source.read_bytes())
    if (any(item.get("source_sha256") != digest for item in (plan,evidence,summary))
            or sha((folder / "source.c").read_bytes()) != digest
            or not evidence.get("run_id") or evidence["run_id"] != summary.get("run_id")
            or sha((folder / "plan.json").read_bytes()) != evidence.get("plan_sha256")):
        raise ValueError("符号归档与当前源码或分析记录不一致。请重新选择归档或运行本地分析。")
    return plan, evidence, summary


def sample_archive():
    for folder in sorted((ROOT/"results/review_prompt_acceptance/final").glob("*/symbolic/*"), reverse=True):
        try:
            checked_archive(folder, SAMPLE)
            return folder
        except (OSError, ValueError, KeyError):
            continue


def new_case(source, spec, config, base=CASES, *, archive=None):
    raw, doc, _, _ = load_inputs(source, spec, "utf-8-sig")
    if source.name.casefold() == spec.name.casefold():
        raise ValueError("源文件与说明文档需要不同的文件名。")
    check = toolchain.compile_source(raw, source.name, toolchain.load()["compiler"])
    source_digest = sha(raw)
    if archive is not None:
        checked_archive(archive, source, source_digest=source_digest)
    now = datetime.now().astimezone()
    folder = base.resolve() / (now.strftime("%Y%m%d_%H%M%S_") + uuid4().hex[:8])
    (folder/"inputs").mkdir(parents=True)
    (folder/"inputs"/source.name).write_bytes(raw)
    (folder/"inputs"/spec.name).write_bytes(doc)
    params={**DEFAULTS,**config}
    preflight={"compile":"passed"}
    try:
        prepared,_=execute(folder/"inputs"/source.name,folder/"preparation",pause=True,
                           **{k:params[k] for k in SYMBOLIC_KEYS})
        plan=read(prepared/"plan.json")
        preflight.update(recognition="partial" if plan["blockers"] or not plan["entry"].get("step") else "completed",
                         plan=(prepared/"plan.json").relative_to(folder).as_posix())
    except (OSError,ValueError,RuntimeError) as exc:
        preflight.update(recognition="failed",reason=str(exc))
    save_json(folder/"case.json", dict(created=now.isoformat(timespec="seconds"), source=source.name,
              spec=spec.name, status="ready", config=config.copy(), source_sha256=source_digest, spec_sha256=sha(doc),
              compile_check=check, preflight=preflight, requested_archive=str(archive.resolve()) if archive is not None else None))
    return folder


def update(folder, **values):
    meta = read(folder/"case.json")
    meta.update(values)
    save_json(folder/"case.json", meta)


def inputs(folder):
    meta=read(folder/"case.json")
    s,d=[folder/"inputs"/meta[k] for k in ("source","spec")]
    if sha(s.read_bytes()) != meta["source_sha256"] or sha(d.read_bytes()) != meta["spec_sha256"]:
        raise ValueError("案例输入快照已变动，请重新导入。")
    return s,d


def history(base=CASES):
    cases=[]
    for f in sorted(base.glob("*/case.json"), reverse=True):
        try:
            cases.append((f.parent,read(f)))
        except (ValueError,OSError):
            continue
    return cases


def note(folder, message):
    with (folder/"activity.txt").open("a",encoding="utf8") as file:
        file.write(datetime.now().strftime("%H:%M:%S")+"  "+message+"\n")


class RunTrace:
    """A timed operation ends at the next event in this sequential workflow."""
    def __init__(self,path,on_wait):
        self.path=path.resolve()
        self.on_wait=on_wait
        self.events=[]
        self.started=None

    def append(self,action,*,wait=False,**fields):
        now=monotonic()
        finishing=self.started is not None
        if finishing:
            self.events[-1]["elapsed_seconds"]=now-self.started
        self.started=now if wait else None
        self.events.append(dict(time=datetime.now().astimezone().isoformat(timespec="seconds"),action=action,**fields))
        save_json(self.path,self.events)
        if wait or finishing:
            self.on_wait((self.path,len(self.events)-1,now) if wait else None)


def collect_knowledge(src,spec,archive,folder,budget,phase):
    plan,evidence,summary=checked_archive(archive,src)
    phase("knowledge")
    g=build()
    ctx,audit=review(g,Lexicon(g),src,spec,archive,budget)
    md=(archive/"report.md").read_bytes()
    verified=audit["tool_review"].get("original_report") or {}
    if (verified.get("sha256") != sha(md) or audit["run_id"] != evidence["run_id"]
            or audit["description_sha256"] != sha(spec.read_bytes())):
        raise ValueError("图谱检索与本次符号证据的关联校验失败。")
    phase("publish")
    graph_nodes={key:g.nodes[key] for path in audit["knowledge_paths"].values() for edge in path
                 for key in (edge["start"],edge["end"]) if key in g.nodes}
    idx=evidence_index(archive,evidence,ctx,len(physical_lines(src.read_text(encoding="utf-8-sig"))))
    save_json(folder/"graph.json",ctx)
    save_json(folder/"retrieval.json",audit)
    save_json(folder/"nodes.json",graph_nodes)
    save(folder/"knowledge.md",report(ctx,audit))
    save_json(folder/"scope.json",analysis_scope(plan,evidence,summary))
    save_json(folder/"witnesses.json",idx)
    return evidence,ctx


def analyze(folder, archive=None, progress=lambda *args: None, stopped=lambda: False, *, on_wait=lambda wait:None):
    src, spec=inputs(folder)
    config={**DEFAULTS,**read(folder/"case.json")["config"]}
    entries = toolchain.load()
    trace=RunTrace(folder/"local_trace.json",on_wait)
    def phase(name,*args):
        progress(name,*args)
        if stopped():
            raise InterruptedError("已停止本次分析。")
        if name=="klee":
            trace.append("KLEE 符号执行",wait=True,status="开始")
        elif name=="tool_finished" and args[0]=="klee":
            _,status,detail=args
            label=TOOL_STATUS.get(status,status)
            result=detail.get("reason") or f"{detail['test_count']} 个测试模型"
            trace.append("KLEE 符号执行结束",status=label,result=f"{label} · {result}")
    try:
        update(folder,status="analyzing", reused=archive is not None)
        if archive is None:
            phase("prepare")
            os.environ.setdefault("SRH_GUI_CONTROL","1")
            edited=folder/"input_plan.json"
            archive,_=execute(src,folder/"symbolic",progress=phase,review=read(edited) if edited.is_file() else None,
                              tool_entries=entries, **{k:config[k] for k in SYMBOLIC_KEYS})
        archive=archive.resolve()
        evidence,ctx=collect_knowledge(src,spec,archive,folder,config["graph_bytes"],phase)
        update(folder,status="analyzed",archive=str(archive),tool_status=evidence["status"])
        note(folder,("复用同源符号归档" if read(folder/"case.json")["reused"] else "完成符号分析")
             +" · "+evidence["status"]+" · 图谱 "+str(len(ctx["checks"]))+" 项审查建议")
    except Exception as exc:
        if trace.started is not None:
            trace.append("已停止本地分析" if stopped() else "本地分析中断",reason=str(exc))
        update(folder,status="stopped" if stopped() else "failed",error=str(exc))
        note(folder,str(exc))
        raise
