from __future__ import annotations

import argparse
import copy
import io
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageOps
from PySide6.QtCore import (QBuffer, QByteArray, QEvent, QIODevice, QObject, QPoint, QRect,
                            QSize, QStandardPaths, Qt, QThread, QTimer, Signal)
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QImage, QPainter, QPen, QPixmap, QPolygon
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QDockWidget,
                               QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
                               QMessageBox, QProgressDialog, QPushButton, QSizePolicy, QSlider,
                               QSplitter, QToolButton, QVBoxLayout, QWidget)

from fa import __version__
from fa.config import AppConfig
from fa.contracts import aspect_size, default_effects, normalize_layer, SCHEMA_VERSION
from fa.demo import ASSETS, make_demo
from fa.gen import GenerationQueue
from fa.model import (ProjectError, effective_locked, load_project, migrate_project,
                      missing_assets, package_project, relink_asset, save_project)
from fa.render import ExportCancelled, RenderQueue, Renderer, export_still, export_video, export_mp4
from fa.repos import RepoManager
from fa.state.session import StudioSession
from fa.ui import (CanvasView, GenPanel, Graph, Inspector, LayersPanel, LLMPanel,
                   MaskPad, RepoPanel, Timeline, Toolbar)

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
QPushButton:checked {background:#31444b;color:#ffe0a1;border-color:#e4ac54}
QPushButton#primary {background:#edbf72;color:#17252a;font-weight:bold;border:none;padding:9px 16px}
QListWidget {background:#111c22;border:1px solid #2a414c;border-radius:4px}
QListWidget::item {padding:8px;border-bottom:1px solid #20343e}
QListWidget::item:selected {background:#31444b;color:#ffe0a1;border-left:3px solid #e4ac54}
QLineEdit, QDoubleSpinBox, QSpinBox, QComboBox, QPlainTextEdit {background:#0e1b22;border:1px solid #3a4f5a;border-radius:4px;padding:4px}
QSlider::groove:horizontal {height:5px;background:#324a56;border-radius:2px}
QSlider::handle:horizontal {background:#efbd6e;width:13px;margin:-4px 0;border-radius:3px}
QSplitter::handle {background:#15252d}
QTabWidget::pane {border:1px solid #2e4149;background:#121d23}
QTabBar::tab {background:#142128;color:#abbcc0;padding:6px 10px;border:1px solid #2e4149}
QTabBar::tab:selected {background:#31444b;color:#ffe0a1}
QDockWidget {color:#e8e5d9;titlebar-close-icon:none}
QCheckBox {color:#c0d5db}
QProgressBar {border:1px solid #2e4149;background:#0e1b22;text-align:center}
QProgressBar::chunk {background:#e4ac54}
"""


_ASPECT_PRESETS = ("16:9", "9:16", "1:1", "4:5")
_ASPECT_LABELS = ("Landscape 16:9", "Portrait 9:16", "Square 1:1", "Portrait 4:5")
_PREVIEW_SIZES = {"16:9": (854, 480), "9:16": (408, 724),
                  "1:1": (620, 620), "4:5": (496, 620)}
_STILL_LONG_EDGE = {"16:9": 1920, "9:16": 1920, "1:1": 1440, "4:5": 1440}
_VIDEO_LONG_EDGE = {"16:9": 1920, "9:16": 1920, "1:1": 1080, "4:5": 1080}


def label(text, kind="section"):
    widget = QLabel(text)
    widget.setObjectName(kind)
    return widget


def button(text, handler, parent=None):
    widget = QPushButton(text, parent)
    widget.clicked.connect(handler)
    return widget


class PreviewBridge(QObject):
    ready = Signal(object, object)


class ExportJob(QObject):
    progress = Signal(int)
    finished = Signal(str)
    failed = Signal(str)

    def __init__(self, project, path, size, backend):
        super().__init__()
        self.project = project
        self.path = path
        self.size = size
        self.backend = backend
        self.cancel = __import__("threading").Event()

    def run(self):
        try:
            export_video(self.project, self.path, *self.size,
                         progress=lambda value: self.progress.emit(int(value * 100)),
                         cancel=self.cancel, backend=self.backend)
        except ExportCancelled:
            self.failed.emit("Export canceled.")
        except Exception as exc:  # reported to the UI thread
            self.failed.emit(str(exc))
        else:
            self.finished.emit(self.path)


class StillExportJob(QObject):
    """Render one high-resolution still on a worker thread."""
    finished = Signal(str)
    failed = Signal(str)

    def __init__(self, project, path, size, backend, time_seconds):
        super().__init__()
        self.project = project
        self.path = path
        self.size = size
        self.backend = backend
        self.time_seconds = time_seconds
        self.cancel = threading.Event()

    def run(self):
        try:
            export_still(self.project, self.path, *self.size,
                         time_seconds=self.time_seconds, supersample=2,
                         backend=self.backend, cancel=self.cancel)
        except ExportCancelled:
            self.failed.emit("Export canceled.")
        except Exception as exc:  # reported to the UI thread
            self.failed.emit(str(exc))
        else:
            self.finished.emit(self.path)


class Studio(QMainWindow):
    def __init__(self, backend="auto"):
        super().__init__()
        self.backend = backend
        self.config = AppConfig()
        self.repo_manager = RepoManager(self.config.repo_settings())
        self._enhance_mode = "t2i"
        self.session = StudioSession(make_demo())
        self.project = self.session.project
        self.history = self.session.history
        self.autosave = self.session.autosave
        self._pending = None
        self._pending_label = "edit"
        self.saving = False
        self.updating = False
        self.renderer = Renderer(backend)
        self.t0 = 0.0
        self.base_frame = 0
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self.tick)
        self.thread = None
        self.progress = None
        self.still_thread = None
        self.still_job = None
        self.still_progress = None
        self.active_layer = None
        self.current_pixmap = None
        self._auto_fit = True
        self._preview_generation = 0
        self.preview_queue = None
        self.preview_bridge = PreviewBridge()
        self.preview_bridge.ready.connect(self._preview_ready)
        self.autosave_timer = QTimer(self)
        self.autosave_timer.setInterval(10_000)
        self.autosave_timer.timeout.connect(self._autosave_tick)
        self.autosave_timer.start()
        self.gen_queue = GenerationQueue(output_dir=self._generated_dir(),
                                         on_change=self._gen_changed)
        self._gen_dirty = False

        self.resize(1380, 900)
        self.setMinimumSize(960, 640)
        self.setWindowTitle("Frame Atelier")
        self.setAcceptDrops(True)

        core = QWidget()
        main = QVBoxLayout(core)
        main.setContentsMargins(11, 9, 11, 7)
        main.setSpacing(9)
        hero = QHBoxLayout()
        hero.addWidget(label("FRAME ATELIER", "brand"))
        hero.addSpacing(15)
        self.scene = label("", "scene")
        hero.addWidget(self.scene)
        hero.addStretch(1)
        self.backend_tag = label(self.renderer.backend_name, "scene")
        hero.addWidget(self.backend_tag)
        delivery = button("Export", self.export)
        delivery.setObjectName("primary")
        hero.addWidget(delivery)
        main.addLayout(hero)

        self.toolbar = Toolbar()
        self.toolbar.newClicked.connect(self.new)
        self.toolbar.openClicked.connect(self.open)
        self.toolbar.saveClicked.connect(self.save)
        self.toolbar.importClicked.connect(self.import_image)
        self.toolbar.titleClicked.connect(self.add_title)
        self.toolbar.maskClicked.connect(self.cutout)
        self.toolbar.snapshotClicked.connect(self.snapshot)
        self.toolbar.exportClicked.connect(self.export)
        self.toolbar.packageClicked.connect(self.package)
        self.toolbar.relinkClicked.connect(self.relink)
        self.toolbar.undoClicked.connect(self.undo)
        self.toolbar.redoClicked.connect(self.redo)
        self.toolbar.fitClicked.connect(self.fit_view)
        self.toolbar.zoom100Clicked.connect(self.zoom_100)
        self.toolbar.shortcutsClicked.connect(self.show_shortcuts)
        self.toolbar.generateToggled.connect(self._toggle_generate)
        self.toolbar.assetsToggled.connect(self._toggle_assets)
        self.toolbar.llmToggled.connect(self._toggle_llm)
        self.toolbar.guideToggled.connect(self._toggle_guide)
        main.addWidget(self.toolbar)

        splitter = QSplitter()
        main.addWidget(splitter, 1)

        self.layers_panel = LayersPanel()
        self.layers = self.layers_panel.list
        splitter.addWidget(self.layers_panel)

        center = QWidget()
        cv = QVBoxLayout(center)
        cv.setContentsMargins(1, 0, 1, 0)
        self.viewport = CanvasView()
        self.viewport.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.viewport.layerDragStarted.connect(self._begin_canvas_edit)
        self.viewport.layerDragged.connect(self._drag_layer)
        self.viewport.layerScaled.connect(self._scale_layer)
        self.viewport.layerRotated.connect(self._rotate_layer)
        self.viewport.layerSelected.connect(self._select_layer)
        self.viewport.editFinished.connect(self._finish_canvas_edit)
        self.viewport.filesDropped.connect(self.import_files)
        self.viewport.zoomChanged.connect(lambda value: self.toolbar.set_zoom_text(f"{value:.0f}%"))
        cv.addWidget(self.viewport, 1)
        control = QHBoxLayout()
        self.play_btn = button("Play", self.toggle_play)
        control.addWidget(self.play_btn)
        control.addWidget(button("Restart", self.restart))
        self.scrub = QSlider(Qt.Orientation.Horizontal)
        self.scrub.setAccessibleName("Frame scrubber")
        self.scrub.valueChanged.connect(self.frame_change)
        control.addWidget(self.scrub, 1)
        self.aspect = QComboBox()
        self.aspect.setAccessibleName("Stage aspect")
        self.aspect.addItems(list(_ASPECT_LABELS))
        self.aspect.currentIndexChanged.connect(lambda _: self._aspect_changed())
        control.addWidget(self.aspect)
        self.tc = label("", "scene")
        control.addWidget(self.tc)
        cv.addLayout(control)
        splitter.addWidget(center)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        self.inspector = Inspector()
        rv.addWidget(self.inspector)
        rv.addWidget(label("SHOT CAMERA"))
        cam = QHBoxLayout()
        cam.addWidget(QLabel("Drift"))
        self.camera = QDoubleSpinBox()
        self.camera.setRange(0, 2)
        self.camera.setSingleStep(.1)
        self.camera.setKeyboardTracking(False)
        self.camera.valueChanged.connect(self.change_camera)
        cam.addWidget(self.camera)
        rv.addLayout(cam)
        rv.addWidget(label("COMPOSITING ORDER"))
        self.graph = Graph()
        rv.addWidget(self.graph)
        rv.addStretch(1)
        splitter.addWidget(right)
        splitter.setSizes([250, 820, 300])
        splitter.setStretchFactor(1, 1)

        self.timeline = Timeline()
        self.timeline.seek.connect(self.scrub.setValue)
        main.addWidget(self.timeline)
        self.setCentralWidget(core)
        self.statusBar().showMessage("Offline workspace · No model required")

        # Compatibility aliases used by scripts and older callers.
        self.props = self.inspector.body
        self.name = self.inspector.name
        self.txt = self.inspector.txt
        self.spins = self.inspector.spins

        self.gen_panel = GenPanel(self.gen_queue)
        self.gen_panel.canvas_provider = self._canvas_png
        self.gen_panel.layer_provider = self._layer_png
        self.gen_panel.insertRequested.connect(self.insert_generated)
        self.gen_panel.replaceRequested.connect(self.replace_generated)
        self.gen_panel.statusMessage.connect(self.statusBar().showMessage)
        self.gen_dock = QDockWidget("Generate / AI Studio", self)
        self.gen_dock.setObjectName("genDock")
        self.gen_dock.setWidget(self.gen_panel)
        self.gen_dock.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.gen_dock)
        self.gen_dock.hide()

        self.llm_panel = LLMPanel(self.config)
        self.llm_panel.set_project(self.project)
        self.llm_dock = QDockWidget("AI Text (LM Studio)", self)
        self.llm_dock.setObjectName("llmDock")
        self.llm_dock.setWidget(self.llm_panel)
        self.llm_dock.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.llm_dock)
        self.llm_dock.hide()

        self.repo_panel = RepoPanel(self.repo_manager, self.config)
        self.repo_dock = QDockWidget("Asset Hub", self)
        self.repo_dock.setObjectName("repoDock")
        self.repo_dock.setWidget(self.repo_panel)
        self.repo_dock.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.repo_dock)
        self.repo_dock.hide()

        self.gen_dock.visibilityChanged.connect(self.toolbar.generate.setChecked)
        self.llm_dock.visibilityChanged.connect(self.toolbar.llm.setChecked)
        self.repo_dock.visibilityChanged.connect(self.toolbar.assets.setChecked)

        self.layers_panel.selectionChanged.connect(self.inspect)
        self.layers_panel.visibilityToggled.connect(self.toggle_visibility)
        self.layers_panel.moveRequested.connect(self.move_layer)
        self.layers_panel.removeRequested.connect(self.remove_layer)
        self.layers_panel.groupRequested.connect(self.change_group)
        self.layers_panel.lockToggled.connect(self.set_lock)
        self.layers_panel.soloToggled.connect(self.set_solo)
        self.layers_panel.relinkRequested.connect(self.relink)
        self.layers_panel.reordered.connect(self.reorder_layer)
        self.layers_panel.importRequested.connect(self.import_image)
        self.inspector.changed.connect(self.apply_props)
        self.inspector.lockToggled.connect(self.set_lock)
        self.inspector.soloToggled.connect(self.set_solo)
        self.inspector.copyRequested.connect(self.llm_panel.generate_copy)

        self.gen_panel.enhanceRequested.connect(self._enhance_generation_prompt)
        self.gen_panel.pre_generate = self._pre_generate

        self.llm_panel.promptReady.connect(self._apply_enhanced_prompt)
        self.llm_panel.copyReady.connect(self.inspector.apply_generated_copy)
        self.llm_panel.sceneReady.connect(self._scene_ready)
        self.llm_panel.queriesReady.connect(self._apply_repo_keywords)
        self.llm_panel.statusMessage.connect(self.statusBar().showMessage)

        self.repo_panel.insertRequested.connect(self.insert_repo_assets)
        self.repo_panel.replaceRequested.connect(self.replace_with_asset)
        self.repo_panel.img2imgRequested.connect(
            lambda asset: self._send_asset_to_generation(asset, "i2i"))
        self.repo_panel.i2vRequested.connect(
            lambda asset: self._send_asset_to_generation(asset, "i2v"))
        self.repo_panel.keywordsRequested.connect(self.llm_panel.repo_keywords)
        self.repo_panel.statusMessage.connect(self.statusBar().showMessage)

        self._menus()
        self.refresh()

    # -- session mirrors ------------------------------------------------

    @property
    def path(self):
        return str(self.session.path) if self.session.path else None

    @path.setter
    def path(self, value):
        self.session.path = Path(value).expanduser() if value else None

    @property
    def dirty(self):
        return self.session.dirty

    @dirty.setter
    def dirty(self, value):
        self.session.dirty = bool(value)

    # -- actions --------------------------------------------------------

    def _generated_dir(self):
        base = Path(self.path).parent if self.path else Path.cwd()
        target = base / "generated"
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return target

    def _menus(self):
        def action(menu, name, key, handler):
            item = QAction(name, self)
            if key:
                item.setShortcut(key)
            item.triggered.connect(handler)
            menu.addAction(item)
            return item

        file_menu = self.menuBar().addMenu("&File")
        for name, key, handler in (
                ("New shot", "Ctrl+N", self.new),
                ("Open project", "Ctrl+O", self.open),
                ("Save", "Ctrl+S", self.save),
                ("Save as", "Ctrl+Alt+S", self.save_as),
                ("Open Stormglass Station", "Ctrl+D", self.reset_demo),
                ("Recover autosave", None, self.recover_autosave),
                ("Relink selected asset", "Ctrl+L", self.relink),
                ("Package Project", "Ctrl+P", self.package),
                ("Export video", "Ctrl+E", self.export),
                ("Save still", "Ctrl+Shift+S", self.snapshot)):
            action(file_menu, name, key, handler)
        edit_menu = self.menuBar().addMenu("&Edit")
        for name, key, handler in (("Undo", "Ctrl+Z", self.undo),
                                   ("Redo", "Ctrl+Shift+Z", self.redo),
                                   ("Play/Pause", "Ctrl+Space", self.toggle_play)):
            action(edit_menu, name, key, handler)
        view_menu = self.menuBar().addMenu("&View")
        action(view_menu, "Fit to view", "Ctrl+0", self.fit_view)
        action(view_menu, "Zoom 100%", "Ctrl+1", self.zoom_100)
        for name, key in (("Rule of thirds", "thirds"), ("Center crosshair", "center"),
                          ("Safe margins", "safe")):
            item = QAction(name, self)
            item.setCheckable(True)
            item.toggled.connect(lambda value, guide=key: self._toggle_guide(guide, value))
            view_menu.addAction(item)
        action(view_menu, "Show Generate studio", "Ctrl+G", self._show_generate)
        action(view_menu, "Show Asset Hub", "Ctrl+Shift+A", self._show_assets)
        action(view_menu, "Show AI Text", "Ctrl+Shift+T", self._show_llm)
        gen_menu = self.menuBar().addMenu("&Generate")
        action(gen_menu, "Free VRAM", None, self.free_vram)
        action(gen_menu, "Insert selected result", None, self._insert_selected_result)
        help_menu = self.menuBar().addMenu("&Help")
        action(help_menu, "Keyboard shortcuts", "F1", self.show_shortcuts)

    def remember(self, label="edit"):
        """Mark the start of one undoable edit on the shared session stack."""
        self._commit_pending()
        self._pending = copy.deepcopy(self.project)
        self._pending_label = label
        self.mark_dirty()

    def _commit_pending(self, label=None):
        if self._pending is None:
            return
        before, after = self._pending, self.project
        if before != after:
            self.history.push(before, copy.deepcopy(after), label or self._pending_label)
        self._pending = None
        self.session.project = self.project
        self.session.dirty = True

    def mark_dirty(self):
        self.session.dirty = True
        self.update_name()

    def update_name(self):
        text = self.project["title"] + ("  •" if self.dirty else "")
        self.scene.setText(text)
        self.setWindowTitle("Frame Atelier — " + text)

    def active(self):
        return next((layer for layer in self.project["layers"] if layer["id"] == self.active_layer), None)

    def confirm(self):
        if not self.dirty:
            return True
        answer = QMessageBox.question(
            self, "Unsaved changes", "Save this shot before leaving it?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Save:
            return self.save()
        return answer == QMessageBox.StandardButton.Discard

    # -- project --------------------------------------------------------

    def load(self, project, path=None):
        self.pause()
        self._pending = None
        self.session.set_project(migrate_project(project), path=path)
        self.project = self.session.project
        self.active_layer = None
        self.scrub.setValue(0)
        self._auto_fit = True
        try:
            self.gen_queue.output_dir = self._generated_dir()
        except OSError:
            pass
        self.gen_panel.apply_project_defaults(self.project)
        self.autosave.discard(self.path)
        self.refresh()
        if missing_assets(self.project):
            self.statusBar().showMessage(
                "Some assets are missing. Select a layer and use File → Relink asset.", 9000)

    def refresh(self):
        self._commit_pending()
        if hasattr(self, "llm_panel"):
            self.llm_panel.set_project(self.project)
        self.updating = True
        if not self.active() and self.project["layers"]:
            self.active_layer = self.project["layers"][-1]["id"]
        self.layers_panel.populate(self.project, self.active_layer)
        self.layers_panel.set_active(self.active_layer)
        self.camera.setValue(float(self.project.get("camera", 0)))
        self.scrub.setMaximum(max(0, round(min(600, self.project["duration"]) * self.project["fps"]) - 1))
        self.timeline.count = self.scrub.maximum() + 1
        self.updating = False
        self.update_name()
        self.inspect()
        self.render()

    def inspect(self):
        if self.updating:
            return
        self.active_layer = self.layers_panel.current_id()
        layer = self.active()
        self.inspector.set_layer(layer)
        self.viewport.set_project(self.project, self.active_layer)
        if layer is not None and layer.get("locked"):
            self.statusBar().showMessage("Layer is locked; unlock it to edit.", 4000)

    def apply_props(self):
        if self.updating or (layer := self.active()) is None:
            return
        if effective_locked(self.project, layer):
            self.statusBar().showMessage("Layer is locked; unlock it to edit.", 4000)
            self.inspect()
            return
        values = self.inspector.values()
        values["name"] = values["name"] or layer["name"]
        if all(layer.get(key) == value for key, value in values.items()):
            return
        self.remember("Edit layer")
        layer.update(values)
        item = self.layers.currentItem()
        if item is not None:
            item.setText(layer["name"])
        self._commit_pending()
        self.render()

    def toggle_visibility(self, layer_id, visible):
        layer = next((item for item in self.project["layers"] if item["id"] == layer_id), None)
        if layer is None or bool(layer.get("visible")) == bool(visible):
            return
        self.remember("Toggle visibility")
        layer["visible"] = bool(visible)
        self._commit_pending()
        self.render()

    def toggle_layer(self, item):
        if self.updating:
            return
        self.toggle_visibility(item.data(Qt.ItemDataRole.UserRole),
                               item.checkState() == Qt.CheckState.Checked)

    def change_camera(self, value):
        if not self.updating and self.project["camera"] != value:
            self.remember("Camera drift")
            self.project["camera"] = value
            self._commit_pending()
            self.render()

    def set_lock(self, *args):
        value = bool(args[-1])
        if self.updating or (layer := self.active()) is None:
            return
        if bool(layer.get("locked")) != value:
            self.remember()
            layer["locked"] = value
            self.refresh()

    def set_solo(self, *args):
        value = bool(args[-1])
        if self.updating or (layer := self.active()) is None:
            return
        if bool(layer.get("solo")) != value:
            self.remember()
            layer["solo"] = value
            self.refresh()

    def _aspect_changed(self):
        self._auto_fit = True
        self.render()

    def _preset(self):
        index = self.aspect.currentIndex()
        return _ASPECT_PRESETS[index] if 0 <= index < len(_ASPECT_PRESETS) else "16:9"

    def _preview_size(self):
        return _PREVIEW_SIZES[self._preset()]

    def _still_size(self):
        preset = self._preset()
        return aspect_size(preset, _STILL_LONG_EDGE[preset])

    def _video_size(self):
        preset = self._preset()
        return aspect_size(preset, _VIDEO_LONG_EDGE[preset])

    def undo(self):
        self._commit_pending()
        state = self.history.undo()
        if state is None:
            return
        self.project = state
        self.session.project = self.project
        self.session.dirty = True
        self.update_name()
        self.refresh()

    def redo(self):
        self._commit_pending()
        state = self.history.redo()
        if state is None:
            return
        self.project = state
        self.session.project = self.project
        self.session.dirty = True
        self.update_name()
        self.refresh()

    def new(self):
        if self.confirm():
            self.load(dict(version=1, schema_version=SCHEMA_VERSION, title="Untitled Shot",
                           duration=10, fps=30, camera=.6, layers=[]))

    def reset_demo(self):
        if self.confirm():
            self.load(make_demo())

    def open(self):
        self.pause()
        if not self.confirm():
            return
        filename, _ = QFileDialog.getOpenFileName(
            self, "Open Frame Atelier project", "", "Frame Atelier (*.frame.json);;JSON (*.json)")
        if not filename:
            return
        try:
            project = load_project(filename, migrate=True)
            if self._offer_recovery(filename):
                return
            self.load(project, filename)
        except (ValueError, OSError) as exc:
            self.err(exc)

    def _offer_recovery(self, filename):
        try:
            target = self.autosave.path_for(filename)
            if target.is_file() and target.stat().st_mtime > Path(filename).stat().st_mtime:
                answer = QMessageBox.question(
                    self, "Recover autosave", "A newer autosave was found. Restore it?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                if answer == QMessageBox.StandardButton.Yes:
                    project = self.autosave.load(filename)
                    if project is not None:
                        self.load(project, filename)
                        self.dirty = True
                        self.update_name()
                        return True
        except OSError:
            pass
        return False

    def recover_autosave(self):
        target = self.autosave.path_for(self.path)
        if not target.is_file():
            root = Path.home() / ".local" / "share" / "frame-atelier" / "autosave"
            candidates = sorted(root.glob("*.frame.json"), key=lambda item: item.stat().st_mtime,
                                reverse=True) if root.is_dir() else []
            target = candidates[0] if candidates else None
        if target is None:
            self.statusBar().showMessage("No autosave found.", 5000)
            return
        try:
            project = load_project(target, migrate=True)
        except (OSError, ValueError) as exc:
            self.err(exc)
            return
        self.load(project, self.path)
        self.dirty = True
        self.update_name()
        self.statusBar().showMessage(f"Recovered {target.name}", 6000)

    def save(self):
        if not self.path:
            return self.save_as()
        self._commit_pending()
        self.saving = True
        try:
            self.project["generation_defaults"] = self.gen_panel.collect_defaults()
            save_project(self.project, self.path)
        except (ValueError, OSError) as exc:
            self.err(exc)
            return False
        finally:
            self.saving = False
        self.session.project = self.project
        self.session.mark_saved(self.path)
        try:
            self.gen_queue.output_dir = self._generated_dir()
        except OSError:
            pass
        self.update_name()
        self.statusBar().showMessage("Project saved", 4000)
        return True

    def save_as(self):
        filename, _ = QFileDialog.getSaveFileName(
            self, "Save project", str(self.path or "Stormglass.frame.json"),
            "Frame Atelier (*.frame.json)")
        if not filename:
            return False
        old = self.path
        self.path = filename if filename.endswith(".json") else filename + ".frame.json"
        if self.save():
            return True
        self.path = old
        return False

    def err(self, error):
        QMessageBox.warning(self, "Frame Atelier", str(error))

    def package(self):
        default = "FramePackage"
        if self.path:
            default = Path(self.path).name.replace(".frame.json", "").replace(".json", "") or default
        filename, _ = QFileDialog.getSaveFileName(
            self, "Package project", default, "Zip archive (*.zip)")
        if not filename:
            return
        if not filename.lower().endswith(".zip"):
            filename += ".zip"
        try:
            target = package_project(self.project, filename, as_zip=True)
            self.statusBar().showMessage(f"Packaged {Path(target).name}", 6000)
        except (OSError, ProjectError) as exc:
            self.err(exc)

    # -- layer operations ----------------------------------------------

    def add_title(self):
        text, ok = QInputDialog.getText(self, "Add title", "Text")
        if ok and text.strip():
            self.add_layer("text", "Title", text=text[:180])

    def add_layer(self, kind, name, **data):
        self.remember()
        layer = normalize_layer(dict(
            id=uuid.uuid4().hex, name=name, kind=kind, visible=True, opacity=1.,
            depth=.3, x=0., y=0., scale=1., **data))
        self.project["layers"].append(layer)
        self.active_layer = layer["id"]
        self.refresh()
        return layer

    def import_image(self):
        filename, _ = QFileDialog.getOpenFileName(
            self, "Import still or clip", "",
            "Media (*.png *.jpg *.jpeg *.webp *.bmp *.mp4 *.webm *.gif);;"
            "Images (*.png *.jpg *.jpeg *.webp *.bmp);;Video (*.mp4 *.webm *.gif)")
        if filename:
            self.import_files([filename])

    def import_files(self, paths):
        for path in paths:
            suffix = Path(path).suffix.lower()
            try:
                if suffix in (".mp4", ".webm", ".gif"):
                    self.add_layer("video", Path(path).stem[:100], path=str(Path(path).resolve()),
                                   fps=self._probe_fps(path), loop_mode="loop",
                                   trim_in=0.0, trim_out=None)
                else:
                    with Image.open(path) as image:
                        if image.width * image.height > 32_000_000:
                            raise ValueError("Still exceeds the 32 MP limit for this preview.")
                        image.verify()
                    self.add_layer("image", Path(path).stem[:100], path=str(Path(path).resolve()))
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                self.err(exc)

    def _probe_fps(self, path):
        probe = shutil.which("ffprobe")
        if not probe:
            return 24.0
        try:
            out = subprocess.check_output(
                [probe, "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=r_frame_rate", "-of", "default=nw=1:nk=1", path],
                stderr=subprocess.DEVNULL, text=True, timeout=10).strip()
            numerator, _, denominator = out.partition("/")
            return max(1.0, float(numerator) / max(1.0, float(denominator or 1)))
        except (OSError, ValueError, subprocess.SubprocessError):
            return 24.0

    def relink(self):
        layer = self.active()
        if layer is None or layer.get("kind") not in ("image", "video"):
            self.statusBar().showMessage("Select an image or video layer first.", 4000)
            return
        filename, _ = QFileDialog.getOpenFileName(
            self, "Relink asset", "",
            "Media (*.png *.jpg *.jpeg *.webp *.bmp *.mp4 *.webm *.gif)")
        if not filename:
            return
        try:
            self.remember()
            self.project = relink_asset(self.project, layer["id"], filename)
            self.refresh()
        except (OSError, ValueError) as exc:
            self.err(exc)

    def cutout(self):
        layer = self.active()
        if layer is None or layer.get("kind") != "image":
            self.statusBar().showMessage("Select a still layer first.", 4000)
            return
        self.pause()
        try:
            with Image.open(layer["path"]) as original:
                if original.width * original.height > 32_000_000:
                    raise ValueError("Still exceeds 32 MP.")
                preview = ImageOps.exif_transpose(original).convert("RGBA")
                preview.thumbnail((900, 600))
            bits = preview.tobytes()
            pixmap = QPixmap.fromImage(
                QImage(bits, preview.width, preview.height, preview.width * 4,
                       QImage.Format.Format_RGBA8888).copy())
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            self.err(exc)
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Create a cutout layer")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Click around the region to keep. The original stays untouched."))
        pad = MaskPad(pixmap)
        layout.addWidget(pad)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(dialog.accept)
        box.rejected.connect(dialog.reject)
        clear = box.addButton("Clear points", QDialogButtonBox.ButtonRole.ResetRole)
        clear.clicked.connect(lambda: (pad.points.clear(), pad.update()))
        layout.addWidget(box)
        if not dialog.exec() or len(pad.points) < 3:
            return
        bounds = pad.bounds()
        try:
            with Image.open(layer["path"]) as original:
                image = ImageOps.exif_transpose(original).convert("RGBA")
            mask = Image.new("L", image.size)
            ImageDraw.Draw(mask).polygon(
                [((point.x() - bounds.x()) * image.width / bounds.width(),
                  (point.y() - bounds.y()) * image.height / bounds.height())
                 for point in pad.points], fill=255)
            image.putalpha(ImageChops.multiply(image.getchannel("A"), mask))
            base = (Path(self.path).parent / "frame-assets" if self.path
                    else Path(QStandardPaths.writableLocation(
                        QStandardPaths.StandardLocation.AppDataLocation)) / "cutouts")
            base.mkdir(parents=True, exist_ok=True)
            filename = base / (uuid.uuid4().hex + ".png")
            image.save(filename)
            self.remember()
            cutout = normalize_layer(dict(layer, id=uuid.uuid4().hex,
                                          name=layer["name"] + " cutout",
                                          path=str(filename)))
            self.project["layers"].insert(self.project["layers"].index(layer) + 1, cutout)
            self.active_layer = cutout["id"]
            self.refresh()
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            self.err(exc)

    def move_layer(self, delta):
        layer = self.active()
        if layer is None:
            return
        layers = self.project["layers"]
        index = layers.index(layer)
        target = index + delta
        if 0 <= target < len(layers):
            self.remember()
            layers[index], layers[target] = layers[target], layers[index]
            self.refresh()

    def reorder_layer(self, layer_id, row):
        layers = self.project["layers"]
        index = next((i for i, layer in enumerate(layers) if layer["id"] == layer_id), None)
        if index is None:
            return
        target = len(layers) - 1 - int(row)
        target = max(0, min(len(layers) - 1, target))
        if target != index:
            self.remember()
            layers.insert(target, layers.pop(index))
            self.refresh()

    def remove_layer(self):
        layer = self.active()
        if layer is None:
            return
        self.remember()
        self.project["layers"].remove(layer)
        for child in self.project["layers"]:
            if child.get("parent") == layer["id"]:
                child["parent"] = None
        self.active_layer = None
        self.refresh()

    def change_group(self, ids):
        ids = list(ids or [])
        if not ids:
            layer = self.active()
            if layer is None or layer.get("kind") != "group":
                self.statusBar().showMessage("Select a group layer to ungroup.", 4000)
                return
            self.remember()
            for child in self.project["layers"]:
                if child.get("parent") == layer["id"]:
                    child["parent"] = None
            self.project["layers"].remove(layer)
            self.active_layer = None
            self.refresh()
            return
        self.remember()
        group = normalize_layer(dict(id=uuid.uuid4().hex, name=f"Group {len(ids)}",
                                     kind="group", depth=.3))
        self.project["layers"].append(group)
        for layer in self.project["layers"]:
            if layer["id"] in ids:
                layer["parent"] = group["id"]
        self.active_layer = group["id"]
        self.refresh()

    # -- canvas edits ---------------------------------------------------

    def _select_layer(self, layer_id):
        if any(layer["id"] == layer_id for layer in self.project["layers"]):
            self.active_layer = layer_id
            self.layers_panel.set_active(layer_id)
            self.inspect()
            self.viewport.set_project(self.project, layer_id)
            self.render()

    def _begin_canvas_edit(self, layer_id):
        layer = next((item for item in self.project["layers"] if item["id"] == layer_id), None)
        if not self._editable(layer):
            return
        self.pause()
        self.remember()

    def _editable(self, layer):
        return layer is not None and not effective_locked(self.project, layer)

    def _drag_layer(self, layer_id, x, y):
        layer = next((item for item in self.project["layers"] if item["id"] == layer_id), None)
        if self._editable(layer):
            layer["x"], layer["y"] = float(x), float(y)
            self.render_async()

    def _scale_layer(self, layer_id, scale):
        layer = next((item for item in self.project["layers"] if item["id"] == layer_id), None)
        if self._editable(layer):
            layer["scale"] = float(scale)
            self.render_async()

    def _rotate_layer(self, layer_id, rotation):
        layer = next((item for item in self.project["layers"] if item["id"] == layer_id), None)
        if self._editable(layer):
            layer["rotation"] = float(rotation)
            self.render_async()

    def _finish_canvas_edit(self):
        self._commit_pending("Transform layer")
        self.mark_dirty()
        self.render()
        self.inspect()

    def render_async(self):
        if self.preview_queue is None:
            self.preview_queue = RenderQueue(self.backend, on_result=None)
        size = self._preview_size()
        frame = self.scrub.value()
        self._preview_generation += 1
        self.preview_queue.submit(
            copy.deepcopy(self.project), frame / self.project["fps"], *size,
            callback=lambda image, error: self.preview_bridge.ready.emit(image, error))

    def _preview_ready(self, image, error):
        if image is None:
            return
        bits = image.tobytes()
        qimage = QImage(bits, image.width, image.height, image.width * 3,
                        QImage.Format.Format_RGB888).copy()
        self.current_pixmap = QPixmap.fromImage(qimage)
        self.viewport.setPixmap(self.current_pixmap)
        self.viewport.set_project(self.project, self.active_layer)
        if self._auto_fit:
            self.viewport.fit()
            self._auto_fit = False

    # -- playback -------------------------------------------------------

    def toggle_play(self):
        if self.timer.isActive():
            self.pause()
        else:
            self.base_frame = self.scrub.value()
            self.t0 = time.monotonic()
            self.timer.start()
            self.play_btn.setText("Pause")

    def pause(self):
        self.timer.stop()
        self.play_btn.setText("Play")

    def restart(self):
        self.scrub.setValue(0)
        if self.timer.isActive():
            self.t0 = time.monotonic()
            self.base_frame = 0

    def tick(self):
        frame = self.base_frame + int((time.monotonic() - self.t0) * self.project["fps"])
        self.scrub.setValue(frame % (self.scrub.maximum() + 1))

    def frame_change(self, _):
        if not self.updating:
            self.render()

    def render(self):
        frame = self.scrub.value()
        self.tc.setText(f"{frame / self.project['fps']:05.2f} s")
        self.timeline.frame = frame
        self.timeline.count = self.scrub.maximum() + 1
        self.timeline.fps = self.project["fps"]
        self.timeline.rows = [(layer["name"], layer.get("visible", True), layer["kind"])
                              for layer in reversed(self.project["layers"])]
        self.timeline.update()
        self.graph.nodes = [layer["name"] for layer in self.project["layers"] if layer.get("visible", True)]
        self.graph.update()
        try:
            size = self._preview_size()
            image = self.renderer.render(self.project, frame / self.project["fps"], *size).convert("RGB")
            bits = image.tobytes()
            qimage = QImage(bits, image.width, image.height, image.width * 3,
                            QImage.Format.Format_RGB888).copy()
            self.current_pixmap = QPixmap.fromImage(qimage)
            self.viewport.setPixmap(self.current_pixmap)
            self.viewport.set_project(self.project, self.active_layer)
            if self._auto_fit:
                self.viewport.fit()
                self._auto_fit = False
        except (RuntimeError, OSError, ValueError) as exc:
            self.statusBar().showMessage(f"Preview: {exc}")

    def fit_view(self):
        self.viewport.fit()
        self.toolbar.set_zoom_text(f"{self.viewport.zoom_percent():.0f}%")

    def zoom_100(self):
        self.viewport.set_zoom_percent(100)
        self.toolbar.set_zoom_text("100%")

    def _toggle_guide(self, name, value):
        self.viewport.set_guides(name, value)

    def _toggle_generate(self, value):
        self.gen_dock.setVisible(bool(value))

    def _show_generate(self):
        self.gen_dock.show()
        self.toolbar.generate.setChecked(True)

    def _toggle_assets(self, value):
        self.repo_dock.setVisible(bool(value))

    def _toggle_llm(self, value):
        self.llm_dock.setVisible(bool(value))

    def _show_assets(self):
        self.repo_dock.show()
        self.toolbar.assets.setChecked(True)

    def _show_llm(self):
        self.llm_dock.show()
        self.toolbar.llm.setChecked(True)

    def _insert_selected_result(self):
        self.gen_panel._emit_result(self.gen_panel.insertRequested)

    def free_vram(self):
        self.gen_panel.free_vram()

    # -- AI text and asset hub wiring ----------------------------------

    def _enhance_generation_prompt(self, mode):
        prompt = self.gen_panel.current_prompt(mode)
        if not prompt:
            self.statusBar().showMessage("Add a prompt before asking LM Studio.", 5000)
            return
        self._enhance_mode = mode
        self.llm_panel.enhance_prompt(
            prompt, "video" if mode in ("t2v", "i2v") else "image")
        self._show_llm()

    def _apply_enhanced_prompt(self, positive, negative):
        self.gen_panel.apply_enhanced_prompt(self._enhance_mode, positive, negative)
        self.statusBar().showMessage("Enhanced prompt applied.", 6000)

    def _pre_generate(self, mode):
        if hasattr(self, "llm_panel") and self.llm_panel.unload_before.isChecked():
            self.statusBar().showMessage("Releasing LM Studio VRAM before generation…", 4000)
            self.llm_panel.unload_for_generation()

    def _scene_ready(self, text):
        first = (text or "").strip().splitlines()
        self.statusBar().showMessage(first[0][:180] if first else "Scene direction ready.", 8000)
        self._show_llm()

    def _apply_repo_keywords(self, queries):
        self._show_assets()
        self.repo_panel.apply_keywords(queries)

    def insert_repo_assets(self, assets):
        assets = list(assets or [])
        root = Path(self.path).parent if self.path else Path.cwd()
        target_dir = (root / "assets" / "imported").resolve()
        inserted = 0
        for asset in assets:
            try:
                existing = Path(asset.local_path) if asset.local_path else None
                if existing and existing.is_file() and existing.resolve().parent == target_dir:
                    path = existing
                else:
                    path = self.repo_manager.download_to_project(asset, root)
                meta = self.repo_manager.asset_metadata(asset, path)
            except Exception as exc:
                self.err(exc)
                continue
            self.add_layer(
                "image", (asset.title or "Stock image")[:100], path=str(path),
                attribution=meta.get("attribution", ""),
                source=meta.get("source", asset.source),
                source_url=meta.get("page_url", ""),
                license=meta.get("license", ""),
                author=meta.get("author", ""),
                asset_metadata=meta)
            inserted += 1
        if inserted:
            self.statusBar().showMessage(f"Imported {inserted} asset(s) into the project.", 6000)
        return inserted

    def replace_with_asset(self, asset):
        layer = self.active()
        if layer is None or layer.get("kind") == "group":
            self.statusBar().showMessage("Select an image or video layer to replace.", 5000)
            return
        root = Path(self.path).parent if self.path else Path.cwd()
        try:
            path = self.repo_manager.download_to_project(asset, root)
            meta = self.repo_manager.asset_metadata(asset, path)
        except Exception as exc:
            self.err(exc)
            return
        self.remember("Replace with stock asset")
        layer.update({
            "kind": "image", "path": str(path), "mask_path": None,
            "attribution": meta.get("attribution", ""),
            "source": meta.get("source", asset.source),
            "source_url": meta.get("page_url", ""),
            "license": meta.get("license", ""),
            "author": meta.get("author", ""),
            "asset_metadata": meta,
        })
        for key in ("fps", "loop_mode", "trim_in", "trim_out", "generation_metadata"):
            layer.pop(key, None)
        self._commit_pending()
        self.refresh()
        self.statusBar().showMessage(f"Replaced layer with {asset.title or 'stock asset'}.", 6000)

    def _send_asset_to_generation(self, asset, mode):
        active = self.active()
        local = Path(asset.local_path) if asset.local_path else None
        already_active = bool(
            active and active.get("kind") == "image" and active.get("path")
            and local and local.is_file()
            and Path(active["path"]).resolve() == local.resolve())
        if not already_active and not self.insert_repo_assets([asset]):
            return
        self.gen_panel.send_to_mode(mode)
        self._show_generate()
        self.statusBar().showMessage(
            f"Sent {asset.title or 'asset'} to {'Img2Img' if mode == 'i2i' else 'I2V'}.",
            6000)

    # -- generation results --------------------------------------------

    def _gen_changed(self, job):
        # Called from a worker thread; only flip a flag for the UI thread.
        self._gen_dirty = True

    def insert_generated(self, paths, metadata):
        for path in paths:
            self._add_generated(path, metadata, replace=False)

    def replace_generated(self, paths, metadata):
        if paths:
            self._add_generated(paths[0], metadata, replace=True)

    def _add_generated(self, path, metadata, replace=False):
        suffix = Path(path).suffix.lower()
        kind = "video" if suffix in (".mp4", ".webm", ".gif") else "image"
        data = {"path": str(path), "generation_metadata": dict(metadata or {})}
        if kind == "video":
            data.update(fps=float((metadata or {}).get("fps") or 24), loop_mode="loop",
                        trim_in=0.0, trim_out=None)
        else:
            data["mask_path"] = None
        if replace:
            layer = self.active()
            if layer is None or layer.get("kind") == "group":
                self.statusBar().showMessage("Select an image or video layer to replace.", 5000)
                return
            self.remember()
            layer.update(data)
            layer["kind"] = kind
            self.refresh()
            return
        self.add_layer(kind, Path(path).stem[:100], **data)
        self.statusBar().showMessage(f"Inserted generated {kind}: {Path(path).name}", 6000)

    # -- still and video export ---------------------------------------

    def _canvas_png(self):
        if self.current_pixmap is None:
            return None
        try:
            width, height = aspect_size(self._preset(), 1024)
            frame = self.renderer.render(
                self.project, self.scrub.value() / self.project["fps"], width, height).convert("RGB")
            buffer = io.BytesIO()
            frame.save(buffer, "PNG")
            return buffer.getvalue(), width, height
        except (OSError, RuntimeError, ValueError):
            image = self.current_pixmap.toImage()
            data = QByteArray()
            buffer = QBuffer(data)
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            image.save(buffer, "PNG")
            buffer.close()
            return bytes(data.data()), image.width(), image.height()

    def _layer_png(self):
        layer = self.active()
        if layer is None or layer.get("kind") not in ("image", "video"):
            return None
        try:
            if layer.get("kind") == "image":
                with Image.open(layer["path"]) as raw:
                    image = ImageOps.exif_transpose(raw).convert("RGBA")
                buffer = io.BytesIO()
                image.save(buffer, "PNG")
                return buffer.getvalue(), image.width, image.height
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                return None
            import tempfile
            fd, temp = tempfile.mkstemp(suffix=".png")
            import os
            os.close(fd)
            try:
                subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
                                "-ss", "0", "-i", layer["path"], "-frames:v", "1", "-y", temp],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
                with Image.open(temp) as raw:
                    image = raw.convert("RGBA")
                buffer = io.BytesIO()
                image.save(buffer, "PNG")
                return buffer.getvalue(), image.width, image.height
            finally:
                try:
                    os.unlink(temp)
                except OSError:
                    pass
        except (OSError, ValueError, subprocess.SubprocessError, Image.DecompressionBombError):
            return None

    def snapshot(self):
        if self.still_thread is not None:
            self.statusBar().showMessage("A still export is already running.", 4000)
            return
        self.pause()
        filename, _ = QFileDialog.getSaveFileName(
            self, "Save still", "Stormglass.png",
            "PNG (*.png);;WebP (*.webp);;JPEG (*.jpg *.jpeg)")
        if not filename:
            return
        suffix = Path(filename).suffix.lower()
        if suffix not in (".png", ".webp", ".jpg", ".jpeg"):
            filename += ".png"
        self.start_still_export(filename, self._still_size())

    def start_still_export(self, filename, size):
        self.still_progress = QProgressDialog("Rendering high-resolution still…", "Cancel", 0, 0, self)
        self.still_progress.setWindowTitle("Frame Atelier still export")
        self.still_progress.setWindowModality(Qt.WindowModality.WindowModal)
        self.still_progress.setAutoClose(False)
        self.still_progress.setMinimumDuration(0)
        self.still_thread = QThread(self)
        self.still_job = StillExportJob(
            copy.deepcopy(self.project), filename, size, self.backend,
            self.scrub.value() / self.project["fps"])
        self.still_job.moveToThread(self.still_thread)
        self.still_thread.started.connect(self.still_job.run)
        self.still_job.finished.connect(self.still_success)
        self.still_job.failed.connect(self.still_failure)
        self.still_job.finished.connect(self.still_thread.quit)
        self.still_job.failed.connect(self.still_thread.quit)
        self.still_thread.finished.connect(self.still_job.deleteLater)
        self.still_thread.finished.connect(self.still_cleanup)
        self.still_progress.canceled.connect(self.still_job.cancel.set)
        self.still_thread.start()
        self.still_progress.show()

    def still_success(self, path):
        self.statusBar().showMessage(f"Saved {Path(path).name}", 8000)

    def still_failure(self, reason):
        if reason == "Export canceled.":
            self.statusBar().showMessage(reason, 8000)
        else:
            self.err(reason)

    def still_cleanup(self):
        if self.still_progress is not None:
            self.still_progress.deleteLater()
        self.still_progress = None
        if self.still_thread is not None:
            self.still_thread.deleteLater()
        self.still_thread = None
        self.still_job = None

    def export(self):
        if self.thread:
            return
        self.pause()
        choice, ok = QInputDialog.getItem(
            self, "Render video", "Delivery format",
            ["MP4 · H.264", "WebM · VP9", "GIF"], 0, False)
        if not ok:
            return
        extension = ".webm" if "WebM" in choice else ".gif" if "GIF" in choice else ".mp4"
        filename, _ = QFileDialog.getSaveFileName(
            self, "Export shot", "Stormglass" + extension,
            "MP4 (*.mp4);;WebM (*.webm);;GIF (*.gif)")
        if not filename:
            return
        if not filename.lower().endswith(extension):
            filename += extension
        self.start_export(filename, self._video_size())

    def start_export(self, filename, size):
        if self.thread is not None:
            self.statusBar().showMessage("An export is already running.", 4000)
            return
        self.progress = QProgressDialog("Rendering from original layers…", "Cancel", 0, 100, self)
        self.progress.setWindowTitle("Frame Atelier export")
        self.progress.setWindowModality(Qt.WindowModality.WindowModal)
        self.progress.setAutoClose(False)
        self.progress.setValue(0)
        self.thread = QThread(self)
        self.job = ExportJob(copy.deepcopy(self.project), filename, size, self.backend)
        self.job.moveToThread(self.thread)
        self.thread.started.connect(self.job.run)
        self.job.progress.connect(self.progress.setValue)
        self.job.finished.connect(self.export_success)
        self.job.failed.connect(self.export_failure)
        self.job.finished.connect(self.thread.quit)
        self.job.failed.connect(self.thread.quit)
        self.thread.finished.connect(self.job.deleteLater)
        self.thread.finished.connect(self.export_cleanup)
        self.progress.canceled.connect(self.job.cancel.set)
        self.thread.start()
        self.progress.show()

    def export_success(self, path):
        self.statusBar().showMessage("Exported " + Path(path).name, 8000)

    def export_failure(self, reason):
        if reason == "Export canceled.":
            self.statusBar().showMessage(reason, 8000)
        else:
            self.err(reason)

    def export_cleanup(self):
        if self.progress is not None:
            self.progress.deleteLater()
        self.progress = None
        if self.thread is not None:
            self.thread.deleteLater()
        self.thread = None
        self.job = None

    # -- autosave, help and shutdown ----------------------------------

    def _autosave_tick(self):
        if not self.dirty or self.saving:
            return
        try:
            self.session.project = self.project
            self.session.note_autosave()
        except (OSError, ValueError):
            pass

    def show_shortcuts(self):
        QMessageBox.information(
            self, "Keyboard shortcuts",
            "<b>Frame Atelier shortcuts</b><br><br>"
            "<b>Ctrl+N</b> new shot<br><b>Ctrl+O</b> open project<br>"
            "<b>Ctrl+S</b> save<br><b>Ctrl+E</b> export video<br>"
            "<b>Ctrl+Z</b> undo<br><b>Ctrl+Shift+Z</b> redo<br>"
            "<b>Ctrl+Space</b> play / pause<br><b>Ctrl+0</b> fit to view<br>"
            "<b>Ctrl+1</b> 100% zoom<br><b>Ctrl+G</b> generate studio<br>"
            "<b>Ctrl+Shift+A</b> asset hub<br><b>Ctrl+Shift+T</b> AI text<br>"
            "Wheel zooms; Space+drag pans; drag the layer to move; "
            "corner handles scale; the top handle rotates; Shift constrains.")

    def closeEvent(self, event):
        if self.thread or self.still_thread or not self.confirm():
            event.ignore()
            return
        self.pause()
        self.autosave.discard(self.path)
        if self.preview_queue is not None:
            self.preview_queue.close(1.0)
        try:
            self.llm_panel.shutdown()
        except Exception:
            pass
        try:
            self.repo_panel.shutdown()
        except Exception:
            pass
        try:
            self.gen_queue.close(1.0)
        except Exception:
            pass
        if hasattr(self.renderer, "close"):
            self.renderer.close()
        event.accept()


def main():
    parser = argparse.ArgumentParser(description="Frame Atelier offline shot editor")
    parser.add_argument("project", nargs="?")
    parser.add_argument("--backend", choices=["auto", "gpu", "cpu"], default="auto")
    parser.add_argument("--render-demo", metavar="MP4")
    parser.add_argument("--portrait", action="store_true")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()
    if args.render_demo:
        export_mp4(make_demo(), args.render_demo,
                   *((1080, 1920) if args.portrait else (1920, 1080)), backend=args.backend)
        return
    app = QApplication([sys.argv[0]])
    app.setApplicationName("Frame Atelier")
    app.setOrganizationName("Frame Atelier")
    icon_path = ASSETS / "icon" / "frame-atelier-256.png"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    window = Studio(args.backend)
    if args.project:
        try:
            project = load_project(args.project, migrate=True)
            if not window._offer_recovery(args.project):
                window.load(project, args.project)
        except (ValueError, OSError) as exc:
            window.err(exc)
    window.show()
    sys.exit(app.exec())
