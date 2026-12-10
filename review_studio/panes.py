from html import escape
import json
from pathlib import Path
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,QComboBox,QLineEdit,
    QTableWidget,QTableWidgetItem,QHeaderView,QAbstractItemView,QTextBrowser,QTabWidget,QSplitter,QDialog,QFrame,QProgressBar,QCheckBox)
from symbolic_reasoning.desktop.results import ResultsPage
from .engine import read
from .visuals import GraphView
from . import graph_text as zh


def label(text="",name="muted"):
    w=QLabel(text);w.setObjectName(name);w.setTextFormat(Qt.TextFormat.PlainText)
    return w


def button(text,slot,primary=False):
    w=QPushButton(text);w.clicked.connect(slot)
    if primary:
        w.setObjectName("primary")
    return w


def column(widget,margin=0,gap=10):
    lay=QVBoxLayout(widget);lay.setContentsMargins(margin,margin,margin,margin);lay.setSpacing(gap)
    return lay


def row(*widgets):
    lay=QHBoxLayout();lay.setContentsMargins(0,0,0,0);lay.setSpacing(8)
    for w in widgets:
        if w is None: lay.addStretch()
        else: lay.addWidget(w)
    return lay


def table(heads,stretch=0):
    w=QTableWidget(0,len(heads));w.setHorizontalHeaderLabels(heads)
    w.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    w.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    w.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    w.setShowGrid(False);w.setWordWrap(False)
    w.verticalHeader().hide();w.verticalHeader().setDefaultSectionSize(34)
    h=w.horizontalHeader();h.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
    for i in range(len(heads)):
        h.setSectionResizeMode(i,QHeaderView.ResizeMode.Stretch if i==stretch else QHeaderView.ResizeMode.ResizeToContents)
    w.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    return w


def fill(w,rows):
    w.setUpdatesEnabled(False);w.setRowCount(0);w.setRowCount(len(rows))
    for i,values in enumerate(rows):
        for j,value in enumerate(values):
            item=QTableWidgetItem(str(value));item.setToolTip(str(value));w.setItem(i,j,item)
    w.setUpdatesEnabled(True)
    if rows: w.selectRow(0)


def browser():
    w=QTextBrowser();w.setOpenLinks(False);w.document().setDocumentMargin(16)
    return w


def inspect_text(w,title,fields):
    def html(x):
        return escape(str(x)).replace("\n","<br>")
    sections=[f'<p style="font-size:14pt;font-weight:600;color:#163c44">{html(title)}</p>']
    for key,value in fields:
        if value in (None,"",[],{}):
            continue
        if isinstance(value,(dict,list)):
            value=json.dumps(value,ensure_ascii=False,indent=2)
        sections.append(f'<p style="color:#197467;font-size:9pt"><b>{html(key)}</b></p><p>{html(value)}</p>')
    w.setHtml("".join(sections))


STATE={"completed":"已完成","partial":"部分完成","failed":"失败","unsupported":"受限","unavailable":"不可用",
       "awaiting_review":"待确认","analyzed":"已分析","ready":"待分析","stopped":"已停止","analyzing":"运行中"}
TOOLS={"cppcheck":"Cppcheck","cbmc":"CBMC","klee":"KLEE","clang":"Clang"}


class Evidence(QWidget):
    source=pyqtSignal(int)
    def __init__(self):
        super().__init__();self.events=[];self.visible_events=[];self.folder=None
        lay=column(self)
        self.status=label()
        self.metrics=QFrame();self.metrics.setObjectName("panel");self.metric_row=QHBoxLayout(self.metrics)
        self.metric_row.setContentsMargins(14,8,14,7);self.metric_row.setSpacing(18)
        self.coverage=[]
        for title in ("可执行语句","分支结果","MC/DC 目标"):
            group=QWidget();v=column(group,0,2);v.addWidget(label(title))
            value=label("—","section");v.addWidget(value)
            bar=QProgressBar();bar.setTextVisible(False);bar.setFixedHeight(4);bar.setRange(0,100)
            bar.setStyleSheet("QProgressBar{background:#deE8e8;border:0} QProgressBar::chunk{background:#388a80}")
            v.addWidget(bar);self.metric_row.addWidget(group,1);self.coverage.append((value,bar))
        self.path_metric=label("—","section");group=QWidget();v=column(group,0,2);v.addWidget(label("KLEE 完整路径"));v.addWidget(self.path_metric)
        self.metric_row.addWidget(group,1);lay.addWidget(self.metrics)
        self.tool=QComboBox();self.tool.addItems(["全部工具","Cppcheck","CBMC","KLEE","Clang"])
        self.range=QComboBox();self.range.addItems(["审查关注项","源码与路径","全部事件"])
        self.find=QLineEdit();self.find.setPlaceholderText("搜索规则、消息、事件编号…");self.find.setClearButtonEnabled(True)
        self.raw=button("原始报告与路径…",self.raw_report)
        lay.addLayout(row(self.tool,self.range,self.find,self.raw))
        splitter=QSplitter();lay.addWidget(splitter,1)
        self.grid=table(["工具","位置","观测 / 规则","结果"],2);splitter.addWidget(self.grid)
        side=QWidget();r=column(side,0);r.addWidget(label("证据检查器","section"))
        self.detail=browser();r.addWidget(self.detail,1)
        self.jump=button("定位到原始源码",self.goto);r.addWidget(self.jump)
        splitter.addWidget(side);splitter.setSizes([640,320]);splitter.setChildrenCollapsible(False)
        lay.addWidget(self.status)
        self.grid.itemSelectionChanged.connect(self.select);self.grid.doubleClicked.connect(self.goto)
        self.find.textChanged.connect(self.filter);self.range.currentIndexChanged.connect(self.filter)
        self.tool.currentIndexChanged.connect(self.filter)
        self.filter()
    def load(self,folder,plan,ev):
        self.folder,self.plan,self.events=folder,plan,ev.get("evidence",[])
        self.states=ev.get("tools",{})
        summary=read(folder/"analysis.json") if folder else {}
        for (value,bar),key in zip(self.coverage,("statements","branches","coverage")):
            task=(summary.get("cbmc_tasks") or {}).get(key) or {}
            counts=(task.get("counts_by_location") or {}).get("source") or {}
            total=sum(counts.values());hit=counts.get("satisfied",0)
            value.setText(f"{hit} / {total}" if total else "—");bar.setValue(round(100*hit/total) if total else 0)
            value.setToolTip("CBMC 已满足目标数 / 原始源码目标数 · "+str(task.get("status","无记录")))
        self.path_metric.setText(str((summary.get("klee_statistics") or {}).get("completed paths","—")))
        self.tool.setCurrentIndex(0);self.range.setCurrentIndex(0);self.find.clear();self.filter()
    def filter(self,*_):
        def keeps(e):
            orig=e.get("source_line") and e.get("file") in (None,"source.c") and e.get("goal_origin") in (None,"source")
            if self.range.currentIndex()==0:
                return ((orig and (e["kind"] in ("diagnostic","misra","properties") or e.get("outcome")=="failed"))
                        or e["kind"] in ("error","model_status","warning","environment_error"))
            return self.range.currentIndex()==2 or orig or e["kind"] in ("test","constraint","error","model_status")
        text=self.find.text().strip().casefold()
        self.visible_events=[e for e in self.events if keeps(e) and
            (self.tool.currentIndex()==0 or e["tool"]==self.tool.currentText().lower()) and
            (not text or text in " ".join(str(x) for x in e.values()).casefold())]
        rows=[]
        for e in self.visible_events:
            status=e.get("outcome") or e.get("severity") or e["kind"]
            if e["kind"] in ("statements","branches","coverage") and status=="failed": status="未覆盖"
            where=f"S{e['source_line']}" if e.get("source_line") and e.get("file") in (None,"source.c") else e.get("file") or "—"
            rows.append([TOOLS.get(e["tool"],e["tool"]),where,e.get("rule") or e["message"],status])
        fill(self.grid,rows);self.select()
        states="   ·   ".join(f"{TOOLS.get(k,k)} {STATE.get(v.get('status'),v.get('status',''))}" for k,v in getattr(self,"states",{}).items())
        self.status.setText(f"{len(rows)} / {len(self.events)} 个事件     {states}")
        self.raw.setEnabled(self.folder is not None)
    def select(self):
        i=self.grid.currentRow()
        e=self.visible_events[i] if 0<=i<len(self.visible_events) else {}
        self.jump.setEnabled(bool(e.get("source_line") and e.get("file") in (None,"source.c")))
        if not e:
            inspect_text(self.detail,"没有匹配的证据",[("提示","切换筛选范围或清除搜索词。")]);return
        inspect_text(self.detail,e.get("rule") or e["message"],[("工具观测",e["message"]),
            ("事件类型",e["kind"]),("结果",e.get("outcome") or e.get("severity")),
            ("对应源码",f"S{e['source_line']}" if self.jump.isEnabled() else ""),
            ("证据编号",e["id"]),("原始工件",e["artifact"]),("工件内位置",e["locator"])])
    def goto(self,*_):
        if self.jump.isEnabled(): self.source.emit(int(self.visible_events[self.grid.currentRow()]["source_line"]))
    def locate(self,ref):
        self.range.setCurrentIndex(2);self.tool.setCurrentIndex(0);self.find.setText(ref)
        return any(e["id"]==ref for e in self.visible_events)
    def raw_report(self):
        if not self.folder:return
        dlg=QDialog(self);dlg.setWindowTitle("符号分析原始报告");dlg.resize(1000,710)
        page=ResultsPage();column(dlg,12).addWidget(page)
        page.source_line.connect(lambda n:(dlg.accept(),self.source.emit(n)))
        page.load(self.folder,self.plan)
        idx=self.grid.currentRow()
        if 0<=idx<len(self.visible_events):
            event=self.visible_events[idx]
            if event["tool"]=="klee" and event["kind"] in ("test","constraint"):
                test=event.get("test") or Path(event["artifact"]).stem
                position=page.picker.findText(test)
                if position>=0:
                    page.picker.setCurrentIndex(position)
                    page.tabs.setCurrentIndex(1)
        dlg.exec()


class Knowledge(QWidget):
    anchor=pyqtSignal(str,int)
    def __init__(self):
        super().__init__();self.cards=[];self.audit={};self.nodes={};self.selected_node=None
        lay=column(self)
        self.choice=QComboBox();self.choice.setMinimumContentsLength(15)
        self.choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.fit=button("适应视图",lambda:self.scene.fit())
        self.full=button("英文原始报告…",self.report_dialog)
        controls=row(label("审查建议","section"),self.choice,self.fit,self.full);controls.setStretch(1,1);lay.addLayout(controls)
        split=QSplitter();lay.addWidget(split,1)
        left=QWidget();l=column(left)
        self.scene=GraphView();l.addWidget(self.scene,3)
        self.path_table=table(["起点","实际关系","终点"],2);l.addWidget(self.path_table,2)
        self.path_table.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        split.addWidget(left)
        right=QWidget();r=column(right)
        self.original=QCheckBox("显示英文原文")
        self.original.toggled.connect(self.refresh_detail)
        r.addLayout(row(label("知识检查器","section"),None,self.original))
        self.detail=browser();r.addWidget(self.detail,1)
        self.anchors=QComboBox()
        self.jump=button("定位",self.goto);r.addLayout(row(self.anchors,self.jump));split.addWidget(right)
        split.setSizes([670,330]);split.setChildrenCollapsible(False)
        self.status=label();lay.addWidget(self.status)
        self.choice.currentIndexChanged.connect(self.select);self.scene.picked.connect(self.node)
        self.path_table.currentCellChanged.connect(self.edge_selected)
        self.path_table.cellClicked.connect(self.edge_clicked)
        self.full.setEnabled(False)
    def load(self,folder):
        self.case=folder;self.full.setEnabled(folder is not None)
        ctx=read(folder/"graph.json") if folder else {}
        self.audit=read(folder/"retrieval.json") if folder else {};self.nodes=read(folder/"nodes.json") if folder else {}
        self.cards=list(ctx.get("checks",[]))
        self.by_name={n["name"]:zh.caption(k,self.nodes) for k,n in self.nodes.items() if n.get("name")}
        for s in ctx.get("tool_supplements",[]):
            self.cards.append(dict(id=s["knowledge"],title=self.nodes.get(s["knowledge"],{}).get("name",s["knowledge"]),
                advice=s.get("guidance",""),see_check=s.get("see_check"),sources=s.get("sources",[]),
                refs=s["refs"],ratings=s.get("method_ratings",[])))
        self.choice.blockSignals(True);self.choice.clear()
        for c in self.cards:
            key=c["id"]
            prefix="工具补充 · " if "refs" in c else ""
            self.choice.addItem(prefix+zh.NAMES.get(key,c["title"])+"   ·   "+key)
            self.choice.setItemData(self.choice.count()-1,c["title"],Qt.ItemDataRole.ToolTipRole)
        self.choice.blockSignals(False);self.select()
        self.status.setText(f"图谱 {ctx.get('release','—')}    ·    {len(ctx.get('checks',[]))} 项审查建议    ·    {len(ctx.get('tool_supplements',[]))} 项工具补充    ·    {self.audit.get('context_bytes',0):,} 字节上下文")
    def select(self,*_):
        i=self.choice.currentIndex();card=self.cards[i] if 0<=i<len(self.cards) else {}
        key=card.get("id");self.card=card;self.edges=self.audit.get("knowledge_paths",{}).get(key,[])
        self.scene.display(key,self.edges,self.nodes)
        self.path_table.blockSignals(True)
        fill(self.path_table,[(zh.caption(e["start"],self.nodes),zh.RELATIONS.get(e["type"],e["type"]),
                              zh.caption(e["end"],self.nodes)) for e in self.edges])
        for i,e in enumerate(self.edges):
            for j,field in enumerate(("start","type","end")):
                item=self.path_table.item(i,j)
                item.setToolTip("\n".join(dict.fromkeys((item.text(),self.nodes.get(e[field],{}).get("name",e[field]),e[field]))))
        self.path_table.blockSignals(False)
        self.anchors.clear()
        anchors=[]
        for loc in card.get("locations",[]):
            prefix="D" if loc["channel"]=="document" else "S"
            anchors.extend((prefix,a["line"]) for a in loc["anchors"] if a.get("line"))
            anchors.extend(("D",d["line"]) for d in loc.get("related_requirements",[]) if d.get("line"))
        anchors.extend(("S",r["line"]) for r in card.get("refs",[]) if r.get("line"))
        for p,n in dict.fromkeys(anchors):self.anchors.addItem(("需求 " if p=="D" else "源码 ")+f"{p}{n}",(p,n))
        self.jump.setEnabled(bool(anchors));self.node(key)
    def node(self,key):
        self.selected_node=key
        if not key:
            inspect_text(self.detail,"暂无检索建议",[]);return
        n=self.nodes.get(key,{});card=self.card
        title=zh.caption(key,self.nodes)
        show_original=self.original.isChecked()
        if key==card.get("id"):
            title=zh.NAMES.get(key,card["title"])
            raw=card["advice"]
            translated=zh.advice(key,raw)
            if not raw:
                target=card.get("see_check")
                translated=("参见 "+zh.caption(target,self.nodes)+"（"+target+"）" if target else "按需求分配的等级核对验证方法。")
            def names(field):
                return "\n".join(self.by_name.get(name,name) for name in card.get(field,[]))
            refs="\n".join(f"{TOOLS.get(ref['tool'],ref['tool'])} · S{ref['line']} · {ref['id']}" for ref in card.get("refs",[]))
            ratings="\n\n".join("\n".join(f"{zh.FIELDS.get(k,k)}　{self.by_name.get(str(v),v)}" for k,v in rt.items())
                                for rt in card.get("ratings",[]))
            fields=[("英文名称",card["title"] if show_original else ""),("审查建议",translated),
                    ("建议原文",raw if show_original and raw!=translated else ""),("核对方法",names("methods")),
                    ("需查阅的证据",names("needs")),("来源段落"," · ".join(card.get("sources",[]))),
                    ("工具关联",refs),("方法分级",ratings)]
        else:
            kind=n.get("kind","")
            section=n.get("section","")
            raw=n.get("text","")
            translated=zh.advice(key,raw) if kind=="ReviewCheck" and raw else raw
            fields=[("实体类型",zh.KINDS.get(kind,kind)),("标识",key),
                    ("英文名称",n.get("name") if show_original and n.get("name")!=title else ""),
                    ("审查建议" if kind=="ReviewCheck" else "原始内容",translated),
                    ("建议原文",raw if show_original and translated!=raw else ""),
                    ("资料位置",n.get("path") or n.get("address")),
                    ("章节",zh.SECTIONS.get(section,section)),
                    ("原文行号",f"{n['line_start']} – {n['line_end']}" if "line_start" in n else None)]
        inspect_text(self.detail,title,fields)
    def refresh_detail(self):
        if self.selected_node is None and self.path_table.currentRow()>=0:
            self.edge_clicked(self.path_table.currentRow(),1)
        else:
            self.node(self.selected_node)
    def edge_selected(self,i,j,*_):
        if i>=0 and j>=0:
            self.edge_clicked(i,j)
    def goto(self):
        a=self.anchors.currentData()
        if a:self.anchor.emit(*a)
    def edge_clicked(self,i,j):
        e=self.edges[i]
        if j==1:
            self.selected_node=None
            inspect_text(self.detail,zh.RELATIONS.get(e["type"],e["type"]),[
                ("关系标识",e["type"]),("起点",zh.caption(e["start"],self.nodes)+" · "+e["start"]),
                ("终点",zh.caption(e["end"],self.nodes)+" · "+e["end"])]+
                [(zh.FIELDS.get(k,k),zh.VALUES.get(v,v)) for k,v in e.items() if k not in {"type","start","end"}])
        else:self.node(e["start" if j==0 else "end"])
    def locate(self,key):
        for i,c in enumerate(self.cards):
            if key==c["id"] or key in c.get("sources",[]):
                self.choice.setCurrentIndex(i);self.node(key);return True
        return False
    def report_dialog(self):
        dlg=QDialog(self);dlg.setWindowTitle("完整知识检索报告 · 英文原文");dlg.resize(920,700)
        view=browser();view.setMarkdown((self.case/"knowledge.md").read_text(encoding="utf8"))
        column(dlg,12).addWidget(view);dlg.exec()
