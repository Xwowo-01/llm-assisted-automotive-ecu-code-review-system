# -*- coding: utf-8 -*-
"""harness 生成：给无 main 的模块级代码注入一个 main（模板化 + DeepSeek 降级）"""
import os
import re
import json
import urllib.request

from . import config
from . import predetect


def _strip_markdown(text):
    """去掉 LLM 输出里常见的 Markdown 代码围栏（```c ... ```）"""
    text = (text or '').strip()
    m = re.search(r'```[a-zA-Z+]*\s*\n?(.*?)\n?```', text, re.DOTALL)
    if m:
        return m.group(1).strip()
    text = re.sub(r'^```[a-zA-Z+]*\s*\n?', '', text)
    text = re.sub(r'\n?```\s*$', '', text)
    return text.strip()


def _parse_params(params_str):
    """把参数字符串解析为 [{'type','name','is_pointer'}]"""
    result = []
    for part in params_str.split(','):
        part = part.strip()
        if not part or part == 'void':
            continue
        is_ptr = '*' in part
        toks = re.findall(r'[A-Za-z_]\w*', part)
        name = toks[-1] if toks else 'arg'
        idx = part.rfind(name)
        type_ = part[:idx].replace('*', '').strip()
        result.append({'type': type_, 'name': name, 'is_pointer': is_ptr})
    return result


def generate_template(func, init_func=None, symbolic_vars=None, static_vars=None):
    """模板化 harness：符号化勾选的输入参数 + 静态状态变量 + 声明输出指针变量 + 先调 Init 再调目标函数。
    symbolic_vars 非空时，只符号化其中的参数，其余固定为 0。
    static_vars：额外符号化的文件级静态状态变量（对应 CBMC --nondet-static）"""
    name = func['name']
    params = _parse_params(func['params'])
    selected = set(symbolic_vars or [])
    lines = ['#include <klee/klee.h>', '']
    lines.append('int main(void)')
    lines.append('{')
    call_args = []
    for p in params:
        if p['is_pointer']:
            lines.append('    %s %s = 0;' % (p['type'], p['name']))
            call_args.append('&' + p['name'])
        elif not selected or p['name'] in selected:
            lines.append('    %s %s;' % (p['type'], p['name']))
            lines.append('    klee_make_symbolic(&%s, sizeof(%s), "%s");' % (p['name'], p['name'], p['name']))
            call_args.append(p['name'])
        else:
            lines.append('    %s %s = 0;' % (p['type'], p['name']))
            call_args.append(p['name'])
    lines.append('')
    if init_func:
        lines.append('    %s();' % init_func['name'])
    # 符号化静态状态变量：放在 Init 之后，避免被 Init 重置覆盖
    for sv in (static_vars or []):
        lines.append('    klee_make_symbolic(&%s, sizeof(%s), "%s");' % (sv, sv, sv))
    lines.append('    %s(%s);' % (name, ', '.join(call_args)))
    lines.append('    return 0;')
    lines.append('}')
    return '\n'.join(lines)


def generate_llm(c_code, func, api_key, symbolic_vars=None):
    """DeepSeek 生成 harness（更智能，能处理 Init+Run、结构体等复杂情况）。
    注意：静态状态变量的符号化不交给 LLM（易造出同名局部变量遮蔽全局），
    由 _inject_static_symbolization 在生成后确定性注入。"""
    if not api_key:
        raise ValueError('no api key')
    url = config.DEEPSEEK_BASE_URL + '/chat/completions'
    system = (
        "You are a C test-harness generator for KLEE symbolic execution. "
        "Given a C module (no main), write a main() that symbolically executes the "
        "public function using klee_make_symbolic for input parameters, and local "
        "variables for output pointer parameters. Call any Init function first. "
        "Output ONLY the C code of the harness main() (including #include <klee/klee.h>). "
        "Do not modify the original functions, do not explain."
    )
    user_msg = 'Target function: %s\n\nModule code:\n%s' % (func.get('signature', ''), c_code)
    if symbolic_vars:
        user_msg += '\n\nOnly symbolize these input parameters (set the others to 0): %s' % ', '.join(symbolic_vars)
    payload = {
        'model': config.DEEPSEEK_MODEL,
        'messages': [
            {'role': 'system', 'content': system},
            {'role': 'user', 'content': user_msg},
        ],
        'temperature': 0, 'max_tokens': 2000, 'stream': False,
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'),
                                 headers={'Authorization': 'Bearer ' + api_key, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=90) as r:
        resp = json.loads(r.read().decode('utf-8'))
    return _strip_markdown(resp['choices'][0]['message']['content'])


def _inject_static_symbolization(harness_code, func_name, static_vars):
    """在 LLM 生成的 main() 里、目标函数调用之前，确定性注入静态变量符号化。
    直接引用全局静态（不重新声明），避免 LLM 造出同名局部变量遮蔽全局。"""
    if not static_vars:
        return harness_code
    call_pat = re.compile(r'\b%s\s*\(' % re.escape(func_name))
    lines = harness_code.splitlines()
    out = []
    injected = False
    for ln in lines:
        if not injected and call_pat.search(ln):
            ind = re.match(r'[ \t]*', ln).group(0)
            for sv in static_vars:
                out.append('%sklee_make_symbolic(&%s, sizeof(%s), "%s");' % (ind, sv, sv, sv))
            injected = True
        out.append(ln)
    if not injected:  # 兜底：注入到 return 0 之前
        out = []
        for ln in lines:
            if not injected and re.search(r'\breturn\s+0\s*;', ln):
                ind = re.match(r'[ \t]*', ln).group(0)
                for sv in static_vars:
                    out.append('%sklee_make_symbolic(&%s, sizeof(%s), "%s");' % (ind, sv, sv, sv))
                injected = True
            out.append(ln)
    return '\n'.join(out)


def build(c_file, mode='auto', api_key=None, log=print, fallback=True, symbolic_vars=None, static_vars=None, out_dir=None):
    """为无 main 的模块生成带 main 的完整文件（原模块 + harness main）
    返回 (新文件路径, 入口函数名, 实际模式)。
    mode: 'template' | 'llm' | 'auto'
    fallback: auto 模式下无 key / LLM 失败时是否降级模板（False 则抛异常）
    symbolic_vars: 只符号化这些输入参数（非空时生效），其余固定为 0
    static_vars: 额外符号化的静态状态变量（对应 CBMC --nondet-static）
    out_dir: 输出目录（默认与源文件同目录）"""
    det = predetect.detect(c_file)
    entry = predetect.pick_entry_function(det)
    if entry is None:
        raise ValueError('未找到公开函数，无法生成 harness')
    with open(c_file, encoding='utf-8', errors='ignore') as f:
        c_code = f.read()
    init_func = next((f for f in det['public_functions'] if 'init' in f['name'].lower()), None)
    # 区分文件级 vs 函数内 static：只有文件级能从 main 里 klee_make_symbolic；函数内 static 交给 CBMC --nondet-static
    _scope_map = dict(predetect.detect_static_vars(c_code))
    kale_static_vars = [s for s in (static_vars or []) if _scope_map.get(s) == 'file']
    local_static = [s for s in (static_vars or []) if _scope_map.get(s) == 'local']
    if local_static:
        log('[harness] 函数内 static %s 无法从 main 符号化（仅 CBMC --nondet-static 覆盖）' % ', '.join(local_static))

    if mode == 'template':
        harness_code = generate_template(entry, init_func, symbolic_vars, kale_static_vars)
        used_mode = 'template'
        log('[harness] 使用模板生成 harness（入口函数: %s）' % entry['name'])
    elif mode == 'llm':
        harness_code = generate_llm(c_code, entry, api_key, symbolic_vars)
        harness_code = _inject_static_symbolization(harness_code, entry['name'], kale_static_vars)
        used_mode = 'llm'
        log('[harness] 使用 DeepSeek 生成 harness')
    else:  # auto
        if api_key:
            try:
                harness_code = generate_llm(c_code, entry, api_key, symbolic_vars)
                harness_code = _inject_static_symbolization(harness_code, entry['name'], kale_static_vars)
                used_mode = 'llm'
                log('[harness] 使用 DeepSeek 生成 harness')
            except Exception as e:
                if fallback:
                    log('[harness] DeepSeek 失败(%s)，降级为模板' % e)
                    harness_code = generate_template(entry, init_func, symbolic_vars, kale_static_vars)
                    used_mode = 'template'
                else:
                    raise
        else:
            if fallback:
                log('[harness] 无 API Key，降级为模板')
                harness_code = generate_template(entry, init_func, symbolic_vars, kale_static_vars)
                used_mode = 'template'
            else:
                raise ValueError('未配置 API Key，且已禁止降级模板')

    combined = c_code.rstrip() + '\n\n/* ===== auto-generated harness ===== */\n' + harness_code + '\n'
    out_path = c_file[:-2] + '.harness.c'
    if out_dir:
        out_path = os.path.join(out_dir, os.path.basename(out_path))
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write(combined)
    return out_path, entry['name'], used_mode
