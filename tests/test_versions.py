"""Named project version snapshots and their dialog. No network."""

from __future__ import annotations

import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fa.model import load_project
from fa.state.versions import DEFAULT_NAME, VersionStore, display_name


def project(title="Versioned", audio=True):
    document = {
        "version": 1, "schema_version": 2, "title": title,
        "duration": 4, "fps": 10, "camera": 0,
        "layers": [{
            "id": "title", "name": "Title", "kind": "text", "text": "V",
            "visible": True, "opacity": 1, "depth": 0, "x": 0, "y": 0,
            "scale": 1,
            "keyframes": {"x": [{"t": 0, "v": 0, "ease": "linear"},
                                {"t": 1, "v": 0.5, "ease": "ease_in_out"}]},
        }],
    }
    if audio:
        document["audio"] = {"path": "/tmp/track.wav", "offset": 0.5,
                             "volume": 0.8, "muted": False}
    return document


class VersionStoreTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name) / "versions"
        self.store = VersionStore(self.root)

    def test_save_and_list_newest_first(self):
        first = self.store.save(project("One"), None, "First look", now=1_700_000_000)
        second = self.store.save(project("Two"), None, "Second look", now=1_700_000_100)
        self.assertTrue(first.is_file() and second.is_file())
        names = [item["name"] for item in self.store.list(None)]
        self.assertEqual(names[:2], ["Second look", "First look"])
        self.assertGreater(self.store.list(None)[0]["bytes"], 0)
        self.assertEqual(display_name(first.name), "First look")

    def test_cap_prunes_oldest(self):
        store = VersionStore(self.root, limit=3)
        for index in range(4):
            store.save(project(), None, f"Take {index}", now=1_700_000_000 + index)
        versions = store.list(None)
        self.assertEqual(len(versions), 3)
        self.assertNotIn("Take 0", [item["name"] for item in versions])
        self.assertIn("Take 3", [item["name"] for item in versions])

    def test_delete_removes_one_version(self):
        path = self.store.save(project(), None, "Remove me")
        self.store.delete(path)
        self.assertFalse(path.exists())
        self.assertEqual(self.store.list(None), [])
        self.store.delete(path)

    def test_name_is_sanitized_and_readable(self):
        path = self.store.save(project(), None, "Sunset: look/2")
        self.assertNotIn(":", path.name)
        self.assertNotIn("/", path.name)
        self.assertIn("Sunset", display_name(path.name))
        self.assertTrue(display_name("20260101-120000-My-look.frame.json").startswith("My look"))
        self.assertEqual(display_name("garbage.frame.json"), "garbage")

    def test_list_skips_corrupt_file(self):
        self.store.save(project(), None, "Good")
        folder = self.store.folder(None)
        (folder / "20260101-000000-Broken.frame.json").write_text(
            '{"version": 1, "title": ', encoding="utf-8")
        with self.assertLogs("fa.state.versions", level=logging.WARNING):
            versions = self.store.list(None)
        self.assertEqual([item["name"] for item in versions], ["Good"])

    def test_load_round_trip_keeps_keys_and_audio(self):
        document = project()
        path = self.store.save(document, None, "Snapshot")
        loaded = self.store.load(path)
        self.assertEqual(loaded["title"], document["title"])
        self.assertEqual(loaded["layers"][0]["keyframes"]["x"][1]["v"], 0.5)
        self.assertEqual(loaded["audio"]["volume"], 0.8)
        self.assertEqual(loaded["audio"]["offset"], 0.5)

    def test_project_key_and_folder(self):
        self.assertEqual(self.store.project_key(None), "untitled")
        self.assertEqual(self.store.folder(None), self.root / "untitled")
        key = self.store.project_key("/tmp/shots/Stormglass.frame.json")
        self.assertTrue(key.startswith("Stormglass-"))
        self.assertNotIn("/", key)

    def test_untitled_project_saves_under_untitled(self):
        path = self.store.save(project(), None, DEFAULT_NAME)
        self.assertEqual(path.parent, self.root / "untitled")
        self.assertTrue(path.is_file())

    def test_read_only_folder_lists_without_raising(self):
        if os.geteuid() == 0:
            self.skipTest("root can write to a read-only directory")
        blocked = Path(self.root) / "blocked"
        blocked.mkdir(parents=True)
        store = VersionStore(blocked)
        os.chmod(blocked, 0o500)
        self.addCleanup(os.chmod, blocked, 0o700)
        self.assertEqual(store.list(None), [])
        with self.assertRaises(OSError):
            store.save(project(), None, "Nope")

    def test_loaded_file_is_the_snapshot(self):
        path = self.store.save(project("Original"), "/tmp/shots/a.frame.json", "A")
        self.assertEqual(load_project(path)["title"], "Original")


class VersionDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.store = VersionStore(Path(work.name) / "versions")
        from fa.ui.versions_dialog import VersionsDialog

        self.dialog = VersionsDialog(self.store, project(), None)

    def test_save_restore_and_delete(self):
        from PySide6.QtWidgets import QDialog, QMessageBox

        from fa.ui.versions_dialog import VersionsDialog

        with patch("fa.ui.versions_dialog.QInputDialog.getText",
                   return_value=("Opening look", True)):
            self.dialog.save_version()
        self.assertEqual(self.dialog.list.count(), 1)
        self.assertIn("Opening look", self.dialog.list.item(0).text())

        self.dialog.list.setCurrentRow(0)
        with patch("fa.ui.versions_dialog.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Yes):
            self.dialog.restore_version()
        self.assertIsNotNone(self.dialog.restored)
        self.assertEqual(self.dialog.restored["title"], "Versioned")
        self.assertEqual(self.dialog.result(), QDialog.DialogCode.Accepted)

        dialog = VersionsDialog(self.store, project(), None)
        with patch("fa.ui.versions_dialog.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Yes):
            dialog.delete_version()
        self.assertEqual(dialog.list.count(), 0)
        self.assertEqual(self.store.list(None), [])


if __name__ == "__main__":
    unittest.main()
