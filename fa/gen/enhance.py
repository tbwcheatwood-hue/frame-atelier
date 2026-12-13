"""Upscale and frame-interpolate finished clips with FFmpeg.

This is the local fallback for ComfyUI installs that have no upscale or RIFE
nodes: one decode in, one encode out, no machine-learning package and no Qt.

Only the standard library is imported. FFmpeg and ffprobe stay external
commands, as in :mod:`fa.render` and :mod:`fa.audio`.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

from .base import BackendError

PROBE_TIMEOUT = 30
ENCODE_TIMEOUT = 900
DEFAULT_QUALITY = 20
MAX_SIDE = 4096
MAX_SCALE = 4.0
MAX_FPS = 120
SUFFIXES = (".mp4", ".webm", ".gif")


def _finite(value, default):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _rate(value) -> float:
    """Parse ffprobe's ``30000/1001`` style frame rate."""
    try:
        return float(Fraction(str(value)))
    except (ValueError, ZeroDivisionError, TypeError):
        return 0.0


def _probe_json(path, extra: list[str]) -> dict:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise BackendError("ffprobe is not installed. Install FFmpeg to enhance clips.")
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-of", "json", *extra, str(path)],
            capture_output=True, text=True, timeout=PROBE_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise BackendError(f"Could not probe {path}: {exc}") from exc
    if result.returncode != 0:
        reason = (result.stderr or "").strip()[-400:] or "unknown ffprobe error"
        raise BackendError(f"Could not read the clip {path}: {reason}")
    try:
        payload = json.loads(result.stdout or "{}")
    except ValueError as exc:
        raise BackendError(f"ffprobe returned invalid data for {path}: {exc}") from exc
    return payload if isinstance(payload, dict) else {}


def probe_clip(path) -> dict:
    """Return ``width``, ``height``, ``fps``, ``frames`` and ``duration``.

    Raises :class:`BackendError` when ffprobe is missing or the file is not a
    readable video.
    """
    source = Path(str(path)).expanduser()
    if not source.is_file():
        raise BackendError(f"Clip not found: {source}")
    payload = _probe_json(source, [
        "-count_frames",
        "-show_entries", "stream=codec_type,width,height,avg_frame_rate,"
                         "nb_read_frames,nb_frames:format=duration",
    ])
    streams = payload.get("streams") or []
    video = next((stream for stream in streams
                  if str(stream.get("codec_type")) == "video"), None)
    if not isinstance(video, dict):
        raise BackendError(f"No video stream in {source}")
    try:
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
    except (TypeError, ValueError) as exc:
        raise BackendError(f"Could not read the size of {source}") from exc
    fps = _rate(video.get("avg_frame_rate") or video.get("r_frame_rate"))
    duration = _finite((payload.get("format") or {}).get("duration"), 0.0)
    try:
        frames = int(video.get("nb_read_frames") or video.get("nb_frames") or 0)
    except (TypeError, ValueError):
        frames = 0
    if not frames and duration and fps:
        frames = int(round(duration * fps))
    if width <= 0 or height <= 0 or fps <= 0:
        raise BackendError(f"Could not read the size or frame rate of {source}")
    return {
        "width": width,
        "height": height,
        "fps": round(fps, 4),
        "frames": max(0, frames),
        "duration": round(duration, 6),
    }


def _even(value: float) -> int:
    return max(2, int(round(value)) // 2 * 2)


def plan_enhance(path, scale=1.0, fps=None) -> dict:
    """Validate an enhance request and return the output size and frame rate.

    ``scale`` is a multiplier from 1 to 4. ``fps`` is the target frame rate and
    must be higher than the source rate. At least one of them must change the
    clip, and neither side of the result may pass 4096 pixels.
    """
    source = Path(str(path)).expanduser()
    factor = _finite(scale, -1.0)
    if not 1.0 <= factor <= MAX_SCALE:
        raise ValueError(f"Scale must be between 1.0 and {MAX_SCALE:g}.")
    info = probe_clip(source)
    target_fps = None
    if fps is not None and str(fps).strip() != "":
        rate = _finite(fps, -1.0)
        if not 1.0 <= rate <= MAX_FPS:
            raise ValueError(f"Frame rate must be between 1 and {MAX_FPS} fps.")
        if rate <= info["fps"] + 0.001:
            raise ValueError(
                f"Frame interpolation needs a rate above the source {info['fps']:g} fps.")
        target_fps = rate
    if factor == 1.0 and target_fps is None:
        raise ValueError("Set a scale above 1 or a higher frame rate to enhance a clip.")
    width = _even(info["width"] * factor)
    height = _even(info["height"] * factor)
    if width > MAX_SIDE or height > MAX_SIDE:
        raise ValueError(
            f"The result would be {width} × {height}; the maximum side is {MAX_SIDE} pixels.")
    return {
        "width": width,
        "height": height,
        "fps": target_fps or info["fps"],
        "scale": factor,
        "source": info,
    }


def _filter_chain(plan: dict) -> list[str]:
    chain: list[str] = []
    if plan["scale"] != 1.0:
        chain.append(f"scale={plan['width']}:{plan['height']}:flags=lanczos")
    if plan["fps"] > plan["source"]["fps"] + 0.001:
        chain.append(
            f"minterpolate=fps={plan['fps']:g}:mi_mode=mci:mc_mode=aobmc:vsbmc=1")
    return chain


def _codec_args(suffix: str, quality: int) -> tuple[list[str], bool]:
    """Return encoder arguments and whether a filter_complex is used."""
    if suffix == ".mp4":
        return (["-c:v", "libx264", "-preset", "veryfast", "-crf",
                 str(max(0, min(51, quality))), "-pix_fmt", "yuv420p",
                 "-c:a", "copy", "-movflags", "+faststart", "-f", "mp4"], False)
    if suffix == ".webm":
        return (["-c:v", "libvpx-vp9", "-b:v", "0", "-crf",
                 str(max(4, min(63, quality + 12))), "-row-mt", "1",
                 "-pix_fmt", "yuv420p", "-c:a", "copy", "-f", "webm"], False)
    if suffix == ".gif":
        return (["-an", "-loop", "0", "-f", "gif"], True)
    raise ValueError("Enhance supports .mp4, .webm and .gif clips.")


def _available_name(directory: Path, stem: str, suffix: str, tag: str) -> Path:
    candidate = directory / f"{stem}_{tag}{suffix}"
    number = 1
    while candidate.exists():
        candidate = directory / f"{stem}_{tag}-{number}{suffix}"
        number += 1
    return candidate


def enhance_clip(path, *, scale=1.0, fps=None, out_dir=None,
                 quality: int = DEFAULT_QUALITY) -> Path:
    """Write an upscaled and/or interpolated copy of ``path`` and return it.

    The source stays untouched, the destination is written atomically, and an
    existing file is never replaced because the name gets a numeric suffix.
    """
    source = Path(str(path)).expanduser()
    suffix = source.suffix.lower()
    if suffix not in SUFFIXES:
        raise ValueError("Enhance supports .mp4, .webm and .gif clips.")
    if not source.is_file():
        raise BackendError(f"Clip not found: {source}")
    plan = plan_enhance(source, scale, fps)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise BackendError("FFmpeg is not installed. Install it to enhance clips.")
    try:
        quality = int(quality)
    except (TypeError, ValueError):
        quality = DEFAULT_QUALITY
    directory = Path(str(out_dir)).expanduser() if out_dir else source.parent
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BackendError(f"Could not create the output folder {directory}: {exc}") from exc
    tags = []
    if plan["scale"] != 1.0:
        tags.append(f"{plan['scale']:g}x")
    if plan["fps"] > plan["source"]["fps"] + 0.001:
        tags.append(f"{plan['fps']:g}fps")
    destination = _available_name(directory, source.stem, suffix, "_".join(tags))
    fd, temp = tempfile.mkstemp(prefix=f".{source.stem}-", suffix=suffix, dir=directory)
    os.close(fd)
    chain = _filter_chain(plan)
    codec, complex_filter = _codec_args(suffix, quality)
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-i", str(source)]
    if complex_filter:
        graph = ",".join(chain + ["split[s0][s1];[s0]palettegen=max_colors=256[p];"
                                  "[s1][p]paletteuse=dither=sierra2_4a[out]"])
        cmd += ["-filter_complex", graph, "-map", "[out]"]
    elif chain:
        cmd += ["-vf", ",".join(chain)]
    cmd += codec + [temp]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                timeout=ENCODE_TIMEOUT, check=False)
        if result.returncode != 0 or not Path(temp).is_file() or not Path(temp).stat().st_size:
            reason = (result.stderr or "").strip()[-400:] or "FFmpeg produced no output"
            raise BackendError(f"Could not enhance {source.name}: {reason}")
        os.replace(temp, destination)
    except (OSError, subprocess.SubprocessError) as exc:
        raise BackendError(f"Could not enhance {source.name}: {exc}") from exc
    finally:
        if Path(temp).exists():
            try:
                os.unlink(temp)
            except OSError:
                pass
    return destination
