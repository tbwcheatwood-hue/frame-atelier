"""Searchable local / network asset library with cached thumbnails."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from pathlib import Path

from PIL import Image, ImageOps

from fa.contracts import RemoteAsset

from .base import (
    ImageRepoProvider,
    RepoError,
    asset_filename,
    orientation_ok,
)

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"}
MAX_INDEX = 100_000


class LocalLibraryProvider(ImageRepoProvider):
    name = "local"
    label = "Local Library"
    requires_key = False

    def __init__(self, settings=None, timeout: float = 8.0):
        super().__init__(settings, timeout)
        self._index: list[RemoteAsset] | None = None
        self._signature: tuple | None = None

    @property
    def folders(self) -> list[Path]:
        raw = self.settings.get("local_folders") or []
        if isinstance(raw, (str, os.PathLike)):
            raw = [raw]
        return [Path(item).expanduser() for item in raw if str(item).strip()]

    def available(self) -> bool:
        return any(folder.is_dir() for folder in self.folders)

    def _folder_signature(self) -> tuple:
        signature = []
        for folder in self.folders:
            try:
                signature.append((str(folder), folder.stat().st_mtime_ns))
            except OSError:
                signature.append((str(folder), 0))
        return tuple(signature)

    def refresh_index(self) -> list[RemoteAsset]:
        assets: list[RemoteAsset] = []
        seen = set()
        for folder in self.folders:
            root = folder
            if not root.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [name for name in dirnames if not name.startswith(".")]
                for name in filenames:
                    if len(assets) >= MAX_INDEX:
                        break
                    if name.startswith("."):
                        continue
                    path = Path(dirpath) / name
                    if path.suffix.lower() not in IMAGE_SUFFIXES:
                        continue
                    key = str(path.resolve())
                    if key in seen:
                        continue
                    try:
                        with Image.open(path) as image:
                            width, height = image.size
                    except (OSError, ValueError):
                        continue
                    try:
                        relative = path.relative_to(root)
                    except ValueError:
                        relative = Path(path.name)
                    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
                    tags = [part for part in relative.parts[:-1]]
                    tags.append(path.stem)
                    assets.append(RemoteAsset(
                        id=f"local:{digest}",
                        source=self.name,
                        title=path.stem,
                        author=root.name,
                        license="Local / user-owned",
                        attribution=f"{path.stem} — Local / user-owned — {root}",
                        width=width,
                        height=height,
                        thumb_url=path.as_uri(),
                        full_url=path.as_uri(),
                        tags=tags,
                        page_url=path.as_uri(),
                        local_path=str(path),
                        extra={"relative": str(relative), "root": str(root),
                               "mtime_ns": path.stat().st_mtime_ns},
                    ))
                    seen.add(key)
        self._index = assets
        self._signature = self._folder_signature()
        return assets

    def _ensure_index(self) -> list[RemoteAsset]:
        signature = self._folder_signature()
        if self._index is None or self._signature != signature:
            return self.refresh_index()
        return self._index

    def index(self, refresh: bool = False) -> list[RemoteAsset]:
        return self.refresh_index() if refresh else self._ensure_index()

    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all",
               license_filter: str = "all"):
        query = str(query or "").strip()
        page = max(1, int(page))
        per_page = max(1, min(200, int(per_page)))
        tokens = [token.lower() for token in query.split() if token.strip()]
        matches = []
        for asset in self._ensure_index():
            if not orientation_ok(asset.width, asset.height, orientation):
                continue
            if not self._license_ok(asset.license, license_filter):
                continue
            haystack = " ".join([
                asset.extra.get("relative", ""), asset.title, asset.author,
                " ".join(asset.tags),
            ]).lower()
            if tokens and not all(token in haystack for token in tokens):
                continue
            matches.append(asset)
        start = (page - 1) * per_page
        page_assets = matches[start:start + per_page]
        return self._page_result(query, page, per_page, page_assets,
                                 len(matches), start + per_page < len(matches))

    @staticmethod
    def _license_ok(value, license_filter):
        from .base import license_ok
        return license_ok(value, license_filter)

    def download(self, asset, dest_dir, filename=None):
        source = Path(asset.local_path or asset.full_url)
        if asset.full_url.startswith("file://") and not asset.local_path:
            from urllib.parse import unquote, urlsplit
            source = Path(unquote(urlsplit(asset.full_url).path))
        if not source.is_file():
            raise RepoError(f"Local asset is missing: {source}")
        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / (filename or asset_filename(asset, source.suffix))
        if source.resolve() == target.resolve():
            asset.local_path = str(target)
            return target
        shutil.copy2(source, target)
        asset.local_path = str(target)
        return target

    def thumbnail(self, asset) -> Path | None:
        source = Path(asset.local_path or "")
        if not source.is_file():
            return None
        cache_dir = Path(self.settings.get("thumb_cache_dir") or
                         self.settings.get("cache_dir") or
                         Path(tempfile.gettempdir()) / "frame-atelier-local-thumbs")
        cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            mtime = source.stat().st_mtime_ns
        except OSError:
            mtime = 0
        key = hashlib.sha1(f"{source.resolve()}:{mtime}".encode("utf-8")).hexdigest()
        target = cache_dir / f"thumb-{key}.jpg"
        if target.is_file() and target.stat().st_size:
            return target
        try:
            with Image.open(source) as image:
                thumb = ImageOps.exif_transpose(image).convert("RGB")
                thumb.thumbnail((512, 512), Image.Resampling.LANCZOS)
                thumb.save(target, "JPEG", quality=86)
        except (OSError, ValueError):
            return None
        return target
