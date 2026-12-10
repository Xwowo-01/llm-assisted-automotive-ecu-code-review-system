"""CBMC source coverage must work even when KLEE supplies no tests."""
import shutil
import tempfile
import unittest
from pathlib import Path

from symbolic_reasoning.headless.backends import CBMC, cbmc
from symbolic_reasoning.headless.harness import generate
from symbolic_reasoning.headless.model import HEADERS, ROOT, inspect
from symbolic_reasoning.headless.reports import markdown, render_reports


@unittest.skipUnless(CBMC.is_file(), "requires the project's CBMC executable")
class BoundedCoverageTest(unittest.TestCase):
    def test_fixed_input_with_two_statements_on_one_line(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "results") as tmp:
            folder = Path(tmp)
            source = folder / "source.c"
            source.write_text("int step(int x){\n  if(x>0) return 4; else return 5;\n}\n", encoding="ascii")
            shutil.copytree(HEADERS, folder / "headers")
            plan = inspect(source)
            plan["original_path"] = str(source)
            plan["selection"][plan["variables"][0]["id"]] = {"mode": "fixed", "value": 0}
            generate(folder, plan, "cbmc")
            records = []

            def add(tool, kind, message, artifact, locator, **fields):
                records.append(dict(tool=tool, kind=kind, message=message, **fields))

            result = cbmc(folder, 15, 8, add, plan)
            self.assertEqual(result["status"], "completed", result["tasks"])
            tasks = result["tasks"]
            self.assertEqual(tasks["statements"]["counts_by_location"]["source"], {"satisfied": 2, "failed": 1})
            self.assertEqual(tasks["branches"]["counts_by_location"]["source"], {"satisfied": 1, "failed": 1})
            self.assertEqual(tasks["coverage"]["counts_by_location"]["source"], {"satisfied": 1, "failed": 1})
            missing = [r for r in records if r["kind"] == "statements" and r["outcome"] == "failed"]
            self.assertEqual([(r["source_line"], r["column"], r["message"]) for r in missing], [(2, 11, "return 4")])
            evidence = {"evidence": records, "tools": {"cbmc": result, "cppcheck": {"status": "completed"},
                                                       "klee": {"status": "unavailable"}}}
            old_summary = {"source_coverage": {"executed_tests": 1, "statements": []}}
            for report in map(markdown, render_reports(old_summary, evidence, plan)):
                self.assertIn("66.67% (2/3)", report)
                self.assertIn("return 4", report)
