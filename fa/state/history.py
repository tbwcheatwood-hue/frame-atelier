"""Undo/redo command helpers for the Frame Atelier studio.

The stack itself lives in :mod:`fa.contracts` so the model and the UI share one
definition.  The helpers below are pure functions: they return a new project
document and never mutate their input.
"""

from __future__ import annotations

import copy
from typing import Any

from fa.contracts import History, SnapshotCommand

__all__ = [
    "History",
    "SnapshotCommand",
    "transform_layer",
    "set_visibility",
    "set_locked",
    "set_solo",
    "insert_layer_cmd",
    "delete_layer_cmd",
    "reorder_layer_cmd",
    "replace_layer_cmd",
]


def _state(project: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(project)


def _find(project: dict[str, Any], layer_id: str) -> dict[str, Any]:
    for layer in project.get("layers", ()):
        if layer.get("id") == layer_id:
            return layer
    raise KeyError(f"unknown layer: {layer_id}")


def transform_layer(state: dict[str, Any], layer_id: str, **props: Any) -> dict[str, Any]:
    """Return a copy with transform/property values applied to one layer."""
    document = _state(state)
    _find(document, layer_id).update(props)
    return document


def set_visibility(state: dict[str, Any], layer_id: str, visible: bool) -> dict[str, Any]:
    document = _state(state)
    _find(document, layer_id)["visible"] = bool(visible)
    return document


def set_locked(state: dict[str, Any], layer_id: str, locked: bool) -> dict[str, Any]:
    document = _state(state)
    _find(document, layer_id)["locked"] = bool(locked)
    return document


def set_solo(state: dict[str, Any], layer_id: str, solo: bool) -> dict[str, Any]:
    document = _state(state)
    _find(document, layer_id)["solo"] = bool(solo)
    return document


def insert_layer_cmd(state: dict[str, Any], layer: dict[str, Any], index: int | None = None) -> dict[str, Any]:
    document = _state(state)
    if index is None:
        document["layers"].append(copy.deepcopy(layer))
    else:
        document["layers"].insert(index, copy.deepcopy(layer))
    return document


def delete_layer_cmd(state: dict[str, Any], layer_id: str) -> dict[str, Any]:
    document = _state(state)
    document["layers"] = [layer for layer in document["layers"] if layer.get("id") != layer_id]
    for layer in document["layers"]:
        if layer.get("parent") == layer_id:
            layer["parent"] = None
    return document


def reorder_layer_cmd(state: dict[str, Any], layer_id: str, delta: int) -> dict[str, Any]:
    document = _state(state)
    layers = document["layers"]
    index = next((i for i, layer in enumerate(layers) if layer.get("id") == layer_id), None)
    if index is None:
        return document
    target = max(0, min(len(layers) - 1, index + int(delta)))
    layers.insert(target, layers.pop(index))
    return document


def replace_layer_cmd(state: dict[str, Any], layer_id: str, **props: Any) -> dict[str, Any]:
    return transform_layer(state, layer_id, **props)
