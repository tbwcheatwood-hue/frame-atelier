"""Group transforms, camera keys, text styling, mask controls and schema."""

from __future__ import annotations

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from PIL import Image

from fa.contracts import LAYER_DEFAULTS, normalize_project
from fa.model import ProjectError, validate_project
from fa.render import Renderer


def base_project(plate):
    return {
        "version": 1, "title": "Scene", "duration": 2, "fps": 10, "camera": 0,
        "layers": [dict(id="img", name="Img", kind="image", path=str(plate),
                        visible=True, opacity=1, depth=0, x=0, y=0, scale=1,
                        blend_mode="normal", effects={})],
    }


class GroupTransformTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.plate = self.directory / "plate.png"
        Image.new("RGBA", (20, 20), (255, 40, 40, 255)).save(self.plate)
        self.project = base_project(self.plate)

    def test_group_scale_offset_and_opacity_reach_the_child(self):
        group = dict(id="grp", name="Group", kind="group", visible=True,
                     opacity=.5, depth=0, x=.2, y=0, scale=2)
        child = dict(self.project["layers"][0], parent="grp")
        project = dict(self.project, layers=[group, child])
        with Renderer("cpu") as renderer:
            plans = list(renderer._plans(project, 0, 400, 200))
        self.assertEqual(len(plans), 1)
        _, _, rect, opacity, _ = plans[0]
        self.assertAlmostEqual(opacity, .5)
        self.assertAlmostEqual(rect[2], 800, delta=2)  # the stage width × 2
        centre = rect[0] + rect[2] / 2
        self.assertAlmostEqual(centre, 200 + .2 * 400, delta=2)

    def test_a_group_opacity_of_zero_hides_the_child(self):
        group = dict(id="grp", name="Group", kind="group", visible=True,
                     opacity=0, depth=0, x=0, y=0, scale=1)
        child = dict(self.project["layers"][0], parent="grp")
        project = dict(self.project, layers=[group, child])
        with Renderer("cpu") as renderer:
            self.assertEqual(list(renderer._plans(project, 0, 200, 100)), [])

    def test_group_keyframes_are_evaluated_for_children(self):
        group = dict(id="grp", name="Group", kind="group", visible=True,
                     opacity=1, depth=0, x=0, y=0, scale=1,
                     keyframes={"scale": [{"t": 0, "v": 1, "ease": "linear"},
                                          {"t": 2, "v": 3, "ease": "linear"}]})
        child = dict(self.project["layers"][0], parent="grp")
        project = dict(self.project, layers=[group, child])
        with Renderer("cpu") as renderer:
            early = list(renderer._plans(project, 0, 200, 100))[0][2]
            late = list(renderer._plans(project, 2, 200, 100))[0][2]
        self.assertGreater(late[2], early[2] * 2.5)


class CameraKeyTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.plate = Path(work.name) / "plate.png"
        Image.new("RGBA", (20, 20), (30, 60, 120, 255)).save(self.plate)

    def test_camera_keys_move_a_depth_layer(self):
        project = base_project(self.plate)
        project["layers"][0]["depth"] = .5
        project["camera_keys"] = [{"t": 0, "v": 0, "ease": "linear"},
                                  {"t": 1, "v": 2, "ease": "linear"},
                                  {"t": 2, "v": 0, "ease": "linear"}]
        with Renderer("cpu") as renderer:
            start = list(renderer._plans(project, 0, 320, 180))[0][2]
            middle = list(renderer._plans(project, .5, 320, 180))[0][2]
        self.assertNotAlmostEqual(start[0], middle[0], places=1)

    def test_camera_keys_are_validated(self):
        project = base_project(self.plate)
        project["camera_keys"] = [{"t": 1, "v": 1, "ease": "linear"},
                                  {"t": 1, "v": 2, "ease": "linear"}]
        with self.assertRaises(ProjectError):
            validate_project(project)
        project["camera_keys"] = [{"t": 0, "v": 1, "ease": "bounce"}]
        with self.assertRaises(ProjectError):
            validate_project(project)


class TextStyleTests(unittest.TestCase):
    def layer(self, **changes):
        data = dict(id="title", name="Title", kind="text", text="ONE\nTITLE",
                    visible=True, opacity=1, depth=0, x=0, y=0, scale=1)
        data.update(changes)
        return data

    def test_size_changes_the_text_plate(self):
        with Renderer("cpu") as renderer:
            small = renderer._source(self.layer(text_size=1.0))[1]
            large = renderer._source(self.layer(text_size=2.0))[1]
            mono = renderer._source(self.layer(text_font="mono"))[1]
        self.assertGreater(large.width, small.width)
        self.assertGreater(large.height, small.height)
        self.assertNotEqual(mono.tobytes(), small.tobytes())

    def test_alignment_and_colour_change_the_pixels(self):
        with Renderer("cpu") as renderer:
            left = renderer._source(self.layer(text_align="left"))[1]
            right = renderer._source(self.layer(text_align="right"))[1]
            gold = renderer._source(self.layer(text_color="#f8daa5"))[1]
            red = renderer._source(self.layer(text_color="#ff0000"))[1]
        self.assertNotEqual(left.tobytes(), right.tobytes())
        self.assertNotEqual(gold.tobytes(), red.tobytes())

    def test_text_style_is_validated(self):
        project = base_project(self.plate_of_text())
        for change in ({"text_font": "comic"}, {"text_size": 9},
                       {"text_align": "justify"}, {"text_color": "red"},
                       {"text_outline": 30}):
            with self.subTest(change=change):
                candidate = deepcopy(project)
                candidate["layers"].append(self.layer(**change))
                with self.assertRaises(ProjectError):
                    validate_project(candidate)

    def plate_of_text(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        plate = Path(work.name) / "plate.png"
        Image.new("RGBA", (20, 20), (255, 255, 255, 255)).save(plate)
        return plate


class MaskControlTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.plate = Path(work.name) / "edge.png"
        image = Image.new("RGBA", (20, 20), (0, 0, 0, 0))
        image.paste((255, 255, 255, 255), (0, 0, 10, 20))
        image.save(self.plate)

    def test_invert_flips_the_alpha(self):
        project = base_project(self.plate)
        with Renderer("cpu") as renderer:
            normal = renderer._source(project["layers"][0])[1]
            inverted = renderer._source(
                dict(project["layers"][0], mask_invert=True))[1]
        self.assertEqual(normal.getchannel("A").getpixel((2, 10)), 255)
        self.assertEqual(inverted.getchannel("A").getpixel((2, 10)), 0)
        self.assertEqual(inverted.getchannel("A").getpixel((17, 10)), 255)

    def test_feather_softens_the_mask_edge(self):
        project = base_project(self.plate)
        with Renderer("cpu") as renderer:
            soft = renderer._source(
                dict(project["layers"][0], mask_feather=3.0))[1]
        alpha = soft.getchannel("A")
        self.assertGreater(alpha.getpixel((10, 10)), 0)
        self.assertLess(alpha.getpixel((10, 10)), 255)

    def test_mask_and_audio_fields_are_validated(self):
        project = base_project(self.plate)
        for change in ({"mask_feather": 65}, {"mask_invert": 1},
                       {"mask_polygon": [[0, 0], [1, 1]]},
                       {"mask_polygon": [[0, 0], [1, 1], [2, 0]]},
                       {"audio_volume": 3}, {"audio_fade": 11}):
            with self.subTest(change=change):
                candidate = deepcopy(project)
                candidate["layers"][0].update(change)
                with self.assertRaises(ProjectError):
                    validate_project(candidate)

    def test_mask_polygon_is_accepted_and_migrated(self):
        project = base_project(self.plate)
        project["layers"][0]["mask_polygon"] = [[0, 0], [1, 0], [1, 1]]
        validate_project(project)
        migrated = normalize_project(project)
        self.assertEqual(migrated["camera_keys"], [])
        self.assertEqual(migrated["layers"][0]["text_font"],
                         LAYER_DEFAULTS["text_font"])


if __name__ == "__main__":
    unittest.main()
