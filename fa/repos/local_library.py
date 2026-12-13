"""Searchable local / network asset library with cached thumbnails.

Very large folders are indexed in a daemon background thread.  A search waits
only for the first small batch, returns that partial result quickly, and fills
more results as the scan continues.  Image dimensions are read lazily for the
page that is actually returned, so walking a folder full of paths stays cheap.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import tempfile
import threading
import time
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
INDEX_BATCH = 256
DEFAULT_INDEX_BUDGET = 4.0
ORIENTATION_SCAN_LIMIT = 2000

log = logging.getLogger(__name__)


class LocalLibraryProvider(ImageRepoProvider):
    name = "local"
    label = "Local Library"
    requires_key = False

    def __init__(self, settings=None, timeout: float = 8.0):
        super().__init__(settings, timeout)
        try:
            configured = float(self.settings.get("local_index_budget", DEFAULT_INDEX_BUDGET))
        except (TypeError, ValueError):
            configured = DEFAULT_INDEX_BUDGET
        # The manager gives each repository 8 s by default.  Keep the local
        # first-search wait comfortably below that even if the folder is huge.
        self.index_budget = max(0.1, min(configured, max(0.1, self.timeout * 0.75)))
        self._index: list[RemoteAsset] = []
        self._signature: tuple | None = None
        self._lock = threading.RLock()
        self._index_thread: threading.Thread | None = None
        self._stop_index = threading.Event()
        self._index_done = threading.Event()
        self._indexing = False
        self._token = 0
        self._closed = False

    @property
    def folders(self) -> list[Path]:
        raw = self.settings.get("local_folders") or []
        if isinstance(raw, (str, os.PathLike)):
            raw = [raw]
        folders: list[Path] = []
        for item in raw:
            if not str(item).strip():
                continue
            try:
                path = Path(item).expanduser()
                if not path.is_absolute():
                    path = Path.cwd() / path
                folders.append(path.resolve())
            except (OSError, RuntimeError, ValueError):
                continue
        return folders

    def available(self) -> bool:
        return any(folder.is_dir() for folder in self.folders)

    @property
    def indexing(self) -> bool:
        with self._lock:
            return self._indexing

    def _folder_signature(self) -> tuple:
        signature = []
        for folder in self.folders:
            try:
                signature.append((str(folder), folder.stat().st_mtime_ns))
            except OSError:
                signature.append((str(folder), 0))
        return tuple(signature)

    # -- background indexer ---------------------------------------------
    def _start_index(self, signature: tuple) -> None:
        with self._lock:
            if self._closed:
                return
            self._token += 1
            token = self._token
            previous = self._stop_index
            previous.set()
            self._stop_index = threading.Event()
            stop = self._stop_index
            self._index = []
            self._signature = signature
            self._indexing = True
            self._index_done.clear()
            thread = threading.Thread(
                target=self._index_worker,
                args=(token, signature, stop),
                name=f"fa-local-index-{token}",
                daemon=True,
            )
            self._index_thread = thread
            thread.start()

    def _publish(self, token: int, assets: list[RemoteAsset]) -> None:
        with self._lock:
            if token == self._token:
                self._index = list(assets)

    def _finish(self, token: int, signature: tuple,
                assets: list[RemoteAsset]) -> None:
        with self._lock:
            if token == self._token:
                self._index = list(assets)
                self._signature = signature
                self._indexing = False
                self._index_done.set()

    def _index_worker(self, token: int, signature: tuple,
                      stop: threading.Event) -> None:
        assets: list[RemoteAsset] = []
        seen: set[str] = set()
        last_publish = time.monotonic()
        try:
            for root in self.folders:
                if stop.is_set() or len(assets) >= MAX_INDEX:
                    break
                if not root.is_dir():
                    continue
                for dirpath, dirnames, filenames in os.walk(root):
                    if stop.is_set() or len(assets) >= MAX_INDEX:
                        break
                    dirnames[:] = [name for name in dirnames if not name.startswith(".")]
                    for name in filenames:
                        if stop.is_set() or len(assets) >= MAX_INDEX:
                            break
                        if name.startswith("."):
                            continue
                        path = Path(dirpath) / name
                        if path.suffix.lower() not in IMAGE_SUFFIXES:
                            continue
                        try:
                            key = str(path.resolve())
                        except OSError:
                            key = str(path.absolute())
                        if key in seen:
                            continue
                        seen.add(key)
                        asset = self._asset_from_path(path, root, key)
                        if asset is None:
                            continue
                        assets.append(asset)
                        now = time.monotonic()
                        if (len(assets) <= 8 or len(assets) % INDEX_BATCH == 0
                                or now - last_publish >= 0.25):
                            self._publish(token, assets)
                            last_publish = now
        except OSError as exc:
            # A folder may vanish or be unreadable mid-scan; keep the partial index.
            log.debug("Local library scan stopped early: %s", exc)
        finally:
            self._finish(token, signature, assets)

    def _asset_from_path(self, path: Path, root: Path, key: str) -> RemoteAsset | None:
        try:
            relative = path.relative_to(root)
        except ValueError:
            relative = Path(path.name)
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            return None
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
        tags = [part for part in relative.parts[:-1]]
        tags.append(path.stem)
        try:
            uri = path.resolve().as_uri()
        except (OSError, ValueError):
            uri = str(path)
        return RemoteAsset(
            id=f"local:{digest}",
            source=self.name,
            title=path.stem,
            author=root.name,
            license="Local / user-owned",
            attribution=f"{path.stem} — Local / user-owned — {root}",
            width=0,
            height=0,
            thumb_url=uri,
            full_url=uri,
            tags=tags,
            page_url=uri,
            local_path=str(path),
            extra={"relative": str(relative), "root": str(root), "mtime_ns": mtime},
        )

    def _ensure_index(self) -> list[RemoteAsset]:
        signature = self._folder_signature()
        with self._lock:
            if self._closed:
                return []
            if self._indexing and self._signature == signature:
                done = self._index_done
            elif self._index and self._signature == signature:
                return list(self._index)
            else:
                self._start_index(signature)
                done = self._index_done
        done.wait(self.index_budget)
        with self._lock:
            return list(self._index)

    def _dimensions(self, asset: RemoteAsset) -> bool:
        if asset.width and asset.height:
            return True
        if asset.extra.get("_dim_failed"):
            return False
        path = Path(asset.local_path or "")
        try:
            with Image.open(path) as image:
                asset.width, asset.height = image.size
                return True
        except (OSError, ValueError, Image.DecompressionBombError):
            asset.extra["_dim_failed"] = True
            return False

    def refresh_index(self) -> list[RemoteAsset]:
        signature = self._folder_signature()
        with self._lock:
            if self._closed:
                return []
            self._start_index(signature)
            done = self._index_done
        done.wait(self.index_budget)
        with self._lock:
            return list(self._index)

    def index(self, refresh: bool = False) -> list[RemoteAsset]:
        return self.refresh_index() if refresh else self._ensure_index()

    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all",
               license_filter: str = "all"):
        query = str(query or "").strip()
        page = max(1, int(page))
        per_page = max(1, min(200, int(per_page)))
        tokens = [token.lower() for token in query.split() if token.strip()]
        assets = self._ensure_index()
        matches = []
        start = (page - 1) * per_page
        wanted = start + per_page + 1
        orientation_reads = 0
        truncated = False
        for asset in assets:
            if not self._license_ok(asset.license, license_filter):
                continue
            haystack = " ".join([
                asset.extra.get("relative", ""), asset.title, asset.author,
                " ".join(asset.tags),
            ]).lower()
            if tokens and not all(token in haystack for token in tokens):
                continue
            if orientation != "all":
                if orientation_reads >= ORIENTATION_SCAN_LIMIT:
                    truncated = True
                    break
                orientation_reads += 1
                if not self._dimensions(asset):
                    continue
                if not orientation_ok(asset.width, asset.height, orientation):
                    continue
            matches.append(asset)
            if orientation != "all" and len(matches) >= wanted:
                break
        page_assets = matches[start:start + per_page]
        # Read only the dimensions needed by this page; page-only reads keep a
        # first search over a huge folder fast.
        for asset in page_assets:
            self._dimensions(asset)
        with self._lock:
            pending = self._indexing
        has_more = pending or truncated or start + per_page < len(matches)
        return self._page_result(query, page, per_page, page_assets,
                                 len(matches), has_more)

    @staticmethod
    def _license_ok(value, license_filter):
        from .base import license_ok
        return license_ok(value, license_filter)

    def download(self, asset, dest_dir, filename=None):
        full_url = str(asset.full_url or "")
        source = Path(asset.local_path or full_url)
        if full_url.startswith("file://") and not asset.local_path:
            from urllib.parse import unquote, urlsplit
            source = Path(unquote(urlsplit(full_url).path))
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
        except (OSError, ValueError, Image.DecompressionBombError):
            return None
        return target

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._stop_index.set()
            self._indexing = False
            self._index_done.set()
            thread = self._index_thread
        if thread is not None and thread.is_alive():
            thread.join(0.2)
