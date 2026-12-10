"""Window orchestration for the independent local symbolic review workbench."""
import json
import sys
import time
from pathlib import Path

from PyQt6.QtCore import QProcess, QProcessEnvironment, Qt, QTimer
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QProgressBar,
    QSpinBox, QSplitter, QStackedWidget, QVBoxLayout, QWidget,
)

from .results import ResultsPage
from .review import ReviewPage
from .source_view import SourceView
from .ui import OUTPUT, ROOT, STATUS, STYLE, SourceDrop, btn, card, label, mark, open_folder, read_json, row

from ..headless.harness import DEFAULT_DECIMAL_PLACES, DEFAULT_KLEE_SOLVER_SECONDS, MAX_DECIMAL_PLACES, MAX_STEP_CALLS

BUDGET = {"seconds_per_task": 45, "klee_solver_seconds": DEFAULT_KLEE_SOLVER_SECONDS,
          "unwind": 8, "step_calls": 1, "max_tests": 48, "klee_decimal_places": DEFAULT_DECIMAL_PLACES, "symbolic_floats": True}
PAGE_TITLES = ("源码与插装", "入口与变量", "检查报告")
BUDGET_LABELS = {"seconds_per_task": "每项任务时限（秒）", "klee_solver_seconds": "KLEE 单次求解（秒）", "unwind": "CBMC 循环展开",
                 "step_calls": "周期入口调用次数", "max_tests": "KLEE 测试上限", "klee_decimal_places": "KLEE 输入小数位"}


class Workbench(QMainWindow):
    def __init__(self, output=OUTPUT):
        super().__init__()
        self.output = Path(output)
        self.source = self.folder = self.process = None
        self.has_plan = self.has_results = False
        self.inspectable = False
        self.close_after_run = False
        self.follow_run = False
        self.budget = BUDGET.copy()
        self.status = ""
        self.history_paths = []
        self.setWindowTitle("符号推理工作台 · AutoMIL")
        self.setWindowIcon(mark())
        self.setMinimumSize(860, 560)
        screen = self.screen().availableGeometry()
        self.resize(min(1160, screen.width() - 20), min(720, screen.height() - 60))
        base = QWidget()
        base.setObjectName("page")
        self.setCentralWidget(base)
        outer = QVBoxLayout(base)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        top = QFrame()
        top.setObjectName("top")
        bar = QHBoxLayout(top)
        bar.setContentsMargins(10, 4, 10, 5)
        logo = label("")
        logo.setPixmap(self.windowIcon().pixmap(25, 25))
        bar.addWidget(logo)
        bar.addWidget(label("AutoMIL", "brand"))
        bar.addWidget(label(" /   符号推理", "brandMeta"))
        self.toggle_panel = btn("收起侧栏", self.toggle_sidebar, "nav")
        bar.addWidget(self.toggle_panel)
        bar.addStretch()
        self.nav = []
        for i, name in enumerate(PAGE_TITLES):
            item = btn(name, lambda _=False, j=i: self.goto(j), "nav")
            item.setCheckable(True)
            bar.addWidget(item)
            self.nav.append(item)
        outer.addWidget(top)
        area = QVBoxLayout()
        area.setContentsMargins(6, 6, 6, 5)
        area.setSpacing(5)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(5)
        self.panel = self.control_panel()
        self.panel.setMinimumWidth(238)
        self.splitter.addWidget(self.panel)
        self.stack = QStackedWidget()
        self.home = SourceView()
        self.home.dropped.connect(self.use_source)
        self.review = ReviewPage()
        self.review.source_line.connect(self.show_source_line)
        self.review.changed.connect(self.keep_workspace)
        self.results = ResultsPage()
        self.results.source_line.connect(self.show_source_line)
        for page in (self.home, self.review, self.results):
            self.stack.addWidget(page)
        self.splitter.addWidget(self.stack)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([265, 880])
        area.addWidget(self.splitter, 1)
        foot = QFrame()
        foot.setObjectName("footer")
        footer = QHBoxLayout(foot)
        footer.setContentsMargins(8, 4, 6, 4)
        self.state = label("", "chip")
        self.message = label("", "muted", True)
        footer.addWidget(self.state)
        footer.addWidget(self.message, 1)
        self.directory = btn("运行目录", self.open_current)
        self.stop_analysis = btn("停止分析", self.request_stop)
        self.stop_analysis.hide()
        self.primary = btn("", self.act, "primary")
        footer.addWidget(self.directory)
        footer.addWidget(self.stop_analysis)
        footer.addWidget(self.primary)
        area.addWidget(foot)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 0)
        self.progress.hide()
        area.addWidget(self.progress)
        outer.addLayout(area, 1)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.tick)
        self.review_first.toggled.connect(self.refresh)
        self.review_first.toggled.connect(self.keep_workspace)
        QShortcut(QKeySequence.StandardKey.Open, self, activated=self.browse)
        self.show_budget()
        self.history()
        self.goto(0)

    def toggle_sidebar(self):
        hidden = not self.panel.isHidden()
        self.panel.setVisible(not hidden)
        self.toggle_panel.setText("展开侧栏" if hidden else "收起侧栏")

    def control_panel(self):
        page = QWidget()
        groups = QVBoxLayout(page)
        groups.setContentsMargins(0, 0, 0, 0)
        groups.setSpacing(5)
        src, body = card("分析源文件")
        self.drop = SourceDrop()
        self.drop.picked.connect(self.browse)
        self.drop.dropped.connect(self.use_source)
        body.addWidget(self.drop)
        groups.addWidget(src)
        cfg, cfg_body = card()
        self.config_title = label("运行配置", "section")
        self.new_from_run = btn("按此配置新建", self.from_archive)
        cfg_body.addLayout(row(self.config_title, None, self.new_from_run))
        self.settings = {}
        self.recorded_values = {}
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(3)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.float_switch = QCheckBox("符号化浮点输入")
        self.float_switch.setChecked(True)
        self.float_switch.setToolTip("同时控制 KLEE 和 CBMC。关闭后，运行入口的浮点参数默认取 0.0，可在复核时修改。")
        self.float_switch.toggled.connect(lambda enabled: self.set_budget("symbolic_floats", enabled))
        for key, caption in BUDGET_LABELS.items():
            if key == "klee_decimal_places":
                form.addRow(self.float_switch)
            spin = QSpinBox()
            if key == "klee_decimal_places":
                spin.setRange(-1, MAX_DECIMAL_PLACES)
                spin.setSpecialValueText("不限制")
            elif key == "step_calls":
                spin.setRange(1, MAX_STEP_CALLS)
                spin.setToolTip("初始化一次，每次调用重新取入口参数，保留内部状态。源码自带 main 时运行一次。")
            else:
                spin.setRange(1, 2_147_483_647)
            if key == "klee_solver_seconds":
                spin.setToolTip("一次求解查询的时限。KLEE 整轮探索仍使用每项任务时限。")
            spin.setAccessibleName(caption)
            spin.setValue(self.budget[key])
            spin.valueChanged.connect(lambda value, k=key: self.set_budget(k, value))
            self.settings[key] = spin
            value = label("")
            self.recorded_values[key] = value
            form.addRow(caption, row(spin, value))
        cfg_body.addLayout(form)
        self.domain = label("", "muted", True)
        cfg_body.addWidget(self.domain)
        self.review_first = QCheckBox("运行前复核入口与变量")
        self.review_first.setToolTip("可修改初始化参数和运行输入的范围或固定值。入口有歧义时会自动暂停。")
        cfg_body.addWidget(self.review_first)
        groups.addWidget(cfg)
        engines, engine_body = card("分析工具")
        self.tool_states = {}
        for key, name in (("cppcheck", "Cppcheck · 静态检查"), ("cbmc", "CBMC · 有界验证"), ("klee", "KLEE · 符号执行")):
            state = label("待运行", "muted")
            self.tool_states[key] = state
            engine_body.addLayout(row(label(name), None, state))
        groups.addWidget(engines)
        recent, recent_body = card()
        recent_body.addLayout(row(label("最近运行", "section"), None, btn("打开目录…", self.choose_run)))
        self.recent = QListWidget()
        self.recent.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recent.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.recent.setToolTip("双击打开结果或继续复核")
        self.recent.itemActivated.connect(lambda item: self.open_saved(Path(item.data(Qt.ItemDataRole.UserRole))))
        self.recent.setMinimumHeight(36)
        recent_body.addWidget(self.recent, 1)
        groups.addWidget(recent, 1)
        return page

    def history(self, latest=None):
        paths = list(self.history_paths)
        if latest:
            paths.append(latest)
        for root in dict.fromkeys((self.output, ROOT / "results/headless")):
            if root.is_dir():
                paths.extend(p for p in root.iterdir() if p.is_dir() and (p / "plan.json").is_file())
        self.history_paths = sorted({p for p in paths if p.is_dir()}, key=lambda p: p.stat().st_mtime, reverse=True)[:12]
        self.recent.clear()
        for folder in self.history_paths:
            try:
                plan = read_json(folder / "plan.json")
                status = ("stopped" if (folder / "stopped.json").is_file() else
                          read_json(folder / "analysis.json")["status"] if (folder / "analysis.json").is_file()
                          else "awaiting_review" if (folder / "review.json").is_file() else None)
                if not status:
                    continue
                name = Path(plan["original_path"]).name
                stamp = time.strftime("%m-%d %H:%M", time.localtime(folder.stat().st_mtime))
                item = QListWidgetItem(f"{stamp}   {name}" + (" · 已停止" if status == "stopped" else ""))
                item.setData(Qt.ItemDataRole.UserRole, str(folder))
                item.setToolTip(f"{STATUS.get(status, status)}\n{folder}")
                self.recent.addItem(item)
            except (OSError, ValueError, KeyError, TypeError):
                continue

    def goto(self, index):
        if (index == 1 and not self.inspectable) or (index == 2 and not self.has_results):
            return
        if index != self.stack.currentIndex():
            self.keep_workspace()
        self.stack.setCurrentIndex(index)
        for j, widget in enumerate(self.nav):
            widget.setChecked(index == j)
        self.refresh()

    def refresh(self):
        busy = self.process is not None
        self.nav[1].setEnabled(self.inspectable)
        self.nav[2].setEnabled(self.has_results)
        self.directory.setVisible(bool(self.folder))
        idx = self.stack.currentIndex()
        if not self.folder:
            self.config_title.setText("下次运行配置" if busy else "运行配置")
        ready = self.source and self.source.is_file()
        self.primary.setEnabled(True)
        if self.folder and (idx == 0 or (idx == 1 and not self.has_plan)):
            self.state.setText(STATUS.get(self.status, self.status))
            self.message.setText("查看此次运行的源码与输入设置。")
            self.primary.setText("继续复核" if self.has_plan else "查看检查报告")
        elif idx == 0:
            self.state.setText("就绪" if ready else "待选择")
            self.message.setText("使用当前配置分析选中的源文件。" if ready else "选择一个 C 源文件即可开始。")
            self.primary.setText(("准备复核" if self.review_first.isChecked() else "开始分析") if ready else "选择 C 文件…")
        elif idx == 1:
            blocked = bool(self.review.plan["blockers"])
            self.state.setText("有分析限制" if blocked else "待复核")
            self.message.setText("可继续获取静态检查结果。" if blocked else "确认入口、变量和必要的固定值后继续。")
            self.primary.setText("查看现有结果" if blocked and self.has_results else
                                 "运行静态检查" if blocked else "确认并运行")
        else:
            self.state.setText(STATUS.get(self.status, self.status))
            self.message.setText(self.source.name if self.source else "")
            self.primary.setText("继续复核" if self.has_plan else "查看运行源码")
        starts_job = (idx == 0 and not self.folder and ready) or (
            idx == 1 and self.has_plan and not (self.review.plan["blockers"] and self.has_results))
        self.primary.setToolTip("")
        if busy:
            if starts_job:
                self.primary.setEnabled(False)
                self.primary.setText("等待当前任务完成")
                self.primary.setToolTip("一次运行一个分析任务。可以继续查看结果或配置下一次分析。")
            self.state.setText("● 运行中")
            self.tick()

    def keep_workspace(self, *_):
        if self.process is not None:
            self.follow_run = False

    def set_budget(self, key, value):
        if not self.folder:
            self.keep_workspace()
            self.budget[key] = value
            if key in ("symbolic_floats", "klee_decimal_places"):
                self.show_domain(self.budget["klee_decimal_places"])

    def show_domain(self, n):
        enabled = self.float_switch.isChecked()
        self.settings["klee_decimal_places"].setEnabled(enabled)
        if not enabled:
            self.domain.setText("运行入口浮点参数取固定值")
        elif n is None:
            self.domain.clear()
        elif n < 0:
            self.domain.setText("浮点输入使用原始精度")
        else:
            self.domain.setText(f"输入间隔 {10 ** -n:.{n}f}")

    def show_budget(self, recorded=None):
        archived = recorded is not None
        if archived:
            recorded = {"step_calls": 1, **recorded}
        if archived and "klee_decimal_places" in recorded and recorded["klee_decimal_places"] is None:
            recorded = {**recorded, "klee_decimal_places": -1}
        if archived and "klee_solver_seconds" not in recorded and "seconds_per_task" in recorded:
            recorded = {**recorded, "klee_solver_seconds": min(recorded["seconds_per_task"], DEFAULT_KLEE_SOLVER_SECONDS)}
        self.archived_budget = recorded
        values = recorded if archived else self.budget
        self.float_switch.setEnabled(not archived)
        self.float_switch.setChecked(values.get("symbolic_floats", True))
        self.config_title.setText("本次运行配置" if archived else "运行配置")
        self.new_from_run.setVisible(archived)
        self.new_from_run.setEnabled(bool(self.source and self.source.is_file()))
        self.new_from_run.setToolTip("使用原文件当前位置的源码，复制已记录的预算，新建一次分析。")
        self.review_first.setVisible(not archived)
        for key, spin in self.settings.items():
            value = self.recorded_values[key]
            if archived:
                n = recorded.get(key)
                if key == "klee_decimal_places" and not self.float_switch.isChecked():
                    value.setText("不适用")
                else:
                    value.setText("未记录" if n is None else "不限制" if key == "klee_decimal_places" and n < 0 else str(n))
            else:
                spin.setValue(self.budget[key])
            spin.setVisible(not archived)
            value.setVisible(archived)
        self.show_domain((recorded if archived else self.budget).get("klee_decimal_places"))

    def from_archive(self):
        if self.folder and self.source and self.source.is_file():
            self.budget = {k: self.archived_budget.get(k) if self.archived_budget.get(k) is not None else v
                           for k, v in BUDGET.items()}
            self.use_source(self.source)

    def browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择 C 源文件", str(self.source.parent if self.source else ROOT/"CodePack1"),
                                               "C 源文件 (*.c *.C)")
        if path:
            self.use_source(Path(path))

    def use_source(self, src):
        if not src.is_file() or src.suffix.lower() != ".c":
            self.error("请选择存在的 .c 源文件。")
            return
        self.keep_workspace()
        self.source = src.resolve()
        self.folder = None
        self.has_plan = self.has_results = self.inspectable = False
        self.status = ""
        self.home.load(self.source)
        self.drop.set_source(self.source)
        self.show_budget()
        for state in self.tool_states.values():
            state.setText("待运行")
        self.goto(0)

    def show_source_line(self, line):
        self.goto(0)
        self.home.files.setCurrentIndex(0)
        self.home.go_line(line)

    def choose_run(self):
        folder = QFileDialog.getExistingDirectory(self, "选择包含 plan.json 的运行目录", str(ROOT / "results"))
        if folder:
            self.open_saved(Path(folder))

    def open_current(self):
        if self.folder:
            open_folder(self.folder)

    def open_saved(self, folder):
        try:
            plan = read_json(folder / "plan.json")
            if (folder / "stopped.json").is_file():
                self.message.setText("本次分析已停止，已打开保留的运行文件。")
                open_folder(folder)
                return True
            src = Path(plan["original_path"])
            checkpoint = (folder / "checkpoint.json").is_file() and (folder / "review.json").is_file()
            has_results = (folder / "analysis.json").is_file()
            has_plan = checkpoint and plan.get("schema") == "c-review-plan/2"
            if not (has_results or has_plan):
                raise ValueError("此目录没有可打开的结果或新版复核计划。")
            if has_results:
                summary = self.results.load(folder, plan)
            inspectable = plan.get("schema") == "c-review-plan/2"
            if has_plan:
                editable = read_json(folder / "review.json")["plan"]
                if editable not in {"plan.json", "review_plan.json"}:
                    raise ValueError("复核文件名无效。")
                self.review.load(read_json(folder / editable))
            elif inspectable:
                self.review.load(plan, readonly=True)
        except (OSError, ValueError, KeyError, TypeError, IndexError) as ex:
            self.error(f"无法读取运行目录 {folder}\n{ex}")
            return False
        self.source, self.folder = src, folder
        self.keep_workspace()
        self.has_plan, self.has_results = has_plan, has_results
        self.inspectable = inspectable
        self.status = summary["status"] if has_results else "awaiting_review"
        self.drop.set_source(src)
        self.home.load(src, folder, plan)
        self.show_budget(plan.get("budget") or {})
        for key, state in self.tool_states.items():
            code = summary.get("tools", {}).get(key) if has_results else "awaiting_review"
            state.setText(STATUS.get(code, code) if code else "未记录")
        self.history(folder)
        self.goto(1 if has_plan and self.status == "awaiting_review" else 2)
        return True

    def act(self):
        idx = self.stack.currentIndex()
        if self.folder and idx == 0:
            self.goto(1 if self.has_plan else 2)
        elif idx == 2:
            self.goto(1 if self.has_plan else 0)
        elif idx == 1:
            if not self.has_plan:
                self.goto(2)
                return
            if self.review.plan["blockers"] and self.has_results:
                self.goto(2)
                return
            try:
                path = self.review.save_copy(self.folder)
            except (ValueError, TypeError, OverflowError, OSError) as ex:
                self.error(str(ex))
                return
            self.start("resume", path)
        elif not self.source or not self.source.is_file():
            self.browse()
        else:
            self.start("prepare" if self.review_first.isChecked() else "run", self.source)

    def start(self, action, path):
        if self.process is not None:
            return
        process = QProcess(self)
        self.process = process
        self.action = action
        self.running_name = self.source.name
        self.running_stage = "解析入口与变量"
        self.running_folder = None
        self.stop_requested = False
        self.stop_analysis.setText("停止分析")
        self.stop_analysis.setEnabled(True)
        self.stop_analysis.show()
        self.stderr_tail = b""
        self.worker_errors = []
        self.follow_run = True
        self.state.setStyleSheet("background:#fff0cd; color:#754800;")
        self.started = time.monotonic()
        python = Path(sys.executable)
        if python.name.lower() == "python.exe" and python.with_name("pythonw.exe").is_file():
            # QProcess supplies pipes for progress and errors. The worker needs no console.
            python = python.with_name("pythonw.exe")
        args = ["-m", "symbolic_reasoning.headless", action, str(path), "--out", str(self.output), "--progress"]
        if action != "resume":
            args += ["--seconds", str(self.budget["seconds_per_task"]), "--unwind", str(self.budget["unwind"]),
                     "--step-calls", str(self.budget["step_calls"]),
                     "--max-tests", str(self.budget["max_tests"]), "--klee-solver-seconds", str(self.budget["klee_solver_seconds"])]
            if not self.budget["symbolic_floats"]:
                args.append("--no-symbolic-floats")
            elif self.budget["klee_decimal_places"] >= 0:
                args += ["--klee-decimal-places", str(self.budget["klee_decimal_places"])]
            else:
                args.append("--klee-native-precision")
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("SRH_GUI_CONTROL", "1")
        process.setProcessEnvironment(env)
        process.setWorkingDirectory(str(ROOT))
        process.readyReadStandardError.connect(self.read_progress)
        process.errorOccurred.connect(self.process_error)
        process.finished.connect(self.finished)
        self.progress.show()
        self.timer.start()
        self.refresh()
        process.start(str(python), args)

    def tick(self):
        if self.process is not None:
            elapsed = int(time.monotonic() - self.started)
            title = "正在停止分析" if self.stop_requested else self.running_stage
            self.message.setText(f"{self.running_name}  ·  {title}  ·  {elapsed // 60:02d}:{elapsed % 60:02d}")

    def request_stop(self):
        if self.process is None:
            return
        self.stop_requested = True
        self.stop_analysis.setText("正在停止…")
        self.stop_analysis.setEnabled(False)
        if self.running_folder:
            (self.running_folder / ".stop-requested").touch()
        self.tick()

    def read_progress(self):
        data = self.stderr_tail + bytes(self.process.readAllStandardError())
        *lines, self.stderr_tail = data.split(b"\n")
        stages = {"cppcheck": "Cppcheck 静态检查", "cbmc": "CBMC 有界验证", "klee": "KLEE 符号执行",
                  "translation": "翻译路径约束", "report": "保存报告"}
        for line in lines:
            if line.startswith(b"SRH_PROGRESS "):
                event = json.loads(line[len(b"SRH_PROGRESS "):])
                if event[0] == "folder":
                    self.running_folder = Path(event[1])
                    if self.stop_requested:
                        self.request_stop()
                    continue
                self.running_stage = stages.get(event[0], event[0])
                if event[0] == "translation" and len(event) == 4:
                    self.running_stage += f" {event[1]}/{event[2]} · {event[3]}"
            else:
                self.worker_errors.append(line)
        self.tick()

    def clear_process(self):
        self.timer.stop()
        self.progress.hide()
        self.stop_analysis.hide()
        self.process.deleteLater()
        self.process = None
        self.state.setStyleSheet("")
        self.refresh()

    def process_error(self, error):
        if self.process and error == QProcess.ProcessError.FailedToStart:
            reason = self.process.errorString()
            self.clear_process()
            self.error(reason)
            if self.close_after_run:
                self.close()

    def finished(self, code, exit_status):
        if not self.process:
            return
        out = bytes(self.process.readAllStandardOutput()).decode("utf8", errors="replace").strip()
        self.read_progress()
        err = b"\n".join([*self.worker_errors, self.stderr_tail]).decode("utf8", errors="replace").strip()
        self.clear_process()
        try:
            if exit_status != QProcess.ExitStatus.NormalExit or code not in {0, 2}:
                try:
                    reason = json.loads(err)["reason"]
                except (KeyError, TypeError, ValueError):
                    reason = err or out or f"进程退出码 {code}"
                raise ValueError(reason)
            result = json.loads(out)
            folder = Path(result["folder"])
            if result.get("status") == "stopped":
                self.history(folder)
                self.message.setText(f"{self.running_name} 已停止，已有文件保存在运行目录。")
            elif self.follow_run:
                self.open_saved(folder)
            else:
                self.history(folder)
                self.message.setText(f"{self.running_name} 已结束，可从最近运行打开。")
        except (OSError, KeyError, ValueError, TypeError) as ex:
            self.error(str(ex))
        if self.close_after_run:
            self.close()

    def error(self, message):
        QMessageBox.warning(self, "符号推理工作台", message)

    def closeEvent(self, event):
        if self.process is not None:
            event.ignore()
            dialog = QMessageBox(self)
            dialog.setWindowTitle("分析仍在运行")
            dialog.setText("停止会保留已生成的文件。也可以让本轮分析在后台完成。")
            stop = dialog.addButton("停止并退出", QMessageBox.ButtonRole.DestructiveRole)
            background = dialog.addButton("后台完成并退出", QMessageBox.ButtonRole.AcceptRole)
            stay = dialog.addButton("返回工作台", QMessageBox.ButtonRole.RejectRole)
            dialog.setDefaultButton(stay)
            dialog.exec()
            if dialog.clickedButton() in (stop, background):
                if self.process is None:
                    event.accept()
                else:
                    self.close_after_run = True
                    if dialog.clickedButton() == stop:
                        self.request_stop()
                    self.hide()
        else:
            super().closeEvent(event)


def main():
    from ..headless.storage import configure_storage
    configure_storage()
    app = QApplication(sys.argv)
    app.setApplicationName("AutoMIL Symbolic Review")
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    window = Workbench()
    window.show()
    if len(sys.argv) > 1:
        path = Path(sys.argv[1]).resolve()
        if path.is_dir():
            window.open_saved(path)
        else:
            window.use_source(path)
    return app.exec()
