"""Backend contract and dependency-free helpers for the generation engine.

Only the Python standard library is imported here.  Optional packages such as
``torch``, ``diffusers`` or ``websocket-client`` are imported lazily inside the
concrete backends, so ``import fa.gen`` stays safe on a machine that has only
the base application installed.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import json
import logging
import os
import random
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from fa.contracts import GenRequest, GenResult, GenSettings, ProgressCallback

log = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_MEDIA_BYTES = 256 * 1024 * 1024


class BackendError(RuntimeError):
    """A generation backend could not run a job."""


class CancelledError(BackendError):
    """The user canceled the job."""


class GenerationBackend:
    """Common surface implemented by every local or remote backend."""

    name = "base"

    def __init__(self, settings: GenSettings | None = None):
        self.settings = settings or GenSettings()

    def available(self) -> bool:
        return True

    def test_connection(self, settings: GenSettings | None = None) -> tuple[bool, str]:
        return False, f"{self.name} does not report a connection state"

    def generate(self, request: GenRequest, settings: GenSettings | None = None,
                 progress: ProgressCallback | None = None,
                 cancel: Any = None) -> GenResult:
        raise BackendError(f"{self.name} does not implement generate()")

    def free_vram(self, settings: GenSettings | None = None) -> None:
        return None

    def list_checkpoints(self, settings: GenSettings | None = None) -> list[str]:
        """Return model names the backend offers, or an empty list."""
        return []

    def list_loras(self, settings: GenSettings | None = None) -> list[str]:
        """Return LoRA names the backend offers, or an empty list."""
        return []

    def _cancelled(self, cancel: Any) -> bool:
        if cancel is None:
            return False
        return cancel.is_set() if hasattr(cancel, "is_set") else bool(cancel)

    def _check_cancel(self, cancel: Any) -> None:
        if self._cancelled(cancel):
            raise CancelledError("Generation canceled.")


def _empty_cuda_cache() -> None:
    """Best-effort VRAM release; torch is optional and imported lazily."""
    try:
        import torch  # noqa: F401
    except ImportError:
        return
    try:
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except (RuntimeError, OSError) as exc:
        log.debug("Could not release the CUDA cache: %s", exc)


def validate_http_url(url: str) -> str:
    """Return a URL that is safe to send to an HTTP client."""
    text = str(url or "").strip()
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise BackendError(
            f"Only http:// and https:// URLs are supported, got: {text[:120] or 'empty'}")
    return text


def resolve_output_dir(path: Any = None) -> Path:
    """Create and return the directory generation output should land in."""
    out = Path(path).expanduser() if path else Path.cwd() / "generated"
    out.mkdir(parents=True, exist_ok=True)
    return out


def emit(callback: ProgressCallback | None, **fields: Any) -> None:
    """Call a progress callback with keyword facts, tolerating ``None``.

    The parameter is named ``callback`` so callers can pass a ``progress=``
    fact in ``fields`` without a keyword collision.
    """
    if not callable(callback):
        return
    try:
        callback(dict(fields))
    except TypeError:
        # A caller may expose a narrower callback; do not fail the job for it.
        pass


def random_seed() -> int:
    return random.SystemRandom().randrange(0, 2 ** 32)


def check_cancel(cancel: Any) -> None:
    if cancel is not None and cancel.is_set():
        raise CancelledError("Generation canceled.")


def output_filename(outdir: Any, mode: str, job_id: str, ext: str = ".png",
                    index: int | None = None) -> Path:
    """Build a clean, collision-free output filename with no spaces."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    ext = "." + ext.lstrip(".") if ext else ""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    suffix = f"-{index:02d}" if index is not None else ""
    base = f"gen_{mode}_{stamp}_{job_id[:6]}{suffix}"
    path = outdir / f"{base}{ext}"
    number = 1
    while path.exists():
        path = outdir / f"{base}-{number}{ext}"
        number += 1
    return path


def http_request(url: str, data: bytes | None = None,
                 headers: dict[str, str] | None = None, timeout: float = 15,
                 method: str | None = None,
                 max_bytes: int = MAX_RESPONSE_BYTES) -> tuple[int, bytes]:
    """Send one HTTP request and return ``(status, body)``.

    HTTP error responses are returned instead of raised so a backend can show
    the server's own message.  Connection failures raise :class:`BackendError`.
    """
    url = validate_http_url(url)
    hdrs = dict(headers or {})
    req = urllib.request.Request(
        url, data=data, headers=hdrs,
        method=method or ("POST" if data is not None else "GET"),
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            status = int(response.status)
            raw = response.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read(max_bytes + 1)
    except urllib.error.URLError as exc:
        raise BackendError(f"Cannot reach {url}: {exc.reason}") from exc
    except OSError as exc:
        raise BackendError(f"Cannot reach {url}: {exc}") from exc
    if len(raw) > max_bytes:
        raise BackendError(
            f"Response from {url} is larger than {max_bytes // (1024 * 1024)} MB")
    return status, raw


def http_json(url: str, payload: Any = None, headers: dict[str, str] | None = None,
              timeout: float = 15) -> tuple[int, Any, bytes]:
    body = None
    hdrs = dict(headers or {})
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    status, raw = http_request(url, body, hdrs, timeout)
    parsed: Any = None
    if raw:
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            parsed = None
    return status, parsed, raw


def download_url(url: str, path: Any, timeout: float = 120,
                 max_bytes: int = MAX_MEDIA_BYTES) -> Path:
    """Download to ``path`` atomically with a hard size limit."""
    url = validate_http_url(url)
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "FrameAtelier/0.1"})
    fd, temp = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".part",
                                dir=dest.parent)
    os.close(fd)
    written = 0
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response, \
                open(temp, "wb") as out:
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise BackendError(
                        f"Download from {url} is larger than {max_bytes // (1024 * 1024)} MB")
                out.write(chunk)
        if written == 0:
            raise BackendError(f"Download from {url} was empty")
        os.replace(temp, dest)
    except (urllib.error.URLError, OSError) as exc:
        raise BackendError(f"Could not download {url}: {exc}") from exc
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temp)
    return dest


def save_base64(data: str, outdir: Any, mode: str, job_id: str, ext: str = ".png",
                index: int | None = None) -> Path:
    if "," in data and data.lstrip().startswith("data:"):
        data = data.split(",", 1)[1]
    try:
        raw = base64.b64decode(data)
    except (ValueError, binascii.Error) as exc:
        raise BackendError(f"Backend returned invalid base64 media: {exc}") from exc
    if len(raw) > MAX_MEDIA_BYTES:
        raise BackendError(
            f"Backend returned media larger than {MAX_MEDIA_BYTES // (1024 * 1024)} MB")
    path = output_filename(outdir, mode, job_id, ext, index=index)
    path.write_bytes(raw)
    return path


def make_backend(settings: GenSettings, output_dir=None) -> GenerationBackend:
    """Resolve ``settings.backend`` to a concrete backend with lazy imports."""
    if output_dir is not None:
        settings.extra = dict(settings.extra or {})
        settings.extra.setdefault("output_dir", str(output_dir))
    kind = (settings.backend or "comfyui").strip().lower().replace("-", "_")
    compact = kind.replace(" ", "")
    if "comfy" in compact:
        from .comfyui import ComfyUIBackend
        return ComfyUIBackend(settings)
    if "diffuser" in compact or compact in ("local",):
        from .diffusers_local import DiffusersLocalBackend
        return DiffusersLocalBackend(settings)
    if any(word in compact for word in ("http", "openai", "api", "custom")):
        from .http_api import HttpApiBackend
        return HttpApiBackend(settings)
    raise BackendError(f"Unknown generation backend: {settings.backend!r}")


def builtin_workflow(mode: str) -> dict[str, Any]:
    """Load the shipped workflow template for a generation mode."""
    path = Path(__file__).resolve().parent / "workflows" / f"{mode}.json"
    if not path.is_file():
        raise BackendError(f"No workflow template for mode {mode!r}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackendError(f"Could not read workflow {path}: {exc}") from exc


def load_workflow(settings: GenSettings, request: GenRequest, *,
                  seed: int | None = None,
                  overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Load an editable template and substitute the request's values."""
    from .comfyui import ComfyUIBackend, substitute

    backend = ComfyUIBackend(settings)
    template, _ = backend.load_workflow_template(request, settings)
    context = backend._context(request, settings, None)
    if seed is not None and seed >= 0:
        context["seed"] = int(seed)
    if request.seed >= 0:
        context["seed"] = int(request.seed)
    for key, value in (overrides or {}).items():
        context[str(key).strip("%")] = value
    return _strip_private(substitute(template, context))


def _strip_private(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _strip_private(item) for key, item in value.items()
                if not str(key).startswith("_")}
    if isinstance(value, list):
        return [_strip_private(item) for item in value]
    return value
