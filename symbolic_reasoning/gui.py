# -*- coding: utf-8 -*-
"""符号推理模块 GUI（PySide6，专业可视化）"""
import os
import sys
import json

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter,
    QLabel, QLineEdit, QPushButton, QComboBox, QTabWidget, QFileDialog,
    QGroupBox, QFormLayout, QPlainTextEdit, QMessageBox, QProgressBar,
    QTableWidget, QTableWidgetItem, QAbstractItemView, QHeaderView, QFrame,
    QScrollArea, QCheckBox, QListWidget, QListWidgetItem, QTextEdit, QDialog)
from PySide6.QtCore import QThread, Signal, Qt, QSize, QRect
from PySide6.QtGui import QFont, QColor, QBrush, QTextCursor, QTextCharFormat, QPainter, QTextFormat

from . import config
from . import secret_store
from . import settings
from . import tools_runner
from . import pipeline
from . import preprocess
from . import predetect

DARK_STYLE = """
QMainWindow, QWidget { background-color: #1e1f22; color: #e6e6e6; font-size: 13px; }
QGroupBox { border: 1px solid #3c3f45; border-radius: 6px; margin-top: 14px; padding-top: 6px; font-weight: bold; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #7fb3e0; }
QLineEdit, QComboBox, QPlainTextEdit { background: #2b2d31; border: 1px solid #3c3f45; border-radius: 4px; padding: 5px; color: #e6e6e6; }
QPushButton { background: #2e74b5; border: none; border-radius: 4px; padding: 7px 14px; color: white; font-weight: bold; }
QPushButton:hover { background: #3b8ad0; }
QPushButton:disabled { background: #4a4d52; color: #9a9a9a; }
QTabWidget::pane { border: 1px solid #3c3f45; border-radius: 4px; }
QTabBar::tab { background: #2b2d31; color: #bbb; padding: 8px 18px; border-top-left-radius: 4px; border-top-right-radius: 4px; }
QTabBar::tab:selected { background: #2e74b5; color: white; }
QTableWidget { background: #2b2d31; alternate-background-color: #26282c; gridline-color: #3c3f45; border: 1px solid #3c3f45; }
QHeaderView::section { background: #33363b; color: #e6e6e6; padding: 5px; border: none; border-right: 1px solid #3c3f45; }
QProgressBar { border: 1px solid #3c3f45; border-radius: 4px; text-align: center; color: #e6e6e6; background: #2b2d31; }
QProgressBar::chunk { background: #2e74b5; border-radius: 3px; }
QScrollArea { border: none; }
"""

LIGHT_STYLE = """
QMainWindow, QWidget { background-color: #f5f6f8; color: #1e1f22; font-size: 13px; }
QGroupBox { border: 1px solid #d0d3d8; border-radius: 6px; margin-top: 14px; padding-top: 6px; font-weight: bold; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #2e74b5; }
QLineEdit, QComboBox, QPlainTextEdit { background: #ffffff; border: 1px solid #d0d3d8; border-radius: 4px; padding: 5px; color: #1e1f22; }
QPushButton { background: #3b8ad0; border: none; border-radius: 4px; padding: 7px 14px; color: white; font-weight: bold; }
QPushButton:hover { background: #5b9bd5; }
QPushButton:disabled { background: #c8ccd0; color: #8a8f94; }
QTabWidget::pane { border: 1px solid #d0d3d8; border-radius: 4px; }
QTabBar::tab { background: #e8eaed; color: #555; padding: 8px 18px; border-top-left-radius: 4px; border-top-right-radius: 4px; }
QTabBar::tab:selected { background: #2e74b5; color: white; }
QTableWidget { background: #ffffff; alternate-background-color: #f0f2f5; gridline-color: #d0d3d8; border: 1px solid #d0d3d8; }
QHeaderView::section { background: #e8eaed; color: #1e1f22; padding: 5px; border: none; border-right: 1px solid #d0d3d8; }
QProgressBar { border: 1px solid #d0d3d8; border-radius: 4px; text-align: center; color: #1e1f22; background: #ffffff; }
QProgressBar::chunk { background: #2e74b5; border-radius: 3px; }
QScrollArea { border: none; }
"""

# 语义色（绿/红/橙）：固定色，不随主题切换；其余中性色跟随主题
SEMANTIC_COLORS = {'#67c23a', '#f56c6c', '#e6a23c'}


class LineNumberArea(QWidget):
    """代码编辑器左侧行号区域"""
    def __init__(self, editor):
        super().__init__(editor)
        self._editor = editor

    def sizeHint(self):
        return QSize(self._editor.line_number_area_width(), 0)

    def paintEvent(self, event):
        self._editor.line_number_area_paint_event(event)


class CodeEditor(QPlainTextEdit):
    """带行号的只读代码编辑器"""
    def __init__(self, dark=True, parent=None):
        super().__init__(parent)
        self._dark = dark
        self._line_area = LineNumberArea(self)
        self.blockCountChanged.connect(self._update_width)
        self.updateRequest.connect(self._update_area)
        self._update_width(0)

    def line_number_area_width(self):
        digits = len(str(max(1, self.blockCount())))
        return 12 + self.fontMetrics().horizontalAdvance('9') * digits

    def _update_width(self, _=None):
        self.setViewportMargins(self.line_number_area_width(), 0, 0, 0)

    def _update_area(self, rect, dy):
        if dy:
            self._line_area.scroll(0, dy)
        else:
            self._line_area.update(0, rect.y(), self._line_area.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self._update_width(0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        cr = self.contentsRect()
        self._line_area.setGeometry(QRect(cr.left(), cr.top(), self.line_number_area_width(), cr.height()))

    def line_number_area_paint_event(self, event):
        painter = QPainter(self._line_area)
        bg = QColor('#2b2d31' if self._dark else '#eef0f3')
        fg = QColor('#7a828b' if self._dark else '#9aa0a6')
        painter.fillRect(event.rect(), bg)
        block = self.firstVisibleBlock()
        num = block.blockNumber()
        top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        bottom = top + round(self.blockBoundingRect(block).height())
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                painter.setPen(fg)
                painter.drawText(0, top, self._line_area.width() - 6,
                                 self.fontMetrics().height(), Qt.AlignRight, str(num + 1))
            block = block.next()
            top = bottom
            bottom = top + round(self.blockBoundingRect(block).height())
            num += 1


class PipelineThread(QThread):
    log = Signal(str)
    klee_file_ready = Signal(str)
    done = Signal(object)

    def __init__(self, c_file, cfg, api_key):
        super().__init__()
        self.c_file = c_file
        self.cfg = cfg
        self.api_key = api_key

    def run(self):
        try:
            ev = pipeline.run_pipeline(self.c_file, self.cfg, self.api_key,
                                       log=self.log.emit, on_klee_file=self.klee_file_ready.emit)
            self.done.emit(ev)
        except Exception as e:
            self.log.emit('[错误] %s' % e)
            self.done.emit({'error': str(e)})


class DockerThread(QThread):
    log = Signal(str)
    done = Signal(str, bool, str)

    def __init__(self, action):
        super().__init__()
        self.action = action  # 'check' | 'start'

    def run(self):
        if self.action == 'check':
            ok = tools_runner.docker_running()
            self.done.emit('check', ok, 'running' if ok else 'not running')
        else:
            ok, msg = tools_runner.start_docker(log=self.log.emit)
            self.done.emit('start', ok, msg)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('符号推理模块 — 汽车电控代码智能安全审查')
        self.setGeometry(80, 60, 1440, 900)
        # 加载上次保存的主题（默认深色）与文件浏览目录
        self._theme = settings.get('theme', 'dark')
        self._last_dir = settings.get('last_dir', config.TEST_CASES_DIR)
        self._cards = []
        self._neutral_values = set()   # 中性色卡片数值 label（跟随主题切换）
        self.setStyleSheet(DARK_STYLE if self._theme == 'dark' else LIGHT_STYLE)
        self.pipeline_thread = None
        self.docker_thread = None
        self._source_path = ''
        self._klee_file = ''
        self._init_ui()
        self.theme_btn.setText('☀️ 浅色' if self._theme == 'dark' else '🌙 深色')
        self._apply_theme_colors()
        self._on_mode_changed(self.mode_combo.currentText())  # 初始按 template 隐藏 DeepSeek 控件
        self._refresh_key_status()
        self._check_docker()

    def closeEvent(self, event):
        for t in (self.pipeline_thread, self.docker_thread):
            if t is not None and t.isRunning():
                t.wait(3000)
        event.accept()

    # ---------------- UI 搭建 ----------------
    def _init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        # 顶部标题栏
        header = QHBoxLayout()
        self.title_label = QLabel('🔍 符号推理模块')
        self.title_label.setStyleSheet('font-size:20px;font-weight:bold;color:#7fb3e0;')
        self.subtitle_label = QLabel('cppcheck (MISRA) · CBMC (MC/DC) · KLEE (符号执行)')
        self.subtitle_label.setStyleSheet('color:#888;')
        header.addWidget(self.title_label)
        header.addWidget(self.subtitle_label)
        header.addStretch()
        self.theme_btn = QPushButton('☀️ 浅色')
        self.theme_btn.clicked.connect(self._toggle_theme)
        header.addWidget(self.theme_btn)
        root.addLayout(header)

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._build_left_panel())
        splitter.addWidget(self._build_right_panel())
        splitter.setSizes([370, 1050])
        root.addWidget(splitter, 1)

    def _build_left_panel(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        panel = QWidget()
        v = QVBoxLayout(panel)

        # 1. 输入
        g1 = QGroupBox('1. 输入')
        f1 = QFormLayout(g1)
        self.c_file_edit = QLineEdit()
        self.c_file_edit.setPlaceholderText('选择待测 C 源码（单文件）')
        browse_btn = QPushButton('浏览…')
        browse_btn.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.c_file_edit)
        row.addWidget(browse_btn)
        f1.addRow('C 源码', row)
        v.addWidget(g1)

        # 2. 配置
        g2 = QGroupBox('2. 配置')
        f2 = QFormLayout(g2)
        self.f2 = f2
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(['template（人工指定变量）', 'auto（自动，失败降级模板）', 'llm（DeepSeek 自动识别）'])
        self.mode_combo.currentTextChanged.connect(self._on_mode_changed)
        f2.addRow('插桩模式', self.mode_combo)
        self.harness_check = QCheckBox('无 main 时自动注入 main（harness）')
        self.harness_check.setChecked(True)
        f2.addRow('', self.harness_check)
        self.fixpoint_check = QCheckBox('有 float 时自动定点改写')
        self.fixpoint_check.setChecked(True)
        f2.addRow('', self.fixpoint_check)
        self.fallback_check = QCheckBox('无 API key / LLM 失败时自动降级模板')
        self.fallback_check.setChecked(True)
        f2.addRow('', self.fallback_check)
        self.identify_btn = QPushButton('🔍 识别符号化变量')
        self.identify_btn.clicked.connect(self._identify_vars)
        f2.addRow('符号化变量', self.identify_btn)
        self.vars_list = QListWidget()
        self.vars_list.setMaximumHeight(120)
        self.vars_list.setToolTip('点击"识别"后，勾选要符号化的变量（半自动人工）')
        f2.addRow('', self.vars_list)
        self.nondet_static_check = QCheckBox('CBMC 符号化所有静态状态变量')
        self.nondet_static_check.setChecked(False)
        self.nondet_static_check.setToolTip('仅影响 CBMC：--nondet-static 会符号化所有静态变量；KLEE 由上方列表单独勾选控制')
        f2.addRow('', self.nondet_static_check)
        self._static_vars = []
        code_btn_row = QHBoxLayout()
        self.src_btn = QPushButton('📄 查看源码')
        self.src_btn.clicked.connect(self._show_source_dialog)
        self.src_btn.setEnabled(False)
        self.mod_btn = QPushButton('✏️ 查看修改后代码')
        self.mod_btn.clicked.connect(self._show_modified_dialog)
        self.mod_btn.setEnabled(False)
        code_btn_row.addWidget(self.src_btn)
        code_btn_row.addWidget(self.mod_btn)
        f2.addRow('', code_btn_row)
        self.asil_combo = QComboBox()
        self.asil_combo.addItems(['A', 'B', 'C', 'D'])
        self.asil_combo.setCurrentText('C')
        f2.addRow('ASIL 等级', self.asil_combo)
        self.max_lines_edit = QLineEdit('500')
        f2.addRow('长度上限(行)', self.max_lines_edit)
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.Password)
        self.api_key_edit.setPlaceholderText('输入新 Key（留空则用已保存/环境变量）')
        f2.addRow('DeepSeek Key', self.api_key_edit)
        self.key_status = QLabel()
        self.key_save_btn = QPushButton('保存')
        self.key_save_btn.clicked.connect(self._save_key)
        self.key_clear_btn = QPushButton('清除')
        self.key_clear_btn.clicked.connect(self._clear_key)
        key_row = QHBoxLayout()
        key_row.addWidget(self.key_status, 1)
        key_row.addWidget(self.key_save_btn)
        key_row.addWidget(self.key_clear_btn)
        self._key_container = QWidget()
        self._key_container.setLayout(key_row)
        f2.addRow('状态', self._key_container)
        # DeepSeek 相关控件（template 模式隐藏）
        self._deepseek_widgets = [self.fallback_check, self.api_key_edit, self._key_container]
        v.addWidget(g2)

        # 3. Docker
        g3 = QGroupBox('3. Docker')
        d = QVBoxLayout(g3)
        self.docker_status = QLabel('Docker: 检查中…')
        self.docker_status.setWordWrap(True)
        d.addWidget(self.docker_status)
        drow = QHBoxLayout()
        self.docker_check_btn = QPushButton('检测')
        self.docker_check_btn.clicked.connect(self._check_docker)
        self.docker_start_btn = QPushButton('启动 Docker')
        self.docker_start_btn.clicked.connect(self._start_docker)
        drow.addWidget(self.docker_check_btn)
        drow.addWidget(self.docker_start_btn)
        d.addLayout(drow)
        v.addWidget(g3)

        # 4. 运行
        self.run_btn = QPushButton('▶ 运行分析')
        self.run_btn.setStyleSheet('QPushButton{font-size:16px;font-weight:bold;padding:10px;background:#1f6fb5;}')
        self.run_btn.clicked.connect(self._run)
        v.addWidget(self.run_btn)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setVisible(False)
        v.addWidget(self.progress)

        v.addStretch()
        scroll.setWidget(panel)
        return scroll

    def _build_right_panel(self):
        panel = QWidget()
        v = QVBoxLayout(panel)

        # 概览卡片行
        self.card_row = QHBoxLayout()
        self.card_input = self._stat_card('输入合规', '-')
        self.card_violations = self._stat_card('静态违规', '-')
        self.card_cov = self._stat_card('MC/DC 覆盖', '-')
        self.card_paths = self._stat_card('符号路径', '-')
        self.card_row.addWidget(self.card_input)
        self.card_row.addWidget(self.card_violations)
        self.card_row.addWidget(self.card_cov)
        self.card_row.addWidget(self.card_paths)
        v.addLayout(self.card_row)

        # 工具状态
        self.tool_status = QLabel('工具状态：未运行')
        self.tool_status.setStyleSheet('color:#888;')
        v.addWidget(self.tool_status)

        # Tab
        self.tabs = QTabWidget()
        # 概览页：中英文切换
        overview_container = QWidget()
        ov = QVBoxLayout(overview_container)
        ov.setContentsMargins(0, 0, 0, 0)
        lang_row = QHBoxLayout()
        lang_row.addWidget(QLabel('语言'))
        self.lang_combo = QComboBox()
        self.lang_combo.addItems(['中文', 'English'])
        self.lang_combo.currentTextChanged.connect(self._on_lang_changed)
        lang_row.addWidget(self.lang_combo)
        lang_row.addStretch()
        ov.addLayout(lang_row)
        self.overview_text = QPlainTextEdit()
        self.overview_text.setReadOnly(True)
        self.overview_text.setFont(QFont('Consolas', 10))
        ov.addWidget(self.overview_text, 1)
        self._report_en = ''
        self._report_zh = ''
        self.static_table = self._make_table(['ID', '规则', '严重度', '行', '消息'])
        self.cov_widget = self._make_coverage_widget()
        self.symbolic_table = self._make_table(['测试用例', '变量值', 'C 表达式', '英文描述'])
        self.trace_table = self._make_table(['EVID-ID', '类型', '规则/文件', '位置'])
        self.evidence_text = QPlainTextEdit()
        self.evidence_text.setReadOnly(True)
        self.evidence_text.setFont(QFont('Consolas', 9))
        self.tabs.addTab(overview_container, '概览')
        self.tabs.addTab(self.static_table, '静态检查 (MISRA)')
        self.tabs.addTab(self.cov_widget, '覆盖率 (MC/DC)')
        self.tabs.addTab(self.symbolic_table, '符号执行 (KLEE)')
        self.tabs.addTab(self.trace_table, '追溯关系')
        self.tabs.addTab(self.evidence_text, 'evidence.json')
        v.addWidget(self.tabs, 3)

        # 日志
        g = QGroupBox('运行日志')
        l = QVBoxLayout(g)
        self.log_text = QPlainTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QFont('Consolas', 9))
        l.addWidget(self.log_text)
        v.addWidget(g, 1)
        return panel

    def _make_table(self, headers):
        t = QTableWidget(0, len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        t.setAlternatingRowColors(True)
        t.verticalHeader().setVisible(False)
        t.horizontalHeader().setStretchLastSection(True)
        t.setSortingEnabled(False)
        return t

    def _make_coverage_widget(self):
        w = QWidget()
        v = QVBoxLayout(w)
        self.cov_bar = QProgressBar()
        self.cov_bar.setRange(0, 100)
        self.cov_bar.setValue(0)
        self.cov_bar.setFormat('MC/DC 覆盖：%p%')
        v.addWidget(self.cov_bar)
        self.cov_table = self._make_table(['行号', '条件 / 决策', '真值', '状态'])
        v.addWidget(self.cov_table, 1)
        return w

    def _stat_card(self, title, value, color=None):
        dark = (self._theme == 'dark')
        if color is None:
            color = '#e6e6e6' if dark else '#1e1f22'
        frame = QFrame()
        frame.setStyleSheet('QFrame{background:%s;border-radius:8px;}' % ('#2b2d31' if dark else '#ffffff'))
        lay = QVBoxLayout(frame)
        t = QLabel(title)
        t.setStyleSheet('color:%s;border:none;' % ('#999' if dark else '#777'))
        v = QLabel(value)
        v.setStyleSheet('font-size:22px;font-weight:bold;color:%s;border:none;' % color)
        lay.addWidget(t)
        lay.addWidget(v)
        self._cards.append((frame, t, v))
        self._neutral_values.add(v)   # 初始中性色，跟随主题
        return frame

    def _neutral_color(self):
        return '#e6e6e6' if self._theme == 'dark' else '#1e1f22'

    def _apply_theme_colors(self):
        """把主题相关的逐控件颜色（标题/副标题/运行按钮/工具状态/统计卡片）按当前 _theme 刷一遍。
        注意：这些控件在 _init_ui 里用深色默认值硬编码，启动时必须再刷一次。"""
        dark = (self._theme == 'dark')
        self.title_label.setStyleSheet('font-size:20px;font-weight:bold;color:%s;' % ('#7fb3e0' if dark else '#2e74b5'))
        self.subtitle_label.setStyleSheet('color:%s;' % ('#888' if dark else '#555'))
        self.run_btn.setStyleSheet('QPushButton{font-size:16px;font-weight:bold;padding:10px;background:%s;}' % ('#1f6fb5' if dark else '#2e74b5'))
        self.tool_status.setStyleSheet('color:%s;' % ('#888' if dark else '#555'))
        bg = '#2b2d31' if dark else '#ffffff'
        tc = '#999' if dark else '#777'
        nc = '#e6e6e6' if dark else '#1e1f22'
        for frame, t, v in self._cards:
            frame.setStyleSheet('QFrame{background:%s;border-radius:8px;}' % bg)
            t.setStyleSheet('color:%s;border:none;' % tc)
        for v in self._neutral_values:   # 中性色数值跟随主题（含 -、N/A、路径数等）
            v.setStyleSheet('font-size:22px;font-weight:bold;color:%s;border:none;' % nc)

    def _toggle_theme(self):
        """切换深色/浅色主题（自动保存）"""
        self._theme = 'light' if self._theme == 'dark' else 'dark'
        settings.set('theme', self._theme)
        dark = (self._theme == 'dark')
        self.setStyleSheet(DARK_STYLE if dark else LIGHT_STYLE)
        self.theme_btn.setText('☀️ 浅色' if dark else '🌙 深色')
        self._apply_theme_colors()

    def _set_card(self, card, value, color='#e6e6e6'):
        """更新卡片数值。语义色（绿/红/橙）固定；其余颜色按当前主题取中性色。"""
        labels = [card.layout().itemAt(i).widget() for i in range(card.layout().count())]
        if len(labels) >= 2:
            v = labels[1]
            v.setText(str(value))
            if color in SEMANTIC_COLORS:
                v.setStyleSheet('font-size:22px;font-weight:bold;color:%s;border:none;' % color)
                self._neutral_values.discard(v)
            else:
                v.setStyleSheet('font-size:22px;font-weight:bold;color:%s;border:none;' % self._neutral_color())
                self._neutral_values.add(v)

    # ---------------- 交互 ----------------
    def _browse(self):
        f, _ = QFileDialog.getOpenFileName(self, '选择 C 源码', self._last_dir, 'C 文件 (*.c)')
        if f:
            self.c_file_edit.setText(f)
            self._source_path = f
            self._last_dir = os.path.dirname(f)
            settings.set('last_dir', self._last_dir)
            self._update_code_buttons()

    def _update_code_buttons(self):
        """根据是否有源码/修改后代码，启用或置灰两个查看按钮"""
        self.src_btn.setEnabled(bool(self._source_path and os.path.isfile(self._source_path)))
        self.mod_btn.setEnabled(bool(self._klee_file and os.path.isfile(self._klee_file)))

    def _identify_vars(self):
        """半自动识别符号化变量：先识别，列出可勾选清单，用户点击勾选加入"""
        c_file = self.c_file_edit.text().strip()
        if not c_file or not os.path.isfile(c_file):
            QMessageBox.warning(self, '提示', '请先选择 C 源码')
            return
        with open(c_file, encoding='utf-8', errors='ignore') as f:
            c_code = f.read()
        mode_text = self.mode_combo.currentText()
        mode = 'template' if 'template' in mode_text else ('llm' if 'llm' in mode_text else 'auto')
        api_key = secret_store.resolve_key(self.api_key_edit.text().strip())
        result = None
        if mode == 'template':
            result = preprocess.identify_vars_template(c_code)
            self._log('[识别变量] 模板模式，普通变量=%s，静态变量=%s' % (
                self._fmt_vars(result['variables']), self._fmt_vars(result['state_variables'])))
        elif api_key:
            try:
                result = preprocess.identify_vars_llm(c_code, api_key)
                self._log('[识别变量] DeepSeek 识别：普通变量=%s，静态变量=%s' % (
                    self._fmt_vars(result['variables']), self._fmt_vars(result['state_variables'])))
            except Exception as e:
                self._log('[识别变量] DeepSeek 失败(%s)，降级为模板' % e)
                result = preprocess.identify_vars_template(c_code)
                self._log('[识别变量] 模板识别：普通变量=%s，静态变量=%s' % (
                    self._fmt_vars(result['variables']), self._fmt_vars(result['state_variables'])))
        else:
            result = preprocess.identify_vars_template(c_code)
            self._log('[识别变量] 无 API Key，模板识别：普通变量=%s，静态变量=%s' % (
                self._fmt_vars(result['variables']), self._fmt_vars(result['state_variables'])))

        has_main = predetect.detect(c_file).get('has_main', False)
        # 1) 普通变量：checkable，按 LLM 的 recommended 决定默认勾选（模板默认全勾选）
        self.vars_list.clear()
        for v in result.get('variables', []):
            name = v.get('name') if isinstance(v, dict) else v
            if not name:
                continue
            recommended = v.get('recommended', True) if isinstance(v, dict) else True
            item = QListWidgetItem(name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if recommended else Qt.CheckState.Unchecked)
            self.vars_list.addItem(item)

        # 2) 静态状态变量：追加到同一列表，[static] 标注，可单独勾选（控制 KLEE 是否符号化）
        self.nondet_static_check.setEnabled(not has_main)
        self.nondet_static_check.setChecked(False)
        if has_main:
            self._static_vars = []
        else:
            self._static_vars = []
            for sv in result.get('state_variables', []):
                name = sv.get('name') if isinstance(sv, dict) else sv
                if not name:
                    continue
                recommended = sv.get('recommended', False) if isinstance(sv, dict) else False
                scope = sv.get('scope', 'file') if isinstance(sv, dict) else 'file'
                is_file = (scope == 'file')
                self._static_vars.append(name)
                marker = '[static]' if is_file else '[static·函数内，仅CBMC]'
                item = QListWidgetItem('%s  %s' % (name, marker))
                if is_file:
                    # 只有文件级 static 可从 main 符号化，才能勾选
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setCheckState(Qt.CheckState.Checked if recommended else Qt.CheckState.Unchecked)
                # 函数内 static 不设 ItemIsUserCheckable → 无勾选框，仅由 CBMC --nondet-static 覆盖
                item.setData(Qt.ItemDataRole.UserRole, 'static')   # 标记
                item.setData(Qt.ItemDataRole.UserRole + 1, name)   # 变量名（不含后缀）
                self.vars_list.addItem(item)

    @staticmethod
    def _fmt_vars(variables):
        """把 [{'name','recommended'}] 或 [str] 统一格式化为 [('name', recommended)] 供日志展示"""
        out = []
        for v in variables:
            if isinstance(v, dict):
                out.append((v.get('name', ''), v.get('recommended', True)))
            else:
                out.append((v, True))
        return out

    def _on_mode_changed(self, text):
        """插桩模式切换：template 模式隐藏 DeepSeek 相关控件（key 输入/状态/降级开关）"""
        is_template = 'template' in text
        for w in getattr(self, '_deepseek_widgets', []):
            w.setVisible(not is_template)
            lbl = self.f2.labelForField(w)
            if lbl:
                lbl.setVisible(not is_template)

    def _on_lang_changed(self, text):
        self._show_report()

    def _show_report(self):
        """按语言切换概览内容（中文优先，缺失回退英文）"""
        if self.lang_combo.currentText() == '中文':
            self.overview_text.setPlainText(self._report_zh or self._report_en)
        else:
            self.overview_text.setPlainText(self._report_en)

    def _refresh_key_status(self):
        if secret_store.has_key():
            self.key_status.setText('已保存：%s' % secret_store.mask_key(secret_store.load_key()))
            self.key_status.setStyleSheet('color:#67c23a;font-weight:bold;')
        elif os.environ.get('DEEPSEEK_API_KEY'):
            self.key_status.setText('使用环境变量（%s）' % secret_store.mask_key(os.environ['DEEPSEEK_API_KEY']))
            self.key_status.setStyleSheet('color:#e6a23c;')
        else:
            self.key_status.setText('未设置')
            self.key_status.setStyleSheet('color:#f56c6c;')

    def _save_key(self):
        k = self.api_key_edit.text().strip()
        if not k:
            QMessageBox.warning(self, '提示', '请先输入 Key')
            return
        secret_store.save_key(k)
        self.api_key_edit.clear()
        self._refresh_key_status()
        self._log('[Key] 已保存（掩码：%s）' % secret_store.mask_key(k))

    def _clear_key(self):
        secret_store.delete_key()
        self.api_key_edit.clear()
        self._refresh_key_status()
        self._log('[Key] 已清除')

    def _log(self, msg):
        self.log_text.appendPlainText(msg)

    def _check_docker(self):
        self._set_docker_status('检查中…', '#e6a23c')
        self.docker_check_btn.setEnabled(False)
        self.docker_start_btn.setEnabled(False)
        self.docker_thread = DockerThread('check')
        self.docker_thread.log.connect(self._log)
        self.docker_thread.done.connect(self._on_docker)
        self.docker_thread.start()

    def _start_docker(self):
        self._set_docker_status('启动中…（约需 1-2 分钟）', '#e6a23c')
        self.docker_check_btn.setEnabled(False)
        self.docker_start_btn.setEnabled(False)
        self._log('[Docker] 正在启动，请稍候…')
        self.docker_thread = DockerThread('start')
        self.docker_thread.log.connect(self._log)
        self.docker_thread.done.connect(self._on_docker)
        self.docker_thread.start()

    def _on_docker(self, action, ok, msg):
        self.docker_check_btn.setEnabled(True)
        self.docker_start_btn.setEnabled(True)
        if ok:
            self._set_docker_status('Docker 运行中', '#67c23a')
        else:
            self._set_docker_status('Docker 未运行', '#f56c6c')
        self._log('[Docker] %s 结果：%s' % (action, msg))

    def _set_docker_status(self, text, color):
        self.docker_status.setText('Docker: ' + text)
        self.docker_status.setStyleSheet('color:%s;font-weight:bold;' % color)

    def _run(self):
        c_file = self.c_file_edit.text().strip()
        if not c_file or not os.path.isfile(c_file):
            QMessageBox.warning(self, '提示', '请先选择有效的 C 源码文件')
            return
        cfg = self._collect_config()
        field_key = self.api_key_edit.text().strip()
        if field_key:
            secret_store.save_key(field_key)  # 输入一次后自动保存
            self.api_key_edit.clear()
            self._refresh_key_status()
        api_key = secret_store.resolve_key(field_key)
        self.log_text.clear()
        self.run_btn.setEnabled(False)
        self.progress.setVisible(True)
        self._log('开始分析: %s' % c_file)
        self.pipeline_thread = PipelineThread(c_file, cfg, api_key)
        self.pipeline_thread.log.connect(self._log)
        self.pipeline_thread.klee_file_ready.connect(self._on_klee_file_ready)
        self.pipeline_thread.done.connect(self._on_pipeline_done)
        self.pipeline_thread.start()

    def _on_klee_file_ready(self, klee_file):
        """侵入式修改文件生成后立即回调（不等整个分析结束）"""
        self._klee_file = klee_file
        self._update_code_buttons()
        self._log('[修改后代码已生成] %s' % klee_file)

    def _collect_config(self):
        mode_text = self.mode_combo.currentText()
        mode = 'template' if 'template' in mode_text else ('llm' if 'llm' in mode_text else 'auto')
        # 从勾选列表读取符号化变量：普通变量 + 静态变量（[static]）分开
        vars_list = []
        static_vars = []
        for i in range(self.vars_list.count()):
            item = self.vars_list.item(i)
            if item.checkState() != Qt.CheckState.Checked:
                continue
            if item.data(Qt.ItemDataRole.UserRole) == 'static':
                static_vars.append(item.data(Qt.ItemDataRole.UserRole + 1))
            else:
                vars_list.append(item.text())
        try:
            max_lines = int(self.max_lines_edit.text().strip() or '500')
        except ValueError:
            max_lines = 500
        cfg = config.load_config()
        cfg['instrument']['mode'] = mode
        cfg['harness']['mode'] = mode
        cfg['fixpoint']['mode'] = mode
        cfg['instrument']['symbolic_vars'] = vars_list
        # KLEE：勾选的静态变量；CBMC：总开关（--nondet-static 符号化所有静态变量）
        cfg['static_vars'] = static_vars
        cfg['all_static_vars'] = list(self._static_vars)
        cfg['coverage']['nondet_static'] = self.nondet_static_check.isChecked()
        cfg['asil_target'] = self.asil_combo.currentText()
        cfg['max_file_lines'] = max_lines
        cfg['harness']['enabled'] = self.harness_check.isChecked()
        cfg['fixpoint']['enabled'] = self.fixpoint_check.isChecked()
        cfg['allow_template_fallback'] = self.fallback_check.isChecked()
        return cfg

    def _on_pipeline_done(self, ev):
        self.run_btn.setEnabled(True)
        self.progress.setVisible(False)
        if isinstance(ev, dict) and ev.get('error'):
            self.overview_text.setPlainText('运行出错：\n' + json.dumps(ev, ensure_ascii=False, indent=2))
            self._log('[结束] 出错：%s' % ev)
            self._render_error(ev)
            return
        self._render(ev)
        self._log('[结束] 完成，结果已写入 %s' % ev.get('_out_path', ''))

    # ---------------- 渲染 ----------------
    def _render_error(self, ev):
        self._set_card(self.card_input, '❌', '#f56c6c')
        self._set_card(self.card_violations, '-')
        self._set_card(self.card_cov, '-')
        self._set_card(self.card_paths, '-')
        self.tool_status.setText('工具状态：未运行（输入不合规/错误）')

    def _render(self, ev):
        # 概览卡片
        ok = ev.get('input_compliance', {}).get('ok', False)
        self._set_card(self.card_input, '✅' if ok else '❌', '#67c23a' if ok else '#f56c6c')
        nv = len(ev.get('static_violations', []))
        self._set_card(self.card_violations, str(nv), '#f56c6c' if nv else '#67c23a')
        cov = ev.get('coverage', {})
        u_total = cov.get('user_total')
        u_cov = cov.get('user_covered')
        if u_total:
            u_pct = 100.0 * u_cov / u_total
            self._set_card(self.card_cov, '%.1f%%' % u_pct,
                           '#67c23a' if u_pct == 100 else '#e6a23c')
        else:
            self._set_card(self.card_cov, 'N/A', self._neutral_color())
        np_ = len(ev.get('symbolic', {}).get('test_cases', []))
        self._set_card(self.card_paths, str(np_), self._neutral_color())

        # 工具状态
        ts = ev.get('meta', {}).get('tool_status', {})
        self.tool_status.setText('工具状态：cppcheck=%s · cbmc=%s · klee=%s' % (
            ts.get('cppcheck', '-'), ts.get('cbmc', '-'), ts.get('klee', '-')))

        # 概览报告（中英文）
        self._report_en = ev.get('nl_report', '')
        self._report_zh = ev.get('nl_report_zh', '')
        self._show_report()

        # 静态违规表
        self.static_table.setRowCount(0)
        for v in ev.get('static_violations', []):
            r = self.static_table.rowCount()
            self.static_table.insertRow(r)
            self._set_item(self.static_table, r, 0, v.get('id', ''))
            self._set_item(self.static_table, r, 1, v.get('rule', ''))
            self._set_item(self.static_table, r, 2, v.get('severity', ''), self._sev_color(v.get('severity')))
            self._set_item(self.static_table, r, 3, str(v.get('line', '')))
            self._set_item(self.static_table, r, 4, v.get('message', ''))
        self.static_table.resizeColumnsToContents()

        # 覆盖率
        u_total = cov.get('user_total')
        u_cov = cov.get('user_covered')
        if u_total:
            u_pct = 100.0 * u_cov / u_total
            self.cov_bar.setValue(int(round(u_pct)))
            self.cov_bar.setFormat('MC/DC 覆盖（用户逻辑）：%d/%d（%.1f%%）' % (u_cov, u_total, u_pct))
        else:
            self.cov_bar.setValue(0)
            self.cov_bar.setFormat('MC/DC 覆盖：无数据')
        self.cov_table.setRowCount(0)
        for it in cov.get('items', []):
            r = self.cov_table.rowCount()
            self.cov_table.insertRow(r)
            cond = it.get('condition', '') or it.get('target', '')
            if it.get('internal'):
                cond = '[指针检查] ' + cond
            if len(cond) > 64:
                cond = cond[:61] + '...'
            self._set_item(self.cov_table, r, 0, str(it.get('line', '')))
            self._set_item(self.cov_table, r, 1, cond)
            self._set_item(self.cov_table, r, 2, it.get('truth', ''))
            self._set_item(self.cov_table, r, 3, it.get('status', ''),
                           '#67c23a' if it.get('status') == 'SATISFIED' else '#f56c6c')
        self.cov_table.resizeColumnsToContents()

        # 符号执行表
        self.symbolic_table.setRowCount(0)
        for pc in ev.get('symbolic', {}).get('path_constraints', []):
            r = self.symbolic_table.rowCount()
            self.symbolic_table.insertRow(r)
            tc = next((t for t in ev.get('symbolic', {}).get('test_cases', []) if t.get('ktest') == pc.get('ktest')), {})
            vstr = ', '.join('%s=%s' % (k, v) for k, v in tc.get('vars', {}).items())
            self._set_item(self.symbolic_table, r, 0, pc.get('ktest', ''))
            self._set_item(self.symbolic_table, r, 1, vstr)
            self._set_item(self.symbolic_table, r, 2, pc.get('c_expr', ''))
            self._set_item(self.symbolic_table, r, 3, pc.get('english', ''))
        if not ev.get('symbolic', {}).get('path_constraints'):
            r = self.symbolic_table.rowCount()
            self.symbolic_table.insertRow(r)
            self._set_item(self.symbolic_table, r, 0, '（无符号路径，检查 Docker 是否运行）')
        self.symbolic_table.resizeColumnsToContents()

        # 追溯表
        self.trace_table.setRowCount(0)
        for eid, info in ev.get('traceability', {}).items():
            r = self.trace_table.rowCount()
            self.trace_table.insertRow(r)
            self._set_item(self.trace_table, r, 0, eid)
            typ = '静态违规' if 'STATIC' in eid else ('路径约束' if 'CONSTRAINT' in eid else '测试用例')
            self._set_item(self.trace_table, r, 1, typ)
            self._set_item(self.trace_table, r, 2, info.get('rule', '') or info.get('file', '') or info.get('ktest', ''))
            self._set_item(self.trace_table, r, 3, str(info.get('line', '') or info.get('ktest', '')))
        self.trace_table.resizeColumnsToContents()

        # evidence.json
        self.evidence_text.setPlainText(json.dumps(ev, ensure_ascii=False, indent=2))
        self._klee_file = ev.get('_klee_file', '')
        self._source_path = ev.get('_source_file', '') or self._source_path

    # ---------------- 源码 / 修改后代码 对话框 ----------------
    def _show_source_dialog(self):
        src = self._source_path
        if not src or not os.path.isfile(src):
            QMessageBox.warning(self, '提示', '请先选择 C 源码')
            return
        self._show_code_dialog('完整源码 - ' + os.path.basename(src),
                               open(src, encoding='utf-8', errors='ignore').read(), None)

    def _show_modified_dialog(self):
        mod = self._klee_file
        src = self._source_path
        if not mod or not os.path.isfile(mod):
            QMessageBox.warning(self, '提示', '尚未生成修改后代码（请先运行分析）')
            return
        mod_txt = open(mod, encoding='utf-8', errors='ignore').read()
        highlights = None
        if src and os.path.isfile(src):
            highlights = self._diff_lines(open(src, encoding='utf-8', errors='ignore').read(), mod_txt)
        self._show_code_dialog('修改后代码 - ' + os.path.basename(mod), mod_txt, highlights)

    def _show_code_dialog(self, title, text, highlight_lines):
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.resize(920, 720)
        dlg.setStyleSheet(DARK_STYLE if self._theme == 'dark' else LIGHT_STYLE)
        lay = QVBoxLayout(dlg)
        editor = CodeEditor(dark=(self._theme == 'dark'))
        editor.setReadOnly(True)
        editor.setFont(QFont('Consolas', 10))
        editor.setPlainText(text)
        if highlight_lines:
            self._highlight_lines(editor, highlight_lines)
        lay.addWidget(editor)
        dlg.exec_()

    def _diff_lines(self, orig_txt, mod_txt):
        import difflib
        sm = difflib.SequenceMatcher(None, orig_txt.splitlines(), mod_txt.splitlines())
        changed = set()
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag in ('replace', 'insert'):
                changed.update(range(j1, j2))
        return changed

    def _highlight_lines(self, editor, line_numbers):
        fmt = QTextCharFormat()
        fmt.setBackground(QColor('#2f5d20' if self._theme == 'dark' else '#c8e6c9'))   # 深色深绿/浅色浅绿
        selections = []
        for ln in line_numbers:
            block = editor.document().findBlockByNumber(ln)
            if not block.isValid():
                continue
            cursor = QTextCursor(block)
            cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
            sel = QTextEdit.ExtraSelection()
            sel.cursor = cursor
            sel.format = fmt
            selections.append(sel)
        editor.setExtraSelections(selections)

    def _set_item(self, table, r, c, text, color=None):
        item = QTableWidgetItem(str(text))
        if color:
            item.setForeground(QBrush(QColor(color)))
        table.setItem(r, c, item)

    def _sev_color(self, sev):
        return {'error': '#f56c6c', 'warning': '#e6a23c', 'style': '#909399',
                'performance': '#e6a23c', 'portability': '#909399'}.get(sev, '#e6e6e6')


def main():
    app = QApplication(sys.argv)
    app.setStyle('Fusion')
    win = MainWindow()
    win.show()
    sys.exit(app.exec())
