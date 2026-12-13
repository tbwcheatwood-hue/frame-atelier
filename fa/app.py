from __future__ import annotations

import argparse
import copy
import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageOps
from PySide6.QtCore import (QBuffer, QByteArray, QEvent, QIODevice, QObject,
                            QStandardPaths, Qt, QThread, QTimer, Signal)
from PySide6.QtGui import QAction, QFont, QIcon, QImage, QPixmap
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFrame,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMainWindow,
                               QMessageBox, QPlainTextEdit, QProgressDialog, QPushButton,
                               QScrollArea, QSizePolicy, QSlider, QSplitter, QStackedWidget,
                               QStyle, QTextEdit, QToolButton, QVBoxLayout, QWidget)

from fa import __version__
from fa.anim import clamp_value, normalize_track, set_track, track_for
from fa.audio import audio_missing, probe_audio, waveform_peaks
from fa.config import AppConfig
from fa.contracts import aspect_size, normalize_layer, SCHEMA_VERSION
from fa.credits import collect_credits, write_credits
from fa.demo import ASSETS, make_demo
from fa.gen import GenerationQueue
from fa.model import (ProjectError, effective_locked, load_project, migrate_project,
                      missing_assets, package_project, relink_asset, save_project)
from fa.render import (ExportCancelled, RenderQueue, Renderer, export_range, export_still,
                       export_video, export_mp4)
from fa.playback import AudioPlayer, PlaybackClock
from fa.repos import RepoManager
from fa.state.projects import ProjectHistory
from fa.state.session import StudioSession
from fa.state.versions import VersionStore
from fa.ui import (CanvasView, GenPanel, Inspector, LayersPanel, LLMPanel, MaskPad,
                   RepoPanel, SettingsDialog, Timeline, Toolbar)
from fa.ui.camera_dialog import CameraKeysDialog
from fa.ui.export_dialog import ExportDialog
from fa.ui.keytrack import KeyframeTrack
from fa.ui.versions_dialog import VersionsDialog
from fa.ui.welcome_dialog import RecoveryDialog, WelcomeDialog

STYLE = """
QWidget {background:#0f171c; color:#e7e4d8; font-family:'DejaVu Sans'; font-size:12px}
QMainWindow {background:#0f171c}
QMenuBar, QMenu, QStatusBar {background:#121e24; color:#e7e4d8}
QMenuBar {padding:2px 6px}
QMenuBar::item {padding:5px 9px; border-radius:4px}
QMenu::item {padding:6px 22px}
QMenu::item:selected, QMenuBar::item:selected {background:#263b45}
QFrame#panel {background:#121e24; border:1px solid #24363e; border-radius:8px}
QStackedWidget#drawer QFrame#panel, QWidget#rightzone QFrame#panel {background:transparent; border:none; border-radius:0}
QFrame#section {background:transparent; border:none}
QFrame#rail {background:#0c1419; border-right:1px solid #20323a}
QStackedWidget#drawer {background:#0f171c; border:none}
QWidget#leftzone {background:#0c1419}
QWidget#rightzone {background:#0f171c}
QLabel#brand {font-family:'DejaVu Serif';font-size:17px;letter-spacing:2px;color:#f3d59a}
QLabel#scene {color:#93a8ae;font-size:12px}
QLabel#sectiontitle {color:#c7d8dc;font-weight:bold;font-size:11px;letter-spacing:1px}
QLabel#viewport {background:#070d11;border:1px solid #263b45;border-radius:6px}
QPushButton, QToolButton {background:#1a2a31; border:1px solid #314851; border-radius:6px; padding:6px 10px; min-height:18px}
QPushButton:hover, QToolButton:hover {border-color:#d5a85c; background:#20343d}
QPushButton:disabled, QToolButton:disabled {color:#6e8087; border-color:#26343a; background:#152127}
QPushButton:checked, QToolButton:checked {background:#2d4149;color:#ffe0a1;border-color:#d5a85c}
QPushButton#primary {background:#e2b566;color:#17252a;font-weight:bold;border:none;padding:8px 16px}
QPushButton#primary:hover {background:#f0c77a}
QToolButton#railbutton {background:transparent;border:1px solid transparent;padding:4px 2px;min-width:44px;max-width:44px;min-height:48px}
QToolButton#railbutton:hover {background:#17262d;border-color:#2e454f}
QToolButton#railbutton:checked {background:#21353d;border-color:#d5a85c;color:#ffe0a1}
QListWidget {background:#0c151a;border:1px solid #24363e;border-radius:6px}
QListWidget::item {padding:7px;border-bottom:1px solid #1b2b33}
QListWidget::item:selected {background:#263b45;color:#ffe0a1;border-left:3px solid #d5a85c}
QLineEdit, QDoubleSpinBox, QSpinBox, QComboBox, QPlainTextEdit {background:#0a1318;border:1px solid #314851;border-radius:6px;padding:5px 7px;min-height:18px}
QLineEdit:focus, QDoubleSpinBox:focus, QSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus {border-color:#d5a85c}
QSlider::groove:horizontal {height:5px;background:#2a414b;border-radius:2px}
QSlider::handle:horizontal {background:#e2b566;width:13px;margin:-4px 0;border-radius:3px}
QSplitter::handle {background:#0d171c}
QSplitter::handle:hover {background:#22343c}
QTabWidget::pane {border:1px solid #24363e;background:#0f191f;border-radius:6px}
QTabBar::tab {background:transparent;color:#93a8ae;padding:7px 10px;border-bottom:2px solid transparent}
QTabBar::tab:selected {color:#ffe0a1;border-bottom-color:#d5a85c}
QCheckBox {color:#b9cbcf; spacing:6px}
QGroupBox {border:1px solid #24363e;border-radius:6px;margin-top:10px;padding-top:8px;color:#c7d8dc}
QGroupBox::title {subcontrol-origin:margin;left:8px;padding:0 4px}
QScrollArea {border:none;background:transparent}
QProgressBar {border:1px solid #24363e;background:#0a1318;text-align:center;border-radius:4px}
QProgressBar::chunk {background:#d5a85c;border-radius:3px}
QToolTip {background:#17262d;color:#e7e4d8;border:1px solid #314851;padding:5px}
"""


_ASPECT_PRESETS = ("16:9", "9:16", "1:1", "4:5")
_ASPECT_LABELS = ("Landscape 16:9", "Portrait 9:16", "Square 1:1", "Portrait 4:5")
_PREVIEW_SIZES = {"16:9": (854, 480), "9:16": (408, 724),
                  "1:1": (620, 620), "4:5": (496, 620)}
_STILL_LONG_EDGE = {"16:9": 1920, "9:16": 1920, "1:1": 1440, "4:5": 1440}
_VIDEO_LONG_EDGE = {"16:9": 1920, "9:16": 1920, "1:1": 1080, "4:5": 1080}

# Keep QAction shortcuts from stealing editing keys while the user types in a
# line edit, prompt box or search box.  Ctrl+Z/Ctrl+Y are included so the text
# widget keeps its own undo/redo stack.
_TEXT_SHORTCUT_KEYS = {
    Qt.Key.Key_Space, Qt.Key.Key_Delete, Qt.Key.Key_Backspace,
    Qt.Key.Key_Z, Qt.Key.Key_Y,
}


def label(text, kind="section"):
    widget = QLabel(text)
    widget.setObjectName(kind)
    return widget


def button(text, handler, parent=None):
    widget = QPushButton(text, parent)
    widget.clicked.connect(handler)
    return widget


def _mask_source(path):
    """Return a still as RGBA plus a pad-sized preview pixmap."""
    with Image.open(path) as original:
        if original.width * original.height > 32_000_000:
            raise ValueError("Still exceeds 32 MP.")
        image = ImageOps.exif_transpose(original).convert("RGBA")
    preview = image.copy()
    preview.thumbnail((900, 600))
    bits = preview.tobytes()
    pixmap = QPixmap.fromImage(QImage(bits, preview.width, preview.height,
                                      preview.width * 4,
                                      QImage.Format.Format_RGBA8888).copy())
    return image, pixmap


def _masked_image(image, points):
    """Return a copy of ``image`` that keeps the normalized polygon."""
    mask = Image.new("L", image.size)
    ImageDraw.Draw(mask).polygon(
        [(float(u) * image.width, float(v) * image.height) for u, v in points], fill=255)
    masked = image.copy()
    masked.putalpha(ImageChops.multiply(image.getchannel("A"), mask))
    return masked


class PreviewBridge(QObject):
    ready = Signal(object, object)


class AudioPeaksBridge(QObject):
    """Carry waveform peaks from the decoder thread to the timeline."""
    ready = Signal(int, object, object, str)


def _audio_peaks_job(path):
    """Decode peaks and the track duration in one worker call."""
    return waveform_peaks(path, 600), probe_audio(path) or 0.0


class ExportJob(QObject):
    progress = Signal(int)
    finished = Signal(str)
    failed = Signal(str)

    def __init__(self, project, path, size, backend, start=0.0, end=None, workers=0):
        super().__init__()
        self.project = project
        self.path = path
        self.size = size
        self.backend = backend
        self.start = start
        self.end = end
        self.workers = workers
        self.cancel = __import__("threading").Event()

    def run(self):
        try:
            export_video(self.project, self.path, *self.size,
                         progress=lambda value: self.progress.emit(int(value * 100)),
                         cancel=self.cancel, backend=self.backend,
                         start=self.start, end=self.end, workers=self.workers)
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
        self._render_scheduled = False
        self._app_filter = None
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
        self.playback = PlaybackClock(self.project["duration"])
        self.audio_player = AudioPlayer()
        self._audio_loaded_path = None
        self._audio_notice_shown = False
        self._key_drag_active = False
        self._ticking = False
        self.project_history = ProjectHistory()
        self.preview_queue = None
        self.preview_bridge = PreviewBridge()
        self.preview_bridge.ready.connect(self._preview_ready)
        self.audio_bridge = AudioPeaksBridge()
        self.audio_bridge.ready.connect(self._audio_ready)
        self._audio_executor = ThreadPoolExecutor(max_workers=1,
                                                  thread_name_prefix="fa-audio")
        self._audio_token = 0
        self._audio_closed = False
        self._audio_cache_key = None
        self._audio_peaks = []
        self._audio_seconds = 0.0
        self._prop_timer = QTimer(self)
        self._prop_timer.setSingleShot(True)
        self._prop_timer.setInterval(450)
        self._prop_timer.timeout.connect(self._finish_prop_edit)
        self.autosave_timer = QTimer(self)
        self.autosave_timer.setInterval(10_000)
        self.autosave_timer.timeout.connect(self._autosave_tick)
        self.autosave_timer.start()
        self.gen_queue = GenerationQueue(output_dir=self._generated_dir())

        self.resize(1380, 900)
        self.setMinimumSize(960, 640)
        self.setWindowTitle("Frame Atelier")
        self.setAcceptDrops(True)
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.installEventFilter(self)
            self._app_filter = app

        core = QWidget()
        main = QVBoxLayout(core)
        main.setContentsMargins(8, 6, 8, 6)
        main.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(label("FRAME ATELIER", "brand"))
        self.scene = label("", "scene")
        self.scene.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.scene.setMinimumWidth(80)
        top.addWidget(self.scene, 1)
        self.backend_tag = label(self.renderer.backend_name, "scene")
        top.addWidget(self.backend_tag)
        self.toolbar = Toolbar()
        self.toolbar.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.toolbar.undoClicked.connect(self.undo)
        self.toolbar.redoClicked.connect(self.redo)
        self.toolbar.fitClicked.connect(self.fit_view)
        self.toolbar.zoom100Clicked.connect(self.zoom_100)
        self.toolbar.exportClicked.connect(self.export)
        self.toolbar.settingsClicked.connect(self.open_settings)
        top.addWidget(self.toolbar)
        main.addLayout(top)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setHandleWidth(6)
        self.splitter.setChildrenCollapsible(False)
        main.addWidget(self.splitter, 1)

        self.layers_panel = LayersPanel()
        self.layers = self.layers_panel.list

        center = QWidget()
        cv = QVBoxLayout(center)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(4)
        self.viewport = CanvasView()
        self.viewport.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.viewport.layerDragStarted.connect(self._begin_canvas_edit)
        self.viewport.layerDragged.connect(self._drag_layer)
        self.viewport.layerScaled.connect(self._scale_layer)
        self.viewport.layerRotated.connect(self._rotate_layer)
        self.viewport.layerSelected.connect(self._select_layer)
        self.viewport.nudgeRequested.connect(self._nudge_layer)
        self.viewport.editFinished.connect(self._finish_canvas_edit)
        self.viewport.filesDropped.connect(self.import_files)
        self.viewport.zoomChanged.connect(
            lambda value: self.toolbar.set_zoom_text(f"{value:.0f}%"))
        cv.addWidget(self.viewport, 1)
        self.audio_strip = QWidget()
        audio_row = QHBoxLayout(self.audio_strip)
        audio_row.setContentsMargins(0, 0, 0, 0)
        audio_row.setSpacing(6)
        self.audio_name = label("No audio track", "scene")
        self.audio_name.setMinimumWidth(60)
        self.audio_name.setSizePolicy(QSizePolicy.Policy.Ignored,
                                      QSizePolicy.Policy.Preferred)
        self.audio_name.setToolTip("File → Import audio… adds a track to this shot.")
        audio_row.addWidget(self.audio_name, 1)
        audio_row.addWidget(QLabel("Offset"))
        self.audio_offset = QDoubleSpinBox()
        self.audio_offset.setRange(-60, 60)
        self.audio_offset.setDecimals(2)
        self.audio_offset.setSingleStep(.1)
        self.audio_offset.setSuffix(" s")
        self.audio_offset.setFixedWidth(78)
        self.audio_offset.setKeyboardTracking(False)
        self.audio_offset.setToolTip("Positive values delay the track; negative trim its head.")
        self.audio_offset.valueChanged.connect(
            lambda value: self.change_audio("offset", value))
        audio_row.addWidget(self.audio_offset)
        audio_row.addWidget(QLabel("Volume"))
        self.audio_volume = QDoubleSpinBox()
        self.audio_volume.setRange(0, 2)
        self.audio_volume.setDecimals(2)
        self.audio_volume.setSingleStep(.05)
        self.audio_volume.setFixedWidth(64)
        self.audio_volume.setKeyboardTracking(False)
        self.audio_volume.valueChanged.connect(
            lambda value: self.change_audio("volume", value))
        audio_row.addWidget(self.audio_volume)
        self.audio_mute = QCheckBox("Mute")
        self.audio_mute.toggled.connect(
            lambda value: self.change_audio("muted", bool(value)))
        audio_row.addWidget(self.audio_mute)
        cv.addWidget(self.audio_strip)
        # Two slim rows keep the transport controls from setting a wide
        # minimum width, so the 960 px window can still show the drawer.
        control = QHBoxLayout()
        control.setSpacing(6)
        self.play_btn = button("Play", self.toggle_play)
        control.addWidget(self.play_btn)
        control.addWidget(button("Restart", self.restart))
        self.scrub = QSlider(Qt.Orientation.Horizontal)
        self.scrub.setAccessibleName("Frame scrubber")
        self.scrub.setMinimumWidth(40)
        self.scrub.valueChanged.connect(self.frame_change)
        control.addWidget(self.scrub, 1)
        self.tc = label("", "scene")
        self.tc.setMinimumWidth(0)
        self.tc.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        control.addWidget(self.tc)
        cv.addLayout(control)
        options = QHBoxLayout()
        options.setSpacing(6)
        self.aspect = QComboBox()
        self.aspect.setAccessibleName("Stage aspect")
        self.aspect.addItems(list(_ASPECT_LABELS))
        self.aspect.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.aspect.setMinimumContentsLength(8)
        self.aspect.currentIndexChanged.connect(lambda _: self._aspect_changed())
        options.addWidget(self.aspect, 1)
        self.drift_label = label("Drift", "scene")
        options.addWidget(self.drift_label)
        self.camera = QDoubleSpinBox()
        self.camera.setRange(0, 2)
        self.camera.setSingleStep(.1)
        self.camera.setKeyboardTracking(False)
        self.camera.setFixedWidth(68)
        self.camera.valueChanged.connect(self.change_camera)
        options.addWidget(self.camera)
        self.camera_keys_button = button("Keys…", self.camera_keys)
        self.camera_keys_button.setToolTip(
            "Add camera-move keys; they replace Drift during the shot.")
        options.addWidget(self.camera_keys_button)
        cv.addLayout(options)
        self.splitter.addWidget(center)

        self.inspector = Inspector()
        right = QWidget()
        right.setObjectName("rightzone")
        right.setMinimumWidth(240)
        right.setMaximumWidth(300)
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self.inspector)
        rv.addWidget(scroll)
        self.splitter.addWidget(right)

        self.gen_panel = GenPanel(self.gen_queue)
        self.gen_panel.canvas_provider = self._canvas_png
        self.gen_panel.layer_provider = self._layer_png
        self.gen_panel.insertRequested.connect(self.insert_generated)
        self.gen_panel.replaceRequested.connect(self.replace_generated)
        self.gen_panel.statusMessage.connect(self.statusBar().showMessage)

        self.llm_panel = LLMPanel(self.config)
        self.llm_panel.set_project(self.project, self._preset())
        self.repo_panel = RepoPanel(self.repo_manager, self.config)
        self.repo_panel.project_dir_provider = lambda: self.path or str(
            Path.cwd() / "untitled.frame.json")

        left = QWidget()
        left.setObjectName("leftzone")
        left_layout = QHBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(0)
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(58)
        rail_layout = QVBoxLayout(rail)
        rail_layout.setContentsMargins(4, 6, 4, 6)
        rail_layout.setSpacing(4)
        self.rail_buttons = {}

        def rail_button(key, text, icon, tip):
            widget = QToolButton()
            widget.setObjectName("railbutton")
            widget.setText(text)
            widget.setToolTip(tip)
            widget.setIcon(self.style().standardIcon(icon))
            widget.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            widget.setFont(QFont("DejaVu Sans", 9))
            widget.setCheckable(True)
            widget.setAutoRaise(True)
            widget.setFixedSize(50, 52)
            widget.clicked.connect(lambda _=False, name=key: self._rail_clicked(name))
            rail_layout.addWidget(widget)
            self.rail_buttons[key] = widget

        rail_button("layers", "Layers", QStyle.StandardPixmap.SP_FileDialogListView,
                    "Layer stack and compositing order")
        rail_button("assets", "Assets", QStyle.StandardPixmap.SP_DirIcon,
                    "Search stock, public-domain and local assets")
        rail_button("generate", "Gen", QStyle.StandardPixmap.SP_ComputerIcon,
                    "Generate images and video")
        rail_button("llm", "AI Text", QStyle.StandardPixmap.SP_FileDialogDetailedView,
                    "LM Studio prompt, copy and scene direction")
        rail_layout.addStretch(1)
        self.collapse_button = QToolButton()
        self.collapse_button.setObjectName("railbutton")
        self.collapse_button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowLeft))
        self.collapse_button.setToolTip("Collapse the side panel")
        self.collapse_button.setAutoRaise(True)
        self.collapse_button.setFixedSize(50, 30)
        self.collapse_button.clicked.connect(self._hide_drawer)
        rail_layout.addWidget(self.collapse_button)
        left_layout.addWidget(rail)

        self.drawer = QStackedWidget()
        self.drawer.setObjectName("drawer")
        self.drawer.setMinimumWidth(300)
        self.drawer.setMaximumWidth(340)
        self.drawer.addWidget(self.layers_panel)
        self.drawer.addWidget(self.repo_panel)
        self.drawer.addWidget(self.gen_panel)
        self.drawer.addWidget(self.llm_panel)
        self._drawer_names = ("layers", "assets", "generate", "llm")
        self._drawer_open = False
        self.drawer.hide()
        left_layout.addWidget(self.drawer)
        self.splitter.insertWidget(0, left)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 0)
        self.splitter.setCollapsible(0, False)
        self.splitter.setCollapsible(2, False)
        self.splitter.setSizes([58, 1010, 240])

        self.keytrack = KeyframeTrack()
        self.keytrack.setVisible(False)
        main.addWidget(self.keytrack)
        self.timeline = Timeline()
        self.timeline.seek.connect(self.scrub.setValue)
        main.addWidget(self.timeline)
        self.keytrack.keySelected.connect(self._key_selected)
        self.keytrack.keyMoved.connect(self._key_moved)
        self.keytrack.dragFinished.connect(self._key_drag_finished)
        self.keytrack.seekRequested.connect(self.scrub.setValue)
        self.keytrack.addRequested.connect(self._key_added_at)
        self.setCentralWidget(core)
        self.statusBar().showMessage("Offline workspace · No model required")

        # Compatibility aliases used by scripts and older callers.
        self.props = self.inspector.body
        self.name = self.inspector.name
        self.txt = self.inspector.txt
        self.spins = self.inspector.spins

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
        self.inspector.keyframesChanged.connect(self.apply_keyframes)
        self.inspector.editMaskRequested.connect(self.edit_mask)
        self.inspector.motion_prop.currentIndexChanged.connect(
            lambda _: self._refresh_keytrack())
        self.inspector.seekRequested.connect(self.seek_seconds)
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

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "backend_tag"):
            self.backend_tag.setVisible(self.width() >= 1080)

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
        except OSError as exc:
            self.statusBar().showMessage(
                f"Could not create {target}: {exc}", 6000)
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
        self._audio_import_action = None
        self._audio_remove_action = None
        for name, key, handler in (
                ("New shot", "Ctrl+N", self.new),
                ("Open project", "Ctrl+O", self.open),
                ("Start window…", "Ctrl+Shift+O", self.start_window),
                ("Save", "Ctrl+S", self.save),
                ("Save as", "Ctrl+Alt+S", self.save_as),
                ("Versions…", None, self.versions),
                ("Open Stormglass Station", "Ctrl+D", self.reset_demo),
                ("Import media", "Ctrl+I", self.import_image),
                ("Import audio…", "Ctrl+Shift+I", self.import_audio),
                ("Remove audio", None, self.remove_audio),
                ("Add title", "Ctrl+T", self.add_title),
                ("Mask polygon", "Ctrl+M", self.cutout),
                ("Recover autosave", None, self.recover_autosave),
                ("Relink selected asset", "Ctrl+L", self.relink),
                ("Package Project", "Ctrl+P", self.package),
                ("Export credits…", None, self.export_credits),
                ("Export video", "Ctrl+E", self.export),
                ("Save still", "Ctrl+Shift+S", self.snapshot),
                ("Settings…", "Ctrl+,", self.open_settings)):
            item = action(file_menu, name, key, handler)
            if name.startswith("Import audio"):
                self._audio_import_action = item
            elif name.startswith("Remove audio"):
                self._audio_remove_action = item
        self.recent_menu = file_menu.addMenu("Open recent")
        self._refresh_recent_menu()
        audio_ready = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
        if not audio_ready:
            self._audio_import_action.setEnabled(False)
            self._audio_import_action.setToolTip(
                "FFmpeg and ffprobe are needed to import audio.")
        edit_menu = self.menuBar().addMenu("&Edit")
        for name, key, handler in (("Undo", "Ctrl+Z", self.undo),
                                   ("Redo", "Ctrl+Shift+Z", self.redo),
                                   ("Delete layer", "Delete", self.remove_layer),
                                   ("Play/Pause", "Ctrl+Space", self.toggle_play)):
            action(edit_menu, name, key, handler)
        view_menu = self.menuBar().addMenu("&View")
        action(view_menu, "Fit to view", "Ctrl+0", self.fit_view)
        action(view_menu, "Zoom 100%", "Ctrl+1", self.zoom_100)
        self._guide_actions = {}
        for name, key in (("Rule of thirds", "thirds"), ("Center crosshair", "center"),
                          ("Safe margins", "safe")):
            item = QAction(name, self)
            item.setCheckable(True)
            item.toggled.connect(lambda value, guide=key: self._toggle_guide(guide, value))
            self._guide_actions[key] = item
            view_menu.addAction(item)
        action(view_menu, "Show Layers", "Ctrl+Shift+L",
               lambda: self._show_drawer("layers"))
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
        self.session.sync(self.project)
        if hasattr(self, "toolbar"):
            self.toolbar.set_history_state(self.history.can_undo, self.history.can_redo)

    def mark_dirty(self):
        self.session.sync(self.project)
        self.update_name()

    def update_name(self):
        text = self.project["title"] + ("  •" if self.dirty else "")
        self.scene.setText(text)
        self.scene.setToolTip(text)
        self.setWindowTitle("Frame Atelier — " + text)
        if hasattr(self, "toolbar"):
            self.toolbar.set_history_state(self.history.can_undo, self.history.can_redo)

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
        self._prop_timer.stop()
        self._pending = None
        self.session.set_project(migrate_project(project), path=path)
        self.project = self.session.project
        self.active_layer = None
        self.scrub.setValue(0)
        self._auto_fit = True
        try:
            self.gen_queue.output_dir = self._generated_dir()
        except OSError as exc:
            self.statusBar().showMessage(f"Generated folder unavailable: {exc}", 6000)
        self.gen_panel.apply_project_defaults(self.project)
        self.autosave.discard(self.path)
        self.playback.set_duration(self.project["duration"])
        self._audio_loaded_path = None
        self._sync_audio_player()
        self.refresh()
        self._remember_project()
        if missing_assets(self.project):
            self.statusBar().showMessage(
                "Some assets are missing. Select a layer and use File → Relink asset.", 9000)
        elif audio_missing(self.project):
            self.statusBar().showMessage(
                "The audio track file is missing; exports will be silent.", 9000)

    def refresh(self):
        self._commit_pending()
        if hasattr(self, "llm_panel"):
            self.llm_panel.set_project(self.project, self._preset())
        self.updating = True
        if not self.active() and self.project["layers"]:
            self.active_layer = self.project["layers"][-1]["id"]
        self.layers_panel.populate(self.project, self.active_layer)
        self.layers_panel.set_active(self.active_layer)
        self.camera.setValue(float(self.project.get("camera", 0)))
        self.scrub.setMaximum(max(0, round(min(600, self.project["duration"]) * self.project["fps"]) - 1))
        self.timeline.count = self.scrub.maximum() + 1
        self.updating = False
        self.refresh_audio()
        self.update_name()
        self.inspect()
        self.render()
        self._refresh_keytrack()

    def inspect(self):
        if self.updating:
            return
        previous = self.active_layer
        self.active_layer = self.layers_panel.current_id()
        if previous != self.active_layer:
            # A property burst belongs to the layer that received it.
            self._prop_timer.stop()
            self._commit_pending()
        layer = self.active()
        self.inspector.set_layer(layer)
        self.inspector.set_time(self.scrub.value() / self.project["fps"])
        self.viewport.set_project(self.project, self.active_layer)
        self._refresh_keytrack()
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
        self._begin_prop_edit("Edit layer")
        layer.update(values)
        item = self.layers.currentItem()
        if item is not None:
            item.setText(layer["name"])
        self.mark_dirty()
        self._prop_timer.start()
        self.render_async()

    def _begin_prop_edit(self, label="Edit layer"):
        """Start one coalesced undo step for a burst of property changes."""
        if self._pending is not None and self._pending_label == label:
            return
        self.remember(label)

    def _finish_prop_edit(self):
        self._prop_timer.stop()
        self._commit_pending()
        self.render()

    def apply_keyframes(self, prop, track):
        """Replace one property's keys as a single undoable edit."""
        layer = self.active()
        if layer is None:
            return
        if not self._editable(layer):
            self.statusBar().showMessage("Layer is locked; unlock it to edit.", 4000)
            self.inspector.refresh_motion()
            return
        try:
            tracks = set_track(layer, prop, track)
        except (TypeError, ValueError) as exc:
            self.statusBar().showMessage(f"Keyframe: {exc}", 5000)
            self.inspector.refresh_motion()
            return
        current = layer.get("keyframes") or {}
        if current == tracks:
            self.inspector.refresh_motion()
            return
        self.remember("Edit motion")
        if tracks:
            layer["keyframes"] = tracks
        else:
            layer.pop("keyframes", None)
        self._commit_pending()
        self.mark_dirty()
        self.inspector.refresh_motion()
        self._refresh_keytrack()
        self.render()

    def seek_seconds(self, seconds):
        try:
            frame = round(float(seconds) * self.project["fps"])
        except (TypeError, ValueError):
            return
        self.scrub.setValue(max(0, min(self.scrub.maximum(), frame)))

    def toggle_visibility(self, layer_id, visible):
        layer = next((item for item in self.project["layers"] if item["id"] == layer_id), None)
        if layer is None or bool(layer.get("visible")) == bool(visible):
            return
        self.remember("Toggle visibility")
        layer["visible"] = bool(visible)
        self._commit_pending()
        self.render()

    def change_camera(self, value):
        if self.updating or self.project["camera"] == value:
            return
        self._begin_prop_edit("Camera drift")
        self.project["camera"] = value
        self.mark_dirty()
        self._prop_timer.start()
        self.render_async()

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
        if hasattr(self, "llm_panel"):
            self.llm_panel.set_project(self.project, self._preset())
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
        self._prop_timer.stop()
        self._commit_pending()
        state = self.history.undo()
        if state is None:
            return
        self.project = state
        self.session.sync(self.project)
        self.update_name()
        self.refresh()

    def redo(self):
        self._prop_timer.stop()
        self._commit_pending()
        state = self.history.redo()
        if state is None:
            return
        self.project = state
        self.session.sync(self.project)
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

    def _newer_autosave(self, filename):
        """Return the autosave path when it is newer than the project file."""
        target = self.autosave.path_for(filename)
        try:
            if target.is_file() and target.stat().st_mtime > Path(filename).stat().st_mtime:
                return target
        except OSError as exc:
            self.statusBar().showMessage(f"Autosave check failed: {exc}", 6000)
        return None

    def _ask_recovery(self, filename, target) -> str:
        """Show the recovery prompt and return restore, discard, keep or cancel."""
        dialog = RecoveryDialog(filename, target, self)
        dialog.exec()
        return dialog.choice or "cancel"

    def _discard_autosave(self, filename) -> None:
        try:
            self.autosave.discard(filename)
        except OSError as exc:
            self.statusBar().showMessage(f"Autosave removal failed: {exc}", 6000)

    def _load_recovered(self, target, filename) -> None:
        """Load an autosave; ``filename`` is None for an unsaved copy."""
        try:
            project = load_project(target, migrate=True)
        except (OSError, ValueError) as exc:
            self.err(exc)
            return
        self.load(project, filename)
        self.dirty = True
        self.update_name()
        self.statusBar().showMessage(
            "Recovered the autosave" if filename
            else "Recovered the autosave as an unsaved copy", 7000)

    def _offer_recovery(self, filename) -> bool:
        """Ask about a newer autosave. True means stop opening the file."""
        target = self._newer_autosave(filename)
        if target is None:
            return False
        choice = self._ask_recovery(filename, target)
        if choice == "cancel":
            return True
        if choice == "discard":
            self._discard_autosave(filename)
            return False
        self._load_recovered(target, filename if choice == "restore" else None)
        return True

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

    # -- recent projects, start window and recovery --------------------

    def _refresh_recent_menu(self):
        if not hasattr(self, "recent_menu"):
            return
        self.recent_menu.clear()
        try:
            records = self.project_history.records()
        except OSError as exc:
            self.statusBar().showMessage(f"Recent projects: {exc}", 6000)
            records = []
        if not records:
            empty = self.recent_menu.addAction("No recent projects")
            empty.setEnabled(False)
            return
        for record in records:
            path = record.get("path") or ""
            title = record.get("title") or Path(path).stem
            item = self.recent_menu.addAction(title)
            item.setToolTip(path)
            item.triggered.connect(lambda _=False, target=path: self.open_path(target))
        self.recent_menu.addSeparator()
        clear = self.recent_menu.addAction("Clear list")
        clear.triggered.connect(self._clear_recent)

    def _clear_recent(self):
        try:
            for record in self.project_history.records():
                self.project_history.remove(record["path"])
        except OSError as exc:
            self.statusBar().showMessage(f"Recent projects: {exc}", 6000)
            return
        self._refresh_recent_menu()

    def _remember_project(self, thumb=None):
        """Record the current file in the recent list, keeping its picture."""
        if not self.path:
            return
        try:
            current = str(Path(self.path).expanduser().resolve())
        except (OSError, RuntimeError, ValueError):
            current = str(Path(self.path).expanduser())
        existing = next((record for record in self.project_history.records()
                         if record.get("path") == current), {})
        try:
            self.project_history.add(self.path, self.project.get("title", ""),
                                     thumb if thumb is not None
                                     else existing.get("thumb", ""))
        except OSError as exc:
            self.statusBar().showMessage(f"Recent projects: {exc}", 6000)
            return
        self._refresh_recent_menu()

    def _save_project_thumbnail(self):
        pixmap = self.current_pixmap
        if pixmap is None or pixmap.isNull() or not self.path:
            return None
        fd, temp = tempfile.mkstemp(prefix=".fa-thumb-", suffix=".png")
        os.close(fd)
        try:
            if not pixmap.save(temp, "PNG"):
                return None
            return self.project_history.save_thumbnail(temp, self.path) or None
        finally:
            Path(temp).unlink(missing_ok=True)

    def open_path(self, path):
        """Open a project from the recent list or the start window."""
        filename = str(path or "")
        if not filename:
            return
        self.pause()
        if not self.confirm():
            return
        try:
            project = load_project(filename, migrate=True)
        except (OSError, ValueError) as exc:
            self.err(exc)
            self.project_history.remove(filename)
            self._refresh_recent_menu()
            return
        if self._offer_recovery(filename):
            return
        self.load(project, filename)

    def start_window(self):
        """Show the recent-project browser."""
        self.pause()
        self._refresh_recent_menu()
        dialog = WelcomeDialog(self.project_history, self)
        dialog.openRequested.connect(lambda path: (dialog.accept(), self.open_path(path)))
        dialog.browseRequested.connect(lambda: (dialog.accept(), self.open()))
        dialog.demoRequested.connect(lambda: (dialog.accept(), self.reset_demo()))
        dialog.exec()

    def startup_checks(self):
        """Offer recovery for the last project, so a crash never loses work."""
        try:
            records = self.project_history.records()
        except OSError as exc:
            self.statusBar().showMessage(f"Recent projects: {exc}", 6000)
            return
        if not records:
            return
        path = Path(records[0]["path"])
        if not path.is_file():
            return
        target = self._newer_autosave(path)
        if target is None:
            return
        choice = self._ask_recovery(path, target)
        if choice == "cancel":
            return
        if choice == "discard":
            self._discard_autosave(path)
            return
        self._load_recovered(target, path if choice == "restore" else None)

    # -- motion track, camera keys and masks ---------------------------

    def _motion_prop(self):
        return self.inspector.motion_prop.currentData() or "x"

    def _refresh_keytrack(self):
        if not hasattr(self, "keytrack"):
            return
        layer = self.active()
        prop = self._motion_prop()
        keys = track_for(layer, prop) if layer is not None else []
        self.keytrack.set_track(prop, keys, self.project["duration"],
                                self.project["fps"], self.scrub.value())
        self.keytrack.setVisible(layer is not None and layer.get("kind") != "group")

    def _key_selected(self, prop, index):
        self.inspector.focus_key(prop, index)

    def _key_moved(self, prop, index, seconds):
        layer = self.active()
        if layer is None or not self._editable(layer):
            return
        track = track_for(layer, prop)
        if not 0 <= index < len(track):
            return
        moment = max(0.0, min(float(seconds), float(self.project["duration"])))
        entry = dict(track[index])
        entry["t"] = round(moment, 3)
        track[index] = entry
        track.sort(key=lambda item: item["t"])
        if not self._key_drag_active:
            self.remember("Move key")
            self._key_drag_active = True
        layer["keyframes"] = set_track(layer, prop, track)
        self.mark_dirty()
        self.inspector.refresh_motion()
        self.render_async()

    def _key_drag_finished(self):
        if self._key_drag_active:
            self._key_drag_active = False
            self._commit_pending()
            self.render()

    def _key_added_at(self, seconds):
        layer = self.active()
        if layer is None or not self._editable(layer):
            return
        prop = self._motion_prop()
        moment = round(max(0.0, min(float(seconds), float(self.project["duration"]))), 3)
        track = track_for(layer, prop)
        existing = next((item for item in track if abs(item["t"] - moment) < 0.0005), None)
        base = 1.0 if prop in ("scale", "opacity") else 0.0
        value = clamp_value(prop, existing["v"] if existing else layer.get(prop, base))
        kept = [item for item in track if abs(item["t"] - moment) >= 0.0005]
        kept.append({"t": moment, "v": round(value, 6),
                     "ease": existing["ease"] if existing else "ease_in_out"})
        kept.sort(key=lambda item: item["t"])
        self.remember("Add key")
        layer["keyframes"] = set_track(layer, prop, kept)
        self._commit_pending()
        self.mark_dirty()
        self.inspector.refresh_motion()
        self._refresh_keytrack()
        self.render()

    def camera_keys(self):
        """Edit the project camera-move keys as one undo step."""
        dialog = CameraKeysDialog(self.project.get("camera_keys") or [],
                                  self.project.get("camera", 1.0),
                                  self.scrub.value() / max(1, self.project["fps"]),
                                  self.project["duration"], self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        keys = normalize_track(dialog.keys())
        if keys == normalize_track(self.project.get("camera_keys")):
            return
        self.remember("Camera move")
        if keys:
            self.project["camera_keys"] = keys
        else:
            self.project.pop("camera_keys", None)
        self._commit_pending()
        self.mark_dirty()
        self.render()
        self.statusBar().showMessage(
            f"Camera move: {len(keys)} key(s)" if keys else "Camera move cleared", 5000)

    def edit_mask(self):
        """Reopen a stored cutout polygon and rebuild the masked image."""
        layer = self.active()
        if layer is None or layer.get("kind") != "image":
            self.statusBar().showMessage("Select a still layer first.", 4000)
            return
        polygon = layer.get("mask_polygon")
        source_path = layer.get("mask_source") or layer.get("path")
        if not polygon:
            self.statusBar().showMessage("This layer has no stored mask points.", 5000)
            return
        try:
            image, pixmap = _mask_source(source_path)
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            self.err(exc)
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Edit mask points")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Click to add points. Click OK to rebuild the cutout."))
        pad = MaskPad(pixmap, polygon)
        layout.addWidget(pad)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                               | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(dialog.accept)
        box.rejected.connect(dialog.reject)
        layout.addWidget(box)
        if not dialog.exec() or len(pad.points) < 3:
            return
        bounds = pad.bounds()
        if bounds.width() <= 0 or bounds.height() <= 0:
            self.err("The mask pad has no usable area.")
            return
        points = [((point.x() - bounds.x()) / bounds.width(),
                   (point.y() - bounds.y()) / bounds.height()) for point in pad.points]
        try:
            masked = _masked_image(image, points)
            target = Path(layer.get("path") or "")
            folder = target.parent if target.parent.is_dir() else Path(
                QStandardPaths.writableLocation(
                    QStandardPaths.StandardLocation.AppDataLocation)) / "cutouts"
            folder.mkdir(parents=True, exist_ok=True)
            filename = folder / (uuid.uuid4().hex + ".png")
            masked.save(filename)
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            self.err(exc)
            return
        self.remember("Edit mask")
        layer["path"] = str(filename)
        layer["mask_source"] = str(source_path)
        layer["mask_polygon"] = [[round(u, 6), round(v, 6)] for u, v in points]
        self._commit_pending()
        self.refresh()
        self.statusBar().showMessage("Mask points updated", 5000)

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
        except OSError as exc:
            self.statusBar().showMessage(f"Generated folder unavailable: {exc}", 6000)
        self.update_name()
        self.statusBar().showMessage("Project saved", 4000)
        self._remember_project(self._save_project_thumbnail())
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

    def versions(self):
        dialog = VersionsDialog(VersionStore(), self.project, self.path, self)
        if (dialog.exec() != QDialog.DialogCode.Accepted
                or dialog.restored is None):
            return
        # Keep the current project file, but the restored snapshot is not what
        # that file holds on disk, so the document stays unsaved until a save.
        self.load(dialog.restored, self.path)
        self.dirty = True
        self.update_name()
        self.statusBar().showMessage("Project version restored", 6000)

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

    def export_credits(self):
        """Write a Markdown or CSV credit sheet for the imported assets."""
        count = len(collect_credits(self.project))
        if not count:
            QMessageBox.information(
                self, "Credits",
                "This project has no imported assets with source credits.")
            return
        stem = (Path(self.path).name.replace(".frame.json", "").replace(".json", "")
                if self.path else "Stormglass")
        filename, _ = QFileDialog.getSaveFileName(
            self, "Export credits", f"{stem}-credits.md",
            "Markdown (*.md);;CSV (*.csv)")
        if not filename:
            return
        if Path(filename).suffix.lower() not in (".md", ".csv"):
            filename += ".md"
        try:
            target = write_credits(self.project, filename)
        except (OSError, ValueError) as exc:
            self.err(exc)
            return
        self.statusBar().showMessage(
            f"Exported credits for {count} asset(s) to {Path(target).name}", 7000)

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

    # -- audio track ---------------------------------------------------

    def import_audio(self):
        if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
            self.statusBar().showMessage(
                "FFmpeg and ffprobe are needed to import audio.", 6000)
            return
        filename, _ = QFileDialog.getOpenFileName(
            self, "Import audio track", "",
            "Audio (*.wav *.mp3 *.m4a *.aac *.ogg *.opus *.flac *.webm *.mp4)")
        if not filename:
            return
        duration = probe_audio(filename)
        if duration is None:
            self.err(f"Could not read audio: {Path(filename).name}")
            return
        self.remember("Import audio")
        self.project["audio"] = {
            "path": str(Path(filename).resolve()),
            "offset": 0.0,
            "volume": 1.0,
            "muted": False,
        }
        self._commit_pending()
        self.mark_dirty()
        self.refresh_audio()
        self.statusBar().showMessage(
            f"Audio: {Path(filename).name} · {duration:.1f} s", 7000)

    def remove_audio(self):
        audio = self.project.get("audio")
        if not isinstance(audio, dict):
            self.statusBar().showMessage("This shot has no audio track.", 4000)
            return
        self.remember("Remove audio")
        self.project.pop("audio", None)
        self._commit_pending()
        self.mark_dirty()
        self.refresh_audio()
        self.statusBar().showMessage("Audio track removed.", 5000)

    def change_audio(self, field, value):
        audio = self.project.get("audio")
        if self.updating or not isinstance(audio, dict):
            return
        if audio.get(field) == value:
            return
        self._begin_prop_edit("Audio track")
        audio[field] = value
        self.mark_dirty()
        self._prop_timer.start()
        self.refresh_audio()

    def refresh_audio(self):
        audio = self.project.get("audio")
        audio = audio if isinstance(audio, dict) else None
        was = self.updating
        self.updating = True
        self.audio_offset.setValue(float(audio.get("offset", 0.0)) if audio else 0.0)
        self.audio_volume.setValue(float(audio.get("volume", 1.0)) if audio else 1.0)
        self.audio_mute.setChecked(bool(audio.get("muted")) if audio else False)
        self.updating = was
        self.audio_strip.setEnabled(audio is not None)
        if self._audio_remove_action is not None:
            self._audio_remove_action.setEnabled(audio is not None)
        if audio is None:
            self.audio_name.setText("No audio track")
            self.audio_name.setToolTip("File → Import audio…")
        else:
            source = Path(str(audio.get("path", "")))
            name = source.name or "Audio"
            self.audio_name.setText(
                name + (" (missing)" if not source.is_file() else ""))
            self.audio_name.setToolTip(str(source))
        self._load_audio_peaks(audio)

    def _load_audio_peaks(self, audio):
        path = audio.get("path") if audio else None
        try:
            stat = Path(path).stat() if path else None
        except OSError:
            stat = None
        if stat is None:
            self._audio_cache_key = None
            self._audio_token += 1
            self._audio_peaks = []
            self._audio_seconds = 0.0
            self._apply_audio_visual(self._audio_peaks, self._audio_seconds, audio)
            return
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        if key == self._audio_cache_key:
            self._apply_audio_visual(self._audio_peaks, self._audio_seconds, audio)
            return
        self._audio_cache_key = key
        self._audio_token += 1
        token = self._audio_token
        try:
            future = self._audio_executor.submit(_audio_peaks_job, str(path))
        except RuntimeError:
            self._apply_audio_visual([], 0.0, audio)
            return
        future.add_done_callback(
            lambda done, tok=token: self._audio_done(tok, done))

    def _audio_done(self, token, future):
        if self._audio_closed:
            return
        error = ""
        try:
            peaks, seconds = future.result()
        except Exception as exc:  # reported on the UI thread
            peaks, seconds = [], 0.0
            error = str(exc) or type(exc).__name__
        self.audio_bridge.ready.emit(token, list(peaks or []),
                                     float(seconds or 0.0), error)

    def _audio_ready(self, token, peaks, seconds, error):
        if token != self._audio_token:
            return
        if error:
            self.statusBar().showMessage(f"Audio waveform unavailable: {error}", 6000)
        self._audio_peaks = list(peaks or [])
        self._audio_seconds = float(seconds or 0.0)
        self._apply_audio_visual(self._audio_peaks, self._audio_seconds,
                                 self.project.get("audio"))

    def _apply_audio_visual(self, peaks, seconds, audio):
        self.timeline.audio_peaks = list(peaks)
        self.timeline.audio_seconds = float(seconds)
        self.timeline.audio_offset = float((audio or {}).get("offset", 0.0))
        self.timeline.audio_muted = bool((audio or {}).get("muted"))
        self.timeline.update()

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
            image, pixmap = _mask_source(layer["path"])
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
        if bounds.width() <= 0 or bounds.height() <= 0:
            self.err("The mask pad has no usable area.")
            return
        points = [((point.x() - bounds.x()) / bounds.width(),
                   (point.y() - bounds.y()) / bounds.height()) for point in pad.points]
        try:
            masked = _masked_image(image, points)
            base = (Path(self.path).parent / "frame-assets" if self.path
                    else Path(QStandardPaths.writableLocation(
                        QStandardPaths.StandardLocation.AppDataLocation)) / "cutouts")
            base.mkdir(parents=True, exist_ok=True)
            filename = base / (uuid.uuid4().hex + ".png")
            masked.save(filename)
            self.remember()
            cutout = normalize_layer(dict(
                layer, id=uuid.uuid4().hex, name=layer["name"] + " cutout",
                path=str(filename), mask_source=str(layer["path"]),
                mask_polygon=[[round(u, 6), round(v, 6)] for u, v in points]))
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
        self._prop_timer.stop()
        self._commit_pending("Transform layer")
        self.mark_dirty()
        self.render()
        self.inspect()

    def _nudge_layer(self, dx, dy):
        layer = self.active()
        if layer is None or not self._editable(layer):
            return
        self._begin_prop_edit("Transform layer")
        layer["x"] = float(layer.get("x", 0.0)) + float(dx)
        layer["y"] = float(layer.get("y", 0.0)) + float(dy)
        self.mark_dirty()
        self._prop_timer.start()
        self.render_async()

    def render_async(self):
        if self.preview_queue is None:
            self.preview_queue = RenderQueue(self.backend, on_result=None)
        size = self._preview_size()
        frame = self.scrub.value()
        try:
            self.preview_queue.submit(
                copy.deepcopy(self.project), frame / self.project["fps"], *size,
                callback=lambda image, error: self.preview_bridge.ready.emit(image, error))
        except RuntimeError:
            # The preview worker closed during shutdown; render synchronously.
            self.render()

    def _preview_ready(self, image, error):
        if image is None:
            if error:
                self.statusBar().showMessage(f"Preview: {error}", 5000)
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
            return
        seconds = self.scrub.value() / max(1, self.project["fps"])
        self.playback.set_duration(self.project["duration"])
        self.playback.start(seconds)
        self._play_audio(seconds)
        self.timer.start()
        self.play_btn.setText("Pause")

    def pause(self):
        self.timer.stop()
        self.playback.stop()
        self.audio_player.pause()
        self.play_btn.setText("Play")

    def restart(self):
        self.scrub.setValue(0)
        if self.timer.isActive():
            self.playback.seek(0.0)
            self._play_audio(0.0)

    def tick(self):
        frame = self.playback.frame(self.project["fps"], self.scrub.maximum() + 1)
        if frame == self.scrub.value():
            return
        self._ticking = True
        try:
            self.scrub.setValue(frame)
        finally:
            self._ticking = False

    def _play_audio(self, seconds):
        """Start the project track at the playhead when a device exists."""
        self._sync_audio_player()
        audio = self.project.get("audio")
        if isinstance(audio, dict) and audio.get("path"):
            self.audio_player.play(seconds)

    def _sync_audio_player(self):
        """Load or unload the project track and copy its volume and mute."""
        audio = self.project.get("audio") if isinstance(self.project, dict) else None
        path = audio.get("path") if isinstance(audio, dict) else None
        if path != self._audio_loaded_path:
            self._audio_loaded_path = path
            if path:
                self.audio_player.load(path)
            else:
                self.audio_player.stop()
        if isinstance(audio, dict):
            self.audio_player.set_volume(float(audio.get("volume", 1.0) or 0.0))
            self.audio_player.set_muted(bool(audio.get("muted")))
        if path and not self.audio_player.available() and not self._audio_notice_shown:
            self._audio_notice_shown = True
            self.statusBar().showMessage(
                "Playback is silent: " + (self.audio_player.status or "no audio output"),
                8000)

    def frame_change(self, _):
        if self.updating:
            return
        if self.timer.isActive() and not self._ticking:
            seconds = self.scrub.value() / max(1, self.project["fps"])
            self.playback.seek(seconds)
            self._play_audio(seconds)
        self._schedule_render()

    def _schedule_render(self):
        """Coalesce rapid slider/playback changes into one preview render."""
        if self._render_scheduled:
            return
        self._render_scheduled = True
        QTimer.singleShot(0, self._run_scheduled_render)

    def _run_scheduled_render(self):
        if not self._render_scheduled:
            return
        self._render_scheduled = False
        self.render()

    def render(self):
        self._render_scheduled = False
        frame = self.scrub.value()
        seconds = frame / self.project["fps"]
        self.inspector.set_time(seconds)
        self.tc.setText(f"{seconds:05.2f} s")
        self.timeline.frame = frame
        self.timeline.count = self.scrub.maximum() + 1
        self.timeline.fps = self.project["fps"]
        self.timeline.rows = [(layer["name"], layer.get("visible", True), layer["kind"])
                              for layer in reversed(self.project["layers"])]
        self.timeline.update()
        self._refresh_keytrack()
        try:
            size = self._preview_size()
            image = self.renderer.render(self.project, seconds, *size).convert("RGB")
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
        value = bool(value)
        self.viewport.set_guides(name, value)
        action = getattr(self, "_guide_actions", {}).get(name)
        if action is not None and action.isChecked() != value:
            action.blockSignals(True)
            action.setChecked(value)
            action.blockSignals(False)

    # -- left rail and single drawer -----------------------------------

    def _rail_clicked(self, name):
        if name not in self._drawer_names:
            return
        index = self._drawer_names.index(name)
        if self._drawer_open and self.drawer.currentIndex() == index:
            self._hide_drawer()
        else:
            self._show_drawer(name)

    def _show_drawer(self, name):
        if name not in self._drawer_names:
            return
        index = self._drawer_names.index(name)
        if not self._drawer_open:
            sizes = self.splitter.sizes()
            target = 58 + 320
            center = max(300, sizes[1] - (target - sizes[0]))
            self.splitter.setSizes([target, center, sizes[2]])
        self.drawer.setCurrentIndex(index)
        self.drawer.show()
        self._drawer_open = True
        for key, widget in self.rail_buttons.items():
            widget.setChecked(key == name)

    def _hide_drawer(self):
        if not self._drawer_open:
            return
        sizes = self.splitter.sizes()
        self.drawer.hide()
        self._drawer_open = False
        self.splitter.setSizes([58, sizes[1] + sizes[0] - 58, sizes[2]])
        for widget in self.rail_buttons.values():
            widget.setChecked(False)

    def _show_generate(self):
        self._show_drawer("generate")

    def _show_assets(self):
        self._show_drawer("assets")

    def _show_llm(self):
        self._show_drawer("llm")

    def open_settings(self):
        dialog = SettingsDialog(self.config, self.repo_manager, self.repo_panel,
                                self.llm_panel, self)
        dialog.exec()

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
        self._show_generate()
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

    def _repo_asset_path(self, asset):
        """Return the asset's file inside the project's assets/imported."""
        root = Path(self.path).parent if self.path else Path.cwd()
        target_dir = (root / "assets" / "imported").resolve()
        existing = Path(asset.local_path) if asset.local_path else None
        if existing and existing.is_file() and existing.resolve().parent == target_dir:
            return existing
        return self.repo_manager.download_to_project(asset, root)

    def insert_repo_assets(self, assets):
        assets = list(assets or [])
        inserted = 0
        for asset in assets:
            try:
                path = self._repo_asset_path(asset)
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
        if mode == "i2v":
            try:
                path = self._repo_asset_path(asset)
            except Exception as exc:
                self.err(exc)
                return
            self.gen_panel.set_i2v_source(path, asset.title or asset.id)
            self._show_generate()
            self.statusBar().showMessage(
                f"Sent {asset.title or 'asset'} to I2V · {Path(path).name}", 6000)
            return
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
        except (OSError, RuntimeError, ValueError) as exc:
            self.statusBar().showMessage(
                f"Full-size render failed ({exc}); using the preview frame.", 6000)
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
        if not layer.get("path"):
            self.statusBar().showMessage("This layer has no media file.", 5000)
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
                self.statusBar().showMessage("FFmpeg is needed to read this clip.", 5000)
                return None
            fd, temp = tempfile.mkstemp(suffix=".png")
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
                except OSError as exc:
                    sys.stderr.write(f"Frame Atelier: temp cleanup failed: {exc}\n")
        except (OSError, ValueError, subprocess.SubprocessError, Image.DecompressionBombError) as exc:
            self.statusBar().showMessage(f"Could not read this layer: {exc}", 6000)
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
        dialog = ExportDialog(self.project["duration"], self.config, self)
        if not dialog.exec():
            return
        selection = dialog.selection()
        extension = dialog.extension()
        filename, _ = QFileDialog.getSaveFileName(
            self, "Export shot", "Stormglass" + extension,
            "MP4 (*.mp4);;WebM (*.webm);;GIF (*.gif)")
        if not filename:
            return
        if not filename.lower().endswith(extension):
            filename += extension
        self.start_export(filename, self._video_size(),
                          start=selection["start"], end=selection["end"])

    def start_export(self, filename, size, start=None, end=None):
        if self.thread is not None:
            self.statusBar().showMessage("An export is already running.", 4000)
            return
        try:
            first, last = export_range(self.project, start, end)
        except ValueError as exc:
            QMessageBox.warning(self, "Export range", str(exc))
            return
        self.progress = QProgressDialog(
            f"Rendering {first:.2f}–{last:.2f} s…", "Cancel", 0, 100, self)
        self.progress.setWindowTitle("Frame Atelier export")
        self.progress.setWindowModality(Qt.WindowModality.WindowModal)
        self.progress.setAutoClose(False)
        self.progress.setValue(0)
        self.thread = QThread(self)
        self.job = ExportJob(copy.deepcopy(self.project), filename, size, self.backend,
                             start=first, end=last, workers=0)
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
        self.session.project = self.project
        try:
            self.session.note_autosave()
        except (OSError, ValueError) as exc:
            self.statusBar().showMessage(f"Autosave failed: {exc}", 6000)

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

    def _stop_active_exports(self) -> bool:
        """Cancel running exports before the window closes, or keep it open."""
        if self.thread is None and self.still_thread is None:
            return True
        answer = QMessageBox.question(
            self, "Export running",
            "An export is still running. Cancel it and quit?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return False
        if self.thread is not None:
            if getattr(self, "job", None) is not None:
                self.job.cancel.set()
            if self.thread.isRunning() and not self.thread.wait(5000):
                self.statusBar().showMessage("Export is still stopping; try again.", 6000)
                return False
            self.export_cleanup()
        if self.still_thread is not None:
            if self.still_job is not None:
                self.still_job.cancel.set()
            if self.still_thread.isRunning() and not self.still_thread.wait(5000):
                self.statusBar().showMessage("Still export is still stopping; try again.", 6000)
                return False
            self.still_cleanup()
        return True

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.ShortcutOverride:
            focus = QApplication.focusWidget()
            # A modal dialog (settings, rename prompt, mask pad) owns the
            # keyboard: never let a window shortcut fire behind it.
            if QApplication.activeModalWidget() is not None:
                event.accept()
                return True
            if focus is not None and focus.window() is not self:
                event.accept()
                return True
            if self._is_text_input(focus):
                key = event.key()
                if key in _TEXT_SHORTCUT_KEYS:
                    if key in (Qt.Key.Key_Z, Qt.Key.Key_Y) and not (
                            event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                        return super().eventFilter(watched, event)
                    event.accept()
                    return True
        return super().eventFilter(watched, event)

    def _is_text_input(self, widget) -> bool:
        while widget is not None:
            if isinstance(widget, (QLineEdit, QPlainTextEdit, QTextEdit,
                                   QAbstractSpinBox, QComboBox)):
                return True
            widget = widget.parentWidget()
        return False

    def _shutdown_step(self, name, callback):
        """Run one teardown step; report the failure instead of hiding it."""
        try:
            callback()
        except Exception as exc:
            sys.stderr.write(f"Frame Atelier shutdown: {name} failed: {exc}\n")

    def closeEvent(self, event):
        if not self._stop_active_exports():
            event.ignore()
            return
        if not self.confirm():
            event.ignore()
            return
        self.pause()
        self._render_scheduled = False
        self._shutdown_step("audio player", self.audio_player.stop)
        self._shutdown_step("autosave removal", lambda: self.autosave.discard(self.path))
        self._prop_timer.stop()
        if self.preview_queue is not None:
            self._shutdown_step("preview queue",
                                lambda: self.preview_queue.close(1.0))
        self._shutdown_step("generate panel", self.gen_panel.shutdown)
        self._shutdown_step("AI text panel", self.llm_panel.shutdown)
        self._shutdown_step("asset hub panel", self.repo_panel.shutdown)
        self._shutdown_step("repo manager", self.repo_manager.close)
        self._audio_closed = True
        self._shutdown_step(
            "audio peaks",
            lambda: self._audio_executor.shutdown(wait=False, cancel_futures=True))
        self._shutdown_step("generation queue", lambda: self.gen_queue.close(1.0))
        self._shutdown_step("settings save", self.config.save)
        if self._app_filter is not None:
            self._shutdown_step(
                "event filter removal",
                lambda: self._app_filter.removeEventFilter(self))
            self._app_filter = None
        if hasattr(self.renderer, "close"):
            self._shutdown_step("renderer", self.renderer.close)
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
    window.startup_checks()
    sys.exit(app.exec())
