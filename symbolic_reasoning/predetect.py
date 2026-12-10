# -*- coding: utf-8 -*-
"""预检测：在 KLEE 真正执行前，检测代码是否有 main、是否用 float 等特征"""
import os
import re


def read_code(c_file):
    with open(c_file, encoding='utf-8', errors='ignore') as f:
        return f.read()


def _strip_comments(txt):
    txt = re.sub(r'/\*.*?\*/', '', txt, flags=re.DOTALL)
    txt = re.sub(r'//[^\n]*', '', txt)
    return txt


def detect_bool_vars(c_code):
    """找出 bool 类型的变量名（用于 SMT 翻译时把 X & 1 简化成 X）"""
    names = set()
    for m in re.finditer(r'\bbool\s+(\*?\s*[A-Za-z_]\w*)\s*([;,)\[=])', c_code):
        names.add(m.group(1).replace('*', '').strip())
    return sorted(names)


def detect_static_vars(c_code):
    """所有 static 变量（文件级 + 函数内局部），返回 [(name, scope)]，scope ∈ {'file','local'}。
    CBMC --nondet-static 会符号化两者；KLEE harness 只能从 main 符号化文件级。"""
    seen = set()
    for m in re.finditer(r'^([ \t]*)static\b[^;{]*?\b([A-Za-z_]\w*)\s*([=;\[,]|$)', c_code, re.MULTILINE):
        indent, name = m.group(1), m.group(2)
        scope = 'file' if indent == '' else 'local'
        seen.add((name, scope))
    return sorted(seen)


def is_written(c_code, name):
    """判断标识符是否被赋值（= / ++ / -- / 取址），用于区分状态变量 vs 只读常量"""
    n = re.escape(name)
    return bool(
        re.search(r'\b%s\s*=(?!=)' % n, c_code) or
        re.search(r'\b%s\s*(\+\+|--)' % n, c_code) or
        re.search(r'&\s*%s\b' % n, c_code)
    )


def detect(c_file):
    """检测 C 代码特征，返回 dict"""
    txt = read_code(c_file)
    clean = _strip_comments(txt)
    has_main = bool(re.search(r'\bmain\s*\(', clean))
    has_float = bool(re.search(r'\bfloat\b', clean))
    has_double = bool(re.search(r'\bdouble\b', clean))
    has_stdint = bool(re.search(r'#\s*include\s*[<"]stdint\.h', clean))
    has_stdbool = bool(re.search(r'#\s*include\s*[<"]stdbool\.h', clean))
    public_funcs = _extract_public_functions(clean)
    return {
        'file': os.path.basename(c_file),
        'has_main': has_main,
        'has_float': has_float,
        'has_double': has_double,
        'has_stdint': has_stdint,
        'has_stdbool': has_stdbool,
        'public_functions': public_funcs,   # [{'name','return','params','signature'}]
        'lines': txt.count('\n') + 1,
        'klee_ready': has_main and not has_float and not has_double,
    }


CONTROL_KEYWORDS = {'if', 'for', 'while', 'switch', 'return', 'else', 'do', 'sizeof',
                    'case', 'break', 'continue', 'goto'}


def _extract_public_functions(clean):
    """提取非 static 的函数定义（返回签名信息），排除控制流关键字与 static/inline"""
    funcs = []
    pat = re.compile(r'^\s*([\w\s\*]+?)\s+(\w+)\s*\(([^)]*)\)\s*\{', re.MULTILINE)
    for m in pat.finditer(clean):
        ret = m.group(1).strip()
        name = m.group(2)
        if name in CONTROL_KEYWORDS:
            continue
        if re.search(r'\b(static|inline)\b', ret):
            continue
        params = m.group(3).strip()
        funcs.append({
            'name': name,
            'return': ret,
            'params': params,
            'signature': '%s %s(%s)' % (ret, name, params),
        })
    return funcs


def pick_entry_function(detect_result):
    """自动挑选“入口函数”：优先 Run/Update/Process/Main 命名，否则第一个公开函数"""
    funcs = detect_result.get('public_functions', [])
    if not funcs:
        return None
    for keyword in ('Run', 'Update', 'Process', 'Main', 'Handle', 'Cycle'):
        for f in funcs:
            if keyword.lower() in f['name'].lower():
                return f
    return funcs[0]


def entry_param_names(c_code):
    """入口函数的非指针参数名列表（无 main 时，这些是输入变量）"""
    funcs = _extract_public_functions(_strip_comments(c_code))
    if not funcs:
        return []
    entry = pick_entry_function({'public_functions': funcs})
    if not entry:
        return []
    names = []
    for part in entry['params'].split(','):
        part = part.strip()
        if not part or part == 'void' or '*' in part:
            continue
        toks = re.findall(r'[A-Za-z_]\w*', part)
        if toks:
            names.append(toks[-1])
    return names


def has_init_function(detect_result):
    funcs = detect_result.get('public_functions', [])
    return any('init' in f['name'].lower() for f in funcs)


def summarize(detect_result):
    """生成人类可读的检测摘要"""
    d = detect_result
    lines = []
    lines.append('文件: %s（%d 行）' % (d['file'], d['lines']))
    lines.append('main 函数: %s' % ('有' if d['has_main'] else '无'))
    lines.append('浮点(float): %s' % ('有' if d['has_float'] else '无'))
    lines.append('双精度(double): %s' % ('有' if d['has_double'] else '无'))
    lines.append('stdint.h: %s | stdbool.h: %s' % ('有' if d['has_stdint'] else '无', '有' if d['has_stdbool'] else '无'))
    lines.append('公开函数(%d): %s' % (len(d['public_functions']), [f['name'] for f in d['public_functions']]))
    return '\n'.join(lines)
