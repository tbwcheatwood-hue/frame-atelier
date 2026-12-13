"""Top studio toolbar: file actions, editing, viewport and AI studio toggle."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QWidget


class Toolbar(QWidget):
    newClicked = Signal()
    openClicked = Signal()
    saveClicked = Signal()
    importClicked = Signal()
    titleClicked = Signal()
    maskClicked = Signal()
    snapshotClicked = Signal()
    exportClicked = Signal()
    packageClicked = Signal()
    relinkClicked = Signal()
    undoClicked = Signal()
    redoClicked = Signal()
    fitClicked = Signal()
    zoom100Clicked = Signal()
    shortcutsClicked = Signal()
    generateToggled = Signal(bool)
    assetsToggled = Signal(bool)
    llmToggled = Signal(bool)
    guideToggled = Signal(str, bool)

    def __init__(self):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        def add(text, signal, checkable=False):
            widget = QPushButton(text)
            if checkable:
                widget.setCheckable(True)
                widget.toggled.connect(signal)
            else:
                widget.clicked.connect(signal)
            layout.addWidget(widget)
            return widget

        add("New", self.newClicked.emit)
        add("Open", self.openClicked.emit)
        add("Save", self.saveClicked.emit)
        add("Import", self.importClicked.emit)
        add("Add Title", self.titleClicked.emit)
        add("Mask Polygon", self.maskClicked.emit)
        add("Snapshot", self.snapshotClicked.emit)
        add("Export", self.exportClicked.emit)
        add("Package", self.packageClicked.emit)
        layout.addStretch(1)
        add("Undo", self.undoClicked.emit)
        add("Redo", self.redoClicked.emit)
        layout.addWidget(QLabel("  Zoom:"))
        self.zoom_label = QLabel("Fit")
        self.zoom_label.setObjectName("scene")
        layout.addWidget(self.zoom_label)
        add("Fit", self.fitClicked.emit)
        add("100%", self.zoom100Clicked.emit)
        layout.addWidget(QLabel("  Guides:"))
        for name, label in (("thirds", "Thirds"), ("center", "Center"), ("safe", "Safe")):
            box = QCheckBox(label)
            box.toggled.connect(lambda value, key=name: self.guideToggled.emit(key, value))
            layout.addWidget(box)
        self.assets = QPushButton("Assets")
        self.assets.setCheckable(True)
        self.assets.toggled.connect(self.assetsToggled.emit)
        layout.addWidget(self.assets)
        self.llm = QPushButton("AI Text")
        self.llm.setCheckable(True)
        self.llm.toggled.connect(self.llmToggled.emit)
        layout.addWidget(self.llm)
        self.generate = QPushButton("Generate")
        self.generate.setCheckable(True)
        self.generate.toggled.connect(self.generateToggled.emit)
        layout.addWidget(self.generate)
        add("?", self.shortcutsClicked.emit)

    def set_zoom_text(self, text):
        self.zoom_label.setText(text)
