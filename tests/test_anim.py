"""Keyframe evaluation, validation and render-cache tests. No network."""

from __future__ import annotations

import copy
import math
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from fa.anim import (animated, clamp_value, ease_ratio, evaluate_track,
                     has_animation, normalize_track, project_tracks, set_track,
                     track_for)
from fa.model import ProjectError, load_project, save_project, validate_project
from fa.render import Renderer


def scene(path):
    shared = {"visible": True, "opacity": 1, "depth": 0, "x": 0, "y": 0, "scale": 1}
    return {
        "version": 1, "title": "Keyed", "duration": 4, "fps": 10, "camera": 0,
        "layers": [
            dict(shared, id="plate", name="Plate", kind="image", path=str(path)),
            dict(shared, id="label", name="Label", kind="text", text="KEYED"),
        ],
    }


class EaseTests(unittest.TestCase):
    def test_endpoints_and_midpoints(self):
        for ease in ("linear", "ease_in", "ease_out", "ease_in_out"):
            with self.subTest(ease=ease):
                self.assertAlmostEqual(ease_ratio(ease, 0), 0.0)
                self.assertAlmostEqual(ease_ratio(ease, 1), 1.0)
        self.assertAlmostEqual(ease_ratio("linear", .25), .25)
        self.assertAlmostEqual(ease_ratio("ease_in", .5), .25)
        self.assertAlmostEqual(ease_ratio("ease_out", .5), .75)
        self.assertAlmostEqual(ease_ratio("ease_in_out", .5), .5)
        self.assertAlmostEqual(ease_ratio("ease_in_out", .25), .15625)
        self.assertAlmostEqual(ease_ratio("ease_in", -.5), 0.0)
        self.assertAlmostEqual(ease_ratio("ease_in", 2), 1.0)

    def test_unknown_ease_is_linear(self):
        self.assertAlmostEqual(ease_ratio("wobble", .3), .3)


class EvaluateTests(unittest.TestCase):
    def track(self):
        return [{"t": 0, "v": 0, "ease": "linear"},
                {"t": 2, "v": 10, "ease": "linear"},
                {"t": 4, "v": 4, "ease": "linear"}]

    def test_holds_before_and_after(self):
        self.assertEqual(evaluate_track(self.track(), -3), 0)
        self.assertEqual(evaluate_track(self.track(), 9), 4)
        self.assertEqual(evaluate_track(self.track(), 0), 0)
        self.assertEqual(evaluate_track(self.track(), 4), 4)

    def test_interpolates_inside_each_segment(self):
        self.assertAlmostEqual(evaluate_track(self.track(), 1), 5)
        self.assertAlmostEqual(evaluate_track(self.track(), 3), 7)
        self.assertAlmostEqual(evaluate_track(self.track(), .5), 2.5)

    def test_start_key_ease_controls_the_segment(self):
        track = [{"t": 0, "v": 0, "ease": "ease_in"},
                 {"t": 1, "v": 1, "ease": "linear"}]
        self.assertLess(evaluate_track(track, .5), .5)
        eased_out = [{"t": 0, "v": 0, "ease": "ease_out"},
                     {"t": 1, "v": 1, "ease": "linear"}]
        self.assertGreater(evaluate_track(eased_out, .5), .5)

    def test_single_key_and_empty_track(self):
        self.assertEqual(evaluate_track([{"t": 1, "v": .4}], 0), .4)
        self.assertEqual(evaluate_track([], 1, .7), .7)
        self.assertEqual(evaluate_track(None, 1, .2), .2)

    def test_bad_entries_are_ignored(self):
        track = [{"t": "x", "v": 1}, {"t": 1, "v": float("nan")},
                 {"t": 2, "v": 3, "ease": "linear"}]
        self.assertEqual(evaluate_track(track, 0), 3)
        self.assertEqual(evaluate_track(track, 5), 3)


class NormalizeTests(unittest.TestCase):
    def test_sorts_dedupes_and_clamps(self):
        track = normalize_track([
            {"t": 2, "v": 2, "ease": "linear"},
            {"t": 0, "v": 1, "ease": "linear"},
            {"t": 2, "v": 5, "ease": "ease_in"},
            {"t": -4, "v": 9, "ease": "linear"},
            {"t": 900, "v": 8, "ease": "linear"},
            {"t": 3, "v": "bad"},
            "nope",
        ])
        self.assertEqual([entry["t"] for entry in track], [0.0, 2.0, 600.0])
        self.assertEqual(track[1], {"t": 2.0, "v": 5.0, "ease": "ease_in"})
        self.assertEqual(track[0]["v"], 9.0)

    def test_limit_and_bad_ease_fallback(self):
        track = normalize_track([{"t": index, "v": index, "ease": "warp"}
                                 for index in range(300)])
        self.assertEqual(len(track), 256)
        self.assertEqual(track[0]["ease"], "ease_in_out")
        self.assertEqual(track[-1]["t"], 255.0)

    def test_project_tracks_and_has_animation(self):
        layer = {"keyframes": {"x": [{"t": 0, "v": 1}], "z": [{"t": 0, "v": 1}],
                               "y": []}}
        self.assertEqual(list(project_tracks(layer)), ["x"])
        self.assertTrue(has_animation(layer))
        self.assertFalse(has_animation({"keyframes": {}}))
        self.assertFalse(has_animation({}))
        self.assertEqual(track_for(layer, "y"), [])

    def test_clamp_value(self):
        self.assertEqual(clamp_value("opacity", 4), 1.0)
        self.assertEqual(clamp_value("opacity", "bad"), 0.0)
        self.assertEqual(clamp_value("rotation", -900), -180.0)
        self.assertEqual(clamp_value("scale", 0), 0.05)


class AnimatedTests(unittest.TestCase):
    def test_no_tracks_returns_same_object(self):
        layer = {"x": 1, "opacity": 1}
        self.assertIs(animated(layer, 2), layer)

    def test_tracks_override_only_keyed_props(self):
        layer = {"x": 0, "y": .2, "scale": 1, "opacity": 1,
                 "keyframes": {"x": [{"t": 0, "v": -1}, {"t": 2, "v": 1}],
                               "opacity": [{"t": 0, "v": 1}, {"t": 2, "v": 0}]}}
        middle = animated(layer, 1)
        self.assertAlmostEqual(middle["x"], 0)
        self.assertAlmostEqual(middle["opacity"], .5)
        self.assertEqual(middle["y"], .2)
        self.assertEqual(layer["x"], 0)
        self.assertEqual(layer["opacity"], 1)

    def test_set_track_add_replace_and_remove(self):
        layer = {"keyframes": {"x": [{"t": 0, "v": 0}]}}
        updated = set_track(layer, "x", [{"t": 0, "v": 1}, {"t": 1, "v": 2}])
        self.assertEqual(len(updated["x"]), 2)
        self.assertIn("x", layer["keyframes"])
        self.assertEqual(set_track(layer, "x", []), {})
        with self.assertRaises(ValueError):
            set_track(layer, "blur", [])


class ModelKeyframeTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.path = self.directory / "plate.png"
        self.path.write_bytes(b"not decoded by model")
        self.document = scene(self.path)

    def test_round_trip_and_migrate_keep_keys(self):
        self.document["layers"][0]["keyframes"] = {
            "x": [{"t": 0, "v": -0.5, "ease": "ease_in_out"},
                  {"t": 2, "v": 0.5, "ease": "linear"}],
            "opacity": [{"t": 0, "v": 1, "ease": "ease_out"},
                        {"t": 4, "v": 0, "ease": "linear"}],
        }
        project_path = self.directory / "keyed.frame.json"
        save_project(self.document, project_path)
        loaded = load_project(project_path)
        self.assertEqual(loaded["layers"][0]["keyframes"]["x"][1]["v"], 0.5)

    def test_validation_rejects_bad_key_data(self):
        cases = {
            "unknown property": {"z": [{"t": 0, "v": 1}]},
            "not a list": {"x": {"t": 0, "v": 1}},
            "empty track": {"x": []},
            "missing time": {"x": [{"v": 1}]},
            "decreasing time": {"x": [{"t": 2, "v": 1}, {"t": 2, "v": 2}]},
            "bad ease": {"x": [{"t": 0, "v": 1, "ease": "warp"}]},
            "opacity range": {"opacity": [{"t": 0, "v": 2}]},
            "scale range": {"scale": [{"t": 0, "v": 0}]},
        }
        for name, keyframes in cases.items():
            with self.subTest(name=name):
                document = copy.deepcopy(self.document)
                document["layers"][0]["keyframes"] = keyframes
                with self.assertRaises(ProjectError):
                    validate_project(document)

    def test_validation_rejects_too_many_keys_and_bad_container(self):
        document = copy.deepcopy(self.document)
        document["layers"][0]["keyframes"] = {
            "x": [{"t": index / 2, "v": 0} for index in range(257)]}
        with self.assertRaisesRegex(ProjectError, "at most"):
            validate_project(document)
        document["layers"][0]["keyframes"] = ["x"]
        with self.assertRaisesRegex(ProjectError, "expected an object"):
            validate_project(document)

    def test_legacy_document_without_keys_still_loads(self):
        validate_project(self.document)
        self.assertEqual(load_project(self._write()), self.document)

    def _write(self):
        path = self.directory / "legacy.frame.json"
        save_project(self.document, path)
        return path


class RenderKeyframeTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        background = Image.new("RGBA", (80, 45), (12, 40, 70, 255))
        background.save(self.directory / "bg.png")
        beam = Image.new("RGBA", (80, 45), (0, 0, 0, 0))
        ImageDraw.Draw(beam).rectangle((0, 0, 9, 44), fill=(240, 20, 30, 255))
        beam.save(self.directory / "beam.png")
        shared = {"visible": True, "opacity": 1, "x": 0, "y": 0, "scale": 1}
        self.project = {
            "version": 1, "title": "Slide", "duration": 2, "fps": 10, "camera": 0,
            "layers": [
                dict(shared, id="bg", name="BG", kind="image", depth=0,
                     path=str(self.directory / "bg.png")),
                dict(shared, id="beam", name="Beam", kind="image", depth=0,
                     path=str(self.directory / "beam.png"),
                     keyframes={"x": [{"t": 0, "v": 0.0, "ease": "linear"},
                                      {"t": 2, "v": 0.25, "ease": "linear"}]}),
            ],
        }

    def test_motion_changes_pixels_and_samples_the_time(self):
        with Renderer("cpu") as renderer:
            start = renderer.render(self.project, 0, 320, 180)
            middle = renderer.render(self.project, 1, 320, 180)
            end = renderer.render(self.project, 2, 320, 180)
            again = renderer.render(self.project, 0, 320, 180)
        self.assertEqual(start.getpixel((20, 90)), (240, 20, 30))
        self.assertEqual(middle.getpixel((20, 90)), (12, 40, 70))
        self.assertEqual(end.getpixel((100, 90)), (240, 20, 30))
        self.assertEqual(middle.getpixel((100, 90)), (12, 40, 70))
        self.assertEqual(start.tobytes(), again.tobytes())
        self.assertNotEqual(start.tobytes(), middle.tobytes())
        self.assertNotEqual(middle.tobytes(), end.tobytes())

    def test_time_is_part_of_the_sprite_cache_key(self):
        layer = {"kind": "image", "blend_mode": "normal", "opacity": 1,
                 "rotation": 0, "effects": {}}
        image = Image.new("RGBA", (20, 20), (200, 30, 40, 255))
        with Renderer("cpu") as renderer:
            first = renderer._prepare_sprite("src", image, (0, 0, 20, 20), 1,
                                             layer, 40, 40, 0.25)
            renderer._prepare_sprite("src", image, (0, 0, 20, 20), 1,
                                     layer, 40, 40, 0.5)
            misses = renderer.cache_stats()["misses"]
            renderer._prepare_sprite("src", image, (0, 0, 20, 20), 1,
                                     layer, 40, 40, 0.25)
        self.assertIsNotNone(first)
        self.assertEqual(misses, 2)
        self.assertEqual(renderer.cache_stats()["hits"], 1)

    def test_animated_layer_needs_cpu(self):
        with Renderer("cpu") as renderer:
            self.assertTrue(renderer._needs_cpu(self.project))


if __name__ == "__main__":
    unittest.main()
