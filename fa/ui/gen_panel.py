"""Generate drawer: image, video, queue and backend settings."""

from __future__ import annotations

import concurrent.futures
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QFrame,
                               QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPlainTextEdit, QPushButton, QScrollArea,
                               QSpinBox, QTabWidget, QToolButton, QVBoxLayout, QWidget)

from fa.contracts import GenRequest, GenSettings
from fa.gen import make_backend
from fa.gen.i2v_prep import prepare_i2v_image, target_size


class VideoPreview(QWidget):
    """Small dependency-free video scrubber backed by FFmpeg frame extraction."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._dir = None
        self._frames = []
        self._index = 0
        self._pixmap = QPixmap()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.view = QLabel("No video result yet")
        self.view.setMinimumSize(220, 124)
        self.view.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.view.setObjectName("viewport")
        layout.addWidget(self.view)
        controls = QHBoxLayout()
        self.play = QPushButton("Play")
        self.play.clicked.connect(self.toggle)
        self.scrub = QSliderCompat()
        self.scrub.valueChanged.connect(self._show)
        controls.addWidget(self.play)
        controls.addWidget(self.scrub, 1)
        layout.addLayout(controls)
        self.timer = QTimer(self)
        self.timer.setInterval(125)
        self.timer.timeout.connect(self._tick)
        self._path = None

    def load(self, path):
        self.cleanup()
        self._path = str(path)
        suffix = Path(path).suffix.lower()
        if suffix == ".gif":
            self._pixmap = QPixmap(str(path))
            self.view.setPixmap(self._pixmap.scaled(self.view.size(),
                                                    Qt.AspectRatioMode.KeepAspectRatio,
                                                    Qt.TransformationMode.SmoothTransformation))
            self.scrub.setMaximum(1)
            return
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.view.setText("FFmpeg is needed to preview this clip")
            return
        self._dir = Path(tempfile.mkdtemp(prefix="frame-atelier-preview-"))
        try:
            subprocess.run(
                [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path),
                 "-vf", "fps=8,scale=440:-2", "-y", str(self._dir / "f_%04d.png")],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        except (OSError, subprocess.SubprocessError) as exc:
            sys.stderr.write(f"Frame Atelier: clip preview failed: {exc}\n")
        self._frames = [QPixmap(str(item)) for item in sorted(self._dir.glob("f_*.png"))]
        if not self._frames:
            self.view.setText("Could not decode this clip")
            return
        self.scrub.setMaximum(len(self._frames) - 1)
        self._show(0)

    def _show(self, index):
        if not self._frames:
            return
        self._index = max(0, min(len(self._frames) - 1, int(index)))
        self.view.setPixmap(self._frames[self._index].scaled(
            self.view.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))

    def toggle(self):
        if not self._frames:
            return
        if self.timer.isActive():
            self.timer.stop()
            self.play.setText("Play")
        else:
            self.timer.start()
            self.play.setText("Pause")

    def _tick(self):
        if not self._frames:
            return
        self._index = (self._index + 1) % len(self._frames)
        self.scrub.blockSignals(True)
        self.scrub.setValue(self._index)
        self.scrub.blockSignals(False)
        self._show(self._index)

    def cleanup(self):
        self.timer.stop()
        self.play.setText("Play")
        self._frames = []
        if self._dir is not None:
            shutil.rmtree(self._dir, ignore_errors=True)
            self._dir = None

    def closeEvent(self, event):
        self.cleanup()
        super().closeEvent(event)


class QSliderCompat(QWidget):
    """Thin QSlider wrapper so imports stay explicit in this module."""

    valueChanged = Signal(int)

    def __init__(self):
        super().__init__()
        from PySide6.QtWidgets import QSlider
        self._slider = QSlider(Qt.Orientation.Horizontal)
        self._slider.valueChanged.connect(self.valueChanged.emit)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._slider)

    def setMaximum(self, value):
        self._slider.setMaximum(int(value))

    def setValue(self, value):
        self._slider.setValue(int(value))

    def value(self):
        return self._slider.value()

    def blockSignals(self, value):
        self._slider.blockSignals(value)
        return super().blockSignals(value)


class _TestBridge(QObject):
    done = Signal(bool, str, object)
    models = Signal(object, str)


def _prompt_edit():
    edit = QPlainTextEdit()
    edit.setPlaceholderText("Describe the shot…")
    edit.setMaximumHeight(72)
    return edit


class GenPanel(QFrame):
    insertRequested = Signal(list, dict)
    replaceRequested = Signal(list, dict)
    statusMessage = Signal(str)
    defaultsChanged = Signal()
    enhanceRequested = Signal(str)

    def __init__(self, queue, parent=None):
        super().__init__(parent)
        self.queue = queue
        self.canvas_provider = None
        self.layer_provider = None
        self.pre_generate = None
        self._project = None
        self._selected_job = None
        self._loaded_video = None
        self._i2v_source = None
        self._closed = False
        self._models_busy = False
        self._models_loaded = False
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="fa-gen-test")
        self._test_bridge = _TestBridge(self)
        self._test_bridge.done.connect(self._test_done)
        self._test_bridge.models.connect(self._models_done)
        self.setObjectName("panel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        layout.addWidget(self.tabs, 1)
        self.tabs.addTab(self._scroll_page(self._image_tab()), "Image")
        self.tabs.addTab(self._scroll_page(self._video_tab()), "Video")
        self.tabs.addTab(self._scroll_page(self._queue_tab()), "Queue")
        self.tabs.addTab(self._scroll_page(self._settings_tab()), "Backend")
        self.generate_button = QPushButton("Generate")
        self.generate_button.setObjectName("primary")
        self.generate_button.clicked.connect(self.generate)
        self.insert_button = QPushButton("Insert as Layer")
        self.insert_button.clicked.connect(lambda: self._emit_result(self.insertRequested))
        self.replace_button = QPushButton("Replace Layer")
        self.replace_button.clicked.connect(lambda: self._emit_result(self.replaceRequested))
        self.free_button = QPushButton("Free VRAM")
        self.free_button.clicked.connect(self.free_vram)
        actions = QGridLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setHorizontalSpacing(6)
        actions.setVerticalSpacing(6)
        actions.addWidget(self.generate_button, 0, 0, 1, 2)
        actions.addWidget(self.insert_button, 1, 0)
        actions.addWidget(self.replace_button, 1, 1)
        actions.addWidget(self.free_button, 2, 0, 1, 2)
        layout.addLayout(actions)
        self.error_banner = QLabel("")
        self.error_banner.setObjectName("error")
        self.error_banner.setWordWrap(True)
        self.error_banner.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self.error_banner.hide()
        layout.addWidget(self.error_banner)
        self.status = QLabel("ComfyUI is optional; generation is local-first.")
        self.status.setWordWrap(True)
        self.status.setObjectName("scene")
        layout.addWidget(self.status)
        self.timer = QTimer(self)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self.refresh_jobs)
        self.timer.start()

    # -- tabs -----------------------------------------------------------

    def _image_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        primary = QFormLayout()
        primary.setContentsMargins(0, 0, 0, 0)
        primary.setVerticalSpacing(6)
        primary.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.image_mode = QComboBox()
        self.image_mode.addItems(["Text to Image (T2I)", "Image to Image (I2I)"])
        primary.addRow("Mode", self.image_mode)
        self.image_prompt = _prompt_edit()
        primary.addRow("Prompt", self.image_prompt)
        self.image_enhance = QPushButton("Enhance with LM Studio")
        self.image_enhance.clicked.connect(lambda: self.enhanceRequested.emit("t2i"))
        primary.addRow(self.image_enhance)
        layout.addLayout(primary)

        self.image_advanced_toggle = self._advanced_toggle("Advanced · negative, model, sampling, canvas")
        layout.addWidget(self.image_advanced_toggle)
        self.image_advanced = QWidget()
        advanced = QVBoxLayout(self.image_advanced)
        advanced.setContentsMargins(0, 0, 0, 0)
        advanced.setSpacing(7)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(6)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.image_negative = _prompt_edit()
        form.addRow("Negative", self.image_negative)
        self.image_model = self._model_combo("Optional model override")
        form.addRow("Model", self.image_model)
        advanced.addLayout(form)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        self.image_seed = QSpinBox()
        self.image_seed.setRange(-1, 2 ** 31 - 1)
        self.image_seed.setSpecialValueText("Random")
        self.image_seed.setValue(-1)
        self.image_steps = QSpinBox()
        self.image_steps.setRange(1, 150)
        self.image_steps.setValue(20)
        self.image_cfg = QDoubleSpinBox()
        self.image_cfg.setRange(0, 30)
        self.image_cfg.setValue(7)
        self.image_width = QSpinBox()
        self.image_width.setRange(64, 4096)
        self.image_width.setValue(1024)
        self.image_height = QSpinBox()
        self.image_height.setRange(64, 4096)
        self.image_height.setValue(1024)
        self.image_batch = QSpinBox()
        self.image_batch.setRange(1, 8)
        for row, (left, right) in enumerate((
                (("Seed", self.image_seed), ("Steps", self.image_steps)),
                (("CFG", self.image_cfg), ("Batch", self.image_batch)),
                (("Width", self.image_width), ("Height", self.image_height)))):
            for column, (text, field) in enumerate((left, right)):
                grid.addWidget(QLabel(text), row, column * 2)
                grid.addWidget(field, row, column * 2 + 1)
        advanced.addLayout(grid)

        self.image_match = QCheckBox("Match Canvas")
        self.image_init = QComboBox()
        self.image_init.addItems(["Rendered canvas", "Selected layer"])
        match_row = QHBoxLayout()
        match_row.addWidget(self.image_match)
        match_row.addWidget(self.image_init, 1)
        advanced.addLayout(match_row)
        self.image_advanced.hide()
        self.image_advanced_toggle.toggled.connect(self.image_advanced.setVisible)
        layout.addWidget(self.image_advanced)
        layout.addStretch(1)
        return page

    def _apply_video_aspect(self, *_):
        width, height = target_size(self.video_aspect.currentData() or "16:9")
        self.video_width.setValue(int(width))
        self.video_height.setValue(int(height))

    def set_i2v_source(self, path, title=""):
        """Use an imported repository image as the I2V source."""
        self._i2v_source = str(path)
        label = str(title or "").strip() or Path(self._i2v_source).name
        self.video_source_title.setText(label)
        pixmap = QPixmap(self._i2v_source)
        if pixmap.isNull():
            self.video_source_preview.clear()
            self.video_source_preview.setText("No imported image")
        else:
            self.video_source_preview.setText("")
            self.video_source_preview.setPixmap(pixmap.scaled(
                160, 90, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
        index = self.video_source.findData("imported")
        if index >= 0:
            self.video_source.setCurrentIndex(index)
        self.tabs.setCurrentIndex(1)
        self.video_mode.setCurrentIndex(1)
        self.status.setText("I2V source ready. Set the prompt and generate.")

    def clear_i2v_source(self):
        self._i2v_source = None
        self.video_source_preview.clear()
        self.video_source_preview.setText("No imported image")
        self.video_source_title.setText("")
        index = self.video_source.findData("canvas")
        if index >= 0:
            self.video_source.setCurrentIndex(index)

    def _video_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        primary = QFormLayout()
        primary.setContentsMargins(0, 0, 0, 0)
        primary.setVerticalSpacing(6)
        primary.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.video_mode = QComboBox()
        self.video_mode.addItems(["Text to Video (T2V)", "Canvas to Video (I2V)"])
        primary.addRow("Mode", self.video_mode)
        self.video_prompt = _prompt_edit()
        primary.addRow("Prompt", self.video_prompt)
        self.video_enhance = QPushButton("Enhance with LM Studio")
        self.video_enhance.clicked.connect(lambda: self.enhanceRequested.emit("t2v"))
        primary.addRow(self.video_enhance)
        layout.addLayout(primary)

        self.video_advanced_toggle = self._advanced_toggle("Advanced · negative, model, clip, canvas")
        layout.addWidget(self.video_advanced_toggle)
        self.video_advanced = QWidget()
        advanced = QVBoxLayout(self.video_advanced)
        advanced.setContentsMargins(0, 0, 0, 0)
        advanced.setSpacing(7)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(6)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.video_negative = _prompt_edit()
        form.addRow("Negative", self.video_negative)
        self.video_model = self._model_combo("Optional model override")
        form.addRow("Model", self.video_model)
        advanced.addLayout(form)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        self.video_frames = QSpinBox()
        self.video_frames.setRange(1, 600)
        self.video_frames.setValue(24)
        self.video_fps = QSpinBox()
        self.video_fps.setRange(1, 60)
        self.video_fps.setValue(8)
        self.video_motion = QDoubleSpinBox()
        self.video_motion.setRange(0, 4)
        self.video_motion.setValue(1)
        self.video_duration = QDoubleSpinBox()
        self.video_duration.setRange(0, 60)
        self.video_duration.setValue(3)
        self.video_seed = QSpinBox()
        self.video_seed.setRange(-1, 2 ** 31 - 1)
        self.video_seed.setSpecialValueText("Random")
        self.video_seed.setValue(-1)
        self.video_width = QSpinBox()
        self.video_width.setRange(64, 4096)
        self.video_width.setValue(768)
        self.video_height = QSpinBox()
        self.video_height.setRange(64, 4096)
        self.video_height.setValue(512)
        grid_items = [
            (("Frames", self.video_frames), ("FPS", self.video_fps)),
            (("Motion", self.video_motion), ("Seed", self.video_seed)),
            (("Width", self.video_width), ("Height", self.video_height)),
            (("Duration", self.video_duration), None),
        ]
        for row, pair in enumerate(grid_items):
            for column, item in enumerate(pair):
                if item is None:
                    continue
                text, field = item
                grid.addWidget(QLabel(text), row, column * 2)
                grid.addWidget(field, row, column * 2 + 1)
        advanced.addLayout(grid)

        advanced.addWidget(QLabel("I2V source"))
        source_row = QHBoxLayout()
        source_row.setSpacing(7)
        self.video_source_preview = QLabel("No imported image")
        self.video_source_preview.setMinimumSize(160, 90)
        self.video_source_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.video_source_preview.setObjectName("viewport")
        source_row.addWidget(self.video_source_preview)
        source_side = QVBoxLayout()
        source_side.setSpacing(5)
        self.video_source_title = QLabel("")
        self.video_source_title.setWordWrap(True)
        self.video_source_title.setObjectName("scene")
        source_side.addWidget(self.video_source_title)
        self.clear_source_button = QPushButton("Clear")
        self.clear_source_button.clicked.connect(self.clear_i2v_source)
        source_side.addWidget(self.clear_source_button)
        source_side.addStretch(1)
        source_row.addLayout(source_side, 1)
        advanced.addLayout(source_row)

        self.video_source = QComboBox()
        self.video_source.addItem("Rendered canvas", "canvas")
        self.video_source.addItem("Selected layer", "layer")
        self.video_source.addItem("Imported image", "imported")
        self.video_fit = QComboBox()
        self.video_fit.addItem("Crop to fill", "cover")
        self.video_fit.addItem("Letterbox", "contain")
        self.video_aspect = QComboBox()
        self.video_aspect.addItem("16:9", "16:9")
        self.video_aspect.addItem("9:16", "9:16")
        self.video_aspect.addItem("1:1", "1:1")
        self.video_aspect.currentIndexChanged.connect(self._apply_video_aspect)
        source_form = QFormLayout()
        source_form.setContentsMargins(0, 0, 0, 0)
        source_form.setVerticalSpacing(6)
        source_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        source_form.addRow("Source", self.video_source)
        source_form.addRow("Fit", self.video_fit)
        source_form.addRow("Aspect", self.video_aspect)
        advanced.addLayout(source_form)

        self.video_match = QCheckBox("Match Canvas")
        advanced.addWidget(self.video_match)
        self._apply_video_aspect()
        self.video_advanced.hide()
        self.video_advanced_toggle.toggled.connect(self.video_advanced.setVisible)
        layout.addWidget(self.video_advanced)
        layout.addStretch(1)
        return page

    @staticmethod
    def _scroll_page(page):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(page)
        return scroll

    @staticmethod
    def _advanced_toggle(text):
        toggle = QToolButton()
        toggle.setText(text)
        toggle.setCheckable(True)
        toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        toggle.setArrowType(Qt.ArrowType.RightArrow)
        toggle.toggled.connect(lambda checked: toggle.setArrowType(
            Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow))
        return toggle

    def _queue_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        self.jobs_list = QListWidget()
        self.jobs_list.currentItemChanged.connect(self._select_job)
        layout.addWidget(self.jobs_list, 1)
        self.job_status = QLabel("No jobs yet")
        self.job_status.setWordWrap(True)
        layout.addWidget(self.job_status)
        self.job_preview = QLabel("Preview")
        self.job_preview.setMinimumSize(220, 124)
        self.job_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.job_preview.setObjectName("viewport")
        layout.addWidget(self.job_preview)
        self.video_preview = VideoPreview()
        layout.addWidget(self.video_preview)
        buttons = QHBoxLayout()
        self.cancel_job = QPushButton("Cancel job")
        self.cancel_job.clicked.connect(self._cancel_job)
        self.cancel_all = QPushButton("Cancel all")
        self.cancel_all.clicked.connect(self.queue.cancel_all)
        buttons.addWidget(self.cancel_job)
        buttons.addWidget(self.cancel_all)
        layout.addLayout(buttons)
        return page

    def _settings_tab(self):
        page = QWidget()
        form = QFormLayout(page)
        self.backend = QComboBox()
        self.backend.addItems(["ComfyUI", "diffusers (local)", "HTTP API"])
        form.addRow("Backend", self.backend)
        self.host = QLineEdit("127.0.0.1")
        form.addRow("Host", self.host)
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(8188)
        form.addRow("Port", self.port)
        self.http_url = QLineEdit()
        self.http_url.setPlaceholderText("http://127.0.0.1:8080")
        form.addRow("HTTP URL", self.http_url)
        self.workflow = QLineEdit()
        self.workflow.setPlaceholderText("Blank uses fa/gen/workflows/<mode>.json")
        form.addRow("Workflow", self.workflow)
        self.model = self._model_combo("Auto: first installed checkpoint")
        form.addRow("Model", self.model)
        self.test_button = QPushButton("Test Connection")
        self.test_button.clicked.connect(self.test_connection)
        form.addRow(self.test_button)
        self.model_button = QPushButton("Refresh checkpoints")
        self.model_button.clicked.connect(self.refresh_models)
        form.addRow(self.model_button)
        self.model_status = QLabel("The checkpoint list is read from ComfyUI.")
        self.model_status.setWordWrap(True)
        form.addRow(self.model_status)
        self.backend_status = QLabel("")
        self.backend_status.setWordWrap(True)
        form.addRow(self.backend_status)
        return page

    @staticmethod
    def _model_combo(placeholder):
        combo = QComboBox()
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        line = combo.lineEdit()
        if line is not None:
            line.setPlaceholderText(placeholder)
        return combo

    # -- settings -------------------------------------------------------

    def settings(self) -> GenSettings:
        names = {"ComfyUI": "comfyui", "diffusers (local)": "diffusers", "HTTP API": "http"}
        return GenSettings(
            backend=names.get(self.backend.currentText(), "comfyui"),
            host=self.host.text().strip() or "127.0.0.1",
            port=int(self.port.value()),
            workflow=self.workflow.text().strip(),
            http_url=self.http_url.text().strip(),
            model=self.model.currentText().strip(),
        )

    def apply_project_defaults(self, project):
        self._project = project
        defaults = project.get("generation_defaults") or {}
        if not isinstance(defaults, dict):
            return
        settings = GenSettings.from_dict(defaults)
        reverse = {"comfyui": "ComfyUI", "diffusers": "diffusers (local)", "http": "HTTP API"}
        self.backend.setCurrentText(reverse.get(settings.backend, "ComfyUI"))
        self.host.setText(settings.host or "127.0.0.1")
        self.port.setValue(int(settings.port or 8188))
        self.http_url.setText(settings.http_url or "")
        self.workflow.setText(settings.workflow or "")
        self.model.setCurrentText(settings.model or "")

    def collect_defaults(self):
        return self.settings().to_dict()

    # -- generation -----------------------------------------------------

    def _mode(self):
        if self.tabs.currentIndex() == 0:
            return "i2i" if self.image_mode.currentIndex() == 1 else "t2i"
        if self.tabs.currentIndex() == 1:
            return "i2v" if self.video_mode.currentIndex() == 1 else "t2v"
        return "t2i"

    def current_prompt(self, mode: str | None = None) -> str:
        mode = mode or self._mode()
        widget = self.video_prompt if mode in ("t2v", "i2v") else self.image_prompt
        return widget.toPlainText().strip()

    def apply_enhanced_prompt(self, mode: str, positive: str, negative: str):
        video = mode in ("t2v", "i2v")
        (self.video_prompt if video else self.image_prompt).setPlainText(positive or "")
        (self.video_negative if video else self.image_negative).setPlainText(negative or "")
        self.status.setText("Enhanced prompt applied from LM Studio.")

    def send_to_mode(self, mode: str):
        if mode == "i2i":
            self.tabs.setCurrentIndex(0)
            self.image_mode.setCurrentIndex(1)
            self.image_init.setCurrentIndex(1)
            self.status.setText("Selected asset is ready for Img2Img.")
        elif mode == "i2v":
            self.tabs.setCurrentIndex(1)
            self.video_mode.setCurrentIndex(1)
            self.status.setText("Selected asset is ready for I2V.")

    def _canvas(self, layer_only=False):
        provider = self.layer_provider if layer_only else self.canvas_provider
        if provider is None:
            return None
        try:
            return provider()
        except Exception as exc:
            self._show_error(f"Could not read the source image: {exc}")
            return None

    def generate(self):
        self._clear_error()
        mode = self._mode()
        settings = self.settings()
        video = mode in ("t2v", "i2v")
        request = GenRequest(
            mode=mode,
            prompt=(self.video_prompt if video else self.image_prompt).toPlainText().strip(),
            negative_prompt=(self.video_negative if video else self.image_negative).toPlainText().strip(),
            model=((self.video_model if video else self.image_model).currentText().strip()
                   or self.model.currentText().strip()),
            seed=int(self.video_seed.value()) if video else int(self.image_seed.value()),
            steps=int(self.image_steps.value()),
            cfg=float(self.image_cfg.value()),
            width=int(self.video_width.value()) if video else int(self.image_width.value()),
            height=int(self.video_height.value()) if video else int(self.image_height.value()),
            batch=1 if video else int(self.image_batch.value()),
            frames=int(self.video_frames.value()),
            fps=int(self.video_fps.value()),
            motion_strength=float(self.video_motion.value()),
            duration=float(self.video_duration.value()) if video else None,
        )
        if not request.prompt:
            self.status.setText("Add a prompt before generating.")
            return
        match = self.video_match.isChecked() if video else self.image_match.isChecked()
        if video and not match:
            aspect = self.video_aspect.currentData()
            if aspect:
                request.width, request.height = target_size(aspect)
        if match:
            canvas = self._canvas()
            if canvas:
                _, width, height = canvas
                request.width, request.height = int(width), int(height)
        if mode == "i2i":
            canvas = self._canvas(layer_only=self.image_init.currentIndex() == 1)
            if not canvas:
                self.status.setText("Select a layer or render the canvas before img2img.")
                return
            data, width, height = canvas
            request.init_image = data
            if match:
                request.width, request.height = int(width), int(height)
        elif mode == "i2v":
            kind = self.video_source.currentData() or "canvas"
            data = None
            if kind == "imported":
                path = Path(self._i2v_source) if self._i2v_source else None
                if path is None or not path.is_file():
                    self.status.setText(
                        "Import an image or select a layer/canvas before I2V.")
                    return
                try:
                    data = path.read_bytes()
                except OSError as exc:
                    self.status.setText(f"Could not read the I2V source: {exc}")
                    return
            else:
                canvas = self._canvas(layer_only=kind == "layer")
                if not canvas:
                    self.status.setText(
                        "Import an image or select a layer/canvas before I2V.")
                    return
                data, width, height = canvas
                if match:
                    request.width, request.height = int(width), int(height)
            try:
                request.init_image = prepare_i2v_image(
                    data, request.width, request.height,
                    self.video_fit.currentData() or "cover")
            except ValueError as exc:
                self.status.setText(str(exc))
                return
        if callable(self.pre_generate):
            try:
                self.pre_generate(mode)
            except Exception as exc:
                # The VRAM handoff is optional; the job can still run.
                self._show_error(f"Pre-generation handoff failed: {exc}")
        try:
            job = self.queue.submit(request, settings)
        except Exception as exc:
            self._show_error(f"Could not queue the {mode.upper()} job: {exc}")
            return
        self._selected_job = job.id
        self.tabs.setCurrentIndex(2)
        self.status.setText(f"Queued {mode.upper()} job")
        self.refresh_jobs()

    def _emit_result(self, signal):
        job = self.queue.get(self._selected_job) if self._selected_job else None
        if job is None or not job.results:
            self.status.setText("Select a finished job with an output first.")
            return
        signal.emit(list(job.results), dict(getattr(job, "metadata", {}) or {}))

    def _cancel_job(self):
        if self._selected_job:
            self.queue.cancel(self._selected_job)

    def free_vram(self):
        self.status.setText("Releasing VRAM…")
        try:
            self.queue.free_vram()
            self.status.setText("VRAM cleanup requested.")
        except Exception as exc:
            self.status.setText(f"VRAM cleanup failed: {exc}")

    def test_connection(self):
        """Probe the backend off the UI thread; ComfyUI may be offline."""
        if self._closed or not self.test_button.isEnabled():
            return
        settings = self.settings()
        self.test_button.setEnabled(False)
        self.backend_status.setText("Testing…")

        def probe():
            try:
                backend = make_backend(settings)
                ok, message = backend.test_connection()
                names = backend.list_checkpoints() if ok else []
                return bool(ok), str(message), list(names or [])
            except Exception as exc:
                return False, str(exc), []

        future = self._executor.submit(probe)
        future.add_done_callback(self._test_ready)

    def _test_ready(self, future):
        if self._closed:
            return
        try:
            ok, message, names = future.result()
        except Exception as exc:
            ok, message, names = False, str(exc), []
        self._test_bridge.done.emit(bool(ok), str(message), list(names or []))

    def _test_done(self, ok, message, names=()):
        if self._closed:
            return
        self.test_button.setEnabled(True)
        self.backend_status.setText(("Connected: " if ok else "Not connected: ") + message)
        self._models_busy = False
        self.set_checkpoints(names)
        if names:
            self.model_status.setText(f"{len(names)} checkpoint(s) available.")

    def refresh_models(self):
        """Read the checkpoint list from ComfyUI off the UI thread."""
        if self._closed or self._models_busy:
            return
        if self.backend.currentText() != "ComfyUI":
            self.model_status.setText("Only ComfyUI reports a checkpoint list.")
            return
        settings = self.settings()
        self._models_busy = True
        self._models_loaded = True
        self.model_button.setEnabled(False)
        self.model_status.setText("Reading ComfyUI checkpoints…")

        def probe():
            try:
                return list(make_backend(settings).list_checkpoints() or []), ""
            except Exception as exc:
                return [], str(exc)

        future = self._executor.submit(probe)
        future.add_done_callback(self._models_ready)

    def _models_ready(self, future):
        if self._closed:
            return
        try:
            names, error = future.result()
        except Exception as exc:
            names, error = [], str(exc)
        self._test_bridge.models.emit(list(names or []), str(error or ""))

    def _models_done(self, names, error=""):
        if self._closed:
            return
        self._models_busy = False
        self.model_button.setEnabled(True)
        names = [str(name) for name in (names or []) if str(name).strip()]
        if names:
            self.set_checkpoints(names)
            self.model_status.setText(f"{len(names)} checkpoint(s) available.")
        else:
            self.model_status.setText(
                error or "No checkpoints installed in ComfyUI/models/checkpoints")

    def set_checkpoints(self, names):
        """Fill every model picker, keeping the user's current choice."""
        names = [str(name).strip() for name in (names or []) if str(name).strip()]
        if not names:
            return
        for combo in (self.image_model, self.video_model, self.model):
            current = combo.currentText().strip()
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(names)
            if current:
                combo.setCurrentText(current)
            else:
                combo.setCurrentIndex(0)
            combo.blockSignals(False)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._models_loaded:
            QTimer.singleShot(0, self.refresh_models)

    # -- queue polling --------------------------------------------------

    def refresh_jobs(self):
        jobs = self.queue.jobs()
        current = self._selected_job or (self.jobs_list.currentItem().data(Qt.ItemDataRole.UserRole)
                                         if self.jobs_list.currentItem() else None)
        self.jobs_list.blockSignals(True)
        self.jobs_list.clear()
        for job in jobs:
            item = QListWidgetItem(
                f"{job.request.mode.upper()} · {job.status} · {int(job.progress * 100)}% · {job.message}")
            item.setData(Qt.ItemDataRole.UserRole, job.id)
            self.jobs_list.addItem(item)
            if job.id == current:
                self.jobs_list.setCurrentItem(item)
        self.jobs_list.blockSignals(False)
        active = [job for job in jobs if job.active]
        if active:
            job = active[0]
            self.status.setText(f"{job.request.mode.upper()} {int(job.progress * 100)}% · {job.message}")
        job = self.queue.get(current) if current else None
        if job is not None:
            self._show_job(job)

    def _select_job(self, *_):
        item = self.jobs_list.currentItem()
        self._selected_job = item.data(Qt.ItemDataRole.UserRole) if item else None
        if self._selected_job:
            job = self.queue.get(self._selected_job)
            if job is not None:
                self._show_job(job)

    def shutdown(self):
        if self._closed:
            return
        self._closed = True
        self.timer.stop()
        try:
            self.video_preview.cleanup()
        except Exception as exc:
            sys.stderr.write(f"Frame Atelier: preview cleanup failed: {exc}\n")
        self._executor.shutdown(wait=False, cancel_futures=True)

    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)

    def _show_error(self, text):
        self.error_banner.setText(str(text or ""))
        self.error_banner.setVisible(bool(str(text or "").strip()))

    def _clear_error(self):
        self.error_banner.clear()
        self.error_banner.hide()

    def _show_job(self, job):
        if job.status == "failed" and job.error:
            self._show_error(job.error)
        elif job.status != "failed":
            self._clear_error()
        self.job_status.setText(
            f"{job.request.mode.upper()} · {job.status} · {int(job.progress * 100)}% · {job.message}"
            + (f"\n{job.error}" if job.error else ""))
        preview = job.preview or (job.results[0] if job.results else None)
        if preview and Path(preview).is_file() and Path(preview).suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
            pixmap = QPixmap(str(preview))
            if not pixmap.isNull():
                self.job_preview.setPixmap(pixmap.scaled(
                    self.job_preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation))
        video = next((path for path in job.results
                      if Path(path).suffix.lower() in (".mp4", ".webm", ".gif")), None)
        if video and video != self._loaded_video:
            self._loaded_video = video
            self.video_preview.load(video)
