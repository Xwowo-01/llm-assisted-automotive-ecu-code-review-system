# 大模型辅助汽车电控代码审查系统

AutoMIL 面向独立的汽车电控 C11 模块。输入一个 C 文件和对应的功能说明，系统用 Cppcheck 检查代码及 MISRA 规则子集，用 CBMC 做有界属性验证和覆盖分析，用 KLEE 探索路径并生成输入样本。工作站把工具证据和知识图谱检索结果交给所选模型，生成能回查源码、需求和工具证据的中文审查报告。

| 入口 | 用途 |
| --- | --- |
| `Launch_AutoMIL_Review.cmd` / `python app.py` | 新版审查工作站，导入案例、复核输入、运行分析、查看证据和报告 |
| `Launch_Symbolic_Review.cmd` / `python symbolic_review.py` | 独立符号分析桌面版，可在未恢复知识包和未连接模型时使用 |
| `python -m symbolic_reasoning.headless` | 独立命令行，支持 `prepare`、`run`、`resume`、`batch` |
| `Launch_Knowledge_Graph.cmd` / `python -m graph_explorer` | 浏览本地图谱导出表 |
| `python -m review_prompt` / `python -m review_studio.batch` | 分别生成英文提示词和运行无界面工作站流程，需要本地知识包 |

分析范围为单文件、最多 500 行的受支持 C11 子集，采用 x86-64 Linux LP64 模型。视案例而定，需要确认初始化和周期函数。硬件 I/O、多文件集成、复杂别名和外部调用需要额外建模。覆盖结果受输入域、运行预算和展开上界限制。量产功能安全评估需要结合系统需求和独立验证。

## 系统演示

录屏以自适应巡航模块为例，展示案例导入、工具运行、证据追溯和报告生成。[下载完整演示视频（MP4，17 分 44 秒，约 202 MiB）](https://github.com/Xwowo-01/llm-assisted-automotive-ecu-code-review-system/releases/download/source-snapshot-2026-12-10/automil-demo.mp4)

![审查工作站的符号证据页面，显示覆盖统计、KLEE 路径及原始 SMT 文件定位](docs/images/symbolic-evidence.png)

<details>
<summary>查看审查报告和知识图谱界面</summary>

![审查工作站的中文审查报告](docs/images/review-report.png)

![按 K1–K8 领域组织的知识图谱浏览器](docs/images/knowledge-graph.png)

</details>

## 1. 安装 Python 和 Windows 工具

以 Windows x64、Python 3.12 和 Ubuntu 22.04（WSL 2）为基线。在 PowerShell 中执行以下命令。也可以用 Python 3.12 可执行文件的完整路径创建虚拟环境。

```powershell
git clone https://github.com/Xwowo-01/llm-assisted-automotive-ecu-code-review-system.git
cd llm-assisted-automotive-ecu-code-review-system
py -3.12 -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r symbolic_reasoning/desktop/requirements.txt
& $python -c "import clang.cindex, z3, ziglang; from PyQt6.QtWidgets import QApplication"
```

Python 依赖包含 PyQt6、libclang、Z3 和 Zig。工作站自动查找 Zig、Clang 或 GCC 作为 C11 编译器，CBMC 使用 Python 环境中的 Zig 进行预处理。

| 组件 | 安装位置 |
| --- | --- |
| Cppcheck 2.21.0 | 安装 Windows 版。将安装目录放到 `tools/cppcheck/`，保留 `cppcheck.exe`、`addons/misra.py` 及随附配置目录。 |
| CBMC 6.11.0 | 安装 Windows x64 版。将安装目录放到 `tools/cbmc/`，保留 `bin/cbmc.exe` 及随附文件。 |

新版工作站也能从 Windows `PATH` 查找这两项工具。独立符号分析命令行及旧版使用项目相对路径。从项目根目录检查版本和 MISRA 插件：

```powershell
& .\tools\cppcheck\cppcheck.exe --version
& .\tools\cppcheck\cppcheck.exe --addon=misra.py --addon-python="$((Resolve-Path $python).Path)" .\tools\smoke_misra.c
& .\tools\cbmc\bin\cbmc.exe --version
```

第二条命令的 MISRA 诊断属于测试样例的预期输出。[Cppcheck 发行页](https://github.com/cppcheck-opensource/cppcheck/releases) · [CBMC 发行页](https://github.com/diffblue/cbmc/releases/tag/cbmc-6.11.0)

## 2. 配置新版工作站使用的 WSL KLEE

`app.py`、`symbolic_review.py` 和 `symbolic_reasoning.headless` 使用 WSL 中的 KLEE 3.0 与 LLVM 13。KLEE 的源码、构建目录和运行时也供项目的路径观测组件使用。

在 PowerShell 安装 WSL 发行版，已安装时可直接执行后两条命令。首次安装按 Windows 提示重启并为 Ubuntu 创建账户。

```powershell
wsl --install -d Ubuntu-22.04
wsl --list --verbose
wsl -d Ubuntu-22.04
```

在 Ubuntu shell 中构建 KLEE：

```bash
sudo apt-get update
sudo apt-get install -y build-essential clang-13 llvm-13-dev libz3-dev cmake ninja-build zlib1g-dev libsqlite3-dev libcap-dev curl unzip python3

mkdir -p "$HOME/.local/share/c-review"
cd "$HOME/.local/share/c-review"
curl -fL https://github.com/klee/klee/archive/refs/tags/v3.0.zip -o klee-3.0-src.zip
unzip klee-3.0-src.zip
chmod +x klee-3.0/tools/klee-stats/klee-stats klee-3.0/scripts/*.sh
cmake -S klee-3.0 -B build -G Ninja \
  -DLLVM_CONFIG_BINARY=/usr/bin/llvm-config-13 \
  -DLLVMCC=/usr/bin/clang-13 -DLLVMCXX=/usr/bin/clang++-13 \
  -DENABLE_SOLVER_STP=OFF -DENABLE_SOLVER_Z3=ON \
  -DENABLE_TCMALLOC=OFF -DENABLE_SYSTEM_TESTS=OFF -DENABLE_DOCS=OFF \
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$HOME/.local"
cmake --build build -j 4
cmake --install build

"$HOME/.local/bin/klee" --version
clang-13 --version
llvm-link-13 --version
test -f build/build.ninja && test -x build/bin/klee && test -d "$HOME/.local/lib/klee/runtime"
```

预期 KLEE 显示 3.0，LLVM 显示 13.x，最后一条命令的退出码为 0。保留 `~/.local/share/c-review/klee-3.0` 和 `~/.local/share/c-review/build`。首次分析时可能需额外时间构建路径观测程序。[KLEE 3.0 · LLVM 13 构建说明](https://klee-se.org/releases/docs/v3.0/build-llvm13/)

## 3. 配置旧版 Docker KLEE

`python -m symbolic_reasoning.gui` 是旧版 PySide6 入口，使用 `klee/klee:3.0` 容器。安装并启动 Docker Desktop，选择 WSL 2 后端并启用 Linux 容器模式。在项目根目录的 PowerShell 检查：

```powershell
docker version
docker info --format '{{.OSType}}'
docker pull klee/klee:3.0
docker run --rm klee/klee:3.0 klee --version
docker run --rm --mount "type=bind,source=$((Get-Location).Path),target=/workspace,readonly" klee/klee:3.0 bash -lc 'clang -g -O0 -Xclang -disable-O0-optnone -emit-llvm -c /workspace/symbolic_reasoning/headless/tests/main.c -o /tmp/automil.bc && klee --output-dir=/tmp/automil-klee /tmp/automil.bc'
```

预期 `docker version` 有 Server 段，容器类型为 `linux`，KLEE 显示 3.0 并报告生成测试。旧版 GUI 可另装 `PySide6-Essentials==6.11.2`。新版工作站的「安装环境」检查使用第 2 节的 WSL KLEE。[Docker Desktop 安装说明](https://docs.docker.com/desktop/setup/install/windows-install/) · [KLEE 3.0 Docker 说明](https://klee-se.org/releases/docs/v3.0/docker/)

## 4. 恢复本地知识包

完整工作站、图谱检索和提示词组合需要同一版本的本地知识包。将自己的有效副本放回 `knowledge_materials/`（含 `RELEASE.json` 和原文）与 `knowledge_graph/v2/materials/`（含术语、实体和审查卡片）。保留原始文件字节。若本地有匹配的界面译文，可恢复 `review_studio/graph_zh.txt`。缺少译文时，界面使用节点原名称和建议原文。

```powershell
& $python -m knowledge_graph.build_graph
& $python -m knowledge_graph.v2.graph
& $python -m graph_explorer
```

前两条命令分别生成基础图谱和审查图谱的本地导出，图谱浏览器读取这些表格。若还需 Neo4j Browser，在导出后执行：

```powershell
& $python knowledge_graph/init_auth.py
docker compose -f knowledge_graph/compose.yaml up -d
docker compose -f knowledge_graph/compose.yaml ps
& $python knowledge_graph/import_neo4j.py --input knowledge_graph/v2/export --verify-only
& $python knowledge_graph/import_neo4j.py --input knowledge_graph/v2/export
```

Neo4j Browser 地址为 `http://127.0.0.1:7474`。初始化脚本生成本机认证文件。应用内检索在 Python 进程中加载知识包，Neo4j 用于独立的关系查询与浏览。

## 5. 连接模型并检查环境

启动 `Launch_AutoMIL_Review.cmd`，进入「安装环境 → 填写连接信息…」。将发行版填写为安装 KLEE 的 WSL 发行版名称，默认 `Ubuntu-22.04`。

| 连接方式 | 填写方法 |
| --- | --- |
| DeepSeek 官方 API | 选「DeepSeek 官方 API」，界面默认模型 `deepseek-flash`，服务地址为 `https://api.deepseek.com`。在界面输入密钥或设置 `DEEPSEEK_API_KEY` 环境变量。可选用当前用户的 Windows 凭据管理器保存密钥。 |
| 本机模型服务 | 在 LM Studio 或 Ollama 加载模型并启动 OpenAI 兼容服务。选「本机模型服务」，地址填写 `http://127.0.0.1:1234/v1`（LM Studio 示例）或 `http://127.0.0.1:11434/v1`（Ollama 示例），模型 ID 填写模型列表返回的精确值。需鉴权时使用 `AUTOMIL_LOCAL_MODEL_KEY`。 |

本机服务地址支持 `localhost` 或回环 IP。服务需支持 `GET /v1/models`、`POST /v1/chat/completions` 和 JSON 对象响应格式。可用 PowerShell 核对本机模型 ID，例如：

```powershell
(Invoke-RestMethod 'http://127.0.0.1:11434/v1/models').data | Select-Object -ExpandProperty id
```

保存后点击「检查安装环境」。C11 编译器、Cppcheck、CBMC、KLEE、知识图谱、审查模型六项显示「已就绪」，表示对应安装或模型列表通过检查。实际运行一次示例审查可进一步验证模型的 JSON 输出。选择云端模型运行完整审查时，源码、功能说明和相关证据会发送给配置的服务。
[DeepSeek API](https://api-docs.deepseek.com/) · [LM Studio 兼容端点](https://lmstudio.ai/docs/developer/openai-compat) · [Ollama 兼容接口](https://docs.ollama.com/api/openai-compatibility)

## 6. 运行示例和查看结果

刚克隆时可先用随附的电池冷却样例验证符号工具。以下操作无需知识包或模型：

```powershell
$sample = 'test_code/kg_examples/BatteryCoolingControl.c'
& $python -m symbolic_reasoning.headless prepare $sample --out results/quickstart
& $python -m symbolic_reasoning.headless run $sample --out results/quickstart --seconds 60 --unwind 8 --max-tests 24 --no-symbolic-floats --progress
```

打开终端输出的案例目录。`plan.json` 保存入口与变量设置，`report_zh.md` 和 `report.md` 汇总工具结果，`evidence.json` 和 `trace.csv` 可定位原始证据。示例命令固定浮点输入以快速检查链路。正式分析可去掉 `--no-symbolic-floats`，按需求设置输入范围和精度。若状态为 `awaiting_review`，依 `review.json` 的提示编辑同目录的 `review_plan.json`，然后用 `python -m symbolic_reasoning.headless resume <复核计划路径>` 继续。`completed` 表示流程完成，报告里的缺陷和未满足的覆盖目标仍需逐项确认。

安装完整环境后，在工作站选择「案例 → 打开电池冷却示例」，或新建案例并导入自己的 C 文件与 UTF-8 功能说明。在「案例材料」核对入口和变量，运行本地分析查看符号证据与图谱，再按需运行完整审查。案例默认保存在 `results/review_studio/`。

```powershell
& $python -m review_studio.batch --demo
& $python -m review_prompt run $sample test_code/kg_examples/BatteryCoolingControl_Description.txt
```

`review_studio.batch --demo` 使用本地工具和知识图谱。加 `--review` 会调用已配置的模型。`review_prompt run` 生成英文提示词与输入记录，支持用 `--run-dir` 复用同源符号归档。

## 仓库目录

| 路径 | 内容 |
| --- | --- |
| `review_studio/` | 工作站界面、工具检查、案例管理、模型接入和报告 |
| `symbolic_reasoning/` | 符号分析、路径解释、覆盖建模、独立桌面版和旧版入口 |
| `knowledge_graph/`、`graph_explorer/` | 图谱构建与检索、Neo4j 导入和桌面浏览器 |
| `tools/`、`test_code/` | 支持源码、工具脚本、随附小样例和回归检查 |

## 发布范围与许可

仓库提供源代码、运行配置模板与小型测试样例，供公开查阅。数据集、历史文档、知识资料与图谱导出、API 凭据、第三方工具安装包和运行结果由使用者在本地保管。当前暂未授予开源许可。
