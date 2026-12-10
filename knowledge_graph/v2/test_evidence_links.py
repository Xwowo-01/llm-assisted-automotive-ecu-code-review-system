"""Tool reports are delivered separately. Exercise only the incremental context."""
import json
import tempfile
import unittest
from pathlib import Path

from knowledge_graph.retrieval_inputs import sha
from .evidence_links import STEPS
from .graph import build
from .recognize import Lexicon
from .retrieve import batch, compact, review
from .test_review import COOL, DOC


def event(tool, kind, id, line=29, **fields):
    return dict(tool=tool,kind=kind,id=id,source_line=line,file="source.c",**fields)


class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g=build()
        cls.lex=Lexicon(cls.g)

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)
        self.archive=self.path/"run"
        self.archive.mkdir()
        (self.archive/"report.md").write_text("Separate original report.\n",encoding="utf8")

    def archive_rows(self,rows,**fields):
        evidence=dict(schema="c-review-evidence/1",run_id="run",source_sha256=sha(COOL.read_bytes()),evidence=rows)
        evidence.update(fields)
        (self.archive/"evidence.json").write_text(json.dumps(evidence),encoding="utf8")

    def run_case(self,rows,doc=None,budget=12000):
        self.archive_rows(rows)
        desc=self.path/"req.txt"
        if doc:
            desc.write_text(doc,encoding="utf8")
        return review(self.g,self.lex,COOL,desc if doc else None,self.archive,budget)

    def test_clean_run_and_model_limitations_add_zero(self):
        rows=[event("klee","environment_error","timeout",error_type="solver",message="Query timed out (fork)."),
              event("klee","error","misclassified",error_type="solver",test="t"),
              event("klee","test","t",artifact="klee-out/t.ktest"),
              event("klee","warning","w",message="floating computation"),event("klee","constraint","s"),
              event("cbmc","properties","p",outcome="SUCCESS",property_class="overflow"),
              event("cbmc","branches","covered",outcome="satisfied"),
              event("cbmc","statements","unknown",outcome="unknown"),event("cbmc","coverage","f",outcome="failed",goal_origin="driver"),
              event("cppcheck","misra","edition",rule="misra-c2023-8.7"),event("cppcheck","diagnostic","unknown-rule",rule="unknown"),
              event("cppcheck","misra","bad-line",line=9999,rule="misra-c2012-8.7")]
        base,_=review(self.g,self.lex,COOL,DOC)
        self.archive_rows(rows,tools={"klee":{"statistics":{"partially completed paths":5},"status":"timeout"}})
        ctx,a=review(self.g,self.lex,COOL,DOC,self.archive)
        self.assertEqual(ctx,base)
        self.assertEqual(a["tool_review"]["skipped"]["analysis_limitation"],2)

    def test_convergent_errors_group_but_failed_coverage_is_separate(self):
        rows=[event("klee","error","K",error_type="div",test="t",message="raw error marker"),
              event("klee","test","T",artifact="klee-out/t.ktest"),event("cbmc","properties","C",outcome="FAILURE",
                    property_class="division-by-zero",trace_locator="/trace",message="raw CBMC marker"),
              event("cppcheck","diagnostic","D",rule="zerodiv"),
              event("cbmc","coverage","G",outcome="failed"),event("cbmc","coverage","G2",outcome="failed")]
        ctx,a=self.run_case(rows)
        actions={s["action"]:s for s in a["tool_review"]["suggestions"]}
        self.assertEqual(set(actions),{"division","regression","replay","coverage"})
        div=next(r for r in ctx["tool_supplements"] if r["knowledge"]=="K1-DIV")
        self.assertEqual({r["id"] for r in div["refs"]},{"K","C","D"})
        self.assertEqual(len(actions["coverage"]["refs"]),2)
        self.assertNotIn("raw error marker",compact(ctx))
        self.assertNotIn("raw CBMC marker",compact(ctx))
        rows.append(event("klee","original_replay","R",test="t",message="undefined_behavior_observed"))
        _,a=self.run_case(rows)
        self.assertNotIn("replay",[s["action"] for s in a["tool_review"]["suggestions"]])

    def test_same_line_timeout_does_not_change_independent_property(self):
        row=event("cbmc","properties","P",outcome="FAILURE",property_class="assertion")
        ctx,_=self.run_case([row])
        other,_=self.run_case([event("klee","environment_error","E",error_type="solver"),row])
        self.assertEqual(ctx,other)

    def test_allocate_only_to_the_specific_decision_and_criterion(self):
        requirement="[ASIL D] At a valid coolant temperature of 95.0 °C or higher, the fan shall demand 100%."
        row=event("cbmc","coverage","G",outcome="failed",message="condition 'coolant_temp_x10 > HOT_ON_X10' false")
        def ratings(rows,doc):
            ctx,_=self.run_case(rows,doc)
            return [m for s in ctx["tool_supplements"] for m in s.get("method_ratings",[])]
        m,=ratings([row],requirement)
        self.assertEqual((m["grade"],m["method"],m["evidence_id"],m["source"],m["source_line"]),("D","MC/DC","G","K7-0003/p013",29))
        self.assertTrue(m["origin"] and m["locator"] and m["standard"])
        for edit in (dict(source_line=31),dict(message="condition 'coolant_temp_x10 < HOT_ON_X10' false")):
            self.assertFalse(ratings([dict(row,**edit)],requirement))
        self.assertFalse(ratings([row],requirement.replace("[ASIL D]","Assume [ASIL D]")))
        self.assertFalse(ratings([row],requirement+"\n\n"+requirement.replace("ASIL D","ASIL B")))

    def test_unwinding_failure_never_suggests_a_product_repair(self):
        ctx,a=self.run_case([event("cbmc","properties","U",outcome="FAILURE",property_class="unwind",trace_locator="/trace")])
        self.assertEqual([s["action"] for s in a["tool_review"]["suggestions"]],["unwind"])
        self.assertNotIn("method_ratings",ctx["tool_supplements"][0])

    def test_assertion_coverage_requires_false_goal_and_standalone_assertion(self):
        row=event("cbmc","coverage","G",line=46,outcome="failed",message="condition '(unsigned int)fan_duty_pct <= 100u' false")
        for edit,expected in (({},"assertion_coverage"),(dict(source_line=29),"coverage"),
                              (dict(message="condition 'fan_duty_pct <= 100u' true"),"coverage")):
            _,a=self.run_case([dict(row,**edit)])
            self.assertEqual([s["action"] for s in a["tool_review"]["suggestions"]],[expected])

    def test_already_supplied_advice_and_bad_ids(self):
        (self.archive/"report.md").write_text(STEPS["coverage"][1],encoding="utf8")
        rows=[event("cbmc","coverage","G",outcome="failed"),event("cbmc","properties","same",outcome="FAILURE",property_class="assertion"),
              event("klee","error","same",error_type="assert")]
        ctx,a=self.run_case(rows)
        self.assertNotIn("tool_supplements",ctx)
        self.assertEqual([s["status"] for s in a["tool_review"]["suggestions"]],["in_original_report"])

    def test_byte_budget_and_delivery(self):
        rows=[event("cppcheck","misra","c",rule="misra-c2012-8.7"),event("cbmc","branches","b",outcome="failed"),
              event("cbmc","statements","s",outcome="failed"),event("cbmc","properties","p",outcome="FAILURE",property_class="assertion")]
        for budget in (200,650,1800,12000):
            ctx,a=self.run_case(rows,budget=budget)
            self.assertLessEqual(len(compact(ctx).encode()),budget)
            self.assertEqual(set(s["status"] for s in a["tool_review"]["suggestions"])-{"budget","included"},set())
        manifest=self.path/"cases.jsonl"
        manifest.write_text(compact(dict(case_id="x",source=str(COOL),description=str(DOC),run_dir="run")),encoding="utf8")
        case,=batch(manifest,self.path/"out",12000)
        self.assertTrue(case["original_report_available"])
        self.assertEqual([x["role"] for x in case["llm_inputs"]],["source","description","symbolic_report","graph_context"])
        for x in case["llm_inputs"]:
            self.assertEqual(x["sha256"],sha(Path(x["path"]).read_bytes()))
        self.assertNotIn("Separate original report",Path(case["llm_inputs"][-1]["path"]).read_text(encoding="utf8"))

    def test_inconsistent_inputs_never_attach_an_unrelated_report(self):
        self.archive_rows([],source_sha256="bad")
        _,a=review(self.g,self.lex,COOL,run=self.archive)
        self.assertIsNone(a["tool_review"]["original_report"])
        self.archive_rows([])
        (self.archive/"analysis.json").write_text(compact(dict(schema="c-review-summary/1",run_id="different",
                                         source_sha256=sha(COOL.read_bytes()))),encoding="utf8")
        _,a=review(self.g,self.lex,COOL,run=self.archive)
        self.assertIsNone(a["run_id"])
        self.assertIsNone(a["tool_review"]["original_report"])
        (self.archive/"analysis.json").unlink()
        (self.archive/"report.md").unlink()
        ctx,a=self.run_case([event("cppcheck","misra","R",rule="misra-c2012-8.7")])
        self.assertTrue(ctx["tool_supplements"])
        self.assertIsNone(a["tool_review"]["original_report"])

    def test_archive_snapshot_and_declared_report_digest(self):
        self.archive_rows([],artifacts_sha256={"report.md":"bad"})
        _,a=review(self.g,self.lex,COOL,run=self.archive)
        self.assertIsNone(a["tool_review"]["original_report"])
        (self.archive/"source.c").write_text("int other;",encoding="utf8")
        _,a=review(self.g,self.lex,COOL,run=self.archive)
        self.assertIsNone(a["run_id"])

    def test_older_plan_keeps_report_when_run_digest_matches(self):
        plan=self.archive/"plan.json"
        plan.write_text(compact(dict(schema="c-review-plan/1",source_sha256=sha(COOL.read_bytes()))),encoding="utf8")
        self.archive_rows([],plan_sha256=sha(plan.read_bytes()))
        _,a=review(self.g,self.lex,COOL,run=self.archive)
        self.assertTrue(a["tool_review"]["original_report"])
        self.archive_rows([],plan_sha256="bad")
        _,a=review(self.g,self.lex,COOL,run=self.archive)
        self.assertIsNone(a["tool_review"]["original_report"])

    def test_same_rule_at_already_delivered_source_anchor(self):
        unit=self.path/"shift.c"
        unit.write_text("unsigned scale(unsigned x,unsigned count){return x << count;}",encoding="utf8")
        self.archive_rows([event("cppcheck","misra","D",line=1,rule="misra-c2012-12.2")],
                          source_sha256=sha(unit.read_bytes()))
        base,_=review(self.g,self.lex,unit)
        ctx,a=review(self.g,self.lex,unit,run=self.archive)
        self.assertTrue(any(c["id"]=="K2-SHIFT" for c in base["checks"]))
        self.assertEqual(ctx,base)
        self.assertEqual(a["tool_review"]["suggestions"][0]["status"],"already_supplied")
