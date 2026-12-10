"""Publication contract and Chinese Markdown rendering for a completed review."""
import re

SEVERITY={"high":"高","medium":"中","low":"低"}
KIND={"functional_mismatch":"功能需求偏差","coding_rule":"编码规则","c_defect":"C 代码缺陷"}
STATUS={"supported":"有依据","contradicted":"与实现矛盾","undetermined":"待确认"}
TOOL_STATUS={"completed":"已完成","partial":"部分完成","failed":"失败","unavailable":"不可用","unsupported":"受限",
             "timeout":"超时","awaiting_review":"待确认","not_run":"未执行","compile_failed":"编译失败"}


def string(value):
    return isinstance(value,str) and bool(value.strip())


def validate(obj,sizes,allowed,examples=()):
    if not isinstance(obj,dict) or not string(obj.get("summary")):
        raise ValueError("缺少总体概述")
    def coordinates(row,field,limit,required=False):
        refs=row.get(field)
        if (not isinstance(refs,list) or (required and not refs)
                or any(type(n)!=int or not 1<=n<=limit for n in refs)):
            raise ValueError("无效 coordinates："+field)
    def refs(row,field,valid):
        items=row.get(field)
        if not isinstance(items,list) or any(not isinstance(i,str) or i not in valid for i in items):
            raise ValueError("引用不存在："+field)
    def fields(row,names):
        if not isinstance(row,dict) or not all(string(row.get(k)) for k in names):
            raise ValueError("审查条目缺少内容："+", ".join(names))
    for field in ("requirements","findings","open_questions","limitations"):
        if not isinstance(obj.get(field),list):raise ValueError("需要列表："+field)
    for r in obj["requirements"]:
        fields(r,("behavior","reason"))
        coordinates(r,"description_lines",sizes[1],True)
        coordinates(r,"source_lines",sizes[0])
        if r.get("status") not in STATUS:raise ValueError("需求核对状态无效")
    if sizes[1] and not obj["requirements"]:raise ValueError("缺少原始说明的需求核对")
    for f in obj["findings"]:
        fields(f,("issue","trigger","effect","suggested_change","verification","priority_reason"))
        if f.get("severity") not in SEVERITY or f.get("kind") not in KIND:raise ValueError("问题等级或类型无效")
        coordinates(f,"source_lines",sizes[0],True)
        coordinates(f,"description_lines",sizes[1],f["kind"]=="functional_mismatch")
        refs(f,"evidence_refs",allowed[0])
        refs(f,"knowledge_refs",allowed[1])
    if not isinstance(obj.get("actual_logic"),list) or not obj["actual_logic"]:
        raise ValueError("缺少源码实际执行逻辑")
    for r in obj["actual_logic"]:
        fields(r,("behavior",))
        coordinates(r,"source_lines",sizes[0],True)
        refs(r,"evidence_refs",allowed[0])
        if r.get("basis") not in ("source","model_example") or (r["basis"]=="model_example" and not set(r["evidence_refs"]).intersection(examples)):
            raise ValueError("模型例证需要具体 KLEE 测试编号")
    if not re.search(r"[\u3400-\u9fff]",obj["summary"]):raise ValueError("请使用中文撰写报告")
    if any(not string(v) for key in ("open_questions","limitations") for v in obj[key]):
        raise ValueError("待确认项与分析局限应为文本列表")
    obj["findings"].sort(key=lambda f:tuple(SEVERITY).index(f["severity"]))
    return obj


def markdown(obj):
    lines=["# 汽车电控 C 代码审查报告","","## 总体概述","",obj["summary"],"","## 原始需求",""]
    # The literal block preserves headings, punctuation and sample code in supplied documents.
    doc=obj["original_requirements"].replace("\r\n","\n").replace("\r","\n")
    fence="`"*(max([2,*[len(x) for x in re.findall(r"`+",doc)]])+1)
    lines.extend([fence,doc,fence,"","## 代码实际逻辑",""])
    def loc(r):
        return "、".join(str(p)+str(n) for k,p in (("source_lines","S"),("description_lines","D")) for n in r.get(k,[]))
    for i,r in enumerate(obj["actual_logic"],1):
        basis="源码" if r["basis"]=="source" else "KLEE 模型例证"
        lines.append(f"{i}. {r['behavior']}（{basis} · {loc(r)}{' · '+', '.join(r['evidence_refs']) if r['evidence_refs'] else ''}）")
    lines.extend(["","## 按重要性排序的审查发现",""])
    if not obj["findings"]:lines.append("在本次审查范围内未形成有依据的缺陷条目。")
    for i,f in enumerate(obj["findings"],1):
        lines.extend([f"### F{i:02} · {SEVERITY[f['severity']]} · {f['issue']}","",f"{KIND[f['kind']]} · {loc(f)}",""])
        for k,title in (("priority_reason","排序依据"),("trigger","触发条件"),("effect","影响"),("suggested_change","建议修改"),("verification","验证方法")):
            lines.extend([f"**{title}**　{f[k]}",""])
        if f["evidence_refs"] or f["knowledge_refs"]:lines.extend(["证据与知识引用　"+", ".join(f["evidence_refs"]+f["knowledge_refs"]),""])
    lines.extend(["","## 需求逐项核对",""])
    for r in obj["requirements"]:
        lines.extend([f"- **{STATUS[r['status']]}**　{loc(r)}　{r['behavior']}　{r['reason']}"])
    for key,title in (("open_questions","待确认项"),("limitations","分析局限")):
        lines.extend(["","## "+title,""])
        lines.extend(["- "+x for x in obj[key]] or ["无已记录项。"])
    if scope:=obj.get("tool_scope"):
        lines.extend(["","## 工具归档记录","","以下统计由工作站读取本次归档生成。","",
                      "首轮 CBMC 运行　"+scope["baseline_run"],""])
        names={"properties":"性质","statements":"语句","branches":"分支","coverage":"MC/DC"}
        stats=scope.get("cbmc_tasks") or {}
        for k,task in stats.items():
            counts=(task.get("counts_by_location") or {}).get("source",{})
            labels={"satisfied":"已覆盖","failed":"未覆盖","SUCCESS":"通过","FAILURE":"失败","UNKNOWN":"未知"}
            outcomes="，".join(f"{labels.get(name,name)} {n}" for name,n in counts.items()) or "无源码目标统计"
            state=task.get("status","")
            lines.append(f"- {names.get(k,k)} · {TOOL_STATUS.get(state,state)} · {outcomes}")
        if not stats:lines.append("本轮没有 CBMC 子项统计。")
        lines.extend(["","KLEE 运行",""])
        for r in scope["klee_runs"]:
            lines.append(f"- {r['run']} · {r['cycles']} 周期 · {r['tests']} 个测试 · {TOOL_STATUS.get(r['status'],r['status'])}")
            if r.get("symbolic_entry_states"):
                lines.append("  - 按运行前态符号化的文件级变量　"+"、".join(r["symbolic_entry_states"]))
    return "\n".join(lines)+"\n"
