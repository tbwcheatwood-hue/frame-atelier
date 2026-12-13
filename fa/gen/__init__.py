"""Pluggable local-first text-to-image and text-to-video engine.

Importing this package is cheap: no ML framework is imported at module load.
"""

from fa.contracts import GenJob, GenRequest, GenResult, GenSettings

from .base import (
    BackendError,
    CancelledError,
    GenerationBackend,
    builtin_workflow,
    load_workflow,
    make_backend,
)
from .queue import GenerationQueue

__all__ = [
    "BackendError",
    "CancelledError",
    "GenerationBackend",
    "GenerationQueue",
    "GenJob",
    "GenRequest",
    "GenResult",
    "GenSettings",
    "builtin_workflow",
    "load_workflow",
    "make_backend",
]
