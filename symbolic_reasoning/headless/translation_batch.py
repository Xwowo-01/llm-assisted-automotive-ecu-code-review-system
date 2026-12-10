"""Translate archived path formulas one test at a time, without a solver."""
import time
import z3

from .backends import check_stop
from .fp_origins import MARKER, comparison_sites
from .translation import TRANSLATION_VERSION, translate_path


def translate_samples(folder, samples, variables, progress=None):
    sites = None
    for i, sample in enumerate(samples, 1):
        check_stop(folder)
        if progress:
            progress("translation", i, len(samples), sample["test"])
        start = time.perf_counter()
        try:
            if not sample.get("constraint"):
                raise ValueError("No SMT file")
            script = (folder / sample["constraint"]).read_text(encoding="utf-8-sig")
            if MARKER in script and sites is None:
                sites = comparison_sites(folder / "source.c")
            result = translate_path(script, sample, variables, sites)
        except (ValueError, OSError, RecursionError, z3.Z3Exception):
            result = dict(symbolic_input_constraints=[], raw_conjuncts=None,
                          translation_status="unavailable", input_projection_version=TRANSLATION_VERSION)
        sample.update(result, translation_seconds=time.perf_counter() - start)
