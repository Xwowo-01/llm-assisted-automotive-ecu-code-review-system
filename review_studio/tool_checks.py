"""Installation inventory. Checks never launch a case analysis or a model review."""
from pathlib import Path
from importlib.util import find_spec
import json
import shutil

from knowledge_graph.v2.graph import build
from knowledge_graph.v2.recognize import Lexicon, SOURCE_FILESYSTEM
from symbolic_reasoning.headless.model import ROOT
from . import toolchain

NAMES = {"compiler":"C11 编译器", "cppcheck":"Cppcheck", "cbmc":"CBMC",
         "klee":"KLEE", "graph":"知识图谱", "model":"审查模型"}
GUIDE = {"compiler":"请补齐项目的 Zig 编译器，或安装 GCC、Clang 并加入 PATH。",
         "cppcheck":"请安装带 MISRA 插件的 Cppcheck，或补齐 tools/cppcheck。",
         "cbmc":"请检查 tools/cbmc 和随软件提供的 Zig 预处理器。",
         "klee":"请确认已安装项目的 WSL KLEE 环境，并在「填写连接信息」中核对发行版名称。",
         "graph":"请从同一发行包补齐 knowledge_graph 和 knowledge_materials 两个目录。",
         "model":"请在「填写连接信息」中确认所选模型服务和认证信息。"}

# Fixed commands only. The selected distro is passed separately to wsl.exe.
WSL_INVENTORY = """
for program in clang-13 llvm-link-13 python3 ninja timeout; do
    command -v "$program" >/dev/null || { echo "Missing: $program"; exit 1; }
done
for item in ".local/bin/klee" ".local/share/c-review/build/bin/klee" ".local/share/c-review/build/build.ninja" ".local/share/c-review/klee-3.0/lib/Core/Executor.cpp" ".local/lib/klee/runtime"; do
    test -e "$HOME/$item" || { echo "Missing: ~/$item"; exit 1; }
done
"$HOME/.local/bin/klee" --version
"""


def version(args):
    code, output = toolchain.native(args, ROOT, timeout=12)
    lines = [line for line in output.splitlines() if line.strip() and "\0" not in line]
    if code or not lines:
        raise ValueError("入口不可用。" + (" " + lines[-1] if lines else ""))
    return lines[0]


def check(key, entries, session_key=None):
    if key == "model":
        base, model, secret = toolchain.model_entry(entries, session_key)
        models = toolchain.model_request(base, "models", secret, 8)
        ids = [v["id"] for v in models.get("data", []) if isinstance(v,dict) and isinstance(v.get("id"),str)]
        if model not in ids:
            raise ValueError(f"服务已连接，但未公布所选模型 {model}。可用模型：" + ("、".join(ids) or "无"))
        return "已就绪", "模型入口已确认 · " + model
    if key == "graph":
        graph = build()
        Lexicon(graph)
        domains={n["domain"] for n in graph.nodes.values() if n["kind"]=="ReviewCheck"}
        missing={f"K{i}" for i in range(1,9)}-domains
        if missing:
            raise ValueError("缺少审查领域："+"、".join(sorted(missing)))
        if not json.loads(SOURCE_FILESYSTEM.read_bytes()):
            raise ValueError("图谱的源码检索配置为空。")
        return "已就绪", f"知识包已校验 · {len(graph.nodes)} 个节点、{len(graph.identities)} 条关系"
    if key == "compiler":
        toolchain.compile_source(b'_Static_assert(_Generic(1, int: 1, default: 0), "C11");\nint probe(void){return 1;}',
                                 "probe.c", entries[key])
        return "已就绪", "支持 C11 · " + entries[key]
    if key == "klee":
        info = version(["wsl.exe","-d",entries["distro"],"--exec","sh","-c",WSL_INVENTORY])
        return "已就绪", entries["distro"] + " · " + info
    info = version([entries[key],"--version"])
    if key == "cppcheck":
        directory = Path(shutil.which(entries[key]) or entries[key]).parent
        if not any((directory/p).is_file() for p in ("addons/misra.py","misra.py","../share/Cppcheck/addons/misra.py")):
            raise ValueError("已找到 Cppcheck，缺少 MISRA 插件。请补齐安装包中的 addons 目录。")
        return "已就绪", info + " · 已找到 MISRA 插件"
    zig = find_spec("ziglang")
    if not zig or not any((Path(zig.origin).parent/n).is_file() for n in ("zig.exe","zig")):
        raise ValueError("已找到 CBMC，缺少其使用的 Zig 预处理器。请补齐项目依赖。")
    return "已就绪", "CBMC " + info + " · 已找到预处理器"
