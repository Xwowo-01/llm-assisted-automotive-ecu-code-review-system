import subprocess
import os
import sys
import time
import re
import shutil
from collections import Counter

# 配置
WINDOWS_CODE_DIR = r"F:\klee_projects"        # 修改为你的 Windows 代码目录
CONTAINER_WORKSPACE = "/workspace"            # 容器内挂载点
C_FILE = "test.c"                             # 要分析的 C 文件名
KLEE_IMAGE = "klee/klee:3.0"
OUTPUT_FILE = os.path.join(WINDOWS_CODE_DIR, "klee_output.txt")  # 最终输出文件


def ensure_docker_running():
    try:
        subprocess.run(["docker", "info"], check=True, capture_output=True)
        print("✅ Docker 已运行")
    except subprocess.CalledProcessError:
        print("⚠️ Docker 未运行，正在尝试启动 Docker Desktop...")
        docker_path = r"C:\Program Files\Docker\Docker\Docker Desktop.exe"
        if os.path.exists(docker_path):
            subprocess.Popen([docker_path], shell=True)
            for _ in range(30):
                time.sleep(2)
                try:
                    subprocess.run(["docker", "info"], check=True, capture_output=True)
                    print("✅ Docker 已启动")
                    return
                except:
                    pass
            raise RuntimeError("Docker 启动超时，请手动启动 Docker Desktop")
        else:
            raise RuntimeError("未找到 Docker Desktop，请手动启动")


def run_command_in_container(cmd_args, return_output=False):
    base_cmd = [
        "docker", "run", "--rm",
        "-v", f"{WINDOWS_CODE_DIR}:{CONTAINER_WORKSPACE}",
        "--user", "root",
        "--ulimit", "stack=-1:-1",
        KLEE_IMAGE,
    ]
    full_cmd = base_cmd + cmd_args
    try:
        result = subprocess.run(full_cmd, capture_output=True, text=True, check=False)
        output = result.stdout + result.stderr
        if result.returncode != 0:
            raise subprocess.CalledProcessError(result.returncode, full_cmd, output)
        return output
    except subprocess.CalledProcessError as e:
        raise e


def deduplicate_warnings(output):
    lines = output.splitlines()
    deduped = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("warning:") or line.startswith("WARNING:"):
            j = i + 1
            while j < len(lines) and lines[j] == line:
                j += 1
            count = j - i
            if count > 1:
                deduped.append(f"{line} (repeated {count} times)")
            else:
                deduped.append(line)
            i = j
        else:
            deduped.append(line)
            i += 1
    return "\n".join(deduped)


def extract_ktest_summary(out_dir):
    """
    从 klee-out 目录中提取所有 .ktest 文件的简化摘要（变量值 + 路径约束）。
    约束从对应的 .smt2 文件中读取，并经过后处理：
      - 将 (_ bvX 32) 替换为 X（十进制数字）
      - 保留变量名（a, b 等）
    输出格式：
      test000001.ktest : a=1, b=0
        约束: (assert (bvslt (select b 3) ...))
      （空行）
      test000002.ktest : ...
    """
    ktest_files = sorted([f for f in os.listdir(out_dir) if f.endswith('.ktest')])
    if not ktest_files:
        return "未找到测试用例文件。"

    summaries = []
    for kt in ktest_files:
        kt_path = f"{CONTAINER_WORKSPACE}/{os.path.basename(out_dir)}/{kt}"
        try:
            # 1. 解析 .ktest 获取变量值
            output = run_command_in_container(["ktest-tool", kt_path], return_output=True)
            var_values = {}
            lines = output.splitlines()
            for i, line in enumerate(lines):
                if "name:" in line and "object" in line:
                    name_part = line.split("name:")[-1].strip().strip("'")
                    for j in range(i + 1, min(i + 10, len(lines))):
                        if "int :" in lines[j]:
                            int_part = lines[j].split("int :")[-1].strip()
                            var_values[name_part] = int_part
                            break

            # 2. 读取对应的 .smt2 文件（约束）
            smt2_file = os.path.join(out_dir, kt.replace('.ktest', '.smt2'))
            constraint = "无约束"
            if os.path.exists(smt2_file):
                with open(smt2_file, 'r', encoding='utf-8', errors='ignore') as f:
                    content = f.read()
                # 过滤注释行并压缩
                lines = content.splitlines()
                filtered = [line for line in lines if not line.lstrip().startswith(';')]
                merged = ' '.join(filtered)
                merged = ' '.join(merged.split())
                # ---- 替换位向量常量 (_ bvX 32) 为 X ----
                merged = re.sub(r'\(_ bv(\d+) 32\)', r'\1', merged)
                constraint = merged
            else:
                constraint = "无约束文件（请确认 KLEE 是否生成 .smt2）"

            # 3. 生成多行摘要（变量值行 + 约束行）
            if var_values:
                vars_str = ", ".join([f"{k}={v}" for k, v in var_values.items()])
                line1 = f"{kt} : {vars_str}"
                line2 = f"  约束: {constraint}"
                summary = line1 + "\n" + line2
            else:
                summary = f"{kt} : 无法解析变量值\n  约束: {constraint}"
            summaries.append(summary)
        except Exception as e:
            summaries.append(f"{kt} : 解析失败 ({e})")

    # 用两个换行符连接，实现测试用例之间空一行
    return "\n\n".join(summaries)


def parse_ktest_files_full(out_dir):
    """
    保留完整的 ktest-tool 输出（用于附录）。
    """
    ktest_files = sorted([f for f in os.listdir(out_dir) if f.endswith('.ktest')])
    if not ktest_files:
        return "未找到测试用例文件。"
    full = []
    for kt in ktest_files:
        kt_path = f"{CONTAINER_WORKSPACE}/{os.path.basename(out_dir)}/{kt}"
        try:
            output = run_command_in_container(["ktest-tool", kt_path], return_output=True)
            full.append(f"=== {kt} ===\n{output.strip()}\n")
        except Exception as e:
            full.append(f"=== {kt} ===\n解析失败: {e}\n")
    return "\n".join(full)


def main():
    # 0. 确保 Docker 运行
    ensure_docker_running()

    # ---- 清理旧的 KLEE 输出目录 ----
    print("🧹 清理旧的 KLEE 输出目录...")
    for item in os.listdir(WINDOWS_CODE_DIR):
        item_path = os.path.join(WINDOWS_CODE_DIR, item)
        if item.startswith('klee-out-') and os.path.isdir(item_path):
            shutil.rmtree(item_path)
            print(f"  已删除: {item}")
    if os.path.exists(OUTPUT_FILE):
        os.remove(OUTPUT_FILE)
        print(f"  已删除旧报告: {OUTPUT_FILE}")
    print("✅ 清理完成\n")

    # 1. 检查 C 文件是否存在
    c_file_path = os.path.join(WINDOWS_CODE_DIR, C_FILE)
    if not os.path.isfile(c_file_path):
        print(f"❌ 找不到 C 文件: {c_file_path}")
        sys.exit(1)

    final_output = []
    final_output.append("=" * 60)
    final_output.append("KLEE 分析报告")
    final_output.append(f"C 文件: {C_FILE}")
    final_output.append(f"时间: {time.strftime('%Y-%m-%d %H:%M:%S')}")
    final_output.append("=" * 60 + "\n")

    # 2. 编译
    print("🔨 正在编译...")
    bc_file = f"{CONTAINER_WORKSPACE}/{C_FILE.replace('.c', '.bc')}"
    compile_cmd = [
        "clang",
        "-I", "/usr/include/klee",
        "-emit-llvm",
        "-g",
        "-c",
        f"{CONTAINER_WORKSPACE}/{C_FILE}",
        "-o", bc_file
    ]
    try:
        compile_output = run_command_in_container(compile_cmd, return_output=True)
        final_output.append("[编译输出]")
        final_output.append(compile_output.strip())
        final_output.append("✅ 编译成功\n")
        print("✅ 编译成功")
    except subprocess.CalledProcessError as e:
        error_msg = e.output.strip()
        print(f"❌ 编译失败: {error_msg}")
        final_output.append("[编译失败]")
        final_output.append(error_msg)
        with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(final_output))
        sys.exit(1)

    # 3. 运行 KLEE（启用 SMT-LIB 生成并优化可读性）
    print("🚀 正在运行 KLEE ...")
    klee_cmd = [
        "klee",
        "--libc=uclibc",
        "--posix-runtime",
        "--write-smt2s",
        "--smtlib-human-readable",
        "--smtlib-display-constants=dec",
        bc_file   # 必须放在最后
    ]
    try:
        klee_output = run_command_in_container(klee_cmd, return_output=True)
    except subprocess.CalledProcessError as e:
        klee_output = e.output

    # 去重警告（控制台显示）
    deduped_klee = deduplicate_warnings(klee_output)
    print("\n[KLEE 输出（去重警告后）]")
    print(deduped_klee)
    print("✅ KLEE 分析完成")

    # 将完整 KLEE 输出保存（放在后面）
    final_output.append("[KLEE 执行输出（完整）]")
    final_output.append(klee_output)
    final_output.append("")

    # 4. 查找生成的 klee-out 目录
    out_dirs = [d for d in os.listdir(WINDOWS_CODE_DIR) if d.startswith('klee-out-')]
    if out_dirs:
        latest_out_dir = sorted(out_dirs)[-1]
        full_out_path = os.path.join(WINDOWS_CODE_DIR, latest_out_dir)

        # ---- 简化摘要（变量值 + 约束，多行格式） ----
        summary = extract_ktest_summary(full_out_path)
        final_output.insert(2, "[测试用例摘要（含约束）]\n" + summary + "\n")

        # ---- 附录：完整测试用例详情 ----
        final_output.append("[完整测试用例详情（附录）]")
        full_details = parse_ktest_files_full(full_out_path)
        final_output.append(full_details)
        final_output.append("")

        # 统计信息
        try:
            stats_cmd = ["klee-stats", "--to-csv", f"{CONTAINER_WORKSPACE}/{latest_out_dir}"]
            stats_output = run_command_in_container(stats_cmd, return_output=True)
            final_output.append("[KLEE 统计信息 (CSV)]")
            final_output.append(stats_output.strip())
        except Exception as e:
            final_output.append(f"[统计信息获取失败] {e}")
    else:
        final_output.append("[警告] 未找到任何 klee-out 目录，可能 KLEE 未生成测试用例。")

    # 5. 写入文件
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(final_output))
    print(f"📂 详细报告已保存至: {OUTPUT_FILE}")
    print("\n✅ 所有步骤完成，请查看报告文件获取完整信息。")


if __name__ == "__main__":
    main()