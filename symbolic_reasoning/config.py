# -*- coding: utf-8 -*-
"""配置管理：路径、DeepSeek API、默认配置"""
import os
import json
import copy

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(PACKAGE_DIR)

TOOLS_DIR = os.path.join(ROOT, 'tools')
TEST_CASES_DIR = ROOT   # 默认浏览目录（原 test_cases 已废弃，指向工作区根目录）
RESULTS_DIR = os.path.join(ROOT, 'results')

# ---- 工具可执行文件路径 ----
CPPCHECK = os.path.join(TOOLS_DIR, 'cppcheck', 'cppcheck.exe')
CBMC = os.path.join(TOOLS_DIR, 'cbmc', 'bin', 'cbmc.exe')
VENV_PYTHON = os.path.join(ROOT, '.venv', 'Scripts', 'python.exe')

# ---- KLEE（Docker）----
KLEE_IMAGE = 'klee/klee:3.0'
CONT_WS = '/workspace'

# ---- DeepSeek API ----
# 仅从环境变量 DEEPSEEK_API_KEY 读取（不内置默认值）
DEEPSEEK_API_KEY = os.environ.get('DEEPSEEK_API_KEY', '')
DEEPSEEK_BASE_URL = 'https://api.deepseek.com'
DEEPSEEK_MODEL = 'deepseek-chat'   # DeepSeek-V3，快且便宜

# ---- 默认配置 ----
DEFAULT_CONFIG = {
    'project': 'demo',
    'c_file': '',                 # 待测 C 文件路径（GUI 里选择）
    'max_file_lines': 500,        # 长度上限（可配置）
    'asil_target': 'C',           # A/B/C/D
    'instrument': {
        'mode': 'auto',           # 'auto' | 'template' | 'llm'（auto=有key用llm，失败/无key降级模板）
        'symbolic_vars': [],      # template 模式人工指定的变量
    },
    'harness': {
        'enabled': True,          # 无 main 时是否自动注入 main
        'mode': 'auto',           # 'auto' | 'template' | 'llm'
    },
    'fixpoint': {
        'enabled': True,          # 有 float 时是否自动定点改写
        'mode': 'auto',           # 'auto' | 'template' | 'llm'
        'scale': 1000,            # 定点缩放系数
    },
    'allow_template_fallback': True,   # auto 模式下，无 key 或 LLM 失败时是否降级到模板
    'rulesets': {'misra': 'c2012',
                 'extra_checks': ['warning', 'style', 'performance', 'portability']},
    'coverage': {'statement': True, 'branch': True, 'mcdc': True,
                 'nondet_static': False},   # 无 main 时是否符号化静态状态变量（默认关，GUI 统一开关）
    'tools': {'cppcheck': True, 'klee': True, 'cbmc': True},
    'timeout_sec': 600,
}


def load_config(path=None):
    """加载配置：默认配置 + 用户 config.json 覆盖"""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if path and os.path.isfile(path):
        with open(path, encoding='utf-8') as f:
            user = json.load(f)
        _merge(cfg, user)
    return cfg


def _merge(base, override):
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v


def api_key(key=None):
    """返回 DeepSeek API key（参数优先，其次环境变量，最后默认值）"""
    return key or DEEPSEEK_API_KEY
