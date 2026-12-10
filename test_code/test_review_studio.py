"""Regression tests for review publication, traceability and desktop navigation."""
import json
import os
import tempfile
import unittest
import sys
from pathlib import Path
from unittest.mock import patch
from review_studio import engine
from review_studio.agent import review_case, validate


class PresentationRegression(unittest.TestCase):
    @unittest.skipUnless(os.name=="nt","Windows console visibility")
    def test_background_child_and_grandchild_have_no_visible_console(self):
        from symbolic_reasoning.headless.backends import command, read
        probe=("import ctypes; k=ctypes.windll.kernel32; k.GetConsoleWindow.restype=ctypes.c_void_p; "
               "u=ctypes.windll.user32; u.IsWindowVisible.argtypes=[ctypes.c_void_p]; "
               "print(int(bool(u.IsWindowVisible(k.GetConsoleWindow()))))")
        script="import subprocess,sys; "+probe+"; subprocess.run([sys.executable,'-c',"+repr(probe)+"],check=True)"
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            result=command(folder,"console",[sys.executable,"-c",script],10)
            self.assertEqual(result["exit_code"],0,read(folder,result["stderr"]))
            self.assertEqual(read(folder,result["stdout"]).split(),["0","0"])

    def test_current_graph_has_reviewed_display_text_and_unknown_text_is_preserved(self):
        from knowledge_graph.v2.graph import build
        from knowledge_graph.v2.evidence_links import STEPS
        from review_studio import graph_text as zh
        g=build()
        self.assertFalse({e["type"] for edges in g.edges.values() for e in edges}-zh.RELATIONS.keys())
        for key,node in g.nodes.items():
            self.assertIn(node["kind"],zh.KINDS)
            if node["kind"] in {"ReviewCheck","Term","RecognitionPattern","RiskPattern","EvidenceType","Method","RepairPattern"}:
                self.assertNotEqual(zh.caption(key,g.nodes),node["name"],key)
            if node["kind"]=="ReviewCheck":
                self.assertNotEqual(zh.advice(key,node["text"]),node["text"],key)
        for key,body in STEPS.values():
            self.assertNotEqual(zh.advice(key,body),body,key)
        self.assertEqual(zh.advice("K4-HYS","Archived wording."),"Archived wording.")


class AgentProtocol(unittest.TestCase):
    def test_all_actions_and_atomic_report_publication(self):
        from review_studio.agent_tools import GraphQuery
        from symbolic_reasoning.headless import __main__ as runner
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            src,doc=folder/"alarm.c",folder/"alarm.txt"
            src.write_text("static _Bool latch; int alarm(int c){if(c >= 90) latch=1;return latch;}",encoding="ascii")
            doc.write_text("Alarm above 90.",encoding="ascii")
            case=engine.new_case(src,doc,engine.DEFAULTS,folder/"cases")
            def action(kind,**params):
                return dict(action=kind,reason="核对报警阈值的等号归属。",parameters=params,
                            gap=dict(question="等号是否提前报警？",expected_evidence="检查端点输入和输出。",stop_when="得出端点输出。"),
                            assessment="现有补充证据已用于核对端点。")
            findings=[dict(severity=severity,priority_reason="可到达的阈值偏差。",kind="functional_mismatch",
                           issue="报警边界",source_lines=[1],description_lines=[1],trigger="温度等于90",
                           effect="提前报警",suggested_change="改为严格大于",verification="检查相邻温度",
                           evidence_refs=[],knowledge_refs=[]) for severity in ("low","high")]
            good=dict(summary="报警比较存在阈值偏差。",actual_logic=[dict(behavior="温度达到90时返回真。",
                      source_lines=[1],basis="source",evidence_refs=[])],findings=findings,
                      requirements=[dict(status="contradicted",source_lines=[1],description_lines=[1],
                                         behavior="温度等于90时已经报警。",reason="比较包含等号。")],
                      open_questions=[],limitations=["单周期检查。"])
            responses=iter([action("read_detail",page="klee.1"),action("search_graph",query="MISRA rule 12.2"),
                            action("rerun_klee",changes={"step_calls":2}),action("rerun_klee",changes={"step_calls":2}),
                            action("finalize",report=good)])
            def respond(messages,key,timeout):
                if "候选与默认选择" in messages[-1]["content"]:
                    info=json.loads(messages[-1]["content"].split("候选与默认选择\n")[1])
                    self.assertEqual(info["selection_origin"],"tool_defaults")
                    choices=info["selection"]
                    for v in info["inputs"]:
                        if v["role"]=="persistent_state":
                            self.assertEqual(choices[v["id"]],{"mode":"preserve"})
                            choices[v["id"]]={"mode":"symbolic"}
                        else:choices[v["id"]]={"mode":"symbolic"}
                    reply=dict(selection=choices,observations=info["observations"],reason="选择温度和报警返回值。")
                else:reply=next(responses)
                return json.dumps(reply,ensure_ascii=False),"fixture",{}
            with patch.object(runner.backends,"cppcheck",return_value={"status":"completed"}) as cpp, \
                 patch.object(runner.backends,"cbmc",return_value={"status":"completed"}) as cbmc, \
                 patch.object(runner,"klee",return_value={"status":"partial","reason":"solver timeout"}) as klee:
                entries=dict(engine.toolchain.defaults(),deepseek_effort="high")
                def mock_api(base,route,key,timeout,payload):
                    self.assertEqual(payload["thinking"],{"type":"enabled"})
                    self.assertEqual(payload["reasoning_effort"],"high")
                    reply,model,_=respond(payload["messages"],key,timeout)
                    return {"model":model,"choices":[{"message":{"content":reply}}]}
                with patch.object(engine.toolchain,"model_request",side_effect=mock_api) as api:
                    dest=review_case(case,dict(action_limit=5,seconds=120,klee_decimal_places=0,klee_solver_seconds=20,max_tests=73,unwind=4),"fixture",model_entries=entries)
                self.assertEqual(api.call_count,6)
                trace=engine.read(dest/"trace.json")
                calls=[e for e in trace if e["action"] in ("请求模型选择符号输入与观测输出","等待模型决策")]
                self.assertEqual([e["parameters"] for e in calls],[{"思考模式":"开启","推理等级":"high"}]*6)
                timed=[e["action"] for e in trace if "elapsed_seconds" in e]
                self.assertEqual(timed.count("KLEE 符号执行"),2)
                self.assertEqual(timed.count("等待模型决策"),5)
                self.assertEqual(timed.count("请求模型选择符号输入与观测输出"),1)
                self.assertEqual(cpp.call_count,1);self.assertEqual(cbmc.call_count,1);self.assertEqual(klee.call_count,2)
                self.assertEqual([c.args[1]["budget"]["step_calls"] for c in klee.call_args_list],[1,2])
                first=klee.call_args_list[0].args[1]
                state=next(v["id"] for v in first["variables"] if v["role"]=="persistent_state")
                temp=next(v["id"] for v in first["variables"] if v["role"]=="entry_input")
                self.assertEqual(first["selection"][temp],{"mode":"symbolic"})
                self.assertEqual(first["budget"],dict(seconds_per_task=120,unwind=4,max_tests=73,klee_decimal_places=0,
                                                       klee_solver_seconds=20,symbolic_floats=True,step_calls=1))
                self.assertEqual(first["selection"][state],{"mode":"symbolic"})
                self.assertTrue(klee.call_args_list[0].args[1]["observations"])
                rerun=engine.read(dest/"action_03.json")
                self.assertEqual(rerun["tools"],dict(cppcheck="not_run",cbmc="not_run",klee="partial"))
                self.assertIn("r3.klee",rerun["catalog"]["page_counts"])
                self.assertEqual(engine.read(dest/"action_02.json")["status"],"matched")
                self.assertIn("r12-2",engine.read(dest/"action_02.json")["matches"])
                report=engine.read(dest/"review.json")
                self.assertEqual([r["cycles"] for r in report["tool_scope"]["klee_runs"]],[1,2])
                self.assertEqual(report["tool_scope"]["klee_runs"][0]["symbolic_entry_states"],[state])
                self.assertIn("按运行前态符号化的文件级变量　"+state,(dest/"review.md").read_text(encoding="utf8"))
                self.assertEqual(report["original_requirements"],doc.read_text())
                self.assertEqual([f["severity"] for f in report["findings"]],["high","low"])
                self.assertIn("## 代码实际逻辑",(dest/"review.md").read_text(encoding="utf8"))
                saved=(case/"latest_review.json").read_bytes()
                responses=iter([action("search_graph",query="hysteresis")])
                with self.assertRaisesRegex(ValueError,"预算"):
                    review_case(case,dict(action_limit=1),"fixture",transport=respond)
                self.assertEqual(saved,(case/"latest_review.json").read_bytes())
                waits=[]
                with self.assertRaises(TimeoutError):
                    review_case(case,dict(action_limit=1),"fixture",on_wait=waits.append,
                                transport=unittest.mock.Mock(side_effect=[("{}","fixture",{}),TimeoutError("服务超时")]))
                first,retry=[wait for wait in waits if wait]
                self.assertIsNone(waits[-1])
                aborted=engine.read(retry[0])
                self.assertEqual(aborted[-1]["action"],"审查中断")
                for path,index,_ in (first,retry):
                    self.assertEqual(path,retry[0])
                    self.assertIn("elapsed_seconds",aborted[index])

                manual=engine.read(case/engine.read(case/"case.json")["preflight"]["plan"])
                overruled=dict(reason="设置传感器范围",selection={**manual["selection"],temp:{"mode":"symbolic","max":90}},
                               observations=manual["observations"])
                replies=[dict(overruled,budget={"klee_decimal_places":0}),overruled,action("finalize",report=good)]
                dest=review_case(case,dict(action_limit=1),"fixture",model_entries=entries,
                                 transport=unittest.mock.Mock(side_effect=[(json.dumps(v),"fixture",{}) for v in replies]))
                applied=engine.read(dest/"selected_plan.json")
                self.assertEqual(applied["budget"],manual["budget"])
                self.assertEqual(applied["selection"],manual["selection"])
                self.assertIn("采用工具默认输入与观测输出",[e["action"] for e in engine.read(dest/"trace.json")])
                manual["selection"][temp]={"mode":"symbolic","max":150}
                manual["observations"]=[]
                engine.save_json(case/"input_plan.json",manual)
                responses=iter([action("finalize",report=good)])
                dest=review_case(case,dict(seconds=95,klee_decimal_places=0,action_limit=1),"fixture",transport=respond,model_entries=entries)
                applied=engine.read(dest/"selected_plan.json")
                self.assertEqual(applied["budget"]["seconds_per_task"],95)
                self.assertEqual(applied["budget"]["klee_decimal_places"],0)
                self.assertEqual(applied["selection"],manual["selection"])
                self.assertEqual(applied["observations"],[])
                self.assertEqual(len(list(dest.glob("request_*.json"))),1)
            queries=GraphQuery()
            self.assertEqual(queries.search("ZZUnknown987")["status"],"no_match")
            self.assertTrue(queries.search("ASIL-D")["method_ratings"])
            result=queries.search("boundary value analysis",asil="C")
            self.assertTrue(all(r["end"]=="ASIL-C" and r["passage_id"] in result["sources"] for r in result["method_ratings"]))
            self.assertIn("M09",{r["start"] for r in result["method_ratings"]})
    def test_invalid_coordinates_are_rejected(self):
        entry=dict(behavior="one",reason="observed",source_lines=[4],description_lines=[1],status="supported")
        with self.assertRaisesRegex(ValueError,"coordinates"):
            validate(dict(summary="summary",findings=[],requirements=[entry],limitations=[],open_questions=[]),(3,1),(set(),set()))

    def test_batch_review_of_existing_case_uses_saved_analysis_settings(self):
        from review_studio import batch
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            engine.save_json(root/"case.json",{"config":dict(engine.DEFAULTS,klee_decimal_places=0)})
            engine.save_json(root/"settings.json",{"workflow_version":2,"seconds":123,"klee_decimal_places":2})
            with patch.object(engine,"CASES",root), patch.object(sys,"argv",["batch","--case",str(root),"--review"]), \
                    patch.object(batch,"review_case",return_value=root) as run, patch("builtins.print"):
                batch.main()
                self.assertEqual(run.call_args.args[1],engine.analysis_settings())
                self.assertEqual(run.call_args.args[1]["klee_decimal_places"],2)

    def test_first_round_ranges_and_fixed_values_are_owned_by_configuration(self):
        from review_studio.agent_tools import inventory, selected
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            src=root/"control.c"
            src.write_text("int step(float speed, int sensor){return speed > 0 && sensor <= 250;}",encoding="ascii")
            archive,_=engine.execute(src,root/"prep",pause=True,symbolic_floats=False)
            plan=engine.read(archive/"plan.json")
            vars=inventory(plan,first_round=True)["inputs"]
            speed,sensor=(next(v["id"] for v in vars if "/"+name+"@" in v["id"]) for name in ("speed","sensor"))
            choices={key:{"mode":v["mode"]} for key,v in plan["selection"].items()}
            observed=plan["observations"]
            for key,invalid in ((sensor,{"mode":"symbolic","min":0,"max":250}),(sensor,{"mode":"fixed"}),
                                (speed,{"mode":"fixed","value":1}),(speed,{"mode":"symbolic"})):
                with self.subTest(key=key,invalid=invalid), self.assertRaisesRegex(ValueError,"首轮"):
                    selected(plan,{**choices,key:invalid},observed)
            self.assertEqual(selected(plan,choices,observed)["selection"],plan["selection"])
            bounds={"mode":"symbolic","min":0,"max":250}
            self.assertEqual(selected(plan,{sensor:bounds},observed,partial=True)["selection"][sensor],bounds)


class StudioNavigation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
        from PyQt6.QtWidgets import QApplication
        from review_studio.visuals import setup
        cls.app=QApplication.instance() or QApplication([]);setup(cls.app)
    def test_elapsed_cell_updates_without_new_events_and_stops_in_history(self):
        from review_studio.timeline import Timeline
        from review_studio import timeline
        with tempfile.TemporaryDirectory() as temp:
            case=Path(temp)
            review=case/"reviews"/"review01"
            review.mkdir(parents=True)
            waits=[]
            trace=engine.RunTrace(review/"trace.json",waits.append)
            trace.append("C11 编译检查",status="通过")
            with patch.object(engine,"monotonic",return_value=100.0):
                trace.append("等待模型决策",wait=True,status="进行中")
            widget=Timeline()
            with patch.object(timeline,"monotonic",return_value=101.0):
                widget.load(case,waits[-1])
            item=widget.grid.item(1,3)
            self.assertEqual(item.text(),"已等待 1 秒")
            widget.grid.selectRow(0)
            with patch.object(timeline,"monotonic",return_value=162.3):
                widget.load(case,waits[-1])
            self.assertIs(widget.grid.item(1,3),item)
            self.assertEqual(item.text(),"已等待 1 分 02 秒")
            self.assertEqual(widget.grid.currentRow(),0)
            with patch.object(engine,"monotonic",return_value=163.0):
                trace.append("收到模型响应",model="fixture")
            widget.load(case,waits[-1])
            self.assertEqual(widget.grid.item(1,3).text(),"用时 1 分 03 秒")
            local=engine.RunTrace(case/"local_trace.json",waits.append)
            with patch.object(engine,"monotonic",return_value=200.0):
                local.append("KLEE 符号执行",wait=True,status="开始")
            with patch.object(timeline,"monotonic",return_value=204.0):
                widget.load(case,waits[-1])
                widget.runs.setCurrentText("本地分析")
                self.assertEqual(widget.grid.item(0,3).text(),"已等待 4 秒")
                widget.runs.setCurrentText("review01")
            self.assertEqual(widget.grid.item(1,3).text(),"用时 1 分 03 秒")
            # A recorded start from a terminated process has no live timer.
            widget.load(case,None);widget.runs.setCurrentText("本地分析")
            self.assertEqual(widget.grid.item(0,3).text(),"开始")
            widget.close()
    def test_filter_source_back_and_graph_details(self):
        from review_studio.window import Window
        archive=engine.sample_archive()
        if not archive:self.skipTest("This checkout has no accepted example archive.")
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp)
            cfg=engine.DEFAULTS.copy();case=engine.new_case(engine.SAMPLE,engine.SPEC,cfg,base)
            engine.analyze(case,archive)
            w=Window();w.show();self.app.processEvents()
            self.assertIsNone(w.folder);w.open_case(case,2)
            self.assertGreater(w.evidence.grid.rowCount(),0)
            w.evidence.find.setText("misra-c2012-8.7");w.evidence.goto()
            self.assertEqual(w.source.line.value(),18);w.back();self.assertEqual(w.pages.currentIndex(),2)
            w.evidence.find.setText("unique-empty-filter");self.assertEqual(w.evidence.grid.rowCount(),0)
            self.assertFalse(w.evidence.jump.isEnabled())
            w.navigate(3);self.assertGreater(w.knowledge.path_table.rowCount(),0)
            card=w.knowledge.card
            self.assertNotIn(card["advice"],w.knowledge.detail.toPlainText())
            w.knowledge.original.setChecked(True)
            self.assertIn(card["advice"],w.knowledge.detail.toPlainText())
            self.assertEqual(w.knowledge.card["id"],card["id"])
            w.knowledge.edge_clicked(0,1);self.assertIn(w.knowledge.edges[0]["type"],w.knowledge.detail.toPlainText())
            w.go("D",4);self.assertEqual(w.doc.textCursor().blockNumber(),3);w.close()

    def test_partial_run_without_klee_statistics(self):
        from review_studio.panes import Evidence
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            engine.save_json(folder/"analysis.json",dict(klee_statistics=None,cbmc_tasks={}))
            pane=Evidence();pane.load(folder,{},dict(evidence=[],tools={"klee":{"status":"unavailable"}}))
            self.assertEqual(pane.path_metric.text(),"—")
            self.assertIn("不可用",pane.status.text())


if __name__=="__main__":
    unittest.main()
