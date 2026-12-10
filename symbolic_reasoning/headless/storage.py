"""Process-local scratch and compiler cache paths for the Windows and WSL runners."""
import os
from pathlib import Path
import sys
import tempfile


RESULTS = Path(__file__).resolve().parents[2] / "results"


def project_temp():
    folder = RESULTS / "tmp"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def configure_storage():
    scratch = project_temp()
    cache = RESULTS / "tool_cache"
    paths = {"TMP": scratch, "TEMP": scratch, "TMPDIR": scratch, "XDG_CACHE_HOME": cache,
             "CLANG_MODULE_CACHE_PATH": cache / "clang", "ZIG_GLOBAL_CACHE_DIR": cache / "zig",
             "ZIG_LOCAL_CACHE_DIR": cache / "zig-local"}
    for folder in set(paths.values()):
        folder.mkdir(parents=True, exist_ok=True)
    os.environ.update({key: str(path) for key, path in paths.items()})
    tempfile.tempdir = str(scratch)
    sys.dont_write_bytecode = True
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    if os.name == "nt":
        # wsl.exe translates each Windows path to its mounted Linux path.
        forwarded = {name.upper() for name in paths} | {"PYTHONDONTWRITEBYTECODE"}
        keep = [item for item in os.environ.get("WSLENV", "").split(":")
                if item and item.split("/")[0].upper() not in forwarded]
        os.environ["WSLENV"] = ":".join([*keep, *(name + "/pu" for name in paths), "PYTHONDONTWRITEBYTECODE/u"])
