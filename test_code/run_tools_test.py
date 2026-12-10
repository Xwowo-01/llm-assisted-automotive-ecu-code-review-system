# -*- coding: utf-8 -*-
"""
三种符号工具测试运行脚本
  cppcheck : 静态编码规范检查（含 MISRA）
  CBMC     : MC/DC 覆盖率
  KLEE     : 符号执行（Docker，需 Docker Desktop 已运行）

用法：
  python run_tools_test.py

约定：
  test_cases/*.c       普通 C 代码 -> 跑 cppcheck + CBMC
  test_cases/*_klee.c  KLEE 插桩代码 -> 跑 KLEE

结果输出到 results/{cppcheck,cbmc,klee}/ 目录
"""
import os, sys, subprocess, glob, shutil

ROOT = os.path.dirname(os.path.abspath(__file__))
TEST_CASES = os.path.join(ROOT, 'test_cases')
RESULTS = os.path.join(ROOT, 'results')

CPPCHECK = os.path.join(ROOT, 'tools', 'cppcheck', 'cppcheck.exe')
CBMC = os.path.join(ROOT, 'tools', 'cbmc', 'bin', 'cbmc.exe')
VENV_PYTHON = os.path.join(ROOT, '.venv', 'Scripts', 'python.exe')

sys.path.insert(0, os.path.join(ROOT, 'symbolic_reasoning'))
from smt_to_readable import translate_full

KLEE_IMAGE = 'klee/klee:3.0'
CONT_WS = '/workspace'


def log(msg=''):
    print(msg, flush=True)


def banner(t):
    log()
    log('=' * 70)
    log('  ' + t)
    log('=' * 70)


def run(cmd, timeout=900):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding='utf-8', errors='replace', timeout=timeout)
        return r.returncode, r.stdout or '', r.stderr or ''
    except subprocess.TimeoutExpired:
        return -1, '', '[超时] 命令超过 %ds 被终止' % timeout
    except Exception as e:
        return -1, '', '[异常] %s' % e


def write_result(sub, name, content):
    d = os.path.join(RESULTS, sub)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name)
    with open(p, 'w', encoding='utf-8') as f:
        f.write(content)
    return p


# ---------------- cppcheck ----------------
def run_cppcheck(src):
    banner('cppcheck 静态检查 (MISRA)')
    name = os.path.splitext(os.path.basename(src))[0]
    cmd = [
        CPPCHECK,
        '--addon=misra.py',
        '--addon-python=' + VENV_PYTHON,
        '--enable=warning,style,performance,portability',
        '--template={file}:{line}:{column}: [{id}] {severity}: {message}',
        src,
    ]
    code, out, err = run(cmd)
    content = (out + '\n' + err).strip() or '(无输出)'
    content += '\n\n[exit code: %s]' % code
    p = write_result('cppcheck', name + '.txt', content)
    log('[OK] 已输出 -> %s' % p)
    log('----- 输出预览 -----')
    log(content[:1500])
    return code


# ---------------- CBMC ----------------
def run_cbmc(src):
    banner('CBMC MC/DC 覆盖率')
    name = os.path.splitext(os.path.basename(src))[0]
    cmd = [CBMC, '--cover', 'mcdc', src]
    code, out, err = run(cmd)
    content = (out + '\n' + err).strip() or '(无输出)'
    content += '\n\n[exit code: %s]' % code
    p = write_result('cbmc', name + '.txt', content)
    log('[OK] 已输出 -> %s' % p)
    log('----- 输出预览 -----')
    log(content[:1500])
    return code


# ---------------- KLEE ----------------
def docker_running():
    code, _, _ = run(['docker', 'info'], timeout=30)
    return code == 0


def klee_run(vol_src, args, timeout=900):
    base = ['docker', 'run', '--rm', '-v', '%s:%s' % (vol_src, CONT_WS), '--user', 'root', KLEE_IMAGE]
    return run(base + args, timeout=timeout)


def extract_ktest_summary(out_dir, vol_src):
    ktests = sorted(os.path.basename(f) for f in glob.glob(os.path.join(out_dir, '*.ktest')))
    if not ktests:
        return '未生成 .ktest 测试用例。\n'
    base = os.path.basename(out_dir)
    lines = []
    for kt in ktests:
        code, out, err = klee_run(vol_src, ['ktest-tool', '%s/%s/%s' % (CONT_WS, base, kt)])
        var_values = {}
        ls = (out + err).splitlines()
        for i, ln in enumerate(ls):
            if 'name:' in ln and 'object' in ln:
                nm = ln.split('name:')[-1].strip().strip("'")
                for j in range(i + 1, min(i + 10, len(ls))):
                    if 'int :' in ls[j]:
                        var_values[nm] = ls[j].split('int :')[-1].strip()
                        break
        smt = os.path.join(out_dir, kt.replace('.ktest', '.smt2'))
        raw, cexpr, nlang = '无约束', '', ''
        if os.path.exists(smt):
            with open(smt, encoding='utf-8', errors='ignore') as f:
                txt = f.read()
            raw, cexpr, nlang = translate_full(txt)
        vstr = ', '.join('%s=%s' % (k, v) for k, v in var_values.items()) or '无法解析'
        block = '%s : %s\n' % (kt, vstr)
        if raw:
            block += '  原始约束: %s\n' % raw
        if cexpr:
            block += '  C表达式: %s\n' % cexpr
        if nlang:
            block += '  自然语言: %s\n' % nlang
        lines.append(block)
    return '\n'.join(lines)


def run_klee(src):
    banner('KLEE 符号执行 (Docker)')
    name = os.path.splitext(os.path.basename(src))[0]
    if not docker_running():
        log('[跳过] Docker Desktop 未运行。请先启动 Docker Desktop，再重跑本脚本。')
        write_result('klee', name + '_skipped.txt', 'Docker Desktop 未运行，跳过 KLEE。\n')
        return -1
    vol_src = TEST_CASES.replace('\\', '/')
    # 清理旧 klee-out-*
    for d in glob.glob(os.path.join(TEST_CASES, 'klee-out-*')):
        shutil.rmtree(d, ignore_errors=True)
    # 1) 容器内编译为 LLVM 位码
    bc = '%s/%s.bc' % (CONT_WS, name)
    src_in = '%s/%s' % (CONT_WS, os.path.basename(src))
    code, out, err = klee_run(vol_src, ['clang', '-I', '/usr/include/klee', '-emit-llvm', '-g', '-c', src_in, '-o', bc])
    if code != 0:
        log('[编译失败]')
        log((out + err)[:2000])
        write_result('klee', name + '_compile_err.txt', out + '\n' + err)
        return code
    # 2) 运行 KLEE
    code, out, err = klee_run(vol_src, ['klee', '--write-smt2s', '--smtlib-human-readable', '--smtlib-display-constants=dec', bc])
    content = (out + '\n' + err).strip() or '(无输出)'
    # 3) 提取测试用例摘要（变量值 + 路径约束）
    outdirs = sorted(glob.glob(os.path.join(TEST_CASES, 'klee-out-*')))
    if outdirs:
        content += '\n\n========== 测试用例摘要 ==========\n'
        content += extract_ktest_summary(outdirs[-1], vol_src)
    content += '\n\n[exit code: %s]' % code
    p = write_result('klee', name + '.txt', content)
    log('[OK] 已输出 -> %s' % p)
    log('----- 输出预览 -----')
    log(content[:1500])
    return code


def main():
    banner('三种符号工具测试运行')
    missing = []
    for label, p in [('cppcheck', CPPCHECK), ('CBMC', CBMC)]:
        if not os.path.exists(p):
            missing.append('%s (%s)' % (label, p))
    if missing:
        log('[错误] 未找到工具：%s' % '；'.join(missing))
        sys.exit(1)
    if not os.path.isdir(TEST_CASES):
        log('[错误] 未找到 test_cases 目录：%s' % TEST_CASES)
        sys.exit(1)

    klee_files = sorted(glob.glob(os.path.join(TEST_CASES, '*_klee.c')))
    clean_files = sorted(f for f in glob.glob(os.path.join(TEST_CASES, '*.c')) if not f.endswith('_klee.c'))
    log('待测普通 C 文件：%s' % ([os.path.basename(f) for f in clean_files] or '无'))
    log('KLEE 插桩文件：%s' % ([os.path.basename(f) for f in klee_files] or '无'))

    for f in clean_files:
        run_cppcheck(f)
        run_cbmc(f)
    for f in klee_files:
        run_klee(f)

    banner('全部结束，结果见 results/ 目录')


if __name__ == '__main__':
    main()
