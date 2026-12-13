"""Studio session: one project, one history stack, one autosave timer."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Callable

from fa.contracts import History

from .autosave import Autosave


class StudioSession:
    """Own the editable project and all state that must survive a crash."""

    def __init__(self, project: dict[str, Any], path=None, autosave: Autosave | None = None):
        self.project = copy.deepcopy(project)
        self.path = Path(path) if path is not None else None
        self.history = History(copy.deepcopy(self.project))
        self._saved_state = copy.deepcopy(self.project)
        self.dirty = False
        self.autosave = autosave if autosave is not None else Autosave()
        self.autosave.discard(self.path)

    def set_project(self, project: dict[str, Any], path=None, reset_history: bool = True) -> None:
        self.project = copy.deepcopy(project)
        if path is not None or reset_history:
            self.path = Path(path) if path is not None else None
        if reset_history:
            self.history.reset(copy.deepcopy(self.project))
        self._saved_state = copy.deepcopy(self.project)
        self.dirty = False
        self.autosave.discard(self.path)

    def sync(self, project: dict[str, Any]) -> bool:
        """Adopt a live project and recompute dirty against the saved state."""
        self.project = copy.deepcopy(project)
        self.dirty = self.project != self._saved_state
        return self.dirty

    def edit(self, new_state: dict[str, Any], label: str = "edit") -> dict[str, Any]:
        snapshot = copy.deepcopy(new_state)
        if snapshot == self.project:
            # Repeated drag events that do not change the document must not
            # push hundreds of identical undo steps.
            return self.project
        self.history.commit(snapshot, label)
        self.project = snapshot
        self.dirty = snapshot != self._saved_state
        return self.project

    def commit(self, mutator: Callable[[dict[str, Any]], None], label: str = "edit") -> dict[str, Any]:
        document = copy.deepcopy(self.project)
        mutator(document)
        return self.edit(document, label)

    def undo(self) -> bool:
        state = self.history.undo()
        if state is None:
            return False
        self.project = copy.deepcopy(state)
        self.dirty = self.project != self._saved_state
        return True

    def redo(self) -> bool:
        state = self.history.redo()
        if state is None:
            return False
        self.project = copy.deepcopy(state)
        self.dirty = self.project != self._saved_state
        return True

    def mark_saved(self, path=None) -> None:
        previous = self.path
        if path is not None:
            self.path = Path(path)
        self._saved_state = copy.deepcopy(self.project)
        self.dirty = False
        self.autosave.discard(self.path)
        if previous is not None and previous != self.path:
            self.autosave.discard(previous)

    def note_autosave(self, now=None) -> Path | None:
        if not self.dirty or self.autosave is None:
            return None
        if not self.autosave.due(now):
            return None
        try:
            return self.autosave.save(self.project, self.path)
        except (OSError, ValueError):
            return None

    @property
    def recovery_available(self) -> bool:
        return self.autosave.has_recovery(self.path)

    def recover(self) -> dict[str, Any] | None:
        return self.autosave.recover(self.path)

    def discard_recovery(self) -> None:
        self.autosave.discard(self.path)

    @property
    def can_undo(self) -> bool:
        return self.history.can_undo

    @property
    def can_redo(self) -> bool:
        return self.history.can_redo

    @property
    def undo_label(self) -> str:
        return self.history.undo_label

    @property
    def redo_label(self) -> str:
        return self.history.redo_label
