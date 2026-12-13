"""Prepare a source image for image-to-video generation.

Stock photos and canvas renders can be far larger than a video model accepts.
Every image-to-video job runs through :func:`prepare_i2v_image` first, so the
uploaded image is RGB, exactly the target size, and both sides are divisible by
16.  That avoids out-of-memory errors and latent-size validation failures in
ComfyUI video nodes.

Only Pillow and the standard library are used.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

ASPECT_SIZES: dict[str, tuple[int, int]] = {
    "16:9": (1280, 720),
    "9:16": (720, 1280),
    "1:1": (960, 960),
}
FIT_MODES = ("cover", "contain")

_MIN_SIZE = 16
_MAX_SIZE = 4096
_DEFAULT_LONG_EDGE = 1280


def _clamp_round(value: Any, multiple: int = 16) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        number = multiple
    number = max(_MIN_SIZE, min(_MAX_SIZE, number))
    return max(multiple, int(round(number / multiple)) * multiple)


def normalize_size(width: Any, height: Any, multiple: int = 16) -> tuple[int, int]:
    """Round a size to a multiple of 16 inside ComfyUI's usable range."""
    step = max(1, int(multiple or 16))
    return _clamp_round(width, step), _clamp_round(height, step)


def target_size(aspect: str = "16:9", long_edge: int = 1280) -> tuple[int, int]:
    """Return the video size for an aspect preset, long edge included."""
    key = str(aspect or "").strip()
    if key not in ASPECT_SIZES:
        key = "16:9"
    width, height = ASPECT_SIZES[key]
    try:
        edge = int(long_edge)
    except (TypeError, ValueError):
        edge = 1280
    if edge <= 0:
        edge = 1280
    if edge == _DEFAULT_LONG_EDGE:
        return width, height
    longest = max(width, height)
    if edge == longest:
        return width, height
    scale = edge / longest
    return (_clamp_round(width * scale), _clamp_round(height * scale))


def _load_image(source: Any) -> Image.Image:
    try:
        if isinstance(source, Image.Image):
            image = source.copy()
        elif isinstance(source, (bytes, bytearray, memoryview)):
            with Image.open(io.BytesIO(bytes(source))) as opened:
                image = opened.copy()
        elif isinstance(source, (str, Path)):
            with Image.open(Path(source).expanduser()) as opened:
                image = opened.copy()
        else:
            raise TypeError(f"unsupported source type {type(source).__name__}")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Could not read the I2V source image: {exc}") from exc
    try:
        image = ImageOps.exif_transpose(image)
        return image.convert("RGB")
    except Exception as exc:
        raise ValueError(f"Could not read the I2V source image: {exc}") from exc


def prepare_i2v_image(source: Any, width: int = 1280, height: int = 720,
                      fit: str = "cover", fmt: str = "PNG") -> bytes:
    """Normalise a source image for an image-to-video workflow."""
    fit_mode = str(fit or "cover").strip().lower()
    if fit_mode not in FIT_MODES:
        raise ValueError(f"Unknown I2V fit mode: {fit!r}")
    target_width, target_height = normalize_size(width, height)
    image = _load_image(source)
    source_width, source_height = image.size
    if not source_width or not source_height:
        raise ValueError("Could not read the I2V source image: empty image")

    if fit_mode == "cover":
        scale = max(target_width / source_width, target_height / source_height)
        scaled = (max(1, round(source_width * scale)),
                  max(1, round(source_height * scale)))
        resized = image.resize(scaled, Image.LANCZOS)
        left = max(0, (scaled[0] - target_width) // 2)
        top = max(0, (scaled[1] - target_height) // 2)
        canvas = resized.crop((left, top, left + target_width, top + target_height))
    else:
        scale = min(target_width / source_width, target_height / source_height)
        scaled = (max(1, round(source_width * scale)),
                  max(1, round(source_height * scale)))
        resized = image.resize(scaled, Image.LANCZOS)
        canvas = Image.new("RGB", (target_width, target_height), (0, 0, 0))
        canvas.paste(resized, (max(0, (target_width - scaled[0]) // 2),
                               max(0, (target_height - scaled[1]) // 2)))

    image_format = str(fmt or "PNG").strip().upper()
    options: dict[str, Any] = {}
    if image_format in ("JPEG", "JPG", "WEBP"):
        options["quality"] = 95
    buffer = io.BytesIO()
    canvas.save(buffer, format=image_format, **options)
    return buffer.getvalue()
