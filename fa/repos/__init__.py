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
from .direct_url import DirectUrlProvider
from .github_repo import GitHubRepoProvider
from .internet_archive import InternetArchiveProvider
from .local_library import LocalLibraryProvider
from .loc import LibraryOfCongressProvider
from .manager import RepoManager
from .met import MetProvider
from .nasa import NasaProvider
from .openverse import OpenverseProvider
from .pixabay import PixabayProvider
from .pexels import PexelsProvider
from .smithsonian import SmithsonianProvider
from .unsplash import UnsplashProvider
from .wikimedia import WikimediaProvider

PROVIDER_CLASSES = (
    WikimediaProvider,
    OpenverseProvider,
    NasaProvider,
    LibraryOfCongressProvider,
    MetProvider,
    InternetArchiveProvider,
    SmithsonianProvider,
    LocalLibraryProvider,
    GitHubRepoProvider,
    DirectUrlProvider,
    UnsplashProvider,
    PexelsProvider,
    PixabayProvider,
)

__all__ = [
    "DirectUrlProvider",
    "GitHubRepoProvider",
    "IMAGE_SUFFIXES",
    "ImageRepoProvider",
    "InternetArchiveProvider",
    "LibraryOfCongressProvider",
    "LocalLibraryProvider",
    "MetProvider",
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
