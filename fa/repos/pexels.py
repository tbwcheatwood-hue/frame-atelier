"""Pexels search provider (optional free API key)."""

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

API = "https://api.pexels.com/v1/search"


class PexelsProvider(ImageRepoProvider):
    name = "pexels"
    label = "Pexels"
    requires_key = True

    def available(self) -> bool:
        return bool(str(self.settings.get("pexels_key") or "").strip())

    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all",
               license_filter: str = "all"):
        key = str(self.settings.get("pexels_key") or "").strip()
        if not key:
            raise RepoError("Add a Pexels API key in Asset Hub settings.")
        query = str(query or "").strip()
        if not query:
            return self._page_result(query, page, per_page, [], 0, False)
        page = max(1, int(page))
        per_page = max(1, min(80, int(per_page)))
        params = {"query": query, "page": str(page), "per_page": str(per_page)}
        if orientation in ("landscape", "portrait", "square"):
            params["orientation"] = orientation
        url = API + "?" + urllib.parse.urlencode(params)
        status, payload, raw = http_json(
            url, headers={"Authorization": key}, timeout=self.timeout)
        if status in (401, 403):
            raise RepoError("Pexels rejected the API key.")
        if status == 429:
            raise RepoError("Pexels rate limit reached; try again shortly.")
        if status >= 400:
            raise RepoError(f"Pexels returned HTTP {status}")
        if not isinstance(payload, dict):
            raise RepoError("Pexels returned an invalid response")
        assets = []
        for item in payload.get("photos") or []:
            if not isinstance(item, dict):
                continue
            src = item.get("src") or {}
            full_url = str(src.get("original") or src.get("large2x") or "")
            thumb_url = str(src.get("medium") or src.get("small") or full_url)
            if not full_url and not thumb_url:
                continue
            license_name = "Pexels License"
            if not license_ok(license_name, license_filter):
                continue
            width = int(item.get("width") or 0)
            height = int(item.get("height") or 0)
            if not orientation_ok(width, height, orientation):
                continue
            author = strip_html(item.get("photographer") or "")
            title = strip_html(item.get("alt") or "Pexels photo")
            page_url = str(item.get("url") or "")
            assets.append(RemoteAsset(
                id=f"pexels:{item.get('id') or full_url}",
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
                tags=[part.strip() for part in str(item.get("alt") or "").split()[:6]],
                page_url=page_url,
                extra={"photographer_url": item.get("photographer_url", "")},
            ))
        total = payload.get("total_results")
        try:
            total = int(total) if total is not None else None
        except (TypeError, ValueError):
            total = None
        has_more = bool(payload.get("next_page")) or len(assets) >= per_page
        return self._page_result(query, page, per_page, assets, total, has_more)
