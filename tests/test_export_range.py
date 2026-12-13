"""Export in/out ranges and saved range presets. Real FFmpeg when available."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from fa.config import AppConfig
from fa.render import export_range, export_video


def scene(path, duration=1.0, fps=8):
    return {
        "version": 1, "title": "Range", "duration": duration, "fps": fps, "camera": 0,
        "layers": [dict(id="bg", name="BG", kind="image", path=str(path),
                        visible=True, opacity=1, depth=0, x=0, y=0, scale=1)],
    }


def probe_duration(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        text=True, timeout=30)
    return float(out.strip())


class RangeValidationTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.image = self.directory / "plate.png"
        Image.new("RGB", (32, 18), (20, 40, 60)).save(self.image)
        self.project = scene(self.image)

    def test_full_project_range(self):
        self.assertEqual(export_range(self.project, 0, None), (0.0, 1.0))
        self.assertEqual(export_range(self.project, None, None), (0.0, 1.0))

    def test_end_is_clamped_to_duration(self):
        self.assertEqual(export_range(self.project, 0.25, 99), (0.25, 1.0))
        self.assertEqual(export_range(self.project, 0, 99), (0.0, 1.0))

    def test_bad_ranges_raise(self):
        for name, args in {
            "empty": (0, 0),
            "reversed": (0.8, 0.2),
            "negative start": (-0.1, 0.5),
            "start past end": (1.0, None),
            "start past duration": (2.0, 3.0),
            "nan end": (0, float("nan")),
        }.items():
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    export_range(self.project, *args)

    def test_export_rejects_bad_range_before_ffmpeg(self):
        target = self.directory / "bad.mp4"
        with self.assertRaisesRegex(ValueError, "after the start"):
            export_video(self.project, str(target), 96, 54, start=0.5, end=0.2)
        self.assertFalse(target.exists())


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "FFmpeg and ffprobe are required")
class RangeEncodeTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.image = self.directory / "plate.png"
        Image.new("RGB", (32, 18), (205, 120, 40)).save(self.image)
        self.project = scene(self.image)

    def test_mid_range_export_duration(self):
        target = self.directory / "range.mp4"
        export_video(self.project, str(target), 96, 54, start=0.25, end=0.75)
        self.assertTrue(target.is_file() and target.stat().st_size > 300)
        self.assertAlmostEqual(probe_duration(target), 0.5, delta=0.15)

    def test_full_project_export_is_unchanged(self):
        target = self.directory / "full.mp4"
        export_video(self.project, str(target), 96, 54)
        self.assertAlmostEqual(probe_duration(target), 1.0, delta=0.15)

    def test_webm_and_gif_take_the_same_range(self):
        webm = self.directory / "range.webm"
        export_video(self.project, str(webm), 96, 54, start=0.5, end=0.75)
        self.assertAlmostEqual(probe_duration(webm), 0.25, delta=0.15)

    def test_progress_covers_only_the_range(self):
        target = self.directory / "progress.mp4"
        seen = []
        export_video(self.project, str(target), 96, 54, start=0.25, end=0.5,
                     progress=seen.append)
        self.assertTrue(seen)
        self.assertEqual(seen[-1], 1.0)
        self.assertAlmostEqual(probe_duration(target), 0.25, delta=0.15)


class PresetTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.path = self.directory / "config.json"
        self.config = AppConfig(path=self.path)

    def test_save_load_and_delete_presets(self):
        self.config.set_export_ranges([
            {"name": "Teaser", "start": 0.5, "end": 2.0, "format": "mp4"},
            {"name": "Social", "start": 2.0, "end": 6.0, "format": "webm"},
        ])
        self.config.save()
        loaded = AppConfig(path=self.path)
        ranges = loaded.export_ranges()
        self.assertEqual([entry["name"] for entry in ranges], ["Teaser", "Social"])
        self.assertEqual(ranges[1]["format"], "webm")

        loaded.set_export_ranges([entry for entry in ranges if entry["name"] != "Teaser"])
        loaded.save()
        again = AppConfig(path=self.path)
        self.assertEqual([entry["name"] for entry in again.export_ranges()], ["Social"])

    def test_bad_entries_are_dropped_and_format_defaults(self):
        self.config.set_export_ranges([
            {"name": "ok", "start": 0, "end": 1, "format": "tiff"},
            {"name": "", "start": 0, "end": 1},
            {"name": "backwards", "start": 2, "end": 1},
            {"name": "nan", "start": 0, "end": float("nan")},
            "nope",
        ])
        ranges = self.config.export_ranges()
        self.assertEqual(len(ranges), 1)
        self.assertEqual(ranges[0]["format"], "mp4")

    def test_old_config_file_is_tolerated(self):
        self.path.write_text(json.dumps({
            "repos": {"github_token": "t"},
            "export_ranges": "not a list",
        }), encoding="utf-8")
        config = AppConfig(path=self.path)
        self.assertEqual(config.export_ranges(), [])
        self.assertEqual(config.repo_settings()["github_token"], "t")

    def test_missing_config_is_empty(self):
        self.assertEqual(AppConfig(path=self.directory / "missing.json").export_ranges(), [])


if __name__ == "__main__":
    unittest.main()
