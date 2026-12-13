"""Audio track helpers: probe, waveform peaks and FFmpeg mix plans.

No Qt imports. A project's ``audio`` mapping and the optional per-layer audio
fields are validated in ``fa.model``; this module only reads the fields it
needs and never raises for a missing or unreadable file.

Layer audio is one pass: a video layer with ``loop_mode`` set still needs the
clip's own sound only while its first pass plays, and a looping picture with a
single pass of sound is explicit here rather than silently repeated. Layer
audio starts at project time zero, follows ``trim_in``/``trim_out``, and can be
muted, levelled (``audio_volume``) or faded (``audio_fade`` in seconds).
"""

from __future__ import annotations

import array
import math
import shutil
import subprocess
import sys
from pathlib import Path

from fa.model import effective_visibility

SAMPLE_RATE = 8_000
MAX_SECONDS = 180.0
MAX_BUCKETS = 4_000
MIN_BUCKETS = 8
PROBE_TIMEOUT = 10
DECODE_TIMEOUT = 30

AUDIO_SUFFIXES = (".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac",
                  ".webm", ".mp4")
MUX_SUFFIXES = (".mp4", ".webm")
MAX_LAYER_VOLUME = 2.0
MAX_FADE_SECONDS = 10.0
_AUDIO_STREAM_CACHE: dict[str, bool] = {}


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


def has_audio_stream(path, timeout: float = PROBE_TIMEOUT) -> bool:
    """True when ``path`` has at least one audio stream. Cached per path."""
    source = Path(path).expanduser() if path else None
    if source is None or not source.is_file():
        return False
    key = str(source.resolve())
    if key in _AUDIO_STREAM_CACHE:
        return _AUDIO_STREAM_CACHE[key]
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        _AUDIO_STREAM_CACHE[key] = False
        return False
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_type", "-of", "default=nw=1:nk=1",
             str(source)],
            capture_output=True, text=True, timeout=timeout, check=False)
        found = out.returncode == 0 and "audio" in out.stdout
    except (OSError, subprocess.SubprocessError):
        found = False
    _AUDIO_STREAM_CACHE[key] = found
    return found


def _clamp(value, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(number):
        return default
    return min(high, max(low, number))


def _project_chain(audio, first: float, span: float, target: float) -> tuple[list[str], list[str]] | None:
    """Return (input args, filter labels) for the project music bed."""
    if isinstance(audio, dict) and audio.get("muted"):
        return None
    source = audio_path(audio)
    if source is None or not source.is_file():
        return None
    offset = _clamp(audio.get("offset", 0.0), 0.0, -36_000.0, 36_000.0)
    volume = _clamp(audio.get("volume", 1.0), 1.0, 0.0, MAX_LAYER_VOLUME)
    if volume <= 0:
        return None
    seek = max(0.0, first - offset)
    delay = max(0.0, offset - first)
    take = span + delay
    labels = [f"volume={volume:.4f}"]
    if delay:
        labels.append(f"adelay={int(round(delay * 1000))}:all=1")
    labels.append(f"atrim=duration={span:.6f}")
    labels.append(f"apad=whole_dur={max(span, target):.6f}")
    return (["-ss", f"{seek:.6f}", "-t", f"{take:.6f}", "-i", str(source)], labels)


def _layer_chain(layer, first: float, span: float, target: float) -> tuple[list[str], list[str]] | None:
    """Return (input args, filter labels) for one video layer's own sound."""
    if layer.get("kind") != "video" or not layer.get("path"):
        return None
    if layer.get("audio_muted"):
        return None
    volume = _clamp(layer.get("audio_volume", 1.0), 1.0, 0.0, MAX_LAYER_VOLUME)
    if volume <= 0:
        return None
    source = Path(str(layer["path"])).expanduser()
    if not source.is_file() or not has_audio_stream(source):
        return None
    try:
        trim_in = max(0.0, float(layer.get("trim_in", 0.0)))
    except (TypeError, ValueError, OverflowError):
        trim_in = 0.0
    try:
        trim_out = layer.get("trim_out")
        layer_span = (float(trim_out) - trim_in if trim_out is not None
                      else max(0.0, target - trim_in))
    except (TypeError, ValueError, OverflowError):
        layer_span = max(0.0, target - trim_in)
    layer_span = max(1e-3, min(layer_span, 36_000.0))
    if first >= layer_span:
        return None
    fade = _clamp(layer.get("audio_fade", 0.0), 0.0, 0.0, MAX_FADE_SECONDS)
    fade = min(fade, layer_span / 2)
    take = min(layer_span - first, span)
    if take <= 0:
        return None
    labels = [f"volume={volume:.4f}"]
    if fade > 0:
        if first <= 0:
            labels.append(f"afade=t=in:st=0:d={fade:.6f}")
        fade_start = layer_span - fade - first
        if fade_start >= 0 and fade_start < take:
            labels.append(f"afade=t=out:st={fade_start:.6f}:d={fade:.6f}")
    labels.append(f"atrim=duration={take:.6f}")
    labels.append("asetpts=PTS-STARTPTS")
    labels.append(f"apad=whole_dur={max(span, target):.6f}")
    args = ["-ss", f"{trim_in + first:.6f}", "-t", f"{take:.6f}", "-i", str(source)]
    return args, labels


def mix_plan(project, suffix: str, start: float, end: float,
             video_seconds: float | None = None) -> dict | None:
    """Build a full audio mix for a video export.

    The returned fragment assumes the rendered picture is input ``0`` (the
    rawvideo pipe). ``inputs`` lists additional FFmpeg input arguments in
    order, and ``filter_complex`` labels those inputs ``[1:a]``, ``[2:a]`` and
    so on, ending in ``[aout]``. ``codec_args`` selects AAC or Opus. The mix
    includes the project music bed plus the own sound of each visible, audible
    video layer, and it returns ``None`` when nothing is audible.
    """
    if suffix not in MUX_SUFFIXES or not isinstance(project, dict):
        return None
    try:
        first = max(0.0, float(start))
        last = max(first, float(end))
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(first) or not math.isfinite(last):
        return None
    span = last - first
    if span <= 0:
        return None
    try:
        target = max(0.001, float(video_seconds)) if video_seconds is not None else span
    except (TypeError, ValueError, OverflowError):
        target = span
    if not math.isfinite(target):
        target = span
    inputs: list[list[str]] = []
    chains: list[str] = []

    def add(args, labels):
        index = len(inputs) + 1
        inputs.append(args)
        chains.append(f"[{index}:a]" + ",".join(labels) + f"[a{index}]")

    project_chain = _project_chain(project.get("audio"), first, span, target)
    if project_chain is not None:
        add(*project_chain)
    for layer in project.get("layers") or ():
        if not isinstance(layer, dict) or layer.get("kind") != "video":
            continue
        if not effective_visibility(project, layer):
            continue
        chain = _layer_chain(layer, first, span, target)
        if chain is not None:
            add(*chain)
    if not chains:
        return None
    labels = "".join(f"[a{index}]" for index in range(1, len(inputs) + 1))
    graph = ";".join(chains)
    graph += ";" + labels + (
        f"amix=inputs={len(inputs)}:duration=longest:dropout_transition=0,"
        f"alimiter=limit=0.95,atrim=duration={span:.6f}[aout]")
    codec = (["-c:a", "aac", "-b:a", "192k"] if suffix == ".mp4"
             else ["-c:a", "libopus", "-b:a", "160k"])
    return {"inputs": inputs, "filter_complex": graph,
            "codec_args": codec, "span": span}


def audio_missing(project) -> bool:
    """True when the project names an audio file that is not on disk."""
    audio = project.get("audio") if isinstance(project, dict) else None
    if not isinstance(audio, dict):
        return False
    source = audio_path(audio)
    return source is not None and not source.is_file()
