"""Common contract and stdlib HTTP helpers for image repositories."""

from __future__ import annotations

import hashlib
import html
import json
import mimetypes
import os
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from fa.contracts import RemoteAsset, RepoSearchResult

USER_AGENT = "FrameAtelier/0.2 (+https://github.com/tbwcheatwood-hue/frame-atelier)"
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif")
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 256 * 1024 * 1024


class RepoError(RuntimeError):
    """A repository request failed or returned an unusable response."""


def validate_url(url: str) -> str:
    """Allow only absolute http(s) URLs into the network helpers."""
    text = str(url or "").strip()
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise RepoError(f"Only http:// and https:// URLs are allowed, got: {text[:120] or 'empty'}")
    return text


def _request_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json, image/*, */*"}
    headers.update(extra or {})
    return headers


def _parse_json(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except (ValueError, UnicodeDecodeError):
        return None


def http_json(url: str, data: bytes | None = None,
              headers: dict[str, str] | None = None, timeout: float = 10,
              method: str | None = None) -> tuple[int, Any, bytes]:
    """Return ``(status, parsed_json_or_none, raw_bytes)``.

    HTTP error responses are returned with their body so a provider can show
    the server message. Connection failures raise :class:`RepoError`.
    """
    url = validate_url(url)
    request = urllib.request.Request(
        url, data=data, headers=_request_headers(headers),
        method=method or ("POST" if data is not None else "GET"))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = int(response.status)
            raw = response.read(MAX_JSON_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raw = exc.read(MAX_JSON_BYTES + 1)
        return int(exc.code), _parse_json(raw), raw
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        raise RepoError(f"Cannot reach {url}: {reason}") from exc
    if len(raw) > MAX_JSON_BYTES:
        raise RepoError(f"Response from {url} is too large")
    return status, _parse_json(raw), raw


def http_bytes(url: str, timeout: float = 30,
               headers: dict[str, str] | None = None) -> bytes:
    url = validate_url(url)
    request = urllib.request.Request(url, headers=_request_headers(headers))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(MAX_DOWNLOAD_BYTES + 1)
            if len(raw) > MAX_DOWNLOAD_BYTES:
                raise RepoError(f"Response from {url} is too large")
            return raw
    except urllib.error.HTTPError as exc:
        raise RepoError(f"{url} returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        raise RepoError(f"Cannot reach {url}: {reason}") from exc


def download_url(url: str, dest, timeout: float = 60,
                 headers: dict[str, str] | None = None,
                 max_bytes: int = MAX_DOWNLOAD_BYTES) -> Path:
    url = validate_url(url)
    destination = Path(dest)
    destination.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers=_request_headers(headers))
    fd, temp = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".part",
                                dir=destination.parent)
    os.close(fd)
    written = 0
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response, \
                open(temp, "wb") as stream:
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    raise RepoError(
                        f"Download from {url} is larger than {max_bytes // (1024 * 1024)} MB")
                stream.write(chunk)
        if Path(temp).stat().st_size == 0:
            raise RepoError(f"Empty download from {url}")
        os.replace(temp, destination)
    except urllib.error.HTTPError as exc:
        raise RepoError(f"{url} returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        raise RepoError(f"Cannot download {url}: {reason}") from exc
    finally:
        try:
            os.unlink(temp)
        except OSError:
            pass
    return destination


THUMB_CACHE_FILES = 4000
THUMB_CACHE_BYTES = 512 * 1024 * 1024


def _prune_cache(directory: Path, max_files: int = THUMB_CACHE_FILES,
                 max_bytes: int = THUMB_CACHE_BYTES) -> None:
    """Keep a thumbnail directory bounded by file count and total size."""
    try:
        entries = [path for path in directory.iterdir() if path.is_file()]
    except OSError:
        return
    if not entries:
        return
    files = []
    total = 0
    for path in entries:
        try:
            stat = path.stat()
        except OSError:
            continue
        files.append((stat.st_mtime, stat.st_size, path))
        total += stat.st_size
    count = len(files)
    if count <= max_files and total <= max_bytes:
        return
    files.sort()
    for _, size, path in files:
        if count <= max_files and total <= max_bytes:
            break
        try:
            path.unlink()
        except OSError:
            continue
        count -= 1
        total -= size


def strip_html(value: Any) -> str:
    if not value:
        return ""
    text = str(value)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def safe_filename(text: str, default: str = "asset", maxlen: int = 80) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "", str(text or ""))
    cleaned = re.sub(r"\s+", "-", cleaned).strip(" ._-")
    cleaned = cleaned[:maxlen].strip(" ._-")
    return cleaned or default


def _url_suffix(url: str) -> str:
    suffix = Path(urllib.parse.urlparse(url or "").path).suffix.lower()
    return suffix if suffix in IMAGE_SUFFIXES else ""


def detect_suffix(url, default: str = ".jpg") -> str:
    """Pick a usable image suffix from a URL or filesystem path."""
    if not url:
        return default
    text = str(url)
    path = text.split("?", 1)[0].split("#", 1)[0]
    suffix = Path(path).suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        return suffix
    guessed = mimetypes.guess_extension(mimetypes.guess_type(path)[0] or "")
    if guessed in IMAGE_SUFFIXES:
        return guessed
    return default


def asset_filename(asset: RemoteAsset, suffix: str | None = None) -> str:
    ext = (suffix or _url_suffix(asset.full_url) or _url_suffix(asset.thumb_url)
           or ".jpg")
    if not ext.startswith("."):
        ext = "." + ext
    title = safe_filename(asset.title or asset.id, default=asset.id[:10])
    ident = safe_filename(str(asset.id)[:12], default="asset")
    return f"{asset.source}-{ident}-{title}{ext}"


def normalize_orientation(value: Any) -> str:
    text = str(value or "all").strip().lower()
    aliases = {"any": "all", "all": "all", "landscape": "landscape",
               "horizontal": "landscape", "portrait": "portrait",
               "vertical": "portrait", "square": "square", "squarish": "square"}
    return aliases.get(text, "all")


def matches_orientation(width: int, height: int, orientation: str) -> bool:
    wanted = normalize_orientation(orientation)
    if wanted == "all" or not width or not height:
        return True
    if wanted == "square":
        return abs(width - height) <= max(width, height) * 0.06
    if wanted == "landscape":
        return width > height * 1.02
    return height > width * 1.02


def license_ok(text, license_filter: str) -> bool:
    """Backward-compatible name used by the provider modules."""
    return matches_license(str(text or ""), license_filter)


def orientation_ok(width: int, height: int, orientation: str) -> bool:
    """Backward-compatible name used by the provider modules."""
    return matches_orientation(int(width or 0), int(height or 0), orientation)


def make_attribution(title, author, license_name, source_label, page_url="") -> str:
    parts = [strip_html(part) for part in (title, author, license_name, source_label)
             if part]
    text = " — ".join(part for part in parts if part)
    if page_url:
        text = f"{text} — {page_url}" if text else str(page_url)
    return text


def matches_license(text: str, license_filter: str) -> bool:
    wanted = str(license_filter or "all").strip().lower()
    if wanted in ("", "all"):
        return True
    value = str(text or "").lower()
    if not value:
        return wanted == "unknown"
    if wanted == "unknown":
        return False
    if wanted == "public_domain":
        return any(word in value for word in ("public domain", "pdm", "cc0", " pd", "pd-"))
    if wanted == "cc":
        return "cc" in value or "creative commons" in value
    if wanted == "commercial":
        return "nc" not in value and "noncommercial" not in value and "non-commercial" not in value
    return True


class ImageRepoProvider:
    """One searchable image source. Subclasses implement :meth:`search`."""

    name = "base"
    label = "Base"
    requires_key = False

    def __init__(self, settings: dict[str, Any] | None = None, timeout: float = 8.0):
        self.settings = dict(settings or {})
        self.timeout = float(timeout)
        self.cache_dir = Path(self.settings.get("cache_dir") or
                              (Path.home() / ".cache" / "frame-atelier" / "repos"))

    def available(self) -> bool:
        return True

    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all", license_filter: str = "all") -> RepoSearchResult:
        raise RepoError(f"{self.name} does not implement search()")

    def _dest(self, asset: RemoteAsset, dest_dir, filename: str | None) -> Path:
        directory = Path(dest_dir)
        directory.mkdir(parents=True, exist_ok=True)
        return directory / (filename or asset_filename(asset))

    def download(self, asset: RemoteAsset, dest_dir, filename: str | None = None) -> Path:
        url = asset.full_url or asset.thumb_url
        if not url:
            raise RepoError(f"{asset.source}: asset has no download URL")
        destination = self._dest(asset, dest_dir, filename)
        download_url(url, destination, timeout=max(self.timeout * 8, 45),
                     headers={"User-Agent": USER_AGENT})
        asset.local_path = str(destination)
        return destination

    def thumbnail(self, asset: RemoteAsset) -> Path | None:
        if asset.local_path and Path(asset.local_path).is_file():
            return Path(asset.local_path)
        url = asset.thumb_url or asset.full_url
        if not url:
            return None
        suffix = _url_suffix(url) or ".jpg"
        key = hashlib.sha1(url.encode("utf-8")).hexdigest()[:20]
        directory = self.cache_dir / "thumbs"
        target = directory / f"{key}{suffix}"
        if target.is_file() and target.stat().st_size:
            return target
        directory.mkdir(parents=True, exist_ok=True)
        _prune_cache(directory)
        try:
            return download_url(url, target, timeout=max(self.timeout * 4, 20),
                                headers={"User-Agent": USER_AGENT})
        except RepoError:
            return None

    def _result(self, query: str, page: int, per_page: int,
                assets: list[RemoteAsset], total: int | None = None,
                has_more: bool = False, errors: dict[str, str] | None = None
                ) -> RepoSearchResult:
        return RepoSearchResult(
            query=query, page=max(1, int(page)), per_page=max(1, int(per_page)),
            assets=assets, errors=errors or {}, total=total, has_more=has_more,
            sources=[self.name])

    def _page_result(self, query: str, page: int, per_page: int,
                     assets: list[RemoteAsset], total: int | None = None,
                     has_more: bool = False,
                     errors: dict[str, str] | None = None) -> RepoSearchResult:
        return self._result(query, page, per_page, assets, total, has_more, errors)
