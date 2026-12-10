from pathlib import Path
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QWidget,QTabWidget,QSplitter,QComboBox,QFileDialog,QMessageBox,QHeaderView,QDialog,QDialogButtonBox,QPlainTextEdit
from knowledge_graph.batch_retrieve import save,save_json
from .engine import read,inputs
from .agent_report import SEVERITY,KIND
from .panes import column,row,button,label,table,fill,browser,inspect_text


class Report(QWidget):
    anchor=pyqtSignal(str,int)
    reference=pyqtSignal(str,str)
    def __init__(self):
        super().__init__();self.dest=None;self.rows=[]
        lay=column(self);self.info=label("暂无模型报告")
        self.export_md=button("导出 Markdown…",lambda:self.export("md"))
        self.export_json=button("导出 JSON…",lambda:self.export("json"))
        lay.addLayout(row(self.info,None,self.export_md,self.export_json))
        self.tabs=QTabWidget();lay.addWidget(self.tabs,1)
        page=QWidget();self.tabs.addTab(page,"发现与需求");p=column(page,10)
        split=QSplitter();p.addWidget(split)
        self.grid=table(["类型 / 状态","审查项","坐标","人工复核"],1);split.addWidget(self.grid)
        w=QWidget();r=column(w);self.detail=browser();r.addWidget(self.detail,1)
        self.locations=QComboBox();self.jump=button("定位",self.go)
        r.addLayout(row(self.locations,self.jump))
        self.refs=QComboBox();self.refs.setMinimumContentsLength(8);self.refs.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.ref_btn=button("查看引用",self.follow);r.addLayout(row(self.refs,self.ref_btn))
        self.disposition=button("记录人工复核…",self.annotate);r.addWidget(self.disposition)
        split.addWidget(w);split.setSizes([600,390]);split.setChildrenCollapsible(False)
        self.grid.horizontalHeader().setSectionResizeMode(2,QHeaderView.ResizeMode.Interactive)
        self.grid.setColumnWidth(2,100)
        self.full=browser();self.tabs.addTab(self.full,"完整报告")
        self.grid.itemSelectionChanged.connect(self.select);self.grid.doubleClicked.connect(self.go);self.load(None)
    def load(self,folder):
        self.dest=None;self.rows=[];self.notes={};self.spec=[];self.code=[];self.finding_count=0;self.folder=folder
        if folder and (folder/"latest_review.json").is_file():
            meta=read(folder/"latest_review.json");self.dest=folder/"reviews"/meta["directory"]
            data=read(self.dest/"review.json")
            src,doc=inputs(folder)
            self.spec=doc.read_text(encoding="utf-8-sig").splitlines();self.code=src.read_text(encoding="utf-8-sig").splitlines()
            self.finding_count=len(data["findings"])
            if (self.dest/"dispositions.json").is_file():self.notes=read(self.dest/"dispositions.json")
            self.info.setText(f"{meta['model']}   ·   {len(data['findings'])} 项发现   ·   {len(data['requirements'])} 项需求核对")
            self.full.setMarkdown((self.dest/"review.md").read_text(encoding="utf8"))
            for idx,f in enumerate(data["findings"],1):
                rank=SEVERITY.get(f.get("severity"),"")
                self.rows.append((f"F{idx:02} · {rank} {KIND[f['kind']]}",f["issue"],f))
            for r in data.get("actual_logic",[]):
                self.rows.append(("实际逻辑 · "+("模型例证" if r["basis"]=="model_example" else "源码"),r["behavior"],r))
            self.tabs.setCurrentWidget(self.full)
            for r in data["requirements"]:self.rows.append(({"supported":"有依据","contradicted":"有矛盾","undetermined":"待确定"}[r["status"]],r["behavior"],r))
            for key,title in (("open_questions","待确认"),("limitations","局限")):
                self.rows.extend((title,q,{}) for q in data[key])
        else:
            self.info.setText("本案例尚无模型报告");self.full.clear()
        fill(self.grid,[(t,q," · ".join(p+str(n) for p,n in self.anchors(r)) or "—",
              self.notes.get(str(i),{}).get("status","待复核") if i<self.finding_count else "—")
              for i,(t,q,r) in enumerate(self.rows)]);self.select()
        self.export_md.setEnabled(bool(self.dest));self.export_json.setEnabled(bool(self.dest))
    @staticmethod
    def anchors(r):
        return [(p,n) for k,p in (("source_lines","S"),("description_lines","D")) for n in r.get(k,[])]
    def select(self):
        self.locations.clear();self.refs.clear();i=self.grid.currentRow()
        if 0<=i<len(self.rows):
            t,title,r=self.rows[i]
            for p,n in self.anchors(r):self.locations.addItem(p+str(n),(p,n))
            for group,name in (("evidence_refs","证据"),("knowledge_refs","知识")):
                for ref in r.get(group,[]):
                    self.refs.addItem(name+" · "+(ref.rsplit("/",1)[-1] if group=="evidence_refs" else ref),(group,ref))
            disposition=self.notes.get(str(i),{})
            quoted="\n".join(f"D{n}   {self.spec[n-1]}" for n in r.get("description_lines",[]) if 0<n<=len(self.spec))
            inspect_text(self.detail,title,[("模型结论类型",t),("人工复核",disposition.get("status")),("复核理由",disposition.get("note")),
                ("引用的需求原文",quoted)]+[(pretty,r.get(k)) for k,pretty in (
                ("priority_reason","重要性与排序依据"),("trigger","触发条件"),("effect","影响"),("suggested_change","修改建议"),("verification","验证方法"),
                ("reason","判断依据"),("evidence_refs","工具证据引用"),("knowledge_refs","知识引用"))])
        else:inspect_text(self.detail,"尚无审查项",[("下一步","本地分析完成后，可从右上角运行模型审查。")])
        self.jump.setEnabled(self.locations.count()>0)
        self.refs.setVisible(self.refs.count()>0);self.ref_btn.setVisible(self.refs.count()>0)
        self.disposition.setVisible(0<=i<self.finding_count)
    def annotate(self):
        i=self.grid.currentRow()
        if not self.dest or not 0<=i<self.finding_count:return
        dlg=QDialog(self);dlg.setWindowTitle("复核模型发现");dlg.resize(550,300);v=column(dlg,16)
        name=label(self.rows[i][1],"section");name.setWordWrap(True);v.addWidget(name)
        status=QComboBox();status.addItems(["待复核","采纳","驳回","需补证"])
        saved=self.notes.get(str(i),{});status.setCurrentText(saved.get("status","待复核"));v.addWidget(status)
        memo=QPlainTextEdit(saved.get("note",""));memo.setPlaceholderText("填写复核理由或待补充的证据");v.addWidget(memo)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存复核");buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(dlg.accept);buttons.rejected.connect(dlg.reject);v.addWidget(buttons)
        if dlg.exec()==QDialog.DialogCode.Accepted:
            try:
                self.notes[str(i)]=dict(status=status.currentText(),note=memo.toPlainText().strip())
                save_json(self.dest/"dispositions.json",self.notes)
                self.grid.item(i,3).setText(status.currentText());self.select()
            except OSError as exc:QMessageBox.warning(self,"保存失败",str(exc))
    def follow(self):
        value=self.refs.currentData()
        if value:self.reference.emit(*value)
    def go(self,*_):
        value=self.locations.currentData()
        if value:self.anchor.emit(*value)
    def export(self,ext):
        if not self.dest:return
        name=read(self.dest.parent.parent/"case.json")["source"]
        path,_=QFileDialog.getSaveFileName(self,"导出审查报告",str(Path.home()/(Path(name).stem+"_review."+ext)),f"{ext.upper()} (*.{ext})")
        if path:
            try:save(Path(path),(self.dest/("review."+ext)).read_text(encoding="utf8"))
            except OSError as exc:QMessageBox.warning(self,"导出失败",str(exc))
