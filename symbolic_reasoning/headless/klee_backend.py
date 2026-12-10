"""KLEE 3.0, LLVM 13 and a fixed LP64 Linux execution environment."""
from pathlib import Path
import json
import re
import sqlite3
import struct
import z3

from .backends import command, read, location
from .harness import DEFAULT_KLEE_SOLVER_SECONDS, grid_value, precision_scope, symbolic_objects
from .softfloat import lower
from .fp_circuits import build_circuits
from .fp_origins import comparison_sites, observed_path


def ktest(path, variables, decimal_inputs=None):
    with path.open("rb") as f:
        def number():
            return struct.unpack(">I", f.read(4))[0]
        def blob():
            n = number()
            if n > 1_000_000:
                raise ValueError("Oversized KTest object")
            data = f.read(n)
            if len(data) != n:
                raise ValueError("Truncated KTest object")
            return data
        if f.read(5) != b"KTEST" or number() != 3:
            raise ValueError("Unsupported KTest format")
        for _ in range(number()):
            blob()
        number()
        number()
        objects = {}
        for _ in range(number()):
            key, raw = blob().decode(), blob()
            if decimal_inputs and key in decimal_inputs:
                v, places = decimal_inputs[key]
                if len(raw) != 4:
                    raise ValueError("Invalid decimal index size for " + key)
                index = int.from_bytes(raw, "little", signed=True)
                val = grid_value(index, places, v["bits"])
                encoded = struct.pack("<f" if v["bits"] == 32 else "<d", val)
                objects[key] = {"variable_id":v["id"],"type":v["type"],"value":val.hex(),
                                "little_endian_hex":encoded.hex(),"binding_hex":raw.hex(),
                                "grid_index":index,"decimal_places":places}
                continue
            v = variables.get(key)
            val = None
            if v and v["bits"] == len(raw) * 8:
                if v["floating"]:
                    val = float.hex(struct.unpack("<f" if len(raw) == 4 else "<d", raw)[0])
                else:
                    val = int.from_bytes(raw, "little", signed=v["signed"])
                    if v["boolean"] and val in (0, 1):
                        val = bool(val)
            objects[key] = {"variable_id": v["id"] if v else None, "little_endian_hex": raw.hex(), "value": val, "type": v["type"] if v else None}
        return objects


def formula(path):
    # Z3 preserves bit-vector width, signed operators, arrays and assertion scope.
    # The full SMT-LIB script (including check-sat) remains authoritative.
    try:
        import z3
        exprs = z3.parse_smt2_file(str(path))
        return {"format": "SMT-LIB2 assertions", "assertions": [e.sexpr() for e in exprs]}
    except Exception as e:
        return {"format": "raw_only", "reason": str(e)[:200]}


def klee(d, plan, seconds, max_tests, add, *, distro="Ubuntu-22.04"):
    scope = precision_scope(plan)
    empty = [key for key, bounds in scope["reduced_inputs"].items() if bounds["index_min"] > bounds["index_max"]]
    if empty:
        return {"status":"unsupported", "reason":"No floating input on the selected precision grid lies within the reviewed range: " + ", ".join(empty),
                "samples":[], "stop_reasons":[]}
    runs = []
    def run(key, args, t):
        result = command(d, key, ["wsl.exe", "-d", distro, "--exec", *args], t)
        runs.append(result)
        return result
    # Resolve the local installation under the configured distro's user account.
    home = run("wsl_home", ["printenv", "HOME"], 10)
    linux_home = read(d, home["stdout"]).strip()
    if home["exit_code"] or not linux_home.startswith("/") or "\0" in linux_home:
        return dict(status="unavailable", reason="WSL KLEE home is unavailable.", runs=runs, samples=[])
    exe = [linux_home + "/.local/bin/klee"]
    version = run("klee_version", exe + ["--version"], 10)
    compiler = run("clang_version", ["clang-13", "--version"], 10)
    solver = run("z3_version",["dpkg-query","-W","libz3-4"],10)
    r = dict(status="unavailable", runs=runs, version=read(d,version["stdout"]).strip(),
             compiler=read(d,compiler["stdout"]).splitlines()[:1],solver_package=read(d,solver["stdout"]).strip(),
             samples=[], stop_reasons=[])
    if version["exit_code"] != 0 or compiler["exit_code"] != 0:
        r["reason"] = f"{distro} KLEE / LLVM 13 toolchain unavailable."
        return r
    flags = ["-std=c11", "-g", "-O0", "-ffp-contract=off", "-Xclang", "-disable-O0-optnone",
             "-nostdinc", "-Iheaders", "-S", "-emit-llvm"]
    comp = run("klee_compile", ["clang-13", *flags, "klee_driver.c", "-o", "original.ll"], 20)
    if comp["exit_code"] != 0:
        return dict(r, status="compile_failed")
    try:
        original = read(d, "original.ll")
        ir, wrapper, ops = lower(original)
        builder = Path(__file__).with_name("build_fp_observer.py").resolve()
        builder_wsl = "/mnt/" + builder.drive[0].lower() + builder.as_posix()[2:]
        built = run("source_observer_build", ["python3", builder_wsl], 240)
        if built["exit_code"] == 0:
            exe = ["env", "KLEE_RUNTIME_LIBRARY_PATH=" + linux_home + "/.local/lib/klee/runtime",
                   read(d, built["stdout"]).strip()]
        r["model_observer_available"] = built["exit_code"] == 0
    except ValueError as ex:
        return dict(r, status="unsupported", reason=str(ex))
    (d / "adapted.ll").write_text(ir, encoding="utf8")
    r["float_operations"] = ops
    module = "adapted.ll"
    if ops:
        try:
            wrapper, circuits = build_circuits(wrapper, ops)
        except (ValueError, z3.Z3Exception) as exc:
            return dict(r, status="unsupported", reason=str(exc))
        (d / "fp.c").write_text(wrapper, encoding="utf8")
        (d / "fp_circuits.ll").write_text(circuits, encoding="utf8")
        comp = run("fp_wrappers", ["clang-13", "-std=c11", "-O1", "-emit-llvm", "-c", "fp.c", "-o", "fp.bc"], 20)
        link = run("fp_link", ["llvm-link-13", "adapted.ll", "fp.bc", "fp_circuits.ll",
                               "-o", "program.bc"], 20) if comp["exit_code"] == 0 else comp
        if link["exit_code"] != 0:
            return dict(r, status="compile_failed")
        module = "program.bc"
    budget = [f"--max-time={seconds}s", "--watchdog", "--max-memory=768", "--solver-backend=z3",
              "--dump-states-on-halt=false", "--rng-initial-seed=5489", "--search=dfs",
              f"--max-solver-time={plan['budget'].get('klee_solver_seconds', DEFAULT_KLEE_SOLVER_SECONDS)}s", f"--max-tests={max_tests}", "--external-calls=none",
              "--write-smt2s", "--output-dir=klee-out", module]
    if plan["entry"]["kind"] == "main" and plan.get("observations"):
        budget.insert(0, "--entry-point=srh_analysis_entry")
    execution = run("klee", ["timeout","-k","3s",f"{seconds+12}s",*exe,*budget], seconds + 22)
    log = read(d, execution["stderr"])
    out = d / "klee-out"
    summary = {}
    for key in ("completed paths", "partially completed paths", "generated tests"):
        m = re.search(r"(?<!partially )\b" + re.escape(key) + r"\s*=\s*(\d+)", log)
        summary[key] = int(m[1]) if m else None
    r["statistics"] = summary
    r["status"] = ("completed" if execution["exit_code"] == 0 and all(v is not None for v in summary.values())
                   else execution["execution"] if execution["execution"] != "finished" else "failed")
    if execution["exit_code"] in (124,137):
        r["status"] = "timeout"
    files = sorted(out.glob("*.ktest"))
    if (out/"run.stats").is_file():
        db = sqlite3.connect((out/"run.stats").resolve().as_uri()+"?mode=ro&immutable=1",uri=True)
        try:
            db.row_factory = sqlite3.Row
            row = db.execute("select * from stats order by rowid desc limit 1").fetchone()
            r["last_stats"] = dict(row) if row else {}
            r["coverage_scope"] = "LLVM instructions across linked source, driver, runtime and numeric adapter"
        except sqlite3.Error as ex:
            r["stats_issue"] = str(ex)
        finally:
            db.close()
    if out.is_dir():
        for file in sorted(out.glob("*.err")):
            details = read(out, file.name)
            file_m = re.search(r"^File: (.+)$", details, re.M)
            line_m = re.search(r"^Line: (\d+)", details, re.M)
            loc = location({"file":file_m[1] if file_m else None,"line":line_m[1] if line_m else None})
            err_type = file.name.split(".")[-2]
            kind = "environment_error" if err_type in {"exec","external","model","solver","user"} else "error"
            add("klee", kind, (details.splitlines() or [file.name])[0], "klee-out/"+file.name, "line 1",
                test=file.name.split(".")[0], error_type=err_type, stack=details.partition("Stack:")[2].strip().splitlines(), **loc)
        warnings = [x for x in log.splitlines() if re.search(r"KLEE: (?:warning|halt|error)", x, re.I)]
        r["stop_reasons"] = [x for x in warnings if re.search(r"halt|timer|concretiz|timed out|memory|solver|external|limit", x,re.I)]
        for w in dict.fromkeys(warnings):
            add("klee", "warning", w, execution["stderr"], "line " + str(log.splitlines().index(w)+1))
        if (r["stop_reasons"] or summary["partially completed paths"] or len(files) >= max_tests) and r["status"] == "completed":
            r["status"] = "partial"
        if len(files) >= max_tests:
            r["stop_reasons"].append(f"Generated-test budget reached ({max_tests}).")
        if (r.get("last_stats") or {}).get("InhibitedForks"):
            r["stop_reasons"].append("KLEE inhibited forks; exploration was incomplete.")
            if r["status"] == "completed":
                r["status"] = "partial"
        if any(p.name.endswith((".exec.err", ".external.err", ".model.err", ".solver.err")) for p in out.glob("*.err")):
            r["status"] = "partial"
    variables = {v["symbol"]:v for v in symbolic_objects(plan)}
    decimal_inputs = {"grid_" + v["symbol"]: (v, scope["decimal_places"])
                      for v in variables.values() if v.get("source_variable_id", v["id"]) in scope["reduced_inputs"]}
    failures = {f.name.split(".")[0] for f in out.glob("*.err")}
    files.sort(key=lambda p:(p.stem not in failures, p.name))
    slots = json.loads((d / "model_observations.json").read_text(encoding="utf8"))
    sites = comparison_sites(d / "source.c") if files else {}
    for test in files:
        raw = "klee-out/" + test.name
        smt = test.with_suffix(".smt2")
        try:
            objs = ktest(test, {**variables, **slots}, decimal_inputs)
            outputs = []
            for key, spec in slots.items():
                value = objs.pop(key, {})
                status = ("available" if value.get("value") is not None else
                          "observer_unavailable" if not r["model_observer_available"] else "unavailable")
                outputs.append(dict(variable_id=spec["id"], name=spec["name"], role=spec["role"],
                                    cycle=spec["cycle"], type=spec["type"], status=status,
                                    value=value.get("value"), little_endian_hex=value.get("little_endian_hex")))
            for symbol, obj in objs.items():
                v = decimal_inputs[symbol][0] if symbol in decimal_inputs else variables.get(symbol)
                if v and "cycle" in v:
                    obj.update(cycle=v["cycle"], source_variable_id=v["source_variable_id"])
            sample = {"test":test.stem,"inputs":objs,"model_outputs":outputs,"raw":raw, "error":test.stem in failures,
                      "constraint": "klee-out/"+smt.name if smt.exists() else None}
            solver_error = test.with_suffix(".solver.err")
            if solver_error.is_file() and "Query timed out (fork)" in read(out, solver_error.name):
                sample["fork_timeout"] = True
            if smt.exists():
                sample["source_branches"] = observed_path(smt.read_text(encoding="utf8"), sites)
                sample["formula"] = formula(smt)
                add("klee","constraint",test.stem,sample["constraint"],"SMT-LIB2 script",test=test.stem)
            add("klee", "test", test.stem, raw, "KTest v3", constraint=sample["constraint"])
            r["samples"].append(sample)
        except (ValueError, OSError, struct.error) as ex:
            r.update(status="partial", reason="Test decoding failed: " + str(ex))
    return r


