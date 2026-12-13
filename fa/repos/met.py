"""The Met Open Access image provider (zero-key public API)."""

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

SEARCH = "https://collectionapi.metmuseum.org/public/collection/v1/search"
OBJECT = "https://collectionapi.metmuseum.org/public/collection/v1/objects/"


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


class MetProvider(ImageRepoProvider):
    """Search public-domain objects from The Met collection."""

    name = "met"
    label = "The Met"
    requires_key = False

    def _object(self, object_id: int) -> dict | None:
        # Keep one slow object from using the whole federated-search budget.
        timeout = min(self.timeout, 3.0)
        status, payload, raw = http_json(f"{OBJECT}{object_id}", timeout=timeout)
        if status != 200 or not isinstance(payload, dict):
            return None
        return payload

    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all", license_filter: str = "all"):
        query = str(query or "").strip()
        page = max(1, int(page))
        per_page = max(1, min(100, int(per_page)))
        if not query:
            return self._page_result(query, page, per_page, [], 0, False)
        params = {"q": query, "hasImages": "true"}
        url = SEARCH + "?" + urllib.parse.urlencode(params)
        status, payload, raw = http_json(url, timeout=self.timeout)
        if status == 429:
            raise RepoError("The Met is rate limited; try again shortly.")
        if status >= 400:
            raise RepoError(f"The Met returned HTTP {status}")
        if not isinstance(payload, dict):
            raise RepoError("The Met returned an invalid response")

        object_ids = [oid for oid in (_int(value) for value in payload.get("objectIDs") or [])
                      if oid > 0]
        total = len(object_ids)
        start = (page - 1) * per_page
        # Object lookups are one request each; cap them to the search budget so
        # a slow Met API cannot hold a federated search thread for minutes.
        budget = max(1, int(max(0.1, self.timeout) / 1.5))
        window = object_ids[start:start + min(per_page, budget)]
        assets: list[RemoteAsset] = []
        for object_id in window:
            try:
                data = self._object(object_id)
            except RepoError:
                # One slow or missing object must not fail the whole search.
                continue
            if not data or not data.get("isPublicDomain"):
                continue
            full_url = str(data.get("primaryImage") or "").strip()
            if not full_url:
                continue
            license_name = "Public Domain (The Met)"
            if not license_ok(license_name, license_filter):
                continue
            width = _int(data.get("primaryImageWidth"))
            height = _int(data.get("primaryImageHeight"))
            if not orientation_ok(width, height, orientation):
                continue
            title = strip_html(data.get("title") or "The Met artwork")
            author = strip_html(data.get("artistDisplayName") or "The Met")
            page_url = str(data.get("objectURL") or "").strip()
            tags = []
            for tag in data.get("tags") or []:
                if isinstance(tag, dict):
                    tag = tag.get("term") or tag.get("name")
                if tag:
                    tags.append(strip_html(tag))
                if len(tags) >= 8:
                    break
            assets.append(RemoteAsset(
                id=f"met:{object_id}",
                source=self.name,
                title=title,
                author=author,
                license=license_name,
                attribution=make_attribution(title, author, license_name,
                                             self.label, page_url),
                width=width,
                height=height,
                thumb_url=str(data.get("primaryImageSmall") or full_url),
                full_url=full_url,
                tags=tags,
                page_url=page_url,
                extra={"date": data.get("objectDate"),
                       "medium": data.get("medium"),
                       "department": data.get("department")},
            ))

        has_more = start + len(window) < total
        return self._page_result(query, page, per_page, assets, total, has_more)
