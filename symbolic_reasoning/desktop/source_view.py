"""Read-only source and generated-driver inspection within the workbench."""
from pathlib import Path
import re

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QKeySequence, QShortcut, QSyntaxHighlighter, QTextCursor
from PyQt6.QtWidgets import QComboBox, QLineEdit, QSpinBox, QVBoxLayout, QWidget

from .results import editor, read_preview
from .ui import btn, label, row


class CSourceHighlighter(QSyntaxHighlighter):
    tokens = re.compile(
        r'(?P<comment>//.*|/\*.*?(?:\*/|$))|(?P<string>"(?:\\.|[^"\\])*"?|\'(?:\\.|[^\'\\])*\'?)'
        r'|(?P<directive>#\s*[A-Za-z_]\w*)'
        r'|(?P<keyword>\b(?:auto|break|case|char|const|continue|default|do|double|else|enum|extern|float|for|goto|'
        r'if|inline|int|long|register|restrict|return|short|signed|sizeof|static|struct|switch|typedef|union|'
        r'unsigned|void|volatile|while|_Alignas|_Alignof|_Atomic|_Bool|_Complex|_Generic|_Imaginary|_Noreturn|'
        r'_Static_assert|_Thread_local|bool|true|false)\b)'
        r'|(?P<number>\b(?:0[xX][\da-fA-F]+|\d+(?:\.\d*)?(?:[eE][+-]?\d+)?)[fFuUlL]*\b)'
    )
    colors = {"comment": QColor("#627d66"), "string": QColor("#914d22"), "directive": QColor("#67408d"),
              "keyword": QColor("#124e90"), "number": QColor("#0a6863")}

    def highlightBlock(self, text):
        # The displayed line-number prefix ends at the first double space after its digits.
        prefix = re.match(r" *\d+  ", text)
        offset = prefix.end() if prefix else 0
        self.setFormat(0, offset, QColor("#778a99"))
        self.setCurrentBlockState(0)
        if self.previousBlockState() == 1:
            close = text.find("*/", offset)
            end = close + 2 if close >= 0 else len(text)
            self.setFormat(offset, end - offset, self.colors["comment"])
            if close < 0:
                self.setCurrentBlockState(1)
                return
            offset = end
        for token in self.tokens.finditer(text, offset):
            self.setFormat(token.start(), len(token[0]), self.colors[token.lastgroup])
            if token.lastgroup == "comment" and token[0].startswith("/*") and "*/" not in token[0][2:]:
                self.setCurrentBlockState(1)


class SourceView(QWidget):
    dropped = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        self.files = QComboBox()
        self.files.setAccessibleName("源码版本")
        self.functions = QComboBox()
        self.functions.setAccessibleName("跳到函数定义")
        self.functions.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.functions.setMinimumContentsLength(8)
        self.line = QSpinBox()
        self.line.setRange(1, 1)
        self.line.setAccessibleName("源码行号")
        self.jump = btn("定位", lambda: self.go_line(self.line.value()))
        layout.addLayout(row(self.files, self.functions, None, label("行号"), self.line, self.jump))
        self.view = editor()
        self.highlighter = CSourceHighlighter(self.view.document())
        self.view.setAccessibleName("代码预览")
        self.view.setPlaceholderText("打开或拖入一个 C 源文件，即可在这里查看代码。\n也可以从左侧打开已有运行。")
        self.view.setAcceptDrops(False)
        layout.addWidget(self.view, 1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("查找源码文本")
        self.search.returnPressed.connect(self.find_next)
        self.find = btn("查找下一个", self.find_next)
        shortcut = QShortcut(QKeySequence.StandardKey.Find, self, activated=self.focus_search)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.info = label("", "muted")
        layout.addLayout(row(self.search, self.find, None, self.info))
        self.files.currentIndexChanged.connect(self.show_file)
        self.functions.activated.connect(lambda i: self.go_line(self.functions.itemData(i)))
        self.load(None)

    def focus_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def load(self, source, folder=None, plan=None):
        self.definitions = (plan or {}).get("functions", [])
        self.files.blockSignals(True)
        self.files.clear()
        if source:
            self.files.addItem("运行时源码" if folder else "原始源码", folder / "source.c" if folder else source)
        else:
            self.files.addItem("原始源码", None)
        if folder:
            for tool in ("cbmc", "klee"):
                path = folder / f"{tool}_driver.c"
                if path.is_file():
                    self.files.addItem(f"{tool.upper()} 插装源码", path)
        self.files.blockSignals(False)
        self.show_file(0)

    def show_file(self, index):
        path = self.files.currentData()
        self.files.setToolTip(str(path or ""))
        self.view.clear()
        self.search.clear()
        self.functions.clear()
        self.functions.addItem("跳到函数…", None)
        lines = []
        error = ""
        if path:
            try:
                lines = read_preview(path).splitlines()
            except OSError as exc:
                error = f"无法读取 {path.name}"
                self.view.setPlainText(str(exc))
        if lines:
            self.view.setPlainText("\n".join(f"{i:4}  {s}" for i, s in enumerate(lines, 1)))
            if index == 0:
                for fn in self.definitions:
                    if fn.get("line") and fn.get("name"):
                        self.functions.addItem(fn["name"], fn["line"])
        self.functions.setVisible(self.functions.count() > 1)
        self.line.setRange(1, max(1, len(lines)))
        self.line.setValue(1)
        self.line_count = len(lines)
        self.info.setText(error or (f"{len(lines)} 行" if path else ""))
        for control in (self.jump, self.line, self.search, self.find):
            control.setEnabled(bool(lines))

    def go_line(self, line):
        if line and 0 < line <= self.line_count:
            cursor = QTextCursor(self.view.document().findBlockByNumber(line - 1))
            cursor.select(QTextCursor.SelectionType.LineUnderCursor)
            self.view.setTextCursor(cursor)
            self.view.centerCursor()
            self.line.setValue(line)

    def find_next(self):
        term = self.search.text()
        if not term:
            return
        if not self.view.find(term):
            self.view.moveCursor(QTextCursor.MoveOperation.Start)
            if not self.view.find(term):
                self.info.setText("未找到匹配文本")
                return
        line = self.view.textCursor().blockNumber() + 1
        self.line.setValue(line)
        self.info.setText(f"第 {line} 行 / 共 {self.line_count} 行")

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile() and Path(urls[0].toLocalFile()).suffix.lower() == ".c":
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.dropped.emit(Path(event.mimeData().urls()[0].toLocalFile()))
        event.acceptProposedAction()
