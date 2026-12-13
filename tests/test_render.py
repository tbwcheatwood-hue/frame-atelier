from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest

from PIL import Image, ImageDraw

from fa.render import ExportCancelled, Renderer, export_mp4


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


if __name__ == "__main__":
    unittest.main()
