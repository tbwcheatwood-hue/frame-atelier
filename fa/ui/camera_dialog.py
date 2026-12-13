"""Dialog for project camera-move keys. It edits a copy, never the project."""

from __future__ import annotations

from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFormLayout, QHBoxLayout, QLabel, QListWidget,
                               QPushButton, QVBoxLayout)

from fa.anim import DEFAULT_EASE, normalize_track

EASE_LABELS = (("Linear", "linear"), ("Ease in", "ease_in"),
               ("Ease out", "ease_out"), ("Ease in/out", "ease_in_out"))


class CameraKeysDialog(QDialog):
    """List, add, retime and remove camera keys."""

    def __init__(self, keys, camera=1.0, time_seconds=0.0, duration=10.0, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Camera move keys")
        self.setMinimumWidth(380)
        self._keys = normalize_track(keys)
        self._duration = max(0.1, float(duration))
        self._playhead = max(0.0, min(self._duration, float(time_seconds)))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        hint = QLabel("Camera keys replace the Drift value during the shot. "
                      "Each key's ease controls the move to the next key.")
        hint.setWordWrap(True)
        hint.setObjectName("scene")
        layout.addWidget(hint)
        self.list = QListWidget()
        self.list.setMinimumHeight(120)
        layout.addWidget(self.list)

        form = QFormLayout()
        form.setVerticalSpacing(6)
        row = QHBoxLayout()
        self.time = QDoubleSpinBox()
        self.time.setRange(0, self._duration)
        self.time.setDecimals(2)
        self.time.setSingleStep(.1)
        row.addWidget(self.time, 1)
        self.now = QPushButton("Now")
        self.now.setToolTip("Use the playhead time.")
        self.now.clicked.connect(lambda: self.time.setValue(self._playhead))
        row.addWidget(self.now)
        form.addRow("Time", row)
        self.value = QDoubleSpinBox()
        self.value.setRange(-5, 5)
        self.value.setDecimals(2)
        self.value.setSingleStep(.1)
        self.value.setValue(float(camera))
        form.addRow("Value", self.value)
        self.ease = QComboBox()
        for label, name in EASE_LABELS:
            self.ease.addItem(label, name)
        index = self.ease.findData(DEFAULT_EASE)
        self.ease.setCurrentIndex(max(0, index))
        form.addRow("Ease", self.ease)
        layout.addLayout(form)

        buttons = QHBoxLayout()
        self.set_button = QPushButton("Set key")
        self.set_button.clicked.connect(self.set_key)
        self.remove_button = QPushButton("Remove")
        self.remove_button.clicked.connect(self.remove_key)
        buttons.addWidget(self.set_button)
        buttons.addWidget(self.remove_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                               | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        layout.addWidget(box)
        self._refresh()

    def _refresh(self):
        self.list.clear()
        for entry in self._keys:
            self.list.addItem(f"{entry['t']:5.2f}s   {entry['v']:.2f}   "
                              f"{entry['ease']}")
        self.remove_button.setEnabled(bool(self._keys))

    def set_key(self):
        moment = round(float(self.time.value()), 3)
        value = round(float(self.value.value()), 6)
        ease = self.ease.currentData() or DEFAULT_EASE
        kept = [entry for entry in self._keys if abs(entry["t"] - moment) >= 0.0005]
        kept.append({"t": moment, "v": value, "ease": ease})
        self._keys = normalize_track(kept)
        self._refresh()

    def remove_key(self):
        row = self.list.currentRow()
        if 0 <= row < len(self._keys):
            del self._keys[row]
            self._refresh()

    def keys(self) -> list[dict]:
        return [dict(entry) for entry in self._keys]
