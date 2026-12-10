"""Bilingual run reports and the input source preview."""
import hashlib
from html import escape

import z3
from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal
from PyQt6.QtGui import QFontDatabase
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QPlainTextEdit, QStackedWidget, QTabWidget,
    QTextBrowser, QVBoxLayout, QWidget,
)

from ..headless.translation import TRANSLATION_VERSION, translate_path
from ..headless.fp_origins import MARKER, comparison_sites
from ..headless.reports import report_variables
from .reports import render_reports, sample_report
from .ui import btn, label, read_json, row


def read_preview(path, limit=850_000):
    with path.open("rb") as f:
        raw = f.read(limit + 1)
    if b"\0" in raw[:2048]:
        return f"二进制产物  ·  {path.name}\n文件大小  {path.stat().st_size:,} 字节"
    text = raw[:limit].decode("utf-8-sig", errors="replace")
    return text + ("\n\n[界面预览已截取，可在运行目录中查看完整文件。]" if len(raw) > limit else "")


def editor():
    view = QPlainTextEdit()
    view.setReadOnly(True)
    view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
    view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
    view.setStyleSheet('QPlainTextEdit {font-family:Consolas,"Microsoft YaHei UI",monospace;}')
    return view


class ConditionSignals(QObject):
    finished = pyqtSignal(object, object)


class ArchivedConditions(QRunnable):
    def __init__(self, key, script, sample, variables, source=None, source_hash=None):
        super().__init__()
        self.key = key
        self.args = (script, sample, variables)
        self.source, self.source_hash = source, source_hash
        self.signals = ConditionSignals()

    def run(self):
        try:
            sites = None
            if (MARKER in self.args[0] and self.source and self.source.is_file()
                    and hashlib.sha256(self.source.read_bytes()).hexdigest() == self.source_hash):
                sites = comparison_sites(self.source)
            conditions = translate_path(*self.args, sites)
        except (ValueError, OSError, RecursionError, z3.Z3Exception):
            conditions = {}
        self.signals.finished.emit(self.key, conditions)


class ResultsPage(QWidget):
    source_line = pyqtSignal(int)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.language = QComboBox()
        self.language.addItems(["中文", "English"])
        self.language.setAccessibleName("报告语言 / Report language")
        self.tabs.setCornerWidget(self.language)
        overview_page = QWidget()
        overview_layout = QVBoxLayout(overview_page)
        self.overview = self.report_views()
        jumps = row()
        self.jump_buttons = []
        for name, key in (("Cppcheck", "cppcheck"), ("CBMC", "cbmc"), ("KLEE", "klee")):
            jump = btn(name, lambda _=False, anchor=key: self.overview.currentWidget().scrollToAnchor(anchor))
            self.jump_buttons.append(jump)
            jumps.addWidget(jump)
        jumps.addStretch()
        overview_layout.addLayout(jumps)
        overview_layout.addWidget(self.overview, 1)
        self.tabs.addTab(overview_page, "工具报告总览")
        sample_page = QWidget()
        self.tabs.addTab(sample_page, "KLEE 测试用例")
        sample_layout = QVBoxLayout(sample_page)
        self.sample_bar = QWidget()
        self.sample_label = label("")
        self.picker = QComboBox()
        self.previous = btn("‹", lambda: self.picker.setCurrentIndex(self.picker.currentIndex() - 1))
        self.next = btn("›", lambda: self.picker.setCurrentIndex(self.picker.currentIndex() + 1))
        self.position = label("", "muted")
        self.open_smt = btn("", self.show_smt)
        self.sample_bar.setLayout(row(self.sample_label, self.previous, self.picker, self.next,
                                      self.position, None, self.open_smt))
        sample_layout.addWidget(self.sample_bar)
        self.sample_views = self.report_views()
        sample_layout.addWidget(self.sample_views, 1)
        self.samples = []
        self.cache = {}
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.request_id = 0
        self.active_script = None
        self.language.currentIndexChanged.connect(self.change_language)
        self.picker.currentIndexChanged.connect(self.select_sample)
        self.change_language(0)

    def report_views(self):
        views = QStackedWidget()
        for _ in range(2):
            view = QTextBrowser()
            view.setOpenLinks(False)
            view.anchorClicked.connect(self.follow_line)
            view.document().setDocumentMargin(10)
            view.document().setDefaultStyleSheet(
                "h2 {color:#173748; margin:0 0 5px;} "
                "h3 {color:#096e64; margin:9px 0 3px;} "
                "h4 {color:#395668; margin:5px 0 2px;} p {margin:2px 0;} a:link {color:#116b78;}"
            )
            views.addWidget(view)
        return views

    def follow_line(self, url):
        if url.scheme() == "source-line" and url.path().isdigit():
            self.source_line.emit(int(url.path()))

    def load(self, folder, plan):
        summary = read_json(folder / "analysis.json")
        evidence = read_json(folder / "evidence.json")
        self.pool.clear()
        self.cache.clear()
        for i, report in enumerate(render_reports(summary, evidence, plan)):
            self.overview.widget(i).setHtml(report)
        klee = evidence["tools"]["klee"]
        self.samples = sorted(klee.get("samples", []), key=lambda row: row["test"])
        self.empty_reason = klee.get("reason") or ""
        self.folder = folder.resolve()
        self.plan = plan
        self.hashes = evidence.get("artifacts_sha256", {})
        self.variables = report_variables(plan)
        self.picker.blockSignals(True)
        self.picker.clear()
        self.picker.addItems([s["test"] for s in self.samples])
        self.picker.blockSignals(False)
        self.sample_bar.setVisible(bool(self.samples))
        self.tabs.setCurrentIndex(0)
        self.select_sample()
        self.change_language(self.language.currentIndex())
        return summary

    def change_language(self, index):
        zh = index == 0
        self.overview.setCurrentIndex(index)
        self.sample_views.setCurrentIndex(index)
        self.tabs.setTabText(0, "工具报告总览" if zh else "Tool overview")
        title = "KLEE 测试用例" if zh else "KLEE test cases"
        self.tabs.setTabText(1, f"{title} ({len(self.samples)})")
        titles = ("Cppcheck 静态检查", "CBMC 验证与覆盖", "KLEE 运行摘要") if zh else (
            "Cppcheck diagnostics", "CBMC verification and coverage", "KLEE run summary")
        for jump, text in zip(self.jump_buttons, titles):
            jump.setText(text)
        self.sample_label.setText("KLEE 用例" if zh else "KLEE test case")
        self.previous.setText("‹ 上一用例" if zh else "‹ Previous case")
        self.next.setText("下一用例 ›" if zh else "Next case ›")
        self.open_smt.setText("查看此用例的 SMT 约束…" if zh else "View this test’s SMT constraint…")
        self.picker.setAccessibleName(self.sample_label.text())

    def select_sample(self, *_):
        idx = self.picker.currentIndex()
        self.request_id += 1
        self.pool.clear()
        self.previous.setEnabled(idx > 0)
        self.next.setEnabled(0 <= idx < len(self.samples) - 1)
        self.position.setText(f"{idx + 1} / {len(self.samples)}")
        sample = self.samples[idx] if 0 <= idx < len(self.samples) else None
        conditions, remaining = [], None
        self.active_script = None
        message = None
        if sample and sample.get("constraint"):
            name = sample["constraint"]
            path = (self.folder / name).resolve()
            if path.is_relative_to(self.folder) and path.suffix == ".smt2":
                try:
                    raw = path.read_bytes()
                    if name in self.hashes and hashlib.sha256(raw).hexdigest() != self.hashes[name]:
                        message = ("原始约束与归档校验值不符。", "The constraint file differs from its archived hash.")
                    else:
                        self.active_script = raw.decode("utf-8-sig")
                        # Legacy summaries can contain bounds inferred from unrelated
                        # comparisons. Re-read their SMT rather than displaying them.
                        saved = sample if sample.get("input_projection_version") == TRANSLATION_VERSION else self.cache.get(idx)
                        if saved is not None:
                            conditions = saved.get("symbolic_input_constraints", [])
                            remaining = saved.get("raw_conjuncts")
                        else:
                            worker = ArchivedConditions((self.request_id, idx), self.active_script, sample, self.variables,
                                                       self.folder / "source.c", self.hashes.get("source.c"))
                            worker.signals.finished.connect(self.archived_ready)
                            self.pool.start(worker)
                            message = ("正在解析路径约束…", "Reading path constraints…")
                except (OSError, UnicodeError, z3.Z3Exception, ValueError):
                    message = ("无法读取或解析此约束。", "Could not read or parse this constraint.")
        self.open_smt.setEnabled(self.active_script is not None)
        for i in range(self.sample_views.count()):
            if sample:
                report = sample_report(sample, self.variables, i == 0, conditions, remaining, self.plan)
            else:
                title = "本次运行没有 KLEE 测试用例。" if i == 0 else "This run has no KLEE test cases."
                report = f"<h3>{title}</h3><p>{escape(self.empty_reason)}</p>"
            if message:
                report += f"<p>{message[i]}</p>"
            self.sample_views.widget(i).setHtml(report)

    def archived_ready(self, key, conditions):
        request_id, idx = key
        if request_id == self.request_id:
            self.cache[idx] = conditions
            scroll = [self.sample_views.widget(i).verticalScrollBar().value() for i in range(self.sample_views.count())]
            self.select_sample()
            for i, value in enumerate(scroll):
                self.sample_views.widget(i).verticalScrollBar().setValue(value)

    def show_smt(self):
        title = "完整路径约束" if self.language.currentIndex() == 0 else "Full path constraint"
        self.show_formula(title, self.active_script)

    def show_formula(self, title, text):
        if not text:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"{title} · {self.picker.currentText()}")
        dlg.resize(900, 620)
        layout = QVBoxLayout(dlg)
        layout.addWidget(label(self.samples[self.picker.currentIndex()]["constraint"], "muted"))
        view = editor()
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        view.setPlainText(text)
        layout.addWidget(view)
        layout.addLayout(row(None, btn("关闭" if self.language.currentIndex() == 0 else "Close", dlg.accept)))
        dlg.exec()
