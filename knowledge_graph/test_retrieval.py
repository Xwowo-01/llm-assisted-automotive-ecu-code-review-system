"""Contract tests for the independent KG retrieval entry point."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from .batch_retrieve import build_review, model_context
from .retrieval import Corpus, linked_locations
from .retrieval_inputs import load_case, read_run, rule_key, source_focuses

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "test_code" / "kg_examples"
SETTINGS = SimpleNamespace(rounds=3, per_round=5, context_records=3)


class RetrievalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.corpus = Corpus()

    def test_diagnostic_rule_stays_exact(self):
        focus = dict(kind="static",focus="static: misra-c2012-8.7",
                     query="misra-c2012-8.7",domains=["K2"],
                     required_rule=rule_key("misra-c2012-8.7"))
        hit = self.corpus.retrieve(focus,3,5,3)
        self.assertEqual(hit["records"][0]["record_id"],"K2-1062")
        self.assertTrue(hit["records"][0]["sources"])
        focus["required_rule"] = "MISRA-C:2012:Rule:900.9"
        self.assertEqual(self.corpus.retrieve(focus,3,5,3)["status"],"exact_id_missing")

    def test_stale_analysis_is_never_used(self):
        with tempfile.TemporaryDirectory() as folder:
            plan = {"schema":"c-review-plan/2","source_sha256":"stale"}
            (Path(folder)/"plan.json").write_text(json.dumps(plan),encoding="utf8")
            notes = []
            self.assertEqual(read_run(Path(folder),"current",notes),({},{},{}))
            self.assertTrue(any("source snapshot hash" in note for note in notes))

    def test_threshold_case_is_derived_from_files(self):
        case = load_case(dict(case_id="fan",source="BatteryCoolingControl.c",
                    description="BatteryCoolingControl_Description.txt"),EXAMPLES)
        focus = next(f for f in case["foci"] if f["expected"] and "95.0" in f["expected"][0]["text"])
        self.assertTrue(any(row["operator"] == ">" and 950 in row["integer_operands"]
                            for row in linked_locations(focus,case["comparisons"])))
        review,audit = build_review(case,self.corpus,SETTINGS)
        context = model_context(review)
        item = next(x for x in context["review_items"] if x["expected_behavior"] and "95.0" in x["expected_behavior"][0]["text"])
        self.assertIn("M09",{m["method_id"] for m in item["verification_options"]})
        self.assertTrue(all(m["rating"] is None for m in item["verification_options"]))
        self.assertTrue(any(len(r["rounds"]) >= 2 and r["rounds"][1]["returned"] for r in audit["results"]))
        for ref in item["knowledge_refs"]:
            self.assertIn(ref["record_id"],context["knowledge_index"])
            for pid in ref["passage_ids"]:
                self.assertIn(pid,context["passage_index"])

    def test_source_only_case_has_no_invented_requirement(self):
        case = load_case(dict(case_id="fan",source="BatteryCoolingControl.c"),EXAMPLES)
        review,_ = build_review(case,self.corpus,SETTINGS)
        self.assertTrue(review["review_items"])
        self.assertFalse(any(item["expected_behavior"] for item in review["review_items"]))

    def test_source_search_covers_full_file_and_ranks_functions_separately(self):
        path = EXAMPLES / "BatteryCoolingControl.c"
        case = load_case(dict(case_id="fan",source=path.name),EXAMPLES)
        sections = case["foci"]
        self.assertEqual(sections[0]["query"].splitlines(), path.read_text(encoding="utf8").splitlines())
        self.assertEqual(sections[0]["source_facts"], [])
        self.assertTrue(any("#define HOT_ON_X10" in item["query"] for item in sections[1:]))
        self.assertTrue(any("next = FAN_MEDIUM" in item["query"] for item in sections[1:]))
        settings = SimpleNamespace(rounds=1, per_round=5, context_records=2)
        review, audit = build_review(case, self.corpus, settings)
        self.assertTrue(all(len(item["rounds"]) == 1 for item in audit["results"]))
        by_name = {item["review_focus"]: item for item in review["review_items"]}
        duty = by_name["Function CoolingDuty"]
        step = by_name["Function BatteryCooling_Step"]
        self.assertEqual({item["record_id"] for item in duty["knowledge"]}, {"K4-0105", "K5-0100"})
        self.assertEqual({item["record_id"] for item in step["knowledge"]}, {"K3-0114", "K1-0135"})

    def test_source_text_is_searchable_when_parser_has_no_function_spans(self):
        text = "/* Controller declarations */\n" + "x = y;\n"*81
        items = source_focuses(text, [], [])
        self.assertEqual(items[0]["query"], text)
        self.assertEqual("".join(item["query"] for item in items[1:]), text)


if __name__ == "__main__":
    unittest.main()
