"""NASA Image and Video Library provider (zero-key public API)."""

from __future__ import annotations

import hashlib
import urllib.parse

from fa.contracts import RemoteAsset

from .base import (
    IMAGE_SUFFIXES,
    ImageRepoProvider,
    RepoError,
    asset_filename,
    detect_suffix,
    download_url,
    http_json,
    license_ok,
    make_attribution,
    orientation_ok,
)

API = "https://images-api.nasa.gov/search"
_ASSET = "https://images-api.nasa.gov/asset/"


class NasaProvider(ImageRepoProvider):
    name = "nasa"
    label = "NASA"
    requires_key = False

    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all",
               license_filter: str = "all"):
        query = str(query or "").strip()
        if not query:
            return self._page_result(query, page, per_page, [], 0, False)
        page = max(1, int(page))
        per_page = max(1, min(100, int(per_page)))
        params = {"q": query, "media_type": "image",
                  "page": str(page), "page_size": str(per_page)}
        url = API + "?" + urllib.parse.urlencode(params)
        status, payload, raw = http_json(url, timeout=self.timeout)
        if status >= 400:
            raise RepoError(f"NASA returned HTTP {status}")
        if not isinstance(payload, dict):
            raise RepoError("NASA returned an invalid response")
        collection = payload.get("collection") or {}
        items = collection.get("items") or []
        assets = []
        for item in items:
            if not isinstance(item, dict):
                continue
            data_list = item.get("data") or []
            data = data_list[0] if data_list and isinstance(data_list[0], dict) else {}
            title = str(data.get("title") or "NASA image")
            description = str(data.get("description") or "")
            author = str(data.get("photographer") or data.get("center") or "NASA")
            license_name = "Public Domain (NASA)"
            if not license_ok(license_name, license_filter):
                continue
            links = item.get("links") or []
            thumb_url = ""
            for link in links:
                if isinstance(link, dict):
                    href = str(link.get("href") or "")
                    if href:
                        thumb_url = href
                        if detect_suffix(href, "") in IMAGE_SUFFIXES:
                            break
            nasa_id = str(data.get("nasa_id") or "")
            full_url = str(item.get("href") or "")
            if not full_url and nasa_id:
                full_url = _ASSET + urllib.parse.quote(nasa_id)
            if not full_url and not thumb_url:
                continue
            width = int(data.get("width") or 0)
            height = int(data.get("height") or 0)
            # NASA search metadata rarely carries dimensions. ``orientation_ok``
            # keeps unknown sizes rather than silently dropping valid results.
            if not orientation_ok(width, height, orientation):
                continue
            page_url = f"https://images.nasa.gov/details/{urllib.parse.quote(nasa_id)}" if nasa_id else ""
            asset_id = nasa_id or hashlib.sha1(full_url.encode("utf-8")).hexdigest()[:16]
            assets.append(RemoteAsset(
                id=f"nasa:{asset_id}",
                source=self.name,
                title=title,
                author=author,
                license=license_name,
                attribution=make_attribution(title, author, license_name,
                                             self.label, page_url),
                width=width,
                height=height,
                thumb_url=thumb_url or full_url,
                full_url=full_url or thumb_url,
                tags=[part.strip() for part in description.split(",")[:6] if part.strip()],
                page_url=page_url,
                extra={"nasa_id": nasa_id, "description": description,
                       "date_created": data.get("date_created", "")},
            ))
        metadata = collection.get("metadata") or {}
        total = metadata.get("total_hits")
        try:
            total = int(total) if total is not None else None
        except (TypeError, ValueError):
            total = None
        has_more = len(assets) >= per_page or (total is not None and page * per_page < total)
        return self._page_result(query, page, per_page, assets, total, has_more)

    def download(self, asset, dest_dir, filename=None):
        from pathlib import Path
        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / (filename or asset_filename(asset, ".jpg"))
        url = asset.full_url or asset.thumb_url
        if url and (url.lower().endswith(".json") or "/asset/" in url):
            image_url = ""
            try:
                status, payload, raw = http_json(url, timeout=self.timeout)
            except RepoError:
                status, payload = 0, None
            if status < 400 and isinstance(payload, dict):
                collection = payload.get("collection") or {}
                for item in collection.get("items") or []:
                    href = str(item.get("href") or "")
                    if detect_suffix(href, "") in IMAGE_SUFFIXES:
                        image_url = href
                        break
            url = image_url or asset.thumb_url
        if not url:
            url = asset.thumb_url
        if not url:
            raise RepoError("NASA asset has no downloadable image")
        download_url(url, target, timeout=max(self.timeout * 4, 30))
        asset.local_path = str(target)
        return target
