"""Multi-repository image hub tests. No network is used."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from fa.contracts import RemoteAsset, RepoSearchResult
from fa.repos.base import ImageRepoProvider, RepoError, _prune_cache
from fa.repos.direct_url import DirectUrlProvider, fetch_image
from fa.repos.github_repo import GitHubRepoProvider
from fa.repos.internet_archive import InternetArchiveProvider
from fa.repos.local_library import LocalLibraryProvider
from fa.repos.loc import LibraryOfCongressProvider
from fa.repos.manager import RepoManager
from fa.repos.met import MetProvider
from fa.repos.nasa import NasaProvider
from fa.repos.openverse import OpenverseProvider
from fa.repos.pexels import PexelsProvider
from fa.repos.pixabay import PixabayProvider
from fa.repos.smithsonian import SmithsonianProvider
from fa.repos.unsplash import UnsplashProvider
from fa.repos.wikimedia import WikimediaProvider


def fake_http(payload, status=200, calls=None):
    def request(url, data=None, headers=None, timeout=10, method=None):
        if calls is not None:
            calls.append((url, data, headers, timeout, method))
        return status, payload, b""
    return request


class ProviderParsingTests(unittest.TestCase):
    def test_wikimedia_parses_license_author_and_filters(self):
        payload = {"query": {"pages": {"1": {
            "pageid": 12, "title": "File:Storm.jpg",
            "imageinfo": [{
                "width": 800, "height": 600,
                "url": "https://upload/storm.jpg",
                "thumburl": "https://upload/storm_t.jpg",
                "descriptionurl": "https://commons/File:Storm.jpg",
                "extmetadata": {
                    "LicenseShortName": {"value": "CC BY-SA 4.0"},
                    "Artist": {"value": "<b>Ann</b>"},
                    "ImageDescription": {"value": "Storm"}}}]}}}}
        with patch("fa.repos.wikimedia.http_json", side_effect=fake_http(payload)):
            result = WikimediaProvider(timeout=2).search(
                "storm", orientation="landscape", license_filter="cc")
        self.assertEqual(len(result.assets), 1)
        asset = result.assets[0]
        self.assertEqual((asset.source, asset.author, asset.license),
                         ("wikimedia", "Ann", "CC BY-SA 4.0"))
        self.assertEqual(asset.full_url, "https://upload/storm.jpg")
        self.assertEqual(asset.thumb_url, "https://upload/storm_t.jpg")

    def test_openverse_rate_limit_and_parse(self):
        payload = {"result_count": 1, "page_count": 1, "results": [{
            "id": "ov1", "title": "Neon", "creator": "Lee",
            "license": "by", "license_version": "4.0", "width": 640,
            "height": 480, "thumbnail": "https://thumb/neon.jpg",
            "url": "https://full/neon.jpg", "foreign_landing_url": "https://page/neon",
            "tags": [{"name": "neon"}]}]}
        with patch("fa.repos.openverse.http_json", side_effect=fake_http(payload)):
            result = OpenverseProvider(timeout=2).search("neon")
        self.assertEqual(result.assets[0].author, "Lee")
        self.assertEqual(result.assets[0].license, "CC BY 4.0")
        with patch("fa.repos.openverse.http_json", return_value=(429, None, b"")):
            with self.assertRaises(RepoError):
                OpenverseProvider(timeout=2).search("neon")

    def test_nasa_parse_and_collection_download(self):
        payload = {"collection": {"metadata": {"total_hits": 1}, "items": [{
            "href": "https://images/assets/space.json",
            "data": [{"nasa_id": "space-1", "title": "Space",
                      "description": "Stars", "photographer": "NASA"}],
            "links": [{"href": "https://images/space.jpg"}]}]}}
        with patch("fa.repos.nasa.http_json", side_effect=fake_http(payload)):
            result = NasaProvider(timeout=2).search("space")
        asset = result.assets[0]
        self.assertEqual((asset.source, asset.license), ("nasa", "Public Domain (NASA)"))
        self.assertEqual(asset.thumb_url, "https://images/space.jpg")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "space.jpg"
            collection = {"collection": {"items": [
                {"href": "https://images/space-1.jpg"}]}}

            def asset_json(url, data=None, headers=None, timeout=10, method=None):
                return 200, collection, b""

            def fake_download(url, dest, timeout=60, headers=None):
                Path(dest).write_bytes(b"jpeg")
                return Path(dest)

            with patch("fa.repos.nasa.http_json", side_effect=asset_json), \
                    patch("fa.repos.nasa.download_url", side_effect=fake_download):
                path = NasaProvider(timeout=2).download(asset, directory)
            self.assertTrue(Path(path).is_file())

    def test_loc_parses_public_domain_photo(self):
        payload = {"pagination": {"of": 1}, "results": [{
            "id": "loc-1", "title": "<b>Harbour</b>", "contributor": ["Ann"],
            "image_url": ["https://tile/loc.jpg"],
            "thumbnail": {"image_url": "https://tile/loc_t.jpg"},
            "rights": ["Public domain"], "width": 800, "height": 600,
            "item": {"link": "https://www.loc.gov/item/loc-1/"},
            "subject": ["harbour"]}]}
        with patch("fa.repos.loc.http_json", side_effect=fake_http(payload)):
            result = LibraryOfCongressProvider(timeout=2).search("harbour")
        asset = result.assets[0]
        self.assertEqual((asset.source, asset.author, asset.title),
                         ("loc", "Ann", "Harbour"))
        self.assertIn("Public Domain", asset.license)
        self.assertEqual(asset.full_url, "https://tile/loc.jpg")
        self.assertEqual(asset.thumb_url, "https://tile/loc_t.jpg")
        self.assertEqual(result.total, 1)

    def test_met_skips_non_public_domain_and_missing_objects(self):
        search = {"objectIDs": [1, 2, 3]}
        first = {"isPublicDomain": True, "primaryImage": "https://met/one.jpg",
                 "primaryImageSmall": "https://met/one_t.jpg", "title": "Ship",
                 "artistDisplayName": "Ann", "objectURL": "https://met/1",
                 "primaryImageWidth": 900, "primaryImageHeight": 600,
                 "tags": [{"term": "sea"}]}
        second = {"isPublicDomain": False, "primaryImage": "https://met/two.jpg"}

        def met_http(url, data=None, headers=None, timeout=10, method=None):
            if "search" in url:
                return 200, search, b""
            if url.endswith("/objects/1"):
                return 200, first, b""
            if url.endswith("/objects/2"):
                return 200, second, b""
            return 500, None, b""

        with patch("fa.repos.met.http_json", side_effect=met_http):
            result = MetProvider(timeout=2).search("ship")
        self.assertEqual(len(result.assets), 1)
        asset = result.assets[0]
        self.assertEqual((asset.source, asset.author, asset.license),
                         ("met", "Ann", "Public Domain (The Met)"))
        self.assertEqual(asset.full_url, "https://met/one.jpg")
        self.assertEqual(result.total, 3)

    def test_internet_archive_filters_mediatype_and_maps_item_image(self):
        payload = {"response": {"numFound": 1, "docs": [{
            "identifier": "storm_1", "title": ["Storm at sea"],
            "creator": ["Ann"], "rights": "Public domain",
            "width": 800, "height": 600}]}}
        with patch("fa.repos.internet_archive.http_json", side_effect=fake_http(payload)):
            result = InternetArchiveProvider(timeout=2).search("storm")
        asset = result.assets[0]
        self.assertEqual(asset.source, "archive")
        self.assertEqual(asset.full_url, "https://archive.org/services/img/storm_1")
        self.assertEqual(asset.page_url, "https://archive.org/details/storm_1")

    def test_smithsonian_needs_key_and_parses_media(self):
        self.assertFalse(SmithsonianProvider({"smithsonian_key": ""}).available())
        payload = {"response": {"rowCount": 1, "rows": [{
            "id": "si-1", "title": "Lighthouse",
            "content": {
                "descriptiveNonRecessedText": {
                    "title": {"content": "Lighthouse"},
                    "guid": "https://www.si.edu/object/si-1"},
                "online_media": {"media": [{
                    "content": "https://ids/si.jpg",
                    "thumbnail": "https://ids/si_t.jpg"}]},
                "freetext": {"name": [{"label": "Creator", "content": "Ann"},
                                      {"label": "Topic", "content": "sea"}]}}}]}}
        with patch("fa.repos.smithsonian.http_json", side_effect=fake_http(payload)):
            result = SmithsonianProvider({"smithsonian_key": "k"}, timeout=2).search("ship")
        asset = result.assets[0]
        self.assertEqual((asset.source, asset.author, asset.full_url),
                         ("smithsonian", "Ann", "https://ids/si.jpg"))
        self.assertEqual(asset.license, "CC0 (Smithsonian Open Access)")

    def test_optional_key_providers_parse_and_availability(self):
        unsplash = {"total": 1, "total_pages": 1, "results": [{
            "id": "u1", "alt_description": "Rain", "width": 800, "height": 600,
            "user": {"name": "Mia"}, "urls": {"small": "https://thumb/rain",
                                              "full": "https://full/rain"},
            "links": {"html": "https://page/rain"}, "tags": [{"title": "rain"}]}]}
        pexels = {"total_results": 1, "next_page": "", "photos": [{
            "id": 2, "alt": "Street", "photographer": "Jo", "width": 700,
            "height": 900, "src": {"medium": "https://thumb/street",
                                   "original": "https://full/street"},
            "url": "https://page/street"}]}
        pixabay = {"totalHits": 1, "hits": [{
            "id": 3, "tags": "storm, rain", "user": "Kai", "imageWidth": 600,
            "imageHeight": 600, "webformatURL": "https://thumb/storm",
            "largeImageURL": "https://full/storm", "pageURL": "https://page/storm"}]}
        with patch("fa.repos.unsplash.http_json", side_effect=fake_http(unsplash)):
            result = UnsplashProvider({"unsplash_key": "k"}).search("rain")
        self.assertEqual((result.assets[0].author, result.assets[0].source), ("Mia", "unsplash"))
        with patch("fa.repos.pexels.http_json", side_effect=fake_http(pexels)):
            result = PexelsProvider({"pexels_key": "k"}).search("street")
        self.assertEqual(result.assets[0].author, "Jo")
        with patch("fa.repos.pixabay.http_json", side_effect=fake_http(pixabay)):
            result = PixabayProvider({"pixabay_key": "k"}).search("storm")
        self.assertEqual(result.assets[0].license, "Pixabay Content License")
        self.assertFalse(UnsplashProvider({}).available())
        self.assertFalse(PexelsProvider({}).available())
        self.assertFalse(PixabayProvider({}).available())


class LocalLibraryTests(unittest.TestCase):
    def test_first_search_does_not_wait_for_a_slow_large_index(self):
        class SlowIndexProvider(LocalLibraryProvider):
            def _index_worker(self, token, signature, stop):
                self._publish(token, [])
                stop.wait(2.0)
                self._finish(token, signature, [])

        with tempfile.TemporaryDirectory() as directory:
            provider = SlowIndexProvider({
                "local_folders": [directory],
                "local_index_budget": 0.05,
            })
            started = time.monotonic()
            result = provider.search("anything")
            elapsed = time.monotonic() - started
            provider.close()
        self.assertLess(elapsed, 1.0)
        self.assertTrue(result.has_more)

    def test_recursive_index_search_thumbnail_and_download(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "library"
            nested = root / "storm" / "city"
            nested.mkdir(parents=True)
            Image.new("RGB", (800, 600), (10, 20, 30)).save(nested / "platform.jpg")
            Image.new("RGB", (600, 900), (30, 20, 10)).save(root / "signal.png")
            provider = LocalLibraryProvider({
                "local_folders": [str(root)],
                "thumb_cache_dir": str(Path(directory) / "thumbs")})
            self.assertTrue(provider.available())
            landscape = provider.search("platform", orientation="landscape")
            self.assertEqual(len(landscape.assets), 1)
            self.assertEqual(landscape.assets[0].width, 800)
            self.assertEqual(landscape.assets[0].source, "local")
            portrait = provider.search("", orientation="portrait")
            self.assertEqual(len(portrait.assets), 1)
            self.assertEqual(portrait.assets[0].height, 900)
            asset = landscape.assets[0]
            thumb = provider.thumbnail(asset)
            self.assertIsNotNone(thumb)
            self.assertTrue(Path(thumb).is_file())
            target = provider.download(asset, Path(directory) / "out")
            self.assertTrue(Path(target).is_file())
            self.assertEqual(Path(target).read_bytes(), Path(asset.local_path).read_bytes())


class CacheAndIsolationTests(unittest.TestCase):
    def test_thumbnail_cache_is_pruned_to_a_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for index in range(6):
                target = root / f"thumb-{index}.png"
                target.write_bytes(b"x" * (index + 1))
                time.sleep(0.002)
            _prune_cache(root, max_files=2, max_bytes=1024 * 1024)
            remaining = sorted(path.name for path in root.iterdir())
            self.assertEqual(len(remaining), 2)
            self.assertIn("thumb-5.png", remaining)

    def test_rate_limited_provider_does_not_stall_federation(self):
        started = time.monotonic()
        manager = RepoManager(providers=[
            FakeProvider("limited", error="rate limited"),
            FakeProvider("good", [asset("g1", "good", "Harbour", "https://x/g.jpg")]),
        ], timeout=.5)
        result = manager.search("harbour")
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.0)
        self.assertIn("rate limited", result.errors["limited"])
        self.assertEqual([item.source for item in result.assets], ["good"])
        manager.search("harbour")
        self.assertGreaterEqual(manager.breaker_state("limited")["failures"], 2)


class GitHubAndUrlTests(unittest.TestCase):
    def test_github_tree_filters_non_images_and_maps_raw_urls(self):
        tree = {"tree": [
            {"type": "blob", "path": "art/harbour.png"},
            {"type": "blob", "path": "README.md"},
            {"type": "tree", "path": "art"},
            {"type": "blob", "path": "photos/street.jpg"},
            {"type": "blob", "path": "notes/readme.txt"},
            {"type": "blob", "path": "art/more/sea.webp"}]}
        calls = []

        def gh_http(url, data=None, headers=None, timeout=10, method=None):
            calls.append((url, headers))
            return 200, tree, b""

        with patch("fa.repos.github_repo.http_json", side_effect=gh_http):
            result = GitHubRepoProvider(timeout=2).search("owner/repo@main#art")
        self.assertEqual(len(result.assets), 2)
        titles = sorted(asset.title for asset in result.assets)
        self.assertEqual(titles, ["harbour", "sea"])
        asset = result.assets[0]
        self.assertEqual(asset.source, "github")
        self.assertEqual(
            asset.full_url,
            "https://raw.githubusercontent.com/owner/repo/main/" + asset.extra["path"])
        self.assertIn("/blob/main/", asset.page_url)
        self.assertTrue(calls[0][0].endswith("/git/trees/main?recursive=1"))

    def test_github_token_header_and_url_spec(self):
        tree = {"tree": [{"type": "blob", "path": "images/one.jpg"},
                          {"type": "blob", "path": "other/two.png"}]}
        calls = []

        def gh_http(url, data=None, headers=None, timeout=10, method=None):
            calls.append(headers or {})
            return 200, tree, b""

        provider = GitHubRepoProvider({"github_token": "tok"}, timeout=2)
        with patch("fa.repos.github_repo.http_json", side_effect=gh_http):
            result = provider.search("https://github.com/owner/repo/tree/dev/images")
        self.assertEqual(len(result.assets), 1)
        self.assertEqual(calls[0].get("Authorization"), "Bearer tok")
        self.assertIn("/dev/images/one.jpg", result.assets[0].full_url)
        with self.assertRaises(RepoError):
            provider.search("not-a-repo")

    def test_direct_url_inspects_and_downloads_sanitized_name(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "source.png"
            Image.new("RGB", (64, 48), (5, 10, 15)).save(image)
            payload = image.read_bytes()
            with patch("fa.repos.direct_url.fetch_image",
                       return_value=("image/png", payload)):
                provider = DirectUrlProvider(timeout=2)
                asset = provider.inspect("https://hf.co/model/resolve/main/art.png")
                self.assertEqual((asset.width, asset.height), (64, 48))
                self.assertEqual(asset.source, "url")
                target = provider.download(asset, Path(directory) / "imported",
                                           filename="../evil name.png")
            self.assertTrue(Path(target).is_file())
            self.assertEqual(Path(target).parent, Path(directory) / "imported")
            self.assertNotIn("..", Path(target).name)

    def test_fetch_image_rejects_bad_type_and_oversize(self):
        class FakeResponse:
            def __init__(self, content_type, data):
                self.status = 200
                self.headers = {"Content-Type": content_type}
                self._data = data

            def read(self, amount=-1):
                return self._data

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with patch("fa.repos.direct_url.urllib.request.urlopen",
                   return_value=FakeResponse("text/html", b"<html>")):
            with self.assertRaises(RepoError):
                fetch_image("https://x/page.html")
        with patch("fa.repos.direct_url.urllib.request.urlopen",
                   return_value=FakeResponse("image/png", b"x" * 32)):
            with self.assertRaises(RepoError):
                fetch_image("https://x/big.png", max_bytes=8)


class FakeProvider(ImageRepoProvider):
    def __init__(self, name, assets=None, error=None, delay=0.0):
        self.name = name
        self.label = name
        self.assets = list(assets or [])
        self.error = error
        self.delay = delay

    def available(self):
        return True

    def search(self, query, page=1, per_page=24, orientation="all",
               license_filter="all"):
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise RepoError(self.error)
        return RepoSearchResult(query=query, page=page, per_page=per_page,
                                assets=list(self.assets), has_more=False,
                                sources=[self.name])

    def download(self, asset, dest_dir, filename=None):
        target = Path(dest_dir) / (filename or "asset.png")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"image-bytes")
        asset.local_path = str(target)
        return target


def asset(ident, source, title, url, width=800, height=600):
    return RemoteAsset(id=ident, source=source, title=title, author="Artist",
                       license="CC0", width=width, height=height,
                       full_url=url, thumb_url=url, page_url="https://page/" + ident)


class ManagerTests(unittest.TestCase):
    def test_federated_search_survives_failure_and_timeout_and_dedupes(self):
        first = asset("1", "one", "Harbour", "https://x/one.jpg")
        duplicate = asset("2", "two", "Harbour duplicate", "https://x/one.jpg?q=2")
        started = time.monotonic()
        manager = RepoManager(providers=[
            FakeProvider("one", [first]),
            FakeProvider("two", [duplicate]),
            FakeProvider("bad", error="broken"),
            FakeProvider("slow", delay=.8)], timeout=.15)
        result = manager.search("harbour")
        elapsed = time.monotonic() - started
        self.assertEqual([item.source for item in result.assets], ["one"])
        self.assertIn("bad", result.errors)
        self.assertIn("slow", result.errors)
        self.assertLess(elapsed, 1.0)
        self.assertGreaterEqual(manager.breaker_state("bad")["failures"], 1)

    def test_circuit_breaker_opens_and_recovers(self):
        now = [0.0]
        manager = RepoManager(providers=[FakeProvider("bad", error="down")],
                              timeout=.2, clock=lambda: now[0])
        manager.search("x")
        manager.search("x")
        self.assertGreaterEqual(manager.breaker_state("bad")["failures"], 2)
        blocked = manager.search("x")
        self.assertEqual(blocked.sources, [])
        now[0] = 61.0
        reopened = manager.search("x")
        self.assertIn("bad", reopened.errors)

    def test_download_to_project_and_metadata(self):
        provider = FakeProvider("one", [])
        manager = RepoManager(providers=[provider], timeout=.2)
        item = asset("abc", "one", "Harbour Light", "https://x/abc.jpg")
        with tempfile.TemporaryDirectory() as directory:
            path = manager.download_to_project(item, directory)
            self.assertTrue(Path(path).is_file())
            self.assertIn("assets/imported", str(path))
            metadata = manager.asset_metadata(item, path)
            self.assertEqual(metadata["source"], "one")
            self.assertEqual(metadata["source_id"], "abc")
            self.assertTrue(metadata["attribution"])
            self.assertIn("Harbour Light", manager.attribution(item))

    def test_new_zero_key_providers_are_registered(self):
        manager = RepoManager(settings={}, providers=None, cache_dir=tempfile.gettempdir())
        self.addCleanup(manager.close)
        names = manager.provider_names()
        for name in ("loc", "met", "archive"):
            self.assertIn(name, names)
        self.assertNotIn("smithsonian", names)

    def test_manager_github_import_and_url_import(self):
        tree = {"tree": [{"type": "blob", "path": "one.png"}]}
        with patch("fa.repos.github_repo.http_json",
                   side_effect=fake_http(tree)):
            manager = RepoManager(providers=[], cache_dir=tempfile.gettempdir())
            result = manager.github_assets("owner/repo")
        self.assertEqual(len(result.assets), 1)
        self.assertEqual(manager.breaker_state("github")["failures"], 0)
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "source.png"
            Image.new("RGB", (32, 32), (1, 2, 3)).save(image)
            with patch("fa.repos.direct_url.fetch_image",
                       return_value=("image/png", image.read_bytes())):
                asset, path = manager.import_url("https://x/one.png",
                                                 Path(directory) / "assets/imported")
            self.assertTrue(Path(path).is_file())
            self.assertEqual(asset.source, "url")
            self.assertIn("assets/imported", str(path))

    def test_remote_asset_round_trip(self):
        item = asset("r1", "nasa", "Moon", "https://x/moon.jpg")
        self.assertEqual(RemoteAsset.from_dict(item.to_dict()), item)
        self.assertEqual(item.orientation, "landscape")
        self.assertEqual(item.dimensions, "800 × 600")


if __name__ == "__main__":
    unittest.main()
