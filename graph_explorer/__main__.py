import sys

from PyQt6.QtWidgets import QApplication, QMessageBox

from review_studio.visuals import setup
from .window import Explorer, STYLE


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("AutoMIL 知识图谱浏览器")
    setup(app)
    app.setStyleSheet(app.styleSheet() + STYLE)
    try:
        window = Explorer()
    except (OSError, KeyError, ValueError) as exc:
        QMessageBox.critical(None, "图谱加载失败", str(exc))
        return 1
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
