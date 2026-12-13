"""Layer stack panel with groups, lock/solo controls and drag reordering."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QPushButton, QVBoxLayout)

from fa.model import missing_assets


class LayerList(QListWidget):
    reordered = Signal(str, int)

    def __init__(self):
        super().__init__()
        self.setAccessibleName("Shot layers")
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)

    def dropEvent(self, event):
        item = self.currentItem()
        layer_id = item.data(Qt.ItemDataRole.UserRole) if item else None
        super().dropEvent(event)
        if layer_id is None:
            return
        row = -1
        for index in range(self.count()):
            if self.item(index).data(Qt.ItemDataRole.UserRole) == layer_id:
                row = index
                break
        if row >= 0:
            self.reordered.emit(str(layer_id), row)


def button(text, slot):
    widget = QPushButton(text)
    widget.clicked.connect(slot)
    return widget


class LayersPanel(QFrame):
    selectionChanged = Signal()
    visibilityToggled = Signal(str, bool)
    moveRequested = Signal(int)
    removeRequested = Signal()
    groupRequested = Signal(list)
    lockToggled = Signal(str, bool)
    soloToggled = Signal(str, bool)
    relinkRequested = Signal()
    reordered = Signal(str, int)
    importRequested = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("panel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        title = QLabel("SHOT LAYERS · FRONT TO BACK")
        title.setObjectName("sectiontitle")
        layout.addWidget(title)
        self.list = LayerList()
        layout.addWidget(self.list, 1)
        moves = QHBoxLayout()
        moves.addWidget(button("Front", lambda: self.moveRequested.emit(1)))
        moves.addWidget(button("Back", lambda: self.moveRequested.emit(-1)))
        moves.addWidget(button("Remove", self.removeRequested.emit))
        layout.addLayout(moves)
        groups = QHBoxLayout()
        self.add_button = button("Import", self.importRequested.emit)
        self.group_button = button("Group", self._group)
        self.ungroup_button = button("Ungroup", self._ungroup)
        groups.addWidget(self.add_button)
        groups.addWidget(self.group_button)
        groups.addWidget(self.ungroup_button)
        layout.addLayout(groups)
        flags = QHBoxLayout()
        self.lock_button = QPushButton("Lock")
        self.lock_button.setCheckable(True)
        self.lock_button.toggled.connect(self._lock)
        self.solo_button = QPushButton("Solo")
        self.solo_button.setCheckable(True)
        self.solo_button.toggled.connect(self._solo)
        self.relink_button = button("Relink", self.relinkRequested.emit)
        flags.addWidget(self.lock_button)
        flags.addWidget(self.solo_button)
        flags.addWidget(self.relink_button)
        layout.addLayout(flags)
        self._updating = False
        self._project = None
        self.list.currentItemChanged.connect(self._current_changed)
        self.list.itemChanged.connect(self._visibility)
        self.list.reordered.connect(self.reordered.emit)

    def _current_changed(self, *_):
        if self._updating:
            return
        item = self.list.currentItem()
        layer = None
        if item is not None and self._project is not None:
            layer_id = item.data(Qt.ItemDataRole.UserRole)
            layer = next((entry for entry in self._project.get("layers", ())
                          if entry.get("id") == layer_id), None)
        self._updating = True
        self.lock_button.setChecked(bool(layer and layer.get("locked")))
        self.solo_button.setChecked(bool(layer and layer.get("solo")))
        self._updating = False
        self.selectionChanged.emit()

    def _selection_ids(self):
        return [item.data(Qt.ItemDataRole.UserRole) for item in self.list.selectedItems()]

    def _group(self):
        self.groupRequested.emit(self._selection_ids())

    def _ungroup(self):
        self.groupRequested.emit([])

    def _lock(self, value):
        item = self.list.currentItem()
        if item is not None and not self._updating:
            self.lockToggled.emit(item.data(Qt.ItemDataRole.UserRole), value)

    def _solo(self, value):
        item = self.list.currentItem()
        if item is not None and not self._updating:
            self.soloToggled.emit(item.data(Qt.ItemDataRole.UserRole), value)

    def _visibility(self, item):
        if self._updating:
            return
        self.visibilityToggled.emit(
            item.data(Qt.ItemDataRole.UserRole), item.checkState() == Qt.CheckState.Checked)

    def populate(self, project, active_id=None):
        self._project = project
        self._updating = True
        self.list.clear()
        missing = set(missing_assets(project))
        by_id = {layer["id"]: layer for layer in project.get("layers", ())}
        for layer in reversed(project.get("layers", ())):
            depth = 0
            parent = layer.get("parent")
            while parent is not None and depth < 6:
                depth += 1
                parent = by_id.get(parent, {}).get("parent")
            marks = ""
            if layer.get("kind") == "group":
                marks += "[G] "
            if layer.get("locked"):
                marks += "[L] "
            if layer.get("solo"):
                marks += "[S] "
            if layer["id"] in missing:
                marks += "! "
            item = QListWidgetItem("  " * depth + marks + str(layer.get("name", "Layer")))
            item.setData(Qt.ItemDataRole.UserRole, layer["id"])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if layer.get("visible", True) else Qt.CheckState.Unchecked)
            if layer.get("kind") == "group":
                item.setForeground(Qt.GlobalColor.gray)
            self.list.addItem(item)
            if layer["id"] == active_id:
                self.list.setCurrentItem(item)
        self._updating = False

    def set_active(self, layer_id):
        self._updating = True
        found = False
        for index in range(self.list.count()):
            item = self.list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == layer_id:
                self.list.setCurrentItem(item)
                layer = next((l for l in (self._project or {}).get("layers", ())
                              if l.get("id") == layer_id), None)
                self.lock_button.setChecked(bool(layer and layer.get("locked")))
                self.solo_button.setChecked(bool(layer and layer.get("solo")))
                found = True
                break
        if not found:
            self.lock_button.setChecked(False)
            self.solo_button.setChecked(False)
        self._updating = False

    def current_id(self):
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def selected_ids(self):
        return self._selection_ids()
