from pathlib import Path
import tempfile
import unittest

from symbolic_reasoning.headless.model import ROOT
from symbolic_reasoning.headless.source_coverage import Probes, measure, replay_conditions, summarize
from symbolic_reasoning.headless.path_conditions import compact_conditions
from symbolic_reasoning.headless.reports import markdown, sample_report
from unittest.mock import patch
import z3
from symbolic_reasoning.headless.translation_batch import translate_samples
from symbolic_reasoning.headless.translation import translate_path


SOURCE = """#include <stdbool.h>
int step(int a, int b) {
    int n = 0;
    bool go = a && ++n == b;
    if (go) n += 10;
    switch (a) {
    case 0: ++n;
    case 1: n += 2; break;
    default: n += 4;
    }
    return n;
}
"""


class SourceCoverageTest(unittest.TestCase):
    def test_boolean_counts_only_through_lossless_conversions(self):
        ctx = z3.Context()
        a, b = [z3.Array(s, z3.BitVecSort(32, ctx), z3.BitVecSort(8, ctx)) for s in ("a", "b")]
        bits = [z3.If(v[0] != 0, z3.BitVecVal(1, 8, ctx), z3.BitVecVal(0, 8, ctx)) for v in (a, b)]
        count = bits[0] + bits[1]
        variables = {k:dict(id=k, name=k, bits=8, boolean=True, signed=False, floating=False) for k in ("a","b")}
        sample = {"inputs": {k: {"variable_id": k} for k in variables}}
        declarations = "\n".join(v.decl().sexpr() for v in (a,b))
        def translate(pred):
            return translate_path(declarations + "\n(assert " + pred.sexpr() + ")", sample, variables)
        with patch.object(z3.Solver, "check", side_effect=AssertionError("solver called")):
            rendered = translate(z3.Extract(2, 0, count) == 1)
            self.assertEqual(rendered["symbolic_input_constraints"][0][1], "count_true(a, b) == 1")
            self.assertEqual(translate(z3.Extract(0, 0, count) == 1)["raw_conjuncts"], 1)
            self.assertEqual(translate(z3.Extract(0, 0, bits[0]) < 0)["raw_conjuncts"], 0)
            combined = translate((bits[0] | bits[1]) == 0)
            self.assertEqual(combined["symbolic_input_constraints"][0][1], "(a is false && b is false)")

    def test_circuit_fingerprint_preserves_inputs_and_logical_operators(self):
        from symbolic_reasoning.headless.formula_dag import Formula
        def circuit(expr, signatures=None):
            return Formula("(assert " + expr + ")", {"x":(32,0), "y":(32,0)}, signatures)
        reference = circuit("(and (= x a) (and (= x b) (= x c)))")
        key = reference.canonical_digests[reference.roots[0]]
        signature = {((32,0), key): {"bits":32, "expression":"{x}"}}
        reordered = circuit("(and (and (= y c) (= y a)) (= y b))", signature)
        self.assertEqual(reordered.aliases[reordered.roots[0]][0], "y")
        for other in ("(and (or (= x c) (= x a)) (= x b))", "(and (and (= x c) (= x a)) (= y b))"):
            graph = circuit(other,signature)
            self.assertNotIn(graph.roots[0], graph.aliases)

    def test_only_recorded_branches_replace_unknown_terms(self):
        # Branches at the same source operator in two calls are distinct. The
        # third clause has no recorded fork and must retain its unknown status.
        clauses = " ".join(f"(assert (= ((_ extract 2 1) (select x #x0000000{i})) #b00))"
                           for i in (0, 1, 2))
        script = "(declare-fun x () (Array (_ BitVec 32) (_ BitVec 8)))\n" + clauses
        marker = "; srh-branch-v1\t3\t{}\tlimit\t8\t12\tolt\t{}\t1\t{}"
        annotated = script + "\n" + marker.format(1, "18:5", 0) + "\n" + marker.format(2, "22:9", 1)
        sites = {("limit", 8, 12, "<"): "value < min"}
        with patch.object(z3.Solver, "check", side_effect=AssertionError("solver called")):
            result = translate_path(annotated, {}, {}, sites)
        self.assertEqual(result["raw_conjuncts"], 1)
        self.assertEqual([en for _, en in result["symbolic_input_constraints"]],
                         ["!(value < min) (L8, called at 18:5)", "value < min (L8, called at 22:9)"])
        self.assertEqual(translate_path(script, {}, {}, sites)["raw_conjuncts"], 3)
        self.assertEqual(translate_path(annotated.replace("olt", "ogt"), {}, {}, sites)["raw_conjuncts"], 3)

    def test_readable_bound_replaces_its_own_branch_label(self):
        script = ("(declare-fun x () (Array (_ BitVec 32) (_ BitVec 8)))\n"
                  "(assert (bvult (select x #x00000000) #x09))\n"
                  "; srh-branch-v1\t1\t1\tlimit\t4\t8\tult\t\t1\t1")
        variables = {"x": dict(id="x", name="x", bits=8, floating=False, boolean=False, signed=False)}
        result = translate_path(script, {"inputs": {"x": {"variable_id": "x"}}}, variables,
                                {("limit", 4, 8, "<"): "local < limit"})
        self.assertEqual(result["symbolic_input_constraints"], [("x < 9", "x < 9")])
        self.assertEqual(result["raw_conjuncts"], 0)

    def test_grid_byte_cutting_a_rounding_tie_has_no_source_interval(self):
        script = ("(declare-fun grid_x () (Array (_ BitVec 32) (_ BitVec 8)))\n"
                  "(assert (= (select grid_x #x00000003) #xff))")
        variables = {"x": dict(id="x", name="x", bits=32, floating=True, signed=False, boolean=False)}
        sample = {"test":"t", "inputs":{"grid_x":{"variable_id":"x", "grid_index":-1, "decimal_places":0}}}
        with patch.object(z3.Solver, "check", side_effect=AssertionError("solver called")):
            result = translate_path(script, sample, variables)
        self.assertEqual(result["symbolic_input_constraints"], [])
        self.assertEqual(result["raw_conjuncts"], 1)
        self.assertNotIn("输入不限", markdown(sample_report(sample, variables, True, [], 1)))
        self.assertIn("输入不限", markdown(sample_report(sample, variables, True, [], 0)))

    def test_joint_input_relations_and_disconnected_ranges(self):
        decl = "(declare-fun {} () (Array (_ BitVec 32) (_ BitVec 8)))\n"
        x, y = ("(select " + k + " #x00000000)" for k in ("x", "y"))
        script = (decl.format("x") + decl.format("y") + decl.format("internal") +
                  f"(assert (not (bvsle (bvadd {x} {y}) #x0a)))\n"
                  f"(assert (bvslt {y} {x}))\n"
                  f"(assert (or (bvsge {x} #x14) (bvsle {x} #x00)))\n"
                  "(assert (= (select internal #x00000000) #x07))")
        variables = {k: dict(id=k, name=k, bits=8, floating=False, boolean=False, signed=True) for k in ("x", "y")}
        sample = {"test":"joint", "inputs":{k:{"variable_id":k} for k in variables}}
        direct = translate_path(script, sample, variables)["symbolic_input_constraints"]
        report = markdown(sample_report(sample, variables, False, direct, None))
        for expected in ("(x + y) > 10 (8-bit arithmetic)", "y < x", "(x >= 20 || x <= 0)"):
            self.assertIn(expected, report)
        self.assertNotIn("internal", report)
        self.assertEqual(translate_path(script, sample, variables)["raw_conjuncts"], 1)

    def test_witness_does_not_turn_coupled_condition_into_scalar_limit(self):
        script = ("(declare-fun x () (Array (_ BitVec 32) (_ BitVec 8)))\n"
                  "(declare-fun y () (Array (_ BitVec 32) (_ BitVec 8)))\n"
                  "(assert (bvugt (bvadd (select x #x00000000) (select y #x00000000)) #x0a))")
        variables = {k: dict(id=k, name=k, bits=8, floating=False, boolean=False, signed=False) for k in ("x","y")}
        sample = {"inputs":{k:{"variable_id":k, "little_endian_hex":v} for k,v in (("x","0c"),("y","00"))}}
        direct = translate_path(script, sample, variables)["symbolic_input_constraints"]
        sample["inputs"]["x"]["little_endian_hex"] = "ff"
        self.assertEqual(translate_path(script, sample, variables)["symbolic_input_constraints"], direct)
        self.assertEqual(direct[0][1], "(x + y) > 10 (8-bit arithmetic)")

    def test_direct_grid_constraints_preserve_decimal_precision(self):
        decl = "(declare-fun g () (Array (_ BitVec 32) (_ BitVec 8)))\n"
        word = "(concat " + " ".join(f"(select g (_ bv{i} 32))" for i in (3, 2, 1, 0)) + ")"
        variables = {"x": dict(id="x", name="x", bits=32, floating=True, signed=False, boolean=False)}
        sample = {"test":"grid", "inputs":{"g":{"variable_id":"x","grid_index":30,"decimal_places":2}}}
        for op, expected in (("=", "=="), ("bvsge", ">="), ("bvsle", "<=")):
            result = translate_path(decl + f"(assert ({op} {word} (_ bv30 32)))", sample, variables)
            self.assertEqual(result["translation_status"], "translated")
            self.assertIn(f"x {expected} 0.30", [en for _, en in result["symbolic_input_constraints"]])
        result = translate_path(decl + "(assert (= ((_ extract 0 0) (select g #x00000000)) #b0))", sample, variables)
        self.assertEqual(result["raw_conjuncts"], 1)
        self.assertFalse(result["symbolic_input_constraints"])

    def test_let_scopes_and_widths_in_a_bit_expression(self):
        script = ("(declare-fun x () (Array (_ BitVec 32) (_ BitVec 8))) "
                  "(assert (let ((b (select x #x00000000))) "
                  "(let ((b (bvand b #x0f)) (c (bvlshr b #x04))) "
                  "(= ((_ extract 2 0) b) ((_ extract 2 0) c))))) (check-sat)")
        var = dict(id="x", name="x", bits=8, boolean=False, floating=False, signed=False)
        sample = {"test":"t", "inputs":{"x":{"variable_id":"x"}}}
        with patch.object(z3.Solver, "check", side_effect=AssertionError("solver called")):
            result = translate_path(script, sample, {"x":var})
        self.assertEqual(result["raw_conjuncts"], 1)
        self.assertEqual(result["symbolic_input_constraints"], [])

    def test_batch_keeps_equal_tests_and_merges_only_top_level_bounds(self):
        script = ("(declare-fun x () (Array (_ BitVec 32) (_ BitVec 8)))\n"
                  "(assert (let ((t1 (select x #x00000000))) (and (bvuge t1 #x02) (bvuge t1 #x03)"
                  " (bvult t1 #x0a) (= (bvand t1 #x01) #x00))))")
        variables = {"x": dict(id="x", name="x", bits=8, floating=False, boolean=False, signed=False)}
        samples = []
        for name in ("test000001", "test000002"):
            (self.folder / (name + ".smt2")).write_text(script, encoding="ascii")
            samples.append(dict(test=name, constraint=name + ".smt2", inputs={"x":{"variable_id":"x"}}))
        with patch.object(z3.Solver, "check", side_effect=AssertionError("solver called")):
            translate_samples(self.folder, samples, variables)
        self.assertEqual(len(samples), 2)
        for sample in samples:
            self.assertEqual(sample["raw_conjuncts"], 0)
            report = markdown(sample_report(sample, variables, False, sample["symbolic_input_constraints"], 0))
            self.assertIn("3 <= x < 10", report)
            self.assertIn("x is even", report)
            self.assertNotIn("x >= 2", report)
            self.assertIn(sample["test"], report)

    def setUp(self):
        parent = ROOT / "results"
        parent.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.source = self.folder / "source.c"
        self.source.write_text(SOURCE, encoding="utf8")
        self.probes = Probes(self.source.read_bytes())
        self.probes.generate(self.source)

    def test_inventory_and_independence(self):
        decision = self.probes.decisions[0]
        self.assertEqual([s["text"] for s in decision["conditions"]], ["a", "++n == b"])
        self.assertFalse(decision["branch"])
        self.assertIn(4, [s["line"] for s in self.probes.statements])
        self.assertEqual(self.probes.switches[0]["fallback"]["line"], 9)
        def observed(name, events, ok=True):
            return dict(test=name, ok=ok, events=events)
        runs = [observed("t1", ["D 0 1 0 0", "D 0 3 3 1"]),
                observed("failed", ["D 0 3 1 0"], False)]
        self.assertFalse(any(c["pair"] for c in summarize(self.probes, runs)["mcdc"]))
        runs.extend([observed("t2", ["D 0 3 1 0"]), observed("t3", ["D 0 3 3 1"])])
        mcdc = summarize(self.probes, runs)["mcdc"]
        self.assertEqual(mcdc[0]["pair"], ["t1", "t3"])
        self.assertEqual(mcdc[1]["pair"], ["t2", "t1"])

    def test_per_test_path_conditions(self):
        short = replay_conditions(self.probes, ["D 0 1 0 0", "D 0 1 0 0"])
        self.assertEqual([(s["text"],s["outcomes"]) for s in short], [("a", [False])])
        both = replay_conditions(self.probes, ["D 0 1 0 0", "D 0 3 3 1"])
        self.assertEqual([(s["text"],s["outcomes"]) for s in both], [("a", [False, True]), ("++n == b", [True])])
        clauses = [(s, s) for s in ("v < 250", "v < 0", "v != 0.0", "v < 0", "x < 250")]
        self.assertEqual(compact_conditions(clauses), [("v < 0", "v < 0"), ("x < 250", "x < 250")])

    def test_legacy_measure_never_runs_native_code(self):
        initial = set(self.folder.iterdir())
        result = measure(self.folder, {}, [{"test": "t1"}], 15)
        self.assertEqual((result["status"], result["executed_tests"]), ("unavailable", 0))
        self.assertEqual(set(self.folder.iterdir()), initial)
