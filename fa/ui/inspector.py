"""Layer inspector: transforms, blend mode, effects and generation metadata."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout)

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
        self._updating = False
        self._layer = None
        outer = QVBoxLayout(self)
        outer.addWidget(QLabel("LAYER INSPECTOR"))
        self.body = QFrame()
        form = QFormLayout(self.body)
        self.name = QLineEdit()
        self.name.setMaxLength(100)
        self.name.editingFinished.connect(self._emit)
        form.addRow("Name", self.name)
        self.txt = QLineEdit()
        self.txt.setMaxLength(180)
        self.txt.editingFinished.connect(self._emit)
        form.addRow("Title", self.txt)
        self.copy_button = QPushButton("Generate Copy with LM Studio")
        self.copy_button.setToolTip("Ask LM Studio for a title or tagline for this text layer.")
        self.copy_button.clicked.connect(self._request_copy)
        form.addRow("", self.copy_button)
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
            form.addRow(label, spin)
        self.blend = QComboBox()
        self.blend.addItems(list(BLEND_MODES))
        self.blend.currentIndexChanged.connect(self._emit)
        form.addRow("Blend", self.blend)
        self.video_fps = ScrubSpinBox(1, 240, 1, 24.0, decimals=2)
        self.video_fps.valueChanged.connect(self._emit)
        form.addRow("Clip FPS", self.video_fps)
        self.video_loop = QComboBox()
        self.video_loop.addItems(["loop", "pingpong", "once"])
        self.video_loop.currentIndexChanged.connect(self._emit)
        form.addRow("Clip loop", self.video_loop)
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
        form.addRow("Trim", trim_row)
        self.lock = QCheckBox("Lock layer")
        self.lock.toggled.connect(self._lock_changed)
        self.solo = QCheckBox("Solo view")
        self.solo.toggled.connect(self._solo_changed)
        flags = QHBoxLayout()
        flags.addWidget(self.lock)
        flags.addWidget(self.solo)
        form.addRow(flags)
        outer.addWidget(self.body)
        outer.addWidget(QLabel("EFFECTS"))
        effects = QFormLayout()
        self.effects = {}
        for prop, label, low, high, step, default in (
                ("blur", "Blur", 0, 64, .5, 0.0),
                ("exposure", "Exposure", -8, 8, .1, 0.0),
                ("shadow", "Drop shadow", 0, 8, .1, 0.0),
                ("glow", "Glow", 0, 8, .1, 0.0)):
            spin = ScrubSpinBox(low, high, step, default, decimals=2)
            spin.valueChanged.connect(self._emit)
            self.effects[prop] = spin
            effects.addRow(label, spin)
        self.tint = []
        tint_row = QHBoxLayout()
        for index, label in enumerate(("R", "G", "B")):
            spin = ScrubSpinBox(0, 4, .05, 1.0, decimals=2)
            spin.valueChanged.connect(self._emit)
            self.tint.append(spin)
            tint_row.addWidget(QLabel(label))
            tint_row.addWidget(spin)
        effects.addRow("Tint", tint_row)
        outer.addLayout(effects)
        self.meta_title = QLabel("GENERATION")
        self.meta = QLabel("")
        self.meta.setWordWrap(True)
        self.meta.setObjectName("scene")
        outer.addWidget(self.meta_title)
        outer.addWidget(self.meta)
        outer.addStretch(1)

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
        is_text = bool(self._layer is not None and self._layer.get("kind") == "text")
        self.copy_button.setEnabled(bool(enabled and is_text))
        for spin in self.effects.values():
            spin.setEnabled(enabled)
        for spin in self.tint:
            spin.setEnabled(enabled)
        self.blend.setEnabled(enabled)
        self.lock.setEnabled(enabled)
        self.solo.setEnabled(enabled)

    def set_layer(self, layer):
        self._layer = layer
        self._updating = True
        self.set_enabled(layer is not None)
        if layer is not None:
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
            video = layer.get("kind") == "video"
            for widget in (self.video_fps, self.video_loop, self.trim_in, self.trim_out):
                widget.setEnabled(video)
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
                lines = [f"{key}: {value}" for key, value in meta.items()
                         if value not in (None, "", []) ]
                self.meta.setText("\n".join(lines))
            else:
                self.meta.setText("Not generated")
        else:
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
