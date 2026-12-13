"""Recent Asset Hub shelf: store rules, config persistence and panel wiring."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
import unittest
from pathlib import Path

from PySide6.QtWidgets import QApplication

from fa.config import AppConfig
from fa.contracts import RemoteAsset
from fa.repos.recent import (MAX_RECENT, asset_from_record, key_for, merge,
                             normalize, normalize_records, persist,
                             record_from_asset)
from fa.ui.repo_panel import RepoPanel


def asset(index: int, **overrides) -> RemoteAsset:
    values = dict(
        id=f"test:{index}", source="loc", title=f"Harbour {index}",
        author="Ann", license="public domain", attribution="Ann, LoC",
        page_url=f"https://example.test/{index}", thumb_url="https://t/1.jpg",
        full_url=f"https://x/{index}.jpg", width=1200, height=800,
        local_path=f"/tmp/harbour-{index}.png",
    )
    values.update(overrides)
    return RemoteAsset(**values)


class StoreTests(unittest.TestCase):
    def test_record_round_trip_keeps_the_local_file(self):
        original = asset(3)
        stored = record_from_asset(original)
        self.assertEqual(stored["local_path"], "/tmp/harbour-3.png")
        again = asset_from_record(stored)
        self.assertEqual(again.id, original.id)
        self.assertEqual(again.local_path, original.local_path)
        self.assertEqual((again.width, again.height), (1200, 800))
        self.assertEqual(again.license, "public domain")

    def test_missing_identity_is_dropped(self):
        self.assertIsNone(normalize({"title": "No id"}))
        self.assertIsNone(asset_from_record({"title": "No id"}))
        self.assertEqual(normalize({"page_url": "https://x/1"})["id"], "https://x/1")

    def test_bad_values_are_clamped(self):
        stored = normalize({"id": "  a  ", "width": "wide", "height": -4,
                            "title": "x" * 5000})
        self.assertEqual(stored["id"], "a")
        self.assertEqual((stored["width"], stored["height"]), (0, 0))
        self.assertEqual(len(stored["title"]), 4000)

    def test_merge_puts_new_items_first_and_moves_duplicates(self):
        first = asset(1)
        second = asset(2)
        shelf = merge([], [first, second])
        self.assertEqual([item["id"] for item in shelf], ["test:1", "test:2"])
        moved = merge(shelf, [asset(1, title="New title")])
        self.assertEqual([item["id"] for item in moved], ["test:1", "test:2"])
        self.assertEqual(moved[0]["title"], "New title")
        self.assertEqual(len(moved), 2)

    def test_shelf_is_capped_and_deduped(self):
        many = [asset(index) for index in range(MAX_RECENT + 15)]
        shelf = merge([], many)
        self.assertEqual(len(shelf), MAX_RECENT)
        self.assertEqual(shelf[0]["id"], "test:0")
        repeated = normalize_records(shelf + shelf)
        self.assertEqual(len(repeated), MAX_RECENT)
        self.assertEqual(len(set(dedupe_keys(repeated))), len(repeated))

    def test_key_prefers_the_media_id(self):
        self.assertEqual(key_for({"id": "Ab ", "page_url": "https://p"}).lower(), "ab")


def dedupe_keys(records):
    return [key_for(item) for item in records]


class ConfigTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)

    def test_config_round_trip(self):
        path = self.directory / "config.json"
        config = AppConfig(path=path, data={})
        self.assertEqual(config.recent_assets(), [])
        config.set_recent_assets(merge([], [asset(1), asset(2)]))
        config.save()
        again = AppConfig(path=path)
        self.assertEqual([item["id"] for item in again.recent_assets()],
                         ["test:1", "test:2"])

    def test_corrupt_config_file_falls_back_to_an_empty_shelf(self):
        path = self.directory / "config.json"
        path.write_text("{not json", encoding="utf-8")
        config = AppConfig(path=path)
        self.assertEqual(config.recent_assets(), [])
        self.assertEqual(config.get("recent_assets", None), None)

    def test_malformed_rows_are_ignored(self):
        config = AppConfig(path=self.directory / "config.json",
                           data={"recent_assets": [
                               "nope", {"title": "no id"}, {"id": "ok"},
                               {"id": "ok", "title": "dup"}]})
        self.assertEqual([item["id"] for item in config.recent_assets()], ["ok"])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                     "root can write to a read-only folder")
    def test_read_only_folder_does_not_raise(self):
        folder = self.directory / "locked"
        folder.mkdir()
        config = AppConfig(path=folder / "config.json", data={})
        folder.chmod(0o555)
        try:
            self.assertFalse(persist(config, merge([], [asset(1)])))
        finally:
            folder.chmod(0o755)


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.config = AppConfig(path=self.directory / "config.json", data={})

    def make_panel(self):
        panel = RepoPanel(config=self.config)
        self.addCleanup(panel.shutdown)
        self.app.processEvents()
        return panel

    def test_saved_shelf_repopulates_and_double_click_inserts(self):
        self.config.set_recent_assets(merge([], [asset(1), asset(2)]))
        self.config.save()
        panel = self.make_panel()
        self.assertEqual(panel.recent_list.count(), 2)
        self.assertIn("Harbour 1", panel.recent_list.item(0).text())
        self.assertTrue(panel.recent_clear.isEnabled())

        captured = []
        panel.insertRequested.connect(captured.append)
        panel.recent_list.setCurrentRow(1)
        panel.recent_list.itemDoubleClicked.emit(panel.recent_list.item(1))
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0][0].id, "test:2")
        self.assertEqual(captured[0][0].local_path, "/tmp/harbour-2.png")
        # The chosen asset moved to the front and survived the save.
        self.assertEqual(self.config.recent_assets()[0]["id"], "test:2")
        self.assertEqual(self.config.recent_assets()[1]["id"], "test:1")

    def test_selection_enables_insert_and_clear_empties_the_shelf(self):
        self.config.set_recent_assets(merge([], [asset(1)]))
        panel = self.make_panel()
        self.assertFalse(panel.recent_insert.isEnabled())
        panel.recent_list.setCurrentRow(0)
        self.assertTrue(panel.recent_insert.isEnabled())
        panel._clear_recent()
        self.assertEqual(self.config.recent_assets(), [])
        self.assertEqual(panel.recent_list.count(), 1)
        self.assertFalse(panel.recent_clear.isEnabled())
        self.assertFalse(panel.recent_insert.isEnabled())

    def test_empty_shelf_shows_a_placeholder(self):
        panel = self.make_panel()
        self.assertEqual(panel.recent_list.count(), 1)
        self.assertFalse(panel.recent_clear.isEnabled())


if __name__ == "__main__":
    unittest.main()
