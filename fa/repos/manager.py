"""Federated multi-repository search with isolation, dedupe and download."""

from __future__ import annotations

import concurrent.futures
import hashlib
import shutil
import tempfile
import threading
import time
from pathlib import Path

from fa.contracts import REPO_LABELS, RemoteAsset, RepoSearchResult

from .base import (
    USER_AGENT,
    ImageRepoProvider,
    RepoError,
    _prune_cache,
    asset_filename,
    detect_suffix,
    download_url,
    make_attribution,
)
from .internet_archive import InternetArchiveProvider
from .local_library import LocalLibraryProvider
from .loc import LibraryOfCongressProvider
from .met import MetProvider
from .nasa import NasaProvider
from .openverse import OpenverseProvider
from .pixabay import PixabayProvider
from .pexels import PexelsProvider
from .smithsonian import SmithsonianProvider
from .unsplash import UnsplashProvider
from .wikimedia import WikimediaProvider

CIRCUIT_THRESHOLD = 2
CIRCUIT_COOLDOWN = 60.0
MAX_THUMB_FILES = 4000
MAX_THUMB_BYTES = 512 * 1024 * 1024


class RepoManager:
    """Run enabled repositories concurrently and merge their results."""

    def __init__(self, settings=None, providers=None, cache_dir=None,
                 timeout: float = 8.0, max_workers: int | None = None,
                 clock=time.monotonic):
        self.settings = dict(settings or {})
        self.timeout = max(0.05, float(timeout or 8.0))
        self.clock = clock
        self.max_workers = max_workers
        self.cache_dir = Path(cache_dir or self.settings.get("thumb_cache_dir") or
                              Path(tempfile.gettempdir()) / "frame-atelier-repo-cache")
        self._lock = threading.Lock()
        self._breakers: dict[str, dict] = {}
        if providers is not None:
            self._providers = list(providers)
        else:
            self._providers = self._build_providers()

    def _build_providers(self) -> list[ImageRepoProvider]:
        settings = self.settings
        candidates = [
            WikimediaProvider(settings, timeout=self.timeout),
            OpenverseProvider(settings, timeout=self.timeout),
            NasaProvider(settings, timeout=self.timeout),
            LibraryOfCongressProvider(settings, timeout=self.timeout),
            MetProvider(settings, timeout=self.timeout),
            InternetArchiveProvider(settings, timeout=self.timeout),
            SmithsonianProvider(settings, timeout=self.timeout),
            LocalLibraryProvider(settings, timeout=self.timeout),
            UnsplashProvider(settings, timeout=self.timeout),
            PexelsProvider(settings, timeout=self.timeout),
            PixabayProvider(settings, timeout=self.timeout),
        ]
        return [provider for provider in candidates if provider.available()]

    @property
    def providers(self) -> list[ImageRepoProvider]:
        return list(self._providers)

    def provider_names(self) -> list[str]:
        return [provider.name for provider in self._providers]

    def provider(self, name: str) -> ImageRepoProvider | None:
        return next((provider for provider in self._providers
                     if provider.name == name), None)

    def reconfigure(self, settings) -> None:
        previous = self._providers
        self.settings = dict(settings or {})
        self._providers = self._build_providers()
        for provider in previous:
            close = getattr(provider, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        with self._lock:
            self._breakers.clear()

    # -- circuit breakers -------------------------------------------------
    def _breaker_open(self, name: str) -> bool:
        with self._lock:
            breaker = self._breakers.get(name)
            if not breaker:
                return False
            until = float(breaker.get("until", 0) or 0)
            if not until:
                return False
            if until <= self.clock():
                breaker["failures"] = 0
                breaker["until"] = 0
                return False
            return True

    def _record_success(self, name: str) -> None:
        with self._lock:
            self._breakers[name] = {"failures": 0, "until": 0}

    def _record_failure(self, name: str) -> None:
        with self._lock:
            breaker = self._breakers.setdefault(name, {"failures": 0, "until": 0})
            breaker["failures"] = int(breaker.get("failures", 0)) + 1
            if breaker["failures"] >= CIRCUIT_THRESHOLD:
                breaker["until"] = self.clock() + CIRCUIT_COOLDOWN

    def breaker_state(self, name: str | None = None) -> dict:
        with self._lock:
            if name is None:
                return {key: dict(value) for key, value in self._breakers.items()}
            return dict(self._breakers.get(name) or {"failures": 0, "until": 0})

    # -- search -----------------------------------------------------------
    def _search_one(self, provider: ImageRepoProvider, query: str, page: int,
                    per_page: int, orientation: str, license_filter: str):
        try:
            result = provider.search(query, page=page, per_page=per_page,
                                     orientation=orientation,
                                     license_filter=license_filter)
        except Exception:
            self._record_failure(provider.name)
            raise
        self._record_success(provider.name)
        return result

    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all", license_filter: str = "all",
               sources=None) -> RepoSearchResult:
        query = str(query or "").strip()
        page = max(1, int(page))
        per_page = max(1, min(100, int(per_page)))
        wanted = None
        if sources:
            wanted = {sources} if isinstance(sources, str) else set(sources)
        selected = [provider for provider in self._providers
                    if provider.available()
                    and (wanted is None or provider.name in wanted)
                    and not self._breaker_open(provider.name)]
        result = RepoSearchResult(query=query, page=page, per_page=per_page,
                                  sources=[provider.name for provider in selected])
        if not query or not selected:
            return result
        workers = self.max_workers or max(1, min(8, len(selected)))
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
        futures = {
            executor.submit(self._search_one, provider, query, page, per_page,
                            orientation, license_filter): provider
            for provider in selected
        }
        try:
            done, pending = concurrent.futures.wait(futures, timeout=self.timeout)
            for future in done:
                provider = futures[future]
                try:
                    partial = future.result()
                except Exception as exc:
                    result.errors[provider.name] = str(exc) or type(exc).__name__
                    continue
                if partial.errors:
                    result.errors.update(partial.errors)
                result.assets.extend(partial.assets)
                if partial.has_more:
                    result.has_more = True
                if partial.total is not None:
                    result.total = (result.total or 0) + partial.total
            for future in pending:
                provider = futures[future]
                future.cancel()
                result.errors[provider.name] = "timed out"
                self._record_failure(provider.name)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
        order = {name: index for index, name in enumerate(result.sources)}
        result.assets.sort(key=lambda asset: order.get(asset.source, len(order)))
        result.assets = self._dedupe(result.assets)
        return result

    @staticmethod
    def _dedupe(assets: list[RemoteAsset]) -> list[RemoteAsset]:
        seen_urls = set()
        seen_names = set()
        unique = []
        for asset in assets:
            url = (asset.full_url or asset.thumb_url or "").split("?")[0].strip().lower()
            name_key = (asset.title.strip().lower(), int(asset.width or 0),
                        int(asset.height or 0))
            if url and url in seen_urls:
                continue
            if asset.title.strip() and name_key in seen_names:
                continue
            if url:
                seen_urls.add(url)
            if asset.title.strip():
                seen_names.add(name_key)
            unique.append(asset)
        return unique

    # -- download and metadata -------------------------------------------
    def download(self, asset: RemoteAsset, dest_dir, filename: str | None = None) -> Path:
        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / (filename or asset_filename(asset))
        provider = self.provider(asset.source)
        if provider is not None:
            try:
                target = provider.download(asset, dest, target.name)
                asset.local_path = str(target)
                return Path(target)
            except Exception:
                if not (asset.local_path and Path(asset.local_path).is_file()):
                    raise
        if asset.local_path and Path(asset.local_path).is_file():
            source = Path(asset.local_path)
            if source.resolve() != target.resolve():
                shutil.copy2(source, target)
        elif asset.full_url or asset.thumb_url:
            download_url(asset.full_url or asset.thumb_url, target,
                         timeout=max(self.timeout * 4, 30),
                         headers={"User-Agent": USER_AGENT})
        else:
            raise RepoError("Asset has no local file or download URL")
        asset.local_path = str(target)
        return target

    def download_to_project(self, asset: RemoteAsset, project_dir,
                            subdir: str = "assets/imported") -> Path:
        return self.download(asset, Path(project_dir) / subdir)

    # -- importers --------------------------------------------------------
    def _import_provider(self, kind: str):
        if kind == "github":
            from .github_repo import GitHubRepoProvider
            return GitHubRepoProvider(self.settings, timeout=self.timeout)
        from .direct_url import DirectUrlProvider
        return DirectUrlProvider(self.settings, timeout=self.timeout)

    def _guard_import(self, kind: str) -> None:
        if self._breaker_open(kind):
            raise RepoError(
                f"{kind} import is cooling down after repeated failures; try again shortly.")

    def github_assets(self, spec: str, page: int = 1,
                      per_page: int = 60) -> RepoSearchResult:
        """List image files in a GitHub repository tree."""
        self._guard_import("github")
        provider = self._import_provider("github")
        try:
            result = provider.search(spec, page=page, per_page=max(1, int(per_page)))
        except Exception:
            self._record_failure("github")
            raise
        self._record_success("github")
        return result

    def import_url(self, url: str, dest_dir) -> tuple[RemoteAsset, Path]:
        """Validate and download one direct image URL."""
        self._guard_import("url")
        provider = self._import_provider("url")
        try:
            asset = provider.inspect(url)
            path = provider.download(asset, Path(dest_dir))
        except Exception:
            self._record_failure("url")
            raise
        self._record_success("url")
        return asset, Path(path)

    def attribution(self, asset: RemoteAsset) -> str:
        if asset.attribution:
            return asset.attribution
        return make_attribution(asset.title, asset.author, asset.license,
                                REPO_LABELS.get(asset.source, asset.source),
                                asset.page_url)

    def asset_metadata(self, asset: RemoteAsset, local_path=None) -> dict:
        return {
            "source": asset.source,
            "source_id": asset.id,
            "title": asset.title,
            "author": asset.author,
            "license": asset.license,
            "attribution": self.attribution(asset),
            "page_url": asset.page_url,
            "remote_url": asset.full_url,
            "local_path": str(local_path or asset.local_path or ""),
            "width": asset.width,
            "height": asset.height,
            "tags": list(asset.tags),
        }

    def thumbnail_path(self, asset: RemoteAsset) -> Path | None:
        provider = self.provider(asset.source)
        if provider is not None:
            try:
                local = provider.thumbnail(asset)
            except Exception:
                local = None
            if local:
                return Path(local)
        url = asset.thumb_url or asset.full_url
        if not url or not url.startswith(("http://", "https://")):
            return None
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        _prune_cache(self.cache_dir)
        suffix = detect_suffix(url, ".jpg")
        key = hashlib.sha1(url.split("?")[0].encode("utf-8")).hexdigest()
        target = self.cache_dir / f"thumb-{key}{suffix}"
        if target.is_file() and target.stat().st_size:
            return target
        try:
            download_url(url, target, timeout=max(self.timeout * 2, 10),
                         headers={"User-Agent": USER_AGENT})
        except RepoError:
            return None
        return target

    def close(self) -> None:
        with self._lock:
            self._breakers.clear()
        for provider in self._providers:
            close = getattr(provider, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
