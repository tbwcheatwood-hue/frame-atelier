"""Contextual layer inspector: only the sections that apply to the layer."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from fa.contracts import BLEND_MODES, default_effects


class ScrubSpinBox(QDoubleSpinBox):
    """Numeric field that resets to its default on double click."""

    def __init__(self, low, high, step, default=0.0, decimals=3):
        super().__init__()
        self.default = float(default)
        self.setDecimals(decimals)
        self.setRange(low, high)
        self.setSingleStep(step)
        self.setKeyboardTracking(False)
        self.setValue(default)
        self.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.UpDownArrows)

    def mouseDoubleClickEvent(self, event):
        self.setValue(self.default)
        super().mouseDoubleClickEvent(event)


class Inspector(QFrame):
    changed = Signal()
    lockToggled = Signal(bool)
    soloToggled = Signal(bool)
    copyRequested = Signal(str)

    def __init__(self):
        super().__init__()
        self.setObjectName("panel")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._updating = False
        self._layer = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        self.header = QFrame()
        self.header.setObjectName("section")
        hv = QVBoxLayout(self.header)
        hv.setContentsMargins(0, 0, 0, 2)
        hv.setSpacing(4)
        hv.addWidget(QLabel("SELECTED LAYER"))
        self.name = QLineEdit()
        self.name.setMaxLength(100)
        self.name.setPlaceholderText("Layer name")
        self.name.editingFinished.connect(self._emit)
        hv.addWidget(self.name)
        flags = QHBoxLayout()
        self.lock = QCheckBox("Lock")
        self.lock.toggled.connect(self._lock_changed)
        self.solo = QCheckBox("Solo")
        self.solo.toggled.connect(self._solo_changed)
        flags.addWidget(self.lock)
        flags.addWidget(self.solo)
        flags.addStretch(1)
        hv.addLayout(flags)
        outer.addWidget(self.header)

        self.body = QWidget()
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(8)

        self.content_section, content_form = self._section(body, "TEXT")
        self.txt = QLineEdit()
        self.txt.setMaxLength(180)
        self.txt.setPlaceholderText("Title or lower-third text")
        self.txt.editingFinished.connect(self._emit)
        content_form.addRow(self.txt)
        self.copy_button = QPushButton("Generate Copy")
        self.copy_button.setToolTip("Ask LM Studio for a title or tagline for this text layer.")
        self.copy_button.clicked.connect(self._request_copy)
        content_form.addRow(self.copy_button)

        self.transform_section, transform_form = self._section(body, "TRANSFORM")
        self.spins = {}
        for prop, label, low, high, step, default in (
                ("opacity", "Opacity", 0, 1, .05, 1.0),
                ("depth", "Depth", -2, 2, .05, 0.0),
                ("x", "X offset", -4, 4, .02, 0.0),
                ("y", "Y offset", -4, 4, .02, 0.0),
                ("scale", "Scale", .05, 10, .05, 1.0),
                ("rotation", "Rotation", -180, 180, 1.0, 0.0)):
            spin = ScrubSpinBox(low, high, step, default)
            spin.valueChanged.connect(self._emit)
            self.spins[prop] = spin
            transform_form.addRow(label, spin)

        self.look_section, look_form = self._section(body, "LOOK")
        self.blend = QComboBox()
        self.blend.addItems(list(BLEND_MODES))
        self.blend.currentIndexChanged.connect(self._emit)
        look_form.addRow("Blend", self.blend)
        self.effects = {}
        for prop, label, low, high, step, default in (
                ("blur", "Blur", 0, 64, .5, 0.0),
                ("exposure", "Exposure", -8, 8, .1, 0.0),
                ("shadow", "Drop shadow", 0, 8, .1, 0.0),
                ("glow", "Glow", 0, 8, .1, 0.0)):
            spin = ScrubSpinBox(low, high, step, default, decimals=2)
            spin.valueChanged.connect(self._emit)
            self.effects[prop] = spin
            look_form.addRow(label, spin)
        self.tint = []
        tint_row = QHBoxLayout()
        for label in ("R", "G", "B"):
            spin = ScrubSpinBox(0, 4, .05, 1.0, decimals=2)
            spin.valueChanged.connect(self._emit)
            self.tint.append(spin)
            tint_row.addWidget(QLabel(label))
            tint_row.addWidget(spin)
        look_form.addRow("Tint", tint_row)

        self.clip_section, clip_form = self._section(body, "CLIP")
        self.video_fps = ScrubSpinBox(1, 240, 1, 24.0, decimals=2)
        self.video_fps.valueChanged.connect(self._emit)
        clip_form.addRow("FPS", self.video_fps)
        self.video_loop = QComboBox()
        self.video_loop.addItems(["loop", "pingpong", "once"])
        self.video_loop.currentIndexChanged.connect(self._emit)
        clip_form.addRow("Loop", self.video_loop)
        trim_row = QHBoxLayout()
        self.trim_in = ScrubSpinBox(0, 3600, .1, 0.0, decimals=2)
        self.trim_in.valueChanged.connect(self._emit)
        self.trim_out = ScrubSpinBox(0, 3600, .1, 0.0, decimals=2)
        self.trim_out.setSpecialValueText("Full clip")
        self.trim_out.valueChanged.connect(self._emit)
        trim_row.addWidget(QLabel("In"))
        trim_row.addWidget(self.trim_in)
        trim_row.addWidget(QLabel("Out"))
        trim_row.addWidget(self.trim_out)
        clip_form.addRow("Trim", trim_row)

        self.meta_section, meta_form = self._section(body, "GENERATION")
        self.meta = QLabel("Not generated")
        self.meta.setWordWrap(True)
        self.meta.setObjectName("scene")
        meta_form.addRow(self.meta)

        outer.addWidget(self.body)
        self.empty = QLabel("Select a layer to edit its controls.")
        self.empty.setObjectName("scene")
        self.empty.setWordWrap(True)
        outer.addWidget(self.empty)
        outer.addStretch(1)
        self.set_layer(None)

    @staticmethod
    def _section(parent_layout, title):
        frame = QFrame()
        frame.setObjectName("section")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(0, 4, 0, 2)
        layout.setSpacing(5)
        heading = QLabel(title)
        heading.setObjectName("sectiontitle")
        layout.addWidget(heading)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(6)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        layout.addLayout(form)
        parent_layout.addWidget(frame)
        return frame, form

    def _emit(self, *_):
        if not self._updating:
            self.changed.emit()

    def _lock_changed(self, value):
        if not self._updating:
            self.lockToggled.emit(value)

    def _solo_changed(self, value):
        if not self._updating:
            self.soloToggled.emit(value)

    def _request_copy(self):
        brief = (self.txt.text().strip() or self.name.text().strip()
                 or "A cinematic title")
        self.copyRequested.emit(brief)

    def apply_generated_copy(self, text: str):
        if not text:
            return
        self.txt.setText(str(text))
        self._emit()

    def set_enabled(self, enabled):
        self.body.setEnabled(enabled)
        self.lock.setEnabled(enabled)
        self.solo.setEnabled(enabled)

    def _show_sections(self, kind):
        text = kind == "text"
        video = kind == "video"
        group = kind == "group"
        self.content_section.setVisible(text)
        self.transform_section.setVisible(not group)
        self.look_section.setVisible(not group)
        self.clip_section.setVisible(video)
        meta = bool(self._layer and isinstance(self._layer.get("generation_metadata"), dict)
                    and self._layer.get("generation_metadata"))
        self.meta_section.setVisible(bool(meta) and not group)

    def set_layer(self, layer):
        self._layer = layer
        self._updating = True
        self.set_enabled(layer is not None)
        if layer is not None:
            self.header.show()
            self.empty.hide()
            self.body.show()
            self.name.setText(str(layer.get("name", "")))
            self.txt.setText(str(layer.get("text", "")))
            self.txt.setEnabled(layer.get("kind") == "text")
            self.copy_button.setEnabled(layer.get("kind") == "text")
            for key, spin in self.spins.items():
                spin.setValue(float(layer.get(key, spin.default)))
            self.blend.setCurrentText(str(layer.get("blend_mode", "normal")))
            self.video_fps.setValue(float(layer.get("fps", 24.0)))
            self.video_loop.setCurrentText(str(layer.get("loop_mode", "loop")))
            self.trim_in.setValue(float(layer.get("trim_in", 0.0) or 0.0))
            self.trim_out.setValue(float(layer.get("trim_out", 0.0) or 0.0)
                                   if layer.get("trim_out") is not None else 0.0)
            self.lock.setChecked(bool(layer.get("locked")))
            self.solo.setChecked(bool(layer.get("solo")))
            effects = layer.get("effects") or default_effects()
            for key, spin in self.effects.items():
                spin.setValue(float(effects.get(key, spin.default)))
            tint = effects.get("tint") or [1, 1, 1]
            for spin, value in zip(self.tint, tint):
                spin.setValue(float(value))
            meta = layer.get("generation_metadata")
            if isinstance(meta, dict) and meta:
                self.meta.setText("\n".join(
                    f"{key}: {value}" for key, value in meta.items()
                    if value not in (None, "", [])))
            else:
                self.meta.setText("Not generated")
            self._show_sections(str(layer.get("kind", "image")))
        else:
            self.header.hide()
            self.body.hide()
            self.empty.show()
            self.name.clear()
            self.txt.clear()
            self.meta.setText("")
        self._updating = False

    def values(self):
        values = {
            "name": self.name.text().strip(),
            "opacity": self.spins["opacity"].value(),
            "depth": self.spins["depth"].value(),
            "x": self.spins["x"].value(),
            "y": self.spins["y"].value(),
            "scale": self.spins["scale"].value(),
            "rotation": self.spins["rotation"].value(),
            "blend_mode": self.blend.currentText(),
            "effects": {
                "blur": self.effects["blur"].value(),
                "exposure": self.effects["exposure"].value(),
                "shadow": self.effects["shadow"].value(),
                "glow": self.effects["glow"].value(),
                "tint": [spin.value() for spin in self.tint],
            },
        }
        if self._layer is not None and self._layer.get("kind") == "text":
            values["text"] = self.txt.text()
        if self._layer is not None and self._layer.get("kind") == "video":
            values["fps"] = self.video_fps.value()
            values["loop_mode"] = self.video_loop.currentText()
            values["trim_in"] = self.trim_in.value()
            values["trim_out"] = self.trim_out.value() if self.trim_out.value() > 0 else None
        return values
