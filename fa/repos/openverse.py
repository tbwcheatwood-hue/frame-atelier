"""Openverse image search provider (zero-key public API)."""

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

API = "https://api.openverse.org/v1/images/"
_LICENSE_MAP = {
    "public_domain": "pdm,cc0",
    "cc": "by,by-sa,by-nc,by-nc-sa,by-nd,by-nc-nd",
    "commercial": "by,by-sa,cc0,pdm",
}


def _license_text(item: dict) -> str:
    code = str(item.get("license") or "").strip().lower()
    version = str(item.get("license_version") or "").strip()
    if code in ("pdm", "public-domain-mark"):
        return "Public Domain Mark"
    if code == "cc0":
        return "CC0"
    if code:
        return ("CC " + code.upper() + (" " + version if version else "")).strip()
    return "Unknown"


class OpenverseProvider(ImageRepoProvider):
    name = "openverse"
    label = "Openverse"
    requires_key = False

    def __init__(self, settings=None, timeout: float = 6.0):
        super().__init__(settings, timeout=min(float(timeout or 6.0), 6.0))

    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all",
               license_filter: str = "all"):
        query = str(query or "").strip()
        if not query:
            return self._page_result(query, page, per_page, [], 0, False)
        page = max(1, int(page))
        per_page = max(1, min(100, int(per_page)))
        params = {"q": query, "page": str(page), "page_size": str(per_page)}
        if orientation in ("landscape", "portrait", "square"):
            params["orientation"] = orientation
        if license_filter in _LICENSE_MAP:
            params["license"] = _LICENSE_MAP[license_filter]
        url = API + "?" + urllib.parse.urlencode(params)
        try:
            status, payload, raw = http_json(url, timeout=self.timeout)
        except RepoError as exc:
            raise RepoError("Openverse unreachable; other repositories still work.") from exc
        if status == 429:
            raise RepoError("Openverse is rate limited; try again shortly.")
        if status >= 400:
            raise RepoError(f"Openverse returned HTTP {status}")
        if not isinstance(payload, dict):
            raise RepoError("Openverse returned an invalid response")
        assets = []
        for item in payload.get("results") or []:
            if not isinstance(item, dict):
                continue
            full_url = str(item.get("url") or "")
            thumb_url = str(item.get("thumbnail") or full_url)
            if not full_url and not thumb_url:
                continue
            license_name = _license_text(item)
            if not license_ok(license_name, license_filter):
                continue
            width = int(item.get("width") or 0)
            height = int(item.get("height") or 0)
            if not orientation_ok(width, height, orientation):
                continue
            title = strip_html(item.get("title") or "Openverse image")
            author = strip_html(item.get("creator") or "")
            page_url = str(item.get("foreign_landing_url") or "")
            tags = []
            for tag in item.get("tags") or []:
                if isinstance(tag, dict):
                    name = tag.get("name") or tag.get("title")
                else:
                    name = tag
                if name:
                    tags.append(strip_html(name))
            assets.append(RemoteAsset(
                id=f"openverse:{item.get('id') or full_url}",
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
                extra={"source_name": item.get("source")},
            ))
        total = payload.get("result_count")
        try:
            total = int(total) if total is not None else None
        except (TypeError, ValueError):
            total = None
        page_count = payload.get("page_count")
        try:
            page_count = int(page_count) if page_count is not None else None
        except (TypeError, ValueError):
            page_count = None
        has_more = (page_count is not None and page < page_count) or len(assets) >= per_page
        return self._page_result(query, page, per_page, assets, total, has_more)
