# -*- coding: utf-8 -*-
"""
把 KLEE 生成的 .smt2 路径约束，确定性转化为 LLM 易读的形式：
  1. 折叠 KLEE 的"字节数组 select/concat"编码 -> 还原成整型变量
  2. 位向量常量 (_ bvX 32) -> 十进制 X
  3. 翻译为 C 风格中缀表达式
  4. 生成中文自然语言描述

用法：
  python smt_to_readable.py [smt2文件或目录]
  （缺省扫描 test_cases/klee-out-*/ 下所有 .smt2）

这是 EvidenceAggregator 的一部分：把结果写进 evidence.json 的
path_constraints[].readable 字段，替代让 LLM 自己去读原始 SMT。
"""
import re, glob, os, sys

# ---------- 1) 解析 ----------
def normalize(smt_text):
    """去注释行 + (_ bvX 32) -> X"""
    lines = [ln for ln in smt_text.splitlines() if not ln.lstrip().startswith(';')]
    txt = ' '.join(lines)
    txt = re.sub(r'\(_\s*bv(\d+)\s+32\)', r'\1', txt)
    return txt


def tokenize(s):
    return re.findall(r'\(|\)|[^\s()]+', s)


def parse_all(s):
    toks = tokenize(s)
    forms = []
    i = 0

    def _p(i):
        if toks[i] == '(':
            i += 1
            lst = []
            while i < len(toks) and toks[i] != ')':
                node, i = _p(i)
                lst.append(node)
            return lst, i + 1
        return toks[i], i + 1

    while i < len(toks):
        node, i = _p(i)
        forms.append(node)
    return forms


def find_assert(forms):
    for f in forms:
        if isinstance(f, list) and f and f[0] == 'assert':
            return f[1] if len(f) > 1 else None
    return None


# ---------- 2) 折叠字节数组 ----------
def flatten_concat(node):
    if isinstance(node, list) and len(node) == 3 and node[0] == 'concat':
        return flatten_concat(node[1]) + flatten_concat(node[2])
    return [node]


def collapse_bytes(node):
    """(concat (select V 3) (select V 2) (select V 1) (select V 0)) -> 'V'"""
    if isinstance(node, list) and node and node[0] == 'concat':
        flat = flatten_concat(node)
        if flat and all(isinstance(x, list) and x and x[0] == 'select' and len(x) == 3 for x in flat):
            var = flat[0][1]
            if all(x[1] == var for x in flat):
                try:
                    idxs = [int(x[2]) for x in flat]
                except (ValueError, TypeError):
                    idxs = None
                if idxs is not None and idxs == list(range(len(idxs) - 1, -1, -1)):
                    return var
    return None


# ---------- 3) 操作符表 ----------
CMP = {
    'bvslt': ('<', '有符号'), 'bvsle': ('<=', '有符号'),
    'bvsgt': ('>', '有符号'), 'bvsge': ('>=', '有符号'),
    'bvult': ('<', '无符号'), 'bvule': ('<=', '无符号'),
    'bvugt': ('>', '无符号'), 'bvuge': ('>=', '无符号'),
}
BIN = {'bvand': '&', 'bvor': '|', 'bvxor': '^', 'bvadd': '+', 'bvsub': '-', 'bvmul': '*'}
NEG = {'bvslt': 'bvsge', 'bvsle': 'bvsgt', 'bvsgt': 'bvsle', 'bvsge': 'bvslt',
       'bvult': 'bvuge', 'bvule': 'bvugt', 'bvugt': 'bvule', 'bvuge': 'bvult'}
FLIP = {'<': '>', '<=': '>=', '>': '<', '>=': '<='}


def is_const(x):
    return isinstance(x, str) and re.fullmatch(r'-?\d+', x) is not None


# ---------- 4) 翻译 ----------
def to_c(node):
    """-> C 风格中缀表达式"""
    if isinstance(node, list):
        if not node:
            return '()'
        c = collapse_bytes(node)
        if c is not None:
            return c
        op = node[0]
        if op == 'select':
            return '%s[byte%s]' % (to_c(node[1]), to_c(node[2]))
        if op == 'and':
            return '(' + ' && '.join(to_c(a) for a in node[1:]) + ')'
        if op == 'or':
            return '(' + ' || '.join(to_c(a) for a in node[1:]) + ')'
        if op == 'not':
            return '(!' + to_c(node[1]) + ')'
        if op == '=':
            if node[1] == 'false' and isinstance(node[2], list) and node[2]:
                inner = node[2]
                if inner[0] in NEG:
                    return to_c([NEG[inner[0]]] + inner[1:])
                if inner[0] == '=' and len(inner) == 3:
                    a, b = inner[1], inner[2]
                    if is_const(a) and not is_const(b):
                        a, b = b, a
                    return '(' + to_c(a) + ' != ' + to_c(b) + ')'
            if node[1] == 'false':
                return '(!' + to_c(node[2]) + ')'
            if node[1] == 'true':
                return to_c(node[2])
            a, b = node[1], node[2]
            if is_const(a) and not is_const(b):
                a, b = b, a
            return '(' + to_c(a) + ' == ' + to_c(b) + ')'
        if op in CMP:
            sym, _ = CMP[op]
            a, b = to_c(node[1]), to_c(node[2])
            if is_const(node[1]) and not is_const(node[2]):
                a, b, sym = b, a, FLIP[sym]
            return '(' + a + ' ' + sym + ' ' + b + ')'
        if op in BIN:
            return '(' + (' ' + BIN[op] + ' ').join(to_c(a) for a in node[1:]) + ')'
        if op == 'bvnot':
            return '(~' + to_c(node[1]) + ')'
        return '(' + ' '.join([op] + [to_c(a) for a in node[1:]]) + ')'
    return str(node)


def to_nl(node):
    """-> 中文自然语言"""
    if isinstance(node, list):
        if not node:
            return '()'
        c = collapse_bytes(node)
        if c is not None:
            return c
        op = node[0]
        if op == 'and':
            return ' 且 '.join(to_nl(a) for a in node[1:])
        if op == 'or':
            return ' 或 '.join(to_nl(a) for a in node[1:])
        if op == 'not':
            return '非(' + to_nl(node[1]) + ')'
        if op == '=':
            if node[1] == 'false' and isinstance(node[2], list) and node[2]:
                inner = node[2]
                if inner[0] in NEG:
                    return to_nl([NEG[inner[0]]] + inner[1:])
                if inner[0] == '=' and len(inner) == 3:
                    a, b = inner[1], inner[2]
                    if is_const(a) and not is_const(b):
                        a, b = b, a
                    return to_nl(a) + ' != ' + to_nl(b)
            if node[1] == 'false':
                return '非(' + to_nl(node[2]) + ')'
            if node[1] == 'true':
                return to_nl(node[2])
            a, b = node[1], node[2]
            if is_const(a) and not is_const(b):
                a, b = b, a
            return to_nl(a) + ' == ' + to_nl(b)
        if op in CMP:
            sym, sign = CMP[op]
            a, b = node[1], node[2]
            if is_const(a) and not is_const(b):
                return '%s %s %s（%s）' % (to_nl(b), FLIP[sym], a, sign)
            return '%s %s %s（%s）' % (to_nl(a), sym, to_nl(b), sign)
        return to_c(node)
    return str(node)


def expand_let(node):
    """展开 (let ((v1 e1) (v2 e2)) body)，把 let 绑定内联替换"""
    if isinstance(node, list):
        if node and node[0] == 'let' and len(node) >= 3:
            bindings = node[1]
            body = node[2]
            subs = {b[0]: expand_let(b[1]) for b in bindings}
            return _subst(expand_let(body), subs)
        return [expand_let(x) for x in node]
    return node


def _subst(node, subs):
    if isinstance(node, str):
        return subs.get(node, node)
    if isinstance(node, list):
        return [_subst(x, subs) for x in node]
    return node


def translate(smt_text):
    forms = parse_all(normalize(smt_text))
    e = find_assert(forms)
    if e is None:
        return None, None, None
    e = expand_let(e)
    return e, to_c(e), to_nl(e)


def to_smt_str(node):
    if isinstance(node, list):
        return '(' + ' '.join(to_smt_str(x) for x in node) + ')'
    return str(node)


def translate_full(smt_text):
    """返回 (原始assert字符串, C表达式, 自然语言)"""
    forms = parse_all(normalize(smt_text))
    e = find_assert(forms)
    if e is None:
        return None, None, None
    e = expand_let(e)
    return to_smt_str(e), to_c(e), to_nl(e)


# ---------- 5) 演示入口 ----------
def main():
    target = sys.argv[1] if len(sys.argv) > 1 else None
    if target and os.path.isfile(target):
        files = [target]
    elif target and os.path.isdir(target):
        files = sorted(glob.glob(os.path.join(target, '*.smt2')))
    else:
        dirs = sorted(glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'test_cases', 'klee-out-*')))
        files = sorted(glob.glob(os.path.join(dirs[-1], '*.smt2'))) if dirs else []

    if not files:
        print('未找到 .smt2 文件')
        return

    for f in files:
        with open(f, encoding='utf-8', errors='ignore') as fh:
            txt = fh.read()
        _, c, nl = translate(txt)
        print('=' * 70)
        print('文件:', os.path.basename(f))
        print('  原始: ', ' '.join(txt.split())[:160] + ' ...')
        print('  C表达式:', c)
        print('  自然语言:', nl)


if __name__ == '__main__':
    main()
