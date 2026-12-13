import copy
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from fa.model import ProjectError, load_project, missing_assets, save_project, validate_project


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


if __name__ == "__main__":
    unittest.main()
