import copy
from pathlib import Path
import struct
import tempfile
import unittest
import z3

from symbolic_reasoning.headless.model import inspect
from symbolic_reasoning.headless.storage import project_temp
from symbolic_reasoning.headless.harness import grid_interval, grid_value, generate, precision_scope, validate
from symbolic_reasoning.headless.klee_backend import ktest, formula


class ModelTest(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(dir=project_temp())
        self.addCleanup(temp.cleanup)
        self.d=Path(temp.name)
        self.source=self.d/"source.c"

    def model(self,s):
        self.source.write_text(s,encoding="utf8")
        return inspect(self.source)

    def test_constant_feed_requires_unmodified_storage(self):
        base = "static int g; int step(void){ static int k=7; g=k; %s return g; }"
        self.assertEqual(self.model(base % "(void)k;")["constant_feeds"][0]["value"], 7)
        self.assertFalse(self.model(base % "++k;")["constant_feeds"])
        self.assertFalse(self.model(base % "int *p=&k; *p=3;")["constant_feeds"])

    def test_cycle_inputs_keep_one_reset_and_distinct_symbols(self):
        from symbolic_reasoning.headless.reports import report_variables
        plan=self.model("static int s; void boot(int a){s=a;} int tick(float x){return x>s;}")
        plan["budget"] = {"step_calls":2, "klee_decimal_places":1}
        driver=generate(self.d,plan,"klee").read_text()
        self.assertEqual(driver.count("(void)boot("),1)
        self.assertNotIn("SRH_REPLAY", driver)
        self.assertEqual(driver.count("__cycle1\""),1)
        self.assertEqual(driver.count("__cycle2\""),1)
        self.assertEqual({v["name"] for v in report_variables(plan).values() if v.get("cycle")}, {"x@1","x@2"})

    def test_entries(self):
        for code,kind,target in [
            ("int main(void); static int f(void){return main();}", "single","f"),
            ('/* main(){} */ static int a(void){return 1;}\\nint z(void){return a();}',"call_graph_root","z"),
            ("static int a(void){return 1;} int main(void){return a();}","main","main"),
            ("static int a; void cold(void){a=1;} int tick(int b){return a+b;}","reset_then_step","tick"),
            ("int q;void z(void);int b(void){return q;} void a(void){z();} void z(void){q=1;}","reset_then_step","b")]:
            with self.subTest(kind=kind):
                plan=self.model(code.replace("\\n","\n"))
                self.assertEqual((kind,target),(plan["entry"]["kind"],plan["entry"]["step"]))
        pending=self.model("int a(void){return 1;} int b(void){return 2;}")
        self.assertEqual(len(pending["entry"]["review_pairs"]),2)
        self.assertEqual(pending["entry"]["kind"],"unresolved")
        for code in ["void a(void){} void b(void){} void c(void){}",
                     "int t(int (*cb)(void)){return cb();}",
                     "#include <stdio.h>\nint main(void){int x;scanf(\"%d\",&x);return x;}"]:
            self.assertTrue(self.model(code)["blockers"])

    def test_common_configuration(self):
        p=self.model("static unsigned q;void start(unsigned a){q=a;} int next(const int x){static int z;int y;return q+x+z;}")
        ids={v["name"]:v["id"] for v in p["variables"]}
        validate(p)
        self.assertEqual(p["selection"][ids["a"]], {"mode":"symbolic"})
        p["selection"][ids["a"]]={"mode":"fixed","value":4}
        p["selection"][ids["x"]]={"mode":"fixed","value":-3}
        p["selection"][ids["q"]]={"mode":"symbolic","min":1,"max":8}
        for key in ("z","y"):
            self.assertNotIn(ids[key],p["selection"])
        for backend in ("cbmc","klee"):
            text=generate(self.d,p,backend).read_text()
            self.assertLess(text.index("(void)start("),text.index("q >= 1ULL"))
            self.assertLess(text.index("q >= 1ULL"),text.index("next(srh_arg"))
            self.assertIn("-3LL",text)
        for bad in ({}, {ids["x"]: {"mode":"fixed"}}, {**p["selection"],ids["q"]:{"mode":"fixed","value":"0;abort()"}}):
            q=copy.deepcopy(p)
            q["selection"]=bad
            self.assertRaises(ValueError,validate,q)

    def test_preserve_main_and_pointer(self):
        p=self.model("int main(void){int x; return x;}")
        self.assertFalse(p["selection"])
        self.assertNotIn("srh_arg",generate(self.d,p,"klee").read_text())
        for expr,blocked in [("*p=1;",False),("*p+=1;",True),("p[2]=1;",True),("if(x)*p=1;",False)]:
            q=self.model("void m(int x,int *p){"+expr+"}")
            self.assertEqual(bool(q["blockers"]),blocked)
            if not blocked:
                self.assertEqual(next(v for v in q["variables"] if v["pointer"])["always_written"],"if" not in expr)

    def test_integer_decoding(self):
        for bits in (8,16,32,64):
            for signed in (False,True):
                raw=b"\xff"*(bits//8)
                num=lambda x:struct.pack(">I",x)
                blob=lambda b:num(len(b))+b
                path=self.d/"test.ktest"
                path.write_bytes(b"KTEST"+num(3)+num(0)*3+num(1)+blob(b"x")+blob(raw))
                v={"x":{"bits":bits,"signed":signed,"boolean":False,"floating":False,"type":"sample","id":"x"}}
                self.assertEqual(ktest(path,v)["x"]["value"],-1 if signed else 2**bits-1)

    def test_float_input_grid(self):
        p=self.model("double tick(float speed, double voltage, int flag){return flag ? speed : voltage;}")
        ids={v["name"]:v["id"] for v in p["variables"]}
        original=generate(self.d,p,"klee").read_bytes()
        p["budget"]={"klee_decimal_places":None}
        self.assertEqual(original,generate(self.d,p,"klee").read_bytes())
        exact_cbmc=generate(self.d,p,"cbmc").read_bytes()
        p["budget"]["klee_decimal_places"]=2
        self.assertEqual(set(precision_scope(p)["reduced_inputs"]),{ids["speed"],ids["voltage"]})
        driver=generate(self.d,p,"klee").read_text()
        self.assertIn("/ 100.0",driver)
        self.assertEqual(exact_cbmc,generate(self.d,p,"cbmc").read_bytes())
        for lo,hi,bounds in ((1.011,1.019,(102,101)),(-1.019,-1.011,(-101,-102)),
                             (1.01,1.02,(101,102)),(-0.01,0.01,(-1,1))):
            for bits in (32,64):
                self.assertEqual(grid_interval({"min":lo,"max":hi},2,bits),bounds)
        p["selection"][ids["speed"]]={"mode":"symbolic","min":1.01,"max":1.02}
        self.assertIn("_values[]",generate(self.d,p,"klee").read_text())
        p["selection"][ids["voltage"]]={"mode":"fixed","value":1.1234}
        self.assertNotIn(ids["voltage"],precision_scope(p)["reduced_inputs"])
        self.assertEqual(grid_value(-3,1,32),struct.unpack("<f",struct.pack("<f",-0.3))[0])

    def test_disabled_floating_inputs_and_state(self):
        self.source.write_text("typedef double real; static real bias = 3.5;"
                               "void boot(real initial){bias=initial;}"
                               "float step(float x, real y, int n){return (float)(x+y+bias+n);}", encoding="utf8")
        p = inspect(self.source, symbolic_floats=False)
        v = {item["name"]: item for item in p["variables"]}
        choices = p["selection"]
        self.assertFalse(p["blockers"])
        self.assertEqual(choices[v["initial"]["id"]], {"mode":"fixed","value":0.0})
        self.assertEqual(choices[v["bias"]["id"]], {"mode":"preserve"})
        self.assertEqual(choices[v["n"]["id"]], {"mode":"symbolic"})
        for name in ("x", "y"):
            self.assertEqual(choices[v[name]["id"]], {"mode":"fixed","value":0.0})
        validate(p)
        choices[v["initial"]["id"]]["value"] = 1.5
        for name in ("bias","x","y","initial"):
            self.assertNotIn("symbolic", v[name]["options"])
            original = choices[v[name]["id"]]
            choices[v[name]["id"]] = {"mode":"symbolic"}
            with self.assertRaisesRegex(ValueError, "Invalid selection"):
                validate(p)
            choices[v[name]["id"]] = original
        self.assertEqual(precision_scope(p)["reduced_inputs"], {})
        for backend, call in (("klee","klee_make_symbolic(&"), ("cbmc","__CPROVER_havoc_object(&")):
            body = generate(self.d, p, backend).read_text()
            self.assertEqual(body.count(call), 1)
            self.assertNotIn("bias =", body)
            self.assertIn("0x0.0p+0f;", body)
            self.assertIn("0x0.0p+0;", body)

    def test_formula_roundtrip(self):
        path=self.d/"check.smt2"
        decl="(declare-fun a () (_ BitVec 64))\n"
        raw=decl+"""(assert (let ((b ((_ extract 7 0) a))) (or (= ((_ sign_extend 56) b) a)
          (and (= (bvurem a (_ bv7 64)) (_ bv0 64)) (bvult (bvlshr a (_ bv2 64)) (_ bv255 64))))))
          (assert (not (= (bvsdiv a (_ bv3 64)) (_ bv18446744073709551615 64))))"""
        path.write_text(raw)
        pretty=formula(path)
        rebuilt=decl+"\n".join("(assert "+s+")" for s in pretty["assertions"])
        solver=z3.Solver()
        solver.add(z3.Xor(z3.And(*z3.parse_smt2_string(raw)),z3.And(*z3.parse_smt2_string(rebuilt))))
        self.assertEqual(solver.check(),z3.unsat)


if __name__=="__main__":
    unittest.main()
