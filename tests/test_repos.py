"""Multi-repository image hub tests. No network is used."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from fa.contracts import RemoteAsset, RepoSearchResult
from fa.repos.base import ImageRepoProvider, RepoError
from fa.repos.local_library import LocalLibraryProvider
from fa.repos.manager import RepoManager
from fa.repos.nasa import NasaProvider
from fa.repos.openverse import OpenverseProvider
from fa.repos.pexels import PexelsProvider
from fa.repos.pixabay import PixabayProvider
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

    def test_remote_asset_round_trip(self):
        item = asset("r1", "nasa", "Moon", "https://x/moon.jpg")
        self.assertEqual(RemoteAsset.from_dict(item.to_dict()), item)
        self.assertEqual(item.orientation, "landscape")
        self.assertEqual(item.dimensions, "800 × 600")


if __name__ == "__main__":
    unittest.main()
