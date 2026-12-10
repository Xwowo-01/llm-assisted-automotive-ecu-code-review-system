"""Sequential review agent used by the workstation and the batch entry point."""
from datetime import datetime
import json
from pathlib import Path
from uuid import uuid4

from knowledge_graph.batch_retrieve import save,save_json
from . import engine, toolchain
from .agent_prompts import SELECTION,DECISIONS,decision_turn
from .agent_report import validate,markdown,string
from .agent_tools import EvidenceBook, GraphQuery, apply_case_inputs, encode, inventory, rerun_plan, selected, source_material

ACTIONS={"read_detail":"补读工具证据","rerun_klee":"调整参数重跑 KLEE","search_graph":"追加图谱检索","finalize":"提交中文报告"}
STAGES={"cppcheck":"Cppcheck 静态分析","cbmc":"CBMC 有界验证","klee":"KLEE 符号执行",
        "translation":"转译路径约束","report":"整理符号证据","knowledge":"知识图谱检索","publish":"归档图谱证据"}
STATUS={"completed":"已完成","partial":"部分完成","failed":"失败","unsupported":"超出分析范围",
        "unavailable":"不可用","awaiting_review":"待确认","not_run":"未执行","timeout":"超时","compile_failed":"工具编译失败"}


def complete(messages,key,timeout,*,base,model,provider,model_entries=None):
    payload=dict(model=model,messages=messages,stream=False,response_format={"type":"json_object"})
    if provider=="deepseek":
        payload.update(toolchain.deepseek_options(model_entries or {}),max_tokens=32768)
    data=toolchain.model_request(base,"chat/completions",key,timeout,payload)
    choice=data["choices"][0]
    if choice.get("finish_reason")=="length":
        raise ValueError("模型达到输出上限，未能给出完整决策。")
    content=choice["message"].get("content")
    if not string(content):
        if choice.get("finish_reason") in ("stop",None):content=""
        else:raise ValueError("模型未返回决策正文，服务结束原因："+str(choice.get("finish_reason")))
    return content,data.get("model",model),data.get("usage",{})


def obj_reply(reply):
    value=json.loads(reply)
    if not isinstance(value,dict):raise ValueError("需要一个 JSON 对象")
    return value


def review_case(folder,config,key=None,progress=lambda *args:None,stopped=lambda:False,transport=None,*,model_entries=None,on_wait=lambda wait:None):
    folder=Path(folder).resolve()
    config={**engine.DEFAULTS,**config}
    limit=config["action_limit"]
    if type(limit)!=int or not 1<=limit<=8:raise ValueError("动作上限必须在 1 至 8 之间")
    budget={k:config[k] for k in engine.SYMBOLIC_KEYS}
    dest=folder/"reviews"/(datetime.now().strftime("%Y%m%d_%H%M%S_")+uuid4().hex[:8])
    dest.mkdir(parents=True)
    trace=engine.RunTrace(dest/"trace.json",on_wait)
    def log(action,**fields):
        trace.append(action,**fields)
        progress(action)
    def check_stop():
        if stopped():raise InterruptedError("已停止本次审查")
    def phase(stage,*parts):
        check_stop()
        if stage=="folder":progress(stage,*parts)
        elif stage=="tool_finished":
            tool,state,detail=parts
            data=f"tool_{len(trace.events):03}_{tool}.json"
            save_json(dest/data,detail)
            if tool=="klee":out=f"{detail['test_count']} 个测试模型"
            elif tool=="cppcheck":out=f"{sum(detail['record_counts'].get(k,0) for k in ('misra','diagnostic'))} 条诊断"
            else:
                names={"properties":"性质","statements":"语句","branches":"分支","coverage":"MC/DC"}
                out="、".join(f"{names.get(k,k)} {STATUS.get(v.get('status'),v.get('status',''))}" for k,v in detail.get("tasks",{}).items())
            log(STAGES[tool],status=STATUS.get(state,state),result=" · ".join(filter(None,[STATUS.get(state,state),out,detail.get("reason")])),artifact=data)
        elif stage=="translation" and parts:return
        elif stage in STAGES:log(STAGES[stage],status="开始",wait=stage=="klee")
    call=0
    def ask(messages,action,**fields):
        nonlocal call
        check_stop()
        call+=1
        save_json(dest/f"request_{call:02}.json",messages)
        log(action,wait=True,model=model,parameters=model_parameters,**fields)
        if transport is None:
            reply,actual,usage=complete(messages,key,config["timeout"],base=base,model=model,provider=entries["provider"],model_entries=entries)
        else:
            reply,actual,usage=transport(messages,key,config["timeout"])
        check_stop()
        save_json(dest/f"response_{call:02}.json",dict(model=actual,usage=usage,content=reply))
        log("收到模型响应",model=actual,usage=usage)
        return reply,actual
    try:
        src,doc=engine.inputs(folder)
        meta=engine.read(folder/"case.json")
        if not meta.get("compile_check"):
            toolchain.compile_source(src.read_bytes(),src.name,toolchain.load()["compiler"])
        log("C11 编译检查",status="通过")
        prepared,_=engine.execute(src,dest/"preparation",pause=True,**budget)
        plan=engine.read(prepared/"plan.json")
        log("首轮分析参数",result="采用本次运行的分析参数配置",parameters=plan["budget"])
        manual_applied=False
        edited=folder/"input_plan.json"
        if edited.is_file():
            manual=engine.read(edited)
            if all(manual.get(k)==plan.get(k) for k in ("source_sha256","headers_sha256","implementation")):
                plan,reset=apply_case_inputs(src,dest/"preparation",plan,manual,budget)
                manual_applied=True
                if reset:
                    log("按当前配置更新输入模式",parameters={"原模式已不可用的输入":reset})
            else:
                log("原输入方案已过期",result="源码、头文件或分析器已变化，本次重新识别。")
        log("符号输入与输出观测识别",status="部分完成" if plan["blockers"] or not plan["entry"].get("step") else "完成")
        entries=model_entries or toolchain.load()
        base,model,key=toolchain.model_entry(entries,key)
        if entries["provider"]=="deepseek":
            options=toolchain.deepseek_options(entries)
            model_parameters={"思考模式":"开启" if options["thinking"]["type"]=="enabled" else "关闭"}
            if "reasoning_effort" in options:
                model_parameters["推理等级"]=options["reasoning_effort"]
        else:
            model_parameters={"推理设置":"本地服务默认"}
        source,sizes=source_material(src,doc)
        if manual_applied:
            log("采用案例已确认的输入与观测输出",parameters={"输入选择":plan["selection"],"观测输出":plan["observations"]})
        else:
            candidates=dict(inventory(plan,first_round=True),selection_origin="tool_defaults")
            selection_messages=[dict(role="system",content=SELECTION),dict(role="user",content=source+"\n候选与默认选择\n"+encode(candidates))]
            for attempt in range(2):
                action="重新请求模型选择符号输入与观测输出" if attempt else "请求模型选择符号输入与观测输出"
                reply,actual=ask(selection_messages,action)
                try:
                    choice=obj_reply(reply)
                    if not string(choice.get("reason")):raise ValueError("缺少选择理由")
                    if set(choice)!={"selection","observations","reason"}:raise ValueError("首轮仅接受 reason、selection 和 observations 字段")
                    plan=selected(plan,choice.get("selection"),choice.get("observations"))
                    log("模型已选择输入与观测输出",reason=choice["reason"],parameters={"输入选择":plan["selection"],"观测输出":plan["observations"]})
                    break
                except (ValueError,TypeError) as exc:
                    if attempt:
                        log("采用工具默认输入与观测输出",reason="模型两次选参未通过校验。"+str(exc),
                            parameters={"输入选择":plan["selection"],"观测输出":plan["observations"]})
                        break
                    selection_messages.extend([dict(role="assistant",content=reply),dict(role="user",content="请修正并返回完整选择。"+str(exc))])
        save_json(dest/"selected_plan.json",plan)
        archive,_=engine.execute(src,dest/"symbolic",review=plan,tool_entries=entries,progress=phase,**budget)
        ev,ctx=engine.collect_knowledge(src,doc,archive,dest,config["graph_bytes"],phase)
        log("首轮工具结果",parameters={k:STATUS.get(v["status"],v["status"]) for k,v in ev["tools"].items()},
            result=f"知识图谱返回 {len(ctx['checks'])} 项审查建议、{len(ctx.get('tool_supplements',[]))} 项工具补充。")
        book=EvidenceBook()
        baseline=book.symbolic(archive,src)
        graph=book.baseline(dest)
        klee_runs=[book.klee_run_scope(baseline)]
        save_json(dest/"initial_tools.json",dict(symbolic=baseline,knowledge=graph))
        log("首轮上下文已就绪",result="源码、需求、工具摘要与图谱依据已交给审查模型",artifact="initial_tools.json")
        scope=dict(symbolic=baseline,knowledge=graph,catalog=book.catalog(),input_options=inventory(plan)["inputs"],
                   output_candidates=inventory(plan)["output_candidates"])
        messages=[dict(role="system",content=DECISIONS),dict(role="user",content=source+"\n首轮上下文\n"+encode(scope))]
        save(dest/"initial_prompt.txt",DECISIONS+"\n\n"+messages[1]["content"])
        queries=None
        performed=set()
        def model_signature(p):
            return json.dumps([p["budget"],p["selection"],sorted(p["observations"])],sort_keys=True)
        explored={model_signature(plan)}
        previous_result=""
        for turn in range(1,limit+1):
            check_stop()
            last=turn==limit
            messages.append(dict(role="user",content=decision_turn(turn,limit,previous_result)))
            reply,actual=ask(messages,"等待模型决策",turn=f"{turn}/{limit}",status="进行中")
            messages.append(dict(role="assistant",content=reply))
            try:
                decision=obj_reply(reply)
                action=decision.get("action")
                reason=decision.get("reason")
                args=decision.get("parameters")
                if action not in ACTIONS or not string(reason) or not isinstance(args,dict):
                    raise ValueError("需要合法的 action、reason、parameters")
                gap=decision.get("gap",{})
                assessment=decision.get("assessment")
                if action!="finalize" and (not isinstance(gap,dict) or not all(string(gap.get(k)) for k in ("question","expected_evidence","stop_when"))):
                    raise ValueError("补充动作必须说明具体缺口、预期证据及停止条件（gap）")
                if last and action!="finalize":raise ValueError("最后一轮必须提交中文报告")
                delta={}
                if action=="rerun_klee" and isinstance(args.get("changes"),dict):
                    delta={k:f"{budget[k]} → {v}" for k,v in args["changes"].items() if k in budget}
                log(ACTIONS[action],turn=f"{turn}/{limit}",reason=reason,gap=gap,assessment=assessment,delta=delta,
                    parameters=args if action!="finalize" else {},status="执行中")
                signature=json.dumps([action,args],sort_keys=True,ensure_ascii=False)
                if signature in performed:raise ValueError("已执行过相同动作")
                if action=="finalize":
                    if set(args)!={"report"}:raise ValueError("finalize 需要 report")
                    obj=validate(args["report"],sizes,(book.evidence,book.knowledge),book.examples)
                    obj.update(language="zh-CN",schema="automil-review/2",original_requirements=doc.read_bytes().decode("utf-8-sig"))
                    obj["tool_scope"]=dict(baseline_run=baseline["run"],cbmc_tasks=baseline["cbmc_tasks"],
                                           baseline_status=baseline["tools"],klee_runs=klee_runs)
                    check_stop()
                    save_json(dest/"review.json",obj)
                    save(dest/"review.md",markdown(obj))
                    cited={r for f in [*obj["findings"],*obj["actual_logic"]] for k in ("evidence_refs","knowledge_refs") for r in f.get(k,[])}
                    save_json(dest/"references.json",{r:book.evidence.get(r,book.knowledge.get(r)) for r in cited})
                    log("报告已生成",model=actual,result=f"{len(obj['findings'])} 项发现，{len(obj['requirements'])} 项需求核对")
                    engine.update(folder,status="analyzed",archive=str(archive),tool_status=ev["status"],reused=False)
                    save_json(folder/"latest_review.json",dict(directory=dest.name,model=actual,archive=str(archive),schema=2))
                    return dest
                if action=="read_detail":
                    page=args.get("page")
                    if set(args)!={"page"}:raise ValueError("read_detail 仅接受 page")
                    result={"page":page,"content":book.detail(page)}
                    summary=f"已返回 {page}（{len(result['content'])} 字符）"
                elif action=="search_graph":
                    if "query" not in args or set(args)-{"query","asil"}:raise ValueError("search_graph 接受 query 和可选的 asil")
                    queries=queries or GraphQuery()
                    result=queries.search(**args)
                    book.knowledge.update(result["matches"])
                    book.knowledge.update(result["sources"])
                    book.knowledge.update({c["id"]:c for c in result["checks"]})
                    summary=f"命中 {len(result['matches'])} 个实体、{len(result['checks'])} 项审查建议、{len(result['method_ratings'])} 条分级方法依据"
                else:
                    next_budget,next_plan=rerun_plan(src,dest/f"round_{turn}",plan,budget,args)
                    fingerprint=model_signature(next_plan)
                    if fingerprint in explored:raise ValueError("该组 KLEE 参数、输入和观测已经运行过")
                    extra,_=engine.execute(src,dest/f"round_{turn}"/"symbolic",review=next_plan,tool_entries=entries,
                                           klee_only=True,progress=phase,**next_budget)
                    prefix=f"r{turn}."
                    result=book.symbolic(extra,src,prefix)
                    result.update(archive=extra.relative_to(dest).as_posix(),catalog=book.catalog())
                    klee_runs.append(book.klee_run_scope(result))
                    budget,plan=next_budget,next_plan
                    explored.add(fingerprint)
                    summary=f"KLEE {STATUS.get(result['tools']['klee'],result['tools']['klee'])}，取得 {result['test_count']} 个测试模型"
                performed.add(signature)
                previous_result=summary
                save_json(dest/f"action_{turn:02}.json",result)
                log("动作结果",turn=f"{turn}/{limit}",result=summary,artifact=f"action_{turn:02}.json")
                # Keep long graph sources and supplemental evidence addressable by page.
                body=encode(result)
                if len(body)>10000:
                    group=f"action{turn}"
                    book.add_pages(group,body)
                    body=encode({"result":summary,"excerpt":body[:7500],"full_pages":{group:book.ranges[group]},"catalog":book.catalog()})
                messages.append(dict(role="user",content="本地工具返回\n"+body))
            except (ValueError,TypeError,KeyError) as exc:
                log("动作未通过校验",turn=f"{turn}/{limit}",reason=str(exc))
                if last:raise ValueError("动作预算已用尽，报告未发布。"+str(exc)) from exc
                messages.append(dict(role="user",content="该动作未完成，已计入预算。请依据错误修正或提交报告："+str(exc)))
    except Exception as exc:
        log("审查中断",reason=str(exc))
        raise
