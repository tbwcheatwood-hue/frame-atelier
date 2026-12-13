import copy
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from fa.contracts import History
from fa.model import (ProjectError, delete_layer, effective_visibility, insert_layer,
                      load_project, migrate_project, missing_assets, package_project,
                      relink_asset, reorder_layer, save_project, validate_project)
from fa.state import Autosave, StudioSession
from fa.state.history import (delete_layer_cmd, reorder_layer_cmd, set_visibility,
                              transform_layer)


def scene(path):
    shared = {"visible": True, "opacity": 1, "depth": 0, "x": 0, "y": 0, "scale": 1}
    return {
        "version": 1, "title": "Stormglass Station", "duration": 10, "fps": 30,
        "camera": 0.2, "notes": {"author": "Atelier"},
        "layers": [
            dict(shared, id="city", name="City", kind="image", path=str(path)),
            dict(shared, id="title", name="Title", kind="text", text="Stormglass"),
        ],
    }


class ProjectTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.bundle = self.directory / "bundle"
        self.bundle.mkdir()
        self.asset = self.bundle / "plate.png"
        self.asset.write_bytes(b"not decoded by model")
        self.path = self.bundle / "sample.json"

    def test_round_trip_relative_and_nonmutating(self):
        document = scene(self.asset)
        before = copy.deepcopy(document)
        save_project(document, self.path)
        self.assertEqual(document, before)
        self.assertEqual(json.loads(self.path.read_text())["layers"][0]["path"], "plate.png")
        self.assertEqual(load_project(self.path), document)
        self.assertEqual(missing_assets(document), [])

    def test_relative_assets_follow_bundle(self):
        save_project(scene(self.asset), self.path)
        moved = self.directory / "moved"
        shutil.move(self.bundle, moved)
        document = load_project(moved / self.path.name)
        self.assertEqual(document["layers"][0]["path"], str(moved / self.asset.name))
        self.assertEqual(missing_assets(document), [])

    def test_save_as_preserves_external_asset(self):
        elsewhere = self.directory / "outside.png"
        save_project(scene(elsewhere), self.path)
        self.assertEqual(json.loads(self.path.read_text())["layers"][0]["path"], str(elsewhere))
        self.assertEqual(missing_assets(load_project(self.path)), ["city"])

    def test_bad_values_rejected(self):
        for field, bad in {"version": True, "title": "", "camera": float("nan"), "fps": 0, "duration": -1}.items():
            with self.subTest(field=field):
                document = scene(self.asset)
                document[field] = bad
                with self.assertRaisesRegex(ProjectError, field):
                    validate_project(document)
        for field, bad in {"id": "title", "kind": "wire", "opacity": 1.1, "visible": 1, "scale": 0}.items():
            with self.subTest(field=field):
                document = scene(self.asset)
                document["layers"][0][field] = bad
                with self.assertRaisesRegex(ProjectError, field):
                    validate_project(document)

    def test_invalid_save_keeps_previous_bytes(self):
        save_project(scene(self.asset), self.path)
        previous = self.path.read_bytes()
        invalid = scene(self.asset)
        invalid["fps"] = 0
        with self.assertRaises(ProjectError):
            save_project(invalid, self.path)
        self.assertEqual(self.path.read_bytes(), previous)

    def test_replace_failure_keeps_previous_bytes_and_cleans_temp(self):
        document = scene(self.asset)
        save_project(document, self.path)
        previous = self.path.read_bytes()
        document["title"] = "New title"
        with patch("fa.model.os.replace", side_effect=OSError("test failure")):
            with self.assertRaises(OSError):
                save_project(document, self.path)
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(set(self.bundle.iterdir()), {self.path, self.asset})

    def test_invalid_json_and_duplicate_keys(self):
        for invalid in (b"{", b'{"version":1,"version":2}', b'{"camera":NaN}', b"\xFF"):
            with self.subTest(invalid=invalid):
                self.path.write_bytes(invalid)
                with self.assertRaises(ProjectError):
                    load_project(self.path)



class DeepAuditModelTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.asset = self.directory / "plate.png"
        self.asset.write_bytes(b"not decoded by model")
        self.root = Path(__file__).resolve().parent.parent

    def test_legacy_stormglass_round_trip_is_lossless(self):
        original = self.root / "Stormglass.frame.json"
        before = original.read_bytes()
        document = load_project(original)
        self.assertEqual(load_project(original), document)
        target = self.directory / "copy.frame.json"
        save_project(document, target)
        self.assertEqual(load_project(target), document)
        self.assertEqual(original.read_bytes(), before)
        self.assertEqual(missing_assets(document), [])

    def test_package_zip_extracts_with_working_relative_links(self):
        import zipfile

        document = scene(self.asset)
        archive = package_project(document, self.directory / "bundle.zip", as_zip=True)
        extracted = self.directory / "extracted"
        with zipfile.ZipFile(archive) as zipped:
            zipped.extractall(extracted)
        documents = list(extracted.glob("*.frame.json"))
        self.assertEqual(len(documents), 1)
        packaged = load_project(documents[0])
        self.assertEqual(missing_assets(packaged), [])
        self.assertTrue(Path(packaged["layers"][0]["path"]).is_file())

    def test_history_isolates_live_project_from_snapshots(self):
        session = StudioSession(scene(self.asset))
        first = copy.deepcopy(session.project)
        first["layers"][1]["x"] = 0.2
        session.edit(first, "Move")
        second = copy.deepcopy(session.project)
        second["layers"][1]["x"] = 0.4
        session.edit(second, "Move again")
        self.assertTrue(session.undo())
        self.assertAlmostEqual(session.project["layers"][1]["x"], 0.2)
        session.project["title"] = "mutated in place"
        self.assertTrue(session.redo())
        self.assertTrue(session.undo())
        self.assertEqual(session.project["title"], "Stormglass Station")
        self.assertAlmostEqual(session.project["layers"][1]["x"], 0.2)

    def test_redo_truncates_and_history_is_bounded(self):
        document = scene(self.asset)
        history = History(copy.deepcopy(document), limit=2)
        for step in range(4):
            changed = copy.deepcopy(history.state)
            changed["layers"][1]["x"] = step + 1
            history.commit(changed, f"step {step}")
        self.assertLessEqual(len(history), 2)
        self.assertFalse(history.can_redo)
        self.assertTrue(history.undo())
        self.assertTrue(history.can_redo)
        changed = copy.deepcopy(history.state)
        changed["layers"][1]["x"] = 9
        history.commit(changed, "new branch")
        self.assertFalse(history.can_redo)

    def test_dirty_accuracy_and_noop_drag_coalescing(self):
        document = scene(self.asset)
        session = StudioSession(document)
        self.assertFalse(session.dirty)
        moved = reorder_layer(session.project, "title", -1)
        session.edit(moved, "Reorder")
        self.assertTrue(session.dirty)
        self.assertTrue(session.undo())
        self.assertFalse(session.dirty)
        dragged = copy.deepcopy(session.project)
        dragged["layers"][1]["x"] = 0.3
        session.edit(copy.deepcopy(dragged), "Drag")
        session.edit(copy.deepcopy(dragged), "Drag")
        self.assertEqual(len(session.history), 1)
        self.assertTrue(session.dirty)

    def test_new_project_clears_the_previous_path(self):
        session = StudioSession(scene(self.asset),
                                path=self.directory / "shot.frame.json")
        session.set_project(dict(session.project))
        self.assertIsNone(session.path)

    def test_clean_save_removes_recovery_file(self):
        document = scene(self.asset)
        autosave = Autosave(directory=self.directory / "recovery", interval=0)
        session = StudioSession(document, path=self.directory / "shot.frame.json",
                                autosave=autosave)
        changed = copy.deepcopy(document)
        changed["layers"][1]["x"] = 0.5
        session.edit(changed, "Move")
        self.assertIsNotNone(session.note_autosave())
        self.assertTrue(session.recovery_available)
        session.mark_saved()
        self.assertFalse(session.recovery_available)
        self.assertEqual(list((self.directory / "recovery").glob("*")) if
                         (self.directory / "recovery").is_dir() else [], [])


class ExtendedModelTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.asset = self.directory / "plate.png"
        self.asset.write_bytes(b"not decoded by model")
        self.root = Path(__file__).resolve().parent.parent

    def extended(self, missing_video=False):
        shared = {"visible": True, "opacity": 1, "depth": 0, "x": 0, "y": 0, "scale": 1}
        video_path = self.directory / ("gone.mp4" if missing_video else "clip.mp4")
        if not missing_video:
            video_path.write_bytes(b"not decoded by model")
        return {
            "version": 1, "schema_version": 2, "title": "Extended",
            "duration": 10, "fps": 30, "camera": .5,
            "layers": [
                dict(shared, id="image", name="Plate", kind="image", path=str(self.asset)),
                dict(shared, id="group", name="Group", kind="group", locked=False, solo=False),
                dict(shared, id="text", name="Title", kind="text", text="Hello"),
                dict(shared, id="clip", name="Clip", kind="video", path=str(video_path),
                     fps=24, loop_mode="loop", trim_in=0.0, trim_out=2.0, parent="group",
                     blend_mode="screen", locked=True,
                     effects={"blur": 2.0, "exposure": .2, "tint": [1, .9, .8],
                              "shadow": .3, "glow": .1},
                     generation_metadata={"engine": "comfyui", "model": "sd.safetensors",
                                           "prompt": "storm", "negative_prompt": "blur",
                                           "seed": 7, "steps": 20, "cfg": 7.0}),
            ],
        }

    def test_schema_round_trip_and_migration(self):
        document = self.extended()
        validate_project(document)
        path = self.directory / "extended.frame.json"
        save_project(document, path)
        loaded = load_project(path)
        self.assertEqual(loaded["schema_version"], 2)
        self.assertEqual(loaded["layers"][3]["generation_metadata"]["seed"], 7)
        self.assertEqual(loaded["layers"][3]["effects"]["tint"], [1, .9, .8])
        migrated = migrate_project(loaded)
        self.assertEqual(migrated["layers"][0]["effects"]["blur"], 0)
        self.assertIs(migrated["layers"][0]["locked"], False)
        self.assertEqual(migrated["layers"][3]["loop_mode"], "loop")

    def test_legacy_stormglass_still_loads(self):
        path = self.root / "Stormglass.frame.json"
        document = load_project(path)
        self.assertEqual(document["version"], 1)
        self.assertNotIn("schema_version", document)
        self.assertEqual([layer["id"] for layer in document["layers"]],
                         ["city", "train", "title", "truss", "rain"])
        validate_project(document)
        self.assertEqual(migrate_project(document)["schema_version"], 2)

    def test_generation_metadata_validation(self):
        document = self.extended()
        document["layers"][3]["generation_metadata"]["seed"] = "seven"
        with self.assertRaisesRegex(ProjectError, "generation_metadata.seed"):
            validate_project(document)
        document = self.extended()
        document["layers"][3]["effects"]["tint"] = [1, 2]
        with self.assertRaisesRegex(ProjectError, "effects.tint"):
            validate_project(document)

    def test_groups_solo_and_locking(self):
        document = self.extended()
        clip = document["layers"][3]
        self.assertTrue(effective_visibility(document, clip))
        clip["solo"] = True
        self.assertTrue(effective_visibility(document, clip))
        self.assertFalse(effective_visibility(document, document["layers"][0]))
        clip["solo"] = False
        document["layers"][1]["visible"] = False
        self.assertFalse(effective_visibility(document, clip))
        document["layers"][1]["visible"] = True
        document["layers"][1]["locked"] = True
        self.assertTrue(document["layers"][3]["locked"])

    def test_cycle_and_bad_parent_rejected(self):
        document = self.extended()
        document["layers"][1]["parent"] = "clip"
        with self.assertRaisesRegex(ProjectError, "parent"):
            validate_project(document)
        document = self.extended()
        document["layers"][3]["parent"] = "text"
        with self.assertRaisesRegex(ProjectError, "parent"):
            validate_project(document)

    def test_missing_assets_and_relink(self):
        document = self.extended(missing_video=True)
        self.assertEqual(missing_assets(document), ["clip"])
        relinked = relink_asset(document, "clip", self.asset)
        self.assertEqual(missing_assets(relinked), [])
        self.assertEqual(missing_assets(document), ["clip"])

    def test_package_folder_and_zip(self):
        document = self.extended()
        folder = package_project(document, self.directory / "package")
        self.assertTrue((folder / "Extended.frame.json").is_file())
        self.assertTrue((folder / "assets" / "plate.png").is_file())
        packaged = load_project(folder / "Extended.frame.json")
        self.assertEqual(missing_assets(packaged), [])
        self.assertEqual(packaged["layers"][0]["path"], str(folder / "assets" / "plate.png"))
        archive = package_project(document, self.directory / "package.zip", as_zip=True)
        import zipfile
        with zipfile.ZipFile(archive) as zipped:
            names = zipped.namelist()
        self.assertIn("assets/plate.png", names)
        self.assertIn("Extended.frame.json", names)

    def test_history_and_session_undo_redo(self):
        document = self.extended()
        session = StudioSession(document)
        session.edit(transform_layer(document, "text", x=1.0), "Move title")
        self.assertEqual(session.project["layers"][2]["x"], 1.0)
        self.assertTrue(session.undo())
        self.assertEqual(session.project["layers"][2]["x"], 0)
        self.assertTrue(session.redo())
        self.assertEqual(session.project["layers"][2]["x"], 1.0)
        session.edit(set_visibility(session.project, "image", False), "Hide plate")
        self.assertFalse(session.project["layers"][0]["visible"])
        session.edit(reorder_layer_cmd(session.project, "text", -1), "Reorder")
        self.assertEqual([l["id"] for l in session.project["layers"]],
                         ["image", "text", "group", "clip"])
        session.edit(delete_layer_cmd(session.project, "clip"), "Delete clip")
        self.assertFalse(any(l["id"] == "clip" for l in session.project["layers"]))
        self.assertTrue(session.undo())
        self.assertTrue(any(l["id"] == "clip" for l in session.project["layers"]))
        self.assertTrue(session.can_undo)
        self.assertTrue(session.can_redo)

    def test_session_sync_recomputes_dirty_against_saved_state(self):
        document = self.extended()
        session = StudioSession(document)
        changed = copy.deepcopy(document)
        changed["layers"][2]["x"] = 2.0
        self.assertTrue(session.sync(changed))
        self.assertFalse(session.sync(document))
        self.assertEqual(session.project["layers"][2]["x"], 0)

    def test_autosave_recovery(self):
        document = self.extended()
        autosave = Autosave(directory=self.directory / "autosave", interval=0)
        session = StudioSession(document, path=self.directory / "shot.frame.json", autosave=autosave)
        session.edit(transform_layer(document, "text", x=.5), "Move")
        path = session.note_autosave()
        self.assertIsNotNone(path)
        self.assertTrue(path.is_file())
        restored = session.recover()
        self.assertEqual(restored["layers"][2]["x"], .5)
        session.discard_recovery()
        self.assertFalse(session.recovery_available)

    def test_pure_helpers_do_not_mutate(self):
        document = self.extended()
        before = copy.deepcopy(document)
        insert_layer(document, {"id": "new", "name": "New", "kind": "text", "text": "x",
                                "visible": True, "opacity": 1, "depth": 0, "x": 0,
                                "y": 0, "scale": 1})
        delete_layer(document, "text")
        reorder_layer(document, "text", -1)
        self.assertEqual(document, before)


if __name__ == "__main__":
    unittest.main()
