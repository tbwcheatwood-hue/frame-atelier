"""Pixabay search provider (optional free API key)."""

from __future__ import annotations

import urllib.parse

from fa.contracts import RemoteAsset

from .base import (
    ImageRepoProvider,
    RepoError,
    http_json,
    license_ok,
    make_attribution,
    orientation_ok,
    strip_html,
)

API = "https://pixabay.com/api/"


class PixabayProvider(ImageRepoProvider):
    name = "pixabay"
    label = "Pixabay"
    requires_key = True

    def available(self) -> bool:
        return bool(str(self.settings.get("pixabay_key") or "").strip())

    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all",
               license_filter: str = "all"):
        key = str(self.settings.get("pixabay_key") or "").strip()
        if not key:
            raise RepoError("Add a Pixabay API key in Asset Hub settings.")
        query = str(query or "").strip()
        if not query:
            return self._page_result(query, page, per_page, [], 0, False)
        page = max(1, int(page))
        per_page = max(1, min(200, int(per_page)))
        params = {"key": key, "q": query, "page": str(page),
                  "per_page": str(per_page), "image_type": "photo",
                  "safesearch": "true"}
        orientation_map = {"landscape": "horizontal", "portrait": "vertical"}
        if orientation in orientation_map:
            params["orientation"] = orientation_map[orientation]
        url = API + "?" + urllib.parse.urlencode(params)
        status, payload, raw = http_json(url, timeout=self.timeout)
        if status in (401, 403):
            raise RepoError("Pixabay rejected the API key.")
        if status == 429:
            raise RepoError("Pixabay rate limit reached; try again shortly.")
        if status >= 400:
            raise RepoError(f"Pixabay returned HTTP {status}")
        if not isinstance(payload, dict):
            raise RepoError("Pixabay returned an invalid response")
        assets = []
        for item in payload.get("hits") or []:
            if not isinstance(item, dict):
                continue
            full_url = str(item.get("largeImageURL") or item.get("webformatURL") or "")
            thumb_url = str(item.get("webformatURL") or item.get("previewURL") or full_url)
            if not full_url and not thumb_url:
                continue
            license_name = "Pixabay Content License"
            if not license_ok(license_name, license_filter):
                continue
            width = int(item.get("imageWidth") or 0)
            height = int(item.get("imageHeight") or 0)
            if not orientation_ok(width, height, orientation):
                continue
            author = strip_html(item.get("user") or "")
            title = strip_html(item.get("tags") or "Pixabay photo")
            page_url = str(item.get("pageURL") or "")
            tags = [part.strip() for part in str(item.get("tags") or "").split(",")
                    if part.strip()]
            assets.append(RemoteAsset(
                id=f"pixabay:{item.get('id') or full_url}",
                source=self.name,
                title=title,
                author=author,
                license=license_name,
                attribution=make_attribution(title, author, license_name,
                                             self.label, page_url),
                width=width,
                height=height,
                thumb_url=thumb_url,
                full_url=full_url or thumb_url,
                tags=tags,
                page_url=page_url,
                extra={"views": item.get("views"), "likes": item.get("likes")},
            ))
        total = payload.get("totalHits")
        try:
            total = int(total) if total is not None else None
        except (TypeError, ValueError):
            total = None
        has_more = (total is not None and page * per_page < total) or len(assets) >= per_page
        return self._page_result(query, page, per_page, assets, total, has_more)
