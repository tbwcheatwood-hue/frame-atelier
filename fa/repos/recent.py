"""Recent Asset Hub imports: small records that survive an app restart.

Records stay plain dictionaries so they can live in ``config.json`` without a
schema. The panel turns them back into :class:`RemoteAsset` objects when the
user inserts one, which keeps the download/copy path unchanged.
"""

from __future__ import annotations

import logging
from pathlib import Path

from fa.contracts import RemoteAsset

log = logging.getLogger(__name__)

MAX_RECENT = 60
_TEXT_FIELDS = ("title", "author", "license", "attribution", "page_url",
                "thumb_url", "full_url")


def _text(value, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:limit]


def normalize(record) -> dict | None:
    """Return a clean record, or ``None`` when it cannot identify an asset."""
    if not isinstance(record, dict):
        return None
    asset_id = _text(record.get("id"), 500)
    source = _text(record.get("source"), 40)
    out = {"id": asset_id, "source": source}
    for field in _TEXT_FIELDS:
        out[field] = _text(record.get(field), 4000)
    for field in ("width", "height"):
        try:
            number = int(record.get(field) or 0)
        except (TypeError, ValueError, OverflowError):
            number = 0
        out[field] = max(0, number)
    local = record.get("local_path")
    local_text = str(local).strip() if isinstance(local, (str, Path)) else ""
    out["local_path"] = local_text or None
    if not (asset_id or out["page_url"] or out["full_url"]):
        return None
    if not asset_id:
        out["id"] = out["page_url"] or out["full_url"]
    return out


def key_for(record: dict) -> str:
    """Stable identity used to drop duplicates."""
    return str(record.get("id") or record.get("page_url")
               or record.get("full_url") or "").strip().lower()


def normalize_records(value) -> list[dict]:
    """Clean a stored list: drop bad rows, de-duplicate and cap the length."""
    out: list[dict] = []
    seen: set[str] = set()
    for item in value if isinstance(value, (list, tuple)) else ():
        record = normalize(item)
        if record is None:
            continue
        marker = key_for(record)
        if not marker or marker in seen:
            continue
        seen.add(marker)
        out.append(record)
        if len(out) >= MAX_RECENT:
            break
    return out


def record_from_asset(asset) -> dict | None:
    if asset is None:
        return None
    return normalize({
        "id": getattr(asset, "id", ""),
        "source": getattr(asset, "source", ""),
        "title": getattr(asset, "title", ""),
        "author": getattr(asset, "author", ""),
        "license": getattr(asset, "license", ""),
        "attribution": getattr(asset, "attribution", ""),
        "page_url": getattr(asset, "page_url", ""),
        "thumb_url": getattr(asset, "thumb_url", ""),
        "full_url": getattr(asset, "full_url", ""),
        "width": getattr(asset, "width", 0),
        "height": getattr(asset, "height", 0),
        "local_path": getattr(asset, "local_path", None),
    })


def asset_from_record(record) -> RemoteAsset | None:
    clean = normalize(record)
    if clean is None:
        return None
    return RemoteAsset(
        id=clean["id"],
        source=clean["source"],
        title=clean["title"],
        author=clean["author"],
        license=clean["license"],
        attribution=clean["attribution"],
        page_url=clean["page_url"],
        thumb_url=clean["thumb_url"],
        full_url=clean["full_url"],
        width=clean["width"],
        height=clean["height"],
        local_path=clean["local_path"],
    )


def merge(existing, assets) -> list[dict]:
    """Put the given assets first, then the older records, without duplicates."""
    fresh = [record for record in (record_from_asset(asset) for asset in assets)
             if record is not None]
    if not fresh:
        return normalize_records(existing)
    markers = {key_for(record) for record in fresh}
    kept = [record for record in normalize_records(existing)
            if key_for(record) not in markers]
    return normalize_records(fresh + kept)


def persist(config, records) -> bool:
    """Write the shelf through ``AppConfig``; a read-only folder is not fatal."""
    try:
        config.set_recent_assets(records)
        config.save()
        return True
    except OSError as exc:
        log.warning("could not save recent imports: %s", exc)
        return False
