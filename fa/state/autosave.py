"""Crash-safe autosave and recovery for Frame Atelier projects."""

from __future__ import annotations

import contextlib
import hashlib
import time
from pathlib import Path

from fa.model import ProjectError, load_project, save_project


def _default_directory() -> Path:
    return Path.home() / ".local" / "share" / "frame-atelier" / "autosave"


class Autosave:
    """Write timestamped recovery documents next to (or away from) a project.

    Every write goes through ``fa.model.save_project`` so it is atomic: a
    crash leaves either the previous recovery file or the new one, never a
    half-written JSON document.
    """

    def __init__(self, directory=None, interval: float = 20.0, clock=time.monotonic):
        self.directory = Path(directory) if directory is not None else None
        self.interval = max(0.0, float(interval))
        self.clock = clock
        self._last = 0.0

    def _root(self) -> Path:
        return self.directory if self.directory is not None else _default_directory()

    def path_for(self, project_path) -> Path:
        if project_path is not None:
            path = Path(project_path)
            marker = f".{path.stem}.autosave.frame.json"
            # A hidden sibling keeps the recovery next to the asset tree so
            # relative references stay meaningful if the process dies.
            return path.parent / marker
        digest = hashlib.sha256(str(self.directory or "untitled").encode("utf-8")).hexdigest()[:12]
        return self._root() / f"untitled-{digest}.frame.json"

    def save(self, project, project_path) -> Path:
        target = self.path_for(project_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        save_project(project, target)
        self._last = self.clock()
        return target

    def load(self, project_path) -> dict | None:
        target = self.path_for(project_path)
        if not target.is_file():
            return None
        try:
            return load_project(target)
        except (OSError, ProjectError):
            # A corrupt recovery file must not be offered again and again.
            with contextlib.suppress(OSError):
                target.unlink()
            return None

    def recover(self, project_path) -> dict | None:
        return self.load(project_path)

    def has_recovery(self, project_path) -> bool:
        return self.path_for(project_path).is_file()

    def discard(self, project_path) -> None:
        with contextlib.suppress(OSError):
            self.path_for(project_path).unlink()

    def due(self, now=None) -> bool:
        moment = self.clock() if now is None else float(now)
        return moment - self._last >= self.interval

    def reset_clock(self) -> None:
        self._last = self.clock()
