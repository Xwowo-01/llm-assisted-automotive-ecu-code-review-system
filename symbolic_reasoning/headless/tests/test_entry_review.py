import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from symbolic_reasoning.headless import __main__ as cli
from symbolic_reasoning.headless.model import inspect
from symbolic_reasoning.headless.storage import project_temp


class EntryReviewTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=project_temp())
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.src = self.base / "module.c"
        self.out = self.base / "runs"

    def inspect(self, text):
        self.src.write_text(text, encoding="utf8")
        return inspect(self.src)

    def test_unused_private_and_private_subtree(self):
        p = self.inspect("static int leaf(void){return 1;} static int extra(void){return leaf();}"
                         "static int q; void boot(void){q=0;} int tick(int x){return q+x;}")
        self.assertEqual(p["entry"]["ignored_private_roots"], ["extra"])
        self.assertEqual(p["entry"]["init"], "boot")
        self.assertEqual(len(p["functions"]), 4)
        for sig in ("static int f(void){return 1;} int (*slot)(void)=f;",
                    "static void f(void) __attribute__((constructor)); static void f(void){}"):
            p = self.inspect(sig + " int real(void){return 0;}")
            self.assertNotIn("f", p["entry"]["ignored_private_roots"])
            self.assertEqual(p["entry"]["kind"], "unresolved")
            self.assertFalse(p["entry"]["review_pairs"])
        p = self.inspect("static int state; void r(void){state=0;} static int t(void){return state;}")
        self.assertEqual(p["entry"]["kind"], "unresolved")
        self.assertIn({"init":"r","step":"t"}, p["entry"]["review_pairs"])

    def test_reset_forms_and_limits(self):
        headers = "static struct { int value; } q; static int a[3];"
        funcs = "static void helper(int n){if(n<0)return; q.value=n;}"
        init = "void b(int n){helper(n); for(unsigned i=0;i<3;i++)a[i]=0;}"
        step = "int m(int x){return q.value+a[0]+x;}"
        p = self.inspect(headers + funcs + step + init)
        self.assertEqual(p["entry"]["kind"], "reset_then_step")
        self.assertEqual(p["entry"]["shared_objects"], ["a","q"])
        key = next(v["id"] for v in p["variables"] if v["function"] == "b" and v["scope"] == "parameter")
        self.assertEqual(p["selection"][key], {"mode": "symbolic"})
        self.assertEqual(cli.review_requests(p), [])
        p["selection"][key] = {"mode":"fixed"}
        self.assertEqual([r["variable_id"] for r in cli.review_requests(p)], [key])
        for loop in ("for(unsigned char i=0;i<256;i++)a[i]=0;",
                     "for(int i=0;i<4;i++)a[i]=0;", "for(int i=0;i<n;i++)a[i]=0;",
                     "for(int i=0;i<3;i--)a[i]=0;", "for(int i=0;i<3;i++){++i;a[i]=0;}",
                     "return; a[0]=0;", "if(q.value)q.value=0;"):
            with self.subTest(loop=loop):
                p=self.inspect(headers+step+"void b(int n){"+loop+"}")
                self.assertNotEqual(p["entry"]["kind"],"reset_then_step")

    def test_review_round_trip_and_evidence_snapshot(self):
        # Both functions can write state. The interface contract must choose their roles.
        self.src.write_text("int q; void one(int n){q=n;} void two(int x){q=x;}",encoding="utf8")
        def fake(*args, **kwargs):
            return {"status":"completed"}
        with patch.object(cli.backends,"cppcheck",fake), patch.object(cli.backends,"cbmc",fake), patch.object(cli,"klee",fake):
            folder,status = cli.execute(self.src,self.out)
            self.assertEqual(status,"awaiting_review")
            original = (folder/"plan.json").read_bytes()
            review = json.loads((folder/"review_plan.json").read_text())
            self.assertEqual(len(review["entry"]["review_pairs"]),2)
            with self.assertRaises(ValueError):
                cli.execute(self.src,self.out,review=dict(review,entry_choice={"init":"fake","step":"one"}))
            review["entry_choice"]={"init":"one","step":"two"}
            folder2,status = cli.execute(self.src,self.out,review=review)
            self.assertEqual(status,"completed")
            review2 = json.loads((folder2/"plan.json").read_text())
            self.assertEqual(review2["entry"]["kind"],"reviewed_pair")
            key = next(v["id"] for v in review2["variables"] if v["role"] == "initialization_input")
            self.assertEqual(review2["selection"][key], {"mode":"symbolic"})
            review2["selection"][key] = {"mode":"fixed","value":7}
            with self.assertRaises(ValueError):
                cli.execute(self.src,self.out,review=dict(review2,entry_choice={"init":"two","step":"one"}))
            f,status=cli.execute(self.src,self.out,review=review2)
            self.assertEqual(status,"completed")
            for name in ("cbmc","klee"):
                body=(f/(name+"_driver.c")).read_text()
                self.assertIn("= 7LL;",body)
                self.assertLess(body.index("one(srh_arg"),body.index("two(srh_arg"))
            self.assertEqual(original,(folder/"plan.json").read_bytes())
            self.src.write_text(self.src.read_text()+"\n",encoding="utf8")
            with self.assertRaisesRegex(ValueError,"stale"):
                cli.execute(self.src,self.out,review=review2)

    def test_hard_blockers_precede_role_or_value_review(self):
        model=self.inspect("extern int adc(void); int q; void a(void){q=adc();} int b(void){return q;}")
        self.assertTrue(model["blockers"])
        self.assertEqual(cli.review_requests(model),[])
        model=self.inspect("struct S {int a;}; static int q; void a(int n){q=n;}"
                           "void b(struct S *p){p->a=q;}")
        self.assertEqual(model["entry"]["init"],"a")
        self.assertEqual(cli.review_requests(model),[])
