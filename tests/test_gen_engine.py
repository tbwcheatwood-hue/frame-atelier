"""Generation engine tests. No GPU, model or live server is required."""

import io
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
from fa.gen.i2v_prep import normalize_size, prepare_i2v_image, target_size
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

    def test_default_t2i_uses_builtin_nodes_and_valid_defaults(self):
        request = GenRequest(mode="t2i", prompt="x", seed=5, steps=20, cfg=7.0,
                             width=517, height=301)
        graph = self.backend.build_graph(request, self.settings)
        self.assertEqual({node["class_type"] for node in graph.values()},
                         {"CheckpointLoaderSimple", "CLIPTextEncode", "EmptyLatentImage",
                          "KSampler", "VAEDecode", "SaveImage"})
        sampler = graph["3"]["inputs"]
        self.assertEqual(sampler["sampler_name"], "euler")
        self.assertEqual(sampler["scheduler"], "normal")
        self.assertIsInstance(sampler["seed"], int)
        self.assertIsInstance(sampler["steps"], int)
        self.assertIsInstance(sampler["cfg"], float)
        self.assertEqual(graph["5"]["inputs"]["width"] % 8, 0)
        self.assertEqual(graph["5"]["inputs"]["height"] % 8, 0)

    def test_empty_checkpoint_list_raises_before_post(self):
        calls = []

        def fake_http(url, data=None, headers=None, timeout=15, method=None):
            calls.append(url)
            if url.endswith("/models/checkpoints"):
                return 200, b"[]"
            return 200, b"{}"

        with patch("fa.gen.comfyui.http_request", side_effect=fake_http):
            with self.assertRaises(BackendError) as raised:
                self.backend.generate(GenRequest(mode="t2i", prompt="x"),
                                      self.settings, None, None)
        self.assertIn("No checkpoints installed in ComfyUI/models/checkpoints",
                      str(raised.exception))
        self.assertFalse(any(url.endswith("/prompt") for url in calls))

    def test_missing_checkpoint_falls_back_and_payload_is_api_only(self):
        sent = []

        def fake_http(url, data=None, headers=None, timeout=15, method=None):
            if url.endswith("/models/checkpoints"):
                return 200, json.dumps(["a.safetensors", "b.safetensors"]).encode()
            if url.endswith("/prompt"):
                sent.append(json.loads(data.decode("utf-8")))
                return 500, json.dumps({"error": {"message": "stop here"}}).encode()
            return 200, b"{}"

        with patch("fa.gen.comfyui.http_request", side_effect=fake_http):
            with self.assertRaises(BackendError):
                self.backend.generate(
                    GenRequest(mode="t2i", prompt="x", model="gone.safetensors"),
                    self.settings, None, None)
        self.assertEqual(set(sent[0]), {"prompt", "client_id"})
        loader = next(node for node in sent[0]["prompt"].values()
                      if node["class_type"] == "CheckpointLoaderSimple")
        self.assertEqual(loader["inputs"]["ckpt_name"], "a.safetensors")

    def test_video_preflight_lists_missing_nodes_before_post(self):
        calls = []
        info = {"CheckpointLoaderSimple": {}, "CLIPTextEncode": {},
                "KSampler": {}, "VAEDecode": {}}

        def fake_http(url, data=None, headers=None, timeout=15, method=None):
            calls.append(url)
            if url.endswith("/models/checkpoints"):
                return 200, json.dumps(["wan.safetensors"]).encode()
            if "/object_info" in url:
                return 200, json.dumps(info).encode()
            return 200, b"{}"

        with patch("fa.gen.comfyui.http_request", side_effect=fake_http):
            with self.assertRaises(BackendError) as raised:
                self.backend.generate(
                    GenRequest(mode="t2v", prompt="waves", model="wan.safetensors"),
                    self.settings, None, None)
        message = str(raised.exception)
        self.assertIn("WanImageToVideo", message)
        self.assertIn("SaveVideo", message)
        self.assertFalse(any(url.endswith("/prompt") for url in calls))

    def test_http_400_reports_exact_node_and_field(self):
        body = {
            "error": {"message": "Prompt outputs failed validation",
                      "details": "CheckpointLoaderSimple"},
            "node_errors": {
                "4": {
                    "class_type": "CheckpointLoaderSimple",
                    "errors": [{
                        "type": "value_not_in_list",
                        "message": "Value not in list",
                        "details": "ckpt_name: 'gone.safetensors' not in [...]",
                        "extra_info": {"input_name": "ckpt_name",
                                       "received_value": "gone.safetensors"},
                    }],
                },
            },
        }

        def fake_http(url, data=None, headers=None, timeout=15, method=None):
            if url.endswith("/models/checkpoints"):
                return 200, json.dumps(["a.safetensors"]).encode()
            if url.endswith("/prompt"):
                return 400, json.dumps(body).encode()
            return 200, b"{}"

        with patch("fa.gen.comfyui.http_request", side_effect=fake_http):
            with self.assertRaises(BackendError) as raised:
                self.backend.generate(GenRequest(mode="t2i", prompt="x"),
                                      self.settings, None, None)
        message = str(raised.exception)
        self.assertIn("HTTP 400", message)
        self.assertIn("Prompt outputs failed validation", message)
        self.assertIn("Node 4 (CheckpointLoaderSimple)", message)
        self.assertIn("ckpt_name", message)
        self.assertIn("Value not in list", message)


class RaisingBackend(GenerationBackend):
    def generate(self, request, settings=None, progress=None, cancel=None):
        raise ValueError("unexpected backend bug")

    def free_vram(self, settings=None):
        raise RuntimeError("cleanup offline")


class QueueFailureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name)

    def test_unexpected_exception_fails_job_and_cleanup_survives(self):
        queue = GenerationQueue(backend_factory=lambda settings: RaisingBackend(settings),
                                output_dir=self.output)
        self.addCleanup(queue.close)
        job = queue.submit(GenRequest(prompt="storm"), GenSettings())
        finished = queue.wait(job.id, 5)
        self.assertEqual(finished.status, "failed")
        self.assertIn("unexpected backend bug", finished.error)
        self.assertFalse(finished.active)
        queue.free_vram()

    def test_vram_cleanup_tolerates_offline_backend(self):
        class OfflineBackend(GenerationBackend):
            def free_vram(self, settings=None):
                raise BackendError("server offline")

        queue = GenerationQueue(backend_factory=lambda settings: OfflineBackend(settings),
                                output_dir=self.output)
        self.addCleanup(queue.close)
        queue.free_vram()
        self.assertTrue(queue.jobs() == [])


class I2VPrepTests(unittest.TestCase):
    def _source(self, size=(4000, 3000)):
        buffer = io.BytesIO()
        Image.new("RGBA", size, (200, 40, 10, 128)).save(buffer, format="PNG")
        return buffer.getvalue()

    def test_cover_crops_to_exact_target_and_converts_rgb(self):
        data = prepare_i2v_image(self._source(), 1280, 720, "cover")
        with Image.open(io.BytesIO(data)) as image:
            self.assertEqual(image.size, (1280, 720))
            self.assertEqual(image.mode, "RGB")
        self.assertEqual(Image.open(io.BytesIO(data)).size[0] % 16, 0)

    def test_letterbox_keeps_full_frame_and_divisible_by_16(self):
        data = prepare_i2v_image(self._source((300, 900)), 1280, 720, "contain")
        with Image.open(io.BytesIO(data)) as image:
            self.assertEqual(image.size, (1280, 720))
            self.assertEqual(image.size[0] % 16, 0)
            self.assertEqual(image.size[1] % 16, 0)
            self.assertEqual(image.mode, "RGB")

    def test_sizes_and_unknown_fit(self):
        self.assertEqual(target_size("9:16"), (720, 1280))
        self.assertEqual(target_size("1:1"), (960, 960))
        self.assertEqual(normalize_size(517, 301), (512, 304))
        with self.assertRaises(ValueError):
            prepare_i2v_image(self._source(), 1280, 720, "stretch")


class ComfyUploadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name)
        self.settings = GenSettings(host="127.0.0.1", port=8188, model="a.safetensors",
                                    extra={"output_dir": str(self.output), "job_id": "job9",
                                           "disable_websocket": True})
        self.backend = ComfyUIBackend(self.settings)

    def test_upload_image_posts_multipart_and_returns_name(self):
        path = self.output / "prepared.png"
        path.write_bytes(prepare_i2v_image(
            Image.new("RGB", (64, 64), (1, 2, 3)), 256, 144, "cover"))
        seen = {}

        def fake_http(url, data=None, headers=None, timeout=15, method=None):
            seen["url"] = url
            seen["body"] = data or b""
            return 200, json.dumps({"name": "frame-atelier-init.png",
                                    "subfolder": "refs"}).encode()

        self.settings.model = "a.safetensors"
        with patch("fa.gen.comfyui.http_request", side_effect=fake_http):
            name = self.backend.upload_image(path, subfolder="refs")
        self.assertEqual(name, "refs/frame-atelier-init.png")
        self.assertTrue(seen["url"].endswith("/upload/image"))
        self.assertIn(b'name="image"', seen["body"])
        self.assertIn(b'filename="frame-atelier-init-', seen["body"])
        self.assertIn(b'name="subfolder"', seen["body"])

    def test_i2v_upload_injects_loadimage_node(self):
        sent = []
        info = {name: {} for name in (
            "CheckpointLoaderSimple", "CLIPTextEncode", "KSampler", "VAEDecode",
            "WanImageToVideo", "LoadImage", "SaveVideo")}

        def fake_http(url, data=None, headers=None, timeout=15, method=None):
            if url.endswith("/models/checkpoints"):
                return 200, json.dumps(["wan.safetensors"]).encode()
            if "/object_info" in url:
                return 200, json.dumps(info).encode()
            if url.endswith("/upload/image"):
                return 200, json.dumps({"name": "i2v-source.png",
                                        "subfolder": ""}).encode()
            if url.endswith("/prompt"):
                sent.append(json.loads(data.decode()))
                return 500, json.dumps({"error": {"message": "stop"}}).encode()
            return 200, b"{}"

        source = prepare_i2v_image(Image.new("RGB", (320, 180), (9, 9, 9)),
                                   1280, 720, "cover")
        with patch("fa.gen.comfyui.http_request", side_effect=fake_http):
            with self.assertRaises(BackendError):
                self.backend.generate(
                    GenRequest(mode="i2v", prompt="waves", model="wan.safetensors",
                               init_image=source, width=1280, height=720),
                    self.settings, None, None)
        loaders = [node for node in sent[0]["prompt"].values()
                   if node["class_type"] == "LoadImage"]
        self.assertEqual(len(loaders), 1)
        self.assertEqual(loaders[0]["inputs"]["image"], "i2v-source.png")


class ComfyPollingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name)
        self.settings = GenSettings(host="127.0.0.1", port=8188, model="a.safetensors",
                                    extra={"output_dir": str(self.output), "job_id": "poll1",
                                           "disable_websocket": True})
        self.backend = ComfyUIBackend(self.settings)

    def test_cancel_mid_poll_interrupts_comfyui(self):
        calls = []
        cancel = threading.Event()

        def fake_http(url, data=None, headers=None, timeout=15, method=None):
            calls.append(url)
            if url.endswith("/models/checkpoints"):
                return 200, json.dumps(["a.safetensors"]).encode()
            if url.endswith("/prompt"):
                return 200, json.dumps({"prompt_id": "p1"}).encode()
            if url.endswith("/interrupt"):
                return 200, b"{}"
            if "/history/" in url:
                return 200, b"{}"
            return 200, b"{}"

        def progress(info):
            if "Rendering" in str(info.get("message") or ""):
                cancel.set()

        with patch("fa.gen.comfyui.http_request", side_effect=fake_http):
            with self.assertRaises(CancelledError):
                self.backend.generate(GenRequest(mode="t2i", prompt="x", steps=1),
                                      self.settings, progress, cancel)
        self.assertTrue(any(url.endswith("/interrupt") for url in calls))

    def test_malformed_history_json_is_tolerated(self):
        history_calls = {"count": 0}
        history = {"p1": {"status": {"status_str": "success", "completed": True},
                          "outputs": {"9": {"images": [{"filename": "out.png"}]}}}}

        def fake_http(url, data=None, headers=None, timeout=15, method=None):
            if url.endswith("/models/checkpoints"):
                return 200, json.dumps(["a.safetensors"]).encode()
            if url.endswith("/prompt"):
                return 200, json.dumps({"prompt_id": "p1"}).encode()
            if "/history/" in url:
                history_calls["count"] += 1
                if history_calls["count"] == 1:
                    return 200, b"not json at all"
                return 200, json.dumps(history).encode()
            return 200, b"{}"

        def fake_download(url, dest, timeout=120):
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            Path(dest).write_bytes(b"\x89PNG\r\n\x1a\nfake")
            return Path(dest)

        with patch("fa.gen.comfyui.http_request", side_effect=fake_http), \
                patch("fa.gen.comfyui.download_url", side_effect=fake_download):
            result = self.backend.generate(
                GenRequest(mode="t2i", prompt="x", seed=4, steps=4),
                self.settings, None, None)
        self.assertGreaterEqual(history_calls["count"], 2)
        self.assertEqual(len(result.paths), 1)
        self.assertTrue(Path(result.paths[0]).is_file())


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
