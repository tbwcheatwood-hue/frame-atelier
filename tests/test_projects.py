"""Recent-project history, thumbnails, start window and recovery prompt."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover - PySide6 is a runtime requirement
    QApplication = None

from PIL import Image

from fa.state.projects import ProjectHistory


def _touch(path: Path, text: str = "{}") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class ProjectHistoryTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.store = ProjectHistory(self.root / "recent-projects.json")

    def test_add_and_records_newest_first(self):
        first = _touch(self.root / "shot-a.frame.json")
        second = _touch(self.root / "shot-b.frame.json")
        self.store.add(first, "First")
        self.store.add(second)
        records = self.store.records()
        self.assertEqual([record["path"] for record in records],
                         [str(second.resolve()), str(first.resolve())])
        self.assertEqual(records[0]["title"], "shot-b")
        self.assertEqual(records[1]["title"], "First")
        self.assertEqual(records[0]["thumb"], "")
        self.assertGreater(records[0]["opened"], 0)

    def test_duplicate_moves_to_the_top_without_copying(self):
        shot = _touch(self.root / "shot.frame.json")
        other = _touch(self.root / "other.frame.json")
        self.store.add(shot, "Old title")
        self.store.add(other)
        self.store.add(shot, "New title")
        records = self.store.records()
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["path"], str(shot.resolve()))
        self.assertEqual(records[0]["title"], "New title")

    def test_history_is_capped(self):
        for index in range(15):
            self.store.add(_touch(self.root / f"shot-{index}.frame.json"))
        records = self.store.records()
        self.assertEqual(len(records), 12)
        self.assertTrue(records[0]["path"].endswith("shot-14.frame.json"))
        self.assertTrue(records[-1]["path"].endswith("shot-3.frame.json"))

    def test_malformed_file_starts_empty_and_accepts_new_entries(self):
        path = self.root / "broken.json"
        path.write_text("{not json", encoding="utf-8")
        store = ProjectHistory(path)
        self.assertEqual(store.records(), [])
        store.add(_touch(self.root / "shot.frame.json"))
        self.assertEqual(len(store.records()), 1)
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["version"], 1)
        self.assertEqual(len(payload["projects"]), 1)

    def test_write_is_atomic_and_leaves_no_temp_files(self):
        self.store.add(_touch(self.root / "shot.frame.json"))
        self.assertTrue((self.root / "recent-projects.json").is_file())
        self.assertEqual(list(self.root.glob(".recent-projects-*")), [])

    def test_a_write_failure_is_raised_not_hidden(self):
        blocker = self.root / "blocker"
        blocker.write_text("not a folder", encoding="utf-8")
        store = ProjectHistory(blocker / "recent.json")
        with self.assertRaises(OSError):
            store.add(_touch(self.root / "shot.frame.json"))

    def test_remove_drops_one_entry(self):
        present = _touch(self.root / "present.frame.json")
        self.store.add(present)
        self.assertTrue(self.store.remove(present))
        self.assertFalse(self.store.remove(present))
        self.assertEqual(self.store.records(), [])

    def test_thumbnail_from_image_and_from_path(self):
        shot = _touch(self.root / "shot.frame.json")
        image = Image.new("RGB", (640, 360), (40, 90, 140))
        name = self.store.save_thumbnail(image, shot, size=(64, 36))
        self.assertTrue(name.endswith(".png"))
        target = self.store.thumbnail_path(shot)
        self.assertEqual(target.name, name)
        self.assertTrue(target.is_file())
        with Image.open(target) as thumb:
            self.assertLessEqual(thumb.size[0], 64)
            self.assertLessEqual(thumb.size[1], 36)
        record = self.store.add(shot, thumb=name)
        self.assertEqual(record["thumb"], name)

        source = self.root / "source.png"
        Image.new("RGB", (200, 100), (10, 10, 10)).save(source)
        self.assertTrue(self.store.save_thumbnail(source, shot).endswith(".png"))

    def test_bad_thumbnail_source_returns_empty(self):
        shot = _touch(self.root / "shot.frame.json")
        bad = self.root / "not-an-image.png"
        bad.write_text("nope", encoding="utf-8")
        self.assertEqual(self.store.save_thumbnail(bad, shot), "")
        self.assertEqual(self.store.save_thumbnail(self.root / "missing.png", shot), "")

    def test_empty_path_is_rejected(self):
        with self.assertRaises(ValueError):
            self.store.add("")


@unittest.skipUnless(QApplication is not None, "PySide6 is required")
class WelcomeDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.store = ProjectHistory(self.root / "recent-projects.json")
        self.first = _touch(self.root / "one.frame.json")
        self.second = _touch(self.root / "two.frame.json")
        self.store.add(self.first, "One")
        self.store.add(self.second, "Two")
        from fa.ui.welcome_dialog import WelcomeDialog

        self.dialog = WelcomeDialog(self.store)
        self.addCleanup(self.dialog.deleteLater)

    def test_lists_records_and_opens_the_selected_one(self):
        self.assertEqual(self.dialog.list.count(), 2)
        self.assertTrue(self.dialog.empty.isHidden())
        opened = []
        browsed = []
        demo = []
        self.dialog.openRequested.connect(opened.append)
        self.dialog.browseRequested.connect(lambda: browsed.append(True))
        self.dialog.demoRequested.connect(lambda: demo.append(True))
        self.dialog.list.setCurrentRow(1)
        self.app.processEvents()
        self.dialog.open_button.click()
        self.assertEqual(opened, [str(self.first.resolve())])
        self.dialog.browse_button.click()
        self.dialog.demo_button.click()
        self.assertEqual((browsed, demo), ([True], [True]))

    def test_remove_updates_the_list(self):
        self.dialog.list.setCurrentRow(0)
        self.app.processEvents()
        self.dialog.remove_button.click()
        self.app.processEvents()
        self.assertEqual(self.dialog.list.count(), 1)
        self.assertEqual(self.dialog._selected_path(), str(self.first.resolve()))

    def test_thumbnail_appears_for_the_selection(self):
        name = self.store.save_thumbnail(
            Image.new("RGB", (200, 100), (30, 60, 90)), self.second)
        self.store.add(self.second, "Two", thumb=name)
        self.dialog.refresh()
        self.dialog.list.setCurrentRow(0)
        self.app.processEvents()
        pixmap = self.dialog.preview.pixmap()
        self.assertIsNotNone(pixmap)
        self.assertFalse(pixmap.isNull())

    def test_empty_history_shows_the_empty_state(self):
        from fa.ui.welcome_dialog import WelcomeDialog

        empty = WelcomeDialog(ProjectHistory(self.root / "empty.json"))
        self.addCleanup(empty.deleteLater)
        self.assertEqual(empty.list.count(), 0)
        self.assertFalse(empty.empty.isHidden())
        self.assertFalse(empty.open_button.isEnabled())
        self.assertFalse(empty.remove_button.isEnabled())


@unittest.skipUnless(QApplication is not None, "PySide6 is required")
class RecoveryDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _dialog(self):
        from fa.ui.welcome_dialog import RecoveryDialog

        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        dialog = RecoveryDialog(root / "shot.frame.json", root / ".shot.autosave.frame.json")
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_each_button_returns_its_documented_answer(self):
        for object_name, expected in (("restoreButton", "restore"),
                                      ("discardButton", "discard"),
                                      ("keepButton", "keep"),
                                      ("cancelButton", "cancel")):
            with self.subTest(button=object_name):
                dialog = self._dialog()
                button = dialog.findChild(type(dialog.restore_button), object_name)
                self.assertIsNotNone(button)
                button.click()
                self.assertEqual(dialog.choice, expected)

    def test_closing_without_a_choice_counts_as_cancel(self):
        dialog = self._dialog()
        dialog.reject()
        self.assertEqual(dialog.choice, "cancel")


if __name__ == "__main__":
    unittest.main()
