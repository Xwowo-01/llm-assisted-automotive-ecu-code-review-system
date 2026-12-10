"""Native Cppcheck and CBMC tasks. Raw stdout/stderr are authoritative."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

from .model import ROOT

CPPCHECK = ROOT / "tools/cppcheck/cppcheck.exe"
CBMC = ROOT / "tools/cbmc/bin/cbmc.exe"
# Analysis commands use redirected I/O even when the parent is a windowed Python process.
BACKGROUND_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

class AnalysisStopped(Exception):
    def __init__(self, folder):
        self.folder = folder
        super().__init__("Analysis stopped")


def check_stop(folder):
    if (folder / ".stop-requested").exists():
        raise AnalysisStopped(folder)


def _stop_command(proc, d, wsl_prefix, group_file):
    if proc.poll() is not None:
        return
    try:
        _stop_tree(proc, d, wsl_prefix, group_file)
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        if proc.poll() is None:
            proc.kill()


def _stop_tree(proc, d, wsl_prefix, group_file):
    if wsl_prefix:
        # Each WSL command owns its own Linux session. Read the PGID in the
        # same distro and run directory, never signal another analysis.
        subprocess.run([*wsl_prefix, "sh", "-c",
                        'i=0; while [ ! -s "$1" ] && [ "$i" -lt 30 ]; do sleep 0.1; i=$((i+1)); done; '
                        'if read -r p < "$1"; then case "$p" in ""|*[!0-9]*) exit 1;; esac; [ "$p" -gt 1 ] && /bin/kill -KILL -- "-$p"; fi',
                        "srh-stop", group_file.name], cwd=d, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=6, check=False, creationflags=BACKGROUND_FLAGS)
    elif os.name == "nt":
        subprocess.run(["taskkill.exe", "/PID", str(proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=6, check=False, creationflags=BACKGROUND_FLAGS)


def command(d, key, argv, timeout):
    check_stop(d)
    argv = list(map(str, argv))
    start = time.monotonic()
    out, err = key + ".out", key + ".errlog"
    with (d / out).open("wb") as stdout, (d / err).open("wb") as stderr:
        wsl = argv[:4] if argv[:1] == ["wsl.exe"] and argv[3:4] == ["--exec"] else []
        group_file = d / ".active-wsl-group"
        launch = argv
        if wsl and os.environ.get("SRH_GUI_CONTROL") == "1":
            group_file.unlink(missing_ok=True)
            launch = [*wsl, "setsid", "--wait", "sh", "-c",
                      'printf "%s\n" "$$" > "$1"; shift; exec "$@"', "srh-run", group_file.name, *argv[4:]]
        else:
            wsl = []
        try:
            with subprocess.Popen(launch, cwd=d, stdout=stdout, stderr=stderr, stdin=subprocess.DEVNULL,
                                  creationflags=BACKGROUND_FLAGS) as proc:
                try:
                    while True:
                        check_stop(d)
                        remaining = start + timeout - time.monotonic()
                        if remaining <= 0:
                            _stop_command(proc, d, wsl, group_file)
                            status, code = "timeout", None
                            break
                        try:
                            code = proc.wait(min(remaining, 0.25))
                            status = "finished"
                            break
                        except subprocess.TimeoutExpired:
                            continue
                except AnalysisStopped:
                    _stop_command(proc, d, wsl, group_file)
                    raise
        except OSError as ex:
            stderr.write(str(ex).encode())
            status, code = "unavailable", None
        finally:
            if wsl:
                group_file.unlink(missing_ok=True)
    return dict(command=argv, seconds=round(time.monotonic() - start, 3), execution=status,
                exit_code=code, stdout=out, stderr=err)


def read(d, name):
    return (d / name).read_text(encoding="utf-8-sig", errors="replace")


def location(loc):
    name = str(loc.get("file") or "").replace("\\", "/").rsplit("/", 1)[-1]
    try:
        line = int(loc.get("line", 0)) or None
    except (ValueError, TypeError):
        line = None
    return {"file": name or None, "line": line, "source_line": line if name == "source.c" else None}


def cppcheck(d, t, add, executable=CPPCHECK):
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe" and python.with_name("python.exe").is_file():
        # Cppcheck reads the add-on's stdout. Its child inherits the hidden tool console.
        python = python.with_name("python.exe")
    version = command(d, "cppcheck_version", [executable, "--version"], 8)
    run = command(d, "cppcheck", [executable, "--platform=unix64", "--std=c11",
          "--enable=warning,style,performance,portability", "--addon=misra.py",
          "--addon-python=" + str(python), "-Iheaders", "--xml", "--xml-version=2", "source.c"], t)
    result = dict(version=read(d, version["stdout"]).strip(), runs=[version, run], status="failed")
    if run["exit_code"] != 0:
        result["status"] = run["execution"] if run["exit_code"] is None else "failed"
        return result
    try:
        root = ET.fromstring(read(d, run["stderr"]))
        if root.tag != "results" or root.find("errors") is None:
            raise ValueError("Missing Cppcheck XML results")
        result["status"] = "completed"
        for i, item in enumerate(root.findall("errors/error")):
            diag = item.get("id", "")
            if diag in {"internalError", "syntaxError", "preprocessorErrorDirective"}:
                result["status"] = "partial"
            add("cppcheck", "misra" if diag.startswith("misra-") else "diagnostic",
                item.get("msg", ""), run["stderr"], f"errors/error[{i+1}]", rule=diag,
                severity=item.get("severity"), **location(next(iter(item.findall("location")), {})))
    except (ValueError, ET.ParseError) as ex:
        result.update(status="parse_failed", reason=str(ex))
    return result


def cbmc(d, t, unwind, add, plan, executable=CBMC):
    from importlib.util import find_spec
    from .source_coverage import CbmcStatementGoals
    spec = find_spec("ziglang")
    zig = Path(spec.origin).parent / ("zig.exe" if os.name == "nt" else "zig") if spec else "zig"
    # Preprocessing on the target avoids Windows LLP64 typedefs and MSVC macros.
    deadline = time.monotonic() + t
    def remaining():
        return max(0.001, deadline - time.monotonic())
    version = command(d, "cbmc_version", [executable, "--version"], min(8,remaining()))
    preprocess = [zig, "-cc1", "-triple", "x86_64-unknown-linux-gnu", "-std=c11",
                  "-I", "headers", "-DSRH_CBMC", "-E"]
    pre = command(d, "preprocess", [*preprocess, "cbmc_driver.c", "-o", "cbmc_driver.i"], remaining())
    result = dict(version=read(d, version["stdout"]).strip(), runs=[version, pre], status="failed", tasks={})
    if pre["exit_code"] != 0:
        result["reason"] = "Preprocessing failed."
        return result
    base = [executable, "--arch", "x86_64", "--os", "linux", "--LP64", "--function", "main",
            "--unwind", str(unwind), "--json-ui"]
    for task, flags in (("properties", ["--bounds-check", "--pointer-check", "--div-by-zero-check",
            "--signed-overflow-check", "--unwinding-assertions", "--trace"]),
            ("statements", ["--cover", "cover"]), ("branches", ["--cover", "branch"]),
            ("coverage", ["--cover", "mcdc"])):
        outcome = result["tasks"][task] = dict(status="failed")
        if time.monotonic() >= deadline:
            outcome.update(status="timeout",reason="Shared CBMC time budget exhausted.")
            continue
        module = "cbmc_driver.i"
        if task == "statements":
            probes = CbmcStatementGoals((d / "source.c").read_bytes())
            try:
                probes.prepare(d, plan)
            except (ValueError, IndexError) as ex:
                outcome.update(status="unsupported", reason=str(ex))
                continue
            module = "cbmc_statements.i"
            pre = command(d, "preprocess_statements", [*preprocess, "cbmc_statements_driver.c", "-o", module], remaining())
            result["runs"].append(pre)
            if pre["exit_code"] != 0:
                outcome["status"] = pre["execution"] if pre["execution"] != "finished" else "compile_failed"
                continue
            inventory = "cbmc_statement_inventory.json"
            (d / inventory).write_text(json.dumps(probes.statements, indent=2), encoding="utf8")
            seen = set()
        if task != "properties":
            # Safety checks get their own run. Their generated branches do not
            # belong in the source coverage denominator.
            flags = ["--no-standard-checks", *flags]
        run = command(d, "cbmc_" + task, [*base, *flags, module], remaining())
        result["runs"].append(run)
        if run["execution"] != "finished":
            outcome["status"] = run["execution"]
            continue
        if run["exit_code"] not in ((0, 10) if task == "properties" else (0,)):
            continue
        try:
            doc = json.loads(read(d, run["stdout"]))
            field = "result" if task == "properties" else "goals"
            blocks = [(idx, obj[field]) for idx, obj in enumerate(doc) if field in obj]
            status_msgs = [m.get("cProverStatus") for m in doc if m.get("cProverStatus")]
            if not blocks and not (task == "properties" and status_msgs == ["success"]):
                raise ValueError("Missing structured " + field)
            counts, by_origin = {}, {}
            for idx, rows in blocks:
                for j, row in enumerate(rows):
                    status = row.get("status", "UNKNOWN")
                    counts[status] = counts.get(status, 0) + 1
                    prop = row.get("property", row.get("goal"))
                    loc = row.get("sourceLocation", {})
                    category = loc.get("propertyClass")
                    mapped = location(loc)
                    description = row.get("description", str(prop))
                    if task == "statements":
                        if mapped["file"] != probes.marker_file:
                            continue
                        index = mapped["line"] - 1
                        if index in seen or not 0 <= index < len(probes.statements):
                            raise ValueError("Unexpected statement coverage goal ID")
                        seen.add(index)
                        site = probes.statements[index]
                        mapped.update(file="source.c", line=site["line"], source_line=site["line"], column=site["column"])
                        description = site["text"]
                    origin = ("source" if mapped["source_line"] else "driver" if mapped["file"]=="cbmc_driver.c"
                              else "other_or_unknown")
                    if task == "branches" and description == "entry point":
                        origin = "function_entry"
                    grouped = by_origin.setdefault(origin,{})
                    grouped[status] = grouped.get(status,0)+1
                    add("cbmc", task, description, run["stdout"],
                        f"/{idx}/{field}/{j}", rule=prop, outcome=status, property_class=category,
                        goal_origin=origin,
                        property_origin="source_assertion" if category=="assertion" and location(loc)["source_line"] else category,
                        trace_locator=f"/{idx}/{field}/{j}/trace" if "trace" in row else None, **mapped)
            if task == "statements":
                for index in sorted(set(range(len(probes.statements))) - seen):
                    site = probes.statements[index]
                    # Entry discovery checks linkage, references (including address-taking)
                    # and attributes before designating an unused private root.
                    entry = plan["entry"]
                    outside = (site["function"] in entry.get("ignored_private_roots", [])
                               and site["function"] not in (entry.get("init"), entry.get("step")))
                    missing = "unreferenced_static" if outside else "unknown"
                    counts[missing] = counts.get(missing, 0) + 1
                    source_counts = by_origin.setdefault("source", {})
                    source_counts[missing] = source_counts.get(missing, 0) + 1
                    add("cbmc", task, site["text"], inventory, f"/{index}", goal_origin="source", outcome=missing,
                        function=site["function"], basis="entry_reference_analysis" if outside else "missing_cbmc_goal",
                        file="source.c", line=site["line"], source_line=site["line"], column=site["column"])
            outcome.update(status="completed", counts=counts, counts_by_location=by_origin)
            if (task == "properties" and (set(counts) - {"SUCCESS", "FAILURE"} or
                    run["exit_code"] == 10 and not counts.get("FAILURE"))):
                outcome["status"] = "partial"
            if task != "properties" and set(counts) - {"satisfied", "failed", "unreferenced_static"}:
                outcome["status"] = "partial"
        except (ValueError, TypeError, KeyError) as ex:
            outcome.update(status="parse_failed", reason=str(ex))
    statuses = [x["status"] for x in result["tasks"].values()]
    result["status"] = "completed" if all(x == "completed" for x in statuses) else (
        "partial" if "completed" in statuses else "failed")
    return result

