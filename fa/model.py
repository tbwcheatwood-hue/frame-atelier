"""Version-one Frame Atelier scene documents (no GUI or rendering dependencies)."""

import copy
import json
import math
import os
from pathlib import Path
import tempfile

VERSION = 1
MAX_PROJECT_BYTES = 16 * 1024 * 1024
MAX_LAYERS = 1024


class ProjectError(ValueError):
    """An invalid or unsupported project document."""


def _fail(field, reason):
    raise ProjectError(f"{field}: {reason}")


def _has_string(obj, field, location, *, allow_empty=False):
    val = obj.get(field)
    if not isinstance(val, str) or (not allow_empty and not val.strip()):
        _fail(f"{location}{field}", "expected a string" if allow_empty else "expected a nonempty string")
    return val


def _number(obj, field, location):
    val = obj.get(field)
    if type(val) not in (int, float):
        _fail(f"{location}{field}", "expected a finite number")
    try:
        if math.isfinite(val):
            return val
    except OverflowError:
        pass
    _fail(f"{location}{field}", "expected a finite number")


def validate_project(project):
    """Validate required fields; trailing metadata is retained for round-trips.

    Layer order is back-to-front. Paths can be absolute or project-relative on
    disk; load_project normalizes them for the editor.
    """
    if not isinstance(project, dict):
        _fail("project", "expected an object")
    if type(project.get("version")) is not int or project["version"] != VERSION:
        _fail("version", f"only version {VERSION} is supported")
    _has_string(project, "title", "")
    if not .01 <= _number(project, "duration", "") <= 600:
        _fail("duration", "must be between 0.01 and 600 seconds")
    fps = project.get("fps")
    if type(fps) is not int or not 1 <= fps <= 120:
        _fail("fps", "expected an integer from 1 to 120")
    _number(project, "camera", "")
    layers = project.get("layers")
    if not isinstance(layers, list) or len(layers) > MAX_LAYERS:
        _fail("layers", f"expected a list of at most {MAX_LAYERS} layers")
    ids = set()
    for index, layer in enumerate(layers):
        loc = f"layers[{index}]."
        if not isinstance(layer, dict):
            _fail(loc.rstrip("."), "expected an object")
        item_id = _has_string(layer, "id", loc)
        if item_id in ids:
            _fail(loc + "id", "layer IDs must be unique")
        ids.add(item_id)
        _has_string(layer, "name", loc)
        kind = layer.get("kind")
        if kind == "image":
            path = _has_string(layer, "path", loc)
            if "\x00" in path:
                _fail(loc + "path", "must not contain a null character")
        elif kind == "text":
            _has_string(layer, "text", loc, allow_empty=True)
        else:
            _fail(loc + "kind", "expected image or text")
        if type(layer.get("visible")) is not bool:
            _fail(loc + "visible", "expected true or false")
        if not 0 <= _number(layer, "opacity", loc) <= 1:
            _fail(loc + "opacity", "must be within 0 to 1")
        for field in ("depth", "x", "y"):
            _number(layer, field, loc)
        if _number(layer, "scale", loc) <= 0:
            _fail(loc + "scale", "must be positive")


def _unique_object(pairs):
    obj = {}
    for key, val in pairs:
        if key in obj:
            raise ProjectError(f"duplicate JSON key: {key!r}")
        obj[key] = val
    return obj


def _reject_constant(token):
    raise ProjectError(f"invalid JSON number: {token}")


def _abs(path):
    # Resolve dot segments without following symlinks; keep the artist's
    # chosen filenames and portable relative asset references.
    return Path(os.path.abspath(os.fspath(path)))


def load_project(path):
    """Read a v1 JSON project. A missing asset can later be relinked."""
    path = _abs(path)
    with path.open("rb") as stream:
        raw = stream.read(MAX_PROJECT_BYTES + 1)
    if len(raw) > MAX_PROJECT_BYTES:
        _fail("project", "document is too large")
    try:
        project = json.loads(
            raw.decode("utf-8-sig"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except ProjectError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ProjectError(f"invalid project JSON: {exc}") from exc
    validate_project(project)
    for layer in project["layers"]:
        if layer["kind"] == "image":
            layer["path"] = str(_abs(path.parent / layer["path"]))
    return project


def save_project(project, path):
    """Persist atomically; do not mutate live scene data.

    Local assets within the project directory get relative paths for
    portability. External assets stay absolute. Relative paths passed by
    callers are interpreted relative to the destination directory.
    """
    validate_project(project)
    path = _abs(path)
    try:
        document = copy.deepcopy(project)
        for layer in document["layers"]:
            if layer["kind"] == "image":
                source = _abs(path.parent / layer["path"])
                layer["path"] = (
                    source.relative_to(path.parent).as_posix()
                    if source.is_relative_to(path.parent)
                    else str(source)
                )
        raw = (json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise ProjectError(f"could not serialize project: {exc}") from exc
    if len(raw) > MAX_PROJECT_BYTES:
        _fail("project", "document is too large")
    # Temporary file is on the same filesystem as the target for atomic replace.
    fd, tempname = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tempname, path)
        # Best-effort directory fsync on platforms/filesystems that support it.
        try:
            dirfd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
        except OSError:
            pass
    finally:
        try:
            os.unlink(tempname)
        except FileNotFoundError:
            pass


def missing_assets(project):
    """Return the IDs (in scene order) of unresolved image layers."""
    return [
        layer["id"] for layer in project["layers"]
        if layer["kind"] == "image" and not Path(layer["path"]).is_file()
    ]
