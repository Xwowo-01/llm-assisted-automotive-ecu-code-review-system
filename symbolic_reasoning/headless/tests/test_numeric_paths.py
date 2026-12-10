"""The decimal adapter and normal scalar arithmetic must not fork an empty control flow."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from symbolic_reasoning.headless.__main__ import execute
from symbolic_reasoning.headless.model import ROOT


@unittest.skipUnless(os.environ.get("RUN_WSL_SYMBOLIC_TESTS"), "requires the production WSL KLEE")
class NumericPathTest(unittest.TestCase):
    def test_unrestricted_grid_with_no_source_branches(self):
        parent = ROOT / "results" / "numeric_validation"
        parent.mkdir(parents=True, exist_ok=True)
        for places in (0, 3):
            with self.subTest(places=places), tempfile.TemporaryDirectory(dir=parent) as tmp:
                base = Path(tmp)
                source = base / "grid.c"
                source.write_text("double step(float x, double y) { return (double)x + y * 0.5; }", encoding="ascii")
                folder, _ = execute(source, base, klee_decimal_places=places)
                result = json.loads((folder / "evidence.json").read_text())["tools"]["klee"]
                self.assertEqual(result["status"], "completed", result.get("stop_reasons"))
                self.assertEqual(result["statistics"], {"completed paths": 1, "partially completed paths": 0,
                                                       "generated tests": 1})
                sample = result["samples"][0]
                self.assertNotIn("replay", sample)
                self.assertNotIn("source_replay", sample)
                self.assertFalse(list(folder.glob("*replay*")))
                output, = sample["model_outputs"]
                inputs = {v["variable_id"].split("/")[1].split("@")[0]: float.fromhex(v["value"])
                          for v in sample["inputs"].values()}
                self.assertEqual(output["status"], "available")
                self.assertEqual(float.fromhex(output["value"]), inputs["x"] + inputs["y"] * 0.5)
                self.assertIn("step 返回值 =", (folder / "report_zh.md").read_text(encoding="utf8"))
