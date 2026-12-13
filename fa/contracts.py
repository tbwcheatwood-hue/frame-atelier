"""Shared, dependency-light contracts used by every Frame Atelier module.

This module is the single source of truth for the on-disk schema, default
values and the immutable data objects passed between the model, the renderer,
the generation engine and the UI.  It imports only the standard library so it
is safe to load at startup (optional ML packages stay behind lazy imports in
``fa.gen``).
"""

from __future__ import annotations

import dataclasses
import math
import time
from typing import Any, Callable

# The project document keeps ``version: 1`` for backward compatibility with
# every existing ``.frame.json`` file.  ``schema_version`` describes the
# additive fields layered on top of that immutable core.
PROJECT_VERSION = 1
SCHEMA_VERSION = 2

LAYER_KINDS = ("image", "text", "video", "group")
BLEND_MODES = ("normal", "multiply", "screen", "overlay", "soft_light", "add")
LOOP_MODES = ("loop", "pingpong", "once")
GEN_MODES = ("t2i", "i2i", "t2v", "i2v")
REPO_SOURCES = ("wikimedia", "openverse", "nasa", "loc", "met", "archive",
                "smithsonian", "local", "unsplash", "pexels", "pixabay")
REPO_LABELS = {
    "wikimedia": "Wikimedia", "openverse": "Openverse", "nasa": "NASA",
    "loc": "Library of Congress", "met": "The Met", "archive": "Internet Archive",
    "smithsonian": "Smithsonian", "local": "Local Library",
    "unsplash": "Unsplash", "pexels": "Pexels", "pixabay": "Pixabay",
    "github": "GitHub Repo", "url": "Direct URL",
}
KEYFRAME_PROPS = ("x", "y", "scale", "rotation", "opacity", "depth")
KEYFRAME_EASES = ("linear", "ease_in", "ease_out", "ease_in_out")
KEYFRAME_LIMIT = 256
ORIENTATIONS = ("all", "landscape", "portrait", "square")
LICENSE_FILTERS = ("all", "public_domain", "cc", "commercial", "unknown")
ASPECT_PRESETS: dict[str, tuple[int, int]] = {
    "16:9": (16, 9),
    "9:16": (9, 16),
    "1:1": (1, 1),
    "4:5": (4, 5),
}

# Defaults are applied by ``normalize_layer``/``normalize_project`` and are
# never required on disk, so legacy documents load unchanged.
LAYER_DEFAULTS: dict[str, Any] = {
    "visible": True,
    "opacity": 1.0,
    "depth": 0.0,
    "x": 0.0,
    "y": 0.0,
    "scale": 1.0,
    "rotation": 0.0,
    "locked": False,
    "solo": False,
    "parent": None,
    "blend_mode": "normal",
    "effects": {},
    "generation_metadata": None,
    # Additive scene controls: clip sound, mask refinements and text styling.
    "audio_volume": 1.0,
    "audio_muted": False,
    "audio_fade": 0.0,
    "mask_feather": 0.0,
    "mask_invert": False,
    "text_font": "serif",
    "text_size": 1.0,
    "text_align": "center",
    "text_color": "#f8daa5",
    "text_outline": 2.0,
}

TEXT_FONTS = ("sans", "serif", "mono")
TEXT_ALIGN = ("left", "center", "right")

EFFECT_DEFAULTS: dict[str, Any] = {
    "blur": 0.0,
    "exposure": 0.0,
    "tint": [1.0, 1.0, 1.0],
    "shadow": 0.0,
    "glow": 0.0,
}

VIDEO_DEFAULTS: dict[str, Any] = {
    "fps": 24.0,
    "loop_mode": "loop",
    "trim_in": 0.0,
    "trim_out": None,
}


def aspect_size(preset: str, long_edge: int) -> tuple[int, int]:
    """Return an even pixel size for a named aspect preset."""
    try:
        vw, vh = ASPECT_PRESETS[preset]
    except KeyError as exc:
        raise ValueError(f"unknown aspect preset: {preset!r}") from exc
    long_edge = int(long_edge)
    if vw >= vh:
        width = long_edge
        height = max(2, round(long_edge * vh / vw))
    else:
        height = long_edge
        width = max(2, round(long_edge * vw / vh))
    # Video encoders want even dimensions; stills are happy with it too.
    width -= width % 2
    height -= height % 2
    return max(2, width), max(2, height)


def _finite_float(value: Any, default: float) -> float:
    """Coerce a JSON value to a finite float, else return ``default``."""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def default_effects() -> dict[str, Any]:
    out = dict(EFFECT_DEFAULTS)
    out["tint"] = list(EFFECT_DEFAULTS["tint"])
    return out


def normalize_effects(value: Any) -> dict[str, Any]:
    """Merge an arbitrary effects mapping onto the known defaults.

    Values are coerced here so a hand-edited or legacy document cannot crash
    the renderer with a string, ``null`` or a NaN where a number is required.
    """
    out = default_effects()
    if not isinstance(value, dict):
        return out
    for key in ("blur", "exposure", "shadow", "glow"):
        if key in value:
            out[key] = _finite_float(value[key], out[key])
    tint = value.get("tint")
    if isinstance(tint, (list, tuple)) and len(tint) == 3:
        out["tint"] = [_finite_float(channel, 1.0) for channel in tint]
    return out


def normalize_generation_metadata(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    allowed = ("engine", "model", "prompt", "negative_prompt", "seed",
               "steps", "cfg", "width", "height", "frames", "fps",
               "duration", "workflow", "created", "lora", "lora_strength")
    return {key: value[key] for key in allowed if key in value}


def normalize_layer(layer: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of ``layer`` with additive defaults filled in.

    Unknown keys are preserved so a newer document opened by this build and
    saved again keeps its forward-compatible metadata.
    """
    if not isinstance(layer, dict):
        raise TypeError("layer must be a mapping")
    out = dict(layer)
    for key, value in LAYER_DEFAULTS.items():
        if key == "effects":
            out["effects"] = normalize_effects(out.get("effects"))
        elif key == "generation_metadata":
            out["generation_metadata"] = normalize_generation_metadata(out.get("generation_metadata"))
        else:
            out.setdefault(key, value)
    if out.get("kind") == "video":
        for key, value in VIDEO_DEFAULTS.items():
            out.setdefault(key, value)
    if out.get("kind") == "image":
        out.setdefault("mask_path", None)
    if out.get("kind") == "text":
        out.setdefault("text", "")
    return out


def normalize_audio(value: Any) -> dict[str, Any] | None:
    """Return a clean optional audio track, or None for legacy documents."""
    if not isinstance(value, dict):
        return None
    path = value.get("path")
    if not isinstance(path, str) or not path.strip():
        return None
    return {
        "path": path,
        "offset": _finite_float(value.get("offset"), 0.0),
        "volume": min(2.0, max(0.0, _finite_float(value.get("volume"), 1.0))),
        "muted": bool(value.get("muted", False)),
    }


def normalize_camera_keys(entries: Any) -> list[dict[str, Any]]:
    """Clean a camera track: finite, ordered times with a known ease."""
    if not isinstance(entries, (list, tuple)):
        return []
    cleaned: dict[float, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            moment = float(entry.get("t"))
            value = float(entry.get("v"))
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(moment) or not math.isfinite(value):
            continue
        moment = round(min(600.0, max(0.0, moment)), 3)
        ease = entry.get("ease")
        cleaned[moment] = {"t": moment, "v": round(value, 6),
                           "ease": ease if ease in KEYFRAME_EASES else "ease_in_out"}
    ordered = [cleaned[key] for key in sorted(cleaned)]
    return ordered[:KEYFRAME_LIMIT]


def normalize_project(project: dict[str, Any]) -> dict[str, Any]:
    """Return a migrated copy of ``project`` with every additive default set."""
    if not isinstance(project, dict):
        raise TypeError("project must be a mapping")
    out = dict(project)
    try:
        existing = int(project.get("schema_version", SCHEMA_VERSION))
    except (TypeError, ValueError):
        existing = SCHEMA_VERSION
    out["schema_version"] = max(existing, SCHEMA_VERSION)
    defaults = project.get("generation_defaults")
    out["generation_defaults"] = dict(defaults) if isinstance(defaults, dict) else {}
    out["audio"] = normalize_audio(project.get("audio"))
    out["camera_keys"] = normalize_camera_keys(project.get("camera_keys"))
    layers = project.get("layers")
    out["layers"] = ([normalize_layer(layer) for layer in layers]
                     if isinstance(layers, (list, tuple)) else [])
    return out


def layer_value(layer: dict[str, Any], key: str, default: Any = None) -> Any:
    """Read an optional layer field without mutating legacy documents."""
    value = layer.get(key, LAYER_DEFAULTS.get(key, default))
    return default if value is None else value


def video_value(layer: dict[str, Any], key: str) -> Any:
    return layer.get(key, VIDEO_DEFAULTS.get(key))


# ---------------------------------------------------------------------------
# Multi-repo image hub contracts
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class RemoteAsset:
    """One normalised result from any image repository."""
    id: str
    source: str
    title: str = ""
    author: str = ""
    license: str = ""
    attribution: str = ""
    width: int = 0
    height: int = 0
    thumb_url: str = ""
    full_url: str = ""
    tags: list[str] = dataclasses.field(default_factory=list)
    page_url: str = ""
    local_path: str | None = None
    extra: dict[str, Any] = dataclasses.field(default_factory=dict)

    @property
    def dimensions(self) -> str:
        return f"{self.width} × {self.height}" if self.width and self.height else "unknown size"

    @property
    def orientation(self) -> str:
        if not self.width or not self.height:
            return "all"
        if self.width > self.height:
            return "landscape"
        if self.width < self.height:
            return "portrait"
        return "square"

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, value: Any) -> "RemoteAsset":
        if isinstance(value, cls):
            return value
        if not isinstance(value, dict):
            raise ValueError("asset must be an object")
        known = {field.name for field in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in value.items() if k in known})


@dataclasses.dataclass
class RepoSearchResult:
    query: str = ""
    page: int = 1
    per_page: int = 24
    assets: list[RemoteAsset] = dataclasses.field(default_factory=list)
    errors: dict[str, str] = dataclasses.field(default_factory=dict)
    total: int | None = None
    has_more: bool = False
    sources: list[str] = dataclasses.field(default_factory=list)


# ---------------------------------------------------------------------------
# Local LM Studio text contracts
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class LLMConfig:
    base_url: str = "http://127.0.0.1:1234"
    api_token: str = ""
    model: str = ""
    temperature: float = 0.7
    max_tokens: int = 512
    timeout: float = 120.0
    streaming: bool = True
    unload_before_generation: bool = True

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, value: Any) -> "LLMConfig":
        if isinstance(value, cls):
            return value
        if not isinstance(value, dict):
            return cls()
        known = {field.name for field in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in value.items() if k in known})


@dataclasses.dataclass
class LLMResponse:
    text: str = ""
    model: str = ""
    usage: dict[str, Any] = dataclasses.field(default_factory=dict)
    finish_reason: str = ""
    raw: dict[str, Any] = dataclasses.field(default_factory=dict)


# ---------------------------------------------------------------------------
# Generation engine contracts
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class GenSettings:
    backend: str = "comfyui"
    host: str = "127.0.0.1"
    port: int = 8188
    workflow: str = ""
    http_url: str = ""
    model: str = ""
    extra: dict[str, Any] = dataclasses.field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, value: Any) -> "GenSettings":
        if isinstance(value, cls):
            return value
        if not isinstance(value, dict):
            return cls()
        known = {field.name for field in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in value.items() if k in known})


@dataclasses.dataclass
class GenRequest:
    mode: str = "t2i"
    prompt: str = ""
    negative_prompt: str = ""
    model: str = ""
    seed: int = -1
    steps: int = 20
    cfg: float = 7.0
    width: int = 1024
    height: int = 1024
    batch: int = 1
    init_image: bytes | None = None
    denoise: float = 0.55
    frames: int = 24
    fps: int = 8
    motion_strength: float = 1.0
    duration: float | None = None
    workflow: str = ""
    lora: str = ""
    lora_strength: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        out = dataclasses.asdict(self)
        out["init_image"] = None if self.init_image is None else "<bytes>"
        return out


@dataclasses.dataclass
class GenResult:
    paths: list[str] = dataclasses.field(default_factory=list)
    metadata: dict[str, Any] = dataclasses.field(default_factory=dict)
    seed: int | None = None


@dataclasses.dataclass
class GenJob:
    id: str
    request: GenRequest
    settings: GenSettings
    status: str = "queued"
    progress: float = 0.0
    step: int = 0
    total_steps: int = 0
    message: str = ""
    preview: str | None = None
    results: list[str] = dataclasses.field(default_factory=list)
    error: str | None = None
    metadata: dict[str, Any] = dataclasses.field(default_factory=dict)
    created: float = dataclasses.field(default_factory=time.time)

    @property
    def active(self) -> bool:
        return self.status in ("queued", "running")

    @property
    def finished(self) -> bool:
        return self.status in ("done", "failed", "canceled")


ProgressCallback = Callable[[dict[str, Any]], None]


# ---------------------------------------------------------------------------
# History / session contracts
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class SnapshotCommand:
    label: str
    before: dict[str, Any]
    after: dict[str, Any]


class History:
    """Snapshot command stack with labels, used by the studio UI.

    A snapshot is a deep copy of the whole project because the documents are
    small (at most a few thousand layers) and this guarantees that transforms,
    reordering, visibility, property edits, AI insertions and deletions are all
    undoable without bespoke command classes.
    """

    def __init__(self, state: dict[str, Any] | None = None, limit: int = 100):
        self.limit = max(1, int(limit))
        self._state = state
        self._undo: list[SnapshotCommand] = []
        self._redo: list[SnapshotCommand] = []

    @property
    def state(self) -> dict[str, Any] | None:
        return self._state

    def reset(self, state: dict[str, Any] | None = None) -> None:
        self._state = state
        self._undo.clear()
        self._redo.clear()

    def commit(self, new_state: dict[str, Any], label: str = "edit") -> dict[str, Any]:
        """Record a transition from the current snapshot to ``new_state``."""
        if self._state is not None:
            self._undo.append(SnapshotCommand(label, self._state, new_state))
            if len(self._undo) > self.limit:
                del self._undo[0]
        self._redo.clear()
        self._state = new_state
        return new_state

    def push(self, before: dict[str, Any], after: dict[str, Any],
             label: str = "edit") -> dict[str, Any]:
        """Record an explicit before/after pair (convenience for callers)."""
        self._state = before
        return self.commit(after, label)

    def undo(self) -> dict[str, Any] | None:
        if not self._undo:
            return None
        command = self._undo.pop()
        self._redo.append(command)
        self._state = command.before
        return command.before

    def redo(self) -> dict[str, Any] | None:
        if not self._redo:
            return None
        command = self._redo.pop()
        self._undo.append(command)
        self._state = command.after
        return command.after

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    @property
    def undo_label(self) -> str:
        return self._undo[-1].label if self._undo else ""

    @property
    def redo_label(self) -> str:
        return self._redo[-1].label if self._redo else ""

    def __len__(self) -> int:
        return len(self._undo)


# ``fa.gen``, ``fa.repos``, ``fa.llm`` and ``fa.state`` never import Qt: they
# report progress through plain callables passed in by the caller.
