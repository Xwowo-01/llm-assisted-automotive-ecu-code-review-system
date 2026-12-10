"""Generate the two drivers from one validated configuration."""
import math
import struct
import json


# A signed 32-bit decimal index is exactly representable as binary64; the
# divisor is exact for all supported place counts. Round to the source type last.
MAX_DECIMAL_PLACES = 9
DEFAULT_DECIMAL_PLACES = 1
DEFAULT_KLEE_SOLVER_SECONDS = 5
MAX_STEP_CALLS = 1024
MIN_INDEX, MAX_INDEX = -(2**31), 2**31 - 1


def grid_value(index, places, bits):
    value = index / (10 ** places)
    return struct.unpack("<f", struct.pack("<f", value))[0] if bits == 32 else value


def grid_interval(choice, places, bits):
    """Closed index range whose converted values meet the source-typed bounds."""
    def boundary(key):
        if key not in choice:
            return MIN_INDEX if key == "min" else MAX_INDEX + 1
        target = float(choice[key])
        if bits == 32:
            target = struct.unpack("<f", struct.pack("<f", target))[0]
        lo, hi = MIN_INDEX, MAX_INDEX + 1
        while lo < hi:
            mid = (lo + hi) // 2
            val = grid_value(mid, places, bits)
            if val < target or (key == "max" and val == target):
                lo = mid + 1
            else:
                hi = mid
        return lo
    return boundary("min"), boundary("max") - 1


def precision_scope(plan):
    places = plan.get("budget", {}).get("klee_decimal_places")
    reduced = {}
    if places is not None:
        for v in plan["variables"]:
            choice = plan["selection"].get(v["id"], {})
            if v["floating"] and choice.get("mode") == "symbolic":
                lo, hi = grid_interval(choice, places, v["bits"])
                info = reduced[v["id"]] = {"index_min": lo, "index_max": hi}
                if v.get("role") == "entry_input" and step_calls(plan) > 1:
                    info["index_symbols"] = ["grid_" + cycle_input(v, n)["symbol"]
                                             for n in range(1, step_calls(plan) + 1)]
                else:
                    info["index_symbol"] = "grid_" + v["symbol"]
    return {"decimal_places": places, "scale": 10 ** places if places is not None else None,
            "reduced_inputs": reduced}


def step_calls(plan):
    return 1 if plan.get("entry", {}).get("kind") == "main" else plan.get("budget", {}).get("step_calls", 1)


def cycle_input(v, cycle):
    if cycle is None:
        return v
    return dict(v, id=f"{v['id']}#{cycle}", name=f"{v['name']}@{cycle}",
                symbol=f"{v['symbol']}__cycle{cycle}", source_variable_id=v["id"], cycle=cycle)


def symbolic_objects(plan):
    calls = step_calls(plan)
    for v in plan["variables"]:
        if calls > 1 and v.get("role") == "entry_input":
            for cycle in range(1, calls + 1):
                yield cycle_input(v, cycle)
        else:
            yield v


def literal(value, v):
    if v["floating"]:
        if type(value) not in (float, int) or not math.isfinite(value):
            raise ValueError("Expected a finite floating value for " + v["id"])
        try:
            value = struct.unpack("f", struct.pack("f", value))[0] if v["bits"] == 32 else float(value)
        except (OverflowError, ValueError):
            raise ValueError("Floating value out of range for " + v["id"]) from None
        if not math.isfinite(value):
            raise ValueError("Floating value out of range for " + v["id"])
        return value.hex() + ("f" if v["bits"] == 32 else "")
    if type(value) is not int:
        raise ValueError("Expected an integer for " + v["id"])
    lo = -(1 << (v["bits"] - 1)) if v["signed"] else 0
    hi = 1 if v["boolean"] else (1 << (v["bits"] - int(v["signed"]))) - 1
    if not lo <= value <= hi:
        raise ValueError("Integer out of range for " + v["id"])
    if value == -(1 << 63):
        return "(-9223372036854775807LL - 1LL)"
    return str(value) + ("LL" if v["signed"] else "ULL")


def validate(plan, *, allow_missing_init=False):
    observed = plan.get("observations", [])
    candidates = {item["id"] for item in plan.get("observation_candidates", [])}
    if (not isinstance(observed, list) or any(not isinstance(k, str) or k not in candidates for k in observed)
            or len(set(observed)) != len(observed)):
        raise ValueError("Observations must be distinct IDs from this source's observation inventory.")
    variables = {v["id"]: v for v in plan["variables"] if len(v["options"]) > 1 or v["default"] == "fixed"}
    if variables.keys() != plan["selection"].keys():
        raise ValueError("Selection keys must exactly match the source-bound variable inventory.")
    for key, choice in plan["selection"].items():
        v = variables[key]
        if not isinstance(choice, dict) or choice.get("mode") not in v["options"]:
            raise ValueError("Invalid selection for " + key)
        allowed = {"fixed": {"mode", "value"}, "symbolic": {"mode", "min", "max"}, "preserve": {"mode"}}
        if choice.keys() - allowed[choice["mode"]]:
            raise ValueError("Unexpected selection field for " + key)
        if choice["mode"] == "fixed" and "value" not in choice and not (allow_missing_init and v["role"]=="initialization_input"):
            raise ValueError("A fixed value is required for " + key)
        for field in ("min", "max", "value"):
            if field in choice:
                literal(choice[field], v)
        if "min" in choice and "max" in choice and choice["min"] > choice["max"]:
            raise ValueError("Inverted range for " + key)
        if v["enum"] and choice["mode"] != "preserve":
            values = [item["value"] for item in v["enum_values"]]
            lo, hi = choice.get("min", min(values)), choice.get("max", max(values))
            if not any(lo <= x <= hi for x in values) or ("value" in choice and choice["value"] not in values):
                raise ValueError("Enum selection excludes all named values or specifies an unnamed value for " + key)


def generate(folder, plan, backend):
    validate(plan)
    variables = plan["variables"]
    lines = ["/* Generated C11, x86-64 LP64. Source and driver coordinates are separate. */",
             '_Static_assert(sizeof(long)==8 && sizeof(void*)==8 && sizeof(_Bool)==1 && sizeof(int)==4 && sizeof(float)==4 && sizeof(double)==8, "unsupported ABI");']
    if backend == "klee":
        lines += ["extern void klee_make_symbolic(void *, unsigned long, const char *);",
                  "extern void klee_assume(unsigned long);"]
    else:
        lines += ["extern void __CPROVER_assume(_Bool);", "extern void __CPROVER_havoc_object(void *);"]
    selected = [o for o in plan.get("observation_candidates", []) if o["id"] in plan.get("observations", [])]
    slots = {}
    if backend == "klee" and selected:
        lines += ["static __attribute__((noinline)) void srh_model_value(unsigned slot, unsigned width, unsigned long long bits) {",
                  "    volatile unsigned long long sink = bits; (void)sink;", "}"]
    main = plan["entry"]["kind"] == "main"
    states = [v for v in variables if not v["function"] and
              plan["selection"].get(v["id"], {}).get("mode", "preserve") != "preserve"]
    if main and states:
        # A separate function can refer to file-scope definitions following main.
        lines += ["static void srh_set_state(void);"]
        source = (folder / "source.c").read_bytes()
        at = plan["entry"]["body_offset"] + 1
        adjusted = b'#line 1 "source.c"\n' + source[:at] + b'\n#line 1 "state_hook.c"\nsrh_set_state();\n'
        adjusted += ('#line %d "source.c"\n' % (source[:at].count(b"\n") + 1)).encode() + source[at:]
        hook = "cbmc_with_hook.c" if backend == "cbmc" else "with_hook.c"
        (folder / hook).write_bytes(adjusted)
        lines += [f'#include "{hook}"', "static void srh_set_state(void) {"]
    else:
        lines += ['#include "source.c"']
        if not main:
            lines.append("int main(void) {")

    def emit(v, target, cycle=None):
        choice = plan["selection"][v["id"]]
        symbol = cycle_input(v, cycle)["symbol"]
        if choice["mode"] == "fixed":
            lines.append(f"    {target} = {literal(choice['value'], v)};")
            return
        raw = target
        if v["boolean"]:
            raw = "srh_bool_" + str(variables.index(v))
            lines.append(f"    unsigned char {raw};")
        places = plan.get("budget", {}).get("klee_decimal_places")
        if backend == "klee" and v["floating"] and places is not None:
            lo, hi = grid_interval(choice, places, v["bits"])
            index = "srh_tick_" + str(variables.index(v))
            lines.append(f"    int {index};")
            lines.append(f'    klee_make_symbolic(&{index}, sizeof({index}), "grid_{symbol}");')
            if lo > hi:
                # The KLEE backend reports the empty domain before launching.
                lines.append("    klee_assume(0);")
                return
            if lo > MIN_INDEX:
                lines.append(f"    klee_assume({index} >= {lo}LL);")
            if hi < MAX_INDEX:
                lines.append(f"    klee_assume({index} <= {hi}LL);")
            typ = "float" if v["bits"] == 32 else "double"
            if hi - lo < 128:
                # Constants avoid symbolic division when the reviewed interval is small.
                values = ", ".join(grid_value(i, places, v["bits"]).hex() for i in range(lo, hi + 1))
                lines.append(f"    static const {typ} {index}_values[] = {{ {values} }};")
                lines.append(f"    {target} = {index}_values[(long long){index} - ({lo}LL)];")
            else:
                factor = 10 ** places
                if places == 0:
                    # int32 -> double is exact. A direct cast gives identical
                    # bits after rounding and removes a redundant division.
                    lines.append(f"    {target} = ({typ}){index};")
                else:
                    lines.append(f"    {target} = ({typ})((double){index} / {factor}.0);")
            return
        if backend == "klee":
            lines.append(f'    klee_make_symbolic(&{raw}, sizeof({raw}), "{symbol}");')
            assume = "klee_assume"
        else:
            lines.append(f"    __CPROVER_havoc_object(&{raw});")
            assume = "__CPROVER_assume"
        if v["boolean"]:
            lines.extend([f"    {assume}({raw} <= 1);", f"    {target} = (_Bool){raw};"])
        if v["enum"]:
            values = sorted({e["value"] for e in v["enum_values"]})
            tests = " | ".join(f"({target} == {literal(value,v)})" for value in values)
            lines.append(f"    {assume}({tests});")
        for key, op in (("min", ">="), ("max", "<=")):
            if key in choice:
                lines.append(f"    {assume}({target} {op} {literal(choice[key], v)});")

    def call(name, cycle=None):
        args = []
        for i, v in enumerate(variables):
            if v["function"] != name or v["scope"] != "parameter":
                continue
            ident = f"srh_arg_{i}"
            typ = (v["pointee_spelling"] if v["pointer"] else v["c_type"]).replace("const ", "")
            lines.append(f"    {typ} {ident};")
            if v["role"] == "output_storage":
                args.append("&" + ident)
            else:
                emit(v, ident, cycle)
                args.append(ident)
        expression = f"{name}({', '.join(args)})"
        if backend == "cbmc":
            lines.append(f"    (void){expression};")
            return
        observations = [o for o in selected if o["function"] == name or
                        (o["role"] == "persistent_state" and name == plan["entry"]["step"])]
        ret = next((o for o in observations if o["role"] == "return"), None)
        if ret:
            lines.append(f"    {ret['type']} srh_return_{name} = {expression};")
        else:
            lines.append(f"    (void){expression};")
        for o in observations:
            if o["role"] == "return":
                target = f"srh_return_{name}"
            elif o["role"] == "output_storage":
                index = next(i for i, v in enumerate(variables) if v["id"] == o["id"])
                target = f"srh_arg_{index}"
            else:
                target = o["name"]
            slot = len(slots)
            slots["srh_model_output_" + str(slot)] = dict(o, cycle=cycle)
            lines.extend(["    { unsigned long long srh_bits = 0;",
                          f"      __builtin_memcpy(&srh_bits, &{target}, sizeof({target}));",
                          f"      srh_model_value({slot}, sizeof({target}), srh_bits); }}"])

    if plan["entry"].get("init"):
        call(plan["entry"]["init"])
    for v in states:
        emit(v, v["name"])
    if not main:
        calls = step_calls(plan)
        if calls == 1:
            call(plan["entry"]["step"])
        else:
            for cycle in range(1, calls + 1):
                lines.append(f"    {{ /* cycle {cycle} */")
                call(plan["entry"]["step"], cycle)
                lines.append("    }")
        lines += ["    return 0;", "}"]
    elif states:
        lines.append("}")
    if backend == "klee":
        if main and selected:
            lines.append("int srh_analysis_entry(void) {")
            call("main")
            lines.append("    return 0; }")
        (folder / "model_observations.json").write_text(json.dumps(slots, indent=2), encoding="utf8")
    dest = folder / (backend + "_driver.c")
    dest.write_text("\n".join(lines) + "\n", encoding="utf8")
    return dest


