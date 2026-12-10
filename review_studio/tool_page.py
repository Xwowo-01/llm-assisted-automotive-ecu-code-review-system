"""Installation checklist and the few connection details a new machine needs."""
import json
import os
import platform
from datetime import datetime
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QWidget, QDialog, QLineEdit, QComboBox, QFormLayout, QStackedWidget,
                             QTableWidgetItem, QFrame, QCheckBox, QDialogButtonBox)
from symbolic_reasoning.secret_store import resolve_key
from knowledge_graph.batch_retrieve import save_json
from . import toolchain
from .tool_checks import NAMES, GUIDE, check
from .model_credentials import read_key, remember_key
from .panes import column, row, table, button, label


class CheckJob(QThread):
    result = pyqtSignal(str, str, str)

    def __init__(self, entries, secret):
        super().__init__()
        self.entries, self.secret = entries.copy(), secret

    def run(self):
        for key in NAMES:
            if self.isInterruptionRequested():
                break
            self.result.emit(key, "检查中", "")
            try:
                status, detail = check(key, self.entries, self.secret)
            except Exception as exc:
                status, detail = "需处理", str(exc) + "\n" + GUIDE[key]
            self.result.emit(key, status, detail)
        self.secret = None


class Connections(QDialog):
    def __init__(self, parent, cfg, session_key):
        super().__init__(parent)
        self.setWindowTitle("连接与模型设置"); self.resize(550, 360)
        lay = column(self,18,12)
        form = QFormLayout(); lay.addLayout(form)
        self.distro = QLineEdit(cfg["distro"]); form.addRow("KLEE 的 WSL 发行版",self.distro)
        self.provider = QComboBox()
        self.provider.addItem("DeepSeek 官方 API","deepseek"); self.provider.addItem("本机模型服务","local")
        form.addRow("审查模型",self.provider)
        stack = QStackedWidget(); lay.addWidget(stack)
        cloud = QWidget(); cf=QFormLayout(cloud);stack.addWidget(cloud)
        cf.addRow("官方模型",label(cfg["deepseek_model"]))
        self.secret=QLineEdit(session_key); self.secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.secret.setPlaceholderText("已配置密钥" if read_key() or resolve_key() else "输入密钥，或设置 DEEPSEEK_API_KEY")
        cf.addRow("API 密钥",self.secret)
        self.remember = QCheckBox("将密钥保存到本机 Windows 凭据管理器")
        self.remember.setVisible(os.name=="nt");cf.addRow("",self.remember)
        self.thinking = QCheckBox("开启思考")
        self.thinking.setChecked(cfg["deepseek_thinking"] == "enabled")
        cf.addRow("思考模式", self.thinking)
        self.effort = QComboBox()
        for value, title in toolchain.DEEPSEEK_EFFORTS.items():
            self.effort.addItem(f"{title}（{value}）", value)
        self.effort.setCurrentIndex(self.effort.findData(cfg["deepseek_effort"]))
        self.effort.setEnabled(self.thinking.isChecked())
        self.thinking.toggled.connect(self.effort.setEnabled)
        cf.addRow("推理等级", self.effort)
        local=QWidget(); lf=QFormLayout(local); stack.addWidget(local)
        self.url=QLineEdit(cfg["local_url"]); lf.addRow("本机服务地址",self.url)
        self.model=QLineEdit(cfg["local_model"]);self.model.setPlaceholderText("已加载的模型 ID")
        lf.addRow("模型 ID",self.model);lf.addRow(label("服务需提供 OpenAI 兼容的模型列表和聊天接口。"))
        self.provider.currentIndexChanged.connect(stack.setCurrentIndex)
        self.provider.setCurrentIndex(max(0,self.provider.findData(cfg["provider"])))
        box=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        box.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        box.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        box.accepted.connect(self.accept);box.rejected.connect(self.reject);lay.addWidget(box)


class ToolPage(QWidget):
    saved = pyqtSignal()
    checked = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self.worker=None; self.session_key=""; self.keys=list(NAMES)
        try:
            self.entries=toolchain.load()
        except (ValueError,OSError):
            self.entries=toolchain.defaults()
        self.results={};self.ready=False
        lay=column(self,0,12)
        panel=QFrame();panel.setObjectName("panel");head=column(panel,16,5)
        self.summary=label("尚未检查安装环境","section")
        self.stamp=label("首次安装或迁移到另一台电脑后，执行一次检查。")
        self.setup_btn=button("填写连接信息…",self.setup)
        self.test_btn=button("检查安装环境",self.start,True)
        head.addLayout(row(self.summary,None,self.setup_btn,self.test_btn));head.addWidget(self.stamp);lay.addWidget(panel)
        self.grid=table(["安装组件","状态","安装要求 / 检查结果"],2);self.grid.setRowCount(len(self.keys))
        self.grid.verticalHeader().setDefaultSectionSize(43)
        for i,key in enumerate(self.keys):
            for j,text in enumerate((NAMES[key],"待检查",self.result_text(key))):
                self.grid.setItem(i,j,QTableWidgetItem(text))
        lay.addWidget(self.grid,1)
        self.detail=label("模型只检查已选择的一个服务。检查过程中不会发送案例材料。")
        self.detail.setWordWrap(True); self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.detail)
        self.grid.currentCellChanged.connect(self.select)
        self.record=toolchain.SETTINGS.with_name("installation_check.json")
        try:
            stored=json.loads(self.record.read_bytes())
            if stored["machine"]==platform.node() and stored["entries"]==self.installation_entries() and set(stored["results"])==set(NAMES):
                for key,(status,detail) in stored["results"].items():self.set_result(key,status,detail)
                self.show_summary(stored["time"])
        except (OSError,ValueError,KeyError,TypeError):
            pass

    def installation_entries(self):
        return {k:v for k,v in self.entries.items() if k not in toolchain.DEEPSEEK_DEFAULTS}

    def result_text(self, key, detail=""):
        if not detail:
            detail = {"compiler":"支持 C11 的本机编译器","cppcheck":"静态检查程序及 MISRA 插件",
                      "cbmc":"有界模型检查器及预处理器","klee":"WSL 发行版、KLEE 和 LLVM 工具链",
                      "graph":"K1–K8 知识包、来源资料与本地检索文件",
                      "model":"本机模型服务" if self.entries["provider"]=="local" else "DeepSeek 官方 API"}[key]
        if key != "model" or self.entries["provider"] != "deepseek":
            return detail
        options = toolchain.deepseek_options(self.entries)
        effort = options.get("reasoning_effort")
        mode = f"思考已开启 · 推理等级 {toolchain.DEEPSEEK_EFFORTS[effort]}（{effort}）" if effort else "思考已关闭"
        first, separator, rest = detail.partition("\n")
        return f"{first} · {mode}{separator}{rest}"

    def select(self,i,*_):
        if i>=0:
            cell=self.grid.item(i,2)
            self.detail.setText(cell.toolTip() or cell.text())

    def set_result(self,key,status,detail):
        self.results[key]=(status,detail)
        i=self.keys.index(key);state=self.grid.item(i,1);state.setText(status)
        state.setForeground(QColor({"已就绪":"#15685b","需处理":"#ab3d32","检查中":"#28638b"}.get(status,"#586974")))
        shown = self.result_text(key,detail)
        cell=self.grid.item(i,2);cell.setText(shown.splitlines()[0]);cell.setToolTip(shown)
        if self.grid.currentRow()==i:self.detail.setText(shown)

    def setup(self):
        dlg=Connections(self,self.entries,self.session_key)
        if dlg.exec()!=QDialog.DialogCode.Accepted:return
        cfg=dict(self.entries,provider=dlg.provider.currentData(),distro=dlg.distro.text().strip(),
                 local_url=dlg.url.text().strip(),local_model=dlg.model.text().strip(),
                 deepseek_thinking="enabled" if dlg.thinking.isChecked() else "disabled",
                 deepseek_effort=dlg.effort.currentData())
        secret=dlg.secret.text().strip()
        connection_changed = secret != self.session_key or any(cfg[k] != self.entries[k] for k in toolchain.CONNECTION_FIELDS)
        try:
            if cfg["provider"]=="deepseek" and secret and dlg.remember.isChecked():
                remember_key(secret)
            toolchain.save(cfg)
            if connection_changed:
                self.record.unlink(missing_ok=True)
        except (OSError,ValueError) as exc:
            self.stamp.setText("无法保存连接信息 · "+str(exc));return
        self.entries=cfg;self.session_key=secret
        self.saved.emit()
        if not connection_changed:
            self.set_result("model",*self.results.get("model",("待检查","")))
            return
        self.ready=False;self.checked.emit(False)
        for key in self.keys:self.set_result(key,"待检查","")
        self.summary.setText("连接信息已保存");self.stamp.setText("点击「检查安装环境」确认安装结果。")

    def start(self):
        if self.worker:return
        for key in self.keys:self.set_result(key,"待检查","")
        self.worker=CheckJob(self.entries,self.session_key)
        self.setup_btn.setEnabled(False);self.test_btn.setEnabled(False)
        self.summary.setText("正在检查安装环境…");self.stamp.setText("核对安装位置、依赖和当前选定的模型入口。")
        self.worker.result.connect(self.set_result); self.worker.finished.connect(self.finished);self.worker.start()

    def show_summary(self,stamp):
        count=sum(result[0]=="已就绪" for result in self.results.values())
        self.ready=count==len(NAMES)
        self.summary.setText("安装环境已就绪" if self.ready else f"{len(NAMES)-count} 项仍需处理")
        self.stamp.setText(f"上次检查  {stamp}    ·    {count} / {len(NAMES)} 项已就绪")
        issue=next((i for i,key in enumerate(self.keys) if self.results.get(key,("",))[0]!="已就绪"),None)
        if issue is not None:self.grid.selectRow(issue)

    def finished(self):
        stopped=self.worker.isInterruptionRequested()
        self.worker.deleteLater();self.worker=None
        self.setup_btn.setEnabled(True);self.test_btn.setEnabled(True)
        if stopped:return
        stamp=datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
        self.show_summary(stamp)
        try:
            self.record.parent.mkdir(parents=True,exist_ok=True)
            save_json(self.record,dict(machine=platform.node(),entries=self.installation_entries(),time=stamp,results=self.results))
        except OSError as exc:self.stamp.setText("检查已完成，但记录未保存 · "+str(exc))
        self.checked.emit(self.ready)
