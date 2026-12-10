# -*- coding: utf-8 -*-
"""流水线编排：输入校验 → 预检测(main/float) → 条件注入(harness/定点) → 三工具 → 英文NL → evidence.json"""
import os
import time

from . import config, preprocess, tools_runner, nl_process, evidence, secret_store
from . import predetect, harness, fixpoint


def _make_run_dir(c_file):
    """在 results/ 下创建「代码名_时间戳」子目录，用于存放本次运行的所有产物"""
    base = os.path.splitext(os.path.basename(c_file))[0]
    ts = time.strftime('%Y%m%d_%H%M%S')
    run_dir = os.path.join(config.RESULTS_DIR, '%s_%s' % (base, ts))
    os.makedirs(run_dir, exist_ok=True)
    return run_dir


def run_pipeline(c_file, cfg=None, api_key=None, log=print, on_klee_file=None):
    """执行完整符号推理流水线，返回 evidence dict（失败时返回 {'error': ...}）。
    on_klee_file: 可选回调，在侵入式修改文件生成后立即调用（传入文件路径）"""
    if cfg is None:
        cfg = config.load_config()
    if not c_file:
        return {'error': 'no input file'}
    if not api_key:
        api_key = secret_store.resolve_key()  # 本地保存 > 环境变量

    # 1. 输入合规校验（单文件 + 长度）
    ok, reasons = preprocess.validate_input(c_file, cfg)
    if not ok:
        log('[输入不合规] %s' % '；'.join(reasons))
        return {'error': 'input_non_compliant', 'reasons': reasons}
    log('[输入校验] 通过')

    # 1.5 创建本次运行输出目录（results/<代码名>_<时间戳>/）
    run_dir = _make_run_dir(c_file)
    log('[输出目录] %s' % run_dir)

    # 2. 预检测（main / float / 公开函数）
    det = predetect.detect(c_file)
    log('[预检测] main=%s, float=%s, double=%s, 公开函数=%d个' % (
        '有' if det['has_main'] else '无',
        '有' if det['has_float'] else '无',
        '有' if det['has_double'] else '无',
        len(det['public_functions'])))

    # bool 变量识别（供 SMT 翻译把 X & 1 简化成 X）
    with open(c_file, encoding='utf-8', errors='ignore') as _f:
        bool_vars = predetect.detect_bool_vars(_f.read())
    log('[bool 识别] %s' % (', '.join(bool_vars) if bool_vars else '无'))

    # 3. 准备 KLEE 目标文件（定点改写 → harness / 插桩）
    klee_file = c_file
    preproc = {'fixed_point': None, 'harness': None, 'instrument': None}
    working_det = det

    # 3a. 有 float → 定点改写
    scaled_vars = []
    if working_det['has_float'] and cfg.get('fixpoint', {}).get('enabled', True):
        try:
            klee_file, fmode, scaled_vars = fixpoint.rewrite(
                klee_file, cfg['fixpoint'].get('scale', 1000),
                cfg['fixpoint'].get('mode', 'auto'), api_key, log,
                fallback=cfg.get('allow_template_fallback', True),
                out_dir=run_dir)
            preproc['fixed_point'] = {'file': os.path.basename(klee_file), 'mode': fmode, 'scaled_vars': scaled_vars}
            working_det = predetect.detect(klee_file)
            log('[预检测] 定点改写后：float=%s' % ('有' if working_det['has_float'] else '无'))
        except Exception as e:
            log('[定点改写失败] %s' % e)

    # 3b. 无 main → 注入 harness；有 main → 插桩 klee_make_symbolic
    static_vars = list(cfg.get('static_vars', []))  # 要额外符号化的静态状态变量（默认空）
    if not working_det['has_main'] and cfg.get('harness', {}).get('enabled', True):
        try:
            klee_file, entry, hmode = harness.build(
                klee_file, cfg['harness'].get('mode', 'auto'), api_key, log,
                fallback=cfg.get('allow_template_fallback', True),
                symbolic_vars=cfg['instrument'].get('symbolic_vars', []),
                static_vars=static_vars,
                out_dir=run_dir)
            preproc['harness'] = {'file': os.path.basename(klee_file), 'entry': entry, 'mode': hmode,
                                  'static_vars': static_vars}
        except Exception as e:
            log('[harness 生成失败] %s' % e)
            klee_file = c_file
    elif working_det['has_main']:
        try:
            instr_file, injected_vars, imode = preprocess.instrument(klee_file, cfg, api_key, log, out_dir=run_dir)
            klee_file = instr_file
            preproc['instrument'] = {'file': os.path.basename(instr_file), 'vars': injected_vars, 'mode': imode}
        except Exception as e:
            log('[插桩失败] %s' % e)

    if on_klee_file:
        on_klee_file(klee_file)

    # 4. 三个工具（cppcheck/CBMC 跑原始代码，KLEE 跑准备后的文件）
    cppcheck = tools_runner.run_cppcheck(c_file) if cfg['tools'].get('cppcheck', True) else None
    log('[cppcheck] 完成')
    # CBMC：无 main 的模块用 --function 做单元级 MC/DC；float 用 --floatbv
    cbmc_entry = None
    cbmc_floatbv = bool(det.get('has_float'))
    # CBMC 的 --nondet-static 独立于 KLEE 的 static_vars（总开关，符号化所有静态变量）
    nondet_static = bool(cfg.get('coverage', {}).get('nondet_static', False)) and not det.get('has_main')
    if not det.get('has_main'):
        entry = predetect.pick_entry_function(det)
        cbmc_entry = entry['name'] if entry else None
        log('[CBMC] 无 main，使用 --function %s' % cbmc_entry)
        if nondet_static:
            log('[CBMC] 使用 --nondet-static（符号化静态状态变量）')
    cbmc = tools_runner.run_cbmc(c_file, cbmc_entry, cbmc_floatbv, nondet_static=nondet_static) \
        if cfg['tools'].get('cbmc', True) else None
    log('[CBMC] 完成')
    klee = tools_runner.run_klee(klee_file, cfg.get('timeout_sec', 600), log, scaled_vars=scaled_vars, bool_vars=bool_vars) \
        if cfg['tools'].get('klee', True) else {'status': 'skipped', 'output': '', 'test_cases': [], 'path_constraints': []}

    # 5. 英文自然语言处理（诊断可能在 stdout 与 stderr）
    cpp_raw = (cppcheck['output'] + '\n' + cppcheck['stderr']) if cppcheck else ''
    violations = nl_process.parse_cppcheck(cpp_raw)
    cbmc_raw = (cbmc['output'] + '\n' + cbmc['stderr']) if cbmc else ''
    coverage = nl_process.parse_cbmc(cbmc_raw)
    coverage['nondet_static'] = bool(cbmc and cbmc.get('nondet_static'))
    coverage['has_main'] = bool(det.get('has_main'))
    if coverage['nondet_static']:
        # CBMC --nondet-static 符号化的是「所有」静态变量；优先用 GUI 传入的全量列表，缺失则兜底检测
        all_static = list(cfg.get('all_static_vars', []))
        if not all_static:
            with open(c_file, encoding='utf-8', errors='ignore') as _f:
                _src = _f.read()
            all_static = [n for (n, _sc) in predetect.detect_static_vars(_src) if predetect.is_written(_src, n)]
        coverage['static_vars'] = all_static
    else:
        coverage['static_vars'] = []

    # 6. 聚合
    evidence_data = evidence.aggregate(
        c_file, cfg, ok, reasons, (klee_file, [], ''), cppcheck, cbmc, klee,
        violations, coverage, '')
    evidence_data['predetect'] = det
    evidence_data['preprocessing'] = preproc
    evidence_data['nl_report'] = nl_process.build_report(evidence_data)
    evidence_data['nl_report_zh'] = nl_process.build_report_zh(evidence_data)
    evidence_data['_klee_file'] = klee_file       # 内部字段：最终 KLEE 文件路径
    evidence_data['_source_file'] = c_file        # 内部字段：原始源码路径
    evidence_data['_run_dir'] = run_dir           # 内部字段：本次运行输出目录

    # 7. 保存 evidence.json 到运行目录
    out_path = evidence.save(evidence_data, os.path.join(run_dir, 'evidence.json'))
    log('[完成] evidence.json -> %s' % out_path)
    evidence_data['_out_path'] = out_path
    return evidence_data
