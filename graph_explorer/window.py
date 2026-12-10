from html import escape

from PyQt6.QtCore import QPointF, QRect, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QIcon, QKeySequence, QPixmap, QShortcut, QTextCursor
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog,
                             QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                             QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
                             QSplitter, QStyle, QStyledItemDelegate, QTabWidget,
                             QTextBrowser, QVBoxLayout, QWidget)

from review_studio import graph_text as zh
from review_studio.visuals import icon
from .canvas import GraphCanvas
from .data import Dataset, DOMAINS, EDITIONS, KINDS, RELATIONS
from .layout import coordinates

FIELDS = zh.FIELDS | {
    "key": "实体编号", "gid": "全局编号", "kind": "实体类型", "name": "名称", "release": "图谱版本",
    "aliases": "识别别名", "mode": "模式", "role": "角色", "definition": "定义", "text": "原文",
    "domain": "知识领域", "record_type": "条目类型", "record_id": "知识条目编号", "path": "资料路径",
    "sha256": "SHA-256", "line_start": "起始行", "line_end": "结束行", "line_numbers": "行号",
    "section": "小节", "layer": "图层", "edge_id": "关系编号", "rule_id": "规则编号", "asil": "ASIL",
    "tool": "工具", "tool_version": "工具版本", "anchor": "定位标记", "baseline": "基线",
    "category": "类别", "category_source": "分类依据", "claim_kind": "陈述类型",
    "passage_kind": "段落类型", "resource_kind": "资料类型", "source_key": "来源编号",
    "table_header": "表头", "matched_terms": "匹配术语", "method_id": "方法编号",
    "origin_records": "来源条目", "source_lines": "原文行号",
}

STYLE = """
QMainWindow, QWidget#base {background:#eef2f3;}
QFrame#mast {background:#132b37;}
QLabel#brand {font-family:'Segoe UI';font-size:18pt;font-weight:700;color:#ffffff;}
QLabel#mastTitle {color:#e8f4f2;font-size:13pt;font-weight:600;}
QLabel#mastLabel {color:#b6cbd0;font-size:9pt;}
QFrame#tools, QWidget#side, QFrame#viewportFooter {background:#ffffff;}
QFrame#tools {border-bottom:1px solid #cdd9dc;}
QLabel#muted {color:#526972;font-size:9pt;}
QLabel#section {font-size:13pt;font-weight:700;color:#183944;}
QLabel#number {font-family:'Segoe UI';font-size:24pt;font-weight:650;color:#143d44;}
QLabel#scopeLabel {background:#173a49;color:#daefee;border:1px solid #44626f;border-radius:4px;padding:4px 9px;font-size:9pt;}
QPushButton#mode {padding:5px 12px;}
QPushButton#mode:checked {background:#16695f;color:white;font-weight:650;border:1px solid #16695f;}
QPushButton#mastButton {color:#e2f1ee;background:#1e404d;border:1px solid #49636d;}
QComboBox#edition {background:#f4f9f9;color:#143741;font-weight:600;}
QTabWidget::pane {border:0;}
QTabBar::tab {padding:8px 12px;}
QTextBrowser, QListWidget, QTableWidget {border:1px solid #d8e2e3;}
QStatusBar {background:#e9eff0;}
"""


def label(text, role="muted"):
    result = QLabel(text)
    result.setObjectName(role)
    result.setTextFormat(Qt.TextFormat.PlainText)
    return result


def action(text, fn, role=""):
    b = QPushButton(text)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if role:
        b.setObjectName(role)
    b.clicked.connect(fn)
    return b


def vertical(w, padding=0, spacing=8):
    layout = QVBoxLayout(w)
    layout.setContentsMargins(padding,padding,padding,padding)
    layout.setSpacing(spacing)
    return layout


def horizontal(w=None, padding=0, spacing=8):
    layout = QHBoxLayout(w)
    layout.setContentsMargins(padding,0,padding,0)
    layout.setSpacing(spacing)
    return layout


def colored_item(text, hue):
    item = QListWidgetItem(text)
    pix = QPixmap(10,10)
    pix.fill(QColor(hue))
    item.setIcon(QIcon(pix))
    return item


class DomainLegend(QStyledItemDelegate):
    """Clickable legend with a common count scale within the selected dataset."""

    def sizeHint(self, option, index):
        return QSize(185, 36)

    def paint(self, painter, option, index):
        name, count, peak, hue = index.data(Qt.ItemDataRole.UserRole + 1)
        rect = option.rect.adjusted(9, 0, -9, 0)
        painter.save()
        if option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver):
            painter.fillRect(option.rect, QColor("#e9f2f3"))
        text_rect = QRect(rect.left(), rect.top(), rect.width(), 25)
        painter.setPen(QColor("#23404c"))
        shown = option.fontMetrics.elidedText(name, Qt.TextElideMode.ElideRight, max(40, rect.width()-48))
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, shown)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{count:,}")
        track = QRect(rect.left(), rect.top()+26, rect.width(), 3)
        painter.fillRect(track, QColor("#ebf0f2"))
        track.setWidth(max(3, round(rect.width()*count/peak)))
        painter.fillRect(track, QColor(hue))
        painter.restore()


class Explorer(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("AutoMIL · 全库知识图谱浏览器")
        self.setWindowIcon(icon("graph","#387f75",32))
        self.setMinimumSize(940,620)
        available = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1440, available.width() - 32), min(866, available.height() - 56))
        self.cache = {}
        self.selected = self.local = None
        self.trail = []
        self.visible_ids, self.visible_edges = [], []
        root = QWidget()
        root.setObjectName("base")
        self.setCentralWidget(root)
        main = vertical(root,0,0)

        mast = QFrame()
        mast.setObjectName("mast")
        mast.setFixedHeight(62)
        top = horizontal(mast,18,12)
        logo = QLabel()
        logo.setPixmap(icon("mark","#91d9c4",32).pixmap(32,32))
        top.addWidget(logo)
        top.addWidget(label("AutoMIL","brand"))
        top.addWidget(label("／","mastLabel"))
        top.addWidget(label("知识图谱浏览器","mastTitle"))
        top.addStretch()
        top.addWidget(label("数据集","mastLabel"))
        self.edition = QComboBox()
        self.edition.setObjectName("edition")
        for key,(name,_) in EDITIONS.items():
            self.edition.addItem(name,key)
        top.addWidget(self.edition)
        self.fullscreen = action("全屏  F11",self.toggle_fullscreen,"mastButton")
        top.addWidget(self.fullscreen)
        main.addWidget(mast)

        tools = QFrame()
        tools.setFixedHeight(54)
        tools.setObjectName("tools")
        bar = horizontal(tools,16)
        self.planar = action("2D 平面",lambda:self.mode(False),"mode")
        self.spatial = action("3D 空间",lambda:self.mode(True),"mode")
        for b in (self.planar,self.spatial):
            b.setCheckable(True)
            bar.addWidget(b)
        self.spatial.setChecked(True)
        bar.addSpacing(8)
        self.domain = QComboBox()
        self.kind = QComboBox()
        self.rel = QComboBox()
        for combo,title in ((self.domain,"空间分组"),(self.kind,"实体类型"),(self.rel,"关系类型")):
            combo.setAccessibleName(title)
            combo.setToolTip(title)
            combo.setMinimumContentsLength(8)
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            bar.addWidget(combo)
        self.reset = action("重置视图",self.reset_all)
        bar.addWidget(self.reset)
        bar.addStretch()
        self.search = QLineEdit()
        self.search.setMinimumWidth(155)
        self.search.setMaximumWidth(300)
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索名称、术语或编号   Ctrl+F")
        bar.addWidget(self.search,2)
        main.addWidget(tools)

        split = QSplitter()
        split.setChildrenCollapsible(False)
        split.setHandleWidth(4)
        main.addWidget(split,1)
        map_panel = QWidget()
        map_layout = vertical(map_panel,0,0)
        self.canvas = GraphCanvas()
        map_layout.addWidget(self.canvas,1)
        self.scope = label("","scopeLabel")
        self.scope.setParent(self.canvas)
        self.scope.move(15,14)
        self.scope.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        footer = QFrame()
        footer.setObjectName("viewportFooter")
        footer.setFixedHeight(43)
        foot = horizontal(footer,12,6)
        self.gesture = label("")
        foot.addWidget(self.gesture,1)
        self.rotation = QCheckBox("自动旋转")
        self.rotation.setToolTip("缓慢旋转三维全图，点击画布即可暂停")
        self.orbit_timer = QTimer(self)
        self.orbit_timer.setInterval(40)
        self.orbit_timer.timeout.connect(self.canvas.orbit)
        self.rotation.toggled.connect(lambda on: self.orbit_timer.start() if on else self.orbit_timer.stop())
        self.canvas.interaction_started.connect(lambda: self.rotation.setChecked(False))
        foot.addWidget(self.rotation)
        self.show_labels = QCheckBox("标签")
        self.show_labels.setChecked(True)
        foot.addWidget(self.show_labels)
        foot.addWidget(action("−",lambda:self.canvas.change_zoom(1/1.3)))
        self.zoom = label("100%")
        self.zoom.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom.setMinimumWidth(40)
        foot.addWidget(self.zoom)
        foot.addWidget(action("＋",lambda:self.canvas.change_zoom(1.3)))
        foot.addWidget(action("适应视图",self.canvas.home))
        map_layout.addWidget(footer)
        split.addWidget(map_panel)

        side = QWidget()
        side.setObjectName("side")
        side.setMinimumWidth(280)
        side.setMaximumWidth(600)
        side_layout = vertical(side,12,6)
        self.tabs = QTabWidget()
        side_layout.addWidget(self.tabs)
        self.tabs.addTab(self.overview_page(),"概览")
        self.tabs.addTab(self.node_page(),"实体")
        self.tabs.addTab(self.search_page(),"搜索")
        split.addWidget(side)
        split.setStretchFactor(0,1)
        split.setStretchFactor(1,0)
        split.setSizes([1100,330])

        self.state = label("")
        self.statusBar().addWidget(self.state,1)
        self.release = label("")
        self.statusBar().addPermanentWidget(self.release)
        self.canvas.scale_changed.connect(lambda n:self.zoom.setText(f"{n}%"))
        self.canvas.picked.connect(self.select_node)
        self.canvas.focus_requested.connect(self.focus_node)
        self.show_labels.toggled.connect(self.toggle_labels)
        self.edition.currentIndexChanged.connect(self.load)
        self.search.textChanged.connect(self.find)
        self.search.returnPressed.connect(self.choose_search)
        for combo in (self.domain,self.kind,self.rel):
            combo.currentIndexChanged.connect(self.change_filter)
        self.shortcuts = [QShortcut(QKeySequence("F11"),self,activated=self.toggle_fullscreen),
                          QShortcut(QKeySequence("Ctrl+F"),self,activated=self.start_search),
                          QShortcut(QKeySequence("Alt+Left"),self,activated=self.back)]
        self.load()

    def overview_page(self):
        page = QWidget()
        layout = vertical(page,4,9)
        self.dataset_title = label("","section")
        layout.addWidget(self.dataset_title)
        numbers = horizontal()
        self.n_count = label("","number")
        self.e_count = label("","number")
        for number,caption in ((self.n_count,"实体"),(self.e_count,"有向关系")):
            group = QWidget()
            cell = vertical(group,0,0)
            cell.addWidget(number)
            cell.addWidget(label(caption))
            numbers.addWidget(group,1)
        layout.addLayout(numbers)
        layout.addSpacing(7)
        layout.addWidget(label("知识领域","section"))
        self.group_list = QListWidget()
        self.group_list.setAccessibleName("点击知识领域以筛选全图")
        self.group_list.setItemDelegate(DomainLegend(self.group_list))
        self.group_list.itemClicked.connect(self.choose_group)
        self.group_list.itemActivated.connect(self.choose_group)
        layout.addWidget(self.group_list,1)
        note = label("分组优先采用条目所属领域。缺少归属时按最近的图谱关联放置，距离并列的实体归入「跨域共用」。")
        note.setWordWrap(True)
        layout.addWidget(note)
        return page

    def node_page(self):
        page = QWidget()
        layout = vertical(page,3,6)
        top = horizontal()
        self.back_btn = action("‹ 返回",self.back)
        self.near = action("只看邻域",self.toggle_local)
        top.addWidget(self.back_btn)
        top.addStretch()
        top.addWidget(self.near)
        layout.addLayout(top)
        self.detail = QTextBrowser()
        self.detail.setOpenLinks(False)
        self.detail.document().setDocumentMargin(10)
        layout.addWidget(self.detail,4)
        actions = horizontal()
        self.source_btn = action("阅读原始资料…",self.read_source)
        actions.addWidget(self.source_btn, 1)
        self.properties_btn = action("全部属性…",self.node_properties)
        actions.addWidget(self.properties_btn)
        layout.addLayout(actions)
        self.edge_count = label("")
        layout.addWidget(self.edge_count)
        self.links = QListWidget()
        self.links.itemActivated.connect(self.follow)
        layout.addWidget(self.links,3)
        self.edge_btn = action("查看所选关系属性…",self.edge_properties)
        layout.addWidget(self.edge_btn)
        return page

    def search_page(self):
        page = QWidget()
        layout = vertical(page,3,6)
        self.search_info = label("输入中文名称、英文术语或实体编号。")
        self.search_info.setWordWrap(True)
        layout.addWidget(self.search_info)
        self.results = QListWidget()
        self.results.itemActivated.connect(self.follow_search)
        layout.addWidget(self.results)
        self.open_result = action("定位所选实体",self.choose_search)
        layout.addWidget(self.open_result)
        return page

    def set_options(self, combo, first, values):
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(first,"")
        for key,text in values:
            combo.addItem(text,key)
        combo.blockSignals(False)

    def load(self,*_):
        key = self.edition.currentData()
        if key not in self.cache:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                graph = Dataset(key)
                self.cache[key] = graph,coordinates(graph)
            except (OSError, KeyError, ValueError) as exc:
                if not hasattr(self, "data"):
                    raise
                self.edition.blockSignals(True)
                self.edition.setCurrentIndex(self.edition.findData(self.data.edition))
                self.edition.blockSignals(False)
                QMessageBox.critical(self, "图谱加载失败", str(exc))
                return
            finally:
                QApplication.restoreOverrideCursor()
        self.data,pos = self.cache[key]
        self.rotation.setChecked(False)
        self.canvas.load(self.data,pos)
        self.selected = self.local = None
        self.trail.clear()
        self.search.clear()
        self.set_options(self.domain,"全部领域",[(k,(k+" · " if k.startswith("K") else "")+v[0])
                         for k,v in DOMAINS.items() if k in self.data.group_counts])
        self.set_options(self.kind,"全部实体类型",[(k,KINDS.get(k,k)) for k in sorted(self.data.kinds)])
        self.set_options(self.rel,"全部关系类型",[(k,RELATIONS.get(k,k)) for k in sorted(self.data.relations)])
        self.dataset_title.setText(self.data.title)
        self.n_count.setText(f"{len(self.data.nodes):,}")
        self.e_count.setText(f"{len(self.data.edges):,}")
        self.release.setText("图谱版本  "+self.data.release+"    ")
        self.group_list.clear()
        for g,(name,hue) in DOMAINS.items():
            n = self.data.group_counts[g]
            if n:
                display = (g+"  " if g.startswith("K") else "")+name
                item = QListWidgetItem(f"{display}  {n:,}")
                item.setData(Qt.ItemDataRole.UserRole,g)
                item.setData(Qt.ItemDataRole.UserRole + 1, (display, n, max(self.data.group_counts.values()), hue))
                self.group_list.addItem(item)
        self.refresh()
        self.tabs.setCurrentIndex(0)

    def change_filter(self,*_):
        self.local=None
        self.trail.clear()
        for row in range(self.group_list.count()):
            item = self.group_list.item(row)
            item.setSelected(item.data(Qt.ItemDataRole.UserRole) == self.domain.currentData())
        self.refresh()
        # Show the actual matching search list as filters narrow an active query.
        if self.search.text().strip():
            self.tabs.setCurrentIndex(2)

    def refresh(self):
        self.visible_ids,self.visible_edges = self.data.visible(self.domain.currentData(),self.kind.currentData(),
                                                               self.rel.currentData(),self.local)
        if self.selected not in self.visible_ids:
            self.selected=None
        self.canvas.selected=self.selected
        self.canvas.set_scope(self.visible_ids,self.visible_edges,self.local)
        self.update_scope()
        self.render_node()
        self.find(self.search.text(),switch=False)

    def update_scope(self):
        visible=len(self.visible_ids)
        self.state.setText(f"可见 {visible:,} / {len(self.data.nodes):,} 个实体     ·     "
                           f"{len(self.visible_edges):,} / {len(self.data.edges):,} 条关系")
        name = ("一跳邻域" if self.local is not None else "全图" if visible==len(self.data.nodes) and
                len(self.visible_edges)==len(self.data.edges) else "筛选视图")
        self.scope.setText(("三维空间" if self.canvas.spatial else "二维平面")+"   /   "+name)
        self.scope.adjustSize()
        motion = "拖动旋转 · 右键平移" if self.canvas.spatial else "拖动平移"
        self.gesture.setText(motion+" · 滚轮缩放 · 双击展开邻域")
        self.scope.raise_()

    def mode(self, spatial):
        if not spatial:
            self.rotation.setChecked(False)
        self.rotation.setEnabled(spatial)
        self.spatial.setChecked(spatial)
        self.planar.setChecked(not spatial)
        self.canvas.set_spatial(spatial)
        self.update_scope()

    def choose_group(self,item):
        self.domain.setCurrentIndex(self.domain.findData(item.data(Qt.ItemDataRole.UserRole)))

    def reset_all(self):
        self.rotation.setChecked(False)
        self.selected=self.local=None
        self.trail.clear()
        for combo in (self.domain,self.kind,self.rel):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self.search.clear()
        self.group_list.clearSelection()
        self.refresh()
        self.canvas.home()
        self.tabs.setCurrentIndex(0)

    def toggle_labels(self,on):
        self.canvas.labels=on
        self.canvas.update()

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()
        self.fullscreen.setText("退出全屏  F11" if self.isFullScreen() else "全屏  F11")

    def start_search(self):
        self.search.setFocus()
        self.search.selectAll()

    def find(self,text,switch=True):
        self.results.clear()
        matches=self.data.search(text,self.visible_ids)
        for i in matches:
            node=self.data.nodes[i]
            item=colored_item(self.data.names[i],DOMAINS[self.data.groups[i]][1])
            item.setData(Qt.ItemDataRole.UserRole,i)
            item.setToolTip(node["key"]+"\n"+node["name"])
            self.results.addItem(item)
        self.open_result.setEnabled(bool(matches))
        if matches:
            self.results.setCurrentRow(0)
        if text.strip():
            self.search_info.setText(f"当前视图找到 {len(matches):,} 个实体。双击结果可定位。" if matches else
                                     "当前范围没有匹配的实体。可修改关键词或重置筛选。")
            if switch:
                self.tabs.setCurrentIndex(2)
        else:
            self.search_info.setText("输入中文名称、英文术语或实体编号。")
            if switch and self.tabs.currentIndex()==2:
                self.tabs.setCurrentIndex(0)

    def choose_search(self):
        item=self.results.currentItem()
        if item:
            self.follow_search(item)

    def follow_search(self,item):
        i=item.data(Qt.ItemDataRole.UserRole)
        self.select_node(i)
        self.center_selected()

    def center_selected(self):
        if self.selected is None:
            return
        # Apply any pending zoom or resize before reading the projected coordinate.
        self.canvas.repaint()
        if self.selected in self.canvas.screen:
            x,y,_=self.canvas.screen[self.selected]
            self.canvas.pan+=QPointF(self.canvas.width()/2-x,self.canvas.height()/2-y)
            self.canvas.update()

    def select_node(self,i,remember=True):
        self.rotation.setChecked(False)
        if remember and self.selected is not None and self.selected!=i:
            self.trail.append((self.selected,self.local))
        self.selected=i
        if self.local is not None and i not in self.visible_ids:
            self.local=i
            self.refresh()
        self.canvas.selected=i
        self.canvas.update()
        self.render_node()
        self.tabs.setCurrentIndex(1)

    def focus_node(self,i):
        self.select_node(i)
        self.local=i
        self.refresh()

    def toggle_local(self):
        self.local=None if self.local is not None else self.selected
        self.refresh()

    def back(self):
        if self.trail:
            self.selected,self.local=self.trail.pop()
            self.refresh()
            self.tabs.setCurrentIndex(1)
            self.center_selected()

    def render_node(self):
        i=self.selected
        self.links.clear()
        self.back_btn.setEnabled(bool(self.trail))
        self.near.setEnabled(i is not None)
        self.properties_btn.setEnabled(i is not None)
        self.near.setText("退出邻域" if self.local is not None else "只看邻域")
        self.source_btn.setEnabled(i is not None and self.data.source_file(i) is not None)
        if i is None:
            self.detail.setPlainText("单击图中实体查看内容，双击实体只看一跳邻域。")
            self.edge_count.setText("相邻关系")
            self.edge_btn.setEnabled(False)
            return
        n=self.data.nodes[i]
        group=self.data.groups[i]
        domain=DOMAINS[group][0]
        if not self.data.direct[i]:
            domains="、".join(self.data.affinities[i])
            domain += ("（按图谱关联推定："+domains+"）") if domains else "（无领域关联）"
        def field(title,value):
            if not value:
                return ""
            return ('<p style="color:#26746b"><b>'+escape(title)+'</b></p><p>'+
                    escape(str(value)).replace("\n","<br>")+'</p>')
        title=escape(self.data.names[i])
        body=n.get("text") or n.get("definition","")
        translated=zh.advice(n["key"],body) if self.data.edition=="review" else body
        html=(f'<h3 style="color:#183844">{title}</h3>'+
              field("实体编号",n["key"])+field("类型与空间分组",KINDS.get(n["kind"],n["kind"])+"  ·  "+domain)+
              field("原始名称",n["name"] if n["name"]!=self.data.names[i] else "")+
              field("内容",translated)+field("英文原文",body if translated!=body else "")+
              field("识别别名",n.get("aliases"))+field("来源位置",n.get("path") or n.get("address")))
        self.detail.setHtml(html)
        available=set(self.visible_edges)
        edges=[idx for idx in self.data.incident[i] if idx in available]
        self.edge_count.setText(f"当前视图的相邻关系  ·  {len(edges)}    双击跳转实体")
        for idx in edges:
            e=self.data.edges[idx]
            outgoing=e.source==i
            other=e.target if outgoing else e.source
            arrow="→" if outgoing else "←"
            item=QListWidgetItem(f"{arrow} {RELATIONS.get(e.kind,e.kind)}   {self.data.names[other]}")
            item.setData(Qt.ItemDataRole.UserRole,(idx,other))
            item.setToolTip(f"{self.data.nodes[e.source]['key']}  →  {e.kind}  →  {self.data.nodes[e.target]['key']}")
            self.links.addItem(item)
        self.edge_btn.setEnabled(bool(edges))
        if edges:
            self.links.setCurrentRow(0)

    def follow(self,item):
        _,other=item.data(Qt.ItemDataRole.UserRole)
        if self.local is not None:
            self.focus_node(other)
        else:
            self.select_node(other)
            self.center_selected()

    def node_properties(self):
        if self.selected is not None:
            node = self.data.nodes[self.selected]
            self.text_dialog("实体原始属性", "\n\n".join(f"{FIELDS.get(k,k)}  [{k}]\n{v}" for k,v in node.items()))

    def edge_properties(self):
        item=self.links.currentItem()
        if not item:
            return
        idx,_=item.data(Qt.ItemDataRole.UserRole)
        edge=self.data.edges[idx]
        fields={"起点":self.data.names[edge.source]+" · "+self.data.nodes[edge.source]["key"],
                "关系":RELATIONS.get(edge.kind,edge.kind)+" · "+edge.kind,
                "终点":self.data.names[edge.target]+" · "+self.data.nodes[edge.target]["key"]}
        for k,v in edge.record.items():
            if k not in {"start","end","type","start_gid","end_gid"}:
                fields[FIELDS.get(k,k)]=v
        self.text_dialog("有向关系属性","\n\n".join(f"{k}\n{v}" for k,v in fields.items()))

    def read_source(self):
        if self.selected is None:
            return
        i=self.selected
        path=self.data.source_file(i)
        if not path:
            return
        n=self.data.nodes[i]
        text=path.read_text(encoding="utf-8-sig")
        line=int(n.get("line_start",1))
        if n["kind"]=="ReviewCheck":
            line=next((j for j,s in enumerate(text.splitlines(),1) if s.startswith("["+n["key"]+"]")),1)
        self.text_dialog(f"{path.name}  ·  第 {line} 行",text,line)

    def text_dialog(self,title,text,line=None):
        dlg=QDialog(self)
        dlg.setWindowTitle(title)
        dlg.resize(800,550)
        view=QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(text)
        layout=vertical(dlg,12)
        layout.addWidget(view)
        if line:
            cursor=QTextCursor(view.document().findBlockByNumber(line-1))
            cursor.select(QTextCursor.SelectionType.LineUnderCursor)
            view.setTextCursor(cursor)
            QTimer.singleShot(0,view.centerCursor)
        dlg.exec()
