"""Background generation queue with live progress, cancellation and VRAM cleanup."""

from __future__ import annotations

import copy
import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from fa.contracts import GenJob, GenRequest, GenSettings

from .base import BackendError, CancelledError, GenerationBackend, _empty_cuda_cache, make_backend

log = logging.getLogger(__name__)


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


class GenerationQueue:
    """One or more worker threads process jobs FIFO.

    ``submit`` never raises for backend failures: the job moves to ``failed``
    with an error string.  ``on_change(job)`` is called after every mutation so
    a UI can poll or be notified from its own thread.
    """

    def __init__(self, backend_factory: Callable[[GenSettings], GenerationBackend] | None = None,
                 output_dir=None, max_workers: int = 1, on_change: Callable[[GenJob], None] | None = None,
                 history_store=None):
        self.output_dir = Path(output_dir) if output_dir is not None else Path.cwd() / "generated"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.max_workers = max(1, int(max_workers))
        self.on_change = on_change
        self.backend_factory = backend_factory or (lambda settings: make_backend(settings))
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._jobs: dict[str, GenJob] = {}
        self._cancel: dict[str, threading.Event] = {}
        self._history_store = history_store
        self._recorded: set[str] = set()
        self._queue: list[str] = []
        self._closed = False
        self._workers = [threading.Thread(target=self._worker, name=f"fa-gen-{i}", daemon=True)
                         for i in range(self.max_workers)]
        for worker in self._workers:
            worker.start()

    # -- public API -----------------------------------------------------

    def submit(self, request: GenRequest, settings: GenSettings) -> GenJob:
        if self._closed:
            raise RuntimeError("Generation queue is closed.")
        job = GenJob(id=uuid.uuid4().hex, request=copy.deepcopy(request),
                     settings=copy.deepcopy(settings), total_steps=int(request.steps),
                     message="Queued")
        with self._condition:
            self._jobs[job.id] = job
            self._queue.append(job.id)
            self._condition.notify()
        self._notify(job)
        return job

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.finished:
                return False
            if job.status == "queued":
                job.status = "canceled"
                job.message = "Canceled"
                try:
                    self._queue.remove(job_id)
                except ValueError:
                    pass
                self._condition.notify_all()
            else:
                event = self._cancel.get(job_id)
                if event is not None:
                    event.set()
                job.message = "Canceling"
            self._condition.notify_all()
        self._notify(job)
        return True

    def cancel_all(self) -> None:
        with self._lock:
            ids = [job.id for job in self._jobs.values() if job.active]
        for job_id in ids:
            self.cancel(job_id)

    def jobs(self) -> list[GenJob]:
        with self._lock:
            return list(self._jobs.values())

    def get(self, job_id: str) -> GenJob | None:
        with self._lock:
            return self._jobs.get(job_id)

    def wait(self, job_id: str | None = None, timeout: float | None = None) -> GenJob | None:
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._condition:
            while True:
                if job_id is None:
                    if not any(job.active for job in self._jobs.values()):
                        return None
                else:
                    job = self._jobs.get(job_id)
                    if job is None or job.finished:
                        return job
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return self._jobs.get(job_id) if job_id else None
                self._condition.wait(remaining)

    def free_vram(self) -> None:
        """Run the post-job cleanup hook immediately (ComfyUI /free + torch)."""
        settings = GenSettings()
        with self._lock:
            if self._jobs:
                settings = copy.deepcopy(
                    sorted(self._jobs.values(), key=lambda job: job.created)[-1].settings)
        try:
            backend = self.backend_factory(settings)
            backend.free_vram()
        except (BackendError, OSError, RuntimeError) as exc:
            log.debug("VRAM cleanup failed: %s", exc)
        _empty_cuda_cache()

    # -- persisted history ---------------------------------------------
    @property
    def history_store(self):
        return self._history_store

    def attach_history(self, store):
        """Use ``store`` for job records and return the prior records."""
        with self._lock:
            self._history_store = store
        return store.records() if store is not None else []

    def _record_job(self, job: GenJob) -> None:
        store = self._history_store
        if store is None:
            return
        with self._lock:
            if job.id in self._recorded:
                return
            self._recorded.add(job.id)
        try:
            store.add_job(job)
        except (OSError, TypeError, ValueError) as exc:
            log.warning("Could not save generation history: %s", exc)

    def close(self, timeout: float = 5.0) -> None:
        with self._condition:
            self._closed = True
            self._queue.clear()
            for job in self._jobs.values():
                if job.status == "queued":
                    job.status = "canceled"
                    job.message = "Canceled"
            for event in self._cancel.values():
                event.set()
            self._condition.notify_all()
        for worker in self._workers:
            worker.join(timeout)
            if worker.is_alive():
                log.debug("Worker %s is still finishing after close()", worker.name)

    # -- worker ---------------------------------------------------------

    def _notify(self, job: GenJob) -> None:
        callback = self.on_change
        if callback is not None:
            try:
                callback(job)
            except Exception as exc:  # a UI callback must not kill the worker
                log.debug("on_change callback failed: %s", exc)

    def _worker(self) -> None:
        while True:
            with self._condition:
                while not self._queue and not self._closed:
                    self._condition.wait()
                if self._closed and not self._queue:
                    return
                job_id = self._queue.pop(0)
                job = self._jobs.get(job_id)
                if job is None or job.status != "queued":
                    continue
                cancel = threading.Event()
                self._cancel[job_id] = cancel
                job.status = "running"
                job.message = "Starting"
            self._notify(job)
            backend: GenerationBackend | None = None
            try:
                settings = copy.deepcopy(job.settings)
                settings.extra = dict(settings.extra or {})
                settings.extra.setdefault("job_id", job.id)
                settings.extra.setdefault("output_dir", str(self.output_dir))
                backend = self.backend_factory(settings)
                report = lambda info: self._progress(job, info)
                result = backend.generate(job.request, settings, report, cancel)
                with self._lock:
                    if cancel.is_set():
                        job.status = "canceled"
                        job.message = "Canceled"
                    else:
                        job.status = "done"
                        job.progress = 1.0
                        job.message = "Complete"
                        job.results = list(result.paths)
                        job.metadata = dict(result.metadata or {})
                        job.preview = result.paths[0] if result.paths else job.preview
                        job.error = None
                        if result.seed is not None:
                            job.request.seed = result.seed
            except CancelledError:
                with self._lock:
                    job.status = "canceled"
                    job.message = "Canceled"
            except BackendError as exc:
                with self._lock:
                    if cancel.is_set():
                        job.status = "canceled"
                        job.message = "Canceled"
                    else:
                        job.status = "failed"
                        job.error = str(exc)
                        job.message = "Failed"
            except Exception as exc:  # defensive: a backend must never kill the worker
                with self._lock:
                    job.status = "failed"
                    job.error = f"{type(exc).__name__}: {exc}"
                    job.message = "Failed"
            finally:
                if backend is not None:
                    try:
                        backend.free_vram()
                    except (BackendError, OSError, RuntimeError) as exc:
                        log.debug("Post-job VRAM cleanup failed: %s", exc)
                else:
                    _empty_cuda_cache()
                with self._lock:
                    self._cancel.pop(job.id, None)
                    self._condition.notify_all()
                if job.status in ("done", "failed"):
                    self._record_job(job)
                self._notify(job)

    def _progress(self, job: GenJob, info: dict[str, Any]) -> None:
        with self._lock:
            if job.finished:
                return
            if "status" in info:
                job.status = info["status"]
            if "progress" in info:
                try:
                    job.progress = max(job.progress, min(0.99, float(info["progress"])))
                except (TypeError, ValueError):
                    pass
            step = _as_int(info.get("step"))
            if step is not None:
                job.step = max(0, step)
            total = _as_int(info.get("total_steps"))
            if total is not None and total > 0:
                job.total_steps = total
            if "message" in info:
                job.message = str(info["message"])
            if info.get("preview"):
                job.preview = str(info["preview"])
            if job.total_steps:
                job.progress = max(job.progress, min(0.99, job.step / job.total_steps))
            self._condition.notify_all()
        self._notify(job)
