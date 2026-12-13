"""Library of Congress photos search provider (zero-key public API)."""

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

API = "https://www.loc.gov/photos/"


def _first(value):
    if isinstance(value, (list, tuple)):
        return value[0] if value else ""
    return value or ""


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


class LibraryOfCongressProvider(ImageRepoProvider):
    """Search the Library of Congress photo collections without an API key."""

    name = "loc"
    label = "Library of Congress"
    requires_key = False

    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all", license_filter: str = "all"):
        query = str(query or "").strip()
        page = max(1, int(page))
        per_page = max(1, min(100, int(per_page)))
        if not query:
            return self._page_result(query, page, per_page, [], 0, False)
        params = {"fo": "json", "q": query, "c": str(per_page), "sp": str(page)}
        url = API + "?" + urllib.parse.urlencode(params)
        status, payload, raw = http_json(url, timeout=self.timeout)
        if status == 429:
            raise RepoError("Library of Congress is rate limited; try again shortly.")
        if status >= 400:
            raise RepoError(f"Library of Congress returned HTTP {status}")
        if not isinstance(payload, dict):
            raise RepoError("Library of Congress returned an invalid response")

        assets: list[RemoteAsset] = []
        for entry in payload.get("results") or []:
            if not isinstance(entry, dict):
                continue
            item_id = str(entry.get("id") or entry.get("uuid") or "").strip()
            images = entry.get("image_url") or []
            if isinstance(images, str):
                images = [images]
            full_url = next((str(item) for item in images if item), "")
            if not full_url:
                for resource in entry.get("resources") or []:
                    if not isinstance(resource, dict):
                        continue
                    full_url = str(resource.get("image") or resource.get("url") or "").strip()
                    if full_url:
                        break
            if not full_url:
                continue

            thumbnail = entry.get("thumbnail") or {}
            thumb_url = ""
            if isinstance(thumbnail, dict):
                thumb_url = str(thumbnail.get("image_url") or "").strip()

            rights = entry.get("rights") or []
            if isinstance(rights, str):
                rights = [rights]
            rights_text = " / ".join(strip_html(item) for item in rights if item)
            if "public domain" in rights_text.lower():
                license_name = "Public Domain (Library of Congress)"
            else:
                license_name = rights_text or "Unknown"
            if not license_ok(license_name, license_filter):
                continue

            width = _int(entry.get("width"))
            height = _int(entry.get("height"))
            if not orientation_ok(width, height, orientation):
                continue

            title = strip_html(entry.get("title") or "Library of Congress image")
            author = strip_html(_first(entry.get("contributor")))
            item = entry.get("item") or {}
            page_url = ""
            if isinstance(item, dict):
                page_url = str(item.get("link") or "").strip()
            if not page_url and item_id:
                page_url = f"https://www.loc.gov/item/{urllib.parse.quote(item_id)}/"

            subject = entry.get("subject") or []
            if isinstance(subject, str):
                subject = [subject]
            tags = [strip_html(tag) for tag in subject if isinstance(tag, str)][:8]
            assets.append(RemoteAsset(
                id=f"loc:{item_id or full_url}",
                source=self.name,
                title=title,
                author=author,
                license=license_name,
                attribution=make_attribution(title, author, license_name,
                                             self.label, page_url),
                width=width,
                height=height,
                thumb_url=thumb_url or full_url,
                full_url=full_url,
                tags=tags,
                page_url=page_url,
                extra={"date": entry.get("date"),
                       "description": strip_html(entry.get("description"))},
            ))

        pagination = payload.get("pagination") or {}
        total = _int(pagination.get("of") or pagination.get("total")) or None
        has_more = bool(total and page * per_page < total) or len(assets) >= per_page
        return self._page_result(query, page, per_page, assets, total, has_more)
