# -*- coding: utf-8 -*-
"""
把 KLEE 的 .smt2 路径约束，确定性转化为可读形式：
  - 折叠 KLEE 的"字节数组 select/concat"编码 -> 还原整型变量
  - 位向量常量 (_ bvX 32) -> 十进制 X
  - 输出 C 风格中缀表达式 + 英文自然语言
"""
import re


def normalize(smt_text):
    lines = [ln for ln in smt_text.splitlines() if not ln.lstrip().startswith(';')]
    txt = ' '.join(lines)
    # 位向量常量 (_ bvX N) -> X，任意宽度
    txt = re.sub(r'\(_\s*bv(\d+)\s+\d+\)', r'\1', txt)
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


CMP = {
    'bvslt': ('<', 'signed'), 'bvsle': ('<=', 'signed'),
    'bvsgt': ('>', 'signed'), 'bvsge': ('>=', 'signed'),
    'bvult': ('<', 'unsigned'), 'bvule': ('<=', 'unsigned'),
    'bvugt': ('>', 'unsigned'), 'bvuge': ('>=', 'unsigned'),
}
BIN = {'bvand': '&', 'bvor': '|', 'bvxor': '^', 'bvadd': '+', 'bvsub': '-', 'bvmul': '*',
       'bvsdiv': '/', 'bvudiv': '/', 'bvsrem': '%', 'bvurem': '%',
       'bvshl': '<<', 'bvlshr': '>>', 'bvashr': '>>', 'bvnand': '~&', 'bvnor': '~|'}
NEG = {'bvslt': 'bvsge', 'bvsle': 'bvsgt', 'bvsgt': 'bvsle', 'bvsge': 'bvslt',
       'bvult': 'bvuge', 'bvule': 'bvugt', 'bvugt': 'bvule', 'bvuge': 'bvult'}
FLIP = {'<': '>', '<=': '>=', '>': '<', '>=': '<='}


def is_const(x):
    return isinstance(x, str) and re.fullmatch(r'-?\d+', x) is not None


SCALE = 1000  # 定点缩放系数（与 fixpoint 模块一致）

_BOOL_VARS = set()  # bool 变量名集合（由 translate_full 设置，用于 X & 1 -> X）
_SCALED_VARS = set()  # 定点缩放的 float 变量名集合（由 translate_full 设置，用于还原比较常量）


def _signed_val(s):
    """把 32 位 unsigned 位向量常量转成 signed 解释（>=2^31 → 负数）"""
    v = int(s)
    if v >= 2 ** 31:
        v -= 2 ** 32
    return str(v)


def _de_scale(s):
    """定点常量除以缩放系数，回到原始语义（-50000 -> -50, 250000 -> 250）"""
    v = int(s)
    if v % SCALE == 0:
        return str(v // SCALE)  # 整数除法，避免科学计数法（如 -1.6e+03）
    return s


def _de_scale_float(s):
    """定点常量除以 SCALE 还原（浮点，支持 47900 -> 47.9 这类非整数倍字面量）"""
    v = int(s)
    return '%g' % (v / SCALE)


def _bool_cmp(var, sym, b):
    """bool 变量与 0/1 比较 → 用 true/false 表达（alarm_active>0 -> alarm_active==true；alarm_active<=0 -> alarm_active==false）"""
    if b == '0':
        if sym == '>':
            return '%s == true' % var
        if sym == '<=':
            return '%s == false' % var
    elif b == '1':
        if sym == '>=':
            return '%s == true' % var
        if sym == '<':
            return '%s == false' % var
    return None


def _normalize_atom(x):
    """原子常量规范化：>=2^31 的 unsigned 位向量常量 → 有符号 + 去缩放（处理嵌套在算术里的负常量）"""
    if isinstance(x, str) and re.fullmatch(r'\d+', x):
        v = int(x)
        if v >= 2 ** 31:
            return _de_scale(_signed_val(x))
    return x


def _neg_eq(node):
    """处理 (= false (= a b)) -> a != b（常量移到右边），返回 C 片段"""
    a, b = node[1], node[2]
    if is_const(a) and not is_const(b):
        a, b = b, a
    return a, b


def to_c(node):
    """C 风格中缀表达式"""
    if isinstance(node, list):
        if not node:
            return '()'
        c = collapse_bytes(node)
        if c is not None:
            return c
        op = node[0]
        if not isinstance(op, str):
            # 索引操作符：(_ extract i j)、( _ zero_extend n)、(_ sign_extend n)
            if isinstance(op, list) and len(op) >= 2 and op[0] == '_':
                kind = op[1]
                if kind == 'extract' and len(op) == 4 and len(node) == 2:
                    hi, lo = int(op[2]), int(op[3])
                    operand = node[1]
                    if hi == 0 and lo == 0:
                        # 消去零扩展：extract(0,0, zero_extend(n,Y)) == extract(0,0,Y)
                        while (isinstance(operand, list) and isinstance(operand[0], list)
                               and operand[0][:2] == ['_', 'zero_extend']):
                            operand = operand[1]
                        # 已是 extract(0,0)，外层冗余，直接返回
                        if (isinstance(operand, list) and isinstance(operand[0], list)
                                and operand[0][:2] == ['_', 'extract'] and operand[0][2:4] == ['0', '0']):
                            return to_c(operand)
                        # byte0 的 bit0 == 整体 bit0：extract(0,0, select(X,0)) == extract(0,0,X)
                        if (isinstance(operand, list) and operand and operand[0] == 'select'
                                and len(operand) == 3 and operand[2] == '0'):
                            operand = operand[1]
                    inner = to_c(operand)
                    if hi == lo:
                        if lo == 0 and inner in _BOOL_VARS:
                            return inner  # bool 变量的 bit0 就是它本身
                        return '(%s & 1)' % inner if lo == 0 else '((%s >> %d) & 1)' % (inner, lo)
                    mask = (1 << (hi - lo + 1)) - 1
                    return '((%s >> %d) & %d)' % (inner, lo, mask)
                if kind in ('zero_extend', 'sign_extend') and len(node) == 2:
                    return to_c(node[1])
            return '(' + ' '.join(to_c(a) for a in node) + ')'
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
                    if inner[1] == 'false':
                        return to_c(inner[2])  # (= false (= false X)) -> X
                    a, b = _neg_eq(inner)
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
            sym, sign = CMP[op]
            a, b = to_c(node[1]), to_c(node[2])
            if sign == 'signed':
                left_scaled = collapse_bytes(node[1]) in _SCALED_VARS
                right_scaled = collapse_bytes(node[2]) in _SCALED_VARS
                if is_const(node[1]) and right_scaled:
                    a = _de_scale_float(_signed_val(a))
                if is_const(node[2]) and left_scaled:
                    b = _de_scale_float(_signed_val(b))
            if is_const(node[1]) and not is_const(node[2]):
                a, b, sym = b, a, FLIP[sym]
            simp = _bool_cmp(a, sym, b) if (a in _BOOL_VARS and b in ('0', '1')) else None
            if simp is not None:
                return simp
            return '(' + a + ' ' + sym + ' ' + b + ')'
        if op == 'ite' and len(node) == 4:
            return '(' + to_c(node[1]) + ' ? ' + to_c(node[2]) + ' : ' + to_c(node[3]) + ')'
        if op in BIN:
            if op == 'bvsub' and len(node) == 3 and node[1] == '0':
                return '(-' + to_c(node[2]) + ')'  # 0 - X -> -X
            return '(' + (' ' + BIN[op] + ' ').join(to_c(a) for a in node[1:]) + ')'
        if op == 'bvnot':
            return '(~' + to_c(node[1]) + ')'
        if op == 'bvneg':
            return '(-' + to_c(node[1]) + ')'
        return '(' + ' '.join([op] + [to_c(a) for a in node[1:]]) + ')'
    return _normalize_atom(str(node))


def to_en(node):
    """英文自然语言（比 C 表达式更口语化，用 and/or 与符号标注）"""
    if isinstance(node, list):
        if not node:
            return '()'
        c = collapse_bytes(node)
        if c is not None:
            return c
        op = node[0]
        if not isinstance(op, str):
            # 索引操作符头部是 list，安全回退为 C 表达式形式
            return to_c(node)
        if op == 'and':
            return ' and '.join(to_en(a) for a in node[1:])
        if op == 'or':
            return ' or '.join(to_en(a) for a in node[1:])
        if op == 'not':
            return 'not (%s)' % to_en(node[1])
        if op == '=':
            if node[1] == 'false' and isinstance(node[2], list) and node[2]:
                inner = node[2]
                if inner[0] in NEG:
                    return to_en([NEG[inner[0]]] + inner[1:])
                if inner[0] == '=' and len(inner) == 3:
                    if inner[1] == 'false':
                        return to_en(inner[2])  # (= false (= false X)) -> X
                    a, b = _neg_eq(inner)
                    return '%s != %s' % (to_en(a), to_en(b))
            if node[1] == 'false':
                return 'not (%s)' % to_en(node[2])
            if node[1] == 'true':
                return to_en(node[2])
            a, b = node[1], node[2]
            if is_const(a) and not is_const(b):
                a, b = b, a
            return '%s == %s' % (to_en(a), to_en(b))
        if op in CMP:
            sym, sign = CMP[op]
            a, b = node[1], node[2]
            a_is_const = isinstance(a, str) and is_const(a)
            b_is_const = isinstance(b, str) and is_const(b)
            if sign == 'signed':
                left_scaled = collapse_bytes(a) in _SCALED_VARS
                right_scaled = collapse_bytes(b) in _SCALED_VARS
                if a_is_const and right_scaled:
                    a = _de_scale_float(_signed_val(a))
                if b_is_const and left_scaled:
                    b = _de_scale_float(_signed_val(b))
            if a_is_const and not b_is_const:
                a, b, sym = b, a, FLIP[sym]
            a_str = to_en(a)
            b_str = to_en(b)
            simp = _bool_cmp(a_str, sym, b_str) if (a_str in _BOOL_VARS and b_str in ('0', '1')) else None
            if simp is not None:
                return simp
            return '%s %s %s\t(%s)' % (a_str, sym, b_str, sign)
        return to_c(node)
    return _normalize_atom(str(node))


def expand_let(node):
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


def _unwrap_bool(node):
    """若 node 是 bool 位向量编码(ite(cond,1,0) / ite(cond,0,1))及其 extract(0,0)/zero_extend 包裹，
    返回 (cond, negated)；否则 None。"""
    while (isinstance(node, list) and len(node) == 2 and isinstance(node[0], list)
           and len(node[0]) >= 2 and node[0][0] == '_'):
        kind = node[0][1]
        if kind == 'zero_extend':
            node = node[1]
        elif kind == 'extract' and node[0][2:4] == ['0', '0']:
            node = node[1]
        else:
            break
    if isinstance(node, list) and len(node) == 4 and node[0] == 'ite':
        cond, t, e = node[1], node[2], node[3]
        if t == '1' and e == '0':
            return cond, False
        if t == '0' and e == '1':
            return cond, True
    return None


def _simplify_bool(node):
    """预处理：把 bool 位向量编码与 0 的比较还原成语义（如 bvugt(ite(c,1,0),0) -> c）"""
    if isinstance(node, list):
        if not node:
            return node
        node = [_simplify_bool(x) for x in node]
        op = node[0]
        if isinstance(op, str) and op in ('bvugt', 'bvule', 'bvult', 'bvuge') and len(node) == 3:
            a, b = node[1], node[2]
            if b == '0':
                ub = _unwrap_bool(a)
                if ub:
                    cond, neg = ub
                    if op == 'bvugt':   # X > 0  <->  X == 1
                        return ['not', cond] if neg else cond
                    if op == 'bvule':   # X <= 0 <->  X == 0
                        return cond if neg else ['not', cond]
            elif a == '0':
                ub = _unwrap_bool(b)
                if ub:
                    cond, neg = ub
                    if op == 'bvult':   # 0 < X  <->  X > 0
                        return ['not', cond] if neg else cond
                    if op == 'bvuge':   # 0 >= X <->  X <= 0
                        return cond if neg else ['not', cond]
    return node


def translate_full(smt_text, bool_vars=None, scaled_vars=None):
    """返回 (原始assert字符串, C表达式, 英文自然语言)。
    bool_vars: bool 变量名列表，用于把 X & 1 简化成 X
    scaled_vars: 定点缩放的 float 变量名列表，用于把比较常量还原（47900 -> 47.9）"""
    global _BOOL_VARS, _SCALED_VARS
    _BOOL_VARS = set(bool_vars or [])
    _SCALED_VARS = set(scaled_vars or [])
    forms = parse_all(normalize(smt_text))
    e = find_assert(forms)
    if e is None:
        return None, None, None
    e = expand_let(e)
    raw = _to_str(e)
    e = _simplify_bool(e)
    return raw, to_c(e), to_en(e)


def _to_str(node):
    if isinstance(node, list):
        return '(' + ' '.join(_to_str(x) for x in node) + ')'
    return str(node)
