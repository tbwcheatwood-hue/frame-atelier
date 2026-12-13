"""Offscreen Studio flows: mask edit points and the recovery prompt."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtWidgets import QApplication, QDialog

from fa.app import Studio
from fa.contracts import SCHEMA_VERSION
from fa.model import save_project
from fa.state.projects import ProjectHistory
from fa.ui.canvas import MaskPad
from fa.ui.welcome_dialog import RecoveryDialog


def project_for(plate, title="Scene", polygon=None):
    layer = dict(id="img", name="Plate", kind="image", path=str(plate),
                 visible=True, opacity=1, depth=0, x=0, y=0, scale=1,
                 blend_mode="normal", effects={})
    if polygon is not None:
        layer["mask_polygon"] = polygon
        layer["mask_source"] = str(plate)
    return {"version": 1, "schema_version": SCHEMA_VERSION, "title": title,
            "duration": 2, "fps": 10, "camera": 0, "layers": [layer]}


class _Autosave:
    """Stand-in for Autosave that keeps every write in the test folder."""

    def __init__(self, target):
        self.target = Path(target)
        self.discarded = []

    def path_for(self, _project_path):
        return self.target

    def discard(self, project_path):
        self.discarded.append(str(project_path))
        self.target.unlink(missing_ok=True)


class StudioCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.ui = Studio()
        cls.ui.show()
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls.ui.dirty = False
        cls.ui.close()
        cls.app.processEvents()

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        original_history = self.ui.project_history
        self.ui.project_history = ProjectHistory(self.root / "recent.json")
        self.addCleanup(setattr, self.ui, "project_history", original_history)

    def use_autosave(self, target):
        stub = _Autosave(target)
        original = self.ui.autosave
        self.ui.autosave = stub
        self.addCleanup(setattr, self.ui, "autosave", original)
        return stub


class MaskEditTests(StudioCase):
    def setUp(self):
        super().setUp()
        self.plate = self.root / "plate.png"
        Image.new("RGBA", (100, 100), (200, 60, 40, 255)).save(self.plate)
        self.project_path = self.root / "scene.frame.json"

    def open_scene(self, polygon):
        project = project_for(self.plate, polygon=polygon)
        save_project(project, str(self.project_path))
        self.ui.load(project, str(self.project_path))
        self.ui._select_layer("img")
        self.app.processEvents()

    def edit(self, answer):
        """Answer the mask dialog and return the pad it showed."""
        seen = {}

        def fake_exec(dialog):
            dialog.show()
            self.app.processEvents()
            pad = dialog.findChild(MaskPad)
            seen["pad"] = pad
            seen["seeded"] = list(pad.points)
            return answer

        with patch.object(QDialog, "exec", fake_exec):
            self.ui.edit_mask()
        return seen

    def test_stored_points_seed_the_pad_and_rebuild_the_alpha(self):
        polygon = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]]
        self.open_scene(polygon)
        before = self.ui.active()["path"]

        seen = self.edit(QDialog.DialogCode.Accepted)

        pad = seen["pad"]
        self.assertIsNotNone(pad)
        self.assertEqual(len(seen["seeded"]), 3, "the stored points must come back")
        bounds = pad.bounds()
        for point, (u, v) in zip(seen["seeded"], polygon):
            self.assertAlmostEqual((point.x() - bounds.x()) / bounds.width(), u,
                                   delta=0.01)
            self.assertAlmostEqual((point.y() - bounds.y()) / bounds.height(), v,
                                   delta=0.01)
        layer = self.ui.active()
        self.assertNotEqual(layer["path"], before)
        self.assertEqual(len(layer["mask_polygon"]), 3)
        self.assertTrue(Path(layer["path"]).is_file())
        with Image.open(layer["path"]) as masked:
            self.assertEqual(masked.getchannel("A").getpixel((90, 5)), 255)
            self.assertEqual(masked.getchannel("A").getpixel((5, 90)), 0)

        self.assertTrue(self.ui.dirty)
        self.assertEqual(self.ui.statusBar().currentMessage(), "Mask points updated")
        self.ui.undo()
        self.assertEqual(self.ui.active()["path"], before)

    def test_cancel_leaves_the_layer_and_the_polygon_alone(self):
        polygon = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]]
        self.open_scene(polygon)
        layer = self.ui.active()
        before = (layer["path"], list(layer["mask_polygon"]))

        self.edit(QDialog.DialogCode.Rejected)

        self.assertEqual((layer["path"], layer["mask_polygon"]), before)

    def test_a_layer_without_points_is_refused_before_the_dialog(self):
        self.open_scene(None)
        with patch.object(QDialog, "exec",
                          side_effect=AssertionError("no dialog expected")):
            self.ui.edit_mask()
        self.assertEqual(self.ui.statusBar().currentMessage(),
                         "This layer has no stored mask points.")


class RecoveryPromptTests(StudioCase):
    def setUp(self):
        super().setUp()
        self.plate = self.root / "plate.png"
        Image.new("RGBA", (40, 20), (20, 80, 120, 255)).save(self.plate)
        self.project_path = self.root / "scene.frame.json"
        self.autosave_path = self.root / "autosave.frame.json"
        save_project(project_for(self.plate, "Saved scene"), str(self.project_path))
        save_project(project_for(self.plate, "Recovered scene"),
                     str(self.autosave_path))
        # The autosave must look newer than the project file.
        older = self.project_path.stat().st_mtime - 60
        os.utime(self.project_path, (older, older))
        self.autosave = self.use_autosave(self.autosave_path)
        self.ui.project_history.add(self.project_path, "Saved scene")

    def test_restore_loads_the_autosave_against_the_project_file(self):
        answers = []

        def fake_exec(dialog):
            answers.append(dialog)
            dialog.choose("restore")
            return QDialog.DialogCode.Accepted

        with patch.object(RecoveryDialog, "exec", fake_exec):
            self.ui.startup_checks()

        self.assertEqual(len(answers), 1)
        self.assertEqual(self.ui.path, str(self.project_path))
        self.assertEqual(self.ui.project["title"], "Recovered scene")
        self.assertTrue(self.ui.dirty)
        self.assertEqual(self.ui.statusBar().currentMessage(),
                         "Recovered the autosave")

    def test_keep_both_opens_an_unsaved_copy(self):
        def fake_exec(dialog):
            dialog.choose("keep")
            return QDialog.DialogCode.Accepted

        with patch.object(RecoveryDialog, "exec", fake_exec):
            self.ui.startup_checks()

        self.assertIsNone(self.ui.path)
        self.assertEqual(self.ui.project["title"], "Recovered scene")
        self.assertTrue(self.ui.dirty)
        self.assertEqual(self.ui.statusBar().currentMessage(),
                         "Recovered the autosave as an unsaved copy")

    def test_discard_drops_the_autosave_and_keeps_the_saved_file(self):
        before = self.ui.path

        def fake_exec(dialog):
            dialog.choose("discard")
            return QDialog.DialogCode.Accepted

        with patch.object(RecoveryDialog, "exec", fake_exec):
            self.ui.startup_checks()

        self.assertEqual(self.autosave.discarded, [str(self.project_path)])
        self.assertFalse(self.autosave_path.exists())
        self.assertEqual(self.ui.path, before)

    def test_cancel_keeps_both_files_and_changes_nothing(self):
        before = self.ui.path

        def fake_exec(dialog):
            dialog.choose("cancel")
            return QDialog.DialogCode.Accepted

        with patch.object(RecoveryDialog, "exec", fake_exec):
            self.ui.startup_checks()

        self.assertEqual(self.ui.path, before)
        self.assertTrue(self.autosave_path.is_file())

    def test_no_recent_project_never_shows_the_prompt(self):
        self.ui.project_history = ProjectHistory(self.root / "empty.json")
        with patch.object(RecoveryDialog, "exec",
                          side_effect=AssertionError("no prompt expected")):
            self.ui.startup_checks()

    def test_opening_a_recent_project_asks_first_and_honours_discard(self):
        def fake_exec(dialog):
            dialog.choose("discard")
            return QDialog.DialogCode.Accepted

        with patch.object(self.ui, "confirm", return_value=True), \
                patch.object(RecoveryDialog, "exec", fake_exec):
            self.ui.open_path(str(self.project_path))

        self.assertFalse(self.autosave_path.exists())
        self.assertEqual(self.ui.path, str(self.project_path))
        self.assertEqual(self.ui.project["title"], "Saved scene")
        self.assertFalse(self.ui.dirty)

    def test_opening_a_recent_project_stops_on_cancel(self):
        before = self.ui.path

        def fake_exec(dialog):
            dialog.choose("cancel")
            return QDialog.DialogCode.Accepted

        with patch.object(self.ui, "confirm", return_value=True), \
                patch.object(RecoveryDialog, "exec", fake_exec):
            self.ui.open_path(str(self.project_path))

        self.assertEqual(self.ui.path, before)
        self.assertTrue(self.autosave_path.is_file())


if __name__ == "__main__":
    unittest.main()
