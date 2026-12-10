"""Deterministic retrieval vocabulary. A matched phrase supports only MENTIONS_TERM.

Relations in ANCHORED are separately curated, scoped statements tied to an exact
passage, including its applicability. They are deliberately not inferred from a match.
"""

# Canonical English name followed by explicitly accepted spellings, separated by |.
TERM_GROUPS = {
    "Concept": """
integer promotion|integer promotions
usual arithmetic conversions|usual arithmetic conversion
signed overflow|signed integer overflow
unsigned wraparound|unsigned wrap
effective type
static storage duration
automatic storage duration
external linkage
object lifetime
pointer arithmetic
array bounds
undefined behavior|undefined behaviour
implementation-defined behavior|implementation-defined behaviour
unspecified behavior|unspecified behaviour
volatile
data race|data races
endianness|byte order
signedness
sampling period|sample period|sample time
initialization
reentrancy|reentrant
freedom from interference
traceability
calibration
CRC
AUTOSAR NvM|NvM
AUTOSAR Dem|DEM
AUTOSAR FiM|FiM
AUTOSAR WdgM|WdgM
E2E Profile 1
control flow|control-flow
data flow|data-flow
""",
    "AlgorithmPattern": """
linear interpolation
discrete integration
discrete differentiation
PID|PID controller
incremental PID
moving average
low-pass filter|low pass filter
FIR
IIR
prelookup
back-calculation
conditional integration
hysteresis
slew-rate limit|slew-rate limits
state machine|state-machine
""",
    "AutomotiveFunction": """
precharge
adaptive cruise control|adaptive cruise
regenerative braking
torque coordination
electric power steering
lane assistance
thermal management
battery management
isolation monitoring
DC charging
AC charging
""",
    "SafetyMechanism": """
watchdog supervision|watchdog
E2E Profile 1 receiver check
supply supervisor
plausibility check|plausibility checks|plausibility checking
range checks|range check
function inhibition
self-test|self-tests
debounce|debouncing
""",
    "FailureMode": """
repeated frame|repeated frames
sequence loss
stuck output|stuck value
undervoltage
stale data|stale signal
""",
    "DefectPattern": """
intermediate multiplication overflow
restarting the timeout on each retry
""",
    "RepairPattern": """
widen an operand before multiplication
""",
}
TERMS = []
for label, lines in TERM_GROUPS.items():
    for line in lines.strip().splitlines():
        name, *aliases = line.split("|")
        TERMS.append((label, name, aliases))

# Indexed by the stable numeric suffix, starting at 0100. These are record subjects.
# A functional domain record may cover several subjects without asserting a USES edge.
SUBJECTS = {
    "K4": [
        ("AlgorithmPattern", "PID"), ("AlgorithmPattern", "discrete integration"),
        ("Concept", "integrator windup"), ("AlgorithmPattern", "bumpless mode transfer"),
        ("AlgorithmPattern", "slew-rate limit"), ("AlgorithmPattern", "hysteresis"),
        ("AlgorithmPattern", "saturation"), ("AlgorithmPattern", "lookup table"),
        ("AlgorithmPattern", "linear interpolation"), ("AlgorithmPattern", "FIR"),
        ("AlgorithmPattern", "IIR"), ("Concept", "rounding"),
        ("AlgorithmPattern", "discrete differentiation"), ("Concept", "dimensional consistency"),
        ("AlgorithmPattern", "low-pass filter"), ("AlgorithmPattern", "moving average"),
        ("AlgorithmPattern", "incremental PID"), ("AlgorithmPattern", "dead zone"),
        ("AlgorithmPattern", "minimum selection"), ("Concept", "discretization"),
        ("AlgorithmPattern", "prelookup"), ("Concept", "fixed-point arithmetic"),
    ],
    "K6": [
        ("AutomotiveFunction", s) for s in (
            "torque coordination", "motor torque envelope limiting", "brake blending",
            "anti-lock braking|traction control|stability control", "electric power steering",
            "lane assistance", "cruise control|adaptive cruise control", "engine management",
            "transmission control", "thermal management", "protective derating",
            "precharge", "contactor sequencing", "high-voltage interlock monitoring",
            "isolation monitoring", "battery state-of-charge estimation",
            "battery state-of-health estimation", "battery management", "AC charging",
            "DC charging", "body load control", "lighting control", "wiper control",
            "vehicle network gateway",
        )
    ],
}

DIAGNOSTICS = [
    ("GCC", "-Wconversion"), ("GCC", "-Wsign-conversion"), ("GCC", "-Wmaybe-uninitialized"),
    ("Clang", "-Wshorten-64-to-32"), ("Clang", "-Wimplicit-float-conversion"),
    ("Clang", "-Wsometimes-uninitialized"), ("Clang", "-Wunsequenced"),
    ("Clang", "-Wincompatible-pointer-types"),
]

# Tool, canonical output, mode, evidence record, section, required literal anchor.
EVIDENCE = [
    ("KLEE", ".ktest", "symbolic_execution", "K8-0103", "Evidence meaning", "A .ktest contains concrete values"),
    ("KLEE", ".smt2", "symbolic_execution", "K8-0104", "Evidence meaning", "A per-test SMT2 file describes conditions"),
    ("CBMC", "SATISFIED", "coverage", "K8-0107", "Evidence meaning", "SATISFIED in a coverage row"),
    ("CBMC", "FAILED", "coverage", "K8-0107", "Evidence meaning", "FAILED in that report"),
    ("CBMC", "violating model trace", "property_check", "K8-0108", "Evidence meaning", "A failed property identifies a violating model trace"),
    ("CBMC", "successful property", "property_check", "K8-0108", "Evidence meaning", "A successful property excludes a violation"),
    ("Cppcheck", "misra-c2012-8.7", "misra_addon", "K8-0200", "Observed results, 2026-11-14", "misra-c2012-8.7"),
    ("Cppcheck", "unsignedPositive", "core_diagnostic", "K8-0200", "Observed results, 2026-11-14", "unsignedPositive"),
]

# Source and target tuples are (node type, canonical name); a None endpoint is the current claim.
ANCHORED = [
    ("K1-0106", "their product can overflow int", "ADDRESSES", None,
     ("DefectPattern", "intermediate multiplication overflow"), "Both operands promote to signed int; the product exceeds INT_MAX."),
    ("K1-0106", "A correct remedy widens an operand before multiplication", "CAN_REPAIR",
     ("RepairPattern", "widen an operand before multiplication"), ("DefectPattern", "intermediate multiplication overflow"),
     "The widened operation and subsequent conversions must represent the required range."),
    ("K3-0104", "A retry loop that repeatedly reloads the full timeout", "ADDRESSES", None,
     ("DefectPattern", "restarting the timeout on each retry"), "The requirement specifies a total budget across attempts."),
    ("K4-0108", "For distinct x0,x1", "APPLIES_WHEN", ("AlgorithmPattern", "linear interpolation"),
     ("ApplicabilityCondition", "distinct interpolation knots"), "Applies to the two-point interpolation formula."),
    ("K4-0106", "For ordered finite bounds lo<=hi", "APPLIES_WHEN", ("AlgorithmPattern", "saturation"),
     ("ApplicabilityCondition", "ordered finite bounds"), "The lower bound is at most the upper bound."),
    ("K4-0112", "with Ts>0", "APPLIES_WHEN", ("AlgorithmPattern", "discrete differentiation"),
     ("ApplicabilityCondition", "positive sample interval"), "Backward-difference formula with sample interval Ts."),
    ("K4-0103", "can produce a discontinuity", "CAN_LEAD_TO",
     ("DefectPattern", "incoming controller state inconsistent with applied command"),
     ("FailureMode", "command discontinuity"), "At transfer between controller modes."),
    ("K5-0114", "can hold or delay reset around an undervoltage condition", "CAN_MITIGATE",
     ("SafetyMechanism", "supply supervisor"), ("FailureMode", "undervoltage"),
     "Mitigation is limited to reset behavior according to the supervisor thresholds and delay configuration."),
    ("K6-0101", "using a torque-speed envelope", "USES", ("AutomotiveFunction", "motor torque envelope limiting"),
     ("AlgorithmPattern", "torque-speed envelope limiting"), "The cited motor-drive model constrains its operating region."),
    ("K6-0110", "specific piecewise linear factor", "USES", ("AutomotiveFunction", "protective derating"),
     ("AlgorithmPattern", "piecewise linear derating"), "The cited block implementation uses this factor."),
    ("K7-0115", "distinguishes receive outcomes for repeated frames", "CAN_DETECT",
     ("SafetyMechanism", "E2E Profile 1 receiver check"), ("FailureMode", "repeated frame"),
     "Classic Platform, configured E2E Profile 1, receiver status observed; age policy belongs to the consumer."),
    ("K8-0112", "For widening, verify promotions", "CHECK_REPAIR_WITH",
     ("RepairPattern", "widen an operand before multiplication"), ("ReviewMethod", "operand and intermediate width review"),
     "Verify promotions, operation width, subsequent scaling and final cast."),
]
