"""Persistent generation history, kept in the per-user config directory.

A record keeps the request fields needed to run the job again, the result
paths and the error text.  The file is a JSON list, newest first, and a write
never raises: a read-only home directory must not break generation.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from fa.config import _default_dir
from fa.contracts import GEN_MODES, GenJob

log = logging.getLogger(__name__)

HISTORY_FILE = "generation-history.json"
HISTORY_LIMIT = 200
RECORD_FIELDS = (
    "id", "mode", "status", "created", "prompt", "negative_prompt", "model",
    "seed", "steps", "cfg", "width", "height", "frames", "fps", "results",
    "error", "preview",
)


def default_history_path() -> Path:
    """Return the history file next to the application config."""
    return _default_dir() / HISTORY_FILE


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _number(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _integer(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def normalize_record(value: Any) -> dict[str, Any] | None:
    """Return a record with stable field types, or ``None`` when unusable."""
    if not isinstance(value, dict):
        return None
    record_id = _text(value.get("id")).strip()
    if not record_id:
        return None
    mode = _text(value.get("mode") or "t2i").strip().lower()
    if mode not in GEN_MODES:
        mode = "t2i"
    results = value.get("results")
    return {
        "id": record_id,
        "mode": mode,
        "status": _text(value.get("status") or "done").strip() or "done",
        "created": _number(value.get("created"), 0.0),
        "prompt": _text(value.get("prompt")),
        "negative_prompt": _text(value.get("negative_prompt")),
        "model": _text(value.get("model")),
        "seed": _integer(value.get("seed"), -1),
        "steps": _integer(value.get("steps"), 20),
        "cfg": _number(value.get("cfg"), 7.0),
        "width": _integer(value.get("width"), 1024),
        "height": _integer(value.get("height"), 1024),
        "frames": _integer(value.get("frames"), 24),
        "fps": _integer(value.get("fps"), 8),
        "results": ([_text(path) for path in results if _text(path).strip()]
                    if isinstance(results, (list, tuple)) else []),
        "error": _text(value.get("error")),
        "preview": _text(value.get("preview")),
    }


def record_from_job(job: GenJob) -> dict[str, Any]:
    """Build a history record from a finished or failed job."""
    request = job.request
    record = {
        "id": job.id,
        "mode": request.mode,
        "status": job.status,
        "created": job.created,
        "prompt": request.prompt,
        "negative_prompt": request.negative_prompt,
        "model": request.model or job.settings.model,
        "seed": request.seed,
        "steps": request.steps,
        "cfg": request.cfg,
        "width": request.width,
        "height": request.height,
        "frames": request.frames,
        "fps": request.fps,
        "results": list(job.results),
        "error": job.error or "",
        "preview": job.preview or "",
    }
    return normalize_record(record) or {}


def record_to_settings(record: dict[str, Any]) -> dict[str, Any]:
    """Map a history record onto the fields the Generate drawer shows."""
    record = normalize_record(record) or normalize_record({"id": "?"}) or {}
    mode = record.get("mode") or "t2i"
    return {
        "mode": mode,
        "video": mode in ("t2v", "i2v"),
        "prompt": record.get("prompt") or "",
        "negative_prompt": record.get("negative_prompt") or "",
        "model": record.get("model") or "",
        "seed": record.get("seed", -1),
        "steps": record.get("steps", 20),
        "cfg": record.get("cfg", 7.0),
        "width": record.get("width", 1024),
        "height": record.get("height", 1024),
        "frames": record.get("frames", 24),
        "fps": record.get("fps", 8),
    }


class GenHistoryStore:
    """JSON-backed list of finished jobs, newest first."""

    def __init__(self, path=None, limit: int = HISTORY_LIMIT):
        self.path = Path(path) if path is not None else default_history_path()
        self.limit = max(1, int(limit))
        self._lock = threading.Lock()
        self._records = self._read()

    # -- reading --------------------------------------------------------
    def _read(self) -> list[dict[str, Any]]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError as exc:
            log.warning("Could not read generation history: %s", exc)
            return []
        try:
            value = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            log.warning("Ignoring a corrupt generation history: %s", exc)
            return []
        if not isinstance(value, list):
            log.warning("Ignoring a generation history that is not a list")
            return []
        records = [record for record in (normalize_record(item) for item in value)
                   if record is not None]
        return records[:self.limit]

    def records(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(record) for record in self._records]

    def get(self, record_id: str) -> dict[str, Any] | None:
        with self._lock:
            for record in self._records:
                if record.get("id") == record_id:
                    return dict(record)
        return None

    # -- writing --------------------------------------------------------
    def add(self, record: Any) -> dict[str, Any] | None:
        """Store one record and prune the oldest; returns the normalized record."""
        clean = normalize_record(record)
        if clean is None:
            log.warning("Ignoring a generation history record without an id")
            return None
        with self._lock:
            self._records.insert(0, clean)
            del self._records[self.limit:]
            self._write()
        return dict(clean)

    def add_job(self, job: GenJob) -> dict[str, Any] | None:
        return self.add(record_from_job(job))

    def _write(self) -> None:
        payload = json.dumps(self._records, ensure_ascii=False, indent=2) + "\n"
        tmp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".history-", suffix=".json",
                                       dir=self.path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path)
            tmp = None
        except OSError as exc:
            log.warning("Could not save generation history: %s", exc)
        finally:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    log.debug("Could not remove a history temp file: %s", exc)
