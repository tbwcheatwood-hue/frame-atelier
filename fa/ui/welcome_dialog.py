"""Start window for recent projects and the crash-recovery prompt.

The widgets only report the user's choice.  Opening, loading and deleting
files stays in ``fa.app`` so this module has no side effects on disk.
"""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QPushButton, QVBoxLayout)

from fa.state.projects import ProjectHistory


def _when(seconds) -> str:
    try:
        value = float(seconds)
    except (TypeError, ValueError, OverflowError):
        return "unknown time"
    if value <= 0:
        return "unknown time"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(value))


class WelcomeDialog(QDialog):
    """Compact browser for the last few projects, with one thumbnail."""

    openRequested = Signal(str)
    browseRequested = Signal()
    demoRequested = Signal()

    def __init__(self, history: ProjectHistory | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Frame Atelier")
        self.setMinimumWidth(560)
        self.history = history if history is not None else ProjectHistory()
        self._records: list[dict] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(9)
        title = QLabel("RECENT PROJECTS")
        title.setObjectName("sectiontitle")
        layout.addWidget(title)

        self.empty = QLabel(
            "No recent projects yet. Open a .frame.json file, or start with the demo.")
        self.empty.setWordWrap(True)
        self.empty.setObjectName("scene")
        layout.addWidget(self.empty)

        self.list = QListWidget()
        self.list.setMinimumHeight(150)
        self.list.currentItemChanged.connect(self._show_selection)
        self.list.itemDoubleClicked.connect(lambda _: self._open_selected())
        layout.addWidget(self.list, 1)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.preview = QLabel("Select a project")
        self.preview.setObjectName("viewport")
        self.preview.setFixedSize(320, 180)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.preview)
        side = QVBoxLayout()
        side.setSpacing(5)
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setObjectName("scene")
        side.addWidget(self.detail)
        side.addStretch(1)
        row.addLayout(side, 1)
        layout.addLayout(row)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.open_button = QPushButton("Open")
        self.open_button.setObjectName("primary")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self._open_selected)
        self.browse_button = QPushButton("Browse…")
        self.browse_button.clicked.connect(self.browseRequested.emit)
        self.remove_button = QPushButton("Remove")
        self.remove_button.setEnabled(False)
        self.remove_button.clicked.connect(self._remove_selected)
        self.demo_button = QPushButton("Start with Stormglass demo")
        self.demo_button.clicked.connect(self.demoRequested.emit)
        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.reject)
        for widget in (self.open_button, self.browse_button, self.remove_button):
            buttons.addWidget(widget)
        buttons.addStretch(1)
        buttons.addWidget(self.demo_button)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)
        self.refresh()

    def refresh(self):
        """Reload the list from the history store."""
        self._records = self.history.records()
        current = self._selected_path()
        self.list.blockSignals(True)
        self.list.clear()
        for record in self._records:
            label = record.get("title") or Path(record["path"]).stem
            folder = str(Path(record["path"]).parent)
            item = QListWidgetItem(f"{label}\n{folder} · {_when(record.get('opened'))}")
            item.setData(Qt.ItemDataRole.UserRole, record["path"])
            item.setToolTip(record["path"])
            self.list.addItem(item)
        self.list.blockSignals(False)
        self.empty.setVisible(not self._records)
        self.list.setVisible(bool(self._records))
        if self._records:
            index = next((row for row, record in enumerate(self._records)
                          if record["path"] == current), 0)
            self.list.setCurrentRow(index)
        else:
            self._show_selection(None, None)
        self.open_button.setEnabled(bool(self._records))
        self.remove_button.setEnabled(bool(self._records))

    def _selected_path(self) -> str | None:
        item = self.list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole)) if item is not None else None

    def _show_selection(self, current, previous=None):
        record = self._record_for(current)
        self.remove_button.setEnabled(record is not None)
        self.open_button.setEnabled(record is not None)
        if record is None:
            self.detail.setText("")
            self.preview.clear()
            self.preview.setText("Select a project")
            return
        path = Path(record["path"])
        note = "" if path.is_file() else "\nThe file is missing. Use Relink after opening."
        self.detail.setText(f"{path}\nOpened {_when(record.get('opened'))}{note}")
        thumb = record.get("thumb") or ""
        target = self.history.thumbnail_path(path)
        if thumb and target.is_file():
            pixmap = QPixmap(str(target))
            if not pixmap.isNull():
                self.preview.setText("")
                self.preview.setPixmap(pixmap.scaled(
                    self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation))
                return
        self.preview.clear()
        self.preview.setText("No preview yet")

    def _record_for(self, item) -> dict | None:
        if item is None:
            return None
        path = item.data(Qt.ItemDataRole.UserRole)
        return next((record for record in self._records
                     if record["path"] == path), None)

    def _open_selected(self):
        path = self._selected_path()
        if path:
            self.openRequested.emit(path)

    def _remove_selected(self):
        path = self._selected_path()
        if not path:
            return
        try:
            self.history.remove(path)
        except OSError as exc:
            self.detail.setText(f"Could not update the list: {exc}")
            return
        self.refresh()


class RecoveryDialog(QDialog):
    """Ask what to do with an autosave that is newer than the project file."""

    def __init__(self, project_path, autosave_path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Recover autosave")
        self.choice: str | None = None
        project = Path(str(project_path)).expanduser()
        autosave = Path(str(autosave_path)).expanduser()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(9)
        heading = QLabel("A NEWER AUTOSAVE EXISTS")
        heading.setObjectName("sectiontitle")
        layout.addWidget(heading)
        message = QLabel(
            f"Frame Atelier found a newer autosave for {project.name}.\n\n"
            f"Project: {project}\nAutosave: {autosave}\n\n"
            "Restore replaces the document with the autosave. "
            "Discard drops the autosave and opens the saved file. "
            "Keep both opens the autosave as an unsaved copy, so neither file is lost.")
        message.setWordWrap(True)
        layout.addWidget(message)
        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.restore_button = QPushButton("Restore")
        self.restore_button.setObjectName("restoreButton")
        self.restore_button.clicked.connect(lambda: self.choose("restore"))
        self.discard_button = QPushButton("Discard")
        self.discard_button.setObjectName("discardButton")
        self.discard_button.clicked.connect(lambda: self.choose("discard"))
        self.keep_button = QPushButton("Keep both")
        self.keep_button.setObjectName("keepButton")
        self.keep_button.clicked.connect(lambda: self.choose("keep"))
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setObjectName("cancelButton")
        self.cancel_button.clicked.connect(lambda: self.choose("cancel"))
        for widget in (self.restore_button, self.discard_button, self.keep_button):
            buttons.addWidget(widget)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)

    def choose(self, value: str):
        """Record the answer and close; tests and buttons both use this."""
        self.choice = value
        self.accept()

    def reject(self):
        if self.choice is None:
            self.choice = "cancel"
        super().reject()


def ask_recovery(project_path, autosave_path, parent=None) -> str:
    """Show the recovery prompt and return restore, discard, keep or cancel."""
    dialog = RecoveryDialog(project_path, autosave_path, parent)
    dialog.exec()
    return dialog.choice or "cancel"

