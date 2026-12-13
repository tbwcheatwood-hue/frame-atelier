"""Bundled Stormglass Station demo project.

The plates live in the repository ``assets/`` folder, resolved from this file so
the demo works from any working directory.  The document goes through
``normalize_project`` so a new unsaved project already satisfies the current
schema and every layer carries its additive defaults.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fa.contracts import normalize_project

ASSETS = Path(__file__).resolve().parent.parent / "assets"


def _image(layer_id: str, name: str, depth: float, scale: float = 1.0) -> dict[str, Any]:
    return {
        "id": layer_id,
        "name": name,
        "kind": "image",
        "path": str(ASSETS / f"{layer_id}.png"),
        "visible": True,
        "opacity": 1.0,
        "depth": depth,
        "x": 0.0,
        "y": 0.0,
        "scale": scale,
    }


def _title() -> dict[str, Any]:
    return {
        "id": "title",
        "name": "Stormglass Title",
        "kind": "text",
        "text": "S T O R M G L A S S",
        "visible": True,
        "opacity": 1.0,
        "depth": 0.45,
        "x": 0.0,
        "y": -0.19,
        "scale": 1.0,
    }


def make_demo() -> dict[str, Any]:
    """Return a fresh, schema-normalised demo project."""
    project = {
        "version": 1,
        "title": "Stormglass Station",
        "duration": 10,
        "fps": 30,
        "camera": 0.8,
        "layers": [
            _image("city", "Flooded City", 0.04, 1.12),
            _image("train", "Platform & Train", 0.3, 1.15),
            _title(),
            _image("truss", "Steel Truss", 0.75, 1.22),
            _image("rain", "Rain on Glass", 0.94, 1.22),
        ],
    }
    return normalize_project(project)
