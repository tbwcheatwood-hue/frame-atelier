"""Project versions dialog: save, restore and delete named snapshots."""

from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QInputDialog, QLabel, QListWidget,
                               QMessageBox, QPushButton, QVBoxLayout)

from fa.state.versions import DEFAULT_NAME, VersionStore


class VersionsDialog(QDialog):
    """List snapshots for the current project and act on the selected one."""

    def __init__(self, store: VersionStore, project: dict, project_path=None,
                 parent=None):
        super().__init__(parent)
        self.store = store
        self.project = project
        self.project_path = project_path
        self.restored = None
        self.versions: list[dict] = []
        self.setWindowTitle("Project versions")
        self.setMinimumSize(520, 340)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(9)

        self.list = QListWidget()
        self.list.setAccessibleName("Saved project versions")
        self.list.currentRowChanged.connect(self._selection_changed)
        self.list.itemDoubleClicked.connect(lambda _: self.restore_version())
        layout.addWidget(self.list, 1)

        self.empty = QLabel("No saved versions yet.")
        self.empty.setObjectName("scene")
        layout.addWidget(self.empty)

        self.hint = QLabel("")
        self.hint.setObjectName("scene")
        self.hint.setWordWrap(True)
        self.hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.hint)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.save_button = QPushButton("Save version")
        self.save_button.clicked.connect(self.save_version)
        self.restore_button = QPushButton("Restore")
        self.restore_button.clicked.connect(self.restore_version)
        self.delete_button = QPushButton("Delete")
        self.delete_button.clicked.connect(self.delete_version)
        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.reject)
        for widget in (self.save_button, self.restore_button,
                       self.delete_button):
            buttons.addWidget(widget)
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)

        self.status = QLabel("")
        self.status.setObjectName("scene")
        layout.addWidget(self.status)
        self.refresh()

    # -- data -----------------------------------------------------------
    def refresh(self):
        self.versions = self.store.list(self.project_path)
        self.list.clear()
        for item in self.versions:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(item["created"]))
            self.list.addItem(
                f"{item['name']}  ·  {when}  ·  {item['size']}")
        has_rows = bool(self.versions)
        self.empty.setVisible(not has_rows)
        self.list.setVisible(has_rows)
        if has_rows:
            self.list.setCurrentRow(0)
        self._selection_changed(self.list.currentRow())
        key = self.store.project_key(self.project_path)
        self.hint.setText(
            f"Saved under {self.store.root} ({key}). "
            f"The {self.store.limit} newest versions are kept.")

    def selected_version(self) -> dict | None:
        row = self.list.currentRow()
        if 0 <= row < len(self.versions):
            return self.versions[row]
        return None

    def _selection_changed(self, _row):
        has_selection = self.selected_version() is not None
        self.restore_button.setEnabled(has_selection)
        self.delete_button.setEnabled(has_selection)

    # -- actions --------------------------------------------------------
    def save_version(self):
        name, ok = QInputDialog.getText(
            self, "Save version", "Version name", text=DEFAULT_NAME)
        if not ok:
            return
        try:
            self.store.save(self.project, self.project_path, name or DEFAULT_NAME)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Frame Atelier", f"Could not save version: {exc}")
            return
        self.status.setText("Version saved.")
        self.refresh()

    def restore_version(self):
        item = self.selected_version()
        if item is None:
            return
        answer = QMessageBox.question(
            self, "Restore version",
            f"Replace the current project with “{item['name']}”? "
            "Unsaved edits are lost.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.restored = self.store.load(item["path"])
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Frame Atelier", f"Could not restore version: {exc}")
            return
        self.accept()

    def delete_version(self):
        item = self.selected_version()
        if item is None:
            return
        answer = QMessageBox.question(
            self, "Delete version",
            f"Delete “{item['name']}”? This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.store.delete(item["path"])
        except OSError as exc:
            QMessageBox.warning(self, "Frame Atelier", f"Could not delete version: {exc}")
            return
        self.status.setText("Version deleted.")
        self.refresh()
