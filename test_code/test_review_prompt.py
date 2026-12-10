import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import review_prompt as prompt
from knowledge_graph.retrieval_inputs import sha
from symbolic_reasoning.headless import __main__ as symbolic
from symbolic_reasoning.headless import harness
from symbolic_reasoning.headless.model import HEADERS, inspect
from symbolic_reasoning.headless.storage import project_temp


class PromptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g = prompt.build()
        cls.lex = prompt.Lexicon(cls.g)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=project_temp())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root/"control.c"
        self.source.write_text("int step(int x){\n    return 12 / x;\n}\n",encoding="utf8")
        self.doc = self.root/"req.txt"
        self.doc.write_text("The input shall be nonzero.\n",encoding="utf8")
        self.run = self.root/"archive"
        self.run.mkdir()
        self.report = "# Original report\n\nCase-specific evidence.\n"
        self.evidence = dict(schema="c-review-evidence/1",run_id="frozen",source_sha256=sha(self.source.read_bytes()),
            tools={"klee":{"status":"partial","samples":[dict(test="test1",inputs={"x":dict(variable_id="x",value=0,type="int")})]},
                   "cbmc":{"status":"completed"},"cppcheck":{"status":"completed"}},
            evidence=[dict(id="K",tool="klee",kind="error",file="source.c",source_line=2,error_type="div",
                           message="Division by zero",test="test1"),
                      dict(id="C",tool="cbmc",kind="properties",file="source.c",source_line=2,property_class="division-by-zero",
                           rule="step.division-by-zero.1",outcome="FAILURE",artifact="cbmc_properties.out",trace_locator="/0/result/0/trace")],
            artifacts_sha256={})
        trace=json.dumps([{"result":[dict(property="step.division-by-zero.1",status="FAILURE",
                trace=[dict(stepType="assignment",lhs="x",value={"data":"0"},sourceLocation={"file":"source.c","line":"1"})])]}]).encode()
        (self.run/"cbmc_properties.out").write_bytes(trace)
        self.evidence["artifacts_sha256"].update({"cbmc_properties.out":sha(trace),"report.md":sha(self.report.encode())})
        (self.run/"source.c").write_bytes(self.source.read_bytes())
        (self.run/"report.md").write_bytes(self.report.encode())
        meta=dict(source_sha256=self.evidence["source_sha256"])
        self.write("plan.json",dict(**meta,schema="c-review-plan/2",selection={},entry={"kind":"single","step":"step"},target="C11"))
        self.write("analysis.json",dict(**meta,schema="c-review-summary/1",run_id="frozen",tools={"klee":"partial","cbmc":"completed","cppcheck":"completed"}))
        self.write("evidence.json",self.evidence)

    def write(self,name,data):
        (self.run/name).write_text(json.dumps(data),encoding="utf8")

    def compose(self,**opts):
        result=prompt.compose(self.g,self.lex,self.source,self.doc,self.root/"out",run_dir=self.run,**opts)
        data=Path(result["prompt"]).read_bytes()
        self.assertEqual(len(data),result["prompt_bytes"])
        return result,data.decode()

    def test_standalone_evidence_and_source(self):
        _,txt=self.compose()
        self.assertEqual(txt.count(self.report),1)
        for line in ("S2 |     return 12 / x;","D1 | The input shall be nonzero.",'"variable_id":"x","type":"int","value":0',
                     '"line":"1","name":"x","value":"0"','"C":{','"K":{','"status":"partial"','"reference_index"'):
            self.assertIn(line,txt)
        self.assertNotIn(str(self.run),txt)
        self.assertNotIn("review_context.json",txt)

    def test_archive_identity_and_report_digest(self):
        (self.run/"report.md").write_text("Different report.",encoding="utf8")
        with self.assertRaisesRegex(ValueError,"validation"):
            self.compose()
        (self.run/"source.c").write_text("int other;",encoding="ascii")
        with self.assertRaisesRegex(ValueError,"snapshot"):
            self.compose()
        self.assertFalse(list(self.root.rglob("review_prompt.txt")))

    def test_budget_only_reduces_graph(self):
        full,_=self.compose()
        limited,txt=self.compose(max_prompt_bytes=full["prompt_bytes"]-1)
        self.assertLess(limited["graph_budget_bytes"],full["graph_budget_bytes"])
        self.assertIn(self.report,txt)
        self.assertIn('Division by zero',txt)
        count=len(list(self.root.rglob("review_prompt.txt")))
        with self.assertRaisesRegex(ValueError,"UTF-8 bytes"):
            self.compose(max_prompt_bytes=200)
        self.assertEqual(len(list(self.root.rglob("review_prompt.txt"))),count)

    def test_text_delimiters_and_original_fixed_point_code(self):
        self.assertEqual(prompt.physical_lines("a\f\r\nb\r"),["a\f","b"])
        self.assertIn("\n`````\n",prompt.block("Description","Text with ```` inside"))
        fixed=self.root/"control.fixed.c"
        fixed.write_text("/* @file control.c */\nint f(void){return 42;}",encoding="utf8")
        with self.assertRaisesRegex(ValueError,"generated"):
            prompt.load_inputs(fixed,self.doc,"utf8")
        fixed.write_text("int fixed_point(int raw){return raw/10;}",encoding="utf8")
        self.assertIn("fixed_point",prompt.load_inputs(fixed,self.doc,"utf8")[2])

    def test_batch_isolates_invalid_inputs(self):
        manifest=self.root/"cases.jsonl"
        case=dict(case_id="ok",source=self.source.name,description=self.doc.name,run_dir=self.run.name)
        manifest.write_text("\n".join([json.dumps(case),"{}",json.dumps(case)]),encoding="utf8")
        capture=io.StringIO()
        with redirect_stdout(capture):
            rc=prompt.main(["batch",str(manifest),"--out",str(self.root/"batch")])
        self.assertEqual(rc,1)
        rows=json.loads(Path(json.loads(capture.getvalue())["batch"]).read_bytes())["cases"]
        self.assertTrue(Path(rows[0]["prompt"]).is_file())
        self.assertTrue(all("error" in row for row in rows[1:]))


class BackendIsolation(unittest.TestCase):
    @unittest.skipUnless(symbolic.backends.CBMC.is_file(),"requires the project CBMC executable")
    def test_real_cbmc_goals_survive_invalid_klee_artifacts(self):
        with tempfile.TemporaryDirectory(dir=project_temp()) as tmp:
            folder=Path(tmp)
            src=folder/"source.c"
            src.write_text('#include <assert.h>\nfloat sensor;\nint main(void){\n  assert(sensor <= 1.5f);\n  return 0;\n}',encoding="ascii")
            shutil.copytree(HEADERS,folder/"headers")
            plan=inspect(src)
            variable=next(v for v in plan["variables"] if v["name"]=="sensor")
            plan["selection"][variable["id"]]={"mode":"symbolic"}
            harness.generate(folder,plan,"cbmc")
            def goals():
                result=[]
                def add(tool,kind,message,artifact,locator,**row):
                    if row.get("source_line"):
                        result.append((kind,row["source_line"],row["outcome"],message))
                phases=symbolic.backends.cbmc(folder,15,8,add,plan)
                self.assertEqual(phases["status"],"completed",phases["tasks"])
                return sorted(result)
            original=goals()
            self.assertTrue(any(kind=="properties" and verdict=="FAILURE" for kind,_,verdict,_ in original))
            harness.generate(folder,plan,"klee")
            for artifact in ("with_hook.c","klee_driver.c","adapted.ll"):
                (folder/artifact).write_bytes(b"invalid KLEE-only artifact")
            self.assertEqual(goals(),original)

    def test_klee_hook_and_precision_cannot_change_cbmc_inputs(self):
        with tempfile.TemporaryDirectory(dir=project_temp()) as tmp:
            p=Path(tmp)
            src=p/"source.c"
            raw=b"float sensor; int main(void){ return sensor > 1.5f; }"
            src.write_bytes(raw)
            plan=inspect(src)
            choice=next(v for v in plan["variables"] if v["name"]=="sensor")
            plan["selection"][choice["id"]]={"mode":"symbolic"}
            plan["budget"]={"klee_decimal_places":0}
            cbmc=harness.generate(p,plan,"cbmc").read_bytes()
            hook=(p/"cbmc_with_hook.c").read_bytes()
            self.assertIn(b'cbmc_with_hook.c',cbmc)
            self.assertNotIn(b'SRH_REPLAY',cbmc)
            k0=harness.generate(p,plan,"klee").read_bytes()
            plan["budget"]["klee_decimal_places"]=3
            self.assertNotEqual(k0,harness.generate(p,plan,"klee").read_bytes())
            (p/"with_hook.c").write_bytes(b"/* distinct KLEE-only hook */")
            self.assertEqual((p/"cbmc_with_hook.c").read_bytes(),hook)
            self.assertEqual(harness.generate(p,plan,"cbmc").read_bytes(),cbmc)
            self.assertEqual(src.read_bytes(),raw)

    def test_klee_preparation_failure_preserves_completed_cbmc(self):
        with tempfile.TemporaryDirectory(dir=project_temp()) as tmp:
            root=Path(tmp)
            source=root/"test.c"
            source.write_text("int step(int x){return x > 3;}",encoding="ascii")
            order=[]
            def generate(d,p,backend):
                order.append(backend+"_prepare")
                if backend=="klee":
                    raise ValueError("KLEE preparation failed")
                return harness.generate(d,p,backend)
            def cbmc(*args):
                order.append("cbmc_run")
                return {"status":"completed","tasks":{}}
            with patch.object(symbolic,"generate",generate),patch.object(symbolic.backends,"cbmc",cbmc),patch.object(
                    symbolic.backends,"cppcheck",return_value={"status":"completed"}):
                archive,_=symbolic.execute(source,root/"out")
            self.assertEqual(order,["cbmc_prepare","cbmc_run","klee_prepare"])
            evidence=json.loads((archive/"evidence.json").read_bytes())
            self.assertEqual(evidence["tools"]["cbmc"]["status"],"completed")
            self.assertEqual(evidence["tools"]["klee"]["status"],"failed")
            self.assertEqual(sha((archive/"report.md").read_bytes()),evidence["artifacts_sha256"]["report.md"])
