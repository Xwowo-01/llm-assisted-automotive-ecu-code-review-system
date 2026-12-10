"""Build a private KLEE 3.0 which tags path clauses with the observed C branch."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import shlex
import subprocess
import tempfile


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError("Unexpected local KLEE source around " + old)
    return text.replace(old, new)


def build():
    here = Path(__file__).resolve().parent
    root = Path.home() / ".local/share/c-review"
    core = root / "klee-3.0/lib/Core"
    build_dir = root / "build"
    hook = (here / "fp_observer.inc").read_text(encoding="utf-8-sig")
    fork = "Executor::StatePair branches = fork(state, cond, false, BranchType::Conditional);"
    executor = replace_once((core / "Executor.cpp").read_text(), "using namespace llvm;", hook + "\nusing namespace llvm;")
    dbg = "  if (isa_and_nonnull<DbgInfoIntrinsic>(i))"
    executor = replace_once(executor, dbg,
                            '  if (f && f->getName() == "srh_model_value") { srhOutput(state, arguments); return; }\n' + dbg)
    append_input = "res.push_back(std::make_pair(state.symbolics[i].first->name, values[i]));"
    executor = replace_once(executor, append_input, append_input + "\n  srhTestOutputs(state, objects, values, res);")
    executor = replace_once(executor, fork, """
      auto site = srhSite(state, bi);
      ConstraintSet previous;
      if (!site.site.empty()) previous = state.constraints;
      """ + fork + """
      srhRecord(branches.first, previous, site, true);
      srhRecord(branches.second, previous, site, false);
    """)
    executor = replace_once(executor, "printer.generateOutput();", "printer.generateOutput();\n    srhPrint(state, info);")
    state = replace_once((core / "ExecutionState.cpp").read_text(), "using namespace llvm;",
                         "void srhCopyOrigins(unsigned, unsigned);\nvoid srhEraseOrigins(unsigned);\nusing namespace llvm;")
    state = replace_once(state, "falseState->setID();", "falseState->setID();\n  srhCopyOrigins(getID(), falseState->getID());")
    state = replace_once(state, "ExecutionState::~ExecutionState() {", "ExecutionState::~ExecutionState() {\n  srhEraseOrigins(getID());")
    key = hashlib.sha256((executor + state + str((build_dir / "bin/klee").stat().st_mtime_ns)).encode()
                         + Path(__file__).read_bytes()).hexdigest()[:20]
    cache = here.parents[1] / "results/tool_cache" / key
    cache.mkdir(parents=True, exist_ok=True)
    exe = cache / "klee-source-origins"
    if not exe.exists():
        commands = subprocess.check_output(["ninja", "-t", "commands", "klee"], cwd=build_dir, text=True).splitlines()
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            tmp = Path(tmp)

            def compile_unit(unit):
                name, contents = unit
                args = shlex.split(next(c for c in commands if c.endswith(" -c " + str(core / name))))
                source, obj = tmp / name, tmp / (name + ".o")
                source.write_text(contents)
                subprocess.run([*args[:args.index("-MD")], "-I" + str(core), "-c", source, "-o", obj],
                               cwd=build_dir, check=True)
                return str(obj)

            with ThreadPoolExecutor(max_workers=2) as pool:
                objs = list(pool.map(compile_unit, [("Executor.cpp", executor), ("ExecutionState.cpp", state)]))
            link = shlex.split(next(c for c in reversed(commands) if " -o bin/klee " in c))
            link = link[2:link.index("&&", 2)]
            link[link.index("bin/klee")] = str(tmp / "klee")
            pos = link.index("lib/libkleeCore.a")
            link[pos:pos] = objs
            subprocess.run(link, check=True, cwd=build_dir)
            os.replace(tmp / "klee", exe)
    print(exe)


if __name__ == "__main__":
    from storage import configure_storage
    configure_storage()
    build()

