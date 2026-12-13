"""Audio track helpers: probe, waveform peaks and FFmpeg mux plans.

No Qt and no project imports. A project's ``audio`` mapping is validated in
``fa.model``; this module only reads the fields it needs and never raises for a
missing or unreadable file.
"""

from __future__ import annotations

import array
import math
import shutil
import subprocess
import sys
from pathlib import Path

SAMPLE_RATE = 8_000
MAX_SECONDS = 180.0
MAX_BUCKETS = 4_000
MIN_BUCKETS = 8
PROBE_TIMEOUT = 10
DECODE_TIMEOUT = 30

AUDIO_SUFFIXES = (".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac",
                  ".webm", ".mp4")
MUX_SUFFIXES = (".mp4", ".webm")


def audio_path(audio) -> Path | None:
    """Return the track path when the mapping has a usable string."""
    if not isinstance(audio, dict):
        return None
    path = audio.get("path")
    if not isinstance(path, str) or not path.strip():
        return None
    return Path(path).expanduser()


def probe_audio(path, timeout: float = PROBE_TIMEOUT) -> float | None:
    """Return the track duration in seconds, or None when it is unreadable."""
    source = Path(path).expanduser() if path else None
    ffprobe = shutil.which("ffprobe")
    if not source or not ffprobe or not source.is_file():
        return None
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(source)],
            capture_output=True, text=True, timeout=timeout, check=False)
        if out.returncode != 0:
            return None
        duration = float(out.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if not math.isfinite(duration) or duration <= 0:
        return None
    return duration


def waveform_peaks(path, buckets: int = 600, max_seconds: float = MAX_SECONDS,
                   timeout: float = DECODE_TIMEOUT) -> list[float]:
    """Decode a track to mono 16-bit and return one 0..1 peak per bucket."""
    source = Path(path).expanduser() if path else None
    ffmpeg = shutil.which("ffmpeg")
    if not source or not ffmpeg or not source.is_file():
        return []
    try:
        count = int(buckets)
    except (TypeError, ValueError):
        count = 600
    count = max(MIN_BUCKETS, min(MAX_BUCKETS, count))
    try:
        cap = max(0.1, float(max_seconds))
    except (TypeError, ValueError):
        cap = MAX_SECONDS
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
           "-i", str(source), "-vn", "-t", f"{cap:.3f}", "-ac", "1",
           "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1"]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0 or not result.stdout:
        return []
    raw = result.stdout
    samples = array.array("h")
    samples.frombytes(raw[:len(raw) - len(raw) % 2])
    if sys.byteorder == "big":
        samples.byteswap()
    if not samples:
        return []
    per_bucket = max(1, math.ceil(len(samples) / count))
    peaks: list[float] = []
    for start in range(0, len(samples), per_bucket):
        window = samples[start:start + per_bucket]
        if not window:
            continue
        peak = max(max(window), -min(window))
        peaks.append(min(1.0, peak / 32768.0))
        if len(peaks) >= count:
            break
    return peaks


def mux_plan(audio, suffix: str, start: float, end: float,
             video_seconds: float | None = None) -> dict | None:
    """Build the FFmpeg video+audio plan for a clipped export.

    Positive ``offset`` delays the track in the shot, negative trims its head.
    A short track is padded with silence to the video length, so ``-shortest``
    never cuts the picture and a missing tail never stalls the export.
    """
    if suffix not in MUX_SUFFIXES or not isinstance(audio, dict):
        return None
    if audio.get("muted"):
        return None
    source = audio_path(audio)
    if source is None or not source.is_file():
        return None
    try:
        first = max(0.0, float(start))
        last = max(first, float(end))
        offset = float(audio.get("offset", 0.0))
        volume = float(audio.get("volume", 1.0))
    except (TypeError, ValueError, OverflowError):
        return None
    if not all(math.isfinite(value) for value in (first, last, offset, volume)):
        return None
    span = last - first
    if span <= 0:
        return None
    volume = min(2.0, max(0.0, volume))
    # Audio sample time at project time T is T - offset. Seek to the first
    # audible sample and pad silence when the range starts before the track.
    seek = max(0.0, first - offset)
    delay = max(0.0, offset - first)
    take = span + delay
    filters = [f"volume={volume:.4f}"]
    if delay:
        filters.append(f"adelay={int(round(delay * 1000))}:all=1")
    try:
        target = max(0.001, float(video_seconds)) if video_seconds is not None else span
    except (TypeError, ValueError, OverflowError):
        target = span
    if not math.isfinite(target):
        target = span
    filters.append(f"atrim=duration={span:.6f}")
    filters.append(f"apad=whole_dur={max(span, target):.6f}")
    codec = (["-c:a", "aac", "-b:a", "192k"] if suffix == ".mp4"
             else ["-c:a", "libopus", "-b:a", "160k"])
    return {
        "path": str(source),
        "input_args": ["-ss", f"{seek:.6f}", "-t", f"{take:.6f}", "-i", str(source)],
        "filter": ",".join(filters),
        "codec_args": codec,
        "span": span,
    }


def audio_missing(project) -> bool:
    """True when the project names an audio file that is not on disk."""
    audio = project.get("audio") if isinstance(project, dict) else None
    if not isinstance(audio, dict):
        return False
    source = audio_path(audio)
    return source is not None and not source.is_file()
