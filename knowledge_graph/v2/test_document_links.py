"""Case-local positive, negative and metamorphic checks for the headless entry point."""
import json
import tempfile
import unittest
from pathlib import Path

from .graph import build
from .recognize import Lexicon
from .retrieve import batch, review
from .test_review import COOL, DOC


class DocumentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph=build()
        cls.lex=Lexicon(cls.graph)

    def run_case(self,source,description,budget=12000):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"unit.c"
            p.write_bytes(source.read_bytes() if isinstance(source,Path) else source.encode())
            doc=p.with_suffix(".txt")
            doc.write_text(description,encoding="utf8")
            return review(self.graph,self.lex,p,doc,budget=budget)

    def test_threshold_operator_changes_only_its_question(self):
        base=DOC.read_text(encoding="utf8")
        exclusive=base.replace("of 95.0 °C or higher","above 95.0 °C")
        for text,expected in ((base,"included in"),(exclusive,"outside")):
            ctx,a=self.run_case(COOL,text)
            self.assertEqual(len(ctx["checks"]),6)
            line=next(x for x in a["document_review"] if x["line"]==4)
            self.assertEqual((line["check"],line["link"]["source_line"]),("K4-HYS",29))
            self.assertIn(expected,line["link"]["question"])
            self.assertIn("95.0 °C",line["link"]["question"])
            self.assertNotIn("K4-BOUND",a["applicable"])

    def test_unrelated_material_can_add_zero(self):
        base,_=review(self.graph,self.lex,COOL)
        for text in ("Battery cooling fan control", "The upstream controller shall reset the fan at startup.",
                     "At coolant temperature above 95 °C, the valve command shall open.",
                     "At coolant temperature above 95 °C, the dashboard shall flash.",
                     "Actual fan speed shall be above 95 rpm.", "# Examples\n- The fan shall demand 100% when the coolant signal is invalid."):
            with self.subTest(text=text):
                ctx,_=self.run_case(COOL,text)
                self.assertEqual(ctx,base)

    def test_reverse_search_uses_graph_structure_on_named_object(self):
        code="int read_cell(int *cal_cells,int index){return cal_cells[index];}"
        ctx,a=self.run_case(code,"The lookup table cal_cells shall hold the nearest endpoint outside its calibrated interval.")
        self.assertIn("K4-KNOT",a["applicable"])
        card=next(c for c in ctx["checks"] if c["id"]=="K4-KNOT")
        self.assertIn("K4-0107/p002",card["sources"])
        loc=card["locations"][0]
        self.assertEqual(loc["scope"],"read_cell")
        self.assertEqual(loc["related_requirements"][0]["source_text"],"cal_cells[index]")
        for c in (code.replace("cal_cells","other_cells"),"int read_cell(int cal_cells){return cal_cells;}"):
            _,a=self.run_case(c,"The lookup table cal_cells shall hold the nearest endpoint outside its calibrated interval.")
            self.assertNotIn("K4-KNOT",a["applicable"])

    def test_named_interface_question_and_missing_location(self):
        code="int ReadLatch(int x){return x;}"
        for action in ("clear","hold"):
            ctx,_=self.run_case(code,f"ReadLatch shall {action} its output when the input is invalid.")
            self.assertFalse(ctx["checks"])
            q=ctx["project_questions"][0]
            self.assertIn(action,q["quote"])
            self.assertIn("if any",q["question"])
            self.assertEqual(q["source_text"],"return x")
        empty,_=self.run_case(code,"OtherLatch shall clear its output when the input is invalid.")
        self.assertNotIn("project_questions",empty)

    def test_source_role_and_input_interval(self):
        code="int f(int scaled_value,int divisor_ma){return scaled_value/divisor_ma;}"
        for limits,verdict in (("[3, 20]","excludes"),("[0, 20]","includes")):
            _,a=self.run_case(code,"Input ranges:\n  scaled_value [0, 100]\n  divisor_ma "+limits)
            attached=[b["link"] for b in a["document_review"] if b.get("in_context")]
            self.assertEqual(len(attached),1)
            self.assertEqual(attached[0]["line"],3)
            self.assertIn(verdict+" zero",attached[0]["question"])

    def test_documented_encoding_requires_the_exact_operand(self):
        code="int f(int shaft_angle){return shaft_angle>=500;}"
        for name,expected in (("shaft_angle",True),("wheel_angle",False)):
            _,a=self.run_case(code,f"The signal is {name} (signed angle in tenths of a degree).")
            self.assertEqual(bool(a["document_review"][0].get("in_context")),expected)

    def test_missing_guard_leaves_a_question_at_the_same_output(self):
        text="DriveFan shall clear its output when the coolant signal is invalid."
        guarded="int DriveFan(int sensor_valid,int coolant_temp){if(!sensor_valid)return 0;return coolant_temp;}"
        _,a=self.run_case(guarded,text)
        self.assertEqual(a["document_review"][0].get("check"),"K5-INVALID")
        ctx,a=self.run_case(guarded.replace("if(!sensor_valid)return 0;",""),text)
        self.assertNotIn("K5-INVALID",a["applicable"])
        self.assertEqual(ctx["project_questions"][0]["scope"],"DriveFan")

    def test_multiple_scopes_and_failed_parse_abstain(self):
        text="The fan shall demand 100% when the coolant signal is invalid."
        body="(int sensor_valid,int coolant_temp){int fan_cmd=0;(void)coolant_temp;if(!sensor_valid)fan_cmd=100;return fan_cmd;}"
        ctx,a=self.run_case("int a"+body+" int b"+body,text)
        self.assertEqual(a["document_review"][0]["status"],"ambiguous")
        self.assertFalse(any(l.get("related_requirements") for c in ctx["checks"] for l in c["locations"]))
        ctx,_=self.run_case('#include "vendor.h"\nint ReadLatch(void);',"ReadLatch shall hold its output when invalid.")
        self.assertFalse(ctx["checks"])
        self.assertNotIn("project_questions",ctx)

    def test_duplicate_and_budget_do_not_displace_source(self):
        line="The fan shall demand 100% when the coolant signal is invalid."
        full,a= self.run_case(COOL,line+"\n\n"+line)
        self.assertEqual([b["status"] for b in a["document_review"]],["bound","duplicate"])
        base,ba=review(self.graph,self.lex,COOL)
        ctx,a=self.run_case(COOL,line,budget=ba["context_bytes"])
        self.assertEqual(ctx,base)
        self.assertIs(a["document_review"][0]["in_context"],False)

    def test_batch_status_for_project_question(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            (p/"unit.c").write_text("int ReadLatch(int x){return x;}")
            (p/"unit.txt").write_text("ReadLatch shall hold its output when invalid.")
            manifest=p/"cases.jsonl"
            manifest.write_text(json.dumps(dict(case_id="unit",source="unit.c",description="unit.txt")))
            row=batch(manifest,p/"out",12000)[0]
            self.assertEqual((row["retrieval_status"],row["document_links"]),("project_question",1))
            self.assertIn("Project requirement to locate",(p/"out"/row["folder"]/"report.md").read_text(encoding="utf8"))

    def test_directory_pairing_is_opt_in_and_same_directory_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            inputs=p/"sources"
            (inputs/"other").mkdir(parents=True)
            for d in (inputs,inputs/"other"):
                (d/"unit.c").write_text("int ReadLatch(int x){return x;}")
            (inputs/"unit.txt").write_text("ReadLatch shall hold its output when invalid.")
            self.assertTrue(all(r["document_links"]==0 for r in batch(inputs,p/"source_only",12000)))
            rows=batch(inputs,p/"paired",12000,paired_txt=True)
            self.assertEqual({r["source"]:r["document_links"] for r in rows},{"unit.c":1,"other/unit.c":0})
