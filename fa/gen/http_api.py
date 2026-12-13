"""Generic OpenAI-compatible / custom HTTP image and video backend."""

from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any

from fa.contracts import GenRequest, GenResult, GenSettings

from .base import (
    MAX_MEDIA_BYTES,
    BackendError,
    GenerationBackend,
    check_cancel,
    download_url,
    emit,
    http_json,
    http_request,
    output_filename,
    random_seed,
    resolve_output_dir,
    save_base64,
    validate_http_url,
)


def _clamp(value: Any, low: int, high: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(low, min(high, number))


class HttpApiBackend(GenerationBackend):
    name = "http"

    def _base(self, settings: GenSettings | None = None) -> str:
        settings = settings or self.settings
        extra = settings.extra or {}
        base = settings.http_url or extra.get("http_url") or extra.get("base_url") or ""
        base = str(base).strip()
        if not base:
            host = settings.host or "127.0.0.1"
            port = settings.port or 8080
            base = f"http://{host}:{port}"
        return validate_http_url(base.rstrip("/"))

    def available(self) -> bool:
        return True

    def test_connection(self, settings: GenSettings | None = None) -> tuple[bool, str]:
        try:
            base = self._base(settings)
        except BackendError as exc:
            return False, str(exc)
        for path in ("/healthz", "/v1/models", "/"):
            try:
                status, _ = http_request(base + path, timeout=3)
            except BackendError as exc:
                return False, str(exc)
            if status < 500:
                return True, f"HTTP endpoint reachable at {base} (HTTP {status})"
        return False, f"HTTP endpoint at {base} did not answer."

    def free_vram(self, settings: GenSettings | None = None) -> None:
        return None

    # -- media extraction -------------------------------------------------
    @staticmethod
    def _entries(payload: Any) -> list[Any]:
        if not isinstance(payload, dict):
            return []
        candidates: list[Any] = []
        for key in ("data", "images", "videos"):
            value = payload.get(key)
            if isinstance(value, list):
                candidates.extend(value)
            elif value is not None:
                candidates.append(value)
        for key in ("image", "video", "output", "b64_json", "url"):
            value = payload.get(key)
            if value is not None:
                candidates.append(value)
        return candidates

    def _save_entry(self, entry: Any, outdir: Path, mode: str, job_id: str,
                    index: int, default_ext: str) -> str | None:
        ext = default_ext
        data: str | None = None
        url: str | None = None
        if isinstance(entry, str):
            if entry.startswith(("http://", "https://")):
                url = validate_http_url(entry)
            elif entry.startswith("data:"):
                data = entry
            else:
                data = entry
        elif isinstance(entry, dict):
            data = entry.get("b64_json") or entry.get("b64") or entry.get("base64") or entry.get("data")
            url = entry.get("url")
            if isinstance(url, str) and url:
                url = validate_http_url(url)
            explicit = entry.get("format") or entry.get("ext")
            if explicit:
                ext = "." + str(explicit).lstrip(".")
            elif url:
                suffix = Path(str(url).split("?", 1)[0]).suffix
                if suffix:
                    ext = suffix
        if data:
            return str(save_base64(str(data), outdir, mode, job_id, ext, index=index))
        if url:
            dest = output_filename(outdir, mode, job_id, ext, index=index)
            download_url(str(url), dest)
            return str(dest)
        return None

    def _collect(self, payload: Any, raw: bytes, content_type: str,
                 outdir: Path, mode: str, job_id: str, default_ext: str) -> list[str]:
        paths: list[str] = []
        entries = self._entries(payload)
        for index, entry in enumerate(entries):
            saved = self._save_entry(entry, outdir, mode, job_id, index, default_ext)
            if saved:
                paths.append(saved)
        if not paths and raw:
            sniffed = content_type if content_type.startswith(("image/", "video/")) else _sniff(raw)
            if sniffed:
                if len(raw) > MAX_MEDIA_BYTES:
                    raise BackendError("HTTP endpoint returned an oversized media payload")
                ext = ".mp4" if sniffed.startswith("video/") else default_ext
                path = output_filename(outdir, mode, job_id, ext)
                path.write_bytes(raw)
                paths.append(str(path))
        return paths

    def _image_payload(self, request: GenRequest, size: str, seed: int,
                       settings: GenSettings) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": request.model or settings.model or "local",
            "prompt": request.prompt,
            "negative_prompt": request.negative_prompt,
            "n": _clamp(request.batch, 1, 8, 1),
            "size": size,
            "seed": seed,
            "steps": _clamp(request.steps, 1, 150, 20),
            "cfg_scale": float(request.cfg),
            "response_format": "b64_json",
        }
        if request.mode == "i2i":
            if not request.init_image:
                raise BackendError("Image-to-image needs a source image.")
            payload["image"] = "data:image/png;base64," + base64.b64encode(request.init_image).decode("ascii")
            payload["denoise"] = float(request.denoise)
        return payload

    def _video_payload(self, request: GenRequest, seed: int,
                       settings: GenSettings) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": request.model or settings.model or "local",
            "prompt": request.prompt,
            "negative_prompt": request.negative_prompt,
            "width": _clamp(request.width, 64, 4096, 1024),
            "height": _clamp(request.height, 64, 4096, 1024),
            "frames": _clamp(request.frames, 1, 600, 24),
            "fps": _clamp(request.fps, 1, 60, 8),
            "motion_strength": float(request.motion_strength),
            "seed": seed,
            "steps": _clamp(request.steps, 1, 150, 20),
            "cfg_scale": float(request.cfg),
        }
        if request.duration:
            payload["duration"] = float(request.duration)
        if request.mode == "i2v":
            if not request.init_image:
                raise BackendError("Image-to-video needs a source image.")
            payload["image"] = "data:image/png;base64," + base64.b64encode(request.init_image).decode("ascii")
        return payload

    def generate(self, request: GenRequest, settings: GenSettings | None = None,
                 progress=None, cancel=None) -> GenResult:
        settings = settings or self.settings
        base = self._base(settings)
        check_cancel(cancel)
        outdir = resolve_output_dir(settings.extra.get("output_dir"))
        job_id = str(settings.extra.get("job_id") or "http")
        seed = int(request.seed) if request.seed >= 0 else random_seed()
        size = f"{_clamp(request.width, 64, 4096, 1024)}x{_clamp(request.height, 64, 4096, 1024)}"

        if request.mode in ("t2i", "i2i"):
            emit(progress, progress=0.05, message="Sending image request")
            payload = self._image_payload(request, size, seed, settings)
            status, parsed, raw = http_json(base + "/v1/images/generations", payload, timeout=600)
            content_type = ""
            if status in (404, 405) or (status >= 400 and parsed is None):
                status, parsed, raw = http_json(base + "/generate", payload, timeout=600)
            if status >= 400:
                message = _message(parsed, raw)
                raise BackendError(f"HTTP image endpoint failed (HTTP {status}): {message}")
            check_cancel(cancel)
            paths = self._collect(parsed, raw, content_type, outdir, request.mode, job_id, ".png")
            if not paths:
                raise BackendError("HTTP image endpoint returned no image.")
            response_seed = seed
            if isinstance(parsed, dict) and isinstance(parsed.get("seed"), int):
                response_seed = int(parsed["seed"])
            emit(progress, progress=1.0, step=1, total_steps=1, message="Generation complete")
            metadata = {
                "engine": "http",
                "model": payload.get("model", ""),
                "prompt": request.prompt,
                "negative_prompt": request.negative_prompt,
                "seed": response_seed,
                "steps": int(request.steps),
                "cfg": float(request.cfg),
                "width": _clamp(request.width, 64, 4096, 1024),
                "height": _clamp(request.height, 64, 4096, 1024),
                "endpoint": base,
                "created": time.time(),
            }
            return GenResult(paths=paths, metadata=metadata, seed=response_seed)

        # t2v / i2v
        emit(progress, progress=0.05, message="Sending video request")
        payload = self._video_payload(request, seed, settings)
        status, parsed, raw = http_json(base + "/video", payload, timeout=600)
        if status in (404, 405):
            raise BackendError(
                "The HTTP endpoint has no video route configured (POST /video returned 404)."
            )
        if status >= 400:
            raise BackendError(f"HTTP video endpoint failed (HTTP {status}): {_message(parsed, raw)}")
        check_cancel(cancel)
        paths = self._collect(parsed, raw, "", outdir, request.mode, job_id, ".mp4")
        if not paths:
            raise BackendError("HTTP video endpoint returned no clip.")
        emit(progress, progress=1.0, message="Generation complete")
        metadata = {
            "engine": "http",
            "model": payload.get("model", ""),
            "prompt": request.prompt,
            "negative_prompt": request.negative_prompt,
            "seed": seed,
            "steps": int(request.steps),
            "cfg": float(request.cfg),
            "width": payload.get("width"),
            "height": payload.get("height"),
            "frames": payload.get("frames"),
            "fps": payload.get("fps"),
            "duration": payload.get("duration"),
            "endpoint": base,
            "created": time.time(),
        }
        return GenResult(paths=paths, metadata=metadata, seed=seed)


def _sniff(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG\r\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    if b"ftyp" in raw[:16]:
        return "video/mp4"
    if raw.startswith(b"\x1aE\xdf\xa3"):
        return "video/webm"
    return ""


def _message(parsed: Any, raw: bytes) -> str:
    if isinstance(parsed, dict):
        for key in ("error", "message", "detail"):
            value = parsed.get(key)
            if isinstance(value, dict):
                value = value.get("message") or value.get("detail")
            if value:
                return str(value)[:400]
    return raw.decode("utf-8", errors="replace").strip()[:400] or "no response body"
