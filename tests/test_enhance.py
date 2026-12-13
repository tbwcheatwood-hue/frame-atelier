"""Upscale and frame interpolation for finished clips. No network."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from fa.gen.base import BackendError
from fa.gen.enhance import enhance_clip, plan_enhance, probe_clip

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def make_clip(path, width=160, height=90, fps=8, seconds=1.0):
    subprocess.run(
        [FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i",
         f"testsrc2=size={width}x{height}:rate={fps}:duration={seconds}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "30",
         "-pix_fmt", "yuv420p", str(path)],
        check=True, timeout=120)


@unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg and ffprobe are required")
class EnhanceTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.clip = self.directory / "clip.mp4"
        make_clip(self.clip)

    def test_probe_reads_size_and_rate(self):
        info = probe_clip(self.clip)
        self.assertEqual((info["width"], info["height"]), (160, 90))
        self.assertAlmostEqual(info["fps"], 8.0, delta=0.1)
        self.assertGreaterEqual(info["frames"], 7)
        self.assertAlmostEqual(info["duration"], 1.0, delta=0.2)

    def test_upscale_doubles_dimensions_and_keeps_the_source(self):
        before = self.clip.read_bytes()
        out = enhance_clip(self.clip, scale=2.0)
        self.assertTrue(out.is_file())
        self.assertNotEqual(out, self.clip)
        self.assertEqual(self.clip.read_bytes(), before)
        info = probe_clip(out)
        self.assertEqual((info["width"], info["height"]), (320, 180))
        self.assertIn("_2x", out.stem)

    def test_interpolation_raises_the_frame_rate(self):
        out = enhance_clip(self.clip, fps=16)
        info = probe_clip(out)
        self.assertAlmostEqual(info["fps"], 16.0, delta=0.2)
        self.assertGreaterEqual(info["frames"], 12)
        self.assertLessEqual(info["frames"], 20)
        self.assertIn("16fps", out.stem)

    def test_combined_upscale_and_interpolation(self):
        out = enhance_clip(self.clip, scale=2.0, fps=16)
        info = probe_clip(out)
        self.assertEqual((info["width"], info["height"]), (320, 180))
        self.assertAlmostEqual(info["fps"], 16.0, delta=0.2)
        self.assertIn("2x_16fps", out.stem)

    def test_plan_rejects_invalid_options(self):
        for scale in (0.5, 0.0, 5.0):
            with self.subTest(scale=scale):
                with self.assertRaises(ValueError):
                    plan_enhance(self.clip, scale=scale)
        with self.assertRaises(ValueError):
            plan_enhance(self.clip, fps=8)
        with self.assertRaises(ValueError):
            plan_enhance(self.clip, fps=4)
        with self.assertRaises(ValueError):
            plan_enhance(self.clip)
        self.assertEqual(plan_enhance(self.clip, scale=2)["width"], 320)

    def test_plan_rejects_a_result_above_the_pixel_cap(self):
        big = self.directory / "big.mp4"
        make_clip(big, width=1600, height=900, fps=8, seconds=0.2)
        with self.assertRaises(ValueError):
            plan_enhance(big, scale=4.0)

    def test_unsupported_suffix_and_missing_input(self):
        odd = self.directory / "clip.mkv"
        odd.write_bytes(self.clip.read_bytes())
        with self.assertRaises(ValueError):
            enhance_clip(odd, scale=2.0)
        with self.assertRaises(BackendError):
            enhance_clip(self.directory / "gone.mp4", scale=2.0)
        with self.assertRaises(BackendError):
            enhance_clip(self.directory / "gone2.mp4", scale=2.0)

    def test_an_existing_output_is_never_replaced(self):
        first = enhance_clip(self.clip, scale=2.0)
        second = enhance_clip(self.clip, scale=2.0)
        self.assertTrue(first.is_file())
        self.assertTrue(second.is_file())
        self.assertNotEqual(first, second)

    def test_output_folder_is_created(self):
        out = enhance_clip(self.clip, fps=16, out_dir=self.directory / "enhanced")
        self.assertEqual(out.parent, self.directory / "enhanced")
        self.assertTrue(out.is_file())


if __name__ == "__main__":
    unittest.main()
