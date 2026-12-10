"""Native workbench theme, navigation symbols and evidence relationship views."""
import math
import os
from pathlib import Path
from PyQt6.QtCore import Qt, QRectF, QPointF, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen, QBrush, QFont, QIcon, QPixmap, QPainterPath, QPolygonF, QFontDatabase,QFontMetricsF
from PyQt6.QtWidgets import QWidget, QGraphicsView, QGraphicsScene, QGraphicsItem, QGraphicsRectItem
from .graph_text import RELATIONS, caption

INK="#172d39"
TEAL="#09675d"
PALETTE={"ABOUT":"#286588","MATCHES":"#286588","SUPPORTED_BY":"#157365","USES_METHOD":"#75589a",
         "CHECKS_FOR":"#97502d","NEEDS_EVIDENCE":"#42647c","APPLIES_RULE":"#696298"}
STYLE="""
* {font-family:'Microsoft YaHei UI','Segoe UI',sans-serif; font-size:10pt; color:#213642;}
QMainWindow,QDialog,QWidget#body {background:#f5f7f8;}
QFrame#rail {background:#152c37;border:0;}
QLabel#brand {font-family:'Segoe UI';font-weight:700;color:white;font-size:17pt;}
QLabel#railsub {color:#9db9be;font-size:9pt;}
QLabel#railgroup {color:#a2b7bc;font-size:9pt;padding-left:6px;}
QPushButton#nav {text-align:left;background:transparent;color:#c6d5d9;font-weight:500;border:0;border-radius:4px;padding:11px 10px;}
QPushButton#nav:hover {background:#203e49;color:white;}
QPushButton#nav:checked {background:#28525a;color:white;font-weight:600;border-left:3px solid #79d8be;}
QPushButton#nav:disabled {color:#93a6ab;}
QFrame#top,QFrame#panel {background:white;border:1px solid #d3dde1;border-radius:5px;}
QFrame#top {border:0;border-bottom:1px solid #d3dde1;border-radius:0;}
QLabel#heading {font-size:20pt;font-weight:700;color:#142d39;}
QLabel#section {font-weight:700;font-size:11pt;}
QLabel#muted {color:#556b76;}
QLabel#over {font-family:'Segoe UI';font-size:9pt;color:#27665f;font-weight:700;}
QLabel#badge {color:#15645e;background:#e1f0ec;padding:4px 8px;border-radius:3px;font-size:9pt;}
QPushButton,QToolButton,QComboBox,QSpinBox,QLineEdit {background:white;border:1px solid #bbcace;border-radius:4px;padding:5px 9px;min-height:19px;}
QPushButton:hover,QToolButton:hover {background:#edf4f3;border-color:#78a69f;}
QPushButton:focus,QComboBox:focus,QLineEdit:focus,QSpinBox:focus {border-color:#187b74;}
QPushButton#primary {background:#15675e;color:white;border:1px solid #15675e;font-weight:600;}
QPushButton#primary:hover {background:#0a534c;}
QPushButton:disabled,QToolButton:disabled {color:#87979e;background:#edf0f1;border-color:#dce3e6;}
QPushButton#primary:disabled {background:#dce5e4;color:#728882;border-color:#d4dfdd;}
QTableWidget,QListWidget,QTextBrowser,QPlainTextEdit,QGraphicsView {background:white;alternate-background-color:#f7f9fa;border:1px solid #d1dcdf;selection-background-color:#d6ebe6;selection-color:#153e39;}
QTableWidget {gridline-color:#e9eef0;}
QTableWidget::item {padding:4px;border-bottom:1px solid #e9eef0;}
QHeaderView::section {background:#edf2f3;border:0;border-bottom:1px solid #cbd7da;color:#46606c;font-size:9pt;font-weight:600;padding:7px 5px;text-align:left;}
QTabWidget::pane {background:white;border:1px solid #cdd9dc;}
QTabBar::tab {background:transparent;padding:8px 14px;color:#536874;border-bottom:2px solid transparent;}
QTabBar::tab:selected {color:#0e655c;border-bottom:2px solid #13766a;font-weight:600;}
QSplitter::handle {background:#e9eeef;}
QStatusBar {background:#eaf0f1;color:#4c626b;border-top:1px solid #d5dfe2;}
QMenu {background:white;padding:4px;border:1px solid #cbd8db;}
QMenu::item {padding:7px 24px 7px 9px;}
QMenu::item:selected {background:#dceeea;}
QToolTip {background:#172f39;color:white;border:1px solid #34535b;padding:4px;}
"""

def setup(app):
    if os.name=="nt" and not QFontDatabase.families():
        fonts=Path(os.environ.get("WINDIR","C:/Windows"))/"Fonts"
        for filename in ("msyh.ttc","msyhbd.ttc","segoeui.ttf","segoeuib.ttf","consola.ttf"):
            QFontDatabase.addApplicationFont(str(fonts/filename))
    app.setFont(QFont("Microsoft YaHei UI",10));app.setStyle("Fusion");app.setStyleSheet(STYLE)

# Hand-drawn monochrome icons keep selected, hover and high-DPI states consistent.
SYMBOLS={
 "home":[[(3,10),(12,3),(21,10)],[(5,9),(5,21),(19,21),(19,9)],[(10,21),(10,14),(14,14),(14,21)]],
 "file":[[(5,3),(14,3),(19,8),(19,21),(5,21),(5,3)],[(14,3),(14,8),(19,8)],[(8,13),(16,13)],[(8,17),(14,17)]],
 "wave":[[(2,13),(6,13),(9,5),(13,20),(16,10),(19,13),(22,13)]],
 "graph":[[(5,12),(17,5)],[(5,12),(17,19)]],
 "report":[[(5,3),(19,3),(19,21),(5,21),(5,3)],[(8,8),(16,8)],[(8,12),(16,12)],[(8,16),(13,16)]],
 "clock":[[(12,6),(12,12),(16,14)]],
 "settings":[[(3,7),(21,7)],[(3,16),(21,16)]],
 "plus":[[(12,4),(12,20)],[(4,12),(20,12)]],
 "mark":[[(2,18),(9,4),(13,12),(17,4),(22,17)],[(6,18),(17,18)]],
}
def icon(name,color="#bdd1d3",size=24):
    pix=QPixmap(size*2,size*2)
    pix.fill(Qt.GlobalColor.transparent)
    p=QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size*2/24,size*2/24)
    p.setPen(QPen(QColor(color),1.7,Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap,Qt.PenJoinStyle.RoundJoin))
    for points in SYMBOLS.get(name,[]):
        p.drawPolyline(QPolygonF([QPointF(x,y) for x,y in points]))
    if name=="graph":
        p.setBrush(QColor("#193640"))
        for x,y in ((5,12),(17,5),(17,19)):
            p.drawEllipse(QPointF(x,y),2.7,2.7)
    if name=="clock":
        p.drawEllipse(QPointF(12,12),9,9)
    if name=="settings":
        for x,y in ((8,7),(16,16)):
            p.setBrush(QColor(color));p.drawEllipse(QPointF(x,y),2,2)
    p.end()
    pix.setDevicePixelRatio(2)
    return QIcon(pix)


class Pipeline(QWidget):
    """Landing-page schematic showing the actual flow and cloud boundary."""
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(140)
        self.setMaximumHeight(182)
        self.setAccessibleName("模型选择输入与观测，依次执行符号工具与知识图谱，按需补证后提交中文报告")

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r=self.rect().adjusted(1,1,-1,-1)
        p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor("#183b46"));p.drawRoundedRect(QRectF(r),7,7)
        p.setPen(QPen(QColor("#29505a"),1))
        for x in range(14,r.width()-5,16):
            for y in range(12,r.height()-5,16):
                p.drawPoint(x,y)
        margin=27
        def write(x,y,msg,color,size,bold=False):
            f=QFont("Microsoft YaHei UI");f.setPointSize(size);f.setBold(bold)
            p.setFont(f);p.setPen(QColor(color));p.drawText(QPointF(x,y),msg)
        write(margin,29,"审查流程", "#d9eeee",11,True)
        labels=[("案例建模","源码、需求与模型选参"),("符号分析","Cppcheck · CBMC · KLEE"),("知识检索","审查方法与来源"),("模型决策","按需补证与中文报告")]
        width=(r.width()-margin*2)/4
        cy=r.height()*0.46
        p.setPen(QPen(QColor("#70afa8"),1.4))
        p.drawLine(QPointF(margin+7,cy),QPointF(margin+3*width,cy))
        for i,(title,detail) in enumerate(labels):
            x=margin+i*width
            p.setPen(QPen(QColor("#97d4c8"),1.6));p.setBrush(QColor("#183b46"))
            p.drawEllipse(QPointF(x+4,cy),5,5)
            if i==3:
                p.setBrush(QColor("#98d6c4"));p.drawEllipse(QPointF(x+4,cy),2,2)
            write(x,cy+32,title,"#ffffff",13,True)
            write(x,cy+55,detail,"#c4dcdb",9)
        p.end()


class GraphView(QGraphicsView):
    picked=pyqtSignal(str)
    def __init__(self):
        super().__init__()
        self.canvas=QGraphicsScene(self)
        self.setScene(self.canvas)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setBackgroundBrush(QColor("#f3f7f6"))
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setMinimumHeight(160)
    def fit(self):
        if self.canvas.items():
            self.fitInView(self.canvas.sceneRect(),Qt.AspectRatioMode.KeepAspectRatio)
    def resizeEvent(self,event):
        super().resizeEvent(event);self.fit()
    def wheelEvent(self,event):
        factor=1.18 if event.angleDelta().y()>0 else 1/1.18
        if .22<self.transform().m11()*factor<3.5:
            self.scale(factor,factor)
        event.accept()
    def mousePressEvent(self,event):
        item=self.itemAt(event.position().toPoint())
        if item and item.data(0):
            self.picked.emit(item.data(0))
        super().mousePressEvent(event)
    def display(self,key,edges,nodes):
        c=self.canvas;c.clear()
        if not key:
            return
        choices=[e for e in edges if e["start"]==key]
        priority=["ABOUT","CHECKS_FOR","SUPPORTED_BY","USES_METHOD","APPLIES_RULE","NEEDS_EVIDENCE","INTERPRETS"]
        chosen=[]
        for rel in priority+list(dict.fromkeys(e["type"] for e in choices)):
            edge=next((e for e in choices if e["type"]==rel and not any(x["end"]==e["end"] for x in chosen)),None)
            if edge and not any(e["type"]==rel for e in chosen):
                chosen.append(edge)
        chosen=chosen[:6]
        def node(x,y,k,color,main=False):
            w,h=(190,54) if main else (174,46)
            rect=c.addRect(x-w/2,y-h/2,w,h,QPen(QColor(color),1.5),QBrush(QColor(color if main else "#ffffff")))
            name=nodes.get(k,{}).get("name",k)
            font=QFont("Microsoft YaHei UI",10,600)
            chinese=caption(k,nodes)
            short=QFontMetricsF(font).elidedText(chinese,Qt.TextElideMode.ElideRight,int(w-16))
            txt=c.addSimpleText(short,font)
            txt.setBrush(QColor("#ffffff" if main else INK))
            txt.setPos(x-txt.boundingRect().width()/2,y-txt.boundingRect().height()/2)
            for item in (rect,txt):
                item.setData(0,k);item.setToolTip("\n".join(dict.fromkeys((chinese,name,k))));item.setCursor(Qt.CursorShape.PointingHandCursor)
        for i,e in enumerate(chosen):
            side=-1 if i%2==0 else 1
            y=(i//2-(math.ceil(len(chosen)/2)-1)/2)*100
            x=side*320
            end=side*(320-87);start=side*95
            path=QPainterPath(QPointF(start,0))
            path.cubicTo(side*145,0,side*153,y,end,y)
            col=PALETTE.get(e["type"],"#5d7881")
            c.addPath(path,QPen(QColor(col),1.5))
            c.addPolygon(QPolygonF([QPointF(end,y),QPointF(end-side*7,y-3),QPointF(end-side*7,y+3)]),QPen(QColor(col)),QBrush(QColor(col)))
            lab=c.addSimpleText(RELATIONS.get(e["type"],e["type"]),QFont("Microsoft YaHei UI",9))
            lab.setToolTip(e["type"])
            lab.setBrush(QColor(col));lab.setPos(side*165-lab.boundingRect().width()/2,y/2-16)
            node(x,y,e["end"],col)
        node(0,0,key,TEAL,True)
        c.setSceneRect(c.itemsBoundingRect().adjusted(-16,-20,16,20));self.fit()
