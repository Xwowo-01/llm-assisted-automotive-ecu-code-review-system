"""Acceptance examples for the curated graph; labels are independent of the gates."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from .graph import HERE, build, export
from .recognize import Lexicon, source_foci
from .retrieve import batch, candidates, compact, document_foci, review

ROOT=HERE.parents[1]
COOL=ROOT/"test_code/kg_examples/BatteryCoolingControl.c"
DOC=COOL.with_name("BatteryCoolingControl_Description.txt")


class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g=build()
        cls.lex=Lexicon(cls.g)

    def src(self, code):
        notes=[]
        foci=source_foci(code.encode(),self.lex,notes)
        self.assertFalse(notes)
        return {k:rows for k,rows in candidates(self.g,foci,self.lex)[0].items()
                if any(r["status"]=="applicable" for r in rows)}

    def doc(self, text):
        foci=document_foci(text,self.lex)
        return candidates(self.g,foci,self.lex)[0]

    def test_cooling_only(self):
        ctx,a=review(self.g,self.lex,COOL)
        self.assertEqual(set(a["applicable"]),{"K4-HYS","K6-SCALE","K5-INVALID","K3-STATE","K3-START","K1-ASSERT"})
        rows=a["full_cards"]["K4-HYS"]["locations"][0]["anchors"]
        self.assertEqual({p["line"] for p in rows},{29,31,33,35})
        dependency=a["full_cards"]["K4-HYS"]["locations"][0]["dependencies"][0]
        self.assertEqual((dependency["term"],dependency["anchor"]["line"]),("history",45))
        self.assertTrue(all("related_requirements" not in loc and "method_ratings" not in loc
                            for c in ctx["checks"] for loc in c["locations"]))
        self.assertEqual(a["description"],None)
        self.assertFalse(a["run_id"])
        self.assertTrue(any(e["type"]=="CITES" and "MathWorks" in e["locator"] for e in a["knowledge_paths"]["K4-HYS"]))

    def test_document_adds_actual_endpoint_with_location(self):
        _,a=review(self.g,self.lex,COOL,DOC)
        found=a["full_cards"]["K4-HYS"]["locations"][0]["related_requirements"]
        self.assertEqual({r["line"] for r in found},{4,5})
        self.assertTrue(any("95.0" in r["quote"] and "100%" in r["quote"] for r in found))
        self.assertEqual(a["full_cards"]["K5-INVALID"]["locations"][0]["related_requirements"][0]["line"],3)

    def test_rename_preserves_structure_without_thermal_names(self):
        code=COOL.read_text(encoding="utf8")
        for old,new in (("coolant_temp_x10","u"),("previous_duty","p"),("fan_duty_pct","z"),
                        ("FAN_","LEVEL_"),("CoolingDuty","compute"),("BatteryCooling_","Mod_")):
            code=code.replace(old,new)
        self.assertIn("K4-HYS",self.src(code))
        self.assertNotIn("K6-SCALE",self.src(code))

    def test_direct_static_deadband_both_operand_orders(self):
        for first,second in (("x>=90","x<70"),("90<=x","70>x")):
            with self.subTest(first=first):
                code="int f(int x){static int s; if("+first+")s=1; else if("+second+")s=0;return s;}"
                self.assertIn("K4-HYS",self.src(code))

    def test_stateless_gate_and_unrelated_state_are_not_hysteresis(self):
        cases=[
         "int f(int x){if(x>9)return 3;if(x>6)return 1;return 0;}",
         "int f(int x,int on){if(x>9)return 3;if(on && x>6)return 3;return 0;}",
         "static int enabled; int f(int x){if(x>9)return 3;if(enabled && x>6)return 3;return 0;}",
         "int f(int x){static int s;if(x>9)s=1;else if(x<7)s=0;else s=0;return s;}",
         "int f(int x){static int s;if(x>9)s=1;else if(x<7)s=0; s++;return s;}",
         "int f(int x,int y){static int s;if(x>9)s=1;else if(y<7)s=0;return s;}",
         "int f(int x){static int s;if(x>5)s=1;else if(x<8)s=0;return s;}",
         "int f(int x){int s=1;if(x>9)s=1;else if(x<7)s=0;return s;}",
        ]
        for code in cases:
            with self.subTest(code=code):
                self.assertNotIn("K4-HYS",self.src(code))

    def test_no_join_across_functions_or_unrelated_actuators(self):
        self.assertNotIn("K6-REQUESTS",self.src("int a(int heat_request){return heat_request;} int b(int cool_request){return cool_request;}"))
        self.assertNotIn("K6-REQUESTS",self.src("int f(int heat_request,int cool_request){int a=heat_request; int b=cool_request;return a+b;}"))
        self.assertIn("K6-REQUESTS",self.src("int f(int heat_request,int cool_request){if(heat_request)return 1;else if(cool_request)return 2;return 0;}"))
        self.assertNotIn("K6-ROUTING",self.src("int f(int pump_cmd,int valve_cmd){return pump_cmd+valve_cmd;}"))
        self.assertIn("K6-ROUTING",self.src("int pump_cmd,valve_cmd; void f(void){pump_cmd=1;valve_cmd=0;}"))

    def test_words_in_comments_strings_prototypes_and_inactive_branches(self):
        code='''/* hysteresis; cooling request, heating request, ASIL D */
int precharge(void);
int f(void){
#if 0
 int precharge=1;
#endif
 const char *s="precharge; fan duty; lookup table";
 return s!=0;
}'''
        self.assertFalse(self.src(code))

    def test_language_types_shift_essential_width_are_distinct_checks(self):
        cases=[
        ("int f(unsigned x,int n){return x<<n;}",{"K1-SHIFT","K2-SHIFT"}),
        ("int f(int x,int y){return x*y;}",{"K1-PRODUCT"}),
        ("double f(double x,double y){return x*y;}",set()),
        ("int f(int n,int d){return n%d;}",{"K1-DIV"}),
        ("int f(int *a,int i){return a[i];}",{"K1-ARRAY"}),
        ("void f(void){int a[3]={1};(void)a[0];}",set()),
        ("int f(double x){return x<1.0;}",{"K1-FINITE","K4-BOUND"}),
        ("int f(volatile int *p){return *p;}",{"K1-VOLATILE"}),
        ("volatile int sample; int f(void){return sample;}",{"K1-VOLATILE"}),
        ("long strtol(const char*,char**,int);long f(const char *s){return strtol(s,0,10);}",{"K1-STRTO"}),
        ]
        for code,expected in cases:
            with self.subTest(code=code):
                actual=set(self.src(code))
                self.assertEqual(actual,expected)

    def test_decision_forms_and_unevaluated_expressions(self):
        for body in ("if(p<=q+5)return 1;return 0;", "return q+5>=p?1:0;",
                     "return !(p>q+5);", "int ok=p<=q+5;return ok;",
                     "int ok;ok=(q+5>=p);return ok;"):
            with self.subTest(body=body):
                self.assertIn("K4-BOUND", self.src("int f(int p,int q){"+body+"}"))
        for code in ("int f(int a,int b){return a-b;}", "int f(int *a,int *b){return a<b;}",
                     "int f(int x){return sizeof(x<5?1:2);}", "int f(void){return 3<5;}"):
            self.assertNotIn("K4-BOUND", self.src(code))

    def test_selected_values_refine_only_the_same_comparison(self):
        for body in ("return b<a?a:b;", "if(a>b){return a;}return b;"):
            checks=self.src("int f(int a,int b){"+body+"}")
            self.assertIn("K4-SELECT", checks)
            self.assertNotIn("K4-BOUND", checks)
        code="int f(int x){if(x>1)return 9;return x>11?11:x;}"
        hits=self.src(code)
        self.assertIn("K4-CLIP", hits)
        self.assertEqual([p["text"] for p in hits["K4-BOUND"][0]["anchors"]], ["x>1"])
        self.assertIn("K4-CLIP",self.src("int f(unsigned x){return x>31u?31:(int)x;}"))
        self.assertIn("K4-CLIP",self.src("int f(int x){if(12<x)x=12;return x;}"))
        self.assertNotIn("K4-CLIP",self.src("int f(int x){if(x>12)x=11;return x;}"))
        self.assertIn("K1-SAME-RESULT", self.src("int f(int v,int b){if(b)return v;return v;}"))
        for code in ("int f(int a,int b){return a>b?4:5;}", "int f(int a,int b){return a>b?a:0;}",
                     "int f(int b,volatile int *p){return b?*p:*p;}"):
            self.assertFalse({"K4-SELECT","K4-CLIP","K1-SAME-RESULT"} & set(self.src(code)))

    def test_storage_width_and_capture(self):
        self.assertIn("K1-NARROW",self.src("unsigned short f(long a){return (unsigned short)a;}"))
        for code in ("long f(short a){return (long)a;}", "int f(int a){return (unsigned)a;}",
                     "int f(void){return (unsigned char)7;}"):
            self.assertNotIn("K1-NARROW",self.src(code))
        code="static double v;void init(void){v=-2.5;} double f(int inhibit,double x){if(inhibit){}else v=x;return v;}"
        hits=self.src(code)
        self.assertIn("K3-START",hits)
        self.assertTrue(any("false branch" in p.get("detail","") for p in hits["K3-CAPTURE"][0]["anchors"]))
        self.assertNotIn("K3-CAPTURE",self.src("int f(int x,int en){int v=0;if(en)v=x;return v;}"))

    def test_counting_requires_the_same_object_and_applicable_arm(self):
        def src(body):
            return self.src("static int s,t;int f(int flag){"+body+" return s;}")
        self.assertIn("K3-QUALIFY",src("if(flag){if(17>s)++s;}else s=0;"))
        for body in ("if(s<17){}else ++s;if(flag)s=0;", "if(s<17||flag)++s;if(flag)s=0;",
                     "if(!(s<17))++s;if(flag)s=0;", "if(s<17)++s;if(flag)t=0;"):
            self.assertNotIn("K3-QUALIFY",src(body))

    def test_domain_procedures_require_matching_behavior(self):
        self.assertIn("K4-INTEGRATE",self.src("static long i;void integrator(int dx){i+=dx;}"))
        self.assertIn("K4-INTEGRATE",self.src("static int s;int integrator(int p,int d){return p+d;} void step(int u){s=integrator(s,u);}"))
        self.assertNotIn("K4-INTEGRATE",self.src("static int i;int integrator(void){return ++i;}"))
        self.assertNotIn("K4-INTEGRATE",self.src("static int s;void f(int dx,int integrator){(void)integrator;s+=dx;}"))
        self.assertIn("K6-PRECHARGE",self.src("static int mode;void precharge(void){switch(mode){case 1:mode=2;break;default:mode=1;}}"))
        self.assertNotIn("K6-PRECHARGE",self.src("static int s;int precharge(void){return s>7;}"))
        self.assertNotIn("K6-PRECHARGE",self.src("static int s;void f(int precharge){(void)precharge;if(s)s=0;else s=1;}"))
        self.assertIn("K5-AGE",self.src("int f(int frame_age,int deadline){return deadline>=frame_age;}"))
        self.assertIn("K6-GATEWAY",self.src("int gateway(int age,int deadline){return deadline>=age;}"))
        self.assertNotIn("K5-AGE",self.src("int f(int elapsed,int timeout){return elapsed>=timeout;}"))
        self.assertNotIn("K6-GATEWAY",self.src("int gateway(int frame_age,int timeout,int n){return frame_age+(n<timeout);}"))

    def test_effect_on_rhs_is_a_candidate(self):
        self.assertIn("K2-RHS",self.src("int update(void);int f(int flag){return flag && update();}"))
        self.assertNotIn("K2-RHS",self.src("int f(int flag,int x){return flag && x;}"))

    def test_compound_integer_operations_use_the_same_review_checks(self):
        for operator,expected in (("/=",{"K1-DIV"}),("%=",{"K1-DIV"}),("*=",{"K1-PRODUCT"}),
                                  ("<<=",{"K1-SHIFT","K2-SHIFT"}),(">>=",{"K1-SHIFT","K2-SHIFT"})):
            with self.subTest(operator=operator):
                self.assertEqual(set(self.src(f"int f(int x,int y){{x {operator} y;return x;}}")),expected)
        self.assertNotIn("K1-DIV",self.src("int f(int x,float y){x/=y;return x;}"))

    def test_only_active_includes_in_the_frozen_profile_affect_parsing(self):
        with tempfile.TemporaryDirectory() as directory:
            header=Path(directory)/"vendor.h"
            header.write_text("#define VALUE 1",encoding="ascii")
            prefix=f'#if 0\n#include "{header.as_posix()}"\n#endif\n'
            code='#define HEADER <stdint.h>\n#include HEADER\nint f(int16_t x){return x / 2;}'
            self.assertIn("K4-QUOTIENT",self.src(prefix+code))
            notes=[]
            found=source_foci((f'#include "{header.as_posix()}"\n'+code).encode(),self.lex,notes)
            self.assertFalse(found)
            self.assertTrue(notes)

    def test_directory_batch_reports_source_mode_errors_duplicates_and_no_hits(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            inputs=root/"src"
            (inputs/"bank").mkdir(parents=True)
            (inputs/"bank"/"unit.c").write_text("int f(int x){return x/2;}",encoding="ascii")
            (inputs/"unit.c").write_bytes((inputs/"bank"/"unit.c").read_bytes())
            (inputs/"empty.c").write_text("/* no definitions */",encoding="ascii")
            (inputs/"vendor.c").write_text('#include "vendor.h"\nint x;',encoding="ascii")
            (inputs/"坏输入.c").write_bytes(b"\xff")
            rows=batch(inputs,root/"report",12000)
            index=json.loads((root/"report"/"batch.json").read_text(encoding="utf8"))
            self.assertEqual(len({r["case_id"] for r in rows}),5)
            self.assertEqual(index["summary"]["retrieval_status"],dict(error=1,matched=2,no_match=2))
            self.assertEqual(index["summary"]["source_status"],dict(ast=2,no_function_definition=1,lexical_fallback=1))
            self.assertEqual(len(index["summary"]["identical_sources"]),1)
            self.assertEqual([r["source"] for r in rows if "error" in r],["坏输入.c"])
            with self.assertRaisesRegex(ValueError,"No C files"):
                batch(root/"report",root/"unused",12000)

    def test_gbk_comments_preserve_original_evidence_hash_and_source_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"unit.c"
            raw="// 温度信号\r\nint f(int x){ x/=2; return x; }".encode("gbk")
            path.write_bytes(raw)
            _,a=review(self.g,self.lex,path,source_encoding="gb18030")
            self.assertEqual(a["source_sha256"],hashlib.sha256(raw).hexdigest())
            self.assertEqual(a["source_status"],"ast")
            anchor=a["full_cards"]["K4-QUOTIENT"]["locations"][0]["anchors"][0]
            self.assertEqual((anchor["line"],anchor["text"]),(2,"x/=2"))

    def test_disabled_assert_and_unsupported_source(self):
        self.assertNotIn("K1-ASSERT",self.src("#define NDEBUG\n#include <assert.h>\nvoid f(int x){assert(x>0);}"))
        for code in ('#include "not-in-profile.h"\nint f(void){return 0;}', "int f(){return @;}"):
            with self.subTest(code=code):
                notes=[]; f=source_foci(code.encode(),self.lex,notes)
                self.assertFalse(f)
                self.assertTrue(notes)

    def test_grade_is_local_explicit_and_recommendation_keeps_source(self):
        text=("- [ASIL D] The controller shall suppress output within the fault response deadline.\n"
              "- [ASIL D] The fan shall demand 100% when the coolant signal is invalid.\n"
              "- The fan shall use hysteresis around the temperature thresholds.")
        with tempfile.TemporaryDirectory() as folder:
            doc=Path(folder)/"req.txt";doc.write_text(text,encoding="utf8")
            _,audit=review(self.g,self.lex,COOL,doc)
        self.assertNotIn("K7-DEADLINE",audit["applicable"])
        link=audit["full_cards"]["K5-INVALID"]["locations"][0]["related_requirements"][0]
        self.assertEqual(link["allocated_asil"],"D")
        self.assertTrue(any(r["source"]=="K7-0003/p010" for r in link["method_ratings"]))
        self.assertFalse(any("allocated_asil" in l for loc in audit["full_cards"]["K4-HYS"]["locations"]
                             for l in loc.get("related_requirements",[])))
        for txt in ("Assume [ASIL D] the controller shall use hysteresis.","If allocated ASIL C, the unit shall apply hysteresis.",
                    "[ASIL C] or [ASIL D] the controller shall use hysteresis.","The unit shall operate. ASIL D is unknown."):
            with self.subTest(txt=txt):
                self.assertNotIn("K7-ALLOC",self.doc(txt))

    def test_document_coincidence_and_excluded_topics(self):
        self.assertIn("K6-REQUESTS",self.doc("Heating request and cooling request shall follow the defined priority."))
        self.assertNotIn("K6-REQUESTS",self.doc("Heating request and cooling request belong to different controllers."))
        self.assertNotIn("K6-ROUTING",self.doc("Pump command and valve command are out of scope."))

    def test_budget_exact_and_audit_survives(self):
        ctx,a=review(self.g,self.lex,COOL,DOC,budget=2400)
        self.assertEqual(a["context_bytes"],len(compact(ctx).encode("utf8")))
        self.assertLessEqual(a["context_bytes"],2400)
        kept={c["id"] for c in ctx["checks"]}
        self.assertTrue(kept)
        self.assertEqual(kept|set(a["omitted_by_budget"]),set(a["full_cards"]))
        for c in ctx["checks"]:
            self.assertEqual(c["advice"],self.g.nodes[c["id"]]["text"])

    def test_corrupt_unrelated_run_excluded(self):
        with tempfile.TemporaryDirectory() as folder:
            run=Path(folder)
            (run/"evidence.json").write_text(json.dumps({"schema":"c-review-evidence/1","source_sha256":"bad",
                "evidence":[{"tool":"klee","kind":"test","artifact":"any.ktest"}]}),encoding="utf8")
            _,a=review(self.g,self.lex,COOL,run=run)
            self.assertFalse(any(k.startswith("K8-") for k in a["applicable"]))
            self.assertTrue(any("hash" in n for n in a["notes"]))

    def test_exact_rule_and_tool_mode_in_valid_run(self):
        with tempfile.TemporaryDirectory() as folder:
            run=Path(folder)
            evidence={"schema":"c-review-evidence/1","run_id":"test","source_sha256":hashlib.sha256(COOL.read_bytes()).hexdigest(),
              "evidence":[dict(id="D",tool="cppcheck",kind="misra",rule="misra-c2012-12.2",source_line=29),
                          dict(id="H",tool="cppcheck",kind="misra",rule="misra-c2012-13.5",source_line=None),
                          dict(id="G",tool="cbmc",kind="coverage",outcome="failed",source_line=46,goal_origin="source")]}
            (run/"evidence.json").write_text(json.dumps(evidence),encoding="utf8")
            ctx,a=review(self.g,self.lex,COOL,run=run)
            self.assertEqual({r["knowledge"] for r in ctx["tool_supplements"]},{"K2-SHIFT","K8-GOALS"})
            self.assertEqual({s["action"] for s in a["tool_review"]["suggestions"]},{"K2-SHIFT","coverage"})
            self.assertFalse(any(l["channel"]=="run" for c in ctx["checks"] for l in c["locations"]))

    def test_document_probes_across_disciplines(self):
        # Expected topics selected directly from the review question.
        probes=[
            ("The state of health output shall equal the normalized usable capacity.","K6-HEALTH","K6-SOC"),
            ("The state of charge shall increase with negative battery current.","K6-SOC","K6-HEALTH"),
            ("The wiper shall remain active until the park switch confirms arrival.","K6-PARK","K6-CONTACT"),
            ("The E2E receiver shall reject repeated frames.","K7-E2E","K6-GATEWAY"),
            ("The lookup table shall clamp values outside the first and last breakpoint.","K4-KNOT","K4-INTERP"),
            ("Integral term updates shall reflect actuator saturation.","K4-WINDUP","K4-RAMP"),
            ("A fault latch shall permit one retry after acknowledgement.","K5-RETRY","K6-PRECHARGE"),
            ("The invalid insulation resistance estimate shall suppress permission.","K6-ISOLATION","K6-INTERLOCK"),
            ("The torque request shall respect the shaft speed envelope.","K6-ENVELOPE","K6-BRAKE"),
            ("Fault debounce shall delay qualification by two reports.","K5-DEBOUNCE","K5-STUCK"),
            ("The debounce counter shall qualify a button after two reports.","K3-QUALIFY","K5-DEBOUNCE"),
            ("The repaired behavior shall be verified using the original oracle.","K8-REGRESSION","K8-PROPERTY")]
        for txt,expected,absent in probes:
            with self.subTest(txt=txt):
                found=self.doc(txt)
                self.assertIn(expected,found)
                self.assertNotIn(absent,found)

    def test_stuck_monitor_needs_same_signal_history(self):
        good="static int last,stuck_counter; int f(int x){if(last==x)stuck_counter++;last=x;return stuck_counter;}"
        multiple="static int stuck_counter; int f(int a,int b){if(a && b)stuck_counter++;return stuck_counter;}"
        self.assertIn("K5-STUCK",self.src(good))
        self.assertNotIn("K5-STUCK",self.src(multiple))

    def test_unparsed_identifier_leads_never_satisfy_structure(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/"controller.c"
            p.write_text('#include "platform.h"\nvoid DCFastCharge_Run(void){}\n'
                         '#if 0\nint precharge;\n#endif\n/* switch; hysteresis */',encoding="utf8")
            ctx,a=review(self.g,self.lex,p)
            self.assertEqual(a["applicable"],[])
            self.assertEqual(a["lexical_candidates"],["K6-DCROLE"])
            self.assertEqual(ctx["checks"],[])
            self.assertIn("Identifier-only",a["full_cards"]["K6-DCROLE"]["locations"][0]["qualification"])

    def test_only_unresolved_numeric_questions_enter_context(self):
        cases=[
            ("int f(short a){return a*9;}",set(),{"K1-PRODUCT"}),
            ("int f(int a){return a*9;}",{"K1-PRODUCT"},set()),
            ("static int value(unsigned char x){return x;} int f(unsigned char a){int b=value(a);return (b/2)*100;}",set(),{"K1-PRODUCT"}),
            ("static int value(int x){return x;} int f(int a){int b=value(a);return b*100;}",{"K1-PRODUCT"},set()),
            ("int f(unsigned i){static const int t[2]={1,9}; return t[i]*9;}",{"K1-ARRAY"},{"K1-PRODUCT"}),
            ("int f(int a){return a/1;}",set(),{"K4-QUOTIENT","K1-DIV"}),
            ("int f(int a){return a/-1;}",{"K1-DIV"},{"K4-QUOTIENT"}),
            ("int f(int a){return a%7;}",{"K1-REMAINDER"},{"K1-DIV"}),
            ("int f(unsigned char a){return ((unsigned)a)<<5;}",set(),{"K1-SHIFT","K2-SHIFT"}),
            ("int f(int a){return 1u<<8;}",{"K2-SHIFT"},set()),
            ("int f(unsigned i){int t[8]={0};return t[i%5u];}",{"K4-INDEX-DOMAIN"},{"K1-ARRAY","K1-DIV"}),
            ("int f(unsigned i,int *p){return p[i%5u];}",{"K1-ARRAY"},{"K4-INDEX-DOMAIN"}),
            ("int f(short a){double x=a*0.125;return x<8.5;}",{"K4-BOUND"},{"K1-FINITE"}),
            ("int f(double a){double x=a*0.125;return x<8.5;}",{"K1-FINITE"},set()),
            ("void change(double*);int f(short a){double x=a;change(&x);return x<8.5;}",{"K1-FINITE"},set()),
            ("int f(int a,int b){double x=(double)a/b;return x<2;}",{"K1-FINITE"},set()),
        ]
        for code, present, absent in cases:
            with self.subTest(code=code):
                found=set(self.src(code))
                self.assertTrue(present<=found)
                self.assertFalse(absent & found)

    def test_topic_only_leads_are_available_to_auditors(self):
        self.assertIn("K6-INTERLOCK",self.src("int f(int hvil){if(!hvil)return 0;return 1;}"))
        self.assertNotIn("K6-INTERLOCK",self.src("int f(int hvil,int en){(void)hvil;if(en)return 0;return 1;}"))
        self.assertIn("K6-GEAR",self.src("int f(int gear_req){switch(gear_req){case 1:return 3;default:return 0;}}"))
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/"sample.c"
            p.write_text("int gear_request(int v){return v;}",encoding="ascii")
            ctx,a=review(self.g,self.lex,p)
            self.assertFalse(ctx["checks"])
            self.assertIn("K6-GEAR",a["lexical_candidates"])
            p.write_text("int f(int relative_distance,int relative_speed){int a=relative_distance+1;return relative_speed+a;}",encoding="ascii")
            ctx,a=review(self.g,self.lex,p)
            self.assertNotIn("K6-FOLLOW",[c["id"] for c in ctx["checks"]])

    def test_domains_provenance_and_reproducible_export(self):
        self.assertEqual({n["domain"] for n in self.g.nodes.values() if n["kind"]=="ReviewCheck"},{f"K{i}" for i in range(1,9)})
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(export(self.g,Path(folder)),export(build(),Path(folder)))
            manifest=json.loads((Path(folder)/"manifest.json").read_text(encoding="utf8"))
            for name,val in manifest["sha256"].items():
                self.assertEqual(hashlib.sha256((Path(folder)/name).read_bytes()).hexdigest(),val)
        for n in self.g.nodes.values():
            if n["kind"]=="SourceUnit" and n.get("role")=="passage":
                self.assertTrue(n["path"] and int(n["line_end"])>=int(n["line_start"])>=1)

    def test_batch_isolates_bad_cases_and_measures_serialized_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); source=root/"src.c";source.write_text("int f(int n){return n<<1;}",encoding="utf8")
            manifest=root/"cases.jsonl"
            manifest.write_text('{"case_id":"bad","source":"src.c","query":"hand selected"}\n'
                                '{"case_id":"ok","source":"src.c"}\n{"case_id":"OK","source":"src.c"}',encoding="utf8")
            results=batch(manifest,root/"out",3000)
            self.assertEqual(["error" in row for row in results],[True,False,True])
            audit=json.loads((root/"out/002_ok/audit.json").read_text(encoding="utf8"))
            self.assertEqual((root/"out/002_ok/review_context.json").stat().st_size,audit["context_bytes"])


if __name__=="__main__":
    unittest.main()

