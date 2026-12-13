"""Export range and format dialog with saved per-user presets."""

from __future__ import annotations

from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout,
                               QLabel, QLineEdit, QMessageBox, QPushButton,
                               QVBoxLayout)

FORMATS = (("MP4 · H.264", "mp4", ".mp4"), ("WebM · VP9", "webm", ".webm"),
           ("GIF", "gif", ".gif"))


class ExportDialog(QDialog):
    """Pick a format and an in/out range, with saved range presets."""

    def __init__(self, duration, config, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Export shot")
        self.setModal(True)
        self._config = config
        self._duration = max(0.01, float(duration or 0.01))
        self.setMinimumWidth(320)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(9)

        form = QFormLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(6)
        self.format = QComboBox()
        for label, value, _suffix in FORMATS:
            self.format.addItem(label, value)
        form.addRow("Format", self.format)
        self.full = QCheckBox("Full project")
        self.full.setChecked(True)
        form.addRow(self.full)
        self.start = QDoubleSpinBox()
        self.start.setDecimals(2)
        self.start.setSingleStep(.1)
        self.start.setRange(0, self._duration)
        self.start.setSuffix(" s")
        self.end = QDoubleSpinBox()
        self.end.setDecimals(2)
        self.end.setSingleStep(.1)
        self.end.setRange(0.01, self._duration)
        self.end.setValue(self._duration)
        self.end.setSuffix(" s")
        form.addRow("Start", self.start)
        form.addRow("End", self.end)
        layout.addLayout(form)
        self.range_hint = QLabel("")
        self.range_hint.setObjectName("scene")
        layout.addWidget(self.range_hint)

        presets = QGroupBox("Range presets")
        preset_layout = QVBoxLayout(presets)
        preset_layout.setSpacing(6)
        self.preset = QComboBox()
        self.preset.setMinimumContentsLength(12)
        self.preset.currentIndexChanged.connect(self._load_preset)
        preset_layout.addWidget(self.preset)
        name_row = QHBoxLayout()
        name_row.setSpacing(5)
        self.preset_name = QLineEdit()
        self.preset_name.setPlaceholderText("Preset name")
        self.preset_name.setMaxLength(40)
        name_row.addWidget(self.preset_name, 1)
        self.save_preset = QPushButton("Save")
        self.save_preset.clicked.connect(self._save_preset)
        self.delete_preset = QPushButton("Delete")
        self.delete_preset.clicked.connect(self._delete_preset)
        name_row.addWidget(self.save_preset)
        name_row.addWidget(self.delete_preset)
        preset_layout.addLayout(name_row)
        layout.addWidget(presets)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

        self.full.toggled.connect(self._full_toggled)
        self.start.valueChanged.connect(self._range_changed)
        self.end.valueChanged.connect(self._range_changed)
        self._full_toggled(True)
        self._refresh_presets()

    def _full_toggled(self, checked):
        for widget in (self.start, self.end):
            widget.setEnabled(not checked)
        self.preset.setEnabled(not checked)
        self._range_changed()

    def _range_changed(self, *_):
        start, end = self.selection()["start"], self.selection()["end"]
        self.range_hint.setText(
            f"Range: {end - start:.2f} s of a {self._duration:.2f} s shot")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(
            self.full.isChecked() or end > start)

    def selection(self) -> dict:
        start = 0.0 if self.full.isChecked() else float(self.start.value())
        end = self._duration if self.full.isChecked() else float(self.end.value())
        return {"start": start, "end": min(end, self._duration),
                "format": self.format.currentData() or "mp4"}

    def extension(self) -> str:
        fmt = self.selection()["format"]
        return next((suffix for _label, value, suffix in FORMATS if value == fmt),
                    ".mp4")

    # -- presets --------------------------------------------------------
    def _refresh_presets(self, select: str | None = None):
        ranges = self._config.export_ranges()
        self.preset.blockSignals(True)
        self.preset.clear()
        self.preset.addItem("Load a preset…", None)
        for entry in ranges:
            self.preset.addItem(entry["name"], entry["name"])
        if select:
            index = self.preset.findData(select)
            if index >= 0:
                self.preset.setCurrentIndex(index)
        self.preset.blockSignals(False)
        self.delete_preset.setEnabled(bool(ranges))

    def _current_preset(self):
        name = self.preset.currentData()
        if not name:
            return None
        return next((entry for entry in self._config.export_ranges()
                     if entry["name"] == name), None)

    def _load_preset(self, _index=0):
        entry = self._current_preset()
        if not entry:
            return
        self.full.setChecked(False)
        self.start.setValue(min(entry["start"], self._duration))
        self.end.setValue(min(entry["end"], self._duration))
        index = self.format.findData(entry["format"])
        if index >= 0:
            self.format.setCurrentIndex(index)
        self.preset_name.setText(entry["name"])

    def _save_preset(self):
        name = self.preset_name.text().strip()
        if not name:
            QMessageBox.warning(self, "Preset name", "Type a name for this range.")
            return
        data = self.selection()
        if data["end"] <= data["start"]:
            QMessageBox.warning(self, "Invalid range", "End must be after start.")
            return
        ranges = [entry for entry in self._config.export_ranges()
                  if entry["name"] != name]
        ranges.append({"name": name, "start": data["start"],
                       "end": data["end"], "format": data["format"]})
        self._config.set_export_ranges(ranges)
        self._config.save()
        self._refresh_presets(select=name)

    def _delete_preset(self):
        entry = self._current_preset()
        if entry is None:
            return
        self._config.set_export_ranges(
            [item for item in self._config.export_ranges()
             if item["name"] != entry["name"]])
        self._config.save()
        self._refresh_presets()

    # -- confirm --------------------------------------------------------
    def accept(self):
        data = self.selection()
        if data["start"] >= self._duration:
            QMessageBox.warning(self, "Invalid range",
                                f"Start must be before the shot end ({self._duration:g} s).")
            return
        if data["end"] <= data["start"]:
            QMessageBox.warning(self, "Invalid range", "End must be after start.")
            return
        super().accept()
