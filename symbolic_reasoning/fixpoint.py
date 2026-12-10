# -*- coding: utf-8 -*-
"""定点改写：把 float 代码改成整数定点（int32_t，×scale）。模板化 + DeepSeek 降级。
重要说明：模板版只做「类型替换 + 字面量缩放」，乘除法的量纲校正需人工复核；
LLM 版会做完整改写。"""
import os
import re
import json
import urllib.request

from . import config

DEFAULT_SCALE = 1000


def _strip_markdown(text):
    """去掉 LLM 输出里常见的 Markdown 代码围栏（```c ... ```）"""
    text = (text or '').strip()
    m = re.search(r'```[a-zA-Z+]*\s*\n?(.*?)\n?```', text, re.DOTALL)
    if m:
        return m.group(1).strip()
    text = re.sub(r'^```[a-zA-Z+]*\s*\n?', '', text)
    text = re.sub(r'\n?```\s*$', '', text)
    return text.strip()


def _scale_literal(m, scale):
    val = float(m.group(0).rstrip('fF'))
    return str(int(round(val * scale)))


def rewrite_template(c_code, scale=DEFAULT_SCALE):
    """模板化定点改写（基础版）：float->int32_t，字面量×scale。乘除法需人工复核。"""
    txt = c_code
    # 1) 浮点字面量 → 缩放整数（0.8f -> 800, -3.0f -> -3000）
    txt = re.sub(r'-?\d+\.\d+[fF]?', lambda m: _scale_literal(m, scale), txt)
    # 2) float 类型 → int32_t（保留 * 指针）
    txt = re.sub(r'\bfloat\b\s*\*', 'int32_t *', txt)
    txt = re.sub(r'\bfloat\b', 'int32_t', txt)
    # 3) int32_t 需要 stdint.h；原代码可能未包含
    if not re.search(r'#\s*include\s*[<"]stdint\.h[>"]', txt):
        txt = '#include <stdint.h>\n' + txt
    # 4) 顶部加说明
    note = ('/* ===== fixed-point transform (scale=%d) =====\n'
            ' * WARNING(template): 只做了类型替换与字面量缩放，\n'
            ' * 乘除法量纲校正（(a*b)/scale、(a*scale)/b）需人工复核。*/\n' % scale)
    txt = note + txt
    return txt


def rewrite_llm(c_code, scale, api_key):
    """DeepSeek 完整定点改写"""
    if not api_key:
        raise ValueError('no api key')
    url = config.DEEPSEEK_BASE_URL + '/chat/completions'
    system = (
        "You are an expert in automotive embedded C. Rewrite the given float-based C code "
        "into fixed-point using int32_t with scale %d (multiply real values by %d). "
        "Correctly handle scale in multiplication ((a*b)/%d) and division ((a*%d)/b). "
        "Keep all function signatures and logic identical. Output ONLY the complete C code, "
        "no explanation." % (scale, scale, scale, scale)
    )
    payload = {
        'model': config.DEEPSEEK_MODEL,
        'messages': [{'role': 'system', 'content': system},
                     {'role': 'user', 'content': c_code}],
        'temperature': 0, 'max_tokens': 4000, 'stream': False,
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'),
                                 headers={'Authorization': 'Bearer ' + api_key, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=180) as r:
        resp = json.loads(r.read().decode('utf-8'))
    return _strip_markdown(resp['choices'][0]['message']['content'])


def detect_float_vars(c_code):
    """找出 float 类型的变量名（这些会被定点缩放，ktest 值需除以 scale 还原源码语义）"""
    names = set()
    for m in re.finditer(r'\bfloat\s+(\*?\s*[A-Za-z_]\w*)', c_code):
        names.add(m.group(1).replace('*', '').strip())
    return sorted(names)


def rewrite(c_file, scale=DEFAULT_SCALE, mode='auto', api_key=None, log=print, fallback=True, out_dir=None):
    """把 float 代码改写为定点版本，返回 (新文件路径, 实际模式, 被缩放的变量名列表)。
    mode: 'template' | 'llm' | 'auto'
    fallback: auto 模式下无 key / LLM 失败时是否降级模板（False 则抛异常）
    out_dir: 输出目录（默认与源文件同目录）"""
    with open(c_file, encoding='utf-8', errors='ignore') as f:
        c_code = f.read()
    scaled_vars = detect_float_vars(c_code)

    if mode == 'template':
        result = rewrite_template(c_code, scale)
        used_mode = 'template'
        log('[定点改写] 使用模板（基础版，乘除法需人工复核）')
    elif mode == 'llm':
        result = rewrite_llm(c_code, scale, api_key)
        used_mode = 'llm'
        log('[定点改写] 使用 DeepSeek 完整改写')
    else:  # auto
        if api_key:
            try:
                result = rewrite_llm(c_code, scale, api_key)
                used_mode = 'llm'
                log('[定点改写] 使用 DeepSeek 完整改写')
            except Exception as e:
                if fallback:
                    log('[定点改写] DeepSeek 失败(%s)，降级为模板' % e)
                    result = rewrite_template(c_code, scale)
                    used_mode = 'template'
                else:
                    raise
        else:
            if fallback:
                log('[定点改写] 无 API Key，降级为模板')
                result = rewrite_template(c_code, scale)
                used_mode = 'template'
            else:
                raise ValueError('未配置 API Key，且已禁止降级模板')

    out_path = c_file[:-2] + '.fixed.c'
    if out_dir:
        out_path = os.path.join(out_dir, os.path.basename(out_path))
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write(result)
    return out_path, used_mode, scaled_vars
