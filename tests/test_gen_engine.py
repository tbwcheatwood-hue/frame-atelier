"""Generation engine tests. No GPU, model or live server is required."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from fa.contracts import GenRequest, GenSettings, normalize_layer
from fa.gen import GenerationQueue, load_workflow
from fa.gen.base import BackendError, CancelledError, GenerationBackend, GenResult
from fa.gen.comfyui import ComfyUIBackend
from fa.model import insert_layer, validate_project


class FakeBackend(GenerationBackend):
    freed = 0

    def __init__(self, settings=None):
        super().__init__(settings)

    def generate(self, request, settings=None, progress=None, cancel=None):
        if progress:
            progress({"progress": 0.5, "step": 1, "total_steps": 2, "message": "half"})
        target = Path(settings.extra["output_dir"]) / "result.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (8, 8), (10, 20, 30)).save(target)
        return GenResult(paths=[str(target)], metadata={"engine": "fake", "seed": 3}, seed=3)

    def free_vram(self, settings=None):
        FakeBackend.freed += 1


class SlowBackend(GenerationBackend):
    def generate(self, request, settings=None, progress=None, cancel=None):
        while cancel is not None and not cancel.is_set():
            time.sleep(.01)
        raise CancelledError("canceled")


class FailingBackend(GenerationBackend):
    def generate(self, request, settings=None, progress=None, cancel=None):
        raise BackendError("server said no")


class GenQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name) / "generated"

    def test_submit_completes_and_cleans_vram(self):
        FakeBackend.freed = 0
        queue = GenerationQueue(backend_factory=lambda settings: FakeBackend(settings),
                                output_dir=self.output)
        self.addCleanup(queue.close)
        job = queue.submit(GenRequest(prompt="storm"), GenSettings())
        finished = queue.wait(job.id, 5)
        self.assertEqual(finished.status, "done")
        self.assertTrue(Path(finished.results[0]).is_file())
        self.assertEqual(finished.metadata["engine"], "fake")
        self.assertEqual(finished.request.seed, 3)
        self.assertGreaterEqual(FakeBackend.freed, 1)

    def test_cancel_running_job(self):
        queue = GenerationQueue(backend_factory=lambda settings: SlowBackend(settings),
                                output_dir=self.output)
        self.addCleanup(queue.close)
        job = queue.submit(GenRequest(prompt="storm"), GenSettings())
        time.sleep(.1)
        self.assertTrue(queue.cancel(job.id))
        self.assertEqual(queue.wait(job.id, 5).status, "canceled")

    def test_backend_error_becomes_failed_job(self):
        queue = GenerationQueue(backend_factory=lambda settings: FailingBackend(settings),
                                output_dir=self.output)
        self.addCleanup(queue.close)
        job = queue.submit(GenRequest(prompt="storm"), GenSettings())
        finished = queue.wait(job.id, 5)
        self.assertEqual(finished.status, "failed")
        self.assertIn("server said no", finished.error)

    def test_cancel_queued_job(self):
        queue = GenerationQueue(backend_factory=lambda settings: SlowBackend(settings),
                                output_dir=self.output, max_workers=1)
        self.addCleanup(queue.close)
        first = queue.submit(GenRequest(prompt="one"), GenSettings())
        second = queue.submit(GenRequest(prompt="two"), GenSettings())
        time.sleep(.1)
        queue.cancel(second.id)
        self.assertEqual(queue.wait(second.id, 5).status, "canceled")
        queue.cancel(first.id)
        self.assertEqual(queue.wait(first.id, 5).status, "canceled")

    def test_free_vram_hook(self):
        FakeBackend.freed = 0
        queue = GenerationQueue(backend_factory=lambda settings: FakeBackend(settings),
                                output_dir=self.output)
        self.addCleanup(queue.close)
        job = queue.submit(GenRequest(prompt="storm"), GenSettings())
        queue.wait(job.id, 5)
        before = FakeBackend.freed
        queue.free_vram()
        self.assertGreater(FakeBackend.freed, before)


class ComfyUITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name)
        self.settings = GenSettings(host="127.0.0.1", port=8188, model="sd.safetensors",
                                    extra={"output_dir": str(self.output), "job_id": "job123",
                                           "disable_websocket": True})
        self.backend = ComfyUIBackend(self.settings)

    def test_workflow_payload_substitution(self):
        request = GenRequest(mode="t2i", prompt="storm", negative_prompt="blur",
                             model="sd.safetensors", seed=11, steps=14, cfg=6.5,
                             width=512, height=768, batch=2)
        graph = self.backend.build_graph(request, self.settings)
        self.assertEqual(graph["3"]["inputs"]["seed"], 11)
        self.assertEqual(graph["3"]["inputs"]["steps"], 14)
        self.assertEqual(graph["3"]["inputs"]["cfg"], 6.5)
        self.assertEqual(graph["4"]["inputs"]["ckpt_name"], "sd.safetensors")
        self.assertEqual(graph["5"]["inputs"]["width"], 512)
        self.assertEqual(graph["5"]["inputs"]["height"], 768)
        self.assertEqual(graph["5"]["inputs"]["batch_size"], 2)
        self.assertFalse([key for key in graph if str(key).startswith("_")])
        self.assertNotIn("%prompt%", json.dumps(graph))

    def test_load_workflow_helper(self):
        request = GenRequest(mode="t2i", prompt="castle", seed=5)
        graph = load_workflow(GenSettings(), request)
        self.assertEqual(graph["6"]["inputs"]["text"], "castle")
        self.assertEqual(graph["3"]["inputs"]["seed"], 5)

    def test_generate_downloads_output(self):
        progress = []
        history = {"p1": {"status": {"status_str": "success", "completed": True},
                          "outputs": {"9": {"images": [{"filename": "out.png", "subfolder": "",
                                                        "type": "output"}]}}}}

        def fake_http(url, data=None, headers=None, timeout=15, method=None):
            if url.endswith("/prompt"):
                return 200, json.dumps({"prompt_id": "p1"}).encode()
            if "/history/" in url:
                return 200, json.dumps(history).encode()
            return 200, b"{}"

        def fake_download(url, dest, timeout=120):
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            Path(dest).write_bytes(b"\x89PNG\r\n\x1a\nfake")
            return Path(dest)

        with patch("fa.gen.comfyui.http_request", side_effect=fake_http), \
                patch("fa.gen.comfyui.download_url", side_effect=fake_download):
            result = self.backend.generate(
                GenRequest(mode="t2i", prompt="storm", seed=9, steps=4),
                self.settings, progress.append, None)
        self.assertEqual(len(result.paths), 1)
        self.assertTrue(Path(result.paths[0]).is_file())
        self.assertEqual(result.metadata["engine"], "comfyui")
        self.assertEqual(result.metadata["seed"], 9)
        self.assertTrue(progress)

    def test_connection_and_vram_hook(self):
        calls = []

        def fake_http(url, data=None, headers=None, timeout=15, method=None):
            calls.append(url)
            return 200, b'{"devices": []}'

        with patch("fa.gen.comfyui.http_request", side_effect=fake_http):
            self.assertEqual(self.backend.test_connection()[0], True)
            self.backend.free_vram()
        self.assertTrue(any(url.endswith("/free") for url in calls))

    def test_server_error_raises(self):
        with patch("fa.gen.comfyui.http_request", return_value=(500, b"bad workflow")):
            with self.assertRaises(BackendError):
                self.backend.generate(GenRequest(mode="t2i", prompt="x"), self.settings, None, None)


class GeneratedLayerTests(unittest.TestCase):
    def test_generated_layer_metadata_and_video_fields(self):
        project = dict(version=1, schema_version=2, title="Gen", duration=5, fps=24,
                       camera=0, layers=[])
        layer = normalize_layer(dict(
            id="g1", name="Generated", kind="video", path="/tmp/clip.mp4",
            visible=True, opacity=1, depth=0, x=0, y=0, scale=1,
            fps=24, loop_mode="loop", trim_in=0, trim_out=None,
            generation_metadata={"engine": "comfyui", "model": "wan", "prompt": "waves",
                                 "negative_prompt": "", "seed": 4, "steps": 20, "cfg": 7.0}))
        project = insert_layer(project, layer)
        validate_project(project)
        self.assertEqual(project["layers"][0]["generation_metadata"]["engine"], "comfyui")
        self.assertEqual(project["layers"][0]["loop_mode"], "loop")


if __name__ == "__main__":
    unittest.main()
