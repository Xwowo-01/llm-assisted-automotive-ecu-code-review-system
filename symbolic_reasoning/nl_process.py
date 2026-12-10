# -*- coding: utf-8 -*-
"""把三种工具的原始结果处理成英文自然语言（供 LLM 与 GUI 展示）"""
import re

# 常见 MISRA C:2012 规则 → 简短英文说明（用于更自然的描述）
MISRA_RULE_TEXT = {
    'misra-c2012-2.2': 'there shall be no dead code',
    'misra-c2012-8.4': 'a compatible declaration shall be visible when an object/function with external linkage is defined',
    'misra-c2012-8.7': 'functions/objects should not be defined with external linkage if referenced in only one translation unit',
    'misra-c2012-10.4': 'both operands of an operator shall have the same essential type category',
    'misra-c2012-15.1': 'the goto statement should not be used',
    'misra-c2012-15.5': 'a function should have a single point of exit',
    'misra-c2012-15.6': 'the body of an iteration/selection statement shall be a compound statement',
    'misra-c2012-15.7': 'all if...else if constructs shall be terminated with an else',
    'misra-c2012-17.7': 'the value returned by a non-void function shall be used',
}

# 常见 MISRA C:2012 规则 → 中文说明
MISRA_RULE_TEXT_ZH = {
    'misra-c2012-2.2': '不应存在死代码',
    'misra-c2012-8.4': '外部链接的对象/函数在定义时应有可见的兼容声明',
    'misra-c2012-8.7': '仅在一个翻译单元中引用的函数/对象不应以外部链接定义',
    'misra-c2012-10.4': '运算符两侧操作数应具有相同的基本类型类别',
    'misra-c2012-15.1': '不应使用 goto 语句',
    'misra-c2012-15.5': '函数应只有一个退出点',
    'misra-c2012-15.6': '迭代/选择语句体应为复合语句（加花括号）',
    'misra-c2012-15.7': '所有 if...else if 结构应以 else 结尾',
    'misra-c2012-17.7': '非 void 函数的返回值应被使用',
}


# ---------------- cppcheck ----------------
def parse_cppcheck(output):
    """解析 cppcheck --template 输出为违规列表"""
    violations = []
    pat = re.compile(r'^(.*):(\d+):(\d+):\s*\[([^\]]+)\]\s*(\w+):\s*(.*)$')
    for line in output.splitlines():
        m = pat.match(line.strip())
        if not m:
            continue
        file, ln, col, rule_id, severity, message = m.groups()
        violations.append({
            'file': file.strip(), 'line': int(ln), 'column': int(col),
            'rule': rule_id, 'severity': severity, 'message': message.strip(),
        })
    return violations


def cppcheck_to_en(violations):
    """违规 → 英文自然语言句子列表"""
    out = []
    for v in violations:
        rule = v['rule']
        txt = MISRA_RULE_TEXT.get(rule.lower())
        desc = (' (%s)' % txt) if txt else ''
        out.append('  - Line %-4d [%-22s %-8s] %s%s' % (
            v['line'], rule.upper(), v['severity'], v['message'], desc))
    return out


# ---------------- CBMC ----------------
_OBL_RE = re.compile(
    r"\[([^\]]+)\]\s+file\s+(.+?)\s+line\s+(\d+)\s+function\s+(\S+)\s+"
    r"(MC/DC independence condition|decision/condition|decision|condition)\s+"
    r"'([^']*)'(?:\s+(true|false))?\s*:\s*(SATISFIED|FAILED)"
)


def _is_internal_check(cond):
    """CBMC 注入的安全检查（指针/溢出：__CPROVER_* / IS_INVALID_POINTER / NULL / overflow）"""
    return ('__CPROVER' in cond) or ('IS_INVALID_POINTER' in cond) or ('NULL' in cond) or ('overflow' in cond)


def parse_cbmc(output):
    """解析 MC/DC 覆盖输出（含行号/条件/真值，区分用户逻辑与 CBMC 内部指针检查）"""
    cov = {'covered': None, 'total': None, 'pct': None, 'items': []}
    m = re.search(r'\*\*\s*(\d+)\s+of\s+(\d+)\s+covered\s*\(([\d.]+)%\)', output)
    if m:
        cov['covered'], cov['total'], cov['pct'] = int(m.group(1)), int(m.group(2)), float(m.group(3))
    for line in output.splitlines():
        lm = _OBL_RE.match(line.strip())
        if not lm:
            continue
        target, _path, ln, func, kind, cond, tf, status = lm.groups()
        cov['items'].append({
            'target': target, 'line': int(ln), 'function': func,
            'kind': kind, 'condition': cond.strip(), 'truth': tf or '',
            'status': status, 'internal': _is_internal_check(cond),
        })
    # 用户逻辑义务 vs CBMC 内部指针检查
    user = [i for i in cov['items'] if not i['internal']]
    internal = [i for i in cov['items'] if i['internal']]
    cov['user_covered'] = sum(1 for i in user if i['status'] == 'SATISFIED')
    cov['user_total'] = len(user)
    cov['internal_failed'] = sum(1 for i in internal if i['status'] == 'FAILED')
    cov['internal_total'] = len(internal)
    return cov


def _short_cond(cond, max_len=56):
    cond = cond.strip()
    return cond if len(cond) <= max_len else cond[:max_len - 3] + '...'


def cbmc_to_en(cov):
    """覆盖 → 英文自然语言（区分用户逻辑 MC/DC 与 CBMC 内部指针检查）"""
    out = []
    if not cov.get('total'):
        out.append('  MC/DC coverage result not available.')
        return out
    items = cov.get('items', [])
    u_total = cov.get('user_total', 0)
    u_covered = cov.get('user_covered', 0)
    if u_total:
        out.append('  MC/DC coverage (user logic): %d of %d obligations satisfied (%.1f%%).' % (
            u_covered, u_total, 100.0 * u_covered / u_total))
    if cov.get('nondet_static'):
        sv = cov.get('static_vars', [])
        out.append('  Note: CBMC --nondet-static symbolized ALL static state variables: %s' % (', '.join(sv) if sv else '(none)'))
    failed_user = [i for i in items if (not i.get('internal')) and i['status'] == 'FAILED']
    if failed_user:
        out.append('  Uncovered logic obligations (%d):' % len(failed_user))
        for i in failed_user:
            tf = (' [%s]' % i['truth']) if i['truth'] else ''
            out.append('    - Line %-4d %s%s' % (i['line'], _short_cond(i['condition']), tf))
    n_int_failed = cov.get('internal_failed', 0)
    n_int = cov.get('internal_total', 0)
    if n_int:
        out.append('  Pointer-safety checks (CBMC-injected): %d of %d not covered.' % (n_int_failed, n_int))
        out.append('    (expected - the harness passes valid pointers, so "invalid pointer" paths are unreachable)')
    return out


# ---------------- KLEE ----------------
_BOUND_RE = re.compile(r'^(.*?)\s*(>=|<=|>|<)\s*(-?\d+(?:\.\d+)?(?:e[+-]?\d+)?)\s*\((signed|unsigned)\)$')


def _lower_tighter(v1, op1, v2, op2):
    """下界 (X op1 v1) 是否比 (X op2 v2) 更紧"""
    if v1 != v2:
        return v1 > v2
    return op1 == '>' and op2 == '>='


def _upper_tighter(v1, op1, v2, op2):
    """上界 (X op1 v1) 是否比 (X op2 v2) 更紧"""
    if v1 != v2:
        return v1 < v2
    return op1 == '<' and op2 == '<='


def _simplify_bounds(conds):
    """区间化简：同一左侧表达式的多个边界合并/去冗余
    （X>=0 && X>250 -> X>250；E<=0 && E>=0 -> E==0）"""
    groups = {}
    for idx, c in enumerate(conds):
        m = _BOUND_RE.match(c.strip())
        if m:
            lhs, op, vs = m.group(1).strip(), m.group(2), m.group(3)
            groups.setdefault(lhs, []).append((idx, op, float(vs), vs))
    if not groups:
        return conds
    drop = set()
    replace = {}
    for lhs, items in groups.items():
        if len(items) <= 1:
            continue
        lbest = ubest = None
        for idx, op, v, vs in items:
            if op in ('>', '>='):
                if lbest is None or _lower_tighter(v, op, lbest[1], lbest[2]):
                    lbest = (idx, v, op, vs)
            else:
                if ubest is None or _upper_tighter(v, op, ubest[1], ubest[2]):
                    ubest = (idx, v, op, vs)
        # 最紧下界与最紧上界同值且为闭区间 => 等值
        if (lbest and ubest and lbest[1] == ubest[1]
                and lbest[2] == '>=' and ubest[2] == '<='):
            anchor = min(idx for idx, _, _, _ in items)
            for idx, _, _, _ in items:
                drop.add(idx)
            replace[anchor] = '%s == %s' % (lhs, lbest[3])
        else:
            keep = set()
            if lbest:
                keep.add(lbest[0])
            if ubest:
                keep.add(ubest[0])
            for idx, _, _, _ in items:
                if idx not in keep:
                    drop.add(idx)
    out = []
    for idx, c in enumerate(conds):
        if idx in replace:
            out.append(replace[idx])
        elif idx not in drop:
            out.append(c)
    return out


SIGN_COL = 40   # 符号标注对齐列（稍远处）；超长条件仅留一个空格


def _align_signs(conds, col=SIGN_COL):
    """把带 (signed)/(unsigned) 标注的条件，按固定列对齐标注；超长条件仅留一个空格"""
    out = []
    for c in conds:
        if '\t(' in c:
            body, sign = c.rsplit('\t', 1)
            pad = col - len(body)
            if pad < 1:
                pad = 1
            out.append(body + ' ' * pad + sign)
        else:
            out.append(c)
    return out


def _split_top(s, sep=' and '):
    """按顶层（括号深度为 0）分隔符拆分，避免拆开 not(...) 内部"""
    parts = []
    depth = 0
    cur = ''
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth = max(0, depth - 1)
        if depth == 0 and s.startswith(sep, i):
            parts.append(cur.strip())
            cur = ''
            i += len(sep)
            continue
        cur += ch
        i += 1
    parts.append(cur.strip())
    return parts


def klee_to_en(test_cases, path_constraints):
    """符号执行结果 → 英文自然语言"""
    out = []
    by_ktest = {pc['ktest']: pc for pc in path_constraints}
    if not test_cases:
        out.append('  No symbolic test cases generated.')
        return out
    out.append('  %d symbolic path(s) explored.' % len(test_cases))
    for i, tc in enumerate(test_cases, 1):
        kt = tc['ktest']
        out.append('')
        out.append('  Path %d  [%s]' % (i, kt))
        if tc.get('vars'):
            out.append('    inputs:')
            for k in sorted(tc['vars']):
                out.append('      - %s = %s' % (k, tc['vars'][k]))
        else:
            out.append('    inputs: (none)')
        pc = by_ktest.get(kt)
        if pc and pc.get('english'):
            conds = _align_signs(_simplify_bounds(_split_top(pc['english'])))
            out.append('    path condition:')
            for j, c in enumerate(conds, 1):
                out.append('      %2d) %s' % (j, c))
        else:
            out.append('    path condition: (unavailable)')
    return out


# ---------------- 汇总 ----------------
def build_report(evidence):
    """生成整份英文自然语言报告"""
    lines = []
    lines.append('=== Symbolic Reasoning Report ===')
    lines.append('')
    lines.append('## 1. Static Analysis (MISRA C:2012)')
    n = len(evidence.get('static_violations', []))
    if n:
        lines.append('  %d violation(s) detected.' % n)
        lines += cppcheck_to_en(evidence['static_violations'])
    else:
        lines.append('  No static violations detected.')
    lines.append('')
    lines.append('## 2. Coverage Analysis (MC/DC)')
    lines += cbmc_to_en(evidence.get('coverage', {}))
    lines.append('')
    lines.append('## 3. Symbolic Execution (KLEE)')
    lines += klee_to_en(evidence.get('symbolic', {}).get('test_cases', []),
                        evidence.get('symbolic', {}).get('path_constraints', []))
    lines.append('')
    lines.append('## 4. Summary')
    _cov = evidence.get('coverage', {})
    u_total = _cov.get('user_total')
    u_cov = _cov.get('user_covered')
    mcdc = ('%d/%d' % (u_cov, u_total)) if u_total else 'N/A'
    summary = ['%d static violation(s)' % n,
               'MC/DC %s (user logic)' % mcdc,
               '%d symbolic path(s)' % len(evidence.get('symbolic', {}).get('test_cases', []))]
    lines.append('  Findings: ' + ', '.join(summary) + '.')
    return '\n'.join(lines)


# ---------------- 中文概览 ----------------
def cppcheck_to_zh(violations):
    """违规 → 中文自然语言"""
    out = []
    for v in violations:
        rule = v['rule']
        txt = MISRA_RULE_TEXT_ZH.get(rule.lower())
        desc = ('（%s）' % txt) if txt else ''
        out.append('  - 行 %-4d [%-22s %-8s] %s%s' % (
            v['line'], rule.upper(), v['severity'], v['message'], desc))
    return out


def cbmc_to_zh(cov):
    """覆盖 → 中文自然语言"""
    out = []
    if not cov.get('total'):
        out.append('  MC/DC 覆盖结果不可用。')
        return out
    items = cov.get('items', [])
    u_total = cov.get('user_total', 0)
    u_covered = cov.get('user_covered', 0)
    if u_total:
        out.append('  用户逻辑 MC/DC 覆盖率：%d / %d（%.1f%%）。' % (u_covered, u_total, 100.0 * u_covered / u_total))
    failed_user = [i for i in items if (not i.get('internal')) and i['status'] == 'FAILED']
    if failed_user:
        out.append('  未覆盖的逻辑义务（%d 条）：' % len(failed_user))
        for i in failed_user:
            tf = (' [%s]' % i['truth']) if i['truth'] else ''
            out.append('    - 行 %-4d %s%s' % (i['line'], _short_cond(i['condition']), tf))
    n_int_failed = cov.get('internal_failed', 0)
    n_int = cov.get('internal_total', 0)
    if n_int:
        out.append('  指针安全检查（CBMC 注入）：%d / %d 未覆盖。' % (n_int_failed, n_int))
        out.append('    （符合预期——harness 传入的是有效指针，"非法指针"路径不可达）')
    if cov.get('nondet_static'):
        sv = cov.get('static_vars', [])
        out.append('  说明：CBMC --nondet-static 符号化了所有静态状态变量：%s' % (', '.join(sv) if sv else '(无)'))
    return out


def klee_to_zh(test_cases, path_constraints):
    """符号执行结果 → 中文自然语言"""
    out = []
    by_ktest = {pc['ktest']: pc for pc in path_constraints}
    if not test_cases:
        out.append('  未生成符号测试用例。')
        return out
    out.append('  共探索 %d 条符号路径。' % len(test_cases))
    for i, tc in enumerate(test_cases, 1):
        kt = tc['ktest']
        out.append('')
        out.append('  路径 %d  [%s]' % (i, kt))
        if tc.get('vars'):
            out.append('    输入:')
            for k in sorted(tc['vars']):
                out.append('      - %s = %s' % (k, tc['vars'][k]))
        else:
            out.append('    输入: (无)')
        pc = by_ktest.get(kt)
        if pc and pc.get('english'):
            conds = _align_signs(_simplify_bounds(_split_top(pc['english'])))
            out.append('    路径条件:')
            for j, c in enumerate(conds, 1):
                out.append('      %2d) %s' % (j, c))
        else:
            out.append('    路径条件: (不可用)')
    return out


def build_report_zh(evidence):
    """生成整份中文概览报告"""
    lines = []
    lines.append('=== 符号推理审查报告 ===')
    lines.append('')
    lines.append('## 1. 静态分析（MISRA C:2012）')
    n = len(evidence.get('static_violations', []))
    if n:
        lines.append('  检测到 %d 条违规。' % n)
        lines += cppcheck_to_zh(evidence['static_violations'])
    else:
        lines.append('  未检测到静态违规。')
    lines.append('')
    lines.append('## 2. 覆盖率分析（MC/DC）')
    lines += cbmc_to_zh(evidence.get('coverage', {}))
    lines.append('')
    lines.append('## 3. 符号执行（KLEE）')
    lines += klee_to_zh(evidence.get('symbolic', {}).get('test_cases', []),
                        evidence.get('symbolic', {}).get('path_constraints', []))
    lines.append('')
    lines.append('## 4. 总结')
    _cov = evidence.get('coverage', {})
    u_total = _cov.get('user_total')
    u_cov = _cov.get('user_covered')
    mcdc = ('%d/%d' % (u_cov, u_total)) if u_total else 'N/A'
    summary = ['%d 条静态违规' % n,
               'MC/DC %s（用户逻辑）' % mcdc,
               '%d 条符号路径' % len(evidence.get('symbolic', {}).get('test_cases', []))]
    lines.append('  发现：' + '，'.join(summary) + '。')
    return '\n'.join(lines)
