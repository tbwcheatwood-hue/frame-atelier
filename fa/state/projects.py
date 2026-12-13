"""Recent-project history and thumbnails for the start window.

The history is one small JSON file under the per-user data folder.  Writes are
atomic, a damaged file is treated as empty, and every write error is raised or
logged instead of being ignored.  No Qt imports.

Thumbnails live beside the JSON file in ``thumbs/`` and are named from the
project path, so the same project reuses its picture.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import tempfile
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

LIMIT = 12
THUMB_SIZE = (320, 180)
_FILE_VERSION = 1


def _default_dir() -> Path:
    root = os.environ.get("XDG_DATA_HOME")
    base = Path(root) if root else Path.home() / ".local" / "share"
    return base / "frame-atelier"


def _resolve(path) -> str:
    try:
        return str(Path(str(path)).expanduser().resolve())
    except (OSError, RuntimeError, ValueError):
        return str(Path(str(path)).expanduser())


def _title_for(path: str) -> str:
    """Readable title from a project filename, without ``.frame.json``."""
    name = Path(path).name
    for suffix in (".frame.json", ".json"):
        if name.endswith(suffix):
            return name[:-len(suffix)].strip() or "Untitled"
    return Path(path).stem.strip() or "Untitled"


def _stamp(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return number if math.isfinite(number) and number >= 0 else 0.0


class ProjectHistory:
    """Newest-first record of opened projects, capped at ``limit`` entries."""

    def __init__(self, path=None, limit: int = LIMIT):
        self.path = Path(path) if path is not None else _default_dir() / "recent-projects.json"
        self.limit = max(1, min(200, int(limit)))
        self._lock = threading.RLock()
        self._records = self._load()

    # -- persistence ----------------------------------------------------
    def _load(self) -> list[dict]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError as exc:
            log.warning("Could not read recent projects %s: %s", self.path, exc)
            return []
        try:
            payload = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            log.warning("Ignoring damaged recent-project list %s: %s", self.path, exc)
            return []
        items = payload.get("projects") if isinstance(payload, dict) else None
        return self._clean(items)[: self.limit]

    def _clean(self, items) -> list[dict]:
        out: list[dict] = []
        seen: set[str] = set()
        for item in items if isinstance(items, (list, tuple)) else ():
            if not isinstance(item, dict):
                continue
            path = item.get("path")
            if not isinstance(path, str) or not path.strip():
                continue
            clean_path = _resolve(path)
            if clean_path in seen:
                continue
            seen.add(clean_path)
            title = str(item.get("title") or "").strip()[:120]
            thumb = str(item.get("thumb") or "").strip()
            if thumb and (os.sep in thumb or "/" in thumb or thumb.startswith(".")):
                thumb = ""
            out.append({
                "path": clean_path,
                "title": title or _title_for(clean_path),
                "opened": _stamp(item.get("opened")),
                "thumb": thumb,
            })
        out.sort(key=lambda entry: entry["opened"], reverse=True)
        return out

    def _save(self) -> None:
        """Write the list atomically. Raises OSError on a real failure."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": _FILE_VERSION, "projects": self._records}
        raw = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        fd, tmp = tempfile.mkstemp(prefix=".recent-projects-", suffix=".json",
                                   dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path)
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass

    # -- public API -----------------------------------------------------
    def records(self) -> list[dict]:
        with self._lock:
            return [dict(entry) for entry in self._records]

    def add(self, path, title: str = "", thumb: str | None = None) -> dict:
        """Put ``path`` at the top, replacing an older entry for the same file."""
        if path is None or not str(path).strip():
            raise ValueError("A project path is required.")
        clean = _resolve(path)
        with self._lock:
            previous = next((entry for entry in self._records
                             if entry["path"] == clean), None)
            entry = {
                "path": clean,
                "title": (str(title or "").strip()[:120]
                          or (previous or {}).get("title")
                          or _title_for(clean)),
                "opened": time.time(),
                "thumb": str(thumb if thumb is not None else (previous or {}).get("thumb") or ""),
            }
            self._records = [entry] + [item for item in self._records
                                       if item["path"] != clean]
            self._records = self._records[: self.limit]
            self._save()
            return dict(entry)

    def remove(self, path) -> bool:
        clean = _resolve(path)
        with self._lock:
            kept = [entry for entry in self._records if entry["path"] != clean]
            if len(kept) == len(self._records):
                return False
            self._records = kept
            self._save()
            return True

    def thumbnail_path(self, path) -> Path:
        digest = hashlib.sha1(_resolve(path).encode("utf-8")).hexdigest()[:16]
        return self.path.parent / "thumbs" / f"{digest}.png"

    def save_thumbnail(self, source, path, size=THUMB_SIZE) -> str:
        """Write a small PNG for ``path`` and return its file name.

        A broken or missing source is reported in the log and returns ``''``;
        it must not stop a project save.
        """
        try:
            from PIL import Image
        except ImportError as exc:  # pragma: no cover - Pillow is required
            log.warning("Thumbnails need Pillow: %s", exc)
            return ""
        try:
            width = max(16, min(1024, int(size[0])))
            height = max(16, min(1024, int(size[1])))
        except (TypeError, ValueError, IndexError):
            width, height = THUMB_SIZE
        target = self.thumbnail_path(path)
        try:
            if isinstance(source, Image.Image):
                image = source.copy()
            else:
                with Image.open(str(source)) as raw:
                    image = raw.convert("RGB")
            image.thumbnail((width, height), Image.Resampling.LANCZOS)
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".thumb-", suffix=".png",
                                       dir=target.parent)
            os.close(fd)
            try:
                image.convert("RGB").save(tmp, "PNG", optimize=True)
                os.replace(tmp, target)
            finally:
                try:
                    os.unlink(tmp)
                except FileNotFoundError:
                    pass
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            log.warning("Could not write a project thumbnail for %s: %s", path, exc)
            return ""
        return target.name
