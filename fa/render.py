"""Offline stage compositor, per-layer cache and atomic video export."""
from __future__ import annotations

import contextlib
import json
import logging
import math
import os
from collections import OrderedDict
from pathlib import Path
import select
import shutil
import subprocess
import tempfile
import threading
import time

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageMath, ImageOps

from fa.anim import animated, evaluate_track, has_animation, normalize_track
from fa.audio import mix_plan
from fa.contracts import (
    BLEND_MODES,
    VIDEO_DEFAULTS,
    aspect_size,
    normalize_effects,
)
from fa.model import effective_visibility

log = logging.getLogger(__name__)

MAX_SOURCE_PIXELS = 32_000_000
_BG = (11, 23, 34)
_MAX_PIXELS = 4096 * 2160
_MAX_SIDE = 4096
_CACHE = 96 * 1024 * 1024

# Video export decodes a run of frames in one FFmpeg pass; previews ask for a
# single moment and keep the one-frame path.  A batch is also capped by bytes
# so a 4K clip cannot push the video cache far past its budget.
_VIDEO_BATCH_FRAMES = 12
_VIDEO_BATCH_BYTES = 32 * 1024 * 1024
_VIDEO_BATCH_TIMEOUT = 120
_VIDEO_MAX_SIDE = (3840, 2160)
_VIDEO_WINDOWS_PER_CLIP = 4

_VERT = """
#version 330
uniform vec4 rect;
uniform vec2 frame;
out vec2 uv;
void main() {
    uv = vec2(float(gl_VertexID & 1), float((gl_VertexID >> 1) & 1));
    vec2 pos = rect.xy + uv * rect.zw;
    gl_Position = vec4(pos.x / frame.x * 2.0 - 1.0,
                       1.0 - pos.y / frame.y * 2.0, 0.0, 1.0);
}
"""
_FRAG = """
#version 330
uniform sampler2D surface;
uniform float opacity;
in vec2 uv;
out vec4 colour;
void main() { colour = texture(surface, uv) * opacity; }
"""


class ExportCancelled(RuntimeError):
    """Export was canceled without replacing the destination."""


class _Cache:
    def __init__(self, evict=lambda item: None):
        self.items = OrderedDict()
        self.used = 0
        self.evict = evict

    def get(self, key):
        if key not in self.items:
            return None
        self.items.move_to_end(key)
        return self.items[key][0]

    def put(self, key, value, size):
        if key in self.items:
            old, cost = self.items.pop(key)
            self.used -= cost
            self.evict(old)
        while self.items and self.used + size > _CACHE:
            _, (old, cost) = self.items.popitem(last=False)
            self.used -= cost
            self.evict(old)
        self.items[key] = (value, size)
        self.used += size
        return value

    def clear(self):
        for value, _ in self.items.values():
            self.evict(value)
        self.items.clear()
        self.used = 0


def _number(value, default, lo, hi):
    try:
        out = float(value)
    except (ValueError, TypeError, OverflowError):
        return default
    return min(hi, max(lo, out)) if math.isfinite(out) else default


def _signature(p):
    path = Path(p).resolve()
    info = path.stat()
    return str(path), info.st_mtime_ns, info.st_size


def _json_seconds(value):
    """Return a non-negative duration from a JSON value, or None."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, seconds) if math.isfinite(seconds) else None


_FONT_FILES = {
    "serif": ("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
              "/usr/share/fonts/TTF/DejaVuSerif.ttf",
              "/usr/share/fonts/dejavu-serif-fonts/DejaVuSerif.ttf",
              "DejaVuSerif.ttf"),
    "sans": ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
             "/usr/share/fonts/TTF/DejaVuSans.ttf",
             "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
             "DejaVuSans.ttf"),
    "mono": ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
             "/usr/share/fonts/TTF/DejaVuSansMono.ttf",
             "/usr/share/fonts/dejavu-sans-mono-fonts/DejaVuSansMono.ttf",
             "DejaVuSansMono.ttf"),
}
DEFAULT_TEXT_STYLE = ("serif", 1.0, "center", "#f8daa5", 2.0)


def _text_colour(value, default=(248, 218, 165, 255)):
    text = str(value or "")
    if len(text) == 7 and text.startswith("#"):
        try:
            return (int(text[1:3], 16), int(text[3:5], 16), int(text[5:7], 16), 255)
        except ValueError:
            pass
    return default


def _font_face(family, size):
    point = max(8, int(round(75 * _number(size, 1, .1, 8))))
    for path in _FONT_FILES.get(family, _FONT_FILES["serif"]):
        try:
            return ImageFont.truetype(path, point)
        except OSError:
            continue
    return ImageFont.load_default(size=point)


def _text(content, style=DEFAULT_TEXT_STYLE):
    """Draw up to four lines with the layer's font, size, align and outline."""
    family, size, align, colour, outline = style
    face = _font_face(family, size)
    stroke = max(0, int(round(_number(outline, 0, 0, 24))))
    pad = 14 + stroke
    content = content.replace("\r", "")
    lines = [line[:60] for line in content.split("\n")[:4]] or [""]
    boxes = [face.getbbox(line or " ", stroke_width=stroke) for line in lines]
    widths = [box[2] - box[0] for box in boxes]
    heights = [box[3] - box[1] for box in boxes]
    gap = 6
    w = min(8192, max(32, max(widths) + pad * 2))
    h = max(40, sum(heights) + gap * (len(lines) - 1) + pad * 2)
    layer = Image.new("RGBA", (w, h))
    d = ImageDraw.Draw(layer)
    fill = _text_colour(colour)
    y = pad
    for line, text_width, text_height in zip(lines, widths, heights):
        if align == "left":
            x = pad
        elif align == "right":
            x = w - pad - text_width
        else:
            x = (w - text_width) // 2
        text = line or " "
        d.text((x + 2, y + 2), text, font=face, fill=(21, 15, 12, 210),
               stroke_width=stroke, stroke_fill=(10, 8, 6, 220))
        d.text((x, y), text, font=face, fill=fill,
               stroke_width=stroke, stroke_fill=(12, 10, 8, 255))
        y += text_height + gap
    return layer


def _soft_light_channel(dest: Image.Image, source: Image.Image) -> Image.Image:
    """W3C soft-light, evaluated per single channel with mask selection."""
    df = dest.convert("F")
    sf = source.convert("F")
    lower = ImageMath.lambda_eval(
        lambda a: a["d"] - (1 - 2 * a["s"] / 255) * (a["d"] / 255) * (1 - a["d"] / 255) * 255,
        d=df, s=sf).convert("F")
    poly = ImageMath.lambda_eval(
        lambda a: ((16 * a["d"] / 255 - 12) * a["d"] / 255 + 4) * a["d"] / 255,
        d=df).convert("F")
    root = ImageMath.lambda_eval(
        lambda a: (a["d"] / 255) ** 0.5, d=df).convert("F")
    gmask = dest.point(lambda v: 255 if v <= 63 else 0)
    g = Image.composite(poly, root, gmask)
    upper = ImageMath.lambda_eval(
        lambda a: a["d"] + (2 * a["s"] / 255 - 1) * (a["g"] - a["d"] / 255) * 255,
        d=df, s=sf, g=g).convert("F")
    smask = source.point(lambda v: 255 if v <= 127 else 0)
    return Image.composite(lower, upper, smask).convert("L")


def _blend_rgb(dest: Image.Image, source: Image.Image, mode: str) -> Image.Image:
    """Blend two RGB images with one of the supported modes."""
    if mode == "multiply":
        return ImageChops.multiply(dest, source)
    if mode == "screen":
        return ImageChops.screen(dest, source)
    if mode == "add":
        return ImageChops.add(dest, source)
    if mode == "overlay":
        channels = []
        for d, s in zip(dest.split(), source.split()):
            low = ImageChops.multiply(d, s).point(lambda v: min(255, v * 2))
            high = ImageChops.invert(
                ImageChops.multiply(ImageChops.invert(d), ImageChops.invert(s)).point(
                    lambda v: min(255, v * 2)))
            mask = d.point(lambda v: 255 if v < 128 else 0)
            channels.append(Image.composite(low, high, mask))
        return Image.merge("RGB", channels)
    if mode == "soft_light":
        return Image.merge("RGB", [_soft_light_channel(d, s)
                                   for d, s in zip(dest.split(), source.split())])
    return source


def _effects_signature(layer):
    effects = normalize_effects(layer.get("effects"))
    raw_tint = effects.get("tint", (1, 1, 1))
    if not isinstance(raw_tint, (list, tuple)) or len(raw_tint) != 3:
        raw_tint = (1, 1, 1)
    tint = tuple(round(_number(c, 1, 0, 4), 4) for c in raw_tint)
    return (round(_number(effects.get("blur"), 0, 0, 64), 3),
            round(_number(effects.get("exposure"), 0, -8, 8), 4), tint,
            round(_number(effects.get("shadow"), 0, 0, 8), 4),
            round(_number(effects.get("glow"), 0, 0, 8), 4))


def _apply_effects(sprite: Image.Image, layer) -> Image.Image:
    effects = normalize_effects(layer.get("effects"))
    blur = _number(effects.get("blur"), 0, 0, 64)
    exposure = _number(effects.get("exposure"), 0, -8, 8)
    tint = [max(0.0, min(4.0, _number(v, 1, 0, 4))) for v in effects.get("tint", (1, 1, 1))]
    shadow = _number(effects.get("shadow"), 0, 0, 8)
    glow = _number(effects.get("glow"), 0, 0, 8)
    if exposure:
        factor = 2 ** exposure
        r, g, b, a = sprite.split()
        table = [min(255, round(i * factor)) for i in range(256)]
        sprite = Image.merge("RGBA", (r.point(table), g.point(table), b.point(table), a))
    if tint != [1.0, 1.0, 1.0]:
        r, g, b, a = sprite.split()
        channels = []
        for band, factor in zip((r, g, b), tint):
            channels.append(band.point([min(255, round(i * factor)) for i in range(256)]))
        sprite = Image.merge("RGBA", (*channels, a))
    if glow > 0:
        halo = Image.new("RGBA", sprite.size, (255, 236, 190, 0))
        halo.putalpha(sprite.getchannel("A").point(
            [min(255, round(i * min(1.0, glow))) for i in range(256)]))
        halo = halo.filter(ImageFilter.GaussianBlur(radius=max(1.0, glow * 6)))
        base = Image.new("RGBA", sprite.size, (0, 0, 0, 0))
        base.alpha_composite(halo)
        base.alpha_composite(sprite)
        sprite = base
    if shadow > 0:
        offset = max(1, round(shadow * 7))
        silhouette = Image.new("RGBA", sprite.size, (0, 0, 0, 0))
        black = Image.new("RGBA", sprite.size, (0, 0, 0, 255))
        silhouette.paste(black, (offset, offset), sprite.getchannel("A"))
        silhouette = silhouette.filter(ImageFilter.GaussianBlur(radius=max(1.0, shadow * 5)))
        base = Image.new("RGBA", sprite.size, (0, 0, 0, 0))
        base.alpha_composite(silhouette)
        base.alpha_composite(sprite)
        sprite = base
    if blur:
        sprite = sprite.filter(ImageFilter.GaussianBlur(radius=blur))
    return sprite


class Renderer:
    """Per-thread renderer. Pass gpu to require GL, cpu to force Pillow."""

    def __init__(self, backend="auto"):
        if backend not in ("auto", "cpu", "gpu"):
            raise ValueError("Renderer backend must be auto, gpu or cpu.")
        self.backend = backend
        self._images = _Cache()
        self._textures = _Cache(lambda tex: tex.release())
        self._sprites = _Cache()
        self._videos = _Cache()
        self._video_info_cache = {}
        # Signature -> decoded windows (start, rate, count).  The list is
        # bounded so a long export cannot grow it without limit.
        self._video_windows: dict[tuple, list[tuple[float, float, int]]] = {}
        # Only the video export path turns batching on.
        self.batch_video = False
        self._cache_hits = 0
        self._cache_misses = 0
        self._context = None
        self._program = None
        self._vao = None
        self._framebuffer = None
        self.backend_name = "Pillow · CPU"
        if backend != "cpu":
            try:
                import moderngl
                self._context = moderngl.create_standalone_context(require=330, backend="egl")
                self._program = self._context.program(vertex_shader=_VERT, fragment_shader=_FRAG)
                self._vao = self._context.vertex_array(self._program, [])
                self._context.enable(moderngl.BLEND)
                self._context.blend_func = moderngl.ONE, moderngl.ONE_MINUS_SRC_ALPHA
                self._strip = moderngl.TRIANGLE_STRIP
                self._linear = moderngl.LINEAR
                device = self._context.info.get("GL_RENDERER", "unknown adapter")
                software = any(word in device.lower() for word in (
                    "llvmpipe", "softpipe", "swrast", "swiftshader", "software", "lavapipe"))
                self.backend_name = "OpenGL · " + device + (" (software)" if software else "")
            except Exception as exc:
                self._release_gl()
                if backend == "gpu":
                    raise RuntimeError("EGL OpenGL renderer unavailable") from exc

    def _release_gl(self):
        self._textures.clear()
        for name in ("_framebuffer", "_vao", "_program", "_context"):
            obj = getattr(self, name)
            if obj is not None:
                obj.release()
                setattr(self, name, None)

    def clear_cache(self):
        """Drop every cached source, sprite, texture and video frame."""
        self._images.clear()
        self._sprites.clear()
        self._videos.clear()
        self._video_info_cache.clear()
        self._video_windows.clear()
        if self._context is not None:
            self._textures.clear()
        self._cache_hits = 0
        self._cache_misses = 0

    def cache_stats(self):
        """Per-layer sprite cache counters, useful for tests and diagnostics."""
        return {"hits": self._cache_hits, "misses": self._cache_misses,
                "entries": len(self._sprites.items), "bytes": self._sprites.used}

    def close(self):
        self._release_gl()
        self._images.clear()
        self._sprites.clear()
        self._videos.clear()
        self._video_info_cache.clear()
        self._video_windows.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- source loading -------------------------------------------------

    def _video_info(self, path):
        """Return cached ``duration``, ``width`` and ``height`` for a clip."""
        try:
            key = _signature(path)
        except OSError:
            return None
        if key in self._video_info_cache:
            return self._video_info_cache[key]
        info = {"duration": None, "width": 0, "height": 0}
        probe = shutil.which("ffprobe")
        if probe:
            try:
                out = subprocess.check_output(
                    [probe, "-v", "error", "-select_streams", "v:0",
                     "-show_entries", "stream=width,height,duration:format=duration",
                     "-of", "json", path],
                    stderr=subprocess.DEVNULL, timeout=15, text=True)
                payload = json.loads(out)
                streams = payload.get("streams") or []
                if streams and isinstance(streams[0], dict):
                    info["width"] = max(0, int(streams[0].get("width") or 0))
                    info["height"] = max(0, int(streams[0].get("height") or 0))
                    info["duration"] = _json_seconds(streams[0].get("duration"))
                fmt = payload.get("format") or {}
                info["duration"] = info["duration"] or _json_seconds(fmt.get("duration"))
            except (OSError, ValueError, TypeError, AttributeError,
                    subprocess.SubprocessError):
                # A clip that cannot be probed still renders through the
                # single-frame path, which needs only its path.
                info = {"duration": None, "width": 0, "height": 0}
        self._video_info_cache[key] = info
        return info

    @staticmethod
    def _video_local(layer, time_seconds, duration):
        """Map a timeline moment to a local source time for a clip layer."""
        fps = max(0.001, _number(layer.get("fps", VIDEO_DEFAULTS["fps"]), 24.0, 0.001, 240))
        trim_in = max(0.0, _number(layer.get("trim_in", 0), 0.0, 0, 36_000))
        trim_out = layer.get("trim_out")
        upper = min(36_000.0, duration) if duration else 36_000.0
        end = _number(trim_out, duration if duration else trim_in + 3600.0,
                      trim_in, max(trim_in, upper))
        span = max(1.0 / fps, end - trim_in)
        local = max(0.0, float(time_seconds) - trim_in)
        loop = layer.get("loop_mode", "loop")
        if loop == "once":
            local = min(local, span - 1.0 / fps)
        elif loop == "pingpong":
            period = 2 * span
            local = local % period
            if local > span:
                local = period - local
        else:
            local = local % span
        return max(0.0, local), trim_in

    def _video_from_window(self, signature, source_time):
        """Return a cached frame from an earlier batch, or None."""
        for start, rate, count in self._video_windows.get(signature, ()):
            index = int(round((source_time - start) * rate))
            if not 0 <= index < count:
                continue
            exact = start + index / rate
            # Half a frame of tolerance keeps float rounding from forcing a
            # second decode of the same batch.
            if abs(source_time - exact) > 0.5 / rate:
                continue
            frame = self._videos.get(("video", signature, round(exact, 6)))
            if frame is not None:
                return frame
        return None

    def _decode_video_frame(self, ffmpeg, path, source_time):
        """Decode exactly one frame through a temporary PNG."""
        fd, temp = tempfile.mkstemp(prefix=".frame-video-", suffix=".png")
        os.close(fd)
        try:
            subprocess.run(
                [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
                 "-ss", f"{source_time:.6f}", "-i", path, "-frames:v", "1",
                 "-y", temp],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            with Image.open(temp) as raw:
                frame_image = raw.convert("RGBA")
            frame_image.thumbnail(_VIDEO_MAX_SIDE, Image.Resampling.LANCZOS)
            return frame_image
        except (OSError, ValueError, subprocess.SubprocessError, Image.DecompressionBombError):
            return None
        finally:
            with contextlib.suppress(OSError):
                os.unlink(temp)

    def _decode_video_batch(self, ffmpeg, path, signature, start, rate, info):
        """Decode ``start`` onward once and cache every frame in the run."""
        width = int(info.get("width") or 0)
        height = int(info.get("height") or 0)
        if width <= 0 or height <= 0:
            return []
        factor = min(1.0, _VIDEO_MAX_SIDE[0] / width, _VIDEO_MAX_SIDE[1] / height)
        out_w = max(2, int(round(width * factor)))
        out_h = max(2, int(round(height * factor)))
        frame_bytes = out_w * out_h * 4
        count = max(1, min(_VIDEO_BATCH_FRAMES, _VIDEO_BATCH_BYTES // frame_bytes))
        try:
            result = subprocess.run(
                [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
                 "-ss", f"{start:.6f}", "-i", path,
                 "-vf", f"fps={rate:g},scale={out_w}:{out_h}:flags=lanczos",
                 "-frames:v", str(count), "-an", "-sn",
                 "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=_VIDEO_BATCH_TIMEOUT)
        except (OSError, subprocess.SubprocessError):
            return []
        raw = result.stdout or b""
        if result.returncode or not raw:
            return []
        frames = []
        for offset in range(0, len(raw) - frame_bytes + 1, frame_bytes):
            try:
                frames.append(Image.frombytes(
                    "RGBA", (out_w, out_h), raw[offset:offset + frame_bytes]))
            except ValueError:
                break
        if not frames:
            return []
        for index, frame_image in enumerate(frames):
            key = ("video", signature, round(start + index / rate, 6))
            self._videos.put(key, frame_image,
                             frame_image.width * frame_image.height * 4)
        windows = self._video_windows.setdefault(signature, [])
        windows.append((start, rate, len(frames)))
        del windows[:-_VIDEO_WINDOWS_PER_CLIP]
        return frames

    def _video_frame(self, layer, time_seconds, project_fps=30):
        path = layer.get("path")
        if not path:
            return None
        try:
            signature = _signature(path)
        except OSError:
            return None
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            return None
        info = self._video_info(path) or {}
        local, trim_in = self._video_local(layer, time_seconds, info.get("duration"))
        source_time = trim_in + local
        key = ("video", signature, round(source_time, 6))
        rate = max(1.0, _number(project_fps, 30.0, 1, 120))
        if self.batch_video:
            frame_image = self._video_from_window(signature, source_time)
            if frame_image is not None:
                return key, frame_image
            frames = self._decode_video_batch(ffmpeg, path, signature, source_time,
                                              rate, info)
            if frames:
                return key, frames[0]
            # An unusual container may refuse a rawvideo pipe; the one-frame
            # path below keeps the export working and reports failure normally.
        cached = self._videos.get(key)
        if cached is not None:
            return key, cached
        frame_image = self._decode_video_frame(ffmpeg, path, source_time)
        if frame_image is None:
            return None
        self._videos.put(key, frame_image, frame_image.width * frame_image.height * 4)
        return key, frame_image

    def _source(self, layer, time_seconds=0, fps=30):
        kind = layer.get("kind")
        if kind == "text":
            text = str(layer.get("text", ""))[:180]
            style = (str(layer.get("text_font") or "serif"),
                     round(_number(layer.get("text_size"), 1, .1, 8), 3),
                     str(layer.get("text_align") or "center"),
                     str(layer.get("text_color") or "#f8daa5"),
                     round(_number(layer.get("text_outline"), 0, 0, 24), 2))
            key = ("text", text, style)
            cached = self._images.get(key)
            if cached is None:
                cached = _text(text, style)
                self._images.put(key, cached, cached.width * cached.height * 4)
            return key, cached
        if kind == "video":
            return self._video_frame(layer, time_seconds, fps)
        if kind != "image" or not layer.get("path"):
            return None
        try:
            source = _signature(layer["path"])
            mask = None
            if layer.get("mask_path"):
                try:
                    mask = _signature(layer["mask_path"])
                except OSError:
                    # A missing mask is recoverable: render the unmasked plate.
                    mask = None
            feather = round(_number(layer.get("mask_feather"), 0, 0, 64), 2)
            invert = bool(layer.get("mask_invert"))
            key = ("image", source, mask, feather, invert)
            if (cached := self._images.get(key)) is not None:
                return key, cached
            with Image.open(source[0]) as raw:
                if raw.width * raw.height > MAX_SOURCE_PIXELS:
                    return None
                converted = ImageOps.exif_transpose(raw).convert("RGBA")
            converted.thumbnail((3840, 2160), Image.Resampling.LANCZOS)
            if mask is not None:
                alpha = None
                try:
                    with Image.open(mask[0]) as raw:
                        if raw.width * raw.height > MAX_SOURCE_PIXELS:
                            raise ValueError("mask is too large")
                        alpha = raw.getchannel("A") if "A" in raw.getbands() else raw.convert("L")
                except (OSError, ValueError, Image.DecompressionBombError):
                    # A broken mask must not make an otherwise valid plate disappear.
                    alpha = None
                if alpha is not None:
                    if alpha.size != converted.size:
                        alpha = alpha.resize(converted.size, Image.Resampling.LANCZOS)
                    converted.putalpha(ImageChops.multiply(converted.getchannel("A"), alpha))
            if feather or invert:
                alpha = converted.getchannel("A")
                if invert:
                    alpha = ImageOps.invert(alpha)
                if feather:
                    alpha = alpha.filter(ImageFilter.GaussianBlur(radius=feather))
                converted.putalpha(alpha)
            self._images.put(key, converted, converted.width * converted.height * 4)
            return key, converted
        except (OSError, TypeError, ValueError, Image.DecompressionBombError):
            # An unresolved source stays intact in the project for GUI relinking.
            return None

    def check_assets(self, project):
        for layer in project.get("layers", ()):
            if layer.get("kind") not in ("image", "video"):
                continue
            if not effective_visibility(project, layer):
                continue
            if _number(layer.get("opacity", 1), 1, 0, 1) <= 0:
                continue
            if layer.get("kind") == "video" and shutil.which("ffmpeg") is None:
                raise RuntimeError("FFmpeg is not installed. Install it to use video layers.")
            if self._source(layer, 0) is None:
                if layer.get("kind") == "video":
                    raise RuntimeError(
                        f"Cannot read the visible video layer: {layer.get('name','Video')}. "
                        "Relink or hide it before exporting.")
                raise ValueError(
                    f"Cannot read the visible layer: {layer.get('name','Image')}. "
                    "Relink or hide it before exporting.")

    # -- geometry -------------------------------------------------------

    @staticmethod
    def _compose(layer, by_id, seconds):
        """Apply every group transform above a layer, root group first."""
        chain = []
        seen = {layer.get("id")}
        parent_id = layer.get("parent")
        while parent_id and parent_id not in seen:
            seen.add(parent_id)
            parent = by_id.get(parent_id)
            if parent is None:
                break
            chain.append(animated(parent, seconds))
            parent_id = parent.get("parent")
        if not chain:
            return layer
        x = _number(layer.get("x"), 0, -4, 4)
        y = _number(layer.get("y"), 0, -4, 4)
        scale = _number(layer.get("scale", 1), 1, .02, 10)
        rotation = _number(layer.get("rotation"), 0, -180, 180)
        depth = _number(layer.get("depth"), 0, -2, 2)
        opacity = _number(layer.get("opacity", 1), 1, 0, 1)
        for parent in reversed(chain):
            parent_scale = _number(parent.get("scale", 1), 1, .02, 10)
            x = _number(parent.get("x"), 0, -4, 4) + x * parent_scale
            y = _number(parent.get("y"), 0, -4, 4) + y * parent_scale
            scale *= parent_scale
            rotation += _number(parent.get("rotation"), 0, -180, 180)
            depth += _number(parent.get("depth"), 0, -2, 2)
            opacity *= _number(parent.get("opacity", 1), 1, 0, 1)
        out = dict(layer)
        out.update(x=max(-4.0, min(4.0, x)), y=max(-4.0, min(4.0, y)),
                   scale=max(.02, min(10.0, scale)),
                   rotation=max(-180.0, min(180.0, rotation)),
                   depth=max(-2.0, min(2.0, depth)),
                   opacity=max(0.0, min(1.0, opacity)))
        return out

    def _plans(self, project, seconds, w, h):
        length = _number(project.get("duration", 10), 10, .01, 600)
        frame_rate = _number(project.get("fps", 30), 30, 1, 120)
        phase = _number(seconds, 0, 0, length) / length * math.tau
        camera = _number(project.get("camera", 1), 1, -5, 5)
        camera_keys = normalize_track(project.get("camera_keys"))
        if camera_keys:
            camera = max(-5.0, min(5.0, evaluate_track(camera_keys, seconds, camera)))
        by_id = {layer["id"]: layer for layer in project.get("layers", ())
                 if isinstance(layer, dict) and layer.get("id")}
        shot_w = w
        for layer in project.get("layers", ()):
            if layer.get("kind") == "group":
                continue
            if not effective_visibility(project, layer):
                continue
            layer = self._compose(animated(layer, seconds), by_id, seconds)
            opacity = _number(layer.get("opacity", 1), 1, 0, 1)
            if opacity <= 0 or (source := self._source(layer, seconds, frame_rate)) is None:
                continue
            key, image = source
            scale = _number(layer.get("scale", 1), 1, .02, 10)
            depth = _number(layer.get("depth", 0), 0, -2, 2)
            x = _number(layer.get("x", 0), 0, -4, 4)
            y = _number(layer.get("y", 0), 0, -4, 4)
            sway = camera * depth * math.sin(phase) * .043
            lift = camera * depth * (1 - math.cos(phase)) * .012
            zoom = max(.75, 1 + (1 - math.cos(phase)) * .016 * abs(camera) * depth)
            if layer.get("id") == "rain":
                lift += math.sin(phase * 3) * .009
                zoom *= 1.03
            if layer.get("kind") == "text":
                out_w = min(shot_w * .91, image.width * h / 900) * scale * zoom
                out_h = out_w / image.width * image.height
            else:
                fit = max(shot_w / image.width, h / image.height)
                out_w, out_h = (image.width * fit * scale * zoom,
                                image.height * fit * scale * zoom)
            dx = (w / 2 + (x + sway) * shot_w - out_w / 2)
            dy = (h / 2 + (y + lift) * h - out_h / 2)
            if dx + out_w > 0 and dy + out_h > 0 and dx < w and dy < h:
                yield key, image, (dx, dy, out_w, out_h), opacity, layer

    def _prepare_sprite(self, key, image, rect, opacity, layer, w, h, time_seconds=0):
        rotation = _number(layer.get("rotation", 0), 0, -180, 180)
        # The sampled time is part of the key so a keyed layer can never reuse
        # a sprite prepared for another moment on the timeline.
        signature = (_effects_signature(layer), round(opacity, 4), tuple(round(v, 3) for v in rect),
                     (w, h), layer.get("blend_mode", "normal"), round(rotation, 2),
                     round(float(time_seconds), 6))
        sprite_key = (key, signature)
        cached = self._sprites.get(sprite_key)
        if cached is not None:
            self._cache_hits += 1
            return cached
        self._cache_misses += 1
        x, y, sw, sh = rect
        left, top = max(0, math.floor(x)), max(0, math.floor(y))
        right, bottom = min(w, math.ceil(x + sw)), min(h, math.ceil(y + sh))
        if right <= left or bottom <= top:
            return None
        sx, sy = image.width / sw, image.height / sh
        box = (sx, 0, (left - x) * sx, 0, sy, (top - y) * sy)
        sprite = image.transform((right - left, bottom - top), Image.Transform.AFFINE,
                                 box, Image.Resampling.BILINEAR)
        if rotation:
            rotated = sprite.rotate(rotation, expand=True, resample=Image.Resampling.BICUBIC)
            left -= (rotated.width - sprite.width) // 2
            top -= (rotated.height - sprite.height) // 2
            sprite = rotated
        if opacity < 1:
            sprite.putalpha(sprite.getchannel("A").point(
                [round(opacity * i) for i in range(256)]))
        sprite = _apply_effects(sprite, layer)
        result = (sprite, left, top)
        self._sprites.put(sprite_key, result, sprite.width * sprite.height * 4)
        return result

    # -- compositing ----------------------------------------------------

    def _render_cpu(self, plans, w, h, time_seconds=0):
        dest = Image.new("RGBA", (w, h), (*_BG, 255))
        for key, img, rect, opacity, layer in plans:
            prepared = self._prepare_sprite(key, img, rect, opacity, layer, w, h,
                                            time_seconds)
            if prepared is None:
                continue
            sprite, left, top = prepared
            mode = layer.get("blend_mode", "normal")
            if mode not in BLEND_MODES or mode == "normal":
                dest.alpha_composite(sprite, (left, top))
                continue
            region = dest.crop((left, top, left + sprite.width, top + sprite.height))
            blended = _blend_rgb(region.convert("RGB"), sprite.convert("RGB"), mode)
            region = region.convert("RGB")
            region.paste(blended, (0, 0), sprite.getchannel("A"))
            dest.paste(region, (left, top))
        return dest.convert("RGB")

    def _render_gl(self, plans, w, h):
        gl = self._context
        if self._framebuffer is None or self._framebuffer.size != (w, h):
            if self._framebuffer is not None:
                self._framebuffer.release()
            self._framebuffer = gl.simple_framebuffer((w, h), components=4, dtype="f1")
        self._framebuffer.use()
        gl.viewport = (0, 0, w, h)
        gl.clear(*[c / 255 for c in _BG], 1)
        self._program["frame"].value = w, h
        for key, img, rect, opacity, layer in plans:
            texture = self._textures.get(key)
            if texture is None:
                texture = gl.texture(img.size, 4, img.convert("RGBa").tobytes(), alignment=1)
                texture.repeat_x = texture.repeat_y = False
                texture.filter = self._linear, self._linear
                self._textures.put(key, texture, img.width * img.height * 4)
            texture.use(0)
            self._program["surface"].value = 0
            self._program["rect"].value = rect
            self._program["opacity"].value = opacity
            self._vao.render(mode=self._strip, vertices=4)
        pixels = self._framebuffer.read(components=3, alignment=1)
        return Image.frombytes("RGB", (w, h), pixels).transpose(Image.Transpose.FLIP_TOP_BOTTOM)

    def _needs_cpu(self, project):
        for layer in project.get("layers", ()):
            if layer.get("kind") == "group":
                continue
            if not effective_visibility(project, layer):
                continue
            # Eased motion can animate opacity or rotation, so take the CPU
            # path whenever any layer carries keys.
            if has_animation(layer):
                return True
            if _number(layer.get("opacity", 1), 1, 0, 1) <= 0:
                continue
            if layer.get("blend_mode", "normal") not in ("normal", None):
                return True
            if _effects_signature(layer) != _effects_signature({}):
                return True
            if _number(layer.get("rotation", 0), 0, -180, 180) != 0:
                return True
        return False

    def render(self, project, time_seconds, width, height):
        w, h = int(width), int(height)
        if min(w, h) <= 0 or w * h > _MAX_PIXELS or max(w, h) > _MAX_SIDE:
            raise ValueError("Invalid frame dimensions; supported maximum is 4096 × 2160 pixels.")
        plans = self._plans(project, time_seconds, w, h)
        if self._context is not None and not self._needs_cpu(project):
            return self._render_gl(plans, w, h)
        return self._render_cpu(plans, w, h, time_seconds)

    def export_still(self, project, path, width, height, time_seconds=0, **kwargs):
        kwargs.setdefault("backend", self.backend)
        return export_still(project, path, width, height, time_seconds, **kwargs)

    def export_video(self, project, path, width, height, progress=None, cancel=None,
                     *, start=0.0, end=None, workers=0):
        return export_video(project, path, width, height, progress, cancel, self.backend,
                            start=start, end=end, workers=workers)


# ---------------------------------------------------------------------------
# Still export
# ---------------------------------------------------------------------------

def _save_image(image: Image.Image, path: Path, fmt: str, quality: int = 95):
    fmt = fmt.lower().lstrip(".")
    if fmt in ("jpg", "jpeg"):
        image.convert("RGB").save(path, "JPEG", quality=max(1, min(100, quality)), optimize=True)
    elif fmt == "webp":
        image.convert("RGB").save(path, "WEBP", quality=max(1, min(100, quality)), method=6)
    elif fmt == "png":
        image.save(path, "PNG", optimize=True)
    else:
        raise ValueError(f"Unsupported still format: {fmt}")


def export_still(project, path, width, height, time_seconds=0, *, supersample=1,
                 format=None, quality=95, backend="auto", cancel=None):
    """Render one frame at high resolution and atomically write PNG/WebP/JPEG."""
    out = Path(path).expanduser().absolute()
    fmt = (format or out.suffix).lower().lstrip(".") or "png"
    if fmt not in ("png", "jpg", "jpeg", "webp"):
        raise ValueError("Still format must be PNG, WebP or JPEG.")
    w, h = int(width), int(height)
    ss = max(1, min(4, int(supersample)))
    while ss > 1 and (w * ss * h * ss > _MAX_PIXELS or max(w, h) * ss > _MAX_SIDE):
        # Supersampling is an optimisation: use the largest factor that fits
        # the render budget instead of refusing a valid still size.
        ss -= 1
    rw, rh = w * ss, h * ss
    if min(w, h) <= 0 or rw * rh > _MAX_PIXELS or max(rw, rh) > _MAX_SIDE:
        raise ValueError("Invalid still dimensions; supported maximum is 4096 × 2160 pixels.")
    if _cancelled(cancel):
        raise ExportCancelled("Export canceled.")
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".frame-atelier-still-", suffix="." + fmt, dir=out.parent)
    os.close(fd)
    try:
        with Renderer(backend) as renderer:
            renderer.check_assets(project)
            image = renderer.render(project, time_seconds, rw, rh)
            if (rw, rh) != (w, h):
                image = image.resize((w, h), Image.Resampling.LANCZOS)
            _save_image(image, Path(temp), fmt, quality)
        if _cancelled(cancel):
            raise ExportCancelled("Export canceled.")
        os.replace(temp, out)
        return out
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temp)


export_image = export_still


def preset_still(project, path, preset, long_edge=1920, time_seconds=0, **kwargs):
    width, height = aspect_size(preset, long_edge)
    return export_still(project, path, width, height, time_seconds, **kwargs)


def export_with_preset(project, path, preset, long_edge=1920, time_seconds=0, **kwargs):
    """Export a still using a named aspect preset (16:9, 9:16, 1:1, 4:5)."""
    return preset_still(project, path, preset, long_edge, time_seconds, **kwargs)


# ---------------------------------------------------------------------------
# Video export
# ---------------------------------------------------------------------------

def _cancelled(cancel):
    return bool(cancel() if callable(cancel) else cancel.is_set()) if cancel is not None else False


def _feed_pipe(proc, data, cancel):
    fd = proc.stdin.fileno()
    os.set_blocking(fd, False)
    pending = memoryview(data)
    last_write = time.monotonic()
    while pending:
        if _cancelled(cancel):
            raise ExportCancelled("Export canceled.")
        if time.monotonic() - last_write > 60:
            raise TimeoutError("Encoder stopped consuming frames.")
        if proc.poll() is not None:
            raise BrokenPipeError("Encoder stopped early.")
        if select.select([], [fd], [], .25)[1]:
            try:
                n = os.write(fd, pending)
            except BlockingIOError:
                continue
            if n <= 0:
                raise BrokenPipeError("Encoder stdin closed.")
            pending = pending[n:]
            last_write = time.monotonic()


def _encoder_args(suffix, quality):
    if suffix == ".mp4":
        return ["-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
                "-c:v", "libx264", "-threads", "4", "-preset", "veryfast",
                "-crf", str(max(0, min(51, quality))),
                "-color_primaries", "bt709", "-color_trc", "iec61966-2-1",
                "-colorspace", "bt709", "-color_range", "tv",
                "-movflags", "+faststart", "-f", "mp4"]
    if suffix == ".webm":
        return ["-vf", "format=yuv420p", "-c:v", "libvpx-vp9", "-b:v", "0",
                "-crf", str(max(4, min(63, quality))), "-row-mt", "1", "-f", "webm"]
    if suffix == ".gif":
        palette = ("[0:v]split[s0][s1];[s0]palettegen=max_colors=256[p];"
                   "[s1][p]paletteuse=dither=sierra2_4a[out]")
        return ["-filter_complex", palette, "-map", "[out]", "-loop", "0", "-f", "gif"]
    raise ValueError("Video export supports .mp4, .webm and .gif.")


def _resolve_workers(project, suffix, workers, frames, w, h, backend, start, end, fps):
    """Choose the parallel export worker count, or 1 for the single pass."""
    try:
        count = int(workers)
    except (TypeError, ValueError):
        count = 0
    if count < 0 or count == 1 or suffix == ".gif":
        return 1
    if count == 0:
        # Long CPU renders gain from extra processes; short or GPU renders do
        # not, and any audible track forces the single-pass mux.
        if backend == "gpu" or w * h < 640 * 360 or frames < 48:
            return 1
        if mix_plan(project, suffix, start, end, frames / fps) is not None:
            return 1
        count = min(4, max(1, (os.cpu_count() or 2) - 1))
    if count <= 1:
        return 1
    if mix_plan(project, suffix, start, end, frames / fps) is not None:
        raise RuntimeError("Parallel export does not mix audio; use one worker.")
    return min(16, count)


def export_range(project, start=0.0, end=None) -> tuple[float, float]:
    """Resolve and validate an export range against the project duration."""
    try:
        duration = float(project.get("duration", 10))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Invalid project duration.") from exc
    if not math.isfinite(duration) or not 0 < duration <= 600:
        raise ValueError("Invalid project duration.")
    try:
        first = float(start if start is not None else 0.0)
        last = duration if end is None else float(end)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Export start and end must be numbers.") from exc
    if not math.isfinite(first) or first < 0:
        raise ValueError("Export start must be zero or more seconds.")
    if first >= duration:
        raise ValueError(
            f"Export start must be before the project end ({duration:g} s).")
    if not math.isfinite(last):
        raise ValueError("Export end must be a finite number of seconds.")
    last = min(last, duration)
    if last <= first:
        raise ValueError("Export end must be after the start.")
    return first, last


def _export_video(project, path, width, height, suffix, progress=None, cancel=None,
                  backend="auto", crf=19, *, start=0.0, end=None, workers=0):
    out = Path(path).expanduser().absolute()
    if out.suffix.lower() != suffix:
        raise ValueError(f"Export requires a {suffix} destination.")
    w, h = int(width), int(height)
    if min(w, h) <= 0 or (w | h) & 1 or w * h > _MAX_PIXELS or max(w, h) > _MAX_SIDE:
        raise ValueError("Video dimensions must be positive, even, and at most 4096 × 2160 pixels.")
    fps = int(project.get("fps", 30))
    if not 1 <= fps <= 120:
        raise ValueError("Invalid project duration or frame rate.")
    render_start, render_end = export_range(project, start, end)
    frames = max(1, round((render_end - render_start) * fps))
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError(f"FFmpeg is not installed. Install it to export {suffix.upper()[1:]}.")
    if _cancelled(cancel):
        raise ExportCancelled("Export canceled.")
    resolved = _resolve_workers(project, suffix, workers, frames, w, h, backend,
                               render_start, render_end, fps)
    if resolved > 1:
        from fa.export_parallel import export_parallel

        return export_parallel(project, out, w, h, start=render_start, end=render_end,
                               workers=resolved, backend="cpu", crf=crf,
                               progress=progress, cancel=cancel)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".frame-atelier-", suffix=suffix, dir=out.parent)
    os.close(fd)
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", f"{w}x{h}",
           "-framerate", str(fps), "-i", "pipe:0"]
    audio = mix_plan(project, suffix, render_start, render_end, frames / fps)
    if audio is not None:
        for args in audio["inputs"]:
            cmd += args
        cmd += ["-map", "0:v", "-filter_complex", audio["filter_complex"],
                "-map", "[aout]"]
        cmd += audio["codec_args"]
        cmd += ["-shortest"]
    elif suffix != ".gif":
        cmd += ["-map", "0:v", "-an"]
    cmd += _encoder_args(suffix, crf)
    cmd += [tmp]
    proc = None
    try:
        with tempfile.TemporaryFile() as errors, Renderer(backend) as renderer:
            renderer.check_assets(project)
            # Decode each clip in batches during the export loop; the preview
            # path keeps its one-frame behaviour.
            renderer.batch_video = True
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                    stderr=errors, bufsize=0)
            try:
                for index in range(frames):
                    if _cancelled(cancel):
                        raise ExportCancelled("Export canceled.")
                    moment = render_start + index / fps
                    pixels = renderer.render(project, moment, w, h).tobytes()
                    _feed_pipe(proc, pixels, cancel)
                    if progress is not None:
                        progress((index + 1) / frames * .98)
                try:
                    proc.stdin.close()
                except (BrokenPipeError, OSError):
                    # The encoder may have exited early; the return-code check
                    # below reports its stderr reason.
                    proc.stdin = None
                deadline = time.monotonic() + 60
                while proc.poll() is None:
                    if _cancelled(cancel):
                        raise ExportCancelled("Export canceled.")
                    if time.monotonic() >= deadline:
                        raise TimeoutError("FFmpeg did not finalize its output.")
                    time.sleep(.05)
            except (BrokenPipeError, TimeoutError) as exc:
                errors.seek(0, os.SEEK_END)
                errors.seek(max(0, errors.tell() - 4096))
                reason = errors.read().decode(errors="replace").strip()
                raise RuntimeError("Encoder failed: " + (reason or str(exc))) from exc
            if proc.returncode or not Path(tmp).stat().st_size:
                errors.seek(0, os.SEEK_END)
                errors.seek(max(0, errors.tell() - 4096))
                reason = errors.read().decode(errors="replace").strip()
                raise RuntimeError(
                    f"FFmpeg did not produce {suffix[1:].upper()}: " + (reason or str(proc.returncode)))
        if _cancelled(cancel):
            raise ExportCancelled("Export canceled.")
        os.replace(tmp, out)
        if progress is not None:
            progress(1.0)
        return out
    finally:
        if proc is not None:
            if proc.stdin is not None and not proc.stdin.closed:
                proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        Path(tmp).unlink(missing_ok=True)


def export_mp4(project, path, width, height, progress=None, cancel=None, backend="auto",
               *, start=0.0, end=None, workers=0):
    """Render and atomically replace an MP4 at path using installed FFmpeg."""
    return _export_video(project, path, width, height, ".mp4", progress, cancel, backend,
                         start=start, end=end, workers=workers)


def export_webm(project, path, width, height, progress=None, cancel=None, backend="auto",
                *, start=0.0, end=None, workers=0):
    return _export_video(project, path, width, height, ".webm", progress, cancel, backend,
                         crf=32, start=start, end=end, workers=workers)


def export_gif(project, path, width, height, progress=None, cancel=None, backend="auto",
               *, start=0.0, end=None, workers=0):
    return _export_video(project, path, width, height, ".gif", progress, cancel, backend,
                         crf=19, start=start, end=end, workers=workers)


def export_video(project, path, width, height, progress=None, cancel=None, backend="auto",
                 *, start=0.0, end=None, workers=0):
    """Dispatch MP4/WebM/GIF export by destination suffix."""
    suffix = Path(path).suffix.lower()
    if suffix == ".mp4":
        return export_mp4(project, path, width, height, progress, cancel, backend,
                          start=start, end=end, workers=workers)
    if suffix == ".webm":
        return export_webm(project, path, width, height, progress, cancel, backend,
                           start=start, end=end, workers=workers)
    if suffix == ".gif":
        return export_gif(project, path, width, height, progress, cancel, backend,
                          start=start, end=end, workers=workers)
    raise ValueError("Video export supports .mp4, .webm and .gif.")


# ---------------------------------------------------------------------------
# Debounced background preview queue (no Qt imports)
# ---------------------------------------------------------------------------

class RenderQueue:
    """One worker thread with latest-wins debouncing and cancellation.

    The worker owns its own :class:`Renderer` because OpenGL contexts are
    thread-affine.  ``submit`` replaces any pending job; ``cancel`` stops the
    current render between layers and drops the pending job.
    """

    def __init__(self, backend="auto", on_result=None):
        self.backend = backend
        self.on_result = on_result
        self._condition = threading.Condition()
        self._pending = None
        self._cancel = threading.Event()
        self._closed = False
        self._thread = threading.Thread(target=self._loop, name="fa-preview", daemon=True)
        self._thread.start()

    def submit(self, project, time_seconds, width, height, callback=None):
        with self._condition:
            if self._closed:
                raise RuntimeError("Preview queue is closed.")
            self._cancel.set()
            self._cancel = threading.Event()
            self._pending = (project, time_seconds, width, height, callback, self._cancel)
            self._condition.notify()
        return self._cancel

    def cancel(self):
        with self._condition:
            self._pending = None
            self._cancel.set()

    def close(self, timeout=5):
        with self._condition:
            self._closed = True
            self._pending = None
            self._cancel.set()
            self._condition.notify()
        self._thread.join(timeout)

    def _loop(self):
        try:
            renderer = Renderer(self.backend)
        except RuntimeError:
            renderer = Renderer("cpu")
        try:
            while True:
                with self._condition:
                    while self._pending is None and not self._closed:
                        self._condition.wait()
                    if self._closed:
                        return
                    project, t, w, h, callback, cancel = self._pending
                    self._pending = None
                if cancel.is_set():
                    continue
                try:
                    image = renderer.render(project, t, w, h)
                    error = None
                except Exception as exc:  # reported to the UI thread
                    image, error = None, exc
                if not cancel.is_set():
                    target = callback or self.on_result
                    if target is not None:
                        try:
                            target(image, error)
                        except Exception:  # a UI callback must not stop previews
                            log.debug("Preview callback failed", exc_info=True)
        finally:
            renderer.close()
