"""Direct image URL importer with content-type and size validation."""

from __future__ import annotations

import hashlib
import os
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from fa.contracts import RemoteAsset

from .base import (
    USER_AGENT,
    ImageRepoProvider,
    RepoError,
    detect_suffix,
    make_attribution,
    safe_filename,
)

MAX_BYTES = 40 * 1024 * 1024
CONTENT_SUFFIXES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
}


def _headers() -> dict[str, str]:
    return {"User-Agent": USER_AGENT, "Accept": "image/*,*/*"}


def fetch_image(url: str, timeout: float = 30,
                max_bytes: int = MAX_BYTES) -> tuple[str, bytes]:
    """Download an image URL and return ``(content_type, data)``.

    Raises :class:`RepoError` for a bad URL, a non-image content type, an
    oversized file or a failed request.
    """
    text = str(url or "").strip()
    if not text.lower().startswith(("http://", "https://")):
        raise RepoError("Enter a direct image URL that starts with http:// or https://")
    request = urllib.request.Request(text, headers=_headers())
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200) or 200)
            if status != 200:
                raise RepoError(f"{text} returned HTTP {status}")
            content_type = ""
            headers = getattr(response, "headers", None)
            if headers is not None:
                try:
                    content_type = str(headers.get("Content-Type") or "")
                except Exception:
                    content_type = ""
            content_type = content_type.split(";")[0].strip().lower()
            if not content_type.startswith("image/"):
                raise RepoError(
                    f"{text} is not an image (Content-Type: {content_type or 'unknown'})")
            if headers is not None:
                try:
                    declared = int(str(headers.get("Content-Length") or "0"))
                except (TypeError, ValueError):
                    declared = 0
                if declared > max_bytes:
                    raise RepoError(
                        f"{text} is larger than {max_bytes // (1024 * 1024)} MB")
            data = response.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise RepoError(f"{text} returned HTTP 404") from exc
        raise RepoError(f"{text} returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        raise RepoError(f"Cannot reach {text}: {reason}") from exc
    if len(data) > max_bytes:
        raise RepoError(f"{text} is larger than {max_bytes // (1024 * 1024)} MB")
    if not data:
        raise RepoError(f"{text} returned an empty image")
    return content_type, bytes(data)


class DirectUrlProvider(ImageRepoProvider):
    name = "url"
    label = "Direct URL"
    requires_key = False

    def inspect(self, url: str) -> RemoteAsset:
        text = str(url or "").strip()
        content_type, data = fetch_image(text, timeout=max(self.timeout * 4, 20))
        width = height = 0
        try:
            from io import BytesIO

            from PIL import Image
        except ImportError:
            Image = None
        if Image is not None:
            try:
                with Image.open(BytesIO(data)) as image:
                    width, height = image.size
            except (OSError, ValueError, Image.DecompressionBombError):
                width = height = 0
        stem = Path(urllib.parse.urlparse(text).path).stem or "image"
        title = safe_filename(stem, "image")
        return RemoteAsset(
            id="url:" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:16],
            source=self.name,
            title=title,
            author="",
            license="Unknown",
            attribution=make_attribution(title, "", "Unknown", self.label, text),
            width=int(width or 0),
            height=int(height or 0),
            thumb_url=text,
            full_url=text,
            page_url=text,
            extra={"content_type": content_type, "bytes": len(data)},
        )

    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all", license_filter: str = "all"):
        text = str(query or "").strip()
        if not text:
            return self._page_result(text, page, per_page, [], 0, False)
        return self._page_result(text, page, per_page, [self.inspect(text)], 1, False)

    def download(self, asset: RemoteAsset, dest_dir, filename: str | None = None) -> Path:
        url = asset.full_url or asset.thumb_url
        if not url:
            raise RepoError("Direct URL asset has no URL")
        content_type, data = fetch_image(url, timeout=max(self.timeout * 4, 20))
        suffix = CONTENT_SUFFIXES.get(content_type) or detect_suffix(url, ".jpg")
        stem = safe_filename(Path(str(filename or asset.title or "image")).stem, "image")
        if filename:
            suffix = Path(str(filename)).suffix.lower() or suffix
        directory = Path(dest_dir)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{stem}{suffix}"
        number = 1
        while target.exists():
            target = directory / f"{stem}-{number}{suffix}"
            number += 1
        fd, temp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".part",
                                    dir=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
            os.replace(temp, target)
        except OSError as exc:
            raise RepoError(f"Could not save {url}: {exc}") from exc
        finally:
            try:
                os.unlink(temp)
            except OSError:
                pass
        asset.local_path = str(target)
        return target
