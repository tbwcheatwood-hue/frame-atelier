"""Smithsonian Open Access provider (needs a free API key)."""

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

API = "https://api.si.edu/openaccess/api/v1.0/search"


def _text(value) -> str:
    if isinstance(value, dict):
        value = value.get("content")
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    return strip_html(value)


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


class SmithsonianProvider(ImageRepoProvider):
    """Search Smithsonian Open Access; disabled until a key is configured."""

    name = "smithsonian"
    label = "Smithsonian"
    requires_key = True

    def _key(self) -> str:
        return str(self.settings.get("smithsonian_key") or "").strip()

    def available(self) -> bool:
        return bool(self._key())

    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all", license_filter: str = "all"):
        query = str(query or "").strip()
        page = max(1, int(page))
        per_page = max(1, min(100, int(per_page)))
        key = self._key()
        if not key or not query:
            return self._page_result(query, page, per_page, [], 0, False)
        params = {"api_key": key, "q": query,
                  "start": str((page - 1) * per_page), "rows": str(per_page)}
        url = API + "?" + urllib.parse.urlencode(params)
        status, payload, raw = http_json(url, timeout=self.timeout)
        if status in (401, 403):
            raise RepoError("Smithsonian rejected the API key; check Asset Hub settings.")
        if status == 429:
            raise RepoError("Smithsonian is rate limited; try again shortly.")
        if status >= 400:
            raise RepoError(f"Smithsonian returned HTTP {status}")
        if not isinstance(payload, dict):
            raise RepoError("Smithsonian returned an invalid response")

        response = payload.get("response") if isinstance(payload.get("response"), dict) else {}
        rows = response.get("rows") or []
        total = _int(response.get("rowCount")) or None
        assets: list[RemoteAsset] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            content = row.get("content") if isinstance(row.get("content"), dict) else {}
            descriptive = (content.get("descriptiveNonRecessedText")
                           if isinstance(content.get("descriptiveNonRecessedText"), dict) else {})
            media = (content.get("online_media") or {}).get("media") or []
            full_url = ""
            thumb_url = ""
            for item in media:
                if isinstance(item, dict) and item.get("content"):
                    full_url = str(item["content"]).strip()
                    thumb_url = str(item.get("thumbnail") or full_url).strip()
                    break
            if not full_url:
                continue
            license_name = "CC0 (Smithsonian Open Access)"
            if not license_ok(license_name, license_filter):
                continue
            width = _int(row.get("width"))
            height = _int(row.get("height"))
            if not orientation_ok(width, height, orientation):
                continue

            title = strip_html(row.get("title") or _text(descriptive.get("title"))
                               or "Smithsonian image")
            freetext = content.get("freetext") if isinstance(content.get("freetext"), dict) else {}
            author = ""
            names = freetext.get("name") or []
            for name in names:
                if not isinstance(name, dict):
                    continue
                if str(name.get("label") or "").lower() in ("creator", "artist", "author", "maker"):
                    author = _text(name.get("content"))
                    break
            if not author and names and isinstance(names[0], dict):
                author = _text(names[0].get("content"))
            author = author or "Smithsonian"

            tags = []
            for topic in freetext.get("topic") or []:
                text = _text(topic)
                if text:
                    tags.append(text)
                if len(tags) >= 8:
                    break

            identifier = str(row.get("id") or "").strip()
            page_url = _text(descriptive.get("guid"))
            if not page_url and identifier:
                page_url = "https://www.si.edu/object/" + urllib.parse.quote(identifier)
            assets.append(RemoteAsset(
                id=f"smithsonian:{identifier or full_url}",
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
                extra={"description": _text(descriptive.get("text")),
                       "identifier": identifier},
            ))

        has_more = bool(total and page * per_page < total) or len(rows) >= per_page
        return self._page_result(query, page, per_page, assets, total, has_more)
