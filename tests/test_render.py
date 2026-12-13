from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from fa.render import ExportCancelled, Renderer, export_mp4, export_still, export_with_preset


class StageFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        bg = Image.new("RGBA", (160, 90), (30, 58, 95, 255))
        ImageDraw.Draw(bg).rectangle((0, 0, 5, 19), fill=(250, 10, 20, 255))
        bg.save(self.path / "bg.png")
        beam = Image.new("RGBA", bg.size)
        draw = ImageDraw.Draw(beam)
        draw.rectangle((65, 0, 87, 89), fill=(10, 24, 38, 255))
        draw.rectangle((99, 0, 105, 89), fill=(200, 50, 20, 128))
        beam.save(self.path / "beam.png")
        common = dict(visible=True, opacity=1, x=0, y=0, scale=1)
        self.project = dict(version=1, title="Fixture", duration=1, fps=8, camera=2,
                            layers=[
                                dict(common, id="bg", name="Street", kind="image",
                                     depth=0, path=str(self.path / "bg.png")),
                                dict(common, id="title", name="Letters", kind="text",
                                     depth=.3, text="ATELIER"),
                                dict(common, id="beam", name="Beam", kind="image",
                                     depth=1, path=str(self.path / "beam.png")),
                            ])

    def test_cpu_beam_occludes_title_top_left_is_upright_and_loop_closes(self):
        with Renderer("cpu") as r:
            img = r.render(self.project, 0, 320, 180)
            self.assertEqual(img.getpixel((150, 90)), (10, 24, 38))
            self.assertEqual(img.getpixel((3, 3)), (250, 10, 20))
            self.assertEqual(img.tobytes(), r.render(self.project, 1, 320, 180).tobytes())
            self.assertNotEqual(img.tobytes(), r.render(self.project, .25, 320, 180).tobytes())
            new = deepcopy(self.project)
            new["layers"].pop(2)
            back = r.render(new, 0, 320, 180)
            self.assertGreater(back.crop((130, 72, 174, 108)).getchannel("R").getextrema()[1], 180)

    def test_mask_opacity_and_portrait(self):
        mask = Image.new("L", (160, 90), 0)
        ImageDraw.Draw(mask).rectangle((80, 0, 159, 89), fill=255)
        mask.save(self.path / "mask.png")
        new = deepcopy(self.project)
        new["layers"].pop(1)
        new["layers"][-1]["mask_path"] = str(self.path / "mask.png")
        new["layers"][-1]["opacity"] = .5
        with Renderer("cpu") as r:
            img = r.render(new, 0, 100, 180)
            self.assertEqual(img.size, (100, 180))
            self.assertEqual(img.getpixel((30, 90)), (30, 58, 95))
            self.assertEqual(img.getpixel((60, 90)), (20, 41, 66))

    def test_gpu_layer_order_rgba_matches_cpu_at_interior_pixels(self):
        try:
            gpu = Renderer("gpu")
        except RuntimeError as error:
            self.skipTest(str(error))
        with gpu, Renderer("cpu") as cpu:
            cr = cpu.render(self.project, 0, 320, 180)
            gr = gpu.render(self.project, 0, 320, 180)
            self.assertIn("OpenGL", gpu.backend_name)
            for spot in ((0, 0), (54, 12), (149, 90), (201, 20), (300, 150)):
                self.assertTrue(all(abs(a-b) <= 2 for a, b in zip(cr.getpixel(spot), gr.getpixel(spot))), spot)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_real_atomic_h264_export_and_cancel(self):
        target = self.path / "take.mp4"
        progress = []
        export_mp4(self.project, target, 160, 90, progress.append, backend="cpu")
        out = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                       "-count_frames", "-show_streams", "-of", "json", str(target)])
        video = json.loads(out)["streams"][0]
        self.assertEqual((video["codec_name"], video["width"], video["height"]), ("h264", 160, 90))
        self.assertEqual((video["nb_read_frames"], video["avg_frame_rate"]), ("8", "8/1"))
        self.assertEqual(video["color_space"], "bt709")
        self.assertEqual(progress[-1], 1)
        self.assertEqual(progress, sorted(progress))
        before = target.read_bytes()
        stopped = threading.Event()
        with self.assertRaises(ExportCancelled):
            export_mp4(self.project, target, 160, 90, lambda _: stopped.set(), stopped, "cpu")
        self.assertEqual(before, target.read_bytes())
        self.assertEqual([], list(self.path.glob(".frame-atelier-*")))



class CacheInvalidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        Image.new("RGBA", (96, 54), (30, 58, 95, 255)).save(self.path / "bg.png")
        foreground = Image.new("RGBA", (96, 54), (200, 90, 40, 255))
        ImageDraw.Draw(foreground).rectangle((10, 10, 40, 40), fill=(20, 140, 210, 200))
        foreground.save(self.path / "fg.png")
        common = dict(visible=True, opacity=1, x=0, y=0, scale=1)
        self.project = dict(version=1, schema_version=2, title="Cache", duration=1, fps=8,
                            camera=0, layers=[
                                dict(common, id="bg", name="Background", kind="image",
                                     depth=0, path=str(self.path / "bg.png")),
                                dict(common, id="fg", name="Foreground", kind="image",
                                     depth=.4, path=str(self.path / "fg.png")),
                            ])

    def _base(self, renderer):
        renderer.clear_cache()
        return renderer.render(self.project, 0, 160, 90).tobytes()

    def test_every_pixel_property_invalidates_the_cache(self):
        def move_x(project):
            project["layers"][-1]["x"] = .12

        def move_y(project):
            project["layers"][-1]["y"] = .12

        def scale(project):
            project["layers"][-1]["scale"] = 1.3

        def rotate(project):
            project["layers"][-1]["rotation"] = 15

        def opacity(project):
            project["layers"][-1]["opacity"] = .4

        def blend(project):
            project["layers"][-1]["blend_mode"] = "multiply"

        def hide(project):
            project["layers"][-1]["visible"] = False

        def order(project):
            project["layers"].reverse()

        def blur(project):
            project["layers"][-1]["effects"] = {"blur": 2.0}

        def exposure(project):
            project["layers"][-1]["effects"] = {"exposure": .5}

        def tint(project):
            project["layers"][-1]["effects"] = {"tint": [1, .6, .4]}

        mutations = {"x": move_x, "y": move_y, "scale": scale, "rotation": rotate,
                     "opacity": opacity, "blend": blend, "visible": hide,
                     "z-order": order, "blur": blur, "exposure": exposure, "tint": tint}
        with Renderer("cpu") as renderer:
            for name, mutate in mutations.items():
                with self.subTest(property=name):
                    before = self._base(renderer)
                    altered = deepcopy(self.project)
                    mutate(altered)
                    after = renderer.render(altered, 0, 160, 90).tobytes()
                    self.assertNotEqual(before, after)
                    self.assertGreater(renderer.cache_stats()["misses"], 0)
                    self.assertEqual(after, renderer.render(altered, 0, 160, 90).tobytes())

    def test_text_content_and_font_style_change_pixels(self):
        project = deepcopy(self.project)
        project["layers"].append(dict(id="title", name="Title", kind="text",
                                      text="ATELIER", visible=True, opacity=1, depth=.3,
                                      x=0, y=0, scale=1))
        with Renderer("cpu") as renderer:
            first = renderer.render(project, 0, 320, 180).tobytes()
            changed = deepcopy(project)
            changed["layers"][-1]["text"] = "SIGNAL"
            second = renderer.render(changed, 0, 320, 180).tobytes()
        self.assertNotEqual(first, second)

    def test_zero_opacity_and_out_of_bounds_do_not_raise(self):
        project = deepcopy(self.project)
        project["layers"][-1]["opacity"] = 0
        project["layers"][0]["x"] = 99
        with Renderer("cpu") as renderer:
            image = renderer.render(project, 0, 160, 90)
        self.assertEqual(image.size, (160, 90))
        self.assertEqual(image.mode, "RGB")

    def test_jpeg_export_is_rgb_and_missing_ffmpeg_is_clean(self):
        with Renderer("cpu"):
            target = export_still(self.project, self.path / "still.jpg", 120, 68,
                                  backend="cpu")
        with Image.open(target) as image:
            self.assertEqual(image.mode, "RGB")
            self.assertEqual(image.format, "JPEG")
        with patch("fa.render.shutil.which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "FFmpeg is not installed"):
                export_mp4(self.project, self.path / "clip.mp4", 160, 90,
                           backend="cpu")


class ExtendedRenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        background = Image.new("RGBA", (96, 54), (30, 58, 95, 255))
        background.save(self.path / "bg.png")
        foreground = Image.new("RGBA", (96, 54), (200, 90, 40, 255))
        ImageDraw.Draw(foreground).rectangle((10, 10, 40, 40), fill=(20, 140, 210, 200))
        foreground.save(self.path / "fg.png")
        common = dict(visible=True, opacity=1, x=0, y=0, scale=1)
        self.project = dict(version=1, schema_version=2, title="Render", duration=1, fps=8,
                            camera=0, layers=[
                                dict(common, id="bg", name="Background", kind="image",
                                     depth=0, path=str(self.path / "bg.png")),
                                dict(common, id="fg", name="Foreground", kind="image",
                                     depth=.4, path=str(self.path / "fg.png")),
                            ])

    def test_render_is_deterministic_and_cache_reuses_unchanged_layers(self):
        with Renderer("cpu") as renderer:
            first = renderer.render(self.project, 0, 192, 108)
            keys = set(renderer._sprites.items)
            self.assertGreater(len(keys), 0)
            changed = deepcopy(self.project)
            changed["layers"][-1]["x"] = .12
            second = renderer.render(changed, 0, 192, 108)
            self.assertNotEqual(first.tobytes(), second.tobytes())
            self.assertTrue(keys & set(renderer._sprites.items),
                            "unchanged background sprite should stay cached")
            self.assertEqual(second.tobytes(), renderer.render(changed, 0, 192, 108).tobytes())

    def test_blend_modes_differ_and_are_deterministic(self):
        with Renderer("cpu") as renderer:
            normal = renderer.render(self.project, 0, 160, 90).tobytes()
            for mode in ("multiply", "screen", "overlay", "soft_light", "add"):
                with self.subTest(mode=mode):
                    altered = deepcopy(self.project)
                    altered["layers"][-1]["blend_mode"] = mode
                    output = renderer.render(altered, 0, 160, 90)
                    self.assertEqual(output.size, (160, 90))
                    self.assertNotEqual(output.tobytes(), normal)
                    self.assertEqual(output.tobytes(), renderer.render(altered, 0, 160, 90).tobytes())

    def test_effects_and_rotation(self):
        with Renderer("cpu") as renderer:
            altered = deepcopy(self.project)
            altered["layers"][-1]["effects"] = {
                "blur": 1.5, "exposure": .4, "tint": [1, .8, .6],
                "shadow": .4, "glow": .2}
            altered["layers"][-1]["rotation"] = 20
            image = renderer.render(altered, 0, 160, 90)
            self.assertEqual(image.size, (160, 90))
            self.assertEqual(image.tobytes(), renderer.render(altered, 0, 160, 90).tobytes())

    def test_still_export_sizes_and_formats(self):
        for name, size in (("land.png", (320, 180)), ("portrait.png", (180, 320)),
                           ("square.png", (200, 200))):
            with self.subTest(name=name):
                target = export_still(self.project, self.path / name, *size, backend="cpu")
                with Image.open(target) as image:
                    self.assertEqual(image.size, size)
        webp = export_still(self.project, self.path / "still.webp", 320, 180,
                            supersample=2, backend="cpu")
        with Image.open(webp) as image:
            self.assertEqual(image.size, (320, 180))
            self.assertEqual(image.format, "WEBP")
        jpeg = export_still(self.project, self.path / "still.jpg", 320, 180,
                            supersample=2, backend="cpu")
        with Image.open(jpeg) as image:
            self.assertEqual(image.size, (320, 180))
            self.assertEqual(image.format, "JPEG")

    def test_aspect_presets_supersampled(self):
        targets = {"16:9": (320, 180), "9:16": (180, 320),
                   "1:1": (200, 200), "4:5": (160, 200)}
        for preset, expected in targets.items():
            with self.subTest(preset=preset):
                name = preset.replace(":", "x") + ".png"
                target = export_with_preset(
                    self.project, self.path / name, preset,
                    long_edge=max(expected), supersample=2, backend="cpu")
                with Image.open(target) as image:
                    self.assertEqual(image.size, expected)
                    self.assertEqual(image.format, "PNG")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_video_layer_frame_extraction(self):
        clip = self.path / "clip.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "color=c=red:s=64x64:d=0.5:r=8",
                        "-pix_fmt", "yuv420p", str(clip)], check=True)
        project = deepcopy(self.project)
        project["layers"].append(dict(id="clip", name="Clip", kind="video", path=str(clip),
                                      visible=True, opacity=1, depth=0, x=0, y=0, scale=1,
                                      fps=8, loop_mode="loop", trim_in=0, trim_out=.5))
        with Renderer("cpu") as renderer:
            image = renderer.render(project, 0, 64, 64)
            red = image.getpixel((32, 32))
            self.assertGreater(red[0], 150)
            self.assertGreater(red[0], red[1] + 40)
            self.assertEqual(image.tobytes(), renderer.render(project, 0, 64, 64).tobytes())


if __name__ == "__main__":
    unittest.main()
