"""Offline stage compositor and atomic H.264 export for Frame Atelier."""
import math
import os
from collections import OrderedDict
from pathlib import Path
import select
import shutil
import subprocess
import tempfile
import time

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

MAX_SOURCE_PIXELS = 32_000_000
_BG = (11, 23, 34)
_ASPECT = 16 / 9
_MAX_PIXELS = 4096 * 2160
_CACHE = 64 * 1024 * 1024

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


def _text(content):
    point = 75
    candidates = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
        "/usr/share/fonts/TTF/DejaVuSerif.ttf",
        "/usr/share/fonts/dejavu-serif-fonts/DejaVuSerif.ttf",
        "DejaVuSerif.ttf",
    )
    for p in candidates:
        try:
            face = ImageFont.truetype(p, point)
            break
        except OSError:
            continue
    else:
        face = ImageFont.load_default(size=point)
    content = content.replace("\r", "").replace("\n", " ")[:180]
    font_bbox = face.getbbox(content or " ", stroke_width=1)
    w = min(8192, max(32, font_bbox[2] - font_bbox[0]) + 28)
    h = max(40, font_bbox[3] - font_bbox[1] + 28)
    layer = Image.new("RGBA", (w, h))
    d = ImageDraw.Draw(layer)
    pos = (14 - font_bbox[0], 13 - font_bbox[1])
    d.text((pos[0] + 2, pos[1] + 2), content, font=face,
           fill=(21, 15, 12, 210), stroke_width=1)
    d.text(pos, content, font=face, fill=(248, 218, 165, 255))
    return layer


class Renderer:
    """Per-thread renderer. Pass gpu to require GL, cpu to force Pillow."""
    def __init__(self, backend="auto"):
        if backend not in ("auto", "cpu", "gpu"):
            raise ValueError("Renderer backend must be auto, gpu or cpu.")
        self._images = _Cache()
        self._textures = _Cache(lambda tex: tex.release())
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
                software = any(word in device.lower() for word in ("llvmpipe", "softpipe", "swrast", "swiftshader", "software", "lavapipe"))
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

    def close(self):
        self._release_gl()
        self._images.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _source(self, layer):
        kind = layer.get("kind")
        if kind == "text":
            text = str(layer.get("text", ""))[:180]
            key = ("text", text)
            cached = self._images.get(key)
            if cached is None:
                cached = _text(text)
                self._images.put(key, cached, cached.width * cached.height * 4)
            return key, cached
        if kind != "image" or not layer.get("path"):
            return None
        try:
            source = _signature(layer["path"])
            mask = _signature(layer["mask_path"]) if layer.get("mask_path") else None
            key = ("image", source, mask)
            if (cached := self._images.get(key)) is not None:
                return key, cached
            with Image.open(source[0]) as raw:
                if raw.width * raw.height > MAX_SOURCE_PIXELS:
                    return None
                converted = ImageOps.exif_transpose(raw).convert("RGBA")
            converted.thumbnail((3840, 2160), Image.Resampling.LANCZOS)
            if mask is not None:
                with Image.open(mask[0]) as raw:
                    if raw.width * raw.height > MAX_SOURCE_PIXELS:
                        return None
                    alpha = raw.getchannel("A") if "A" in raw.getbands() else raw.convert("L")
                    if alpha.size != converted.size:
                        alpha = alpha.resize(converted.size, Image.Resampling.LANCZOS)
                    converted.putalpha(ImageChops.multiply(converted.getchannel("A"), alpha))
            self._images.put(key, converted, converted.width * converted.height * 4)
            return key, converted
        except (OSError, TypeError, ValueError, Image.DecompressionBombError):
            # An unresolved source stays intact in the project for GUI relinking.
            return None

    def check_assets(self, project):
        for layer in project.get("layers", ()):
            if (layer.get("visible", True) and layer.get("kind") == "image"
                    and _number(layer.get("opacity", 1), 1, 0, 1) > 0 and self._source(layer) is None):
                raise ValueError(f"Cannot read the visible layer: {layer.get('name','Image')}. Relink or hide it before exporting.")

    def _plans(self, project, seconds, w, h):
        length = _number(project.get("duration", 10), 10, .01, 600)
        phase = _number(seconds, 0, 0, length) / length * math.tau
        camera = _number(project.get("camera", 1), 1, -5, 5)
        shot_w = h * _ASPECT
        for layer in project.get("layers", ()):
            if not layer.get("visible", True):
                continue
            opacity = _number(layer.get("opacity", 1), 1, 0, 1)
            if opacity <= 0 or (source := self._source(layer)) is None:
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
                # Typography uses the 1600 x 900 authoring canvas; very long
                # titles fit safely rather than overflowing the texture budget.
                out_w = min(shot_w * .91, image.width * h / 900) * scale * zoom
                out_h = out_w / image.width * image.height
            else:
                # Image plates share one 16:9 world regardless of delivery crop.
                # Letterbox-free center framing; portrait crop remains editable.
                fit = max(shot_w / image.width, h / image.height)
                out_w, out_h = (image.width * fit * scale * zoom,
                                image.height * fit * scale * zoom)
            dx = (w / 2 + (x + sway) * shot_w - out_w / 2)
            dy = (h / 2 + (y + lift) * h - out_h / 2)
            if dx + out_w > 0 and dy + out_h > 0 and dx < w and dy < h:
                yield key, image, (dx, dy, out_w, out_h), opacity

    def _render_cpu(self, plans, w, h):
        dest = Image.new("RGBA", (w, h), (*_BG, 255))
        for _, img, (x, y, sw, sh), opacity in plans:
            left, top = max(0, math.floor(x)), max(0, math.floor(y))
            right, bottom = min(w, math.ceil(x + sw)), min(h, math.ceil(y + sh))
            if right <= left or bottom <= top:
                continue
            sx, sy = img.width / sw, img.height / sh
            box = (sx, 0, (left - x) * sx, 0, sy, (top - y) * sy)
            ink = img.transform((right - left, bottom - top), Image.Transform.AFFINE,
                                box, Image.Resampling.BILINEAR)
            if opacity < 1:
                ink.putalpha(ink.getchannel("A").point(
                    [round(opacity * i) for i in range(256)]))
            dest.alpha_composite(ink, (left, top))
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
        for key, img, rect, opacity in plans:
            texture = self._textures.get(key)
            if texture is None:
                # Premultiply before sampling; linear interpolation of a
                # transparent texel cannot bleed its RGB into mask edges.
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

    def render(self, project, time_seconds, width, height):
        w, h = int(width), int(height)
        if min(w, h) <= 0 or w * h > _MAX_PIXELS or max(w, h) > 4096:
            raise ValueError("Invalid frame dimensions; supported maximum is 4096 × 2160 pixels.")
        plans = self._plans(project, time_seconds, w, h)
        if self._context is not None:
            return self._render_gl(plans, w, h)
        return self._render_cpu(plans, w, h)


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


def export_mp4(project, path, width, height, progress=None, cancel=None, backend="auto"):
    """Render and atomically replace an MP4 at path using installed FFmpeg."""
    out = Path(path).expanduser().absolute()
    if out.suffix.lower() != ".mp4":
        raise ValueError("MP4 export requires a .mp4 destination.")
    w, h = int(width), int(height)
    if min(w, h) <= 0 or (w | h) & 1 or w * h > _MAX_PIXELS or max(w, h) > 4096:
        raise ValueError("MP4 dimensions must be positive, even, and at most 4096 × 2160 pixels.")
    fps = int(project.get("fps", 30))
    duration = float(project.get("duration", 10))
    if not (1 <= fps <= 120 and .01 <= duration <= 600):
        raise ValueError("Invalid project duration or frame rate.")
    frames = max(1, round(duration * fps))
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is not installed. Install it to export H.264 MP4.")
    if _cancelled(cancel):
        raise ExportCancelled("Export canceled.")
    fd, tmp = tempfile.mkstemp(prefix=".frame-atelier-", suffix=".mp4", dir=out.parent)
    os.close(fd)
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", f"{w}x{h}",
           "-framerate", str(fps), "-i", "pipe:0", "-map", "0:v", "-an",
           "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
           "-c:v", "libx264", "-threads", "4", "-preset", "veryfast",
           "-crf", "19", "-color_primaries", "bt709", "-color_trc", "iec61966-2-1",
           "-colorspace", "bt709", "-color_range", "tv", "-movflags", "+faststart",
           "-f", "mp4", tmp]
    proc = None
    try:
        with tempfile.TemporaryFile() as errors, Renderer(backend) as renderer:
            renderer.check_assets(project)
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                    stderr=errors, bufsize=0)
            try:
                for index in range(frames):
                    if _cancelled(cancel):
                        raise ExportCancelled("Export canceled.")
                    pixels = renderer.render(project, index / fps, w, h).tobytes()
                    _feed_pipe(proc, pixels, cancel)
                    if progress is not None:
                        progress((index + 1) / frames * .98)
                proc.stdin.close()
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
                raise RuntimeError("FFmpeg did not produce an MP4: " + (reason or str(proc.returncode)))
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
