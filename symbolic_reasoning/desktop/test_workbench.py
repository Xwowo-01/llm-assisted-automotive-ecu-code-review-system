"""Exercise the actual Qt actions and CLI subprocesses, including WSL KLEE."""
import os
from pathlib import Path
import tempfile
import time
import unittest

from PyQt6.QtCore import QEventLoop, QTimer, Qt
from PyQt6.QtGui import QFontDatabase
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QTableWidget

from .ui import ROOT, STYLE, read_json
from .window import Workbench


class WorkbenchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])
        if not QFontDatabase.families():
            fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
            for name in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "consola.ttf"):
                QFontDatabase.addApplicationFont(str(fonts / name))
        cls.app.setStyle("Fusion")
        cls.app.setStyleSheet(STYLE)

    def setUp(self):
        parent = ROOT / "results/gui_validation"
        parent.mkdir(parents=True, exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.w = Workbench(self.base)
        self.addCleanup(self.w.close)
        self.w.show()
        self.errors = []
        self.w.error = self.errors.append

    def run_action(self):
        self.w.primary.click()
        self.assertIsNotNone(self.w.process, self.errors)
        until = time.monotonic() + 240
        while self.w.process is not None and time.monotonic() < until:
            self.app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
            QTest.qWait(40)
        self.assertIsNone(self.w.process, "analysis did not finish")
        self.assertEqual(self.errors, [])
        return self.w.folder

    def check_results(self):
        w = self.w
        self.assertEqual(w.stack.currentIndex(), 2)
        data = read_json(w.folder / "analysis.json")
        self.assertEqual(data["tools"], dict.fromkeys(("klee", "cbmc", "cppcheck"), "completed"),
                         (data["tools"], read_json(w.folder / "evidence.json")["tools"]["klee"].get("reason")))
        page = w.results
        page.language.setCurrentIndex(0)
        self.assertEqual(page.tabs.tabText(0), "工具报告总览")
        self.assertEqual(page.tabs.currentIndex(), 0)
        tabs = page.overview
        self.assertFalse(w.results.findChildren(QTableWidget))
        self.assertIn("符号化变量", tabs.currentWidget().toPlainText())
        self.assertNotIn("完成路径", tabs.currentWidget().toPlainText())
        self.assertNotIn("source_coverage", data)
        self.assertFalse(list(w.folder.glob("*replay*")))
        for task in ("statements", "branches", "coverage", "properties"):
            self.assertEqual(data["cbmc_tasks"][task]["status"], "completed")
        for label in ("CBMC · 有界验证", "可执行语句", "分支结果", "MC/DC 目标"):
            self.assertIn(label, tabs.currentWidget().toPlainText())
        page.language.setCurrentIndex(1)
        self.assertIn("Symbolic inputs", tabs.currentWidget().toPlainText())
        self.assertNotIn("Completed paths:", tabs.currentWidget().toPlainText())
        self.assertIn("CBMC · Bounded verification", tabs.currentWidget().toPlainText())
        self.assertTrue((w.folder / "trace.csv").is_file())

    def test_stop_and_close_controls(self):
        for close_window in (False, True):
            with self.subTest(close_window=close_window):
                w = self.w
                w.show()
                w.use_source(ROOT / "CodePack1/ACC_FollowingControl.c")
                w.primary.click()
                self.assertTrue(w.stop_analysis.isVisible())
                if close_window:
                    def choose_stop():
                        dialog = self.app.activeModalWidget()
                        next(b for b in dialog.buttons() if b.text() == "停止并退出").click()
                    QTimer.singleShot(0, choose_stop)
                    w.close()
                else:
                    w.stop_analysis.click()
                deadline = time.monotonic() + 10
                while w.process is not None and time.monotonic() < deadline:
                    QTest.qWait(20)
                self.assertIsNone(w.process)
                self.assertEqual(self.errors, [])
                self.assertTrue((w.running_folder / "stopped.json").is_file())
                self.assertTrue((w.running_folder / "source.c").is_file())
                self.assertIn("已停止", w.recent.item(0).text())
                self.assertEqual(w.isVisible(), not close_window)

    def test_direct(self):
        w = self.w
        w.resize(960, 600)
        w.use_source(ROOT / "CodePack1/HillStartAssist.c")
        self.run_action()
        self.check_results()
        w.nav[0].click()
        source = w.home
        self.assertEqual(source.files.count(), 3)
        for i in range(source.files.count()):
            source.files.setCurrentIndex(i)
            self.assertEqual(source.files.currentData().parent, w.folder)
            self.assertIn(source.files.currentData().read_text(encoding="utf-8-sig").splitlines()[0],
                          source.view.toPlainText().splitlines()[0])
        w.nav[1].click()
        self.assertTrue(w.review.readonly)
        target = w.review.visible_vars[w.review.grid.currentRow()]
        w.review.locate.click()
        self.assertEqual(source.view.textCursor().blockNumber() + 1, target["line"])
        self.assertIn(target["name"], source.view.textCursor().selectedText())
        w.toggle_panel.click()
        self.assertTrue(w.panel.isHidden())
        w.toggle_panel.click()
        self.assertTrue(w.panel.isVisible())
        self.assertEqual(w.recorded_values["klee_decimal_places"].text(), "1")
        w.new_from_run.click()
        self.assertFalse(w.folder)
        self.assertEqual(source.files.count(), 1)
        self.assertFalse(w.nav[1].isEnabled())
        self.assertTrue(w.settings["unwind"].isVisible())

    def test_periodic_call_setting_and_float_bindings(self):
        w = self.w
        src = self.base / "periodic.c"
        src.write_text("static int phase; void reset(void){phase=0;}\n"
                       "int step(float value){ if(value<0.0f) ++phase; return phase; }", encoding="ascii")
        w.use_source(src)
        self.assertEqual(w.settings["step_calls"].value(), 1)
        w.settings["step_calls"].setValue(2)
        w.settings["klee_decimal_places"].setValue(0)
        folder = self.run_action()
        klee = read_json(folder / "evidence.json")["tools"]["klee"]
        self.assertEqual(w.recorded_values["step_calls"].text(), "2")
        bound = next(iter(klee["input_precision"]["reduced_inputs"].values()))
        self.assertEqual(len(bound["index_symbols"]), 2)
        for sample in klee["samples"]:
            self.assertEqual(set(sample["inputs"]), set(bound["index_symbols"]))
            self.assertEqual({v["cycle"] for v in sample["inputs"].values()}, {1, 2})
            count = 0
            for cycle in (1, 2):
                x = next(v for v in sample["inputs"].values() if v["cycle"] == cycle)
                count += int(float.fromhex(x["value"]) < 0)
                values = [o["value"] for o in sample["model_outputs"] if o["cycle"] == cycle]
                self.assertEqual(values, [count, count])
        self.assertEqual(klee["statistics"]["completed paths"], 4)

    def test_main_observation_review_and_bilingual_reports(self):
        w = self.w
        src = self.base / "observed.c"
        src.write_text("static int input = 4; static int state;\n"
                       "int main(void) { state = input + 2; return state - 1; }", encoding="ascii")
        w.use_source(src)
        w.review_first.setChecked(True)
        self.run_action()
        page = w.review
        page.model_tabs.setCurrentIndex(1)
        items = {page.obs_list.item(i).text().split()[0]:page.obs_list.item(i) for i in range(page.obs_list.count())}
        self.assertEqual({k for k,v in items.items() if v.checkState()==Qt.CheckState.Checked}, {"main","state"})
        items["input"].setCheckState(Qt.CheckState.Checked)
        page.obs_reset.click()
        self.assertEqual(len(page.selected_observations()), 2)
        items = {page.obs_list.item(i).text().split()[0]:page.obs_list.item(i) for i in range(page.obs_list.count())}
        items["state"].setCheckState(Qt.CheckState.Unchecked)
        items["input"].setCheckState(Qt.CheckState.Checked)
        folder = self.run_action()
        sample, = read_json(folder / "evidence.json")["tools"]["klee"]["samples"]
        self.assertEqual({o["name"]:o["value"] for o in sample["model_outputs"]}, {"main":5,"input":4})
        self.assertFalse(list(folder.glob("*replay*")))
        self.assertIn("main 返回值 = 5", (folder/"report_zh.md").read_text(encoding="utf8"))
        self.assertIn("main return = 5", (folder/"report.md").read_text(encoding="utf8"))

    def test_decimal_precision_controls_and_run(self):
        self.assertTrue(self.w.float_switch.isChecked())
        self.assertEqual(self.w.settings["klee_decimal_places"].value(), 1)
        self.assertEqual(self.w.settings["klee_solver_seconds"].value(), 5)
        self.w.settings["klee_solver_seconds"].setValue(20)
        self.w.settings["klee_decimal_places"].setValue(2)
        self.assertEqual(self.w.budget["klee_decimal_places"], 2)
        self.assertIn("0.01", self.w.domain.text())
        self.assertNotIn("范围", self.w.domain.text())
        src = self.base / "decimal.c"
        src.write_text("double tick(double x){return x+0.02;}", encoding="utf8")
        self.w.use_source(src)
        self.w.review_first.setChecked(True)
        self.run_action()
        self.w.review.low.setText("1.21")
        self.w.review.high.setText("1.23")
        folder = self.run_action()
        self.check_results()
        k = read_json(folder / "evidence.json")["tools"]["klee"]
        budget = read_json(folder / "plan.json")["budget"]
        self.assertEqual((budget["seconds_per_task"], budget["klee_solver_seconds"]), (45, 20))
        self.assertEqual(self.w.recorded_values["klee_solver_seconds"].text(), "20")
        run = next(item for item in k["runs"] if item["stdout"] == "klee.out")
        self.assertIn("--max-solver-time=20s", run["command"])
        self.assertIn("--max-time=45s", run["command"])
        self.assertEqual(k["input_precision"]["decimal_places"], 2)
        self.assertIn("2 位小数", self.w.results.overview.widget(0).toPlainText())
        for sample in k["samples"]:
            cell = next(iter(sample["inputs"].values()))
            self.assertIn(cell["grid_index"], (121, 122, 123))
            self.assertEqual(float.fromhex(cell["value"]), cell["grid_index"] / 100)
            self.assertEqual(cell["grid_index"], int.from_bytes(bytes.fromhex(cell["binding_hex"]), "little", signed=True))
            self.assertNotIn("source_replay", sample)

    def test_float_switch_review_resume_and_reuse(self):
        w = self.w
        src = self.base / "mixed.c"
        src.write_text("float step(float x,double offset,_Bool enabled){return enabled ? x+(float)offset : x;}",
                       encoding="utf8")
        w.use_source(src)
        w.settings["klee_decimal_places"].setValue(3)
        w.float_switch.setChecked(False)
        self.assertFalse(w.settings["klee_decimal_places"].isEnabled())
        w.review_first.setChecked(True)
        self.run_action()
        w.review.search.setText("/offset@")
        self.assertEqual(w.review.mode.count(), 1)
        w.review.fixed.setText("2.5")
        folder = self.run_action()
        self.check_results()
        self.assertFalse(w.float_switch.isChecked())
        self.assertEqual(w.recorded_values["klee_decimal_places"].text(), "不适用")
        self.assertNotIn("step.offset = 2.5", w.results.overview.widget(0).toPlainText())
        self.assertIn("symbolization is off", w.results.overview.widget(1).toPlainText())
        klee = read_json(folder / "evidence.json")["tools"]["klee"]
        self.assertIsNone(klee["input_precision"]["decimal_places"])
        self.assertTrue(klee["samples"])
        for sample in klee["samples"]:
            self.assertEqual([cell["type"] for cell in sample["inputs"].values()], ["_Bool"])
        w.new_from_run.click()
        self.assertFalse(w.float_switch.isChecked())
        w.float_switch.setChecked(True)
        self.assertTrue(w.settings["klee_decimal_places"].isEnabled())

    def test_init_checkpoint(self):
        w = self.w
        w.use_source(ROOT / "CodePack1/BatterySohEstimator.c")
        w.review_first.setChecked(True)
        self.assertEqual(w.primary.text(), "准备复核")
        original = self.run_action()
        before = (original / "plan.json").read_bytes()
        self.assertEqual(w.stack.currentIndex(), 1)
        self.assertIn("initial_resistance_mohm", w.review.current)
        self.assertEqual(w.review.mode.currentData(), "symbolic")
        self.assertFalse(w.review.issue.isVisible())
        w.review.mode.setCurrentIndex(w.review.mode.findData("fixed"))
        w.primary.click()
        self.assertIsNone(w.process)
        self.assertEqual(len(self.errors), 1)
        self.errors.clear()
        w.review.fixed.setText("100")
        w.review.search.setText("current_tick")
        w.review.high.setText("1000")
        w.review.search.clear()
        self.run_action()
        self.check_results()
        self.assertEqual(before, (original / "plan.json").read_bytes())
        choices = read_json(w.folder / "analysis.json")["input_model"]
        self.assertEqual(next(v for k,v in choices.items() if "/initial_resistance_mohm@" in k), {"mode":"fixed","value":100})
        self.assertEqual(next(v for k,v in choices.items() if "/current_tick_ms@" in k and v.get("max")),
                         {"mode":"symbolic","max":1000})

    def test_prepare_while_browsing_other_input(self):
        w = self.w
        first = ROOT / "CodePack1/HillStartAssist.c"
        second = ROOT / "CodePack1/BatterySohEstimator.c"
        w.use_source(first)
        w.review_first.setChecked(True)
        w.primary.click()
        self.assertIsNotNone(w.process)
        self.assertFalse(w.primary.isEnabled())
        self.assertTrue(w.home.view.isEnabled() and w.recent.isEnabled())
        w.use_source(second)
        w.settings["max_tests"].setValue(23)
        self.assertIn(first.name, w.message.text())
        end = time.monotonic() + 30
        while w.process is not None and time.monotonic() < end:
            QTest.qWait(20)
        self.assertEqual(self.errors, [])
        self.assertIsNone(w.process)
        self.assertEqual(w.source, second)
        self.assertTrue(w.primary.isEnabled())
        plans = list(self.base.glob("*/plan.json"))
        self.assertEqual(len(plans), 1)
        self.assertEqual(read_json(plans[0])["budget"]["max_tests"], 48)
        self.assertEqual(w.budget["max_tests"], 23)

    def test_ambiguous_checkpoint(self):
        w = self.w
        src = self.base / "roles.c"
        src.write_text("int q; void one(int n){q=n;} void two(int x){q=x;}", encoding="utf8")
        w.use_source(src)
        self.run_action()
        self.assertTrue(w.has_results and w.has_plan)
        self.assertTrue(w.review.needs_pair)
        w.primary.click()
        self.assertEqual(len(self.errors), 1)
        self.errors.clear()
        w.review.pairs.setCurrentIndex(1)
        self.run_action()
        self.assertFalse(w.review.needs_pair)
        self.check_results()

    def test_unsupported(self):
        w = self.w
        w.use_source(ROOT / "CodePack1/DCFastChargeHandshake.c")
        self.run_action()
        self.assertEqual(w.status, "unsupported")
        self.assertIn("无路径数据", w.results.overview.widget(0).toPlainText())
        w.results.tabs.setCurrentIndex(1)
        self.assertTrue(w.results.sample_bar.isHidden())
        self.assertIn("没有 KLEE 测试用例", w.results.sample_views.widget(0).toPlainText())
        self.assertTrue(read_json(w.folder / "analysis.json")["blockers"])
        self.assertFalse(w.has_plan)

    def test_all_witnesses_and_partial_constraints(self):
        import hashlib
        import json
        from PyQt6.QtWidgets import QPlainTextEdit

        folder = self.base
        directory = folder / "klee-out"
        directory.mkdir()
        (folder / "analysis.json").write_text('{"status":"completed"}', encoding="utf8")
        name = "klee-out/test000003.smt2"
        script = ("(declare-fun speed () (Array (_ BitVec 32) (_ BitVec 8)))\n"
                  "(assert (and (bvult (select speed #x00000000) #x0a) "
                  "(= (bvmul (select speed #x00000000) (select speed #x00000000)) #x04)))\n(check-sat)")
        (folder / name).write_text(script, encoding="utf8")
        digest = hashlib.sha256((folder / name).read_bytes()).hexdigest()
        sample = {"test":"test000003", "constraint":name,
                  "inputs":{"speed":{"variable_id":"m/x","value":2}}}
        samples = [{"test":"test000001","replay":{"status":"executed"}},
                   {"test":"test000002","replay":{"status":"executed"}}, sample]
        tools = {tool: {"status":"completed"} for tool in ("klee","cppcheck","cbmc")}
        tools["klee"]["samples"] = samples
        (folder / "evidence.json").write_text(json.dumps({"evidence":[], "tools":tools,
                                                          "artifacts_sha256":{name:digest}}), encoding="utf8")
        page = self.w.results
        page.load(folder, {"original_path":"sample.c","variables":[{"id":"m/x","name":"x","bits":8,
                   "floating":False,"boolean":False,"signed":False}]})
        self.assertEqual(page.picker.count(), 3)
        original_overview = page.overview.widget(0).toPlainText()
        self.assertNotIn("test000001", original_overview)
        self.assertFalse(page.sample_bar.isVisibleTo(page))
        page.tabs.setCurrentIndex(1)
        self.assertTrue(page.sample_bar.isVisibleTo(page))
        self.assertFalse(page.previous.isEnabled())
        page.next.click()
        page.next.click()
        until = time.monotonic() + 8
        while "x < 10" not in page.sample_views.widget(0).toPlainText() and time.monotonic() < until:
            QTest.qWait(20)
        self.assertFalse(page.next.isEnabled())
        self.assertEqual(page.position.text(), "3 / 3")
        for i, text in enumerate(("路径约束", "Path constraints")):
            page.language.setCurrentIndex(i)
            actual = page.sample_views.currentWidget().toPlainText()
            self.assertIn(text, actual)
            self.assertIn("x < 10", actual)
            self.assertNotIn("x == 2", actual)
            self.assertIn("(x * x) == 4", actual)
            self.assertNotIn("另有" if i == 0 else "additional low-level", actual)
        shown = []
        def inspect_dialog():
            dialog = self.app.activeModalWidget()
            shown.append(dialog.findChild(QPlainTextEdit).toPlainText())
            dialog.accept()
        QTimer.singleShot(0, inspect_dialog)
        page.open_smt.click()
        self.assertEqual(shown, [script])
        self.assertEqual(page.overview.widget(0).toPlainText(), original_overview)
        (folder / name).write_text("(assert false)", encoding="utf8")
        page.select_sample()
        self.assertFalse(page.open_smt.isEnabled())
        self.assertIn("archived hash", page.sample_views.currentWidget().toPlainText())


if __name__ == "__main__":
    unittest.main()
