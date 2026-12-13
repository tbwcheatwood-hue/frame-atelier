"""Named project snapshots, stored under the per-user data folder.

Each version is a complete ``.frame.json`` document written by
``fa.model.save_project``, so it is validated and atomic like a normal save.
Versions for one project live in their own folder, newest first for the UI.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from pathlib import Path

from fa.model import load_project, save_project

log = logging.getLogger(__name__)

DEFAULT_NAME = "Untitled version"
MAX_VERSIONS = 20
_STAMP = re.compile(r"^\d{8}-\d{6}-")


def _default_dir() -> Path:
    root = os.environ.get("XDG_DATA_HOME")
    base = Path(root) if root else Path.home() / ".local" / "share"
    return base / "frame-atelier" / "versions"


def _slug(name) -> str:
    """Make a readable, filesystem-safe name fragment."""
    text = re.sub(r"[^A-Za-z0-9._ \-]+", "", str(name or "").strip())
    words = text.replace("_", " ").split()
    value = "-".join(words)[:60].strip("-.")
    return value or "version"


def display_name(filename: str) -> str:
    """Recover a readable label from a saved version filename."""
    stem = filename
    if stem.endswith(".frame.json"):
        stem = stem[:-len(".frame.json")]
    stem = _STAMP.sub("", stem)
    return stem.replace("-", " ").strip() or DEFAULT_NAME


def _size_label(count: int) -> str:
    if count < 1024:
        return f"{count} B"
    if count < 1024 * 1024:
        return f"{count / 1024:.0f} KB"
    return f"{count / (1024 * 1024):.1f} MB"


class VersionStore:
    """Save, list, load and delete named snapshots for one project path."""

    def __init__(self, root=None, limit: int = MAX_VERSIONS):
        self.root = Path(root) if root is not None else _default_dir()
        self.limit = max(1, int(limit))

    def project_key(self, project_path) -> str:
        if project_path is None:
            return "untitled"
        path = Path(project_path).expanduser().resolve()
        digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:10]
        stem = _slug(path.name.replace(".frame.json", "").replace(".json", ""))[:30]
        return f"{stem}-{digest}"

    def folder(self, project_path) -> Path:
        return self.root / self.project_key(project_path)

    def save(self, project, project_path, name: str = DEFAULT_NAME,
             now: float | None = None) -> Path:
        """Write one snapshot; returns its path. Raises OSError/ProjectError."""
        folder = self.folder(project_path)
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        slug = _slug(name)
        target = folder / f"{stamp}-{slug}.frame.json"
        counter = 2
        while target.exists():
            target = folder / f"{stamp}-{slug}-{counter}.frame.json"
            counter += 1
        save_project(project, target)
        self._prune(folder)
        return target

    def list(self, project_path) -> list[dict]:
        """Return readable versions newest first. Damaged files are skipped."""
        folder = self.folder(project_path)
        if not folder.is_dir():
            return []
        try:
            paths = list(folder.glob("*.frame.json"))
        except OSError as exc:
            log.warning("Could not read project versions in %s: %s", folder, exc)
            return []
        versions = []
        for path in paths:
            try:
                info = path.stat()
                load_project(path)
            except (OSError, ValueError) as exc:
                log.warning("Skipping unreadable project version %s: %s", path, exc)
                continue
            versions.append({
                "path": path,
                "name": display_name(path.name),
                "created": info.st_mtime,
                "bytes": info.st_size,
                "size": _size_label(info.st_size),
            })
        versions.sort(key=lambda item: (item["created"], item["path"].name),
                      reverse=True)
        return versions

    def load(self, path) -> dict:
        return load_project(path, migrate=True)

    def delete(self, path) -> None:
        Path(path).unlink(missing_ok=True)

    def _prune(self, folder: Path) -> None:
        entries = []
        for path in folder.glob("*.frame.json"):
            try:
                entries.append((path.stat().st_mtime, path))
            except OSError as exc:
                log.warning("Could not stat project version %s: %s", path, exc)
        entries.sort(reverse=True)
        for _stamp, path in entries[self.limit:]:
            try:
                path.unlink()
            except OSError as exc:
                log.warning("Could not remove old project version %s: %s", path, exc)
