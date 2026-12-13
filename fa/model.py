"""Frame Atelier scene documents (no GUI or rendering dependencies).

The on-disk core stays ``version: 1`` for backward compatibility.  Additive
features (groups, locking, video layers, effects, generation metadata) are
described by ``schema_version`` and are only filled in by
``migrate_project`` so loading a legacy document returns exactly the data that
was written.
"""

import contextlib
import copy
import json
import math
import os
from pathlib import Path
import shutil
import tempfile
import zipfile

from fa.contracts import (
    BLEND_MODES,
    KEYFRAME_EASES,
    KEYFRAME_LIMIT,
    KEYFRAME_PROPS,
    LOOP_MODES,
    TEXT_ALIGN,
    TEXT_FONTS,
    normalize_project,
)

VERSION = 1
MAX_PROJECT_BYTES = 16 * 1024 * 1024
MAX_LAYERS = 1024
ASSET_KINDS = ("image", "video")


class ProjectError(ValueError):
    """An invalid or unsupported project document."""


def _fail(field, reason):
    raise ProjectError(f"{field}: {reason}")


def _has_string(obj, field, location, *, allow_empty=False):
    val = obj.get(field)
    if not isinstance(val, str) or (not allow_empty and not val.strip()):
        _fail(f"{location}{field}", "expected a string" if allow_empty else "expected a nonempty string")
    return val


def _number(obj, field, location, *, default=None):
    val = obj.get(field, default)
    if type(val) is int:
        return val
    if type(val) is float and math.isfinite(val):
        return val
    _fail(f"{location}{field}", "expected a finite number")


def _optional_number(obj, field, location):
    if field in obj and obj[field] is not None:
        return _number(obj, field, location)
    return None


def _optional_bool(obj, field, location):
    if field in obj and type(obj[field]) is not bool:
        _fail(f"{location}{field}", "expected true or false")


def _validate_effects(layer, location):
    effects = layer.get("effects")
    if effects is None:
        return
    if not isinstance(effects, dict):
        _fail(location + "effects", "expected an object")
    for field in ("blur", "exposure", "shadow", "glow"):
        _optional_number(effects, field, location + "effects.")
    tint = effects.get("tint")
    if tint is not None:
        if not isinstance(tint, (list, tuple)) or len(tint) != 3:
            _fail(location + "effects.tint", "expected three numbers")
        for index, value in enumerate(tint):
            if type(value) not in (int, float) or not math.isfinite(value):
                _fail(f"{location}effects.tint[{index}]", "expected a finite number")


def _validate_generation_metadata(layer, location):
    meta = layer.get("generation_metadata")
    if meta is None:
        return
    if not isinstance(meta, dict):
        _fail(location + "generation_metadata", "expected an object")
    for field in ("engine", "model", "prompt", "negative_prompt", "workflow"):
        if field in meta and not isinstance(meta[field], str):
            _fail(location + f"generation_metadata.{field}", "expected a string")
    for field in ("seed", "steps", "frames", "fps"):
        if field in meta and meta[field] is not None:
            if type(meta[field]) is not int:
                _fail(location + f"generation_metadata.{field}", "expected an integer")
    for field in ("cfg", "width", "height", "duration"):
        if field in meta and meta[field] is not None:
            if type(meta[field]) not in (int, float) or not math.isfinite(meta[field]):
                _fail(location + f"generation_metadata.{field}", "expected a finite number")


def _validate_audio(project):
    """Validate the optional audio track; a missing file is not an error."""
    audio = project.get("audio")
    if audio is None:
        return
    if not isinstance(audio, dict):
        _fail("audio", "expected an object or null")
    path = _has_string(audio, "path", "audio.")
    if "\x00" in path:
        _fail("audio.path", "must not contain a null character")
    offset = _optional_number(audio, "offset", "audio.")
    if offset is not None and abs(offset) > 36_000:
        _fail("audio.offset", "must be within 36000 seconds")
    volume = _optional_number(audio, "volume", "audio.")
    if volume is not None and not 0 <= volume <= 2:
        _fail("audio.volume", "must be within 0 to 2")
    _optional_bool(audio, "muted", "audio.")


def _validate_keyframes(layer, location):
    """Validate eased motion keys: known props, finite times and valid eases."""
    tracks = layer.get("keyframes")
    if tracks is None:
        return
    if not isinstance(tracks, dict):
        _fail(location + "keyframes", "expected an object")
    for prop, entries in tracks.items():
        where = f"{location}keyframes.{prop}"
        if prop not in KEYFRAME_PROPS:
            _fail(where, f"expected one of {', '.join(KEYFRAME_PROPS)}")
        if not isinstance(entries, list):
            _fail(where, "expected a list of keys")
        if not entries:
            _fail(where, "a track needs at least one key")
        if len(entries) > KEYFRAME_LIMIT:
            _fail(where, f"expected at most {KEYFRAME_LIMIT} keys")
        previous = None
        for index, entry in enumerate(entries):
            key_loc = f"{where}[{index}]"
            if not isinstance(entry, dict):
                _fail(key_loc, "expected an object")
            time_value = _number(entry, "t", key_loc)
            if not 0 <= time_value <= 600:
                _fail(key_loc + ".t", "must be between 0 and 600 seconds")
            if previous is not None and time_value <= previous:
                _fail(key_loc + ".t", "key times must increase")
            previous = time_value
            value = _number(entry, "v", key_loc)
            if prop == "opacity" and not 0 <= value <= 1:
                _fail(key_loc + ".v", "must be within 0 to 1")
            if prop == "scale" and not 0 < value <= 10:
                _fail(key_loc + ".v", "must be greater than 0 and at most 10")
            ease = entry.get("ease")
            if ease is not None and ease not in KEYFRAME_EASES:
                _fail(key_loc + ".ease", f"expected one of {', '.join(KEYFRAME_EASES)}")


def _validate_scene_extras(layer, location):
    """Validate the additive clip-audio, mask and text fields."""
    volume = _optional_number(layer, "audio_volume", location)
    if volume is not None and not 0 <= volume <= 2:
        _fail(location + "audio_volume", "must be within 0 to 2")
    _optional_bool(layer, "audio_muted", location)
    fade = _optional_number(layer, "audio_fade", location)
    if fade is not None and not 0 <= fade <= 10:
        _fail(location + "audio_fade", "must be within 0 to 10 seconds")
    feather = _optional_number(layer, "mask_feather", location)
    if feather is not None and not 0 <= feather <= 64:
        _fail(location + "mask_feather", "must be within 0 and 64 pixels")
    _optional_bool(layer, "mask_invert", location)
    polygon = layer.get("mask_polygon")
    if polygon is not None:
        if not isinstance(polygon, list) or not 3 <= len(polygon) <= 512:
            _fail(location + "mask_polygon", "expected 3 to 512 points")
        for index, point in enumerate(polygon):
            if (not isinstance(point, (list, tuple)) or len(point) != 2
                    or any(type(value) not in (int, float) or not math.isfinite(value)
                           or not 0 <= value <= 1 for value in point)):
                _fail(f"{location}mask_polygon[{index}]", "expected two values from 0 to 1")
    font = layer.get("text_font")
    if font is not None and font not in TEXT_FONTS:
        _fail(location + "text_font", f"expected one of {', '.join(TEXT_FONTS)}")
    size = _optional_number(layer, "text_size", location)
    if size is not None and not 0.1 <= size <= 8:
        _fail(location + "text_size", "must be within 0.1 and 8")
    align = layer.get("text_align")
    if align is not None and align not in TEXT_ALIGN:
        _fail(location + "text_align", f"expected one of {', '.join(TEXT_ALIGN)}")
    colour = layer.get("text_color")
    if colour is not None:
        if (not isinstance(colour, str) or len(colour) != 7 or not colour.startswith("#")
                or any(ch not in "0123456789abcdefABCDEF" for ch in colour[1:])):
            _fail(location + "text_color", "expected a #rrggbb colour")
    outline = _optional_number(layer, "text_outline", location)
    if outline is not None and not 0 <= outline <= 24:
        _fail(location + "text_outline", "must be within 0 and 24 pixels")


def _validate_camera_keys(project):
    """Validate an optional project-level camera move track."""
    keys = project.get("camera_keys")
    if keys is None:
        return
    if not isinstance(keys, list):
        _fail("camera_keys", "expected a list of keys")
    if len(keys) > KEYFRAME_LIMIT:
        _fail("camera_keys", f"expected at most {KEYFRAME_LIMIT} keys")
    previous = None
    for index, entry in enumerate(keys):
        where = f"camera_keys[{index}]"
        if not isinstance(entry, dict):
            _fail(where, "expected an object")
        moment = _number(entry, "t", where)
        if not 0 <= moment <= 600:
            _fail(where + ".t", "must be between 0 and 600 seconds")
        if previous is not None and moment <= previous:
            _fail(where + ".t", "key times must increase")
        previous = moment
        _number(entry, "v", where)
        ease = entry.get("ease")
        if ease is not None and ease not in KEYFRAME_EASES:
            _fail(where + ".ease", f"expected one of {', '.join(KEYFRAME_EASES)}")


def _validate_video(layer, location):
    path = _has_string(layer, "path", location)
    if "\x00" in path:
        _fail(location + "path", "must not contain a null character")
    if "fps" in layer:
        fps = _number(layer, "fps", location)
        if fps <= 0:
            _fail(location + "fps", "must be positive")
    loop = layer.get("loop_mode")
    if loop is not None and loop not in LOOP_MODES:
        _fail(location + "loop_mode", f"expected one of {', '.join(LOOP_MODES)}")
    trim_in = _optional_number(layer, "trim_in", location)
    trim_out = _optional_number(layer, "trim_out", location)
    if trim_in is not None and trim_in < 0:
        _fail(location + "trim_in", "must not be negative")
    if trim_out is not None and trim_out < 0:
        _fail(location + "trim_out", "must not be negative")
    if trim_in is not None and trim_out is not None and trim_out <= trim_in:
        _fail(location + "trim_out", "must be greater than trim_in")


def _validate_parents(layers):
    by_id = {layer["id"]: layer for layer in layers}
    for index, layer in enumerate(layers):
        parent = layer.get("parent")
        if parent is None:
            continue
        location = f"layers[{index}].parent"
        if not isinstance(parent, str):
            _fail(location, "expected a layer id or null")
        target = by_id.get(parent)
        if target is None or target.get("kind") != "group":
            _fail(location, "must reference a group layer")
    # Cycle detection follows the parent chain; visited nodes are memoized.
    for layer in layers:
        seen = set()
        node = layer
        while node is not None:
            if node["id"] in seen:
                _fail(f"layers[{layers.index(layer)}].parent", "group cycle detected")
            seen.add(node["id"])
            node = by_id.get(node.get("parent"))


def validate_project(project):
    """Validate required fields; additive metadata is retained for round-trips."""
    if not isinstance(project, dict):
        _fail("project", "expected an object")
    if type(project.get("version")) is not int or project["version"] != VERSION:
        _fail("version", f"only version {VERSION} is supported")
    if "schema_version" in project:
        schema = project["schema_version"]
        if type(schema) is not int or schema < 1:
            _fail("schema_version", "expected an integer of at least 1")
    _has_string(project, "title", "")
    if not .01 <= _number(project, "duration", "") <= 600:
        _fail("duration", "must be between 0.01 and 600 seconds")
    fps = project.get("fps")
    if type(fps) is not int or not 1 <= fps <= 120:
        _fail("fps", "expected an integer from 1 to 120")
    _number(project, "camera", "")
    _validate_audio(project)
    _validate_camera_keys(project)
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
            mask = layer.get("mask_path")
            if mask is not None:
                if not isinstance(mask, str) or not mask.strip():
                    _fail(loc + "mask_path", "expected a nonempty string or null")
                if "\x00" in mask:
                    _fail(loc + "mask_path", "must not contain a null character")
        elif kind == "text":
            _has_string(layer, "text", loc, allow_empty=True)
        elif kind == "video":
            _validate_video(layer, loc)
        elif kind != "group":
            _fail(loc + "kind", "expected image, text, video or group")
        if type(layer.get("visible")) is not bool:
            _fail(loc + "visible", "expected true or false")
        if not 0 <= _number(layer, "opacity", loc) <= 1:
            _fail(loc + "opacity", "must be within 0 to 1")
        for field in ("depth", "x", "y"):
            _number(layer, field, loc)
        if _number(layer, "scale", loc) <= 0:
            _fail(loc + "scale", "must be positive")
        _optional_number(layer, "rotation", loc)
        _optional_bool(layer, "locked", loc)
        _optional_bool(layer, "solo", loc)
        blend = layer.get("blend_mode")
        if blend is not None and blend not in BLEND_MODES:
            _fail(loc + "blend_mode", f"expected one of {', '.join(BLEND_MODES)}")
        _validate_scene_extras(layer, loc)
        _validate_effects(layer, loc)
        _validate_keyframes(layer, loc)
        _validate_generation_metadata(layer, loc)
    _validate_parents(layers)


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


def load_project(path, *, migrate=False):
    """Read a v1 JSON project. A missing asset can later be relinked.

    ``migrate=True`` returns a normalized copy with every additive default set.
    The default is deliberately non-mutating so a legacy document round-trips
    exactly as written.
    """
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
        if layer["kind"] in ASSET_KINDS:
            layer["path"] = str(_abs(path.parent / layer["path"]))
            if layer.get("mask_path"):
                layer["mask_path"] = str(_abs(path.parent / layer["mask_path"]))
    audio = project.get("audio")
    if isinstance(audio, dict) and audio.get("path"):
        audio["path"] = str(_abs(path.parent / audio["path"]))
    if migrate:
        project = normalize_project(project)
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
            if layer["kind"] in ASSET_KINDS:
                source = _abs(path.parent / layer["path"])
                layer["path"] = (
                    source.relative_to(path.parent).as_posix()
                    if source.is_relative_to(path.parent)
                    else str(source)
                )
                mask = layer.get("mask_path")
                if mask:
                    mask_source = _abs(path.parent / mask)
                    layer["mask_path"] = (
                        mask_source.relative_to(path.parent).as_posix()
                        if mask_source.is_relative_to(path.parent)
                        else str(mask_source)
                    )
        audio = document.get("audio")
        if isinstance(audio, dict) and audio.get("path"):
            audio_source = _abs(path.parent / audio["path"])
            audio["path"] = (
                audio_source.relative_to(path.parent).as_posix()
                if audio_source.is_relative_to(path.parent)
                else str(audio_source)
            )
        raw = (json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise ProjectError(f"could not serialize project: {exc}") from exc
    if len(raw) > MAX_PROJECT_BYTES:
        _fail("project", "document is too large")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Temporary file is on the same filesystem as the target for atomic replace.
    fd, tempname = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tempname, path)
        # Best-effort directory fsync on platforms/filesystems that support it.
        with contextlib.suppress(OSError):
            dirfd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tempname)


def migrate_project(project):
    """Return a normalized deep copy with all additive defaults applied."""
    validate_project(project)
    return normalize_project(copy.deepcopy(project))


def _by_id(project):
    return {layer["id"]: layer for layer in project.get("layers", [])}


def _ancestors(project, layer):
    by_id = _by_id(project)
    parent = layer.get("parent")
    seen = set()
    while parent is not None and parent not in seen:
        seen.add(parent)
        group = by_id.get(parent)
        if group is None:
            return
        yield group
        parent = group.get("parent")


def effective_visibility(project, layer):
    """Visibility after group visibility and solo-view rules."""
    if not layer.get("visible", True):
        return False
    for group in _ancestors(project, layer):
        if not group.get("visible", True):
            return False
    if not solo_active(project):
        return True
    # A solo layer, or any layer inside a solo group, stays visible.
    if layer.get("solo"):
        return True
    return any(group.get("solo") for group in _ancestors(project, layer))


def effective_locked(project, layer):
    if layer.get("locked"):
        return True
    return any(group.get("locked") for group in _ancestors(project, layer))


def solo_active(project):
    return any(layer.get("solo") for layer in project.get("layers", ()))


def iter_asset_layers(project):
    for layer in project.get("layers", ()):
        if layer.get("kind") in ASSET_KINDS:
            yield layer


def asset_paths(project):
    return [layer["path"] for layer in iter_asset_layers(project) if layer.get("path")]


def placeholder_assets(project):
    """Return ``(id, name)`` pairs for layers whose media is unresolved."""
    return [(layer["id"], layer.get("name", layer["id"]))
            for layer in iter_asset_layers(project)
            if not layer.get("path") or not Path(layer["path"]).is_file()]


def missing_assets(project):
    """Return the IDs (in scene order) of unresolved image/video layers."""
    return [item_id for item_id, _ in placeholder_assets(project)]


def relink_asset(project, layer_id, new_path):
    """Return a copy with one asset layer pointed at a new file."""
    document = copy.deepcopy(project)
    target = next((layer for layer in document.get("layers", ()) if layer.get("id") == layer_id), None)
    if target is None:
        raise ProjectError(f"{layer_id}: unknown layer")
    if target.get("kind") not in ASSET_KINDS:
        raise ProjectError(f"{layer_id}: not an asset layer")
    target["path"] = str(_abs(new_path))
    return document


def insert_layer(project, layer, index=None):
    document = copy.deepcopy(project)
    if index is None:
        document["layers"].append(copy.deepcopy(layer))
    else:
        document["layers"].insert(index, copy.deepcopy(layer))
    return document


def delete_layer(project, layer_id):
    document = copy.deepcopy(project)
    document["layers"] = [layer for layer in document["layers"] if layer["id"] != layer_id]
    for layer in document["layers"]:
        if layer.get("parent") == layer_id:
            layer["parent"] = None
    return document


def reorder_layer(project, layer_id, delta):
    document = copy.deepcopy(project)
    layers = document["layers"]
    index = next((i for i, layer in enumerate(layers) if layer["id"] == layer_id), None)
    if index is None:
        return document
    target = max(0, min(len(layers) - 1, index + int(delta)))
    layers.insert(target, layers.pop(index))
    return document


def move_layer_to_group(project, layer_id, group_id):
    document = copy.deepcopy(project)
    target = next((layer for layer in document["layers"] if layer["id"] == layer_id), None)
    if target is None:
        raise ProjectError(f"{layer_id}: unknown layer")
    if group_id is not None:
        group = next((layer for layer in document["layers"] if layer["id"] == group_id), None)
        if group is None or group.get("kind") != "group":
            raise ProjectError(f"{group_id}: not a group layer")
        if group_id == layer_id:
            raise ProjectError("a group cannot be its own parent")
        node = group
        while node is not None:
            if node.get("id") == layer_id:
                raise ProjectError("group cycle detected")
            parent = node.get("parent")
            node = next((layer for layer in document["layers"] if layer["id"] == parent), None)
    target["parent"] = group_id
    return document


def _resolve_source(path, base_dir):
    candidate = Path(os.fspath(path)).expanduser()
    if candidate.is_absolute():
        return candidate
    return Path(base_dir) / candidate


def _unique_name(name, used):
    candidate = name
    stem, suffix = Path(name).stem, Path(name).suffix
    counter = 2
    while candidate.lower() in used:
        candidate = f"{stem}-{counter}{suffix}"
        counter += 1
    used.add(candidate.lower())
    return candidate


def package_project(project, destination, *, as_zip=False):
    """Bundle the document and every existing asset into a portable package.

    The original project and its original files are never modified.  Saved
    asset references become ``assets/<name>`` so the package folder can move
    anywhere.  With ``as_zip=True`` the folder is written as a single zip.
    """
    validate_project(project)
    destination = _abs(destination)
    if as_zip and destination.suffix.lower() != ".zip":
        destination = destination.with_suffix(".zip")
    if not as_zip and destination.is_file():
        raise ProjectError(f"package destination is a file: {destination}")
    parent = destination.parent
    parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".frame-package-", dir=parent))
    try:
        assets_dir = staging / "assets"
        assets_dir.mkdir()
        document = copy.deepcopy(project)
        used = set()
        for layer in document.get("layers", ()):
            if layer.get("kind") not in ASSET_KINDS:
                continue
            for field in ("path", "mask_path"):
                raw = layer.get(field)
                if not raw:
                    continue
                source = _resolve_source(raw, Path.cwd())
                if not source.is_file():
                    continue
                name = _unique_name(source.name or "asset", used)
                shutil.copy2(source, assets_dir / name)
                layer[field] = f"assets/{name}"
        audio = document.get("audio")
        if isinstance(audio, dict) and audio.get("path"):
            audio_source = _resolve_source(audio["path"], Path.cwd())
            if audio_source.is_file():
                name = _unique_name(audio_source.name or "audio", used)
                shutil.copy2(audio_source, assets_dir / name)
                audio["path"] = f"assets/{name}"
        title = "".join(ch for ch in str(project.get("title", "project")) if ch.isalnum() or ch in "-_ ").strip()
        document_path = staging / f"{title or 'project'}.frame.json"
        save_project(document, document_path)
        if as_zip:
            with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
                for item in sorted(staging.rglob("*")):
                    if item.is_file():
                        archive.write(item, item.relative_to(staging).as_posix())
            return destination
        destination.mkdir(parents=True, exist_ok=True)
        for item in sorted(staging.iterdir()):
            target = destination / item.name
            if item.is_dir():
                if target.exists():
                    shutil.rmtree(target)
                shutil.copytree(item, target)
            else:
                shutil.copy2(item, target)
        return destination
    finally:
        shutil.rmtree(staging, ignore_errors=True)
