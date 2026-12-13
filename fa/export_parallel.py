"""Parallel segment export for MP4 and WebM on the CPU compositor.

Each worker process owns one Renderer and one contiguous frame range, encodes
its range to a temporary segment, and the parent joins the segments with one
FFmpeg concat pass.  Audio is not mixed here: concat with an audio stream is a
different graph, so the single-pass export stays the path for a project with
an audible track.
"""

from __future__ import annotations

import concurrent.futures as futures
import contextlib
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import fa.render as render

MAX_WORKERS = 16
SEGMENT_TIMEOUT = 60 * 60


def _auto_workers() -> int:
    return min(4, max(1, (os.cpu_count() or 2) - 1))


def _error_tail(path: Path, limit: int = 4000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-limit:].strip()
    except OSError:
        return ""


def _render_segment(project, suffix, width, height, backend, crf, fps,
                    start_seconds, first_frame, frame_count, destination,
                    cancel_file, error_file) -> str:
    """Render one frame range and encode it to ``destination`` (worker side)."""
    cancel_path = Path(cancel_file)
    cancelled = cancel_path.exists
    destination = Path(destination)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is not installed.")
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", f"{width}x{height}",
           "-framerate", str(fps), "-i", "pipe:0"]
    cmd += render._encoder_args(suffix, crf)
    cmd += [str(destination)]
    logs = Path(error_file)
    proc = None
    renderer = None
    try:
        renderer = render.Renderer(backend)
        renderer.check_assets(project)
        with open(logs, "wb") as errors:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                    stdout=subprocess.DEVNULL, stderr=errors,
                                    bufsize=0)
            for offset in range(frame_count):
                if cancelled():
                    raise render.ExportCancelled("Export canceled.")
                seconds = start_seconds + (first_frame + offset) / fps
                pixels = renderer.render(project, seconds, width, height).tobytes()
                render._feed_pipe(proc, pixels, cancelled)
            try:
                proc.stdin.close()
            except (BrokenPipeError, OSError):
                proc.stdin = None
            deadline = time.monotonic() + 60
            while proc.poll() is None:
                if cancelled():
                    raise render.ExportCancelled("Export canceled.")
                if time.monotonic() >= deadline:
                    raise TimeoutError("FFmpeg did not finalize its segment.")
                time.sleep(.05)
        if proc.returncode or not destination.is_file() or not destination.stat().st_size:
            raise RuntimeError("Encoder failed: " + (_error_tail(logs) or str(proc.returncode)))
        return str(destination)
    finally:
        if proc is not None:
            if proc.stdin is not None and not proc.stdin.closed:
                with contextlib.suppress(OSError):
                    proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        if renderer is not None:
            renderer.close()


def _escape_concat(path: Path) -> str:
    return str(path).replace("'", "'\\''")


def _concat_segments(ffmpeg, segments, suffix, destination, crf) -> None:
    list_path = Path(destination).parent / "segments.txt"
    list_path.write_text(
        "".join(f"file '{_escape_concat(Path(item))}'\n" for item in segments),
        encoding="utf-8")
    base = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "concat", "-safe", "0", "-i", str(list_path)]
    copy = base + (["-c", "copy", "-movflags", "+faststart", str(destination)]
                   if suffix == ".mp4"
                   else ["-c", "copy", "-f", "webm", str(destination)])
    result = subprocess.run(copy, capture_output=True, text=True, timeout=SEGMENT_TIMEOUT)
    if result.returncode == 0 and Path(destination).is_file() and Path(destination).stat().st_size:
        return
    if suffix == ".mp4":
        reencode = base + ["-c:v", "libx264", "-preset", "veryfast", "-crf",
                           str(max(0, min(51, crf))), "-pix_fmt", "yuv420p",
                           "-movflags", "+faststart", "-f", "mp4", str(destination)]
    else:
        reencode = base + ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf",
                           str(max(4, min(63, crf))), "-row-mt", "1",
                           "-f", "webm", str(destination)]
    retry = subprocess.run(reencode, capture_output=True, text=True, timeout=SEGMENT_TIMEOUT)
    if retry.returncode or not Path(destination).is_file() or not Path(destination).stat().st_size:
        reason = (retry.stderr or result.stderr or "").strip()[-500:]
        raise RuntimeError("FFmpeg could not join the export segments: "
                           + (reason or "no output"))


def export_parallel(project, path, width, height, *, start=0.0, end=None,
                    workers=None, backend="cpu", crf=19, progress=None,
                    cancel=None) -> Path:
    """Render a range in parallel segments and join them into one file.

    Supports ``.mp4`` and ``.webm``. A project with an audible audio track is
    rejected because the concat step does not mix audio.
    """
    out = Path(path).expanduser().absolute()
    suffix = out.suffix.lower()
    if suffix not in (".mp4", ".webm"):
        raise ValueError("Parallel export supports .mp4 and .webm.")
    try:
        w, h = int(width), int(height)
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid video dimensions.") from exc
    if min(w, h) <= 0 or (w | h) & 1 or w * h > render._MAX_PIXELS or max(w, h) > render._MAX_SIDE:
        raise ValueError(
            "Video dimensions must be positive, even, and at most 4096 × 2160 pixels.")
    try:
        fps = int(project.get("fps", 30))
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid project duration or frame rate.") from exc
    if not 1 <= fps <= 120:
        raise ValueError("Invalid project duration or frame rate.")
    render_start, render_end = render.export_range(project, start, end)
    total = max(1, round((render_end - render_start) * fps))
    try:
        count = int(workers) if workers is not None else _auto_workers()
    except (TypeError, ValueError):
        count = _auto_workers()
    count = max(1, min(MAX_WORKERS, count, total))
    if count <= 1:
        return render.export_video(project, out, w, h, progress, cancel, backend,
                                   start=start, end=end, workers=1)
    if render.mix_plan(project, suffix, render_start, render_end,
                       total / fps) is not None:
        raise RuntimeError(
            "Parallel export does not mix audio; use the single-pass export.")
    if render._cancelled(cancel):
        raise render.ExportCancelled("Export canceled.")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is not installed. Install it to export MP4 or WebM.")
    out.parent.mkdir(parents=True, exist_ok=True)

    chunks: list[tuple[int, int]] = []
    cursor = 0
    base, extra = divmod(total, count)
    for index in range(count):
        size = base + (1 if index < extra else 0)
        if size:
            chunks.append((cursor, size))
            cursor += size
    count = len(chunks)

    temp_dir = Path(tempfile.mkdtemp(prefix=".frame-atelier-par-", dir=out.parent))
    cancel_file = temp_dir / "cancel"
    final_temp = temp_dir / ("joined" + suffix)
    segments: list[str | None] = [None] * len(chunks)
    completed = 0
    pool = None
    try:
        pool = futures.ProcessPoolExecutor(max_workers=count)
        submitted = {}
        for index, (first, size) in enumerate(chunks):
            segment = temp_dir / f"segment-{index:03d}{suffix}"
            errors = temp_dir / f"segment-{index:03d}.log"
            job = pool.submit(_render_segment, project, suffix, w, h, backend,
                              crf, fps, render_start, first, size, segment,
                              cancel_file, errors)
            submitted[job] = (index, size)
        pending = set(submitted)
        while pending:
            if render._cancelled(cancel):
                with contextlib.suppress(OSError):
                    cancel_file.write_text("cancel", encoding="utf-8")
                for job in pending:
                    job.cancel()
                raise render.ExportCancelled("Export canceled.")
            done, pending = futures.wait(pending, timeout=.2,
                                         return_when=futures.FIRST_COMPLETED)
            for job in done:
                index, size = submitted[job]
                try:
                    segments[index] = job.result()
                except render.ExportCancelled:
                    raise
                except Exception as exc:
                    raise RuntimeError(str(exc)) from exc
                completed += size
                if progress is not None:
                    progress(min(.98, completed / total * .98))
        if render._cancelled(cancel):
            raise render.ExportCancelled("Export canceled.")
        # Segments finish out of order; the concat list must follow the shot.
        joined = [item for item in segments if item]
        if len(joined) != len(chunks):
            raise RuntimeError("Not every export segment finished.")
        _concat_segments(ffmpeg, joined, suffix, final_temp, crf)
        if render._cancelled(cancel):
            raise render.ExportCancelled("Export canceled.")
        os.replace(final_temp, out)
        if progress is not None:
            progress(1.0)
        return out
    finally:
        with contextlib.suppress(OSError):
            if cancel_file.exists():
                cancel_file.unlink()
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)
        shutil.rmtree(temp_dir, ignore_errors=True)
