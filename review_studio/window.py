from pathlib import Path
import os
from threading import Event
from PyQt6.QtCore import Qt,QThread,pyqtSignal,QTimer,QSize,QUrl
from PyQt6.QtGui import QColor,QDesktopServices,QShortcut,QKeySequence,QTextCursor,QFont
from PyQt6.QtWidgets import (QApplication,QMainWindow,QWidget,QFrame,QLabel,QPushButton,QStackedWidget,
    QSplitter,QPlainTextEdit,QTextBrowser,QTabWidget,QMenu,QMessageBox,QDialog,QProgressBar,QToolButton,
    QHBoxLayout,QVBoxLayout,QHeaderView)
from symbolic_reasoning.desktop.source_view import SourceView
from symbolic_reasoning.desktop.review import ReviewPage
from . import engine
from .agent import review_case
from .dialogs import NewCase,Options
from .tool_page import ToolPage
from .panes import Evidence,Knowledge,STATE,label,button,column,row,table,fill,browser,inspect_text
from .report_view import Report
from .timeline import Timeline
from .visuals import Pipeline,icon,setup


class Job(QThread):
    step=pyqtSignal(str)
    def __init__(self,folder,kind,config,archive=None,key=None,model_entries=None):
        super().__init__();self.folder=folder;self.kind=kind;self.config=config
        self.archive=archive;self.current_archive=None;self.key=key;self.model_entries=model_entries
        self.stop_event=Event();self.problem="";self.prepared=None;self.active_wait=None
    def wait_changed(self,wait):
        self.active_wait=wait
    def callback(self,phase,*parts):
        if phase=="folder":
            self.current_archive=Path(parts[0]);return
        if phase in ("prepare","cppcheck","cbmc","klee","translation","report","knowledge","publish") or self.kind=="cloud":
            self.step.emit(phase)
    def stop(self):
        self.stop_event.set()
        if self.current_archive and self.current_archive.is_dir():
            (self.current_archive/".stop-requested").touch()
    def run(self):
        try:
            os.environ.setdefault("SRH_GUI_CONTROL","1")
            if self.kind=="prepare":
                s,_=engine.inputs(self.folder)
                self.prepared,_=engine.execute(s,self.folder/"preparation",pause=True,progress=self.callback,
                                               **{k:self.config[k] for k in engine.SYMBOLIC_KEYS})
            elif self.kind=="local":engine.analyze(self.folder,self.archive,self.callback,self.stop_event.is_set,on_wait=self.wait_changed)
            else:review_case(self.folder,self.config,self.key,self.callback,self.stop_event.is_set,model_entries=self.model_entries,on_wait=self.wait_changed)
        except Exception as exc:self.problem=str(exc) or type(exc).__name__
        finally:self.key=None


TITLES=["工作区","案例材料","符号证据","知识图谱","审查报告","运行全过程","安装环境检查"]
ENG=["WORKSPACE","CASE FILES","SYMBOLIC ANALYSIS","KNOWLEDGE GRAPH","REVIEW REPORT","ACTIVITY","INSTALLATION CHECK"]
SUB=["创建审查案例，或继续查看已归档的分析。","查看原始 C 文件、功能说明和本次分析的输入模型。",
     "核对静态诊断、有界验证结果和符号执行路径。","沿实际检索关系查看审查方法、来源与触发位置。",
     "逐项核对模型结论、修改建议和需求覆盖情况。","查看工具进度、模型的每轮决策、调用参数和实际结果。",
     "核对本机是否具备代码审查所需的五项本地依赖和一个模型服务。"]
PHASE={"prepare":"解析 C 程序结构","cppcheck":"Cppcheck 静态分析","cbmc":"CBMC 有界模型检查","klee":"KLEE 符号执行",
       "translation":"转译路径约束","report":"生成符号报告","knowledge":"检索知识图谱","publish":"保存检索证据"}


class Window(QMainWindow):
    def __init__(self):
        super().__init__();self.setWindowTitle("AutoMIL · 汽车电控代码审查工作站");self.resize(1400,860);self.setMinimumSize(960,620)
        self.setWindowIcon(icon("mark","#14675e",32));self.setAcceptDrops(True)
        self.folder=None;self.pending_archive=None;self.worker=None;self.key="";self.plan={};self.closing=False
        self.return_page=None;self.opened_examples=set()
        self.archive_valid=False;self.confirmed_model=None
        self.prefs=engine.CASES/"settings.json";self.config=engine.analysis_settings()
        root=QWidget();self.setCentralWidget(root);base=QHBoxLayout(root);base.setContentsMargins(0,0,0,0);base.setSpacing(0)
        rail=QFrame();rail.setObjectName("rail");rail.setFixedWidth(183);base.addWidget(rail);nav=column(rail,13,6)
        nav.addSpacing(12)
        mark=QLabel();mark.setPixmap(icon("mark","#93dcc6",32).pixmap(32,32))
        nav.addLayout(row(mark,label("AutoMIL","brand"),None));nav.addWidget(label("汽车电控代码审查","railsub"));nav.addSpacing(36)
        self.nav=[]
        for i,(title,glyph) in enumerate(zip(TITLES,("home","file","wave","graph","report","clock","settings"))):
            if i==6:nav.addStretch()
            if i in (0,1,5):
                if i:nav.addSpacing(14)
                nav.addWidget(label({0:"工作站",1:"案例审查",5:"追溯"}[i],"railgroup"))
            b=button("  "+title,lambda _,k=i:self.navigate(k));b.setObjectName("nav");b.setCheckable(True)
            b.setIcon(icon(glyph));b.setIconSize(QSize(20,20));nav.addWidget(b);self.nav.append(b)
        self.settings_btn=button("  分析参数",self.options);self.settings_btn.setObjectName("nav");self.settings_btn.setIcon(icon("settings"));nav.addWidget(self.settings_btn)
        body=QWidget();body.setObjectName("body");base.addWidget(body,1);outer=column(body,0,0)
        top=QFrame();top.setObjectName("top");top.setFixedHeight(61);outer.addWidget(top);tb=QHBoxLayout(top);tb.setContentsMargins(22,0,20,0)
        self.case_title=label("审查工作站","section");tb.addWidget(self.case_title)
        self.badge=label("未打开案例","badge");tb.addWidget(self.badge,0,Qt.AlignmentFlag.AlignVCenter);tb.addStretch()
        self.local_btn=button("运行本地分析",self.run_local);self.cloud_btn=button("运行模型审查",self.run_cloud,True)
        self.cancel_btn=button("停止运行",self.stop);self.cancel_btn.hide()
        self.menu_btn=QToolButton();self.menu_btn.setText("案例  ▾");self.menu_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu=QMenu(self);self.menu_btn.setMenu(self.menu);self.menu.addAction("新建案例…",self.new)
        self.menu.addAction("打开历史案例",lambda:self.navigate(0));self.menu.addAction("打开电池冷却示例",self.demo)
        self.menu.addSeparator();self.dir_action=self.menu.addAction("打开本案例目录",self.open_dir)
        self.presentation=self.menu.addAction("全屏演示");self.presentation.setShortcut(QKeySequence("F11"))
        self.presentation.triggered.connect(self.fullscreen);self.addAction(self.presentation)
        for w in (self.local_btn,self.cloud_btn,self.cancel_btn,self.menu_btn):tb.addWidget(w)
        main=QWidget();outer.addWidget(main,1);m=column(main,22,7)
        self.overline=label("","over");self.heading=label("","heading");self.desc=label()
        m.addWidget(self.overline);m.addWidget(self.heading);m.addWidget(self.desc);m.addSpacing(7)
        self.pages=QStackedWidget();m.addWidget(self.pages,1)
        self.home=self.home_page();self.files=self.file_page();self.evidence=Evidence();self.knowledge=Knowledge();self.report=Report()
        self.log_page=self.activity_page()
        self.tools=ToolPage();self.tools.saved.connect(self.tool_settings_saved)
        self.install_hint.setVisible(not self.tools.ready)
        self.tools.checked.connect(lambda ready:self.install_hint.setVisible(not ready))
        for page in (self.home,self.files,self.evidence,self.knowledge,self.report,self.log_page,self.tools):self.pages.addWidget(page)
        self.evidence.source.connect(lambda n:self.go("S",n));self.knowledge.anchor.connect(self.go);self.report.anchor.connect(self.go)
        self.report.reference.connect(self.open_reference)
        self.bar=self.statusBar();self.bar.setSizeGripEnabled(True)
        self.status_label=label("就绪");self.bar.addWidget(self.status_label,1)
        self.progress=QProgressBar();self.progress.setFixedSize(125,9);self.progress.setRange(0,0);self.progress.hide()
        self.bar.addPermanentWidget(self.progress);self.bar.addPermanentWidget(label("本地工作区  "))
        self.timer=QTimer(self);self.timer.setInterval(800);self.timer.timeout.connect(self.refresh_log)
        self.shortcuts=[QShortcut(QKeySequence("Ctrl+N"),self,activated=self.new),
                        QShortcut(QKeySequence("Ctrl+,"),self,activated=self.options),
                        QShortcut(QKeySequence("Alt+Left"),self,activated=self.back)]
        self.refresh_history();self.navigate(0);self.controls()
    def home_page(self):
        w=QWidget();lay=column(w,0,14)
        self.install_hint=QFrame();self.install_hint.setObjectName("panel")
        hint=QHBoxLayout(self.install_hint)
        hint.addWidget(label("首次使用本机工作站，请先确认安装环境。"));hint.addStretch()
        hint.addWidget(button("查看安装环境",lambda:self.navigate(6)));lay.addWidget(self.install_hint)
        lay.addWidget(Pipeline(),2)
        self.home_section=label("最近案例","section");self.home_refresh=button("刷新",self.refresh_history)
        self.home_new=button("＋  新建案例",self.new,True)
        toolbar=row(self.home_section,None,self.home_refresh,self.home_new)
        lay.addLayout(toolbar)
        self.recent=table(["案例 / 原始源码","创建时间","本地分析","模型报告"],0)
        self.recent.doubleClicked.connect(self.open_selected)
        self.landing=QStackedWidget();lay.addWidget(self.landing,4);self.landing.addWidget(self.recent)
        empty=QFrame();empty.setObjectName("panel");self.landing.addWidget(empty);e=column(empty,22,12);e.addStretch()
        sym=QLabel();sym.setPixmap(icon("file","#44776e",36).pixmap(36,36));e.addWidget(sym,0,Qt.AlignmentFlag.AlignHCenter)
        for text,style in (("导入第一份审查案例","section"),("将 C 源文件与功能说明拖到此处，或从电脑中选择文件。","muted")):
            e.addWidget(label(text,style),0,Qt.AlignmentFlag.AlignHCenter)
        self.import_button=button("选择案例文件…",self.new,True)
        e.addWidget(self.import_button,0,Qt.AlignmentFlag.AlignHCenter);e.addStretch()
        self.home_hint=label();self.home_hint.setWordWrap(True)
        self.open_recent=button("打开所选案例",self.open_selected);lay.addLayout(row(self.home_hint,None,self.open_recent))
        return w
    def file_page(self):
        w=QWidget();lay=column(w);self.return_btn=button("‹  返回上一视图    Alt+←",self.back)
        self.return_btn.hide();lay.addLayout(row(self.return_btn,None))
        self.material_tabs=QTabWidget();lay.addWidget(self.material_tabs)
        self.source=SourceView();self.source.dropped.connect(lambda p:self.new(paths=[Path(p)]))
        self.source.view.setFont(QFont("Consolas",11));self.material_tabs.addTab(self.source,"原始源码")
        self.doc=QPlainTextEdit();self.doc.setReadOnly(True);self.material_tabs.addTab(self.doc,"功能说明")
        model_page=QWidget();v=column(model_page,10)
        self.edit_inputs=button("调整输入与观测…",self.prepare_inputs);v.addLayout(row(label("分析模型","section"),None,self.edit_inputs))
        self.model=browser();v.addWidget(self.model,1);self.material_tabs.addTab(model_page,"分析入口与变量")
        return w
    def activity_page(self):
        w=QWidget();lay=column(w)
        self.log=QPlainTextEdit();self.log.setReadOnly(True);self.log.setFont(QFont("Consolas",10))
        self.timeline=Timeline();self.logtabs=QTabWidget()
        self.logtabs.addTab(self.timeline,"运行全过程");self.logtabs.addTab(self.log,"本地操作日志")
        lay.addWidget(self.logtabs);return w
    def navigate(self,i):
        if i not in (0,6) and self.folder is None:i=0
        self.pages.setCurrentIndex(i);self.overline.setText(ENG[i]);self.heading.setText(TITLES[i]);self.desc.setText(SUB[i])
        for k,b in enumerate(self.nav):b.setChecked(i==k)
        if i==0:self.refresh_history()
        if i==5:self.refresh_log()
        if i==3:QTimer.singleShot(0,self.knowledge.scene.fit)
    def refresh_history(self):
        self.recent_cases=[(f,m) for f,m in engine.history() if not m.get("acceptance") or f in self.opened_examples]
        fill(self.recent,[(m["source"],m["created"][:19].replace("T"," "),self.state(m),
                           "已生成" if (f/"latest_review.json").exists() else "—") for f,m in self.recent_cases])
        self.home_hint.setWordWrap(False);self.home_hint.setText("双击案例可继续查看。")
        self.open_recent.setEnabled(bool(self.recent_cases) and not self.worker)
        self.open_recent.setVisible(bool(self.recent_cases))
        self.home_section.setText("最近案例" if self.recent_cases else "案例材料")
        for widget in (self.home_refresh,self.home_new,self.home_hint):widget.setVisible(bool(self.recent_cases))
        self.landing.setCurrentIndex(0 if self.recent_cases else 1)
    @staticmethod
    def state(m):
        v=m.get("tool_status") if m.get("status")=="analyzed" else m.get("status")
        if v=="analyzing":return "尚未归档"
        return STATE.get(v,v or "—")
    def open_selected(self,*_):
        i=self.recent.currentRow()
        if not self.worker and 0<=i<len(self.recent_cases):
            f=self.recent_cases[i][0];self.open_case(f,4 if (f/"latest_review.json").exists() else 1)
    def fail(self,exc):QMessageBox.warning(self,"操作未完成",str(exc))
    def new(self,*_,paths=()):
        if self.worker:return
        dlg=NewCase(self,paths,self.config)
        if dlg.exec()!=QDialog.DialogCode.Accepted:return
        try:
            self.open_case(dlg.folder,5)
            if dlg.auto.isChecked():self.start_review()
        except (OSError,ValueError,KeyError) as exc:self.fail(exc)
    def demo(self):
        if self.worker:return
        try:
            src,doc=engine.sha(engine.SAMPLE.read_bytes()),engine.sha(engine.SPEC.read_bytes())
            for f,m in engine.history():
                if m["source_sha256"]==src and m["spec_sha256"]==doc and (f/"latest_review.json").exists():
                    self.opened_examples.add(f);self.open_case(f,2);return
            a=engine.sample_archive()
            f=engine.new_case(engine.SAMPLE,engine.SPEC,self.config,archive=a)
            self.open_case(f)
            if a:self.run_local()
        except (OSError,ValueError,KeyError) as exc:self.fail(exc)
    def open_case(self,folder,page=1):
        try:
            s,d=engine.inputs(folder);meta=engine.read(folder/"case.json")
            bundle=folder
            latest=engine.read(folder/"latest_review.json") if (folder/"latest_review.json").is_file() else {}
            if latest.get("archive"):bundle=folder/"reviews"/latest["directory"]
            location=latest.get("archive") or meta.get("archive")
            a=Path(location) if location else None
            plan,ev={},{};archive_error=""
            if a:
                try:plan,ev,_=engine.checked_archive(a,s)
                except (OSError,ValueError,KeyError) as exc:
                    archive_error=str(exc);a=None
            elif (folder/"input_plan.json").is_file():plan=engine.read(folder/"input_plan.json")
            elif meta.get("preflight",{}).get("plan"):plan=engine.read(folder/meta["preflight"]["plan"])
            self.source.load(s,a,plan);self.doc.setPlainText("\n".join(f"D{i:03}   {line}" for i,line in enumerate(d.read_text(encoding="utf-8-sig").splitlines(),1)))
            self.evidence.load(a,plan,ev);self.knowledge.load(bundle if (bundle/"retrieval.json").exists() else None);self.report.load(folder)
            self.folder=folder;self.meta=meta;self.plan=plan;self.return_page=None;self.return_btn.hide()
            self.archive_valid=a is not None
            self.pending_archive=Path(meta["requested_archive"]) if meta.get("requested_archive") else None
            self.case_title.setText(self.case_title.fontMetrics().elidedText(meta["source"],Qt.TextElideMode.ElideMiddle,280))
            self.case_title.setToolTip(str(s));self.badge.setText(self.state(meta))
            inspect_text(self.model,"本次分析模型",[
                ("程序入口"," → ".join(v for k in ("init","step") if (v:=plan.get("entry",{}).get(k))) or plan.get("entry",{}).get("kind")),
                ("C11 编译检查",(meta.get("compile_check") or {}).get("diagnostics") or
                 ("通过" if "compile_check" in meta else "历史案例未记录")),
                ("符号变量及状态","\n".join(f"{k}   ·   {v['mode']}" for k,v in plan.get("selection",{}).items())),
                ("KLEE 输出观测","\n".join(o["name"] + ("（返回值）" if o["role"] == "return" else "")
                                         for o in plan.get("observation_candidates", []) if o["id"] in plan.get("observations", []))),
                ("实际分析参数",plan.get("budget")),("归档",str(a) if a else "运行本地分析后显示模型与证据。"),
                ("待处理情况",plan.get("blockers"))])
            self.refresh_log();self.navigate(page);self.controls()
            self.status_label.setText(("已复用同源符号归档" if meta.get("reused") else "案例已打开")+"    ·    "+folder.name)
            if archive_error:
                self.badge.setText("符号归档失效");self.status_label.setText("原符号归档不可用，重新运行本地分析可恢复。")
                self.status_label.setToolTip(archive_error)
            else:
                self.status_label.setToolTip("")
                warnings=(meta.get("compile_check") or {}).get("warnings",0)
                if warnings:self.status_label.setText(f"C11 编译通过 · {warnings} 条警告，可在「案例材料 → 分析入口与变量」查看。")
        except (OSError,ValueError,KeyError) as exc:self.fail(exc)
    def options(self):
        if self.worker:return
        dlg=Options(self,self.config)
        if dlg.exec()==QDialog.DialogCode.Accepted:
            self.config=dlg.values()
            engine.CASES.mkdir(parents=True,exist_ok=True);engine.save_json(self.prefs,dict(self.config,workflow_version=2))
            self.status_label.setText("参数已保存，下次运行时生效。")
    def tool_settings_saved(self):
        self.key=self.tools.session_key
        self.controls()
    def model_destination(self):
        return ("本机模型服务 "+self.tools.entries["local_url"] if self.tools.entries["provider"]=="local"
                else "DeepSeek 官方 API")
    def controls(self):
        busy=self.worker is not None;active=self.folder is not None
        analyzed=active and self.archive_valid and self.meta.get("status")=="analyzed"
        for i,b in enumerate(self.nav):b.setEnabled((not busy) if i==6 else (i==0 or active))
        self.tools.setEnabled(not busy)
        self.local_btn.setVisible(active);self.cloud_btn.setVisible(active)
        self.local_btn.setEnabled(active and not busy);self.cloud_btn.setEnabled(active and not busy)
        self.cloud_btn.setText("重新运行完整审查" if analyzed else "运行完整审查")
        self.local_btn.setText("重新运行本地分析" if analyzed else "运行本地分析")
        self.cloud_btn.setToolTip("使用"+self.model_destination()+"审查本案例")
        self.cancel_btn.setVisible(busy);self.cancel_btn.setEnabled(busy);self.settings_btn.setEnabled(not busy)
        self.menu_btn.setEnabled(not busy);self.dir_action.setEnabled(active)
        self.home_new.setEnabled(not busy);self.import_button.setEnabled(not busy)
        self.edit_inputs.setEnabled(active and not busy and (analyzed or not self.pending_archive))
        self.progress.setVisible(busy)
    def run_local(self):
        if not self.folder or self.worker:return
        try:
            archive=self.pending_archive
            if self.meta["status"]!="ready":
                s,d=engine.inputs(self.folder);f=engine.new_case(s,d,self.config);self.open_case(f);archive=None
            else:
                if (self.folder/"input_plan.json").is_file() and any(self.config[k]!=self.meta["config"].get(k,engine.DEFAULTS[k]) for k in engine.SYMBOLIC_KEYS):
                    raise ValueError("工具参数已变更，请先在“案例材料 → 分析入口与变量”重新确认输入模型。")
                engine.update(self.folder,config=self.config)
            engine.note(self.folder,"开始本地分析")
            self.start("local",archive)
        except (OSError,ValueError) as exc:self.fail(exc)
    def run_cloud(self):
        if self.worker or not self.folder:return
        try:
            engine.toolchain.model_entry(self.tools.entries,self.key)
        except ValueError as exc:
            self.fail(exc);self.navigate(6);return
        if QMessageBox.question(self,"运行完整审查",
              f"将 {self.meta['source']}、功能说明及工具证据交给{self.model_destination()}。模型会选择变量并启动新一轮分析。是否开始？")!=QMessageBox.StandardButton.Yes:return
        self.start_review()
    def start_review(self):
        self.confirmed_model=self.tools.entries.copy()
        self.navigate(5);self.logtabs.setCurrentIndex(0);self.timeline.latest()
        self.start("cloud")
    def start(self,kind,archive=None):
        self.worker=Job(self.folder,kind,self.config.copy(),archive,self.key,self.confirmed_model if kind=="cloud" else None)
        self.worker.step.connect(self.progressed);self.worker.finished.connect(self.finished)
        self.badge.setText({"local":"本地分析中","cloud":"模型审查中","prepare":"解析输入中"}[kind])
        self.status_label.setText("正在运行…");self.controls();self.worker.start();self.timer.start()
    def progressed(self,name):
        message=PHASE.get(name,name);self.status_label.setText(message)
        if name in PHASE:engine.note(self.folder,message)
    def stop(self):
        if self.worker:
            self.worker.stop();self.cancel_btn.setEnabled(False);self.status_label.setText("正在停止，等待当前工具或 API 请求返回…")
    def finished(self):
        job=self.worker;self.worker=None;self.timer.stop();stopped=job.stop_event.is_set()
        if job.kind=="cloud" and job.problem:engine.note(self.folder,"模型审查结束 · "+job.problem)
        self.open_case(self.folder,5 if job.problem else {"local":2,"cloud":4,"prepare":1}[job.kind]);job.deleteLater()
        if self.closing:self.close();return
        if job.kind=="prepare" and not job.problem and not stopped:
            self.edit_plan(job.prepared);return
        if job.problem:
            self.status_label.setText("已停止" if stopped else "运行失败，可在本页查看原因并重试。")
            if not stopped:self.fail(job.problem)
        elif job.kind=="local":
            self.status_label.setText("本地分析结束，可浏览证据或运行模型审查。")
    def prepare_inputs(self):
        if self.worker or not self.folder:return
        if self.meta["status"]!="ready":
            try:
                s,d=engine.inputs(self.folder);self.open_case(engine.new_case(s,d,self.config))
            except (OSError,ValueError) as exc:self.fail(exc);return
        self.start("prepare")
    def edit_plan(self,prepared):
        dlg=QDialog(self);dlg.setWindowTitle("分析入口、输入与输出观测");dlg.resize(950,650);v=column(dlg,14)
        editor=ReviewPage();plan=engine.read(prepared/"plan.json")
        saved=self.folder/"input_plan.json"
        if saved.is_file():
            prior=engine.read(saved)
            if (prior.get("budget")==plan["budget"] and prior.get("implementation")==plan["implementation"]
                    and prior.get("source_sha256")==plan["source_sha256"]):
                plan=prior
        editor.load(plan);v.addWidget(editor,1)
        editor.source_line.connect(lambda n:(dlg.reject(),self.go("S",n)))
        def save():
            try:
                edited=engine.read(editor.save_copy(prepared));engine.save_json(saved,edited)
                engine.update(self.folder,config=self.config);engine.note(self.folder,"已确认入口、输入与输出观测");dlg.accept()
            except (OSError,ValueError) as exc:self.fail(exc)
        v.addLayout(row(None,button("取消",dlg.reject),button("应用到本案例",save,True)))
        if dlg.exec()==QDialog.DialogCode.Accepted:
            self.open_case(self.folder);self.material_tabs.setCurrentIndex(2)
    def refresh_log(self):
        if not self.folder:return
        path=self.folder/"activity.txt";self.log.setPlainText(path.read_text(encoding="utf8") if path.exists() else "案例已创建。")
        self.log.moveCursor(QTextCursor.MoveOperation.End)
        self.timeline.load(self.folder,self.worker.active_wait if self.worker else None)
    def go(self,prefix,line):
        if self.pages.currentIndex()!=1:self.return_page=self.pages.currentIndex()
        self.return_btn.setVisible(self.return_page is not None)
        self.navigate(1)
        if prefix=="S":
            self.material_tabs.setCurrentIndex(0);self.source.files.setCurrentIndex(0);self.source.go_line(line)
        else:
            self.material_tabs.setCurrentIndex(1)
            cursor=QTextCursor(self.doc.document().findBlockByNumber(line-1));cursor.select(QTextCursor.SelectionType.LineUnderCursor)
            self.doc.setTextCursor(cursor);self.doc.centerCursor()
    def back(self):
        if self.return_page is not None:
            previous=self.return_page;self.return_page=None;self.return_btn.hide();self.navigate(previous)
    def open_reference(self,kind,ref):
        if kind=="evidence_refs" and self.evidence.locate(ref):self.navigate(2)
        elif kind=="knowledge_refs" and self.knowledge.locate(ref):self.navigate(3)
        elif self.report.dest and (self.report.dest/"references.json").is_file() and ref in (index:=engine.read(self.report.dest/"references.json")):
            dlg=QDialog(self);dlg.setWindowTitle("报告引用 · "+ref);dlg.resize(820,580)
            view=browser();inspect_text(view,ref,[("归档内容",index[ref])]);column(dlg,12).addWidget(view);dlg.exec()
        else:self.status_label.setText("未在本次检索中找到引用："+ref)
    def fullscreen(self):
        if self.isFullScreen():self.showNormal()
        else:self.showFullScreen()
        self.presentation.setText("退出全屏演示" if self.isFullScreen() else "全屏演示")
    def open_dir(self):
        if self.folder:QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder)))
    def dragEnterEvent(self,e):
        if not self.worker and e.mimeData().hasUrls() and any(u.toLocalFile().lower().endswith((".c",".txt",".md")) for u in e.mimeData().urls()):e.acceptProposedAction()
    def dropEvent(self,e):
        paths=[Path(u.toLocalFile()) for u in e.mimeData().urls() if u.isLocalFile()]
        if not self.worker:self.new(paths=paths)
    def closeEvent(self,e):
        if self.tools.worker:
            if not self.tools.worker.isInterruptionRequested():
                self.tools.worker.requestInterruption();self.tools.worker.finished.connect(self.close)
            e.ignore();return
        if self.worker:
            if QMessageBox.question(self,"运行尚未结束","停止当前运行，并在工具退出后关闭工作站？")==QMessageBox.StandardButton.Yes:
                self.closing=True;self.stop()
            e.ignore()
        else:e.accept()


def main():
    import sys
    app=QApplication(sys.argv);app.setApplicationName("AutoMIL");setup(app)
    win=Window();win.show()
    if len(sys.argv)==2 and (Path(sys.argv[1])/"case.json").is_file():win.open_case(Path(sys.argv[1]))
    return app.exec()
