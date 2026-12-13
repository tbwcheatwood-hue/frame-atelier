"""Unsplash search provider (optional free API key)."""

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

API = "https://api.unsplash.com/search/photos"


class UnsplashProvider(ImageRepoProvider):
    name = "unsplash"
    label = "Unsplash"
    requires_key = True

    def available(self) -> bool:
        return bool(str(self.settings.get("unsplash_key") or "").strip())

    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all",
               license_filter: str = "all"):
        key = str(self.settings.get("unsplash_key") or "").strip()
        if not key:
            raise RepoError("Add an Unsplash API key in Asset Hub settings.")
        query = str(query or "").strip()
        if not query:
            return self._page_result(query, page, per_page, [], 0, False)
        page = max(1, int(page))
        per_page = max(1, min(30, int(per_page)))
        params = {"query": query, "page": str(page), "per_page": str(per_page)}
        orientation_map = {"landscape": "landscape", "portrait": "portrait",
                           "square": "squarish"}
        if orientation in orientation_map:
            params["orientation"] = orientation_map[orientation]
        url = API + "?" + urllib.parse.urlencode(params)
        status, payload, raw = http_json(
            url, headers={"Authorization": f"Client-ID {key}",
                          "Accept-Version": "v1"},
            timeout=self.timeout)
        if status in (401, 403):
            raise RepoError("Unsplash rejected the API key.")
        if status == 429:
            raise RepoError("Unsplash rate limit reached; try again shortly.")
        if status >= 400:
            raise RepoError(f"Unsplash returned HTTP {status}")
        if not isinstance(payload, dict):
            raise RepoError("Unsplash returned an invalid response")
        assets = []
        for item in payload.get("results") or []:
            if not isinstance(item, dict):
                continue
            urls = item.get("urls") or {}
            full_url = str(urls.get("full") or urls.get("regular") or "")
            thumb_url = str(urls.get("small") or urls.get("regular") or full_url)
            if not full_url and not thumb_url:
                continue
            license_name = "Unsplash License"
            if not license_ok(license_name, license_filter):
                continue
            width = int(item.get("width") or 0)
            height = int(item.get("height") or 0)
            if not orientation_ok(width, height, orientation):
                continue
            user = item.get("user") or {}
            author = strip_html(user.get("name") or user.get("username") or "")
            title = strip_html(item.get("alt_description") or
                               item.get("description") or "Unsplash photo")
            links = item.get("links") or {}
            page_url = str(links.get("html") or "")
            tags = []
            for tag in item.get("tags") or []:
                title_value = tag.get("title") if isinstance(tag, dict) else tag
                if title_value:
                    tags.append(strip_html(title_value))
            assets.append(RemoteAsset(
                id=f"unsplash:{item.get('id') or full_url}",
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
                extra={"download_url": links.get("download", "")},
            ))
        total = payload.get("total")
        try:
            total = int(total) if total is not None else None
        except (TypeError, ValueError):
            total = None
        total_pages = payload.get("total_pages")
        try:
            total_pages = int(total_pages) if total_pages is not None else None
        except (TypeError, ValueError):
            total_pages = None
        has_more = (total_pages is not None and page < total_pages) or len(assets) >= per_page
        return self._page_result(query, page, per_page, assets, total, has_more)
