# -*- coding: utf-8 -*-
"""三种工具调用：cppcheck / CBMC / KLEE，以及 Docker 状态检测与启动"""
import os
import re
import glob
import time
import shutil
import subprocess

from . import config
from . import smt_readable


def run(cmd, timeout=900):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding='utf-8', errors='replace', timeout=timeout)
        return r.returncode, r.stdout or '', r.stderr or ''
    except subprocess.TimeoutExpired:
        return -1, '', 'timeout after %ds' % timeout
    except Exception as e:
        return -1, '', 'exception: %s' % e


# ---------------- Docker ----------------
def docker_running():
    code, _, _ = run(['docker', 'info'], timeout=20)
    return code == 0


def find_docker_desktop():
    candidates = []
    which = shutil.which('docker')
    if which:
        # 例如 F:\DockerDesktop\resources\bin\docker.exe -> 上溯到 F:\DockerDesktop
        d = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(which))))
        candidates.append(os.path.join(d, 'Docker Desktop.exe'))
    candidates += [
        r'F:\DockerDesktop\Docker Desktop.exe',
        r'C:\Program Files\Docker\Docker\Docker Desktop.exe',
        r'C:\Program Files\Docker\Docker Desktop.exe',
    ]
    la = os.environ.get('LOCALAPPDATA', '')
    if la:
        candidates.append(os.path.join(la, 'Docker', 'Docker Desktop.exe'))
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


def start_docker(log=print, timeout=120):
    """启动 Docker Desktop 并等待 daemon 就绪。返回 (ok, message)"""
    if docker_running():
        log('Docker 已在运行')
        return True, 'already running'
    exe = find_docker_desktop()
    if not exe:
        log('未找到 Docker Desktop.exe')
        return False, 'Docker Desktop.exe not found'
    log('正在启动 Docker Desktop: %s' % exe)
    try:
        subprocess.Popen([exe], shell=True)
    except Exception as e:
        return False, 'launch failed: %s' % e
    for _ in range(timeout // 2):
        time.sleep(2)
        if docker_running():
            log('Docker 已就绪')
            return True, 'started'
    log('Docker 启动超时')
    return False, 'timeout'


# ---------------- cppcheck ----------------
def run_cppcheck(c_file):
    cmd = [config.CPPCHECK,
           '--addon=misra.py',
           '--addon-python=' + config.VENV_PYTHON,
           '--enable=warning,style,performance,portability',
           '--template={file}:{line}:{column}: [{id}] {severity}: {message}',
           c_file]
    code, out, err = run(cmd)
    return {'exit_code': code, 'output': out, 'stderr': err}


# ---------------- CBMC ----------------
def run_cbmc(c_file, entry_function=None, use_floatbv=False, nondet_static=False):
    """CBMC MC/DC 覆盖。无 main 的模块用 --function 做单元级分析；float 用 --floatbv；
    nondet_static（仅无 main 时有意义）：符号化静态状态变量，覆盖所有状态"""
    cmd = [config.CBMC]
    # 提供最小标准头桩（Windows 无 MSVC 时也能找到 stdint.h/stdbool.h 等）
    cmd += ['-I', os.path.join(config.TOOLS_DIR, 'c_headers')]
    if entry_function:
        cmd += ['--function', entry_function]
    if use_floatbv:
        cmd += ['--floatbv']
    if nondet_static and entry_function:
        cmd += ['--nondet-static']
    cmd += ['--cover', 'mcdc', c_file]
    code, out, err = run(cmd)
    return {'exit_code': code, 'output': out, 'stderr': err,
            'nondet_static': bool(nondet_static and entry_function)}


# ---------------- KLEE ----------------
def _klee_run(vol_src, args, timeout=900):
    base = ['docker', 'run', '--rm', '-v', '%s:%s' % (vol_src, config.CONT_WS),
            '--user', 'root', config.KLEE_IMAGE]
    return run(base + args, timeout=timeout)


def _extract_klee(out_dir, vol_src, scaled_vars=None, bool_vars=None):
    """从 klee-out 提取 test_cases 与 path_constraints（含可读化）；定点变量除以 scale 还原源码语义"""
    scaled_vars = set(scaled_vars or [])
    test_cases = []
    path_constraints = []
    ktests = sorted(os.path.basename(f) for f in glob.glob(os.path.join(out_dir, '*.ktest')))
    base = os.path.basename(out_dir)
    for kt in ktests:
        # 变量值（ktest-tool）
        vars_map = {}
        code, out, err = _klee_run(vol_src, ['ktest-tool', '%s/%s/%s' % (config.CONT_WS, base, kt)])
        ls = (out + err).splitlines()
        for i, ln in enumerate(ls):
            if 'name:' in ln and 'object' in ln:
                nm = ln.split('name:')[-1].strip().strip("'")
                for j in range(i + 1, min(i + 10, len(ls))):
                    if 'int :' in ls[j]:
                        val = ls[j].split('int :')[-1].strip()
                        if nm in scaled_vars:
                            val = '%.3f' % (int(val) / smt_readable.SCALE)
                        vars_map[nm] = val
                        break
        test_cases.append({'ktest': kt, 'vars': vars_map})
        # 约束（.smt2 可读化）
        smt = os.path.join(out_dir, kt.replace('.ktest', '.smt2'))
        if os.path.exists(smt):
            with open(smt, encoding='utf-8', errors='ignore') as f:
                raw, c_expr, english = smt_readable.translate_full(f.read(), bool_vars=bool_vars, scaled_vars=scaled_vars)
            path_constraints.append({
                'ktest': kt, 'raw': raw, 'c_expr': c_expr, 'english': english})
    return test_cases, path_constraints


def run_klee(instrumented_file, timeout=900, log=print, scaled_vars=None, bool_vars=None):
    """符号执行（Docker）。返回 dict。scaled_vars: 需除以 scale 还原源码语义的变量名；bool_vars: bool 变量名"""
    result = {
        'status': 'ok', 'output': '', 'compile_output': '',
        'test_cases': [], 'path_constraints': [], 'out_dir': None,
    }
    if not docker_running():
        result['status'] = 'skipped'
        result['output'] = 'Docker Desktop is not running.'
        log('[KLEE] 跳过：Docker 未运行')
        return result
    work_dir = os.path.dirname(os.path.abspath(instrumented_file))
    vol_src = work_dir.replace('\\', '/')
    fname = os.path.basename(instrumented_file)
    base = os.path.splitext(fname)[0]
    # 清理旧输出
    for d in glob.glob(os.path.join(work_dir, 'klee-out-*')):
        shutil.rmtree(d, ignore_errors=True)
    # 1) 容器内编译为 LLVM 位码
    bc = '%s/%s.bc' % (config.CONT_WS, base)
    src_in = '%s/%s' % (config.CONT_WS, fname)
    code, out, err = _klee_run(vol_src, ['clang', '-I', '/usr/include/klee',
                                         '-emit-llvm', '-g', '-c', src_in, '-o', bc], timeout)
    result['compile_output'] = (out + '\n' + err).strip()
    if code != 0:
        result['status'] = 'compile_failed'
        result['output'] = result['compile_output']
        log('[KLEE] 编译失败')
        return result
    # 2) 运行 KLEE
    code, out, err = _klee_run(vol_src, ['klee', '--write-smt2s', '--smtlib-human-readable',
                                         '--smtlib-display-constants=dec', bc], timeout)
    result['output'] = (out + '\n' + err).strip()
    # 3) 提取
    outdirs = sorted(glob.glob(os.path.join(work_dir, 'klee-out-*')))
    if outdirs:
        result['out_dir'] = outdirs[-1]
        result['test_cases'], result['path_constraints'] = _extract_klee(outdirs[-1], vol_src, scaled_vars, bool_vars)
    log('[KLEE] 完成，测试用例 %d 个' % len(result['test_cases']))
    return result
