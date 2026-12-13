"""Internet Archive image provider (zero-key public API)."""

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

SEARCH = "https://archive.org/advancedsearch.php"
ITEM_IMAGE = "https://archive.org/services/img/"
DETAILS = "https://archive.org/details/"


def _first(value):
    if isinstance(value, (list, tuple)):
        return value[0] if value else ""
    return value or ""


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


class InternetArchiveProvider(ImageRepoProvider):
    """Search the Internet Archive image collections without an API key."""

    name = "archive"
    label = "Internet Archive"
    requires_key = False

    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all", license_filter: str = "all"):
        query = str(query or "").strip()
        page = max(1, int(page))
        per_page = max(1, min(100, int(per_page)))
        if not query:
            return self._page_result(query, page, per_page, [], 0, False)
        params = [
            ("q", f"{query} AND mediatype:image"),
            ("fl[]", "identifier"),
            ("fl[]", "title"),
            ("fl[]", "creator"),
            ("fl[]", "licenseurl"),
            ("fl[]", "rights"),
            ("fl[]", "date"),
            ("fl[]", "publicdate"),
            ("rows", str(per_page)),
            ("page", str(page)),
            ("output", "json"),
        ]
        url = SEARCH + "?" + urllib.parse.urlencode(params)
        status, payload, raw = http_json(url, timeout=self.timeout)
        if status == 429:
            raise RepoError("Internet Archive is rate limited; try again shortly.")
        if status >= 400:
            raise RepoError(f"Internet Archive returned HTTP {status}")
        if not isinstance(payload, dict):
            raise RepoError("Internet Archive returned an invalid response")

        response = payload.get("response") if isinstance(payload.get("response"), dict) else {}
        docs = response.get("docs") or []
        total = _int(response.get("numFound")) or None
        assets: list[RemoteAsset] = []
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            identifier = str(doc.get("identifier") or "").strip()
            if not identifier:
                continue
            title = strip_html(_first(doc.get("title")) or identifier)
            author = strip_html(_first(doc.get("creator")) or "Internet Archive")
            license_name = strip_html(
                _first(doc.get("licenseurl")) or _first(doc.get("rights"))) or "Unknown"
            if not license_ok(license_name, license_filter):
                continue
            width = _int(doc.get("width"))
            height = _int(doc.get("height"))
            if not orientation_ok(width, height, orientation):
                continue
            quoted = urllib.parse.quote(identifier)
            image = ITEM_IMAGE + quoted
            page_url = DETAILS + quoted
            assets.append(RemoteAsset(
                id=f"archive:{identifier}",
                source=self.name,
                title=title,
                author=author,
                license=license_name,
                attribution=make_attribution(title, author, license_name,
                                             self.label, page_url),
                width=width,
                height=height,
                thumb_url=image,
                full_url=image,
                tags=[],
                page_url=page_url,
                extra={"date": _first(doc.get("date")) or _first(doc.get("publicdate"))},
            ))

        has_more = bool(total and page * per_page < total) or len(docs) >= per_page
        return self._page_result(query, page, per_page, assets, total, has_more)
