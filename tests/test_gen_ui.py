"""Queue tab enhance controls: stub queue, real clip, offscreen Qt."""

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

from fa.contracts import GenJob, GenRequest, GenSettings

FFMPEG = shutil.which("ffmpeg")


class _Store:
    def records(self):
        return []


class _Queue:
    """Read-only stand-in for GenerationQueue; the controls only need reads."""

    history_store = _Store()

    def __init__(self):
        self._jobs = {}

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


@unittest.skipUnless(QApplication is not None, "PySide6 is required")
@unittest.skipUnless(FFMPEG, "FFmpeg is required")
class EnhanceControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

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


if __name__ == "__main__":
    unittest.main()
