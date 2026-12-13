"""Pluggable multi-repository stock and public-domain image hub."""

from fa.contracts import REPO_LABELS, REPO_SOURCES, RemoteAsset, RepoSearchResult

from .base import (
    IMAGE_SUFFIXES,
    ImageRepoProvider,
    RepoError,
    asset_filename,
    detect_suffix,
    download_url,
    http_bytes,
    http_json,
    license_ok,
    make_attribution,
    matches_license,
    matches_orientation,
    normalize_orientation,
    orientation_ok,
    safe_filename,
    strip_html,
)
from .local_library import LocalLibraryProvider
from .manager import RepoManager
from .nasa import NasaProvider
from .openverse import OpenverseProvider
from .pixabay import PixabayProvider
from .pexels import PexelsProvider
from .unsplash import UnsplashProvider
from .wikimedia import WikimediaProvider

PROVIDER_CLASSES = (
    WikimediaProvider,
    OpenverseProvider,
    NasaProvider,
    LocalLibraryProvider,
    UnsplashProvider,
    PexelsProvider,
    PixabayProvider,
)

__all__ = [
    "IMAGE_SUFFIXES",
    "ImageRepoProvider",
    "LocalLibraryProvider",
    "NasaProvider",
    "OpenverseProvider",
    "PexelsProvider",
    "PixabayProvider",
    "PROVIDER_CLASSES",
    "REPO_LABELS",
    "REPO_SOURCES",
    "RemoteAsset",
    "RepoError",
    "RepoManager",
    "RepoSearchResult",
    "UnsplashProvider",
    "WikimediaProvider",
    "asset_filename",
    "detect_suffix",
    "download_url",
    "http_bytes",
    "http_json",
    "license_ok",
    "make_attribution",
    "matches_license",
    "matches_orientation",
    "normalize_orientation",
    "orientation_ok",
    "safe_filename",
    "strip_html",
]
