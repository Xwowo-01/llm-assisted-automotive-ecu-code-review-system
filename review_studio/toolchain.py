"""Machine-local tool entries and the C11 case admission check."""
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from importlib.util import find_spec
from urllib import request, error
from urllib.parse import urlsplit
from ipaddress import ip_address

from symbolic_reasoning.headless.backends import BACKGROUND_FLAGS, CBMC, CPPCHECK
from symbolic_reasoning.headless.model import ROOT
from symbolic_reasoning.headless.storage import project_temp
from symbolic_reasoning.secret_store import resolve_key
from knowledge_graph.batch_retrieve import save_json
from .model_credentials import read_key

SETTINGS = ROOT / "results/review_studio/local_tools.json"
CONNECTION_FIELDS = ("provider", "distro", "local_url", "local_model")
DEEPSEEK_DEFAULTS = {"deepseek_thinking": "enabled", "deepseek_effort": "max"}
DEEPSEEK_EFFORTS = {"low": "低", "high": "高", "max": "最高"}


def deepseek_options(cfg):
    settings = {**DEEPSEEK_DEFAULTS, **cfg}
    mode, effort = settings["deepseek_thinking"], settings["deepseek_effort"]
    if mode not in ("enabled", "disabled") or effort not in tuple(DEEPSEEK_EFFORTS):
        raise ValueError("DeepSeek 思考模式或推理等级无效，请检查模型设置。")
    options = {"thinking": {"type": mode}}
    if mode == "enabled":
        options["reasoning_effort"] = effort
    return options


def defaults():
    zig = find_spec("ziglang")
    zig_exe = Path(zig.origin).parent / ("zig.exe" if os.name == "nt" else "zig") if zig else None
    compiler = zig_exe if zig_exe and zig_exe.is_file() else shutil.which("clang") or shutil.which("gcc") or ""
    return dict(compiler=str(compiler), cppcheck=str(CPPCHECK if CPPCHECK.is_file() else shutil.which("cppcheck") or CPPCHECK),
                cbmc=str(CBMC if CBMC.is_file() else shutil.which("cbmc") or CBMC),
                distro="Ubuntu-22.04", graph=str(ROOT/"knowledge_graph"),
                provider="deepseek", deepseek_model="deepseek-flash",
                local_url="http://127.0.0.1:1234/v1", local_model="", **DEEPSEEK_DEFAULTS)


def load():
    cfg = defaults()
    if SETTINGS.is_file():
        values = json.loads(SETTINGS.read_bytes())
        if not isinstance(values, dict):
            raise ValueError("本地工具配置文件格式错误。")
        cfg.update({k:v for k,v in values.items() if k in (*CONNECTION_FIELDS, *DEEPSEEK_DEFAULTS) and isinstance(v,str)})
        deepseek_options(cfg)
    return cfg


def save(cfg):
    cfg = {**DEEPSEEK_DEFAULTS, **cfg}
    deepseek_options(cfg)
    if cfg["local_url"].strip():
        local_base(cfg["local_url"])
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    save_json(SETTINGS, {key:cfg[key] for key in (*CONNECTION_FIELDS, *DEEPSEEK_DEFAULTS)})


def native(args, cwd, timeout=30):
    try:
        proc = subprocess.run(args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, creationflags=BACKGROUND_FLAGS, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"工具启动失败或超时，请核对安装环境。\n{args[0]}\n{exc}") from None
    def decode(raw):
        # WSL launcher diagnostics can use UTF-16 even when its Linux child emits UTF-8.
        encoding = "utf-16-le" if b"\x00" in raw[:128] else "utf-8-sig"
        return raw.decode(encoding, errors="replace").strip().lstrip("\ufeff")
    return proc.returncode, "\n".join(s for s in (decode(proc.stdout),decode(proc.stderr)) if s)


def compile_source(data, name, executable):
    if not executable.strip():
        raise ValueError("缺少 C11 编译器。请补齐安装包或安装 GCC、Clang 后重新检查安装环境。")
    binary = shutil.which(executable)
    if not binary:
        raise ValueError("找不到 C11 编译器，请补齐安装后重试。\n" + executable)
    exe = Path(binary).resolve()
    with tempfile.TemporaryDirectory(dir=project_temp()) as tmp:
        folder = Path(tmp)
        # Separate the source and object names even if the user chose an unusual filename.
        src = folder / Path(name).name
        src.write_bytes(data)
        obj = folder/"module.o"
        flags = ["-std=c11", "-Wall", "-Wextra"]
        if exe.stem.lower() == "zig":
            lib = exe.parent/"lib"
            system = lib/"libc/include"
            flags = ["-cc1", "-triple", "x86_64-unknown-linux-gnu", "-emit-obj", *flags]
            for headers in (lib/"include", *(system/d for d in ("x86_64-linux-gnu","generic-glibc","x86-linux-any","any-linux-any"))):
                flags += ["-internal-isystem", str(headers)]
        else:
            flags += ["-x", "c", "-c"]
        code, diagnostics = native([str(exe), *flags, "-o", str(obj), str(src)], folder)
        diagnostics = diagnostics.replace(str(src), src.name).replace(src.as_posix(), src.name)
        if code or not obj.is_file():
            raise ValueError(f"C11 编译未通过，案例未创建。请根据诊断修改源码或编译器配置后重试。\n"
                             f"{diagnostics or '编译器未生成目标文件'}")
    return dict(compiler=str(exe), standard="C11", warnings=len(re.findall(r"\bwarning:", diagnostics, re.I)),
                diagnostics=diagnostics)


def local_base(value):
    base = value.strip().rstrip("/")
    url = urlsplit(base)
    host = url.hostname or ""
    try:
        loopback = ip_address(host).is_loopback
    except ValueError:
        loopback = host.lower() == "localhost"
    if url.scheme not in {"http","https"} or not loopback or url.username or url.password or url.query or url.fragment:
        raise ValueError("本机模型地址应使用 localhost 或回环 IP，例如 http://127.0.0.1:1234/v1。")
    return base


def model_entry(cfg, session_key=None):
    if cfg["provider"] == "deepseek":
        key = session_key or read_key() or resolve_key()
        if not key:
            raise ValueError("尚未配置 DeepSeek API 密钥。")
        base, model = "https://api.deepseek.com", cfg["deepseek_model"].strip()
    elif cfg["provider"] == "local":
        base, model = local_base(cfg["local_url"]), cfg["local_model"].strip()
        key = os.environ.get("AUTOMIL_LOCAL_MODEL_KEY", "")
    else:
        raise ValueError("请选择本地模型或 DeepSeek API。")
    if not model:
        raise ValueError("请填写服务提供的模型 ID。")
    return base, model, key


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def model_request(base, route, key, timeout, payload=None):
    headers = {"Content-Type":"application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = request.Request(base + "/" + route, headers=headers,
                          data=json.dumps(payload).encode() if payload is not None else None)
    handlers = [NoRedirect()]
    if urlsplit(base).hostname != "api.deepseek.com":
        handlers.append(request.ProxyHandler({}))
    try:
        with request.build_opener(*handlers).open(req, timeout=timeout) as resp:
            return json.load(resp)
    except error.HTTPError as exc:
        raise ValueError(f"模型服务 HTTP {exc.code}，请检查服务地址、模型权限或认证配置。") from None
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取模型服务响应。{exc}") from None
