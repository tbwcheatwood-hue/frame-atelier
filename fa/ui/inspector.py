"""Contextual layer inspector: only the sections that apply to the layer."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QPushButton,
                               QSizePolicy, QVBoxLayout, QWidget)

from fa.anim import DEFAULT_EASE, PROP_LIMITS, clamp_value, track_for
from fa.contracts import BLEND_MODES, TEXT_ALIGN, TEXT_FONTS, default_effects

TRANSFORM_SPECS = (
    ("opacity", "Opacity", 0, 1, .05, 1.0),
    ("depth", "Depth", -2, 2, .05, 0.0),
    ("x", "X offset", -4, 4, .02, 0.0),
    ("y", "Y offset", -4, 4, .02, 0.0),
    ("scale", "Scale", .05, 10, .05, 1.0),
    ("rotation", "Rotation", -180, 180, 1.0, 0.0),
)
MOTION_PROPS = ("x", "y", "scale", "rotation", "opacity", "depth")
PROP_LABELS = {prop: label for prop, label, *_ in TRANSFORM_SPECS}
SHORT_LABELS = {"x": "X", "y": "Y", "scale": "Scale", "rotation": "Rot",
                "opacity": "Opacity", "depth": "Depth"}
EASE_LABELS = (("Linear", "linear"), ("Ease in", "ease_in"),
               ("Ease out", "ease_out"), ("Ease in/out", "ease_in_out"))
EASE_TEXT = {value: label for label, value in EASE_LABELS}
EASE_SHORT = {"linear": "Linear", "ease_in": "In", "ease_out": "Out",
              "ease_in_out": "In/out"}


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
    keyframesChanged = Signal(str, list)
    seekRequested = Signal(float)
    editMaskRequested = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("panel")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._updating = False
        self._layer = None
        self._time = 0.0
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
        self.text_font = QComboBox()
        for label, name in (("Serif", "serif"), ("Sans", "sans"), ("Mono", "mono")):
            self.text_font.addItem(label, name)
        self.text_font.currentIndexChanged.connect(self._emit)
        content_form.addRow("Font", self.text_font)
        self.text_size = ScrubSpinBox(.1, 8, .05, 1.0, decimals=2)
        self.text_size.valueChanged.connect(self._emit)
        content_form.addRow("Size", self.text_size)
        self.text_align = QComboBox()
        for label, name in (("Left", "left"), ("Center", "center"), ("Right", "right")):
            self.text_align.addItem(label, name)
        self.text_align.currentIndexChanged.connect(self._emit)
        content_form.addRow("Align", self.text_align)
        self.text_color = QLineEdit("#f8daa5")
        self.text_color.setMaxLength(7)
        self.text_color.setPlaceholderText("#rrggbb")
        self.text_color.editingFinished.connect(self._emit)
        content_form.addRow("Colour", self.text_color)
        self.text_outline = ScrubSpinBox(0, 24, .5, 2.0, decimals=1)
        self.text_outline.valueChanged.connect(self._emit)
        content_form.addRow("Outline", self.text_outline)

        self.transform_section, transform_form = self._section(body, "TRANSFORM")
        self.spins = {}
        self.key_buttons = {}
        for prop, label, low, high, step, default in TRANSFORM_SPECS:
            spin = ScrubSpinBox(low, high, step, default)
            spin.valueChanged.connect(self._emit)
            self.spins[prop] = spin
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(4)
            row_layout.addWidget(spin, 1)
            key_button = QPushButton("◆")
            key_button.setFixedWidth(30)
            key_button.setToolTip(f"Add or update a {label} key at the playhead.")
            key_button.setAccessibleName(f"Add {label} keyframe")
            key_button.clicked.connect(lambda _=False, p=prop: self._add_key(p))
            self.key_buttons[prop] = key_button
            row_layout.addWidget(key_button)
            transform_form.addRow(label, row)

        self.motion_section, motion_form = self._section(body, "MOTION")
        self.motion_hint = QLabel("")
        self.motion_hint.setWordWrap(True)
        self.motion_hint.setObjectName("scene")
        motion_form.addRow(self.motion_hint)
        self.motion_prop = QComboBox()
        for prop in MOTION_PROPS:
            self.motion_prop.addItem(PROP_LABELS[prop], prop)
        self.motion_prop.currentIndexChanged.connect(lambda _: self._refresh_motion())
        motion_form.addRow("Property", self.motion_prop)
        self.motion_list = QListWidget()
        self.motion_list.setMaximumHeight(104)
        self.motion_list.setUniformItemSizes(True)
        self.motion_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.motion_list.setAccessibleName("Keyframes for the selected property")
        self.motion_list.currentRowChanged.connect(self._motion_selected)
        motion_form.addRow(self.motion_list)
        self.motion_time = ScrubSpinBox(0, 600, .1, 0.0, decimals=2)
        time_row = QWidget()
        time_layout = QHBoxLayout(time_row)
        time_layout.setContentsMargins(0, 0, 0, 0)
        time_layout.setSpacing(4)
        time_layout.addWidget(self.motion_time, 1)
        self.motion_playhead = QPushButton("Now")
        self.motion_playhead.setToolTip("Copy the playhead time into the key time field.")
        self.motion_playhead.setFixedWidth(44)
        self.motion_playhead.clicked.connect(self._use_playhead)
        time_layout.addWidget(self.motion_playhead)
        motion_form.addRow("Key time", time_row)
        self.motion_value = ScrubSpinBox(-4, 4, .02, 0.0)
        motion_form.addRow("Value", self.motion_value)
        self.motion_ease = QComboBox()
        for label, value in EASE_LABELS:
            self.motion_ease.addItem(label, value)
        motion_form.addRow("Ease", self.motion_ease)
        motion_buttons = QHBoxLayout()
        motion_buttons.setSpacing(5)
        self.motion_set = QPushButton("Set key")
        self.motion_set.setToolTip("Write the time and value above as a key.")
        self.motion_set.clicked.connect(self._apply_motion_key)
        self.motion_remove = QPushButton("Remove")
        self.motion_remove.clicked.connect(self._remove_motion_key)
        self.motion_go = QPushButton("Go to")
        self.motion_go.clicked.connect(self._go_to_key)
        for widget in (self.motion_set, self.motion_remove, self.motion_go):
            motion_buttons.addWidget(widget)
        motion_form.addRow(motion_buttons)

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

        self.mask_section, mask_form = self._section(body, "MASK")
        self.mask_hint = QLabel("Feather and invert apply to the layer's alpha.")
        self.mask_hint.setWordWrap(True)
        self.mask_hint.setObjectName("scene")
        mask_form.addRow(self.mask_hint)
        self.mask_feather = ScrubSpinBox(0, 64, .5, 0.0, decimals=1)
        self.mask_feather.valueChanged.connect(self._emit)
        mask_form.addRow("Feather", self.mask_feather)
        self.mask_invert = QCheckBox("Invert mask")
        self.mask_invert.toggled.connect(self._emit)
        mask_form.addRow(self.mask_invert)
        self.mask_edit = QPushButton("Edit points…")
        self.mask_edit.clicked.connect(self.editMaskRequested.emit)
        self.mask_edit.setToolTip("Reopen the polygon with its stored points.")
        mask_form.addRow(self.mask_edit)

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
        self.motion_section.setVisible(not group)
        self.look_section.setVisible(not group)
        self.clip_section.setVisible(video)
        self.mask_section.setVisible(kind == "image")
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
            index = self.text_font.findData(str(layer.get("text_font") or "serif"))
            self.text_font.setCurrentIndex(max(0, index))
            self.text_size.setValue(float(layer.get("text_size") or 1.0))
            index = self.text_align.findData(str(layer.get("text_align") or "center"))
            self.text_align.setCurrentIndex(max(0, index))
            self.text_color.setText(str(layer.get("text_color") or "#f8daa5"))
            self.text_outline.setValue(float(layer.get("text_outline") or 0.0))
            self.mask_feather.setValue(float(layer.get("mask_feather") or 0.0))
            self.mask_invert.setChecked(bool(layer.get("mask_invert")))
            self.mask_edit.setEnabled(bool(layer.get("mask_polygon")))
            self.mask_hint.setText(
                "Feather and invert apply to the layer's alpha."
                + (" Edit points reopens the stored polygon."
                   if layer.get("mask_polygon") else ""))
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
            self._refresh_motion()
        else:
            self.header.hide()
            self.body.hide()
            self.empty.show()
            self.name.clear()
            self.txt.clear()
            self.meta.setText("")
            self._refresh_motion()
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
            values["text_font"] = self.text_font.currentData() or "serif"
            values["text_size"] = self.text_size.value()
            values["text_align"] = self.text_align.currentData() or "center"
            colour = self.text_color.text().strip().lower()
            values["text_color"] = (colour if len(colour) == 7 and colour.startswith("#")
                                    and all(ch in "0123456789abcdef" for ch in colour[1:])
                                    else "#f8daa5")
            values["text_outline"] = self.text_outline.value()
        if self._layer is not None and self._layer.get("kind") == "image":
            values["mask_feather"] = self.mask_feather.value()
            values["mask_invert"] = self.mask_invert.isChecked()
        if self._layer is not None and self._layer.get("kind") == "video":
            values["fps"] = self.video_fps.value()
            values["loop_mode"] = self.video_loop.currentText()
            values["trim_in"] = self.trim_in.value()
            values["trim_out"] = self.trim_out.value() if self.trim_out.value() > 0 else None
        return values

    # -- keyframes ------------------------------------------------------

    def set_time(self, seconds):
        """Tell the motion editor where the playhead is, in seconds."""
        try:
            self._time = max(0.0, float(seconds))
        except (TypeError, ValueError):
            self._time = 0.0
        self._update_motion_hint()

    def _update_motion_hint(self):
        count = sum(len(track_for(self._layer, prop)) for prop in MOTION_PROPS)
        if self._layer is None:
            self.motion_hint.setText("Select a layer to add keys.")
        elif count:
            plural = "key" if count == 1 else "keys"
            self.motion_hint.setText(
                f"Now {self._time:05.2f} s \u00b7 {count} {plural}. Click \u25c6 to add the "
                "current value at the playhead. Select a key to edit its time, value or ease.")
        else:
            self.motion_hint.setText(
                f"Now {self._time:05.2f} s. Click \u25c6 beside a transform to add a key.")

    def _prop_track(self, prop):
        return track_for(self._layer, prop)

    def _motion_value_range(self, prop):
        low, high = PROP_LIMITS.get(prop, (-4.0, 4.0))
        self.motion_value.setRange(low, high)
        self.motion_value.setDecimals(3 if high <= 1 else 2)
        self.motion_value.setSingleStep(max(0.001, round((high - low) / 200, 4)))

    def _motion_selected(self, row):
        if self._updating:
            return
        track = self._prop_track(self.motion_prop.currentData())
        if 0 <= row < len(track):
            self._load_motion_editor(track[row])

    def _load_motion_editor(self, entry):
        was = self._updating
        self._updating = True
        self.motion_time.setValue(float(entry["t"]))
        self.motion_value.setValue(float(entry["v"]))
        index = self.motion_ease.findData(entry.get("ease") or DEFAULT_EASE)
        self.motion_ease.setCurrentIndex(max(0, index))
        self._updating = was

    def focus_key(self, prop, index):
        """Select one key from the timeline track."""
        row = self.motion_prop.findData(prop)
        if row < 0:
            return
        if row != self.motion_prop.currentIndex():
            self.motion_prop.setCurrentIndex(row)
        self._refresh_motion()
        track = self._prop_track(prop)
        if 0 <= index < len(track):
            self.motion_list.setCurrentRow(index)
            self._load_motion_editor(track[index])

    def refresh_motion(self):
        """Rebuild the key list after the project changed."""
        self._refresh_motion()

    def _refresh_motion(self):
        was = self._updating
        self._updating = True
        prop = self.motion_prop.currentData() or "x"
        self._motion_value_range(prop)
        track = self._prop_track(prop)
        selected = self.motion_list.currentRow()
        self.motion_list.clear()
        label = SHORT_LABELS.get(prop, prop)
        for entry in track:
            item_text = (f"{entry['t']:5.2f}s  {label} {entry['v']:.2f}  "
                         f"{EASE_SHORT.get(entry.get('ease'), 'In/out')}")
            self.motion_list.addItem(item_text)
            self.motion_list.item(self.motion_list.count() - 1).setToolTip(
                f"{entry['t']:.2f} s \u00b7 {PROP_LABELS.get(prop, prop)} "
                f"{entry['v']:.3f} \u00b7 {EASE_TEXT.get(entry.get('ease'), 'Ease in/out')}")
        has_keys = bool(track)
        self.motion_list.setEnabled(has_keys)
        self.motion_set.setEnabled(self._layer is not None)
        self.motion_remove.setEnabled(has_keys)
        self.motion_go.setEnabled(has_keys)
        if has_keys:
            row = selected if 0 <= selected < len(track) else 0
            self.motion_list.setCurrentRow(row)
            self._load_motion_editor(track[row])
        else:
            self.motion_list.setCurrentRow(-1)
        self._update_motion_hint()
        self._updating = was

    def _add_key(self, prop):
        if self._layer is None:
            return
        moment = round(self._time, 3)
        value = round(clamp_value(prop, self.spins[prop].value()), 6)
        track = self._prop_track(prop)
        ease = next((entry["ease"] for entry in track
                     if abs(entry["t"] - moment) < 0.0005), DEFAULT_EASE)
        kept = [entry for entry in track if abs(entry["t"] - moment) >= 0.0005]
        kept.append({"t": moment, "v": value, "ease": ease})
        kept.sort(key=lambda entry: entry["t"])
        index = self.motion_prop.findData(prop)
        if index >= 0 and index != self.motion_prop.currentIndex():
            self.motion_prop.setCurrentIndex(index)
        self.keyframesChanged.emit(prop, kept)

    def _use_playhead(self):
        self.motion_time.setValue(round(self._time, 3))

    def _apply_motion_key(self):
        prop = self.motion_prop.currentData()
        if self._layer is None or prop not in PROP_LIMITS:
            return
        moment = round(float(self.motion_time.value()), 3)
        value = round(clamp_value(prop, self.motion_value.value()), 6)
        ease = self.motion_ease.currentData() or DEFAULT_EASE
        kept = [entry for entry in self._prop_track(prop)
                if abs(entry["t"] - moment) >= 0.0005]
        kept.append({"t": moment, "v": value, "ease": ease})
        kept.sort(key=lambda entry: entry["t"])
        self.keyframesChanged.emit(prop, kept)

    def _remove_motion_key(self):
        prop = self.motion_prop.currentData()
        track = self._prop_track(prop)
        row = self.motion_list.currentRow()
        if not 0 <= row < len(track):
            return
        self.keyframesChanged.emit(prop, track[:row] + track[row + 1:])

    def _go_to_key(self):
        track = self._prop_track(self.motion_prop.currentData())
        row = self.motion_list.currentRow()
        if 0 <= row < len(track):
            self.seekRequested.emit(float(track[row]["t"]))
