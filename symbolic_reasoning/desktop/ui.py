"""Shared presentation and local file widgets."""
from pathlib import Path
import json

from PyQt6.QtCore import Qt, pyqtSignal, QUrl
from PyQt6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QLineEdit, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from ..headless.reports import STATUS

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "results" / "symbolic_workbench"



def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def open_folder(path):
    return QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))


def label(text, name="", wrap=False):
    item = QLabel(text)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setObjectName(name)
    item.setWordWrap(wrap)
    return item


def btn(text, callback, style=""):
    item = QPushButton(text)
    item.setObjectName(style)
    item.setCursor(Qt.CursorShape.PointingHandCursor)
    item.clicked.connect(callback)
    return item


def card(title=None):
    box = QFrame()
    box.setObjectName("card")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(9, 7, 9, 8)
    layout.setSpacing(5)
    if title:
        layout.addWidget(label(title, "section"))
    return box, layout


def row(*items):
    layout = QHBoxLayout()
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(5)
    for item in items:
        if item is None:
            layout.addStretch()
        else:
            layout.addWidget(item)
    return layout


def table(headers, widths=(), stretch=None):
    item = QTableWidget(0, len(headers))
    item.setHorizontalHeaderLabels(headers)
    item.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    item.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    item.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    item.verticalHeader().hide()
    item.verticalHeader().setMinimumSectionSize(21)
    item.verticalHeader().setDefaultSectionSize(25)
    item.setShowGrid(False)
    item.setAlternatingRowColors(True)
    item.setWordWrap(False)
    for index, width in enumerate(widths):
        item.setColumnWidth(index, width)
    header = item.horizontalHeader()
    header.setMinimumSectionSize(40)
    header.setSectionResizeMode(len(headers)-1 if stretch is None else stretch, QHeaderView.ResizeMode.Stretch)
    return item


def fill_table(widget, rows):
    widget.setRowCount(len(rows))
    for i, values in enumerate(rows):
        for j, value in enumerate(values):
            s = "" if value is None else str(value)
            cell = QTableWidgetItem(s)
            cell.setToolTip(s)
            widget.setItem(i, j, cell)


def mark():
    pix = QPixmap(76, 76)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#48d3b3"))
    p.drawRoundedRect(2, 2, 72, 72, 19, 19)
    p.setPen(QPen(QColor("#103748"), 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for segment in [(21, 47, 21, 29), (21, 35, 37, 35), (37, 35, 52, 20), (37, 35, 52, 51)]:
        p.drawLine(*segment)
    p.setBrush(QColor("#103748"))
    for x, y in [(21, 49), (52, 20), (52, 51)]:
        p.drawEllipse(x-4, y-4, 8, 8)
    p.end()
    return QIcon(pix)


class SourceDrop(QFrame):
    picked = pyqtSignal()
    dropped = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.setObjectName("drop")
        self.setAcceptDrops(True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        self.path = QLineEdit()
        self.path.setReadOnly(True)
        self.path.setAcceptDrops(False)
        self.path.setAccessibleName("分析源文件")
        self.path.setPlaceholderText("拖入单个 .c 文件")
        self.choose = btn("浏览…", self.picked.emit)
        layout.addWidget(self.path, 1)
        layout.addWidget(self.choose)

    def set_source(self, path):
        self.path.setText(path.name)
        self.path.setCursorPosition(0)
        self.path.setToolTip(str(path))

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile() and Path(urls[0].toLocalFile()).suffix.lower() == ".c":
            event.acceptProposedAction()

    def dropEvent(self, event):
        if event.mimeData().urls():
            self.dropped.emit(Path(event.mimeData().urls()[0].toLocalFile()))
            event.acceptProposedAction()


STYLE = """
QWidget {color:#203549; font-family:"Microsoft YaHei UI","Segoe UI",sans-serif; font-size:13px;}
QMainWindow, QWidget#page {background:#f2f5f8;}
QFrame#top {background:#132e40; border-bottom:2px solid #39b99c;}
QLabel#brand {color:#f3f9fb; font-size:19px; font-weight:700;}
QLabel#brandMeta {color:#aac1cf; font-family:"Segoe UI"; font-size:12px;}
QLabel#section {color:#20394b; font-size:14px; font-weight:700;}
QLabel#muted {color:#526c7c;}
QFrame#card, QFrame#footer {background:white; border:1px solid #cddae1; border-radius:4px;}
QFrame#drop {background:transparent;}
QLabel#notice {background:#fff4d9; color:#694b15; padding:4px; border-radius:3px;}
QLabel#chip {color:#0a665c; background:#e3f3ef; border-radius:4px; padding:4px 9px; font-weight:600;}
QPushButton {background:#fff; border:1px solid #b5c6cf; border-radius:3px; padding:3px 8px; font-weight:600;}
QPushButton:hover {background:#e9f4f2; border-color:#368e84;}
QPushButton:pressed {background:#d4ebe5;}
QPushButton#primary {color:white; background:#117c71; border-color:#117c71; padding:4px 16px;}
QPushButton#primary:hover {background:#08665d;}
QPushButton:disabled {background:#eff2f4; border-color:#dce3e6; color:#8496a0;}
QPushButton#primary:disabled {background:#dce2e6; border-color:#c0cbd1; color:#566973;}
QPushButton#nav {background:transparent; color:#b5c8d3; border:0; border-radius:3px; padding:4px 12px;}
QPushButton#nav:checked {background:#294b5c; color:#ffffff;}
QPushButton#nav:hover {background:#224250;} QPushButton#nav:disabled {color:#7893a4;}
QPushButton:focus, QLineEdit:focus, QComboBox:focus, QSpinBox:focus {border:2px solid #179987;}
QLineEdit, QSpinBox, QComboBox {background:white; border:1px solid #bdccd4; border-radius:3px; padding:3px;}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {background:#e5eaed; color:#647681; border-color:#cad3d9;}
QCheckBox:disabled {color:#667782;}
QCheckBox {spacing:7px;}
QTableWidget, QPlainTextEdit, QTextBrowser, QListWidget {background:white; alternate-background-color:#f6f9fa; border:1px solid #dbe4e9; border-radius:4px; selection-background-color:#cce9e4; selection-color:#16342f;}
QTableWidget::item {padding-left:5px;}
QListWidget::item {padding:3px 4px; border-bottom:1px solid #edf1f3;}
QHeaderView::section {background:#eef3f6; color:#435d70; border:0; padding:3px; font-weight:600;}
QTabWidget::pane {background:white; border:1px solid #d6e1e7;}
QTabBar::tab {padding:4px 10px; color:#5b7180; background:#e9eff2;}
QSplitter::handle {background:#d6e1e7;}
QTabBar::tab:selected {background:white; color:#0b7567; border-bottom:2px solid #138978;}
QProgressBar {border:none; background:#dee8ed; border-radius:2px; max-height:4px;}
QProgressBar::chunk {background:#22a58f;}
QToolTip {color:#fff; background:#253e4c; border:0; padding:4px;}
"""
