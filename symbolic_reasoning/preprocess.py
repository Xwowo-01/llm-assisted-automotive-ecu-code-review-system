# -*- coding: utf-8 -*-
"""预处理：输入合规校验 + 侵入式修改（DeepSeek-V3 / 模板）"""
import os
import re
import json
import urllib.request

from . import config
from . import predetect

# 声明行识别（行首为类型/限定符，用于在声明后插入 klee_make_symbolic）
DECL_RE = re.compile(
    r'^\s*(?:static\s+|const\s+|volatile\s+|register\s+)*'
    r'(?:void|char|short|int|long|float|double|signed|unsigned|size_t|bool|'
    r'uint\d*_t|int\d*_t)\b')


def validate_input(c_file, cfg):
    """本地可做的输入校验（最低线约束）。返回 (ok, reasons[])。
    '能编译成功' 与 '能独立运行' 需编译器/运行环境，交由 KLEE 编译步骤在容器内校验。
    """
    reasons = []
    if not os.path.isfile(c_file):
        return False, ['file not found: ' + str(c_file)]
    if not c_file.lower().endswith('.c'):
        reasons.append('input must be a single .c file')
    with open(c_file, encoding='utf-8', errors='ignore') as f:
        txt = f.read()
    # 说明：main/float 检测已移至 predetect 模块，由 harness/定点改写条件处理，
    # 这里只保留“单文件 + 长度”作为硬性门槛。
    # 约束 4：长度上限
    nlines = txt.count('\n') + 1
    limit = cfg.get('max_file_lines', 500)
    if nlines > limit:
        reasons.append('file too long: %d lines > limit %d' % (nlines, limit))
    return (len(reasons) == 0), reasons


def identify_vars_llm(c_code, api_key):
    """DeepSeek-V3 识别应符号化的输入变量 + 静态状态变量。
    返回 {'variables': [{'name','recommended'}], 'state_variables': [name]}
    recommended=false 表示 LLM 认为默认无需符号化（GUI 默认不勾选）"""
    if not api_key:
        raise ValueError('DeepSeek API Key 未设置：请设置环境变量 DEEPSEEK_API_KEY，或在界面填写')
    url = config.DEEPSEEK_BASE_URL + '/chat/completions'
    system = (
        "You are a C-code instrumentation assistant for KLEE symbolic execution. "
        "1) Identify the INPUT variables to make symbolic (function parameters, "
        "uninitialized local variables that are read, or external inputs like sensor/bus/command). "
        "For each, set \"recommended\": true if it should be symbolized by default, "
        "false if it is optional/unnecessary (e.g. output-only or derived). "
        "2) Identify STATIC STATE variables (file-scope OR function-local static variables that are "
        "WRITTEN/updated and represent persistent state); these may also be symbolized to test each "
        "state. For each, set \"recommended\": true only if symbolizing it is important "
        "(safety-relevant state), false if optional. EXCLUDE read-only constants "
        "(statics that are never assigned). "
        "Output ONLY a JSON object: "
        "{\"variables\": [{\"name\": \"var1\", \"recommended\": true}, ...], "
        "\"state_variables\": [{\"name\": \"s1\", \"recommended\": false}, ...]}. "
        "No code, no explanation."
    )
    payload = {
        'model': config.DEEPSEEK_MODEL,
        'messages': [
            {'role': 'system', 'content': system},
            {'role': 'user', 'content': c_code},
        ],
        'temperature': 0,
        'max_tokens': 300,
        'response_format': {'type': 'json_object'},
        'stream': False,
    }
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode('utf-8'),
        headers={'Authorization': 'Bearer ' + api_key, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=60) as r:
        resp = json.loads(r.read().decode('utf-8'))
    content = resp['choices'][0]['message']['content']
    data = json.loads(content)
    norm_vars = []
    for v in data.get('variables', []):
        if isinstance(v, dict):
            norm_vars.append({'name': v.get('name', ''), 'recommended': bool(v.get('recommended', True))})
        else:
            norm_vars.append({'name': v, 'recommended': True})
    state_vars = []
    for s in data.get('state_variables', []):
        if isinstance(s, dict):
            state_vars.append({'name': s.get('name', ''), 'recommended': bool(s.get('recommended', False))})
        else:
            state_vars.append({'name': s, 'recommended': False})
    return {
        'variables': [x for x in norm_vars if x.get('name')],
        'state_variables': [s for s in state_vars if s.get('name')],
    }


def inject_symbolic(c_code, vars_list):
    """模板化注入：加头文件 + 在每个变量声明语句之后插入 klee_make_symbolic。
    只对“以分号结尾的变量声明”注入，且变量名必须在声明部分（= 左侧），
    避免误注入到函数签名行或“使用变量”的初始化语句。"""
    lines = c_code.splitlines()
    if not any('#include <klee/klee.h>' in ln for ln in lines):
        lines.insert(0, '#include <klee/klee.h>')
    out = []
    for line in lines:
        out.append(line)
        # 仅处理"以分号结尾"的声明语句（排除函数签名/函数体）
        if DECL_RE.match(line) and line.rstrip().endswith(';'):
            left = line.split('=', 1)[0]  # 声明部分（= 左侧才是被声明的变量）
            declared = [v for v in vars_list if re.search(r'\b' + re.escape(v) + r'\b', left)]
            ind = re.match(r'\s*', line).group(0)
            for v in declared:
                out.append('%sklee_make_symbolic(&%s, sizeof(%s), "%s");' % (ind, v, v, v))
    return '\n'.join(out)


def identify_vars_template(c_code):
    """模板识别：返回 {'variables': [{'name','recommended':True}], 'state_variables': [{'name','recommended','scope'}]}
    - 普通变量：main 中“声明但未赋值”的局部变量；无 main 则用入口函数参数
    - 静态状态变量：文件级/函数内 static 中被赋值过的（排除只读常量）"""
    input_names = _main_uninit_locals(c_code)
    if not input_names:
        input_names = predetect.entry_param_names(c_code)
    state_items = [(n, sc) for (n, sc) in predetect.detect_static_vars(c_code) if predetect.is_written(c_code, n)]
    return {
        'variables': [{'name': n, 'recommended': True} for n in input_names],
        'state_variables': [{'name': n, 'recommended': False, 'scope': sc} for (n, sc) in state_items],
    }


def _main_uninit_locals(c_code):
    """找 main 中“声明但未赋值”的局部变量（常见输入模式）"""
    m = re.search(r'\bmain\s*\([^)]*\)\s*\{', c_code)
    if not m:
        return []
    body = c_code[m.end():]
    return [mm.group(1) for mm in re.finditer(
        r'\b(?:int|float|double|uint\d*_t|int\d*_t|bool|char)\s+(\w+)\s*;', body)]


def _var_names(variables):
    """从识别结果 variables（[{'name',...}] 或 [str]）中提取变量名列表"""
    out = []
    for v in variables:
        if isinstance(v, dict):
            n = v.get('name')
            if n:
                out.append(n)
        elif v:
            out.append(v)
    return out


def instrument(c_file, cfg, api_key=None, log=print, out_dir=None):
    """在副本上做侵入式修改。返回 (instrumented_file, injected_vars, mode)。
    mode: 'auto'（有 key 用 llm，失败/无 key 降级模板）| 'template' | 'llm'
    out_dir: 输出目录（默认与源文件同目录）"""
    with open(c_file, encoding='utf-8', errors='ignore') as f:
        c_code = f.read()
    mode = cfg['instrument'].get('mode', 'auto')
    used_mode = mode
    vars_list = list(cfg['instrument'].get('symbolic_vars', []))

    if mode == 'template':
        if not vars_list:
            vars_list = _var_names(identify_vars_template(c_code)['variables'])
            log('[插桩] 模板模式（自动找未初始化局部变量）：%s' % vars_list)
        else:
            log('[插桩] 模板模式，符号化变量：%s' % vars_list)
    elif mode == 'llm':
        log('[插桩] 调用 DeepSeek 识别输入变量 ...')
        vars_list = _var_names(identify_vars_llm(c_code, api_key)['variables'])
        log('[插桩] DeepSeek 识别结果：%s' % vars_list)
    else:  # auto
        fallback = cfg.get('allow_template_fallback', True)
        if api_key:
            try:
                vars_list = _var_names(identify_vars_llm(c_code, api_key)['variables'])
                used_mode = 'llm'
                log('[插桩] DeepSeek 识别结果：%s' % vars_list)
            except Exception as e:
                if fallback:
                    log('[插桩] DeepSeek 失败(%s)，降级为模板' % e)
                    vars_list = _var_names(identify_vars_template(c_code)['variables'])
                    used_mode = 'template'
                    log('[插桩] 模板降级结果：%s' % vars_list)
                else:
                    raise
        else:
            if fallback:
                vars_list = list(cfg['instrument'].get('symbolic_vars', [])) or \
                    _var_names(identify_vars_template(c_code)['variables'])
                used_mode = 'template'
                log('[插桩] 无 API Key，使用模板：%s' % vars_list)
            else:
                raise ValueError('未配置 API Key，且已禁止降级模板')

    inst_code = inject_symbolic(c_code, vars_list)
    base = os.path.splitext(c_file)[0]
    inst_path = base + '.instrumented.c'
    if out_dir:
        inst_path = os.path.join(out_dir, os.path.basename(inst_path))
    with open(inst_path, 'w', encoding='utf-8') as f:
        f.write(inst_code)
    return inst_path, vars_list, used_mode
