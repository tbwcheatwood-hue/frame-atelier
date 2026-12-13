"""Layer keyframes with eased motion. No Qt, Pillow or renderer imports.

A layer may carry a ``keyframes`` mapping from property name to a list of
``{"t": seconds, "v": value, "ease": name}`` entries. Each key's ease controls
the move from that key to the next one. A property without keys keeps its base
value, so legacy documents render exactly as before.
"""

from __future__ import annotations

import math

from fa.contracts import KEYFRAME_EASES, KEYFRAME_LIMIT, KEYFRAME_PROPS

# UI ranges and clamp limits, shared by the inspector and the sanitizer.
PROP_LIMITS: dict[str, tuple[float, float]] = {
    "x": (-4.0, 4.0),
    "y": (-4.0, 4.0),
    "scale": (0.05, 10.0),
    "rotation": (-180.0, 180.0),
    "opacity": (0.0, 1.0),
    "depth": (-2.0, 2.0),
}

DEFAULT_EASE = "ease_in_out"
MAX_KEY_TIME = 600.0


def clamp_value(prop: str, value) -> float:
    """Clamp one property value to the renderer's usable range."""
    low, high = PROP_LIMITS.get(prop, (-1.0e6, 1.0e6))
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        number = 0.0
    if not math.isfinite(number):
        number = 0.0
    return min(high, max(low, number))


def ease_ratio(ease: str, ratio: float) -> float:
    """Map a 0..1 progress ratio through one easing curve."""
    r = min(1.0, max(0.0, float(ratio)))
    if ease == "ease_in":
        return r * r
    if ease == "ease_out":
        return 1.0 - (1.0 - r) * (1.0 - r)
    if ease == "ease_in_out":
        return r * r * (3.0 - 2.0 * r)
    return r


def normalize_track(entries) -> list[dict]:
    """Return a clean, sorted track. Bad entries are dropped, not raised.

    Times are rounded to milliseconds and duplicates keep the last value. The
    track is capped at ``KEYFRAME_LIMIT`` keys so a hostile document cannot
    grow without bound.
    """
    if not isinstance(entries, (list, tuple)):
        return []
    cleaned: dict[float, dict] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            time_value = float(entry.get("t"))
            value = float(entry.get("v"))
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(time_value) or not math.isfinite(value):
            continue
        time_value = round(min(MAX_KEY_TIME, max(0.0, time_value)), 3)
        ease = entry.get("ease")
        if ease not in KEYFRAME_EASES:
            ease = DEFAULT_EASE
        cleaned[time_value] = {"t": time_value, "v": round(value, 6), "ease": ease}
    ordered = [cleaned[key] for key in sorted(cleaned)]
    return ordered[:KEYFRAME_LIMIT]


def track_for(layer, prop: str) -> list[dict]:
    """Return the stored track for one property, or an empty list."""
    if not isinstance(layer, dict):
        return []
    tracks = layer.get("keyframes")
    if not isinstance(tracks, dict):
        return []
    return normalize_track(tracks.get(prop))


def evaluate_track(entries, time_seconds, default: float = 0.0) -> float:
    """Evaluate a track at a time. Outside the keys, the end value holds."""
    track = normalize_track(entries)
    if not track:
        return float(default)
    try:
        moment = float(time_seconds)
    except (TypeError, ValueError, OverflowError):
        moment = 0.0
    if not math.isfinite(moment):
        moment = 0.0
    if moment <= track[0]["t"]:
        return track[0]["v"]
    if moment >= track[-1]["t"]:
        return track[-1]["v"]
    for index in range(len(track) - 1):
        start, end = track[index], track[index + 1]
        if start["t"] <= moment <= end["t"]:
            span = end["t"] - start["t"]
            if span <= 0:
                return end["v"]
            ratio = ease_ratio(start["ease"], (moment - start["t"]) / span)
            return start["v"] + (end["v"] - start["v"]) * ratio
    return track[-1]["v"]


def project_tracks(layer) -> dict[str, list[dict]]:
    """Return the layer's non-empty tracks, keyed by property name."""
    if not isinstance(layer, dict):
        return {}
    tracks = layer.get("keyframes")
    if not isinstance(tracks, dict):
        return {}
    out = {}
    for prop in KEYFRAME_PROPS:
        clean = normalize_track(tracks.get(prop))
        if clean:
            out[prop] = clean
    return out


def animated(layer: dict, time_seconds) -> dict:
    """Return a layer copy with keyframed properties evaluated at the time."""
    tracks = project_tracks(layer)
    if not tracks:
        return layer
    out = dict(layer)
    for prop, entries in tracks.items():
        out[prop] = evaluate_track(entries, time_seconds, layer.get(prop, 0.0))
    return out


def has_animation(layer) -> bool:
    """True when the layer has at least one usable keyframe."""
    return bool(project_tracks(layer))


def set_track(layer: dict, prop: str, entries) -> dict:
    """Return the layer's keyframe mapping with one track replaced or removed."""
    if prop not in KEYFRAME_PROPS:
        raise ValueError(f"unknown keyframe property: {prop!r}")
    tracks = {}
    existing = layer.get("keyframes")
    if isinstance(existing, dict):
        for name in KEYFRAME_PROPS:
            clean = normalize_track(existing.get(name))
            if clean:
                tracks[name] = clean
    clean = normalize_track(entries)
    if clean:
        tracks[prop] = clean
    else:
        tracks.pop(prop, None)
    return tracks
