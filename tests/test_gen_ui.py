"""Generate panel controls: enhance, variations, seed lock and compare strip."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover - PySide6 is a runtime requirement
    QApplication = None

from PIL import Image

from fa.contracts import GenJob, GenRequest, GenSettings

FFMPEG = shutil.which("ffmpeg")


class _Store:
    def records(self):
        return []


class _Queue:
    """Stand-in for GenerationQueue; records submits and serves job reads."""

    history_store = _Store()

    def __init__(self):
        self._jobs = {}
        self.submitted = []

    def submit(self, request, settings):
        self.submitted.append((request, settings))
        job = GenJob(id=f"job-{len(self.submitted)}", request=request,
                     settings=settings, status="queued", message="Queued")
        self._jobs[job.id] = job
        return job

    def get(self, job_id):
        return self._jobs.get(job_id)

    def jobs(self):
        return list(self._jobs.values())

    def attach_history(self, store):
        return []

    def cancel(self, job_id):
        return False

    def cancel_all(self):
        pass

    def free_vram(self):
        pass


def _app():
    return QApplication.instance() or QApplication([])


@unittest.skipUnless(QApplication is not None, "PySide6 is required")
@unittest.skipUnless(FFMPEG, "FFmpeg is required")
class EnhanceControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.clip = self.directory / "clip.mp4"
        subprocess.run(
            [FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc2=size=64x36:rate=8:duration=0.5",
             "-pix_fmt", "yuv420p", str(self.clip)],
            check=True, timeout=120)
        self.queue = _Queue()
        self.job = GenJob(id="job-1", request=GenRequest(mode="t2v"),
                          settings=GenSettings(), status="done",
                          results=[str(self.clip)], message="Complete")
        self.queue._jobs[self.job.id] = self.job
        from fa.ui.gen_panel import GenPanel

        self.panel = GenPanel(self.queue)
        self.addCleanup(self.panel.shutdown)
        self.panel._selected_job = self.job.id
        self.panel.refresh_jobs()
        self.app.processEvents()

    def _wait_for_result(self, seconds=60):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            if not self.panel._enhance_busy and len(self.job.results) > 1:
                return
            time.sleep(.02)
        self.fail("the enhance job did not finish")

    def test_enhance_writes_a_result_and_keeps_the_saved_message(self):
        self.assertTrue(self.panel.enhance_button.isEnabled())
        self.panel.enhance_scale.setCurrentIndex(2)  # 2x
        self.panel.enhance_result()
        self._wait_for_result()
        self.app.processEvents()

        self.assertEqual(len(self.job.results), 2)
        output = Path(self.job.results[1])
        self.assertTrue(output.is_file())
        self.assertNotEqual(output, self.clip)
        self.assertIn("_2x", output.stem)
        # A late idle hint must not replace the success message.
        self.assertIn("Saved", self.panel.enhance_status.text())
        self.assertEqual(self.job.metadata.get("enhanced"), self.job.results[1])
        self.assertTrue(self.panel.enhance_button.isEnabled())

    def test_a_job_without_a_clip_disables_the_button(self):
        self.job.results = [str(self.directory / "still.png")]
        self.panel.refresh_jobs()
        self.app.processEvents()
        self.assertFalse(self.panel.enhance_button.isEnabled())
        self.assertIn("Select a finished job with a clip",
                      self.panel.enhance_status.text())


@unittest.skipUnless(QApplication is not None, "PySide6 is required")
class VariationControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)
        self.queue = _Queue()
        from fa.ui.gen_panel import GenPanel

        self.panel = GenPanel(self.queue)
        self.addCleanup(self.panel.shutdown)
        self.app.processEvents()

    def test_variations_submit_three_requests_with_walking_seeds(self):
        self.panel.image_prompt.setPlainText("storm city")
        self.panel.image_seed.setValue(7)
        self.panel.image_variations.setValue(3)
        self.panel.generate()
        self.app.processEvents()

        seeds = [request.seed for request, _ in self.queue.submitted]
        self.assertEqual(seeds, [7, 8, 9])
        self.assertEqual({request.prompt for request, _ in self.queue.submitted},
                         {"storm city"})
        self.assertEqual(len({id(request) for request, _ in self.queue.submitted}), 3)
        self.assertIn("3", self.panel.status.text())

    def test_a_random_seed_stays_random_for_every_variation(self):
        self.panel.image_prompt.setPlainText("storm city")
        self.panel.image_seed.setValue(-1)
        self.panel.image_variations.setValue(2)
        self.panel.generate()
        self.assertEqual([request.seed for request, _ in self.queue.submitted], [-1, -1])

    def test_empty_prompt_submits_nothing(self):
        self.panel.image_prompt.clear()
        self.panel.image_variations.setValue(3)
        self.panel.generate()
        self.assertEqual(self.queue.submitted, [])
        self.assertIn("Add a prompt", self.panel.status.text())

    def test_seed_lock_copies_a_finished_job_seed_once(self):
        self.panel.image_seed_lock.setChecked(True)
        job = GenJob(id="done-1", request=GenRequest(mode="t2i", seed=42),
                     settings=GenSettings(), status="done", message="Complete")
        self.queue._jobs[job.id] = job
        self.panel.refresh_jobs()
        self.app.processEvents()
        self.assertEqual(self.panel.image_seed.value(), 42)

        # The user keeps control after the copy: a manual edit is not undone.
        self.panel.image_seed.setValue(5)
        self.panel.refresh_jobs()
        self.assertEqual(self.panel.image_seed.value(), 5)

    def test_seed_lock_copies_a_video_job_seed(self):
        self.panel.image_seed_lock.setChecked(True)
        job = GenJob(id="done-v", request=GenRequest(mode="t2v", seed=11),
                     settings=GenSettings(), status="done", message="Complete")
        self.queue._jobs[job.id] = job
        self.panel.refresh_jobs()
        self.assertEqual(self.panel.video_seed.value(), 11)
        self.assertEqual(self.panel.image_seed.value(), -1)

    def test_seed_lock_off_leaves_the_seed_alone(self):
        job = GenJob(id="done-2", request=GenRequest(mode="t2v", seed=11),
                     settings=GenSettings(), status="done", message="Complete")
        self.queue._jobs[job.id] = job
        self.panel.refresh_jobs()
        self.assertEqual(self.panel.video_seed.value(), -1)

    def test_compare_strip_shows_results_and_previews_a_click(self):
        first = self.directory / "take-1.png"
        second = self.directory / "take-2.png"
        Image.new("RGB", (64, 36), (200, 40, 10)).save(first)
        Image.new("RGB", (64, 36), (10, 40, 200)).save(second)
        job = GenJob(id="done-3", request=GenRequest(mode="t2i", seed=3),
                     settings=GenSettings(), status="done",
                     results=[str(first), str(second)], message="Complete")
        self.queue._jobs[job.id] = job
        self.panel._selected_job = job.id
        self.panel.refresh_jobs()
        self.app.processEvents()

        self.assertEqual(len(self.panel._compare_buttons), 2)
        self.panel._compare_buttons[0].click()
        self.app.processEvents()
        self.assertFalse(self.panel.job_preview.pixmap().isNull())

        # A refresh never leaves stale thumbnails behind.
        job.results = [str(second)]
        self.panel.refresh_jobs()
        self.assertEqual(len(self.panel._compare_buttons), 1)

    def test_a_video_only_job_shows_the_compare_placeholder(self):
        clip = self.directory / "clip.mp4"
        clip.write_bytes(b"not a real clip")
        job = GenJob(id="done-4", request=GenRequest(mode="t2v", seed=4),
                     settings=GenSettings(), status="done",
                     results=[str(clip)], message="Complete")
        self.queue._jobs[job.id] = job
        self.panel._selected_job = job.id
        self.panel.refresh_jobs()
        self.app.processEvents()

        self.assertEqual(self.panel._compare_buttons, [])
        self.assertIn("No image", self.panel.compare_placeholder.text())


if __name__ == "__main__":
    unittest.main()
