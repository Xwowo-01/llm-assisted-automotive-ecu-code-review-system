"""Live and archived workflow decisions. Selection stays put while inspecting an older event."""
import json
from html import escape
from pathlib import Path
from time import monotonic
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QWidget,QComboBox,QSplitter,QPlainTextEdit,QDialog,QHeaderView
from . import engine
from .panes import column,row,label,table,fill,browser,button


def duration(seconds):
    minutes,seconds=divmod(max(0,int(seconds)),60)
    return f"{minutes} 分 {seconds:02} 秒" if minutes else f"{seconds} 秒"


class Timeline(QWidget):
    def __init__(self):
        super().__init__()
        self.folder=None
        self.run=None
        self.events=[]
        self.signature=None
        self.active_wait=None
        self.loading=False
        layout=column(self,8)
        self.runs=QComboBox()
        self.runs.setMinimumContentsLength(28)
        self.follow=button("跟随最新进度",self.latest)
        layout.addLayout(row(label("审查运行"),self.runs,None,self.follow))
        split=QSplitter(Qt.Orientation.Vertical)
        layout.addWidget(split)
        self.grid=table(["时间","决策轮次","步骤","状态 / 结果"],3)
        self.grid.horizontalHeader().setSectionResizeMode(2,QHeaderView.ResizeMode.ResizeToContents)
        split.addWidget(self.grid)
        detail=QWidget()
        lower=column(detail,8)
        self.details=browser()
        lower.addWidget(self.details)
        self.open_result=button("查看本轮完整结果…",self.artifact)
        lower.addLayout(row(None,self.open_result))
        split.addWidget(detail)
        split.setSizes([340,210])
        self.runs.currentIndexChanged.connect(self.read_run)
        self.grid.itemSelectionChanged.connect(self.select)

    def load(self,folder,active_wait=None):
        self.active_wait=active_wait
        new=folder!=self.folder
        old=self.runs.currentData()
        self.folder=folder
        paths=list(folder.glob("reviews/*/trace.json"))
        local=folder/"local_trace.json"
        if local.is_file():paths.append(local)
        paths.sort(key=lambda p:p.stat().st_mtime_ns,reverse=True)
        names=[p.relative_to(folder).as_posix() for p in paths]
        previous=[self.runs.itemData(i) for i in range(self.runs.count())]
        if new or names!=previous:
            self.runs.blockSignals(True)
            self.runs.clear()
            for path,name in zip(paths,names):self.runs.addItem("本地分析" if path==local else path.parent.name,name)
            if not new and old in names and previous and old!=previous[0]:self.runs.setCurrentIndex(names.index(old))
            self.runs.blockSignals(False)
        self.read_run()

    def read_run(self,*_):
        if not self.folder:return
        token=self.runs.currentData()
        path=self.folder/token if token else None
        signature=(self.folder,token,path.stat().st_mtime_ns if path else 0,self.active_wait)
        if signature==self.signature:
            self.refresh_wait()
            return
        if path:
            try:events=engine.read(path)
            except (OSError,ValueError):return
        else:
            m=engine.read(self.folder/"case.json")
            pre=m.get("preflight",{})
            states={"completed":"完成","partial":"部分完成","failed":"失败"}
            events=[dict(action="C11 编译检查",status="通过" if m.get("compile_check") else "历史案例未记录"),
                    dict(action="符号输入与输出观测识别",status=states.get(pre.get("recognition"),"尚未记录"))]
        prev=self.grid.currentRow()
        tail=prev<0 or prev==len(self.events)-1 or self.run!=path
        self.signature=signature;self.run=path;self.events=events;self.loading=True
        fill(self.grid,[(e.get("time","")[11:19] or "—",e.get("turn","—"),e["action"],
                         "用时 "+duration(e["elapsed_seconds"]) if "elapsed_seconds" in e else
                         e.get("result") or e.get("reason") or e.get("status") or e.get("model","")) for e in events])
        if events:self.grid.selectRow(len(events)-1 if tail else min(prev,len(events)-1))
        self.loading=False;self.select();self.refresh_wait()

    def refresh_wait(self):
        if not self.active_wait or not self.run:return
        path,index,started=self.active_wait
        if self.run.resolve()!=path or index>=len(self.events) or "elapsed_seconds" in self.events[index]:return
        item=self.grid.item(index,3)
        text="已等待 "+duration(monotonic()-started)
        if item.text()!=text:
            item.setText(text)
            item.setToolTip(text)

    def latest(self):
        self.runs.setCurrentIndex(0)
        if self.events:self.grid.selectRow(len(self.events)-1);self.grid.scrollToBottom()

    def select(self):
        if self.loading:return
        i=self.grid.currentRow()
        event=self.events[i] if 0<=i<len(self.events) else {}
        gap=event.get("gap") or {}
        status="用时 "+duration(event["elapsed_seconds"]) if "elapsed_seconds" in event else event.get("status")
        fields=[("操作理由",event.get("reason")),("参数变化",event.get("delta")),("参数",event.get("parameters")),
                ("实际结果",event.get("result")),("上一轮证据的影响",event.get("assessment")),
                ("待核对的问题",gap.get("question")),("预期证据及其用途",gap.get("expected_evidence")),
                ("停止条件",gap.get("stop_when")),("状态",status),("模型",event.get("model")),
                ("历史证据页",event.get("page")),("调用用量",event.get("usage"))]
        rows=[]
        for key,value in fields:
            if not value:continue
            if isinstance(value,(dict,list)):
                value=json.dumps(value,ensure_ascii=False,indent=2 if len(str(value))>200 else None)
            body=escape(str(value)).replace("\n","<br>")
            rows.append(f'<tr><td width="115" valign="top"><b style="color:#187065">{key}</b></td><td>{body}</td></tr>')
        title=escape(event.get("action","暂无运行记录"))
        self.details.setHtml(f'<h3 style="color:#173c46">{title}</h3><table cellpadding="4">{"".join(rows)}</table>')
        self.open_result.setVisible(bool(event.get("artifact") and self.run))

    def artifact(self):
        i=self.grid.currentRow()
        if not self.run or not 0<=i<len(self.events):return
        name=self.events[i].get("artifact")
        if not name or Path(name).name!=name:return
        view=QDialog(self);view.resize(880,620);view.setWindowTitle("本轮完整工具结果")
        text=QPlainTextEdit();text.setReadOnly(True);text.setPlainText(json.dumps(engine.read(self.run.parent/name),indent=2,ensure_ascii=False))
        column(view,12).addWidget(text);view.exec()
