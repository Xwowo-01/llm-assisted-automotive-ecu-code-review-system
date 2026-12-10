"""Build both desktop reports from the same recorded observations."""
from collections import defaultdict
from html import escape, unescape
from pathlib import Path
import re
from .path_conditions import compact_conditions, format_conditions
from .translation import TRANSLATION_VERSION
from .harness import step_calls, symbolic_objects

STATUS = {
    "stopped": "已停止",
    "completed": "已完成", "partial": "部分完成", "awaiting_review": "待复核",
    "unsupported": "不支持", "failed": "失败", "unavailable": "不可用",
    "timeout": "超时", "parse_failed": "解析失败", "compile_failed": "编译失败",
    "executed": "已执行", "model_mismatch": "输入模型不一致",
    "undefined_behavior_observed": "观测到未定义行为", "assertion_observed": "观测到断言失败",
}


def report_variables(plan):
    return {v["id"]: v for v in symbolic_objects(plan)}


def write_reports(folder, summary, evidence, plan):
    variables = report_variables(plan)
    samples = sorted(evidence["tools"]["klee"].get("samples", []), key=lambda row: row["test"])
    for zh, fragment in zip((True, False), render_reports(summary, evidence, plan)):
        report = ["# C 源码审查报告" if zh else "# C source review", markdown(fragment)]
        for sample in samples:
            current = sample.get("input_projection_version") == TRANSLATION_VERSION
            rows = sample.get("symbolic_input_constraints", []) if current else []
            section = markdown(sample_report(sample, variables, zh, rows, sample.get("raw_conjuncts") if current else None, plan))
            report.append(section)
        name = "report_zh.md" if zh else "report.md"
        (folder / name).write_text("\n\n".join(report) + "\n", encoding="utf8")


def concrete_value(obj):
    value = obj.get("value")
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, str) and "0x" in value.lower() and "p" in value.lower():
        return repr(float.fromhex(value))
    return str(value) if value is not None else "0x" + obj.get("little_endian_hex", "")


def model_report(sample, variables, plan, zh, line):
    line("具体测试输入" if zh else "Concrete test inputs", "h4")
    inputs = sample.get("inputs", {})
    for key, obj in inputs.items():
        name = variables.get(obj.get("variable_id"), {}).get("name", key)
        line(f"• {name} = {concrete_value(obj)}")
    for key, choice in plan.get("selection", {}).items():
        if choice.get("mode") == "fixed":
            name = key.split("/", 1)[-1].split("@", 1)[0]
            line(f"• {name} = {choice.get('value')} " + ("（配置固定值）" if zh else "(fixed by configuration)"))
    if not inputs and not any(s.get("mode") == "fixed" for s in plan.get("selection", {}).values()):
        line("没有记录的符号输入。" if zh else "No recorded symbolic input.")
    line("观测输出 · 同一组输入的模型值" if zh else "Observed outputs · values for this input model", "h4")
    if "model_outputs" not in sample:
        line("此归档未记录模型输出。" if zh else "This archive has no recorded model outputs.")
    elif not sample["model_outputs"]:
        line("本次未选择输出观测项。" if zh else "No output observations were selected.")
    for o in sample.get("model_outputs", []):
        name = o["name"] + ((" 返回值" if zh else " return") if o["role"] == "return" else "")
        if o.get("cycle") is not None:
            name += f"@{o['cycle']}"
        if o["status"] == "available":
            value = concrete_value(o)
        elif o["status"] == "observer_unavailable":
            value = "观测扩展不可用" if zh else "observer unavailable"
        else:
            value = "未取得模型值" if zh else "model value unavailable"
        line(f"• {name} = {value}")
    if sample.get("source_branches"):
        line("可定位的源码判断（符号路径顺序）" if zh else "Mapped source decisions in symbolic path order", "h4")
        for step in sample["source_branches"]:
            outcome = ("真" if step["taken"] else "假") if zh else str(step["taken"]).lower()
            line(f"• {step['function']} · L{step['line']}:{step['column']} · {step['condition']} → {outcome}")


def sample_report(sample, variables, zh, conditions, remaining, plan=None):
    parts = []

    def line(text, tag="p"):
        parts.append(f"<{tag}>{escape(text)}</{tag}>")

    ident = sample["test"]
    title = f"测试 {ident}" if zh else f"Test {ident}"
    if sample.get("fork_timeout"):
        title += "（分支求解超时）" if zh else " (fork query timed out)"
    parts.append(f'<h3><a name="selected-sample">{escape(title)}</a></h3>')
    model_report(sample, variables, plan or {}, zh, line)
    line("路径约束" if zh else "Path constraints", "h4")
    names = dict.fromkeys(variables[obj["variable_id"]]["name"] for obj in sample.get("inputs", {}).values()
                          if obj.get("variable_id") in variables)
    by_name = defaultdict(list)
    relations = []
    for cn, en in format_conditions(compact_conditions(conditions), sample, variables):
        boolean = re.fullmatch(r"([A-Za-z_]\w*(?:@\d+)?) is (true|false)", en)
        scalar = re.fullmatch(r"([A-Za-z_]\w*(?:@\d+)?) (==|!=|<=|>=|<|>) (-?[0-9.eE+-]+)", en)
        if boolean and boolean[1] in names:
            by_name[boolean[1]].append(("==", boolean[2]))
        elif scalar and scalar[1] in names:
            by_name[scalar[1]].append((scalar[2], scalar[3]))
        else:
            # Older archives can contain translated booleans inside joint conditions.
            relations.append(cn.replace(" 为真", " == true").replace(" 为假", " == false") if zh else
                             re.sub(r"\bis (true|false)\b", r"== \1", en))

    for name in names:
        if name not in by_name:
            continue
        limits = by_name[name]
        lower = next(((op, v) for op, v in limits if op in (">", ">=")), None)
        upper = next(((op, v) for op, v in limits if op in ("<", "<=")), None)
        pieces = []
        if lower and upper:
            left = "<" if lower[0] == ">" else "<="
            pieces.append(f"{lower[1]} {left} {name} {upper[0]} {upper[1]}")
        else:
            pieces.extend(f"{name} {op} {v}" for op, v in limits if op in (">", ">=", "<", "<="))
        pieces.extend(f"{name} {op} {v}" for op, v in limits if op in ("==", "!="))
        line("• " + " && ".join(pieces))
    for relation in dict.fromkeys(relations):
        line("• " + relation)
    if remaining:
        line(f"还有 {remaining} 项路径条件未能还原。" if zh else f"{remaining} path condition(s) could not be translated.")
    elif not by_name and not relations:
        if remaining == 0 and sample.get("error"):
            line("终止前未记录额外的输入约束。" if zh else "No additional input constraint was recorded before termination.")
        elif remaining == 0 and not names:
            line("本组没有符号输入。" if zh else "No symbolic inputs for this test.")
        elif remaining == 0:
            line("输入不限。" if zh else "Any input in the analysis domain.")
        else:
            line("无可用转译。" if zh else "Translation unavailable.")
    return "".join(parts)


def markdown(fragment):
    text = re.sub(r"<h([234])>", lambda m: "#" * int(m[1]) + " ", fragment)
    text = re.sub(r"</(?:p|h[234])>", "\n\n", text)
    return unescape(re.sub(r"<[^>]*>", "", text)).strip()


def diagnostic_message(row):
    message = row.get("message", "")
    if row["kind"] == "misra" and message.startswith("misra violation") and (
        "--rule-texts" in message or "rule-texts-file" in message or message == "misra violation"
    ):
        return ""
    return message


def render_reports(summary, evidence, plan, source_lines=()):
    reports = ([], [])

    def add(zh, en, tag="p"):
        for parts, text in zip(reports, (zh, en)):
            parts.append(f"<{tag}>{escape(str(text))}</{tag}>")

    tools = evidence["tools"]
    records = evidence["evidence"]
    name = Path(plan["original_path"]).name
    add(name, name, "h2")
    selection = plan.get("selection", {})
    selected = [v for v in plan["variables"] if selection.get(v["id"], {}).get("mode") == "symbolic"]
    symbols = [v["name"] for v in selected]
    add("符号化变量　" + ("、".join(symbols) or "无"), "Symbolic inputs   " + (", ".join(symbols) or "None"))
    entry = plan.get("entry", {})
    if entry.get("step") and entry.get("kind") != "main":
        calls = step_calls(plan)
        count = f"{entry['step']} × {calls}"
        if entry.get("init"):
            count = entry["init"] + " → " + count
        scope = "（@ 后为调用序号）" if calls > 1 else ""
        add("调用范围　" + count + scope, "Call scope   " + count + (" (@ marks the call number)" if calls > 1 else ""))
    for feed in plan.get("constant_feeds", []):
        assignment = f"{feed['target']} ← {feed['source']} ({feed['value']})"
        add(f"固定数据来源　第 {feed['line']} 行 · {assignment}", f"Fixed data source   L{feed['line']} · {assignment}")
    for reason in plan.get("blockers", []):
        add("输入限制　" + reason, "Input limitation   " + reason)
    places = tools["klee"].get("input_precision", {}).get("decimal_places", plan.get("budget", {}).get("klee_decimal_places"))
    if plan.get("budget", {}).get("symbolic_floats") is False:
        add("浮点输入符号化已关闭。", "Floating-input symbolization is off.")
    elif any(v.get("floating") for v in selected):
        precision = f"{places} 位小数" if places is not None else "源码精度"
        english = f"{places} decimal places" if places is not None else "source precision"
        add(f"KLEE 浮点输入　{precision}　·　运算沿用源码精度",
            f"KLEE floating inputs   {english} · arithmetic uses source precision")

    def section(key, zh, en):
        for parts, text in zip(reports, (zh, en)):
            parts.append(f'<h3><a name="{key}">{escape(text)}</a></h3>')

    diagnostics = [r for r in records if r["tool"] == "cppcheck" and r["kind"] in {"misra", "diagnostic"}]
    standard = " · MISRA C:2012" if any(r.get("rule", "").startswith("misra-c2012-") for r in diagnostics) else ""
    section("cppcheck", "静态检查" + standard, "Cppcheck" + standard)
    groups = defaultdict(set)
    for r in diagnostics:
        rule = r.get("rule") or r["message"]
        message = diagnostic_message(r)
        if r.get("source_line"):
            groups[(r["kind"], rule, message)].add(r["source_line"])
    for (kind, rule, message), locs in groups.items():
        if kind == "misra" and rule.startswith("misra-c2012-"):
            num = rule.removeprefix("misra-c2012-")
            titles = (f"规则 {num}", f"Rule {num}")
        else:
            titles = (rule, rule)
        links = [f'<a href="source-line:{n}">{n}</a>' if type(n) is int and n > 0 else escape(str(n))
                 for n in sorted(locs)]
        detail = " · " + escape(message) if message and message != rule else ""
        reports[0].append(f"<p>{escape(titles[0])}　·　第 {'、'.join(links)} 行{detail}</p>")
        reports[1].append(f"<p>{escape(titles[1])}  ·  lines {', '.join(links)}{detail}</p>")
    if not groups:
        if tools["cppcheck"]["status"] == "completed":
            add("未发现定位到源码的违规。", "No violations mapped to source.")
        else:
            add("无检查结果。", "No result available.")

    section("cbmc", "CBMC · 有界验证", "CBMC · Bounded verification")
    cbmc = tools.get("cbmc", {})
    tasks = cbmc.get("tasks") or summary.get("cbmc_tasks") or {}
    criteria = (("properties", "源码安全性质", "Source safety properties"),
                ("statements", "可执行语句", "Executable statements"),
                ("branches", "分支结果", "Branch outcomes"),
                ("coverage", "MC/DC 目标", "MC/DC goals"))
    if not tasks:
        state = cbmc.get("status", "unavailable")
        add(f"无可用验证结果（{STATUS.get(state, state)}）。", f"No verification results available ({state}).")
    for key, zh, en in criteria if tasks else ():
        task = tasks.get(key)
        if task is None:
            add(f"{zh}　未记录", f"{en}   Not recorded")
            continue
        status = task.get("status", "unavailable")
        if status not in {"completed", "partial"}:
            add(f"{zh}　{STATUS.get(status, status)}", f"{en}   {status}")
            continue
        counts = task.get("counts_by_location", {}).get("source", {})
        total = sum(counts.values())
        success, failure = ("SUCCESS", "FAILURE") if key == "properties" else ("satisfied", "failed")
        passed, failed = counts.get(success, 0), counts.get(failure, 0)
        outside = counts.get("unreferenced_static", 0)
        unknown = total - passed - failed - outside
        if key == "properties":
            details = [f"通过 {passed} 项，失败 {failed} 项", f"{passed} passed, {failed} failed"]
        elif total:
            fraction = f"{passed / total:.2%} ({passed}/{total})"
            details = [f"目标满足率 {fraction}", f"goals satisfied {fraction}"]
        else:
            details = ["无源码目标", "No source goals"]
        if outside:
            details[0] += f"，未引用静态函数内 {outside} 项"
            details[1] += f", {outside} in unreferenced static functions"
        if unknown:
            details[0] += f"，未判定 {unknown} 项"
            details[1] += f", {unknown} undetermined"
        if status == "partial":
            details[0] += "（部分完成）"
            details[1] += " (partial)"
        add(f"{zh}　{details[0]}", f"{en}   {details[1]}", "h4")
        # Records retain individual goals, including several on the same source line.
        # Old evidence predates goal_origin and contains only properties and MC/DC.
        for r in sorted((r for r in records if r["tool"] == "cbmc" and r["kind"] == key
                         and r.get("source_line") and r.get("goal_origin", "source") == "source"
                         and r.get("outcome") != success), key=lambda r: r["source_line"]):
            n = int(r["source_line"])
            link = f'<a href="source-line:{n}">{n}</a>'
            detail = escape(r["message"])
            unresolved = r.get("outcome") != failure
            labels = ("未判定", "Undetermined") if unresolved else (
                ("失败", "Failed") if key == "properties" else ("未满足", "Unsatisfied"))
            if r.get("outcome") == "unreferenced_static":
                labels = ("未引用静态函数", "Unreferenced static function")
            col = r.get("column")
            where_zh = f"第 {link} 行" + (f"第 {col} 列" if col else "")
            where_en = f"Line {link}" + (f", column {col}" if col else "")
            reports[0].append(f"<p>{where_zh} · {labels[0]} · {detail}</p>")
            reports[1].append(f"<p>{where_en} · {labels[1]} · {detail}</p>")

    klee = tools["klee"]
    statistics = klee.get("statistics") or summary.get("klee_statistics") or {}
    completed = statistics.get("completed paths")
    partial = statistics.get("partially completed paths")
    shown = len(klee.get("samples", []))
    if completed is not None and partial is not None:
        total = completed + partial
        zh = f"已探索路径 {total} 条"
        en = f"{total} explored paths"
        if partial:
            zh += f"（完整 {completed}，部分 {partial}）"
            en += f" ({completed} complete, {partial} partial)"
        if shown != total:
            zh += f" · 列出 {shown} 组测试"
            en += f" · {shown} tests listed"
    else:
        zh, en = f"已记录测试 {shown} 组", f"{shown} recorded tests"
    section("klee", "符号执行 · " + zh, "Symbolic execution · " + en)
    if any("model_outputs" in s for s in klee.get("samples", [])):
        add("每组用例的观测值由 KLEE 按该组具体输入求得；同一路径上其他输入的输出可能不同。",
            "Each observation is evaluated for the displayed KLEE input. Other inputs on that path can produce different outputs.")
    budget = plan.get("budget", {})
    timeout_lines = sorted({r["source_line"] for r in records if r["tool"] == "klee"
                            and r.get("source_line") and r.get("error_type") == "solver"
                            and "Query timed out (fork)" in r["message"]})
    if timeout_lines:
        locs = ", ".join(map(str, timeout_lines))
        duration = budget.get("klee_solver_seconds")
        add(f"第 {locs} 行分支求解超时" + (f"（单次 {duration} 秒）。" if duration else "。"),
            f"Fork query timed out at source line(s) {locs}" + (f" ({duration} s per query)." if duration else "."))
    reasons = klee.get("stop_reasons", [])
    if any("Generated-test budget reached" in r for r in reasons):
        add(f"达到测试上限（{shown} 组）。", f"Test generation limit reached ({shown} tests).")
    if any("HaltTimer" in r for r in reasons) or klee.get("status") == "timeout":
        add("符号执行达到运行时限。", "Symbolic execution reached its time limit.")
    missing = sum(s.get("translation_status") in ("partial", "unavailable") for s in klee.get("samples", []))
    if missing:
        add(f"{missing}/{shown} 组测试的路径条件未译全。", f"Path conditions incompletely translated for {missing}/{shown} tests.")
    if not shown:
        add("无路径数据。", "No path data available.")
    return tuple("".join(parts) for parts in reports)
