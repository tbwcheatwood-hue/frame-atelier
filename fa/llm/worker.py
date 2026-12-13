"""Background LM Studio text worker with live streaming and cancellation."""

from __future__ import annotations

import copy
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from fa.contracts import LLMConfig

from .lmstudio import LLMCancelled, LMStudioClient
from .prompts import build_messages, parse_response

log = logging.getLogger(__name__)


@dataclass
class TextJob:
    id: str
    workflow: str
    payload: dict[str, Any]
    status: str = "queued"
    text: str = ""
    result: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    created: float = field(default_factory=time.time)
    config: LLMConfig = field(default_factory=LLMConfig)

    @property
    def active(self) -> bool:
        return self.status in ("queued", "running")

    @property
    def finished(self) -> bool:
        return self.status in ("done", "failed", "canceled")


class LLMWorker:
    """One daemon FIFO worker; the UI polls or listens through ``on_change``."""

    def __init__(self, client_factory: Callable[[LLMConfig], Any] | None = None,
                 on_change: Callable[[TextJob], None] | None = None):
        self.client_factory = client_factory or (lambda config: LMStudioClient(config))
        self.on_change = on_change
        self._condition = threading.Condition()
        self._jobs: dict[str, TextJob] = {}
        self._queue: list[str] = []
        self._cancel: dict[str, threading.Event] = {}
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="fa-llm",
                                        daemon=True)
        self._thread.start()

    def submit(self, workflow: str, payload: dict,
               config: LLMConfig | None = None) -> TextJob:
        if self._closed:
            raise RuntimeError("LLM worker is closed.")
        config = copy.deepcopy(config or LLMConfig())
        job = TextJob(id=uuid.uuid4().hex, workflow=workflow,
                      payload=copy.deepcopy(payload or {}), config=config)
        with self._condition:
            self._jobs[job.id] = job
            self._queue.append(job.id)
            self._condition.notify_all()
        self._notify(job)
        return job

    def cancel(self, job_id: str) -> bool:
        with self._condition:
            job = self._jobs.get(job_id)
            if job is None or job.finished:
                return False
            if job.status == "queued":
                job.status = "canceled"
                job.error = "Canceled"
                try:
                    self._queue.remove(job_id)
                except ValueError:
                    pass
            else:
                event = self._cancel.get(job_id)
                if event is not None:
                    event.set()
                job.status = "canceled"
                job.error = "Canceled"
            self._condition.notify_all()
        self._notify(job)
        return True

    def cancel_all(self) -> None:
        with self._condition:
            ids = [job.id for job in self._jobs.values() if job.active]
        for job_id in ids:
            self.cancel(job_id)

    def get(self, job_id: str) -> TextJob | None:
        with self._condition:
            return self._jobs.get(job_id)

    def jobs(self) -> list[TextJob]:
        with self._condition:
            return list(self._jobs.values())

    def wait(self, job_id: str | None = None, timeout: float | None = None) -> TextJob | None:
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

    def close(self, timeout: float = 2.0) -> None:
        with self._condition:
            self._closed = True
            for event in self._cancel.values():
                event.set()
            for job in self._jobs.values():
                if job.status == "queued":
                    job.status = "canceled"
            self._queue.clear()
            self._condition.notify_all()
        self._thread.join(timeout)
        if self._thread.is_alive():
            log.debug("LM Studio worker is still finishing after close()")

    def _notify(self, job: TextJob) -> None:
        callback = self.on_change
        if callback is not None:
            try:
                callback(job)
            except Exception as exc:  # a UI callback must not kill the worker
                log.debug("LLM on_change callback failed: %s", exc)

    def _run(self) -> None:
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
                event = threading.Event()
                self._cancel[job_id] = event
                job.status = "running"
            self._notify(job)
            client = None
            try:
                client = self.client_factory(job.config)
                messages = build_messages(job.workflow, job.payload)

                def progress(full_text: str, chunk: str) -> None:
                    with self._condition:
                        if job.status == "running":
                            job.text = str(full_text or job.text)
                            self._condition.notify_all()
                    self._notify(job)

                response = client.chat(messages, stream=job.config.streaming,
                                       progress=progress, cancel=event)
                text = getattr(response, "text", "") or job.text
                with self._condition:
                    if event.is_set():
                        job.status = "canceled"
                        job.error = "Canceled"
                    else:
                        job.text = text
                        job.result = parse_response(job.workflow, text)
                        job.status = "done"
                    self._condition.notify_all()
            except LLMCancelled:
                with self._condition:
                    job.status = "canceled"
                    job.error = "Canceled"
                    self._condition.notify_all()
            except Exception as exc:
                with self._condition:
                    if event.is_set():
                        job.status = "canceled"
                        job.error = "Canceled"
                    else:
                        job.status = "failed"
                        job.error = str(exc) or type(exc).__name__
                    self._condition.notify_all()
            finally:
                if client is not None:
                    try:
                        client.close()
                    except (OSError, RuntimeError) as exc:
                        log.debug("LM Studio client close failed: %s", exc)
                with self._condition:
                    self._cancel.pop(job_id, None)
                    self._condition.notify_all()
                self._notify(job)
