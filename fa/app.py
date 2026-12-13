from __future__ import annotations
import argparse, copy, sys, time, uuid, threading
from pathlib import Path
from PIL import Image, ImageDraw, ImageOps
from PySide6.QtCore import Qt, QTimer, Signal, QObject, QThread, QEvent, QPoint, QRect, QSize, QStandardPaths
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QImage, QPainter, QPen, QPixmap, QPolygon
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QLabel, QListWidget, QListWidgetItem,
 QPushButton, QToolButton, QFrame, QHBoxLayout, QVBoxLayout, QFormLayout, QSplitter, QSlider, QDoubleSpinBox,
 QLineEdit, QComboBox, QFileDialog, QMessageBox, QInputDialog, QProgressDialog, QSizePolicy)
from fa import __version__
from fa.demo import ASSETS, make_demo
from fa.model import load_project, save_project, missing_assets
from fa.render import Renderer, export_mp4, ExportCancelled

STYLE = """
QWidget {background:#10191e; color:#e8e5d9; font-family:'DejaVu Sans'; font-size:12px}
QMenuBar, QMenu, QStatusBar, QToolBar {background:#142128; color:#e8e5d9}
QMenu::item:selected, QMenuBar::item:selected {background:#36505b}
QFrame#panel {background:#142128; border:1px solid #2e4149; border-radius:5px}
QLabel#brand {font-family:'DejaVu Serif';font-size:23px;letter-spacing:3px;color:#ffe5af}
QLabel#scene {color:#abbcc0;font-size:12px}
QLabel#section {color:#c0d5db;font-weight:bold;font-size:12px}
QLabel#viewport {background:#080e13;border:1px solid #314550}
QPushButton, QToolButton {background:#1d3039; border:1px solid #3d5661; border-radius:4px; padding:6px 9px}
QPushButton:hover, QToolButton:hover {border-color:#e4ac54}
QPushButton:disabled, QToolButton:disabled {color:#829198; border-color:#303d42}
QPushButton#primary {background:#edbf72;color:#17252a;font-weight:bold;border:none;padding:9px 16px}
QListWidget {background:#111c22;border:1px solid #2a414c;border-radius:4px}
QListWidget::item {padding:8px;border-bottom:1px solid #20343e}
QListWidget::item:selected {background:#31444b;color:#ffe0a1;border-left:3px solid #e4ac54}
QLineEdit, QDoubleSpinBox, QComboBox {background:#0e1b22;border:1px solid #3a4f5a;border-radius:4px;padding:4px}
QSlider::groove:horizontal {height:5px;background:#324a56;border-radius:2px}
QSlider::handle:horizontal {background:#efbd6e;width:13px;margin:-4px 0;border-radius:3px}
QSplitter::handle {background:#15252d}
"""

def label(s, kind="section"):
    x=QLabel(s); x.setObjectName(kind); return x

def button(text, fn, parent=None):
    b=QPushButton(text,parent); b.clicked.connect(fn); return b

class Timeline(QWidget):
    seek = Signal(int)
    def __init__(self):
        super().__init__();self.setMinimumHeight(102);self.count=300;self.frame=0
        self.rows=[]; self.fps=30; self.setAccessibleName("Frame timeline")
    def _geometry(self):
        return 110,max(1,self.width()-128)
    def mousePressEvent(self,e):
        if e.button()==Qt.MouseButton.LeftButton: self._seek(e)
    def mouseMoveEvent(self,e):
        if e.buttons() & Qt.MouseButton.LeftButton: self._seek(e)
    def _seek(self,e):
        left,span=self._geometry()
        self.seek.emit(max(0,min(self.count-1,round((e.position().x()-left)/span*(self.count-1)))))
    def paintEvent(self,_):
        p=QPainter(self);p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(),QColor("#111c22")); left,span=self._geometry()
        p.setFont(QFont("DejaVu Sans",9))
        for i in range(6):
            x=round(left+span*i/5);p.setPen(QColor("#3e5662"));p.drawLine(x,21,x,self.height()-6)
            p.setPen(QColor("#bfced1"));p.drawText(min(x+4,self.width()-42),15,f"{i/5*self.count/self.fps:0.1f}s")
        for i,(name,visible,kind) in enumerate(self.rows[:3]):
            color=("#776347" if kind=="text" else "#38647a") if visible else "#26343b"
            y=26+i*23
            p.setPen(QColor("#dee6e7"));p.drawText(12,y+15,p.fontMetrics().elidedText(name,Qt.TextElideMode.ElideRight,left-20))
            p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor(color));p.drawRoundedRect(left,y,span,16,3,3)
        x=round(left+span*self.frame/max(1,self.count-1))
        p.setPen(QPen(QColor("#ffcf76"),2));p.drawLine(x,19,x,self.height()-3)
        p.setBrush(QColor("#ffcf76"));p.drawPolygon(QPolygon([QPoint(x-5,19),QPoint(x+5,19),QPoint(x,25)]))
        p.end()

class Graph(QWidget):
    def __init__(self):
        super().__init__();self.setMinimumHeight(149); self.nodes=[]; self.setToolTip("Current layer order, back to front. Use Front / Back to change it.")
        self.setAccessibleName("Layer compositing order")
    def paintEvent(self,_):
        p=QPainter(self);p.setRenderHint(QPainter.RenderHint.Antialiasing);p.fillRect(self.rect(),QColor("#0d171d"))
        for x in range(10,self.width(),13):
            for y in range(9,self.height(),13):
                p.setPen(QColor("#253840"));p.drawPoint(x,y)
        nodes=self.nodes
        if not nodes:p.end();return
        w=self.width(); bw=max(68,min(126,w//2-8))
        nodes=nodes[-4:]
        for i,n in enumerate(nodes):
            y=12+i*29
            p.setPen(QPen(QColor("#4f8c96"),1.2));p.drawLine(10+bw,y+10,w-69,61)
            p.setBrush(QColor("#1b3039"));p.setPen(QColor("#53727d"));p.drawRoundedRect(10,y,bw,22,5,5)
            p.setPen(QColor("#eeeee3"));p.drawText(QRect(15,y,bw-9,22),Qt.AlignmentFlag.AlignVCenter,
                                                     p.fontMetrics().elidedText(n,Qt.TextElideMode.ElideRight,bw-9))
        p.setBrush(QColor("#684e2a"));p.setPen(QColor("#eab967"));p.drawRoundedRect(w-70,49,62,25,5,5)
        p.setPen(QColor("#ffebc9"));p.drawText(QRect(w-70,49,62,25),Qt.AlignmentFlag.AlignCenter,"Output")
        p.end()

class MaskPad(QWidget):
    """Manual polygon selection, drawn on an immutable local source."""
    def __init__(self,img):
        super().__init__();self.img=img; self.points=[]
        self.setMinimumSize(640,370);self.setAccessibleName("Click polygon vertices")
    def bounds(self):
        sz=self.img.size().scaled(self.size(),Qt.AspectRatioMode.KeepAspectRatio)
        return QRect((self.width()-sz.width())//2,(self.height()-sz.height())//2,sz.width(),sz.height())
    def mousePressEvent(self,e):
        if e.button()!=Qt.MouseButton.LeftButton:return
        q=e.position().toPoint()
        if self.bounds().contains(q): self.points.append(q);self.update()
    def paintEvent(self,_):
        p=QPainter(self);p.fillRect(self.rect(),QColor("#090f14"));p.drawPixmap(self.bounds(),self.img)
        p.setPen(QPen(QColor("#ffcc63"),2))
        if len(self.points)>1: p.drawPolyline(QPolygon(self.points))
        for point in self.points:p.drawEllipse(point,3,3)
        p.end()

class ExportJob(QObject):
    progress=Signal(int); finished=Signal(str); failed=Signal(str)
    def __init__(self,project,path,size,backend):
        super().__init__();self.project=project;self.path=path;self.size=size;self.backend=backend;self.cancel=threading.Event()
    def run(self):
        try:
            export_mp4(self.project,self.path,*self.size,progress=lambda f:self.progress.emit(int(f*100)),cancel=self.cancel,backend=self.backend)
        except ExportCancelled: self.failed.emit("Export canceled.")
        except Exception as e: self.failed.emit(str(e))
        else: self.finished.emit(self.path)

class Studio(QMainWindow):
    def __init__(self, backend="auto"):
        super().__init__();self.backend=backend;self.project=make_demo();self.path=None
        self.history=[];self.redo_history=[];self.dirty=False;self.saving=False;self.updating=False
        self.renderer=Renderer(backend);self.t0=0.;self.base_frame=0
        self.timer=QTimer(self);self.timer.setInterval(33);self.timer.timeout.connect(self.tick)
        self.thread=None; self.progress=None; self.active_layer=None; self.current_pixmap=None
        self.resize(1350,850);self.setMinimumSize(900,600)
        core=QWidget();main=QVBoxLayout(core);main.setContentsMargins(11,9,11,7);main.setSpacing(9)
        hero=QHBoxLayout();hero.addWidget(label("FRAME ATELIER","brand"));hero.addSpacing(15)
        self.scene=label("","scene");hero.addWidget(self.scene);hero.addStretch(1)
        self.backend_tag=label(self.renderer.backend_name,"scene");hero.addWidget(self.backend_tag)
        delivery=button("Export MP4",self.export);delivery.setObjectName("primary");hero.addWidget(delivery);main.addLayout(hero)
        tools=QHBoxLayout()
        for l,f in [("New",self.new),("Open",self.open),("Save",self.save),("Import Still",self.import_image),("Add Title",self.add_title),
                    ("Mask Polygon",self.cutout),("Snapshot PNG",self.snapshot)]:
            tools.addWidget(button(l,f))
        tools.addStretch(1);main.addLayout(tools)
        splitter=QSplitter();main.addWidget(splitter,1)
        left=QFrame();left.setObjectName("panel");lv=QVBoxLayout(left);lv.addWidget(label("SHOT LAYERS · FRONT TO BACK"))
        self.layers=QListWidget();self.layers.setAccessibleName("Shot layers");lv.addWidget(self.layers,1)
        self.layers.currentItemChanged.connect(lambda *_: self.inspect());self.layers.itemChanged.connect(self.toggle_layer)
        moves=QHBoxLayout()
        moves.addWidget(button("Front",lambda:self.move_layer(1)));moves.addWidget(button("Back",lambda:self.move_layer(-1)))
        moves.addWidget(button("Remove",self.remove_layer));lv.addLayout(moves);splitter.addWidget(left)
        center=QWidget();cv=QVBoxLayout(center);cv.setContentsMargins(1,0,1,0)
        self.viewport=QLabel();self.viewport.setObjectName("viewport");self.viewport.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.viewport.setMinimumSize(430,260); self.viewport.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Ignored); self.viewport.setAccessibleName("Rendered shot preview"); self.viewport.installEventFilter(self);cv.addWidget(self.viewport,1)
        control=QHBoxLayout();self.play_btn=button("Play",self.toggle_play);control.addWidget(self.play_btn);control.addWidget(button("Restart",self.restart))
        self.scrub=QSlider(Qt.Orientation.Horizontal);self.scrub.setAccessibleName("Frame scrubber");self.scrub.valueChanged.connect(self.frame_change);control.addWidget(self.scrub,1)
        self.aspect=QComboBox();self.aspect.setAccessibleName("Stage aspect");self.aspect.addItems(["Landscape","Portrait"]);self.aspect.currentIndexChanged.connect(lambda _:self.render());control.addWidget(self.aspect)
        self.tc=label("","scene");control.addWidget(self.tc);cv.addLayout(control);splitter.addWidget(center)
        right=QFrame();right.setObjectName("panel");rv=QVBoxLayout(right);rv.addWidget(label("LAYER INSPECTOR"))
        self.props=QWidget(); form=QFormLayout(self.props)
        self.name=QLineEdit();self.name.setMaxLength(100);self.name.editingFinished.connect(self.apply_props);form.addRow("Name",self.name)
        self.txt=QLineEdit();self.txt.setMaxLength(180);self.txt.editingFinished.connect(self.apply_props);form.addRow("Title",self.txt)
        self.spins={}
        for prop,name,lo,hi,step in [("opacity","Opacity",0,1,.05),("depth","Depth",0,1,.05),("x","X offset",-2,2,.02),("y","Y offset",-2,2,.02),("scale","Scale",.05,4,.05)]:
            s=QDoubleSpinBox();s.setDecimals(3);s.setRange(lo,hi);s.setSingleStep(step);s.setKeyboardTracking(False)
            s.valueChanged.connect(self.apply_props); self.spins[prop]=s;form.addRow(name,s)
        rv.addWidget(self.props);rv.addWidget(label("SHOT CAMERA"))
        cam=QHBoxLayout();cam.addWidget(QLabel("Drift"));self.camera=QDoubleSpinBox();self.camera.setRange(0,2);self.camera.setSingleStep(.1);self.camera.setKeyboardTracking(False)
        self.camera.valueChanged.connect(self.change_camera);cam.addWidget(self.camera);rv.addLayout(cam)
        rv.addWidget(label("COMPOSITING ORDER"));self.graph=Graph();rv.addWidget(self.graph);rv.addStretch(1);splitter.addWidget(right)
        splitter.setSizes([235,810,245]);splitter.setStretchFactor(1,1)
        self.timeline=Timeline();self.timeline.seek.connect(self.scrub.setValue);main.addWidget(self.timeline)
        self.setCentralWidget(core); self.statusBar().showMessage("Offline workspace · No model required")
        self._menus();self.refresh()

    def _menus(self):
        def action(menu,name,key,handler):
            a=QAction(name,self);a.setShortcut(key);a.triggered.connect(handler);menu.addAction(a)
        file=self.menuBar().addMenu("&File")
        for n,k,f in [("New shot","Ctrl+N",self.new),("Open project","Ctrl+O",self.open),("Save","Ctrl+S",self.save),
                      ("Save as","Ctrl+Shift+S",self.save_as),("Load Stormglass Station","Ctrl+D",self.reset_demo),
                      ("Relink selected image","Ctrl+L",self.relink),("Export video","Ctrl+E",self.export)]:
            action(file,n,k,f)
        edit=self.menuBar().addMenu("&Edit")
        for n,k,f in [("Undo","Ctrl+Z",self.undo),("Redo","Ctrl+Shift+Z",self.redo),("Play/Pause","Space",self.toggle_play)]:
            action(edit,n,k,f)
    def remember(self):
        self.history.append(copy.deepcopy(self.project));self.history=self.history[-40:];self.redo_history.clear();self.mark_dirty()
    def mark_dirty(self):
        self.dirty=True;self.update_name()
    def update_name(self):
        s=self.project["title"]+("  •" if self.dirty else "")
        self.scene.setText(s);self.setWindowTitle("Frame Atelier — "+s)
    def active(self):
        return next((l for l in self.project["layers"] if l["id"]==self.active_layer),None)
    def confirm(self):
        if not self.dirty:return True
        a=QMessageBox.question(self,"Unsaved changes","Save this shot before leaving it?",
           QMessageBox.StandardButton.Save|QMessageBox.StandardButton.Discard|QMessageBox.StandardButton.Cancel)
        if a==QMessageBox.StandardButton.Save:return self.save()
        return a==QMessageBox.StandardButton.Discard
    def load(self,p,path=None):
        self.pause();self.project=p;self.path=path;self.history.clear();self.redo_history.clear()
        self.dirty=False;self.active_layer=None;self.scrub.setValue(0);self.refresh()
        if missing_assets(p):self.statusBar().showMessage("Some images are missing. Select a layer and use File → Relink.",9000)
    def refresh(self):
        self.updating=True;self.layers.clear();self.update_name()
        if not self.active() and self.project["layers"]: self.active_layer=self.project["layers"][-1]["id"]
        for l in reversed(self.project["layers"]):
            item=QListWidgetItem(l["name"]);item.setData(Qt.ItemDataRole.UserRole,l["id"])
            item.setFlags(item.flags()|Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if l["visible"] else Qt.CheckState.Unchecked)
            self.layers.addItem(item)
            if l["id"]==self.active_layer:self.layers.setCurrentItem(item)
        self.camera.setValue(self.project["camera"])
        self.scrub.setMaximum(max(0,round(min(600,self.project["duration"])*self.project["fps"])-1))
        self.timeline.count=self.scrub.maximum()+1
        self.updating=False;self.inspect();self.render()
    def inspect(self):
        if self.updating:return
        item=self.layers.currentItem();self.active_layer=item.data(Qt.ItemDataRole.UserRole) if item else None
        l=self.active();self.props.setEnabled(l is not None)
        if not l:return
        self.updating=True;self.name.setText(l["name"]);self.txt.setText(l.get("text",""));self.txt.setEnabled(l["kind"]=="text")
        for k,v in self.spins.items():v.setValue(l[k])
        self.updating=False
    def apply_props(self):
        if self.updating or not (l:=self.active()):return
        data={"name":self.name.text().strip() or l["name"], **{k:s.value() for k,s in self.spins.items()}}
        if l["kind"]=="text":data["text"]=self.txt.text()
        if all(l[k]==v for k,v in data.items()):return
        self.remember();l.update(data);self.layers.currentItem().setText(l["name"]);self.render()
    def toggle_layer(self,item):
        if self.updating:return
        l=next((i for i in self.project["layers"] if i["id"]==item.data(Qt.ItemDataRole.UserRole)),None)
        if not l:return
        v=item.checkState()==Qt.CheckState.Checked
        if v!=l["visible"]:self.remember();l["visible"]=v;self.render()
    def change_camera(self,val):
        if not self.updating and self.project["camera"]!=val:self.remember();self.project["camera"]=val;self.render()
    def undo(self):
        if self.history:self.redo_history.append(self.project);self.project=self.history.pop();self.mark_dirty();self.refresh()
    def redo(self):
        if self.redo_history:self.history.append(self.project);self.project=self.redo_history.pop();self.mark_dirty();self.refresh()
    def new(self):
        if self.confirm():self.load(dict(version=1,title="Untitled Shot",duration=10,fps=30,camera=.6,layers=[]))
    def reset_demo(self):
        if self.confirm():self.load(make_demo())
    def open(self):
        self.pause()
        if not self.confirm():return
        f,_=QFileDialog.getOpenFileName(self,"Open Frame Atelier project","","Frame Atelier (*.frame.json);;JSON (*.json)")
        if f:
            try:
                p=load_project(f);self.load(p,f)
            except (ValueError,OSError) as e:self.err(e)
    def save(self):
        if not self.path:return self.save_as()
        try:save_project(self.project,self.path)
        except (ValueError,OSError) as e:self.err(e);return False
        self.dirty=False;self.update_name();self.statusBar().showMessage("Project saved",4000);return True
    def save_as(self):
        f,_=QFileDialog.getSaveFileName(self,"Save project",self.path or "Stormglass.frame.json","Frame Atelier (*.frame.json)")
        if not f:return False
        old=self.path;self.path=f if f.endswith(".json") else f+".frame.json"
        if self.save():return True
        self.path=old;return False
    def err(self,e):QMessageBox.warning(self,"Frame Atelier",str(e))
    def add_title(self):
        t,ok=QInputDialog.getText(self,"Add title","Text")
        if not ok or not t.strip():return
        self.add_layer("text","Title",text=t[:180])
    def add_layer(self,kind,name,**data):
        self.remember(); l=dict(id=uuid.uuid4().hex,name=name,kind=kind,visible=True,opacity=1.,depth=.3,x=0.,y=0.,scale=1.,**data)
        self.project["layers"].append(l);self.active_layer=l["id"];self.refresh();return l
    def import_image(self):
        f,_=QFileDialog.getOpenFileName(self,"Import still","","Image files (*.png *.jpg *.jpeg *.webp *.bmp)")
        if f:
            try:
                with Image.open(f) as p:
                    if p.width*p.height>32_000_000:raise ValueError("Still exceeds the 32 MP limit for this preview.")
                    p.verify()
                self.add_layer("image",Path(f).stem[:100],path=str(Path(f).resolve()))
            except (OSError,ValueError,Image.DecompressionBombError) as e:self.err(e)
    def relink(self):
        l=self.active()
        if not l or l["kind"]!="image":return
        f,_=QFileDialog.getOpenFileName(self,"Relink still","","Image files (*.png *.jpg *.jpeg *.webp *.bmp)")
        if f:
            try:
                with Image.open(f) as im:
                    if im.width*im.height>32_000_000:raise ValueError("Still exceeds 32 MP.")
                    im.verify()
                self.remember();l["path"]=str(Path(f).resolve());self.refresh()
            except (OSError,ValueError,Image.DecompressionBombError) as e:self.err(e)
    def cutout(self):
        if not (l:=self.active()) or l["kind"]!="image":self.statusBar().showMessage("Select a still layer first.",4000);return
        self.pause()
        from PySide6.QtWidgets import QDialog,QDialogButtonBox
        try:
            with Image.open(l["path"]) as original:
                if original.width*original.height>32_000_000:raise ValueError("Still exceeds 32 MP.")
                preview=ImageOps.exif_transpose(original).convert("RGBA")
                preview.thumbnail((900,600))
            bits=preview.tobytes()
            pix=QPixmap.fromImage(QImage(bits,preview.width,preview.height,preview.width*4,QImage.Format.Format_RGBA8888).copy())
        except (OSError,ValueError,Image.DecompressionBombError) as err:self.err(err);return
        d=QDialog(self);d.setWindowTitle("Create a cutout layer")
        dv=QVBoxLayout(d);dv.addWidget(QLabel("Click around the region to keep. The original remains untouched."))
        pad=MaskPad(pix);dv.addWidget(pad);box=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(d.accept);box.rejected.connect(d.reject)
        clear=box.addButton("Clear points",QDialogButtonBox.ButtonRole.ResetRole);clear.clicked.connect(lambda:(pad.points.clear(),pad.update()))
        dv.addWidget(box)
        if not d.exec() or len(pad.points)<3:return
        b=pad.bounds()
        try:
            with Image.open(l["path"]) as original:
                im=ImageOps.exif_transpose(original).convert("RGBA")
            from PIL import ImageChops
            mask=Image.new("L",im.size);ImageDraw.Draw(mask).polygon([((p.x()-b.x())*im.width/b.width(),(p.y()-b.y())*im.height/b.height()) for p in pad.points],fill=255)
            im.putalpha(ImageChops.multiply(im.getchannel("A"),mask))
            base=Path(self.path).parent/"frame-assets" if self.path else Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation))/"cutouts"
            base.mkdir(parents=True,exist_ok=True); f=base/(uuid.uuid4().hex+".png");im.save(f)
            self.remember()
            layer=dict(l,id=uuid.uuid4().hex,name=l["name"]+" cutout",path=str(f))
            self.project["layers"].insert(self.project["layers"].index(l)+1,layer); self.active_layer=layer["id"];self.refresh()
        except (OSError,ValueError,Image.DecompressionBombError) as e:self.err(e)
    def move_layer(self,d):
        l=self.active()
        if not l:return
        a=self.project["layers"];i=a.index(l);j=i+d
        if 0<=j<len(a):self.remember();a[i],a[j]=a[j],a[i];self.refresh()
    def remove_layer(self):
        if (l:=self.active()):self.remember();self.project["layers"].remove(l);self.active_layer=None;self.refresh()
    def toggle_play(self):
        if self.timer.isActive():self.pause()
        else:
            self.base_frame=self.scrub.value();self.t0=time.monotonic();self.timer.start();self.play_btn.setText("Pause")
    def pause(self):self.timer.stop();self.play_btn.setText("Play")
    def restart(self):
        self.scrub.setValue(0)
        if self.timer.isActive():self.t0=time.monotonic();self.base_frame=0
    def tick(self):
        f=self.base_frame+int((time.monotonic()-self.t0)*self.project["fps"])
        self.scrub.setValue(f%(self.scrub.maximum()+1))
    def frame_change(self,_):
        if not self.updating:self.render()
    def render(self):
        frame=self.scrub.value();self.tc.setText(f"{frame/self.project['fps']:05.2f} s")
        self.timeline.frame=frame;self.timeline.count=self.scrub.maximum()+1;self.timeline.fps=self.project["fps"];self.timeline.rows=[(l["name"],l["visible"],l["kind"]) for l in reversed(self.project["layers"])];self.timeline.update()
        self.graph.nodes=[i["name"] for i in self.project["layers"] if i["visible"]];self.graph.update()
        try:
            size=(408,724) if self.aspect.currentIndex() else (854,480)
            im=self.renderer.render(self.project,frame/self.project["fps"],*size).convert("RGB")
            b=im.tobytes();q=QImage(b,im.width,im.height,im.width*3,QImage.Format.Format_RGB888).copy()
            self.current_pixmap=QPixmap.fromImage(q); self.fit_view()
        except (RuntimeError,OSError,ValueError) as e:self.statusBar().showMessage(f"Preview: {e}")
    def fit_view(self):
        if self.current_pixmap is not None:self.viewport.setPixmap(self.current_pixmap.scaled(self.viewport.size()-QSize(3,3),Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation))
    def eventFilter(self,obj,event):
        if obj is getattr(self,"viewport",None) and event.type()==QEvent.Type.Resize:QTimer.singleShot(0,self.fit_view)
        return super().eventFilter(obj,event)
    def resizeEvent(self,e):
        super().resizeEvent(e)
        if hasattr(self,"viewport"):self.fit_view()
    def snapshot(self):
        self.pause()
        f,_=QFileDialog.getSaveFileName(self,"Save still","Stormglass.png","PNG (*.png)")
        if f:
            try:
                self.renderer.check_assets(self.project)
                self.renderer.render(self.project,self.scrub.value()/self.project["fps"],*((1080,1920) if self.aspect.currentIndex() else (1920,1080))).save(f if f.lower().endswith(".png") else f+".png")
            except (OSError,RuntimeError,ValueError) as e:self.err(e)
    def export(self):
        if self.thread:return
        self.pause()
        mode,ok=QInputDialog.getItem(self,"Render video","Delivery format",["1080p landscape · 1920 × 1080","1080p portrait · 1080 × 1920","720p draft · 1280 × 720"],0,False)
        if not ok:return
        f,_=QFileDialog.getSaveFileName(self,"Export shot","Stormglass.mp4","MP4 (*.mp4)")
        if not f:return
        size=(1080,1920) if "portrait" in mode else (1280,720) if "720p" in mode else (1920,1080)
        self.start_export(f if f.lower().endswith(".mp4") else f+".mp4",size)
    def start_export(self,f,size):
        self.progress=QProgressDialog("Rendering from original layers…","Cancel",0,100,self);self.progress.setWindowTitle("Frame Atelier export")
        self.progress.setWindowModality(Qt.WindowModality.WindowModal);self.progress.setAutoClose(False);self.progress.setValue(0)
        self.thread=QThread(self);self.job=ExportJob(copy.deepcopy(self.project),f,size,self.backend);self.job.moveToThread(self.thread)
        self.thread.started.connect(self.job.run); self.job.progress.connect(self.progress.setValue)
        self.job.finished.connect(self.export_success);self.job.failed.connect(self.export_failure)
        self.job.finished.connect(self.thread.quit);self.job.failed.connect(self.thread.quit)
        self.thread.finished.connect(self.job.deleteLater);self.thread.finished.connect(self.export_cleanup)
        self.progress.canceled.connect(self.job.cancel.set);self.thread.start();self.progress.show()
    def export_success(self,p):self.statusBar().showMessage("Exported "+Path(p).name,8000)
    def export_failure(self,reason):
        if reason=="Export canceled.":self.statusBar().showMessage(reason,8000)
        else:self.err(reason)
    def export_cleanup(self):
        self.progress.deleteLater();self.progress=None;self.thread.deleteLater();self.thread=None;self.job=None
    def closeEvent(self,e):
        if self.thread or not self.confirm():e.ignore();return
        self.pause()
        if hasattr(self.renderer,"close"):self.renderer.close()
        e.accept()

def main():
    ap=argparse.ArgumentParser(description="Frame Atelier offline shot editor")
    ap.add_argument("project",nargs="?");ap.add_argument("--backend",choices=["auto","gpu","cpu"],default="auto")
    ap.add_argument("--render-demo",metavar="MP4");ap.add_argument("--portrait",action="store_true")
    ap.add_argument("--version",action="version",version=__version__)
    args=ap.parse_args()
    if args.render_demo:
        export_mp4(make_demo(),args.render_demo,*( (1080,1920) if args.portrait else (1920,1080)),backend=args.backend)
        return
    app=QApplication([sys.argv[0]]);app.setApplicationName("Frame Atelier");app.setOrganizationName("Frame Atelier")
    icon_path=ASSETS/"icon"/"frame-atelier-256.png"
    if icon_path.is_file():app.setWindowIcon(QIcon(str(icon_path)))
    app.setStyle("Fusion");app.setStyleSheet(STYLE)
    win=Studio(args.backend)
    if args.project:
        try:win.load(load_project(args.project),args.project)
        except (ValueError,OSError) as e:win.err(e)
    win.show();sys.exit(app.exec())
