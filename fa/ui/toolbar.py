"""Slim studio action bar: undo, redo, viewport, export and settings."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget


class Toolbar(QWidget):
    undoClicked = Signal()
    redoClicked = Signal()
    fitClicked = Signal()
    zoom100Clicked = Signal()
    exportClicked = Signal()
    settingsClicked = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("actionbar")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        def add(text, signal, *, primary=False, tooltip=None):
            widget = QPushButton(text)
            if primary:
                widget.setObjectName("primary")
            if tooltip:
                widget.setToolTip(tooltip)
            widget.clicked.connect(signal)
            layout.addWidget(widget)
            return widget

        self.undo = add("Undo", self.undoClicked.emit, tooltip="Undo (Ctrl+Z)")
        self.redo = add("Redo", self.redoClicked.emit, tooltip="Redo (Ctrl+Shift+Z)")
        layout.addSpacing(8)
        self.zoom_label = QLabel("Fit")
        self.zoom_label.setObjectName("scene")
        self.zoom_label.setMinimumWidth(42)
        layout.addWidget(self.zoom_label)
        self.fit = add("Fit", self.fitClicked.emit, tooltip="Fit canvas (Ctrl+0)")
        self.zoom100 = add("100%", self.zoom100Clicked.emit,
                           tooltip="Zoom to 100% (Ctrl+1)")
        layout.addStretch(1)
        self.export = add("Export", self.exportClicked.emit, primary=True,
                          tooltip="Export video (Ctrl+E)")
        self.settings = add("⚙ Settings", self.settingsClicked.emit,
                            tooltip="Asset Hub, AI Text and app settings")

    def set_zoom_text(self, text):
        self.zoom_label.setText(str(text))

    def set_history_state(self, can_undo: bool, can_redo: bool) -> None:
        self.undo.setEnabled(bool(can_undo))
        self.redo.setEnabled(bool(can_redo))
