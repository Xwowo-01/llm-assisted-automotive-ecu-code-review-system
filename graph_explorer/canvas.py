"""Software-rendered 2D and perspective 3D graph viewport."""
from collections import defaultdict
import math

from PyQt6.QtCore import Qt, QPointF, QRectF, QPoint, pyqtSignal
from PyQt6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QPainter,
                         QPainterPath, QPen, QPolygonF, QRadialGradient)
from PyQt6.QtWidgets import QWidget

from .data import DOMAINS, RELATIONS


def color(value, alpha=255):
    result = QColor(value)
    result.setAlpha(alpha)
    return result


class GraphCanvas(QWidget):
    picked = pyqtSignal(int)
    focus_requested = pyqtSignal(int)
    scale_changed = pyqtSignal(int)
    interaction_started = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(340, 280)
        self.setAccessibleName("交互图谱画布")
        self.data = None
        self.ids, self.edges = [], []
        self.spatial = True
        self.labels = True
        self.selected = self.hover = self.center_node = None
        self.press = self.last = None
        self.dragged = False
        self.yaw, self.pitch = -.19, .19
        self.zoom = 1.
        self.pan = QPointF()
        self.screen = {}
        self.positions = {}
        self.pivot = (0., 0., 0.)
        self.span = (3., 2.)
        self.lens = 4.

    def load(self, data, positions):
        self.data = data
        self.global_positions = positions
        self.selected = self.hover = None
        self.yaw, self.pitch = -.19, .19

    def set_scope(self, nodes, edges, center=None):
        self.ids, self.edges, self.center_node = nodes, edges, center
        self.hover = None
        self.positions = self.global_positions
        if center is not None:
            # Spread a single node's neighborhood apart even if its nodes overlap in the full graph.
            others = sorted((i for i in nodes if i != center), key=lambda i: (self.data.groups[i], self.data.names[i]))
            local = {center: (0., 0., 0.)}
            layers = max(1, math.ceil(len(others)/24))
            for j, i in enumerate(others):
                layer = j % layers
                rank = j // layers
                count = math.ceil((len(others)-layer)/layers)
                angle = 2*math.pi*(rank+.34*layer)/count - 1.18
                radius = .62 + .36*layer
                local[i] = (radius*math.cos(angle), radius*math.sin(angle), .29*math.sin(2*angle + layer))
            self.positions = local
        self.fit()

    def set_spatial(self, enabled):
        self.spatial = enabled
        self.fit()

    def fit(self):
        self.pan = QPointF()
        self.zoom = 1.
        if self.ids:
            axes = list(zip(*(self.positions[i] for i in self.ids)))
            self.pivot = tuple((min(a)+max(a))*.5 for a in axes)
            self.lens = max(1., max(max(a)-min(a) for a in axes)*2.3)
            projected = self._world_points()
            xs, ys = [p[1] for p in projected], [p[2] for p in projected]
            self.span = max(.22, 2*max(map(abs,xs))), max(.20, 2*max(map(abs,ys)))
        self.screen.clear()
        self.scale_changed.emit(100)
        self.update()

    def _rotate(self, x, y, z):
        cy, sy, cp, sp = self.trig
        a, b = cy*x + sy*z, -sy*x + cy*z
        return a, cp*y - sp*b, sp*y + cp*b

    def _world_points(self):
        self.trig = math.cos(self.yaw), math.sin(self.yaw), math.cos(self.pitch), math.sin(self.pitch)
        cx, cy, cz = self.pivot
        points = []
        for i in self.ids:
            x, y, z = self.positions[i]
            x, y, z = x-cx, y-cy, z-cz
            if self.spatial:
                x, y, z = self._rotate(x,y,z)
                perspective = self.lens / max(self.lens*.18,self.lens-z)
                x, y = x*perspective, y*perspective
            else:
                z = 0.
            points.append((i,x,y,z))
        return points

    def point_scale(self):
        return min((self.width()-96)/self.span[0], (self.height()-112)/self.span[1])*self.zoom

    def change_zoom(self, factor, at=None):
        new = max(.18, min(28., self.zoom*factor))
        center = QPointF(self.width()/2, self.height()/2)
        anchor = at if at is not None else center
        self.pan = (anchor-center) - ((anchor-center)-self.pan)*(new/self.zoom)
        self.zoom = new
        self.scale_changed.emit(round(new*100))
        self.update()

    def home(self):
        self.yaw, self.pitch = -.19, .19
        self.fit()

    def orbit(self):
        if self.spatial and self.isVisible() and not self.window().isMinimized():
            self.yaw += .009
            self.update()

    def _background(self, p):
        base = QRadialGradient(self.width()*.48, self.height()*.45, max(self.width(),self.height())*.76)
        base.setColorAt(0, QColor("#182e40"))
        base.setColorAt(1, QColor("#0b1725"))
        p.fillRect(self.rect(), QBrush(base))
        p.setPen(QPen(QColor("#273c4a"), 1))
        dots = [QPoint(x,y) for x in range(12,self.width(),24) for y in range(12,self.height(),24)]
        if dots:
            p.drawPoints(dots)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._background(p)
        if not self.data or not self.ids:
            p.setPen(QColor("#ccdae1"))
            p.drawText(self.rect(),Qt.AlignmentFlag.AlignCenter,"当前筛选范围内没有实体")
            p.end()
            return
        scale = self.point_scale()
        ox, oy = self.width()/2+self.pan.x(), self.height()/2+self.pan.y()
        world = self._world_points()
        front = sorted(world,key=lambda a:a[3]) if self.spatial else world
        self.screen = {i:(ox+x*scale, oy+y*scale, z) for i,x,y,z in front}
        active = self.selected if self.selected in self.screen else None
        focus = active if active is not None else self.hover
        linked = self.data.neighbors[focus] | {focus} if focus is not None else set()
        self._edges(p,focus)
        dense = len(self.ids) > 1400
        radius_factor = max(.76,min(1.8,self.zoom**.29))
        self.radii = {}
        for i,_,_,z in front:
            x,y,_ = self.screen[i]
            degree = len(self.data.incident[i])
            depth = min(1.,max(0.,.5 + z/self.lens*2.7)) if self.spatial else .7
            radius = (1.5 + .67*math.log1p(degree))*(.74+.48*depth)*radius_factor
            if dense:
                radius *= .74
            if self.center_node is not None:
                radius += 1.6
            if i == focus:
                radius = max(radius+1.5,5.5)
            self.radii[i] = radius
            if not (-15<x<self.width()+15 and -15<y<self.height()+15):
                continue
            hue = DOMAINS[self.data.groups[i]][1]
            dim = focus is not None and i not in linked
            opacity = 66 if dim else int(162+91*depth)
            p.setPen(Qt.PenStyle.NoPen)
            if not dim and (degree>=9 or i==focus):
                p.setBrush(color(hue,28 if degree<18 else 42))
                p.drawEllipse(QPointF(x,y),radius*1.95,radius*1.95)
            p.setBrush(color(hue,opacity))
            p.drawEllipse(QPointF(x,y),radius,radius)
            if i in (self.selected,self.hover):
                p.setPen(QPen(QColor("#f7fcff"),1.5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QPointF(x,y),radius+3.3,radius+3.3)
        self._labels(p,focus)
        self._orientation(p)
        p.end()

    def _edges(self,p,focus):
        paths = defaultdict(QPainterPath)
        highlighted = defaultdict(list)
        for index in self.edges:
            e = self.data.edges[index]
            x,y,_ = self.screen[e.source]
            u,v,_ = self.screen[e.target]
            if focus in (e.source,e.target):
                highlighted[min(e.source,e.target), max(e.source,e.target)].append(e)
                continue
            source_group = self.data.groups[e.source]
            group = source_group if source_group == self.data.groups[e.target] else None
            path = paths[group]
            path.moveTo(x,y)
            path.lineTo(u,v)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for group,path in paths.items():
            hue = DOMAINS[group][1] if group else "#9eb6cc"
            alpha = (85 if group else 49) if focus is None else (31 if group else 19)
            if len(self.ids)>1400:
                alpha = int(alpha*.75)
            p.setPen(QPen(color(hue,alpha),.85))
            p.drawPath(path)
        show_names = self.labels and self.center_node is not None and len(highlighted)<=30
        label_boxes = []
        p.setFont(QFont("Microsoft YaHei UI",8))
        metrics = QFontMetricsF(p.font())
        for pair, edges in highlighted.items():
            for j,e in enumerate(edges):
                start = QPointF(*self.screen[e.source][:2])
                end = QPointF(*self.screen[e.target][:2])
                delta = end-start
                length = math.hypot(delta.x(),delta.y())
                if length < 1:
                    continue
                normal = QPointF(-delta.y()/length,delta.x()/length)
                bend = (j-(len(edges)-1)/2)*min(44.,length*.23)
                control = (start+end)*.5 + normal*(bend if e.source==pair[0] else -bend)
                path = QPainterPath(start)
                path.quadTo(control,end)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(color("#bff5ee",188),1.3))
                p.drawPath(path)
                if length>19 and (len(highlighted)<55 or self.center_node is not None):
                    tangent = end-control
                    tangent /= math.hypot(tangent.x(), tangent.y())
                    tip = end-tangent*6.5
                    base = tip-tangent*6
                    wing = QPointF(-tangent.y()*2.6,tangent.x()*2.6)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(color("#bff5ee",208))
                    p.drawPolygon(QPolygonF([tip,base+wing,base-wing]))
                if show_names and length>112:
                    name = RELATIONS.get(e.kind,e.kind)
                    box = QRectF(0,0,metrics.horizontalAdvance(name)+8,metrics.height()+2)
                    box.moveCenter(path.pointAtPercent(.54 if e.source==focus else .46))
                    if not any(box.intersects(used) for used in label_boxes):
                        label_boxes.append(box.adjusted(-3,-2,3,2))
                        p.fillRect(box,color("#172d3c",238))
                        p.setPen(QColor("#b3cec9"))
                        p.drawText(box,Qt.AlignmentFlag.AlignCenter,name)

    def _labels(self,p,focus):
        candidates = []
        if self.hover in self.screen:
            candidates.append(self.hover)
        if self.selected in self.screen and self.selected not in candidates:
            candidates.append(self.selected)
        if self.labels and (len(self.ids)<=55 or self.zoom>2.1):
            candidates.extend(i for i in sorted(self.ids,key=lambda n:-len(self.data.incident[n])) if i not in candidates)
        font = QFont("Microsoft YaHei UI",9)
        p.setFont(font)
        metrics = QFontMetricsF(font)
        occupied = []
        def tag(x,y,title,hue,primary=False):
            text = metrics.elidedText(title,Qt.TextElideMode.ElideRight,220 if primary else 146)
            box = QRectF(x,y,metrics.horizontalAdvance(text)+14,metrics.height()+5)
            if primary:
                box.moveLeft(max(2.,min(box.left(),self.width()-box.width()-2)))
                box.moveTop(max(2.,min(box.top(),self.height()-box.height()-2)))
            if not self.rect().intersects(box.toRect()) or any(box.intersects(r) for r in occupied):
                return
            p.setPen(QPen(color(hue,138 if primary else 83),.85))
            p.setBrush(color("#112535",228))
            p.drawRoundedRect(box,3,3)
            p.setPen(QColor("#f1f8fb") if primary else QColor(hue))
            p.drawText(box,Qt.AlignmentFlag.AlignCenter,text)
            occupied.append(box.adjusted(-3,-2,3,2))
        for i in candidates:
            if len(occupied)>=45:
                break
            x,y,z=self.screen[i]
            if not (-6<=x<=self.width()+6 and -6<=y<=self.height()+6):
                continue
            tag(x+8,y-metrics.height()/2,self.data.names[i],DOMAINS[self.data.groups[i]][1],i in (focus,self.hover))
        if self.labels and len(self.ids)>55 and self.zoom<2.2 and self.center_node is None:
            grouped=defaultdict(list)
            for i in self.ids:
                grouped[self.data.groups[i]].append(self.screen[i])
            for group, pts in grouped.items():
                if len(pts)<4:
                    continue
                xs,ys,_=zip(*pts)
                name,hue=DOMAINS[group]
                title=(group+"  " if group.startswith("K") else "")+name
                tag(sum(xs)/len(xs)-metrics.horizontalAdvance(title)/2,min(ys)-metrics.height()-5,title,hue)

    def _orientation(self,p):
        if not self.spatial:
            return
        origin=QPointF(37,self.height()-34)
        p.setFont(QFont("Segoe UI",8))
        for title, vector, hue in (("X",(1,0,0),"#f5a598"),("Y",(0,-1,0),"#87d4b3"),("Z",(0,0,1),"#88b8ff")):
            x,y,_=self._rotate(*vector)
            end=origin+QPointF(x*20,y*20)
            p.setPen(QPen(QColor(hue),1.5))
            p.drawLine(origin,end)
            p.drawText(end+QPointF(x*5-2,y*5+3),title)

    def hit(self, pos):
        choices=[]
        for i,(x,y,z) in self.screen.items():
            distance=math.hypot(pos.x()-x,pos.y()-y)
            if distance<=max(6.,self.radii.get(i,3.)+2):
                choices.append((distance,-z,i))
        return min(choices)[2] if choices else None

    def mousePressEvent(self,e):
        if e.button() in (Qt.MouseButton.LeftButton,Qt.MouseButton.RightButton,Qt.MouseButton.MiddleButton):
            self.interaction_started.emit()
            self.press=self.last=e.position()
            self.dragged=False
            self.setFocus()
            e.accept()

    def mouseMoveEvent(self,e):
        pos=e.position()
        if self.press is not None and e.buttons():
            self.dragged |= (pos-self.press).manhattanLength()>3
            if self.dragged:
                delta=pos-self.last
                self.hover=None
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                if self.spatial and e.buttons()==Qt.MouseButton.LeftButton and not e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    self.yaw+=delta.x()*.008
                    self.pitch=max(-1.50,min(1.50,self.pitch-delta.y()*.008))
                else:
                    self.pan+=delta
                self.update()
            self.last=pos
        else:
            i=self.hit(pos)
            if i!=self.hover:
                self.hover=i
                self.setCursor(Qt.CursorShape.PointingHandCursor if i is not None else Qt.CursorShape.ArrowCursor)
                self.update()

    def mouseReleaseEvent(self,e):
        if self.press is not None and not self.dragged and e.button()==Qt.MouseButton.LeftButton:
            i=self.hit(e.position())
            if i is not None:
                self.picked.emit(i)
        self.press=self.last=None
        self.unsetCursor()

    def mouseDoubleClickEvent(self,e):
        i=self.hit(e.position())
        self.press=self.last=None
        if e.button()==Qt.MouseButton.LeftButton and i is not None:
            self.focus_requested.emit(i)
        e.accept()

    def leaveEvent(self,e):
        self.hover=None
        self.update()

    def wheelEvent(self,e):
        self.change_zoom(1.17**(e.angleDelta().y()/120),e.position())
        e.accept()
