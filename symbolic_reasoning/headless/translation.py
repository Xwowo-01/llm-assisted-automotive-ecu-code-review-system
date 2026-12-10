"""Translate each original path independently, without invoking a solver."""
from collections import Counter

from .bit_expressions import assertion_script
from .float_conditions import recognize_circuits
from .fp_origins import source_groups
from .path_conditions import compact_conditions, direct_conjuncts

TRANSLATION_VERSION = 8


def translate_path(script, sample, variables, sites=None):
    inputs = [variables[obj["variable_id"]] for obj in sample.get("inputs", {}).values()
              if obj.get("variable_id") in variables]
    names = Counter(v["name"] for v in inputs)
    scoped = {v["id"]: dict(v, name=v["name"] if names[v["name"]] == 1 else v["id"]) for v in inputs}
    groups = source_groups(script, sites) if sites else []
    script, aliases = recognize_circuits(assertion_script(script), sample, scoped)
    rows, unknown, _ = direct_conjuncts(script, sample, scoped, aliases, groups)
    return dict(symbolic_input_constraints=compact_conditions(rows), raw_conjuncts=len(unknown),
                translation_status="partial" if unknown else "translated", input_projection_version=TRANSLATION_VERSION)
