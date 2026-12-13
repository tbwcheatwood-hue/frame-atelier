"""Parallel segment export: frame count, joins, validation and cancel."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from PIL import Image

from fa.contracts import SCHEMA_VERSION
from fa.export_parallel import export_parallel
from fa.render import ExportCancelled

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def probe(path):
    raw = subprocess.check_output(
        [FFPROBE, "-v", "error", "-select_streams", "v:0", "-count_frames",
         "-show_streams", "-of", "json", str(path)])
    stream = json.loads(raw)["streams"][0]
    return {
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "frames": int(stream.get("nb_read_frames") or 0),
        "duration": float(stream.get("duration") or 0.0),
    }


def frame_centre_x(path, index, width):
    """Average x of the bright red pixels in one decoded frame."""
    raw = subprocess.check_output(
        [FFMPEG, "-v", "error", "-i", str(path), "-vf",
         f"select=eq(n\\,{index})", "-frames:v", "1",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
    xs = [position % width for position, (red, green, _) in
          enumerate(zip(raw[0::3], raw[1::3], raw[2::3]))
          if red > 150 and green < 90]
    if not xs:
        raise AssertionError("the red square was not found in the frame")
    return sum(xs) / len(xs)


def make_project(directory: Path, frames_seconds=1.0, fps=30, audio=None):
    plate = directory / "plate.png"
    image = Image.new("RGB", (160, 90), (30, 90, 140))
    image.save(plate)
    project = {
        "version": 1, "schema_version": SCHEMA_VERSION, "title": "Parallel",
        "duration": frames_seconds, "fps": fps, "camera": 0,
        "layers": [dict(id="plate", name="Plate", kind="image", path=str(plate),
                        visible=True, opacity=1, depth=0, x=0, y=0, scale=1)],
    }
    if audio is not None:
        project["audio"] = audio
    return project


@unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg and ffprobe are required")
class ParallelExportTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)

    def test_two_workers_match_one_worker_frame_count(self):
        project = make_project(self.directory, frames_seconds=1.0, fps=30)
        single = self.directory / "single.mp4"
        parallel = self.directory / "parallel.mp4"
        start = time.monotonic()
        export_parallel(project, single, 160, 90, workers=1, backend="cpu")
        single_seconds = time.monotonic() - start
        start = time.monotonic()
        export_parallel(project, parallel, 160, 90, workers=2, backend="cpu")
        parallel_seconds = time.monotonic() - start
        print(f"30-frame export: 1 worker {single_seconds:.2f}s, "
              f"2 workers {parallel_seconds:.2f}s")
        self.assertGreater(single.stat().st_size, 300)
        self.assertGreater(parallel.stat().st_size, 300)
        one, two = probe(single), probe(parallel)
        self.assertEqual((two["width"], two["height"]), (160, 90))
        self.assertEqual(two["frames"], one["frames"])
        self.assertEqual(two["frames"], 30)
        self.assertAlmostEqual(two["duration"], 1.0, delta=0.2)

    def test_segments_are_joined_in_shot_order(self):
        square = self.directory / "square.png"
        Image.new("RGB", (40, 40), (240, 20, 20)).save(square)
        project = {
            "version": 1, "schema_version": SCHEMA_VERSION, "title": "Order",
            "duration": 1.0, "fps": 30, "camera": 0,
            "layers": [dict(id="sq", name="Square", kind="image", path=str(square),
                            visible=True, opacity=1, depth=0, x=-.45, y=0, scale=.1,
                            blend_mode="normal", effects={},
                            keyframes={"x": [{"t": 0, "v": -.45, "ease": "linear"},
                                             {"t": 1, "v": .45, "ease": "linear"}]})],
        }
        target = self.directory / "order.mp4"
        export_parallel(project, target, 320, 180, workers=3, backend="cpu")
        self.assertLess(frame_centre_x(target, 0, 320), 100)
        self.assertGreater(frame_centre_x(target, 29, 320), 220)

    def test_progress_runs_to_one_and_replaces_the_destination_atomically(self):
        project = make_project(self.directory)
        target = self.directory / "out.webm"
        target.write_bytes(b"old file")
        seen = []
        export_parallel(project, target, 160, 90, workers=2, backend="cpu",
                        progress=seen.append)
        self.assertGreater(target.stat().st_size, 300)
        self.assertEqual(seen[-1], 1.0)
        self.assertTrue(all(0 < value <= 1.0 for value in seen))
        self.assertNotEqual(target.read_bytes(), b"old file")

    def test_rejects_gif_odd_sizes_and_a_path_with_an_unknown_suffix(self):
        project = make_project(self.directory)
        with self.assertRaises(ValueError):
            export_parallel(project, self.directory / "out.gif", 160, 90,
                            workers=2, backend="cpu")
        with self.assertRaises(ValueError):
            export_parallel(project, self.directory / "odd.mp4", 159, 90,
                            workers=2, backend="cpu")
        with self.assertRaises(ValueError):
            export_parallel(project, self.directory / "out.mp4", 0, 90,
                            workers=2, backend="cpu")

    def test_an_audible_track_is_refused_with_a_clear_message(self):
        track = self.directory / "tone.wav"
        subprocess.run([FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error",
                        "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                        str(track)], check=True)
        project = make_project(self.directory, audio={
            "path": str(track), "offset": 0.0, "volume": 1.0, "muted": False})
        with self.assertRaises(RuntimeError) as caught:
            export_parallel(project, self.directory / "out.mp4", 160, 90,
                            workers=2, backend="cpu")
        self.assertIn("audio", str(caught.exception).lower())

    def test_a_cancel_before_start_leaves_no_output_or_temp(self):
        project = make_project(self.directory)
        target = self.directory / "cancel.mp4"
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(ExportCancelled):
            export_parallel(project, target, 160, 90, workers=2, backend="cpu",
                            cancel=cancel)
        self.assertFalse(target.exists())
        self.assertEqual(list(self.directory.glob(".frame-atelier-par-*")), [])

    def test_a_cancel_during_the_run_stops_workers_and_cleans_up(self):
        project = make_project(self.directory, frames_seconds=4.0, fps=30)
        target = self.directory / "stop.mp4"
        cancel = threading.Event()
        outcome = {}

        def run():
            try:
                export_parallel(project, target, 320, 180, workers=2, backend="cpu",
                                cancel=cancel, progress=lambda value: None)
                outcome["result"] = "done"
            except ExportCancelled:
                outcome["result"] = "cancelled"
            except Exception as exc:  # surfaced below so the test can fail
                outcome["error"] = f"{type(exc).__name__}: {exc}"

        worker = threading.Thread(target=run, name="parallel-cancel-test")
        worker.start()
        time.sleep(.15)
        cancel.set()
        worker.join(120)
        self.assertFalse(worker.is_alive(), "the export did not stop on cancel")
        self.assertNotIn("error", outcome)
        self.assertEqual(outcome.get("result"), "cancelled")
        self.assertFalse(target.exists())
        self.assertEqual(list(self.directory.glob(".frame-atelier-par-*")), [])


if __name__ == "__main__":
    unittest.main()
