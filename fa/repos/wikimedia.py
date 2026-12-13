"""Wikimedia Commons search provider (public domain and CC media)."""

from __future__ import annotations

import urllib.parse

from fa.contracts import RemoteAsset

from .base import (
    USER_AGENT,
    ImageRepoProvider,
    RepoError,
    http_json,
    license_ok,
    make_attribution,
    orientation_ok,
    strip_html,
)

API = "https://commons.wikimedia.org/w/api.php"


def _meta(extmetadata, key: str) -> str:
    value = (extmetadata or {}).get(key) or {}
    if isinstance(value, dict):
        return strip_html(value.get("value", ""))
    return strip_html(value)


class WikimediaProvider(ImageRepoProvider):
    name = "wikimedia"
    label = "Wikimedia"
    requires_key = False

    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all",
               license_filter: str = "all"):
        query = str(query or "").strip()
        if not query:
            return self._page_result(query, page, per_page, [], 0, False)
        page = max(1, int(page))
        per_page = max(1, min(100, int(per_page)))
        params = {
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrsearch": query,
            "gsrnamespace": "6",
            "gsrlimit": str(per_page),
            "gsroffset": str((page - 1) * per_page),
            "prop": "imageinfo",
            "iiprop": "url|extmetadata|size",
            "iiurlwidth": "480",
            "origin": "*",
        }
        url = API + "?" + urllib.parse.urlencode(params)
        status, payload, raw = http_json(
            url, headers={"User-Agent": USER_AGENT}, timeout=self.timeout)
        if status >= 400:
            raise RepoError(f"Wikimedia returned HTTP {status}")
        if not isinstance(payload, dict):
            raise RepoError("Wikimedia returned an invalid response")
        query_info = payload.get("query") or {}
        pages = query_info.get("pages") or {}
        if isinstance(pages, list):
            page_items = pages
        elif isinstance(pages, dict):
            page_items = list(pages.values())
        else:
            page_items = []
        assets = []
        for page_data in page_items:
            if not isinstance(page_data, dict):
                continue
            info_list = page_data.get("imageinfo") or []
            info = info_list[0] if info_list and isinstance(info_list[0], dict) else {}
            full_url = info.get("url") or ""
            thumb_url = info.get("thumburl") or full_url
            if not full_url and not thumb_url:
                continue
            meta = info.get("extmetadata") or {}
            license_name = _meta(meta, "LicenseShortName") or "Unknown"
            if not license_ok(license_name, license_filter):
                continue
            width = int(info.get("width") or 0)
            height = int(info.get("height") or 0)
            if not orientation_ok(width, height, orientation):
                continue
            title = str(page_data.get("title") or "Wikimedia image")
            if title.lower().startswith("file:"):
                title = title[5:]
            author = _meta(meta, "Artist")
            page_url = info.get("descriptionurl") or ""
            tags = [part.strip() for part in _meta(meta, "Categories").split("|") if part.strip()]
            assets.append(RemoteAsset(
                id=f"wikimedia:{page_data.get('pageid') or full_url}",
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
                extra={"description": _meta(meta, "ImageDescription")},
            ))
        search_info = query_info.get("searchinfo") or {}
        total = search_info.get("totalhits")
        try:
            total = int(total) if total is not None else None
        except (TypeError, ValueError):
            total = None
        has_more = len(assets) >= per_page or (total is not None and page * per_page < total)
        return self._page_result(query, page, per_page, assets, total, has_more)

    def download(self, asset, dest_dir, filename=None):
        return super().download(asset, dest_dir, filename)
