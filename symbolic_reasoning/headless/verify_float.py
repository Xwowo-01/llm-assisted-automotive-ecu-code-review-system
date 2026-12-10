"""Differential test of the actual IR lowering on Ubuntu LLVM 13 (run under WSL)."""
import ctypes as C
import json
import math
import os
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent


def build(d, run, *, load=True):
    from softfloat import lower
    from fp_circuits import build_circuits
    src = []
    for ft, suffix, uint in [("float","s","unsigned"),("double","d","unsigned long")]:
        union = "U"+suffix
        src.append(f"typedef union {{ {ft} f; {uint} u; }} {union};")
        for name, op in [("add","+"),("sub","-"),("mul","*"),("div","/"),("eq","=="),("ne","!="),
                         ("lt","<"),("ge",">="),("gt",">"),("le","<=")]:
            expr=f"(({union}){{.u=a}}.f {op} ({union}){{.u=b}}.f)"
            res=f"({union}){{.f={expr}}}.u" if name in ("add","sub","mul","div") else expr
            src.append(f"{uint} {name}{suffix}({uint} a,{uint} b) {{return {res};}}")
        src += [f"{uint} neg{suffix}({uint} a) {{return ({union}){{.f=-({union}){{.u=a}}.f}}.u;}}",
                f"long toint{suffix}({uint} a) {{return (long)({union}){{.u=a}}.f;}}",
                f"{uint} fromint{suffix}(long a) {{return ({union}){{.f=({ft})a}}.u;}}",
                f"unsigned long touint{suffix}({uint} a) {{return (unsigned long)({union}){{.u=a}}.f;}}",
                f"{uint} fromuint{suffix}(unsigned long a) {{return ({union}){{.f=({ft})a}}.u;}}"]
    src += ["unsigned narrow(unsigned long a){return (Us){.f=(float)(Ud){.u=a}.f}.u;}",
            "unsigned long widen(unsigned a){return (Ud){.f=(double)(Us){.u=a}.f}.u;}"]
    (d/"functions.c").write_text("\n".join(src))
    (d/"invalid.c").write_text("int invalid; void klee_report_error(const char*a,int b,const char*c,const char*d){invalid++;}")
    run("clang-13","-S","-emit-llvm","-O0","-ffp-contract=off","-fPIC","functions.c","-o","orig.ll")
    ir,wrap,ops=lower((d/"orig.ll").read_text())
    wrap,circuit=build_circuits(wrap,ops)
    (d/"adapt.ll").write_text(ir)
    (d/"wrap.c").write_text(wrap)
    (d/"circuits.ll").write_text(circuit)
    run("clang-13","-fPIC","-O1","-emit-llvm","-c","wrap.c","-o","wrap.bc")
    run("llvm-link-13","adapt.ll","wrap.bc","circuits.ll","-o","linked.bc")
    run("clang-13","-shared","-fPIC","orig.ll","-o","native.so")
    run("clang-13","-shared","-fPIC","linked.bc","invalid.c","-o","adapt.so")
    if load:
        return [C.CDLL(str(d/n)) for n in ("native.so","adapt.so")]


def verify(generator=None, built=None):
    counts, nan_payload_differences = {},0
    reference_counts = {}
    rng=random.Random(2612)
    with tempfile.TemporaryDirectory() as tmp:
        libs=([C.CDLL(str(built.resolve()/n)) for n in ("native.so","adapt.so")] if built else
              build(Path(tmp), lambda *args: subprocess.run(args, check=True, cwd=tmp)))
        def check(name, args, argtypes, resulttype, fp=None):
            nonlocal nan_payload_differences
            values=[]
            for lib in libs:
                f=getattr(lib,name)
                f.argtypes, f.restype=argtypes,resulttype
                values.append(f(*args))
            if values[0]!=values[1]:
                if fp and all(math.isnan(decode(x,fp)) for x in values):
                    nan_payload_differences+=1
                else:
                    raise AssertionError((name,args,values))
            counts[name]=counts.get(name,0)+1
        def decode(bits,width):
            return struct.unpack("<f" if width==32 else "<d", bits.to_bytes(width//8,"little"))[0]
        for width,suffix,ui in [(32,"s",C.c_uint32),(64,"d",C.c_uint64)]:
            sign,frac=(1<<(width-1)),(23 if width==32 else 52)
            inf=sign-(1<<frac)
            one=(127 if width==32 else 1023)<<frac
            seeds=[0,sign,1,sign+1,(1<<frac)-1,1<<frac,one-1,one,one+1,one|sign,
                   inf-1,inf,inf|sign,inf+1,inf+(1<<(frac-1)),(inf|sign)+9]
            pairs=[(a,b) for a in seeds for b in seeds] + [(rng.getrandbits(width),rng.getrandbits(width)) for _ in range(256)]
            for a,b in pairs:
                for op in ("add","sub","mul","div","eq","ne","lt","gt","le","ge"):
                    check(op+suffix,[a,b],[ui,ui],ui,width if op in ("add","sub","mul","div") else None)
            for a in seeds+[rng.getrandbits(width) for _ in range(96)]:
                check("neg"+suffix,[a],[ui],ui,width)
                check("narrow" if width==64 else "widen",[a],[ui],C.c_uint32 if width==64 else C.c_uint64,
                      32 if width==64 else 64)
                value=decode(a,width)
                if math.isfinite(value) and -(1<<63)<=int(value)<(1<<63):
                    check("toint"+suffix,[a],[ui],C.c_int64)
                if math.isfinite(value) and 0<=int(value)<(1<<64):
                    check("touint"+suffix,[a],[ui],C.c_uint64)
            for a in [0,1,(1<<63)-1,-(1<<63),16777217,9007199254740993,-5]:
                check("fromint"+suffix,[a],[C.c_int64],ui,width)
            for a in [0,1,(1<<64)-1,16777217,9007199254740993]:
                check("fromuint"+suffix,[a],[C.c_uint64],ui,width)
            invalid=C.c_int.in_dll(libs[1],"invalid")
            func=getattr(libs[1],"toint"+suffix)
            before=invalid.value
            for a in [inf, inf|sign, inf+1]:
                func(a)
            assert invalid.value==before+3
            if generator is not None:
                for op in ("add","sub","mul","div"):
                    key = f"f{width}_{op}"
                    f = getattr(libs[1],op+suffix)
                    f.argtypes,f.restype=[ui,ui],ui
                    with subprocess.Popen([generator,"-seed","2612","-rnear_even",key],
                                          stdout=subprocess.PIPE,text=True) as proc:
                        try:
                            for i in range(1024):
                                a,b,expected,flags = (int(s,16) for s in proc.stdout.readline().split())
                                actual = f(a,b)
                                assert actual==expected or (math.isnan(decode(actual,width)) and
                                        math.isnan(decode(expected,width))), (key,a,b,expected,actual)
                            reference_counts[key]=i+1
                        finally:
                            proc.terminate()
    return {"seed":2612,"checks":sum(counts.values()),"per_operation":counts,
            "nan_payload_differences":nan_payload_differences,"nan_contract":"NaN class; payload selection unspecified",
            "invalid_conversion_checks":6,"testfloat_3e_vectors":reference_counts,"status":"passed"}


if __name__=="__main__":
    from storage import configure_storage
    configure_storage()
    if os.name == "nt":
        # Generate with the exact Z3 package used by the Windows runner.
        # Build and compare both native Linux libraries on the production ABI.
        base = HERE.parents[1] / "results" / "numeric_validation"
        base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            def wsl(*args):
                subprocess.run(["wsl.exe","-d","Ubuntu-22.04","--exec",*args], cwd=tmp,check=True)
            build(Path(tmp), wsl, load=False)
            wsl("python3","../../../symbolic_reasoning/headless/verify_float.py","--built",*sys.argv[1:])
    else:
        args = sys.argv[1:]
        built = Path.cwd() if args[:1] == ["--built"] else None
        if built:
            args = args[1:]
        print(json.dumps(verify(args[0] if args else None, built),indent=2))
