import json
import os
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from review_studio import engine, toolchain
from review_studio.agent import complete
from review_studio.tool_checks import check
from symbolic_reasoning.headless.storage import project_temp


class LocalToolTests(unittest.TestCase):
    def test_compilation_controls_case_creation(self):
        with tempfile.TemporaryDirectory(dir=project_temp()) as tmp:
            root = Path(tmp)
            src, doc = root/"control.c", root/"brief.txt"
            doc.write_text("Temperature control",encoding="utf8")
            cases = root/"cases"
            with patch.object(toolchain,"SETTINGS",root/"tools.json"):
                src.write_text("int control(void){return ; = }",encoding="utf8")
                with self.assertRaisesRegex(ValueError,r"(?s)C11.*control.c:1:"):
                    engine.new_case(src,doc,engine.DEFAULTS,cases)
                self.assertFalse(cases.exists())
                src.write_text('#include <string.h>\nint control(void){int unused;return (int)strlen("ok");}', encoding="utf8")
                case = engine.new_case(src,doc,engine.DEFAULTS,cases)
                evidence = engine.read(case/"case.json")["compile_check"]
                self.assertGreater(evidence["warnings"],0)
                self.assertIn("unused",evidence["diagnostics"])
                cfg=toolchain.defaults(); cfg["compiler"]=str(root/"missing.exe")
                with patch.object(toolchain,"defaults",return_value=cfg), self.assertRaisesRegex(ValueError,"找不到 C11"):
                    engine.new_case(src,doc,engine.DEFAULTS,cases)
                self.assertEqual(list(cases.iterdir()),[case])

    def test_local_selection_uses_only_its_own_endpoint(self):
        requests = []
        class Handler(BaseHTTPRequestHandler):
            def respond(self,data):
                raw=json.dumps(data).encode()
                self.send_response(200);self.send_header("Content-Length",str(len(raw)));self.end_headers()
                self.wfile.write(raw)
            def do_GET(self):
                requests.append((self.path,self.headers.get("Authorization")))
                self.respond({"data":[{"id":"fixture"}]})
            def do_POST(self):
                requests.append((self.path,self.headers.get("Authorization")))
                packet=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.respond({"model":packet["model"],"choices":[{"message":{"content":"{}"}}]})
            def log_message(self,*args): pass
        with HTTPServer(("127.0.0.1",0),Handler) as server:
            thread=Thread(target=server.serve_forever,daemon=True);thread.start()
            cfg=dict(toolchain.defaults(),provider="local",local_model="fixture",
                     local_url=f"http://127.0.0.1:{server.server_port}/v1")
            try:
                with patch.dict("os.environ",{"AUTOMIL_LOCAL_MODEL_KEY":""}), patch.object(toolchain,"resolve_key",side_effect=AssertionError):
                    self.assertEqual(check("model",cfg,"cloud-only")[0],"已就绪")
                    base,model,key=toolchain.model_entry(cfg,"cloud-only")
                    self.assertEqual(complete([],key,5,base=base,model=model,provider="local")[:2],("{}","fixture"))
                    self.assertEqual(requests,[("/v1/models",None),("/v1/chat/completions",None)])
                    with self.assertRaisesRegex(ValueError,"未公布"):
                        check("model",dict(cfg,local_model="missing"))
                    with self.assertRaisesRegex(ValueError,"回环"):
                        toolchain.model_entry(dict(cfg,local_url="https://api.deepseek.com"))
            finally:
                server.shutdown();thread.join()

    def test_only_model_list_for_cloud_and_no_secret_in_settings(self):
        cfg=toolchain.defaults()
        with tempfile.TemporaryDirectory(dir=project_temp()) as tmp, patch.object(toolchain,"SETTINGS",Path(tmp)/"tools.json"):
            toolchain.save(dict(cfg,api_key="fixture-secret"))
            self.assertEqual(toolchain.load(),cfg)
            self.assertNotIn("fixture-secret",toolchain.SETTINGS.read_text(encoding="utf8"))
        with patch.object(toolchain,"model_request",return_value={"data":[{"id":cfg["deepseek_model"]}]}) as service:
            service.assert_not_called()
            self.assertEqual(check("model",cfg,"test-only")[0],"已就绪")
            service.assert_called_once_with("https://api.deepseek.com","models","test-only",8)

    def test_chat_payload_uses_selected_deepseek_mode(self):
        response = {"choices": [{"message": {"content": "{}"}}]}
        cases = [
            ("deepseek", {}, {"thinking":{"type":"enabled"}, "reasoning_effort":"max"}),
            *(("deepseek", {"deepseek_effort":level}, {"thinking":{"type":"enabled"}, "reasoning_effort":level})
              for level in ("low","high")),
            ("deepseek", {"deepseek_thinking":"disabled","deepseek_effort":"low"}, {"thinking":{"type":"disabled"}}),
            ("local", {"deepseek_effort":"high"}, {}),
        ]
        for provider, settings, expected in cases:
            with self.subTest(provider=provider,settings=settings), patch.object(toolchain,"model_request",return_value=response) as send:
                complete([], "fixture", 5, base="fixture", model="fixture", provider=provider, model_entries=settings)
                packet = send.call_args.args[-1]
                self.assertEqual({k:packet[k] for k in ("thinking","reasoning_effort") if k in packet}, expected)


class InstallationUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
        from PyQt6.QtWidgets import QApplication
        cls.app=QApplication.instance() or QApplication([])

    def wait(self, done):
        from PyQt6.QtTest import QTest
        end=time.monotonic()+12
        while not done() and time.monotonic()<end:
            QTest.qWait(20)
        self.assertTrue(done())

    def test_single_install_check_and_saved_result(self):
        from review_studio.tool_page import ToolPage
        with tempfile.TemporaryDirectory(dir=project_temp()) as tmp, patch.object(toolchain,"SETTINGS",Path(tmp)/"tools.json"), \
                patch("review_studio.tool_page.check",return_value=("已就绪","installed")) as probe:
            page=ToolPage()
            self.assertFalse(page.ready);probe.assert_not_called()
            page.test_btn.click();self.wait(lambda:page.worker is None)
            self.assertTrue(page.ready);self.assertEqual(probe.call_count,6)
            reopened=ToolPage();self.assertTrue(reopened.ready)
            self.assertEqual(probe.call_count,6)
            with patch("review_studio.tool_page.platform.node",return_value="a different machine"):
                self.assertFalse(ToolPage().ready)

    def test_creation_dialog_keeps_files_after_compile_error(self):
        from review_studio.dialogs import NewCase
        from PyQt6.QtWidgets import QDialog
        with tempfile.TemporaryDirectory(dir=project_temp()) as tmp, patch("review_studio.dialogs.QMessageBox.exec"):
            root=Path(tmp);src=root/"algorithm.c";spec=root/"algorithm.txt"
            src.write_text("int step(void){return =;}",encoding="ascii");spec.write_text("A function.",encoding="ascii")
            new_case=engine.new_case
            with patch.object(engine,"new_case",side_effect=lambda s,d,c,**kw: new_case(s,d,c,root/"cases",**kw)):
                dialog=NewCase(None,[src,spec]);dialog.show();dialog.finish()
                self.wait(lambda:dialog.job is None)
                self.assertTrue(dialog.isVisible());self.assertEqual(dialog.fields[0].text(),str(src))
                self.assertFalse((root/"cases").exists())
                src.write_text("int step(void){return 4;}",encoding="ascii");dialog.finish()
                self.wait(lambda:dialog.job is None)
                self.assertEqual(dialog.result(),QDialog.DialogCode.Accepted)
                self.assertTrue((dialog.folder/"case.json").is_file())

    def test_thinking_preferences_survive_reopen_and_keep_installation_check(self):
        from review_studio.tool_page import Connections, ToolPage
        from PyQt6.QtWidgets import QDialog
        with tempfile.TemporaryDirectory(dir=project_temp()) as tmp, patch.object(toolchain,"SETTINGS",Path(tmp)/"tools.json"), \
                patch("review_studio.tool_page.check",return_value=("已就绪","installed")) as probe, \
                patch("review_studio.tool_page.read_key",return_value=None), patch("review_studio.tool_page.resolve_key",return_value=None):
            toolchain.SETTINGS.write_text('{"provider":"deepseek"}',encoding="utf8")
            page=ToolPage()
            page.start(); self.wait(lambda:page.worker is None)
            row=page.keys.index("model")
            self.assertIn("最高（max）",page.grid.item(row,2).text())
            def change(dialog):
                dialog.effort.setCurrentIndex(dialog.effort.findData("low"))
                dialog.thinking.click()
                self.assertFalse(dialog.effort.isEnabled())
                return QDialog.DialogCode.Accepted
            with patch.object(Connections,"exec",change):
                page.setup()
            reopened=ToolPage()
            self.assertTrue(reopened.ready)
            self.assertIn("思考已关闭",reopened.grid.item(row,2).text())
            def enable(dialog):
                self.assertFalse(dialog.thinking.isChecked())
                self.assertEqual(dialog.effort.currentData(),"low")
                dialog.thinking.click()
                self.assertTrue(dialog.effort.isEnabled())
                return QDialog.DialogCode.Accepted
            with patch.object(Connections,"exec",enable):
                reopened.setup()
            self.assertIn("低（low）",reopened.grid.item(row,2).text())
            self.assertEqual(toolchain.load()["deepseek_thinking"],"enabled")
            self.assertEqual(probe.call_count,6)
