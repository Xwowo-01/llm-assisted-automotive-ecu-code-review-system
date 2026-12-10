# -*- coding: utf-8 -*-
"""证据聚合：把各子模块结果收敛成 evidence.json"""
import os
import time

from . import config


def aggregate(c_file, cfg, input_ok, input_reasons,
              instrument_info, cppcheck, cbmc, klee,
              violations, coverage, report):
    """汇总为 evidence.json 字典"""
    instr_file, injected_vars, mode = instrument_info
    evidence = {
        'meta': {
            'schema_version': '1.0',
            'module': 'symbolic_reasoning',
            'project': cfg.get('project', 'demo'),
            'c_file': os.path.basename(c_file),
            'asil_target': cfg.get('asil_target', 'C'),
            'timestamp': time.strftime('%Y-%m-%dT%H:%M:%S'),
            'tool_versions': {
                'cppcheck': '2.21.0', 'cbmc': '6.11.0', 'klee': config.KLEE_IMAGE,
            },
            'tool_status': {
                'cppcheck': 'ok' if cppcheck is not None else 'skipped',
                'cbmc': 'ok' if cbmc is not None else 'skipped',
                'klee': klee.get('status', 'skipped') if klee else 'skipped',
            },
        },
        'input_compliance': {'ok': input_ok, 'reasons': input_reasons},
        'instrumentation': {
            'mode': mode,
            'injected_vars': injected_vars,
            'instrumented_file': os.path.basename(instr_file) if instr_file else '',
            'compile_ok': (klee.get('status') == 'ok') if klee else False,
        },
        'static_violations': violations,
        'coverage': coverage,
        'symbolic': {
            'status': klee.get('status') if klee else 'skipped',
            'test_cases': klee.get('test_cases', []) if klee else [],
            'path_constraints': klee.get('path_constraints', []) if klee else [],
            'output': klee.get('output', '') if klee else '',
        },
        'nl_report': report,
        'traceability': _build_traceability(violations, coverage, klee),
    }
    return evidence


def _build_traceability(violations, coverage, klee):
    tr = {}
    for i, v in enumerate(violations, 1):
        eid = 'EVID-STATIC-%04d' % i
        v['id'] = eid
        tr[eid] = {'rule': v.get('rule', ''), 'file': v.get('file', ''), 'line': v.get('line', '')}
    if klee:
        for i, pc in enumerate(klee.get('path_constraints', []), 1):
            eid = 'EVID-CONSTRAINT-%04d' % i
            pc['id'] = eid
            tr[eid] = {'ktest': pc.get('ktest', '')}
        for i, tc in enumerate(klee.get('test_cases', []), 1):
            eid = 'EVID-TEST-%04d' % i
            tc['id'] = eid
            tr[eid] = {'ktest': tc.get('ktest', '')}
    return tr


def save(evidence, out_path=None):
    import json
    if out_path is None:
        out_path = os.path.join(config.RESULTS_DIR, 'evidence.json')
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(evidence, f, ensure_ascii=False, indent=2)
    return out_path
