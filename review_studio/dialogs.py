from pathlib import Path
from PyQt6.QtCore import Qt,QThread
from PyQt6.QtWidgets import (QDialog,QLineEdit,QCheckBox,QSpinBox,QFormLayout,QTabWidget,QWidget,
                             QDialogButtonBox,QFileDialog,QMessageBox)
from . import engine
from .panes import row,column,button,label


class CreateCaseJob(QThread):
    def __init__(self, paths, config):
        super().__init__()
        self.paths, self.config = paths, config
        self.folder, self.problem = None, ""

    def run(self):
        s,d,a = self.paths
        try:
            self.folder = engine.new_case(s,d,self.config,archive=a)
        except Exception as exc:
            self.problem = str(exc)


class NewCase(QDialog):
    def __init__(self,parent,paths=(),config=None):
        super().__init__(parent);self.setWindowTitle("新建审查案例");self.resize(640,280)
        self.config = (config or engine.DEFAULTS).copy()
        self.job=None
        lay=column(self,22,14);lay.addWidget(label("导入案例材料","heading"))
        grid=QFormLayout();grid.setSpacing(12);lay.addLayout(grid)
        self.fields=[]
        for i,(name,hint) in enumerate([("原始 C 文件","选择一个 .c 源文件"),("功能说明","选择 UTF-8 编码的 .txt 或 .md 文档"),
                                        ("符号归档（可选）","留空以运行 Cppcheck、CBMC 和 KLEE")]):
            edit=QLineEdit();edit.setPlaceholderText(hint);edit.setClearButtonEnabled(True);self.fields.append(edit)
            grid.addRow(name,row(edit,button("浏览…",lambda _,k=i:self.pick(k))))
        for p in paths:
            self.set_path(0 if p.suffix.lower()==".c" else 1,p)
        self.auto=QCheckBox("创建后启动完整智能审查")
        self.auto.setChecked(True);lay.addWidget(self.auto)
        target=parent.model_destination() if parent and hasattr(parent,"model_destination") else "已配置的模型服务"
        disclosure=label(f"完整审查会将源码、功能说明和本案例的工具证据发送至{target}。")
        disclosure.setWordWrap(True);lay.addWidget(disclosure)
        self.fields[2].textChanged.connect(self.archive_changed)
        self.status=label("创建时将进行 C11 编译检查。");lay.addWidget(self.status);lay.addStretch()
        box=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        box.button(QDialogButtonBox.StandardButton.Ok).setText("创建案例");box.button(QDialogButtonBox.StandardButton.Ok).setObjectName("primary")
        box.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.box=box;box.accepted.connect(self.finish);box.rejected.connect(self.reject);lay.addWidget(box)
    def archive_changed(self,text):
        self.auto.setEnabled(not bool(text.strip()))
        self.auto.setChecked(not bool(text.strip()))
    def set_path(self,k,p):
        self.fields[k].setText(str(p))
        if k==0 and not self.fields[1].text():
            for candidate in (p.with_name(p.stem+"_Description.txt"),p.with_suffix(".txt"),p.with_suffix(".md")):
                if candidate.is_file():
                    self.fields[1].setText(str(candidate));break
    def pick(self,k):
        current=self.fields[k].text() or self.fields[0].text()
        start=str(Path(current).parent) if current else ""
        if k==2: path=QFileDialog.getExistingDirectory(self,"选择包含 evidence.json 的运行目录",start)
        else: path=QFileDialog.getOpenFileName(self,"选择输入文件",start,["C source (*.c)","Text documents (*.txt *.md);;All files (*)"][k])[0]
        if path:self.set_path(k,Path(path))
    def finish(self):
        if self.job:return
        values=[f.text().strip().strip('"') for f in self.fields]
        if not all(Path(v).is_file() for v in values[:2]) or (values[2] and not Path(values[2]).is_dir()):
            QMessageBox.warning(self,"材料不完整","请选择存在的源文件、说明文档及有效的可选归档目录。");return
        self.paths=[Path(v).resolve() if v else None for v in values]
        self.job=CreateCaseJob(self.paths,self.config);self.job.finished.connect(self.checked)
        self.setEnabled(False);self.status.setText("正在检查案例材料并编译 C11 源文件…");self.job.start()
    def checked(self):
        job=self.job;self.job=None;self.setEnabled(True);job.deleteLater()
        if job.problem:
            self.status.setText("创建未完成，修改材料后可再次检查。")
            msg=QMessageBox(self);msg.setWindowTitle("案例未创建");msg.setIcon(QMessageBox.Icon.Warning)
            msg.setTextFormat(Qt.TextFormat.PlainText)
            lines=job.problem.splitlines();msg.setText(lines[0]);msg.setInformativeText("\n".join(lines[1:4]))
            if len(lines)>1:msg.setDetailedText(job.problem)
            msg.exec();return
        self.folder=job.folder;self.accept()
    def reject(self):
        if not self.job:super().reject()
    def closeEvent(self,event):
        if self.job:event.ignore()
        else:super().closeEvent(event)


class Options(QDialog):
    def __init__(self,parent,config):
        super().__init__(parent);self.setWindowTitle("分析参数");self.resize(570,405);self.config=config.copy()
        lay=column(self,20);lay.addWidget(label("分析参数","heading"))
        tabs=QTabWidget();lay.addWidget(tabs,1);self.controls={}
        def page(name):
            w=QWidget();tabs.addTab(w,name);g=QFormLayout(w);g.setContentsMargins(16,20,16,16);g.setSpacing(12);return g
        def integer(form,key,title,a,b,unit=""):
            v=QSpinBox();v.setRange(a,b);v.setValue(config[key]);v.setSuffix(unit)
            self.controls[key]=v;form.addRow(title,v)
        f=page("符号分析")
        integer(f,"seconds","单项工具时限",1,1800," 秒");integer(f,"unwind","CBMC 循环展开上限",1,1024)
        integer(f,"step_calls","周期函数调用次数",1,1024);integer(f,"max_tests","KLEE 测试数上限",1,1000)
        integer(f,"klee_solver_seconds","KLEE 单次求解时限",1,120," 秒")
        integer(f,"klee_decimal_places","浮点符号输入小数位数",0,9," 位")
        self.float=QCheckBox("启用浮点符号输入");self.float.setChecked(config["symbolic_floats"]);f.addRow("",self.float)
        self.controls["klee_decimal_places"].setEnabled(self.float.isChecked())
        self.float.toggled.connect(self.controls["klee_decimal_places"].setEnabled)
        f=page("知识检索");integer(f,"graph_bytes","图谱上下文预算",1000,250000," 字节")
        msg=label("检索同时使用源码结构、需求文本和已校验的工具证据。");msg.setWordWrap(True);f.addRow(msg)
        f=page("模型审查");f.addRow(label("模型服务和密钥在「安装环境检查 → 填写连接信息」中设置。"))
        integer(f,"action_limit","最多决策次数（含提交报告）",1,8);integer(f,"timeout","单轮请求时限",10,600," 秒")
        msg=label("本地分析和完整审查首轮使用这里保存的参数。模型可在首轮结束后说明理由，调整参数重跑 KLEE。");msg.setWordWrap(True)
        lay.addWidget(msg)
        box=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        box.button(QDialogButtonBox.StandardButton.Save).setText("保存参数");box.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        box.accepted.connect(self.accept);box.rejected.connect(self.reject);lay.addWidget(box)
    def values(self):
        return dict(self.config,**{k:v.value() for k,v in self.controls.items()},symbolic_floats=self.float.isChecked())
