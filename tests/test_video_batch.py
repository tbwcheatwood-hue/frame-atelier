"""Batched video-layer decoding and cache bounds in the renderer."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from fa import render as render_module
from fa.render import Renderer, export_mp4

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
if not HAVE_FFMPEG:  # pragma: no cover - depends on the machine
    raise unittest.SkipTest("FFmpeg and ffprobe are required")


class DecodeCounter:
    """Record FFmpeg decode invocations made through subprocess.run."""

    def __init__(self):
        self._real = subprocess.run
        self.calls: list[list[str]] = []

    def __call__(self, args, *extra, **kwargs):
        command = [str(item) for item in args] if isinstance(args, (list, tuple)) else []
        if command and Path(command[0]).name == "ffmpeg":
            self.calls.append(command)
        return self._real(args, *extra, **kwargs)

    @property
    def batch_calls(self):
        return [call for call in self.calls if "rawvideo" in call]

    @property
    def single_calls(self):
        return [call for call in self.calls if "rawvideo" not in call]


class VideoBatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.clip = self.path / "clip.mp4"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc2=s=160x90:r=8:d=1",
             "-pix_fmt", "yuv420p", str(self.clip)], check=True)
        self.project = {
            "version": 1, "schema_version": 2, "title": "Batch",
            "duration": 1.0, "fps": 8, "camera": 0,
            "layers": [dict(id="clip", name="Clip", kind="video",
                            path=str(self.clip), visible=True, opacity=1,
                            depth=0, x=0, y=0, scale=1, fps=8,
                            loop_mode="loop", trim_in=0, trim_out=1.0)],
        }

    def _layer(self, **changes):
        layer = dict(self.project["layers"][0])
        layer.update(changes)
        return layer

    def test_export_of_eight_frames_uses_one_batch(self):
        target = self.path / "out.mp4"
        counter = DecodeCounter()
        with patch.object(render_module.subprocess, "run", counter):
            export_mp4(self.project, target, 160, 90, backend="cpu")
        # Eight frames, one decoder run.  The asset check happens before
        # batching is enabled and uses the single-frame path.
        self.assertEqual(len(counter.batch_calls), 1,
                         f"expected one batch decode, got {len(counter.batch_calls)}")
        self.assertLess(len(counter.batch_calls), 8)
        info = json.loads(subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
             "-show_streams", "-of", "json", str(target)]))["streams"][0]
        self.assertEqual((info["width"], info["height"]), (160, 90))
        self.assertEqual(info["nb_read_frames"], "8")

    def test_preview_mode_decodes_one_frame_per_render(self):
        counter = DecodeCounter()
        with Renderer("cpu") as renderer:
            with patch.object(render_module.subprocess, "run", counter):
                images = [renderer.render(self.project, moment, 64, 36)
                          for moment in (0, .125, .25, .375)]
        self.assertEqual(len(counter.single_calls), 4)
        self.assertEqual(counter.batch_calls, [])
        self.assertEqual(len({image.tobytes() for image in images}), 4,
                         "each moment must decode its own frame")

    def test_loop_modes_render_and_reuse_cached_frames(self):
        for mode in ("loop", "pingpong", "once"):
            with self.subTest(mode=mode):
                project = dict(self.project, duration=2.0,
                               layers=[self._layer(loop_mode=mode)])
                counter = DecodeCounter()
                with Renderer("cpu") as renderer:
                    renderer.batch_video = True
                    with patch.object(render_module.subprocess, "run", counter):
                        first = renderer.render(project, .3, 64, 36)
                        batches = len(counter.batch_calls)
                        second = renderer.render(project, .3, 64, 36)
                    self.assertGreaterEqual(batches, 1)
                    self.assertEqual(len(counter.batch_calls), batches,
                                     "a repeated moment must hit the cache")
                    self.assertEqual(second.tobytes(), first.tobytes())
                    for moment in (0.0, .7, 1.4, 1.9):
                        image = renderer.render(project, moment, 64, 36)
                        self.assertEqual((image.size, image.mode), ((64, 36), "RGB"))

    def test_video_cache_and_window_record_stay_bounded(self):
        project = dict(self.project, duration=4.0,
                       layers=[self._layer(loop_mode="loop")])
        with Renderer("cpu") as renderer:
            renderer.batch_video = True
            for step in range(30):
                image = renderer.render(project, step * .1, 160, 90)
                self.assertEqual(image.size, (160, 90))
            self.assertLessEqual(renderer._videos.used, render_module._CACHE)
            self.assertEqual(len(renderer._video_windows), 1)
            windows = next(iter(renderer._video_windows.values()))
            self.assertLessEqual(len(windows), render_module._VIDEO_WINDOWS_PER_CLIP)

    def test_local_time_mapping_handles_loop_pingpong_and_once(self):
        common = dict(fps=8, trim_in=0, trim_out=1.0)
        loop, _ = Renderer._video_local(dict(common, loop_mode="loop"), 1.25, 1.0)
        ping, _ = Renderer._video_local(dict(common, loop_mode="pingpong"), 1.25, 1.0)
        once, trim_in = Renderer._video_local(dict(common, loop_mode="once"), 1.25, 1.0)
        self.assertAlmostEqual(loop, .25, places=6)
        self.assertAlmostEqual(ping, .75, places=6)
        self.assertAlmostEqual(once, .875, places=6)
        self.assertEqual(trim_in, 0)
        trimmed, trim_in = Renderer._video_local(
            dict(common, trim_in=.5, trim_out=1.0, loop_mode="once"), 2.0, 1.0)
        self.assertAlmostEqual(trimmed, .375, places=6)
        self.assertEqual(trim_in, .5)

    def test_batch_falls_back_to_one_frame_without_probe_details(self):
        with Renderer("cpu") as renderer:
            renderer.batch_video = True
            counter = DecodeCounter()
            with patch.object(Renderer, "_video_info",
                              return_value={"duration": None, "width": 0, "height": 0}):
                with patch.object(render_module.subprocess, "run", counter):
                    image = renderer.render(self.project, 0, 64, 36)
        self.assertEqual(image.size, (64, 36))
        self.assertEqual(counter.batch_calls, [])
        self.assertEqual(len(counter.single_calls), 1)


if __name__ == "__main__":
    unittest.main()
